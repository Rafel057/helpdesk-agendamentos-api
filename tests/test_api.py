"""Suíte de testes automatizados (unittest) para a HelpDesk & Agendamentos API."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

from app import create_server
from database import HelpDeskDatabase, SLA_HOURS_BY_PRIORITY, format_iso, parse_iso_datetime


class HelpDeskAPITestCase(unittest.TestCase):
    """Testa CRUD, cálculo de SLA, anti-conflito (409), transições de status e métricas."""

    def setUp(self) -> None:
        os.environ["HELPDESK_QUIET_LOGS"] = "1"
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_helpdesk.db"
        self.server = create_server(host="127.0.0.1", port=0, db_path=self.db_path, seed=False)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.temp_dir.cleanup()

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if body_bytes is not None:
            headers["Content-Type"] = "application/json"

        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
        finally:
            conn.close()

    def request_text(self, path: str) -> tuple[int, str, str]:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            content_type = resp.getheader("Content-Type", "")
            return resp.status, content_type, resp.read().decode("utf-8")
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Sistema, Swagger UI e arquivos estáticos
    # ------------------------------------------------------------------

    def test_health_openapi_swagger_and_static_panel(self) -> None:
        status, health = self.request_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["regras_sla_horas"], SLA_HOURS_BY_PRIORITY)

        status, spec = self.request_json("GET", "/api/openapi.json")
        self.assertEqual(status, 200)
        self.assertEqual(spec["openapi"], "3.0.3")
        self.assertIn("/api/tickets", spec["paths"])
        self.assertIn("/api/metrics", spec["paths"])

        status, content_type, swagger_html = self.request_text("/docs")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn("SwaggerUIBundle", swagger_html)

        status, content_type, index_html = self.request_text("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn("HelpDesk &amp; Agendamentos", index_html)

    # ------------------------------------------------------------------
    # CRUD completo e filtros
    # ------------------------------------------------------------------

    def test_crud_lifecycle_and_filters(self) -> None:
        create_payload = {
            "titulo": "Troca de switch no 2º andar",
            "descricao": "Portas PoE sem energia.",
            "solicitante": "Lucas Ferreira",
            "setor": "Operações",
            "categoria": "Infraestrutura",
            "prioridade": "Alta",
            "tecnico": "Ana Souza",
        }
        status, created = self.request_json("POST", "/api/tickets", create_payload)
        self.assertEqual(status, 201)
        self.assertEqual(created["codigo"], "HD-0001")
        self.assertEqual(created["prioridade"], "Alta")
        self.assertEqual(created["status"], "Aberto")
        ticket_id = created["id"]

        # GET por ID
        status, fetched = self.request_json("GET", f"/api/tickets/{ticket_id}")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["titulo"], create_payload["titulo"])

        # Lista com filtro de busca e prioridade
        status, listed = self.request_json("GET", "/api/tickets?prioridade=Alta&q=switch")
        self.assertEqual(status, 200)
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["itens"][0]["id"], ticket_id)

        # Atualização via PUT/PATCH
        status, updated = self.request_json(
            "PATCH",
            f"/api/tickets/{ticket_id}",
            {"titulo": "Troca de switch PoE — 2º andar", "prioridade": "Crítica"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["titulo"], "Troca de switch PoE — 2º andar")
        self.assertEqual(updated["prioridade"], "Crítica")
        self.assertEqual(updated["sla_horas"], 2)

        # DELETE
        status, deleted = self.request_json("DELETE", f"/api/tickets/{ticket_id}")
        self.assertEqual(status, 200)
        self.assertEqual(deleted["chamado"]["id"], ticket_id)

        # GET após exclusão -> 404
        status, missing = self.request_json("GET", f"/api/tickets/{ticket_id}")
        self.assertEqual(status, 404)
        self.assertEqual(missing["codigo"], "NAO_ENCONTRADO")

    def test_validation_errors(self) -> None:
        status, err = self.request_json("POST", "/api/tickets", {"titulo": "Oi", "solicitante": "Ana"})
        self.assertEqual(status, 400)
        self.assertEqual(err["codigo"], "ERRO_VALIDACAO")

        # Agendamento sem técnico responsável deve falhar com 400
        status, err = self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Instalação de impressora",
                "solicitante": "Pedro Silva",
                "agendado_para": "2026-12-20T10:00",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(err["codigo"], "ERRO_VALIDACAO")

    # ------------------------------------------------------------------
    # Cálculo automático de SLA por prioridade
    # ------------------------------------------------------------------

    def test_sla_calculation_for_all_priorities_and_overdue(self) -> None:
        base_created = datetime(2026, 12, 15, 10, 0, 0)
        expected_hours = {
            "Crítica": 2,
            "Alta": 4,
            "Média": 12,
            "Baixa": 24,
        }

        for prioridade, horas in expected_hours.items():
            status, created = self.request_json(
                "POST",
                "/api/tickets",
                {
                    "titulo": f"Chamado prioridade {prioridade}",
                    "solicitante": "Mariana Alves",
                    "prioridade": prioridade,
                    "criado_em": format_iso(base_created),
                },
            )
            self.assertEqual(status, 201)
            expected_deadline = base_created + timedelta(hours=horas)
            actual_deadline = parse_iso_datetime(created["sla_limite"])
            self.assertEqual(actual_deadline, expected_deadline)
            self.assertEqual(created["sla_horas"], horas)

        # Chamado criado há 5h com prioridade Crítica (2h) deve estar Vencido
        past_created = datetime.now().replace(microsecond=0) - timedelta(hours=5)
        status, overdue = self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Servidor de banco inacessível",
                "solicitante": "Eduardo Rocha",
                "prioridade": "Crítica",
                "criado_em": format_iso(past_created),
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(overdue["sla_status"], "Vencido")
        self.assertFalse(overdue["sla_cumprido"])
        self.assertLess(overdue["sla_restante_minutos"], 0)

    # ------------------------------------------------------------------
    # Validação anti-conflito de agendamentos (HTTP 409)
    # ------------------------------------------------------------------

    def test_schedule_conflict_detection_409_and_edge_cases(self) -> None:
        # 1) Cria agendamento base: Carlos Mendes, 10:00 às 11:00
        status, first = self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Visita técnica — Roteador filial",
                "solicitante": "Mariana Alves",
                "tecnico": "Carlos Mendes",
                "agendado_para": "2026-12-20T10:00",
                "duracao_minutos": 60,
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(first["agendamento_fim"], "2026-12-20T11:00:00")

        # 2) Sobreposição exata -> HTTP 409
        status, conflict_exact = self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Conflito exato",
                "solicitante": "João Costa",
                "tecnico": "Carlos Mendes",
                "agendado_para": "2026-12-20T10:00",
                "duracao_minutos": 60,
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict_exact["codigo"], "CONFLITO_AGENDA")
        self.assertEqual(conflict_exact["detalhes"]["codigo"], first["codigo"])

        # 3) Sobreposição parcial (10:30 às 11:30) -> HTTP 409
        status, conflict_partial = self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Conflito parcial",
                "solicitante": "João Costa",
                "tecnico": "carlos mendes",  # case-insensitive
                "agendado_para": "2026-12-20T10:30",
                "duracao_minutos": 60,
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict_partial["codigo"], "CONFLITO_AGENDA")

        # 4) Horário imediatamente consecutivo (11:00 às 12:00) -> PERMITIDO (201)
        status, adjacent = self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Atendimento consecutivo",
                "solicitante": "Beatriz Nogueira",
                "tecnico": "Carlos Mendes",
                "agendado_para": "2026-12-20T11:00",
                "duracao_minutos": 60,
            },
        )
        self.assertEqual(status, 201)

        # 5) Mesmo horário (10:00 às 11:00) para OUTRO técnico -> PERMITIDO (201)
        status, other_tech = self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Atendimento paralelo outro técnico",
                "solicitante": "Patrícia Gomes",
                "tecnico": "Ana Souza",
                "agendado_para": "2026-12-20T10:00",
                "duracao_minutos": 60,
            },
        )
        self.assertEqual(status, 201)

        # 6) Atualizar o próprio chamado mantendo o horário não deve dar conflito consigo mesmo
        status, self_updated = self.request_json(
            "PATCH",
            f"/api/tickets/{first['id']}",
            {"descricao": "Levar cabo console e SFP reserva."},
        )
        self.assertEqual(status, 200)

        # 7) Reagendar o chamado de Ana Souza para colidir com Carlos Mendes (11:15) -> 409
        status, update_conflict = self.request_json(
            "PATCH",
            f"/api/tickets/{other_tech['id']}",
            {"tecnico": "Carlos Mendes", "agendado_para": "2026-12-20T11:15"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(update_conflict["detalhes"]["codigo"], adjacent["codigo"])

        # 8) Cancelar o primeiro chamado libera o horário 10:00 para Carlos Mendes
        status, cancelled = self.request_json("PATCH", f"/api/tickets/{first['id']}/status", {"status": "Cancelado"})
        self.assertEqual(status, 200)

        status, reused_slot = self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Novo atendimento no horário liberado",
                "solicitante": "Thiago Barros",
                "tecnico": "Carlos Mendes",
                "agendado_para": "2026-12-20T10:00",
                "duracao_minutos": 60,
            },
        )
        self.assertEqual(status, 201)

        # Endpoint /api/agendamentos retorna apenas ativos ordenados cronologicamente
        status, agenda = self.request_json("GET", "/api/agendamentos?tecnico=Carlos%20Mendes")
        self.assertEqual(status, 200)
        self.assertEqual(agenda["total"], 2)
        self.assertEqual(agenda["itens"][0]["id"], reused_slot["id"])
        self.assertEqual(agenda["itens"][1]["id"], adjacent["id"])

    # ------------------------------------------------------------------
    # Transições de status
    # ------------------------------------------------------------------

    def test_status_transitions_workflow(self) -> None:
        status, created = self.request_json(
            "POST",
            "/api/tickets",
            {"titulo": "Erro no certificado TLS", "solicitante": "Rafael Costa"},
        )
        self.assertEqual(status, 201)
        tid = created["id"]

        # Aberto -> Em Andamento -> Aguardando Cliente -> Concluído
        for next_st in ("Em Andamento", "Aguardando Cliente", "Concluído"):
            status, updated = self.request_json("PATCH", f"/api/tickets/{tid}/status", {"status": next_st})
            self.assertEqual(status, 200)
            self.assertEqual(updated["status"], next_st)

        self.assertIsNotNone(updated["resolvido_em"])
        self.assertEqual(updated["sla_status"], "Concluído no Prazo")

        # Transição inválida: Concluído -> Em Andamento direto deve retornar 422
        status, invalid = self.request_json("PATCH", f"/api/tickets/{tid}/status", {"status": "Em Andamento"})
        self.assertEqual(status, 422)
        self.assertEqual(invalid["codigo"], "TRANSICAO_INVALIDA")

        # Reabertura permitida: Concluído -> Aberto limpa resolvido_em
        status, reopened = self.request_json("PATCH", f"/api/tickets/{tid}/status", {"status": "Aberto"})
        self.assertEqual(status, 200)
        self.assertIsNone(reopened["resolvido_em"])

        # Cancelado -> Concluído direto deve ser bloqueado (422)
        status, _ = self.request_json("PATCH", f"/api/tickets/{tid}/status", {"status": "Cancelado"})
        self.assertEqual(status, 200)

        status, invalid_cancel = self.request_json("PATCH", f"/api/tickets/{tid}/status", {"status": "Concluído"})
        self.assertEqual(status, 422)
        self.assertEqual(invalid_cancel["codigo"], "TRANSICAO_INVALIDA")

    # ------------------------------------------------------------------
    # Endpoint de métricas
    # ------------------------------------------------------------------

    def test_metrics_endpoint(self) -> None:
        now = datetime.now().replace(microsecond=0)

        # 1) Crítica vencida e agendada
        self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Link fora do ar",
                "solicitante": "Ana",
                "prioridade": "Crítica",
                "tecnico": "Carlos Mendes",
                "agendado_para": format_iso(now + timedelta(hours=2)),
                "criado_em": format_iso(now - timedelta(hours=4)),
            },
        )
        # 2) Alta ativa no prazo e agendada
        self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Troca de notebook",
                "solicitante": "Bruno",
                "prioridade": "Alta",
                "status": "Em Andamento",
                "tecnico": "Ana Souza",
                "agendado_para": format_iso(now + timedelta(hours=3)),
            },
        )
        # 3) Média concluída no prazo
        self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Instalar VPN",
                "solicitante": "Carla",
                "prioridade": "Média",
                "status": "Concluído",
                "tecnico": "Ana Souza",
            },
        )
        # 4) Baixa cancelada (não entra no cálculo de taxa de SLA)
        self.request_json(
            "POST",
            "/api/tickets",
            {
                "titulo": "Pedido duplicado",
                "solicitante": "Diego",
                "prioridade": "Baixa",
                "status": "Cancelado",
            },
        )

        status, metrics = self.request_json("GET", "/api/metrics")
        self.assertEqual(status, 200)
        self.assertEqual(metrics["total_chamados"], 4)
        self.assertEqual(metrics["chamados_ativos"], 2)
        self.assertEqual(metrics["agendamentos_ativos"], 2)
        self.assertEqual(metrics["sla_vencidos"], 1)
        # 2 cumpridos de 3 avaliados (Cancelado excluído) -> 66.7%
        self.assertEqual(metrics["taxa_cumprimento_sla"], 66.7)
        self.assertEqual(metrics["por_status"]["Concluído"], 1)
        self.assertEqual(metrics["por_status"]["Cancelado"], 1)
        self.assertEqual(metrics["por_prioridade"]["Crítica"], 1)
        self.assertEqual(metrics["por_tecnico"]["Ana Souza"]["ativos"], 1)
        self.assertEqual(metrics["por_tecnico"]["Ana Souza"]["concluidos"], 1)

    def test_seed_data_initialization_is_idempotent(self) -> None:
        seeded_db_path = Path(self.temp_dir.name) / "seeded_helpdesk.db"
        db1 = HelpDeskDatabase(db_path=seeded_db_path, seed=True)
        first_count = len(db1.list_tickets())
        self.assertGreaterEqual(first_count, 7)

        # Reabrir com seed=True não deve duplicar os registros
        db2 = HelpDeskDatabase(db_path=seeded_db_path, seed=True)
        self.assertEqual(len(db2.list_tickets()), first_count)


if __name__ == "__main__":
    unittest.main()
