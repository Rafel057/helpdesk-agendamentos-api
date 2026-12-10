"""Camada de persistência SQLite, cálculo de SLA e validação anti-conflito de agendamentos."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

SLA_HOURS_BY_PRIORITY: dict[str, int] = {
    "Crítica": 2,
    "Alta": 4,
    "Média": 12,
    "Baixa": 24,
}

VALID_PRIORITIES: tuple[str, ...] = tuple(SLA_HOURS_BY_PRIORITY.keys())

VALID_STATUSES: tuple[str, ...] = (
    "Aberto",
    "Em Andamento",
    "Aguardando Cliente",
    "Concluído",
    "Cancelado",
)

CLOSED_STATUSES: set[str] = {"Concluído", "Cancelado"}

ALLOWED_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "Aberto": {"Aberto", "Em Andamento", "Aguardando Cliente", "Concluído", "Cancelado"},
    "Em Andamento": {"Em Andamento", "Aberto", "Aguardando Cliente", "Concluído", "Cancelado"},
    "Aguardando Cliente": {"Aguardando Cliente", "Em Andamento", "Concluído", "Cancelado"},
    "Concluído": {"Concluído", "Aberto"},
    "Cancelado": {"Cancelado", "Aberto"},
}

VALID_CATEGORIES: tuple[str, ...] = (
    "Infraestrutura",
    "Rede/VPN",
    "Hardware",
    "Software",
    "Acessos/Segurança",
    "Suporte Geral",
)

DEFAULT_TECHNICIANS: tuple[str, ...] = (
    "Ana Souza",
    "Carlos Mendes",
    "Fernanda Lima",
    "Rafael Costa",
)


class ValidationError(ValueError):
    """Erro de validação de dados de entrada (HTTP 400)."""


class InvalidTransitionError(ValueError):
    """Transição de status não permitida pelo fluxo de atendimento (HTTP 422)."""


class NotFoundError(LookupError):
    """Recurso não encontrado (HTTP 404)."""


class ScheduleConflictError(RuntimeError):
    """Conflito de horário na agenda de um técnico (HTTP 409)."""

    def __init__(self, message: str, conflict: dict[str, Any]) -> None:
        super().__init__(message)
        self.conflict = conflict


def now_local() -> datetime:
    """Retorna data/hora local atual sem microssegundos."""
    return datetime.now().replace(microsecond=0)


def parse_iso_datetime(value: str, field_name: str = "data/hora") -> datetime:
    """Converte strings ISO-8601 (YYYY-MM-DDTHH:MM[:SS]) em datetime naive normalizado."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"O campo '{field_name}' deve ser uma data/hora válida no formato ISO-8601.")

    cleaned = value.strip().replace(" ", "T")
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1]

    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(
            f"Formato inválido para '{field_name}': '{value}'. Use YYYY-MM-DDTHH:MM ou YYYY-MM-DDTHH:MM:SS."
        ) from exc

    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)

    return parsed.replace(microsecond=0)


def format_iso(dt: datetime) -> str:
    """Formata datetime como string ISO sem microssegundos."""
    return dt.replace(microsecond=0).isoformat(timespec="seconds")


def calculate_sla_deadline(prioridade: str, criado_em: datetime) -> datetime:
    """Calcula o prazo limite de SLA conforme a prioridade do chamado."""
    if prioridade not in SLA_HOURS_BY_PRIORITY:
        raise ValidationError(
            f"Prioridade inválida: '{prioridade}'. Valores aceitos: {', '.join(VALID_PRIORITIES)}."
        )
    return criado_em + timedelta(hours=SLA_HOURS_BY_PRIORITY[prioridade])


def compute_sla_details(
    prioridade: str,
    status: str,
    sla_limite_iso: str,
    resolvido_em_iso: str | None = None,
    reference_time: datetime | None = None,
) -> dict[str, Any]:
    """Calcula situação atual do SLA, tempo restante e indicador de cumprimento."""
    ref = reference_time or now_local()
    sla_limite = parse_iso_datetime(sla_limite_iso, "sla_limite")
    sla_horas = SLA_HOURS_BY_PRIORITY.get(prioridade, 12)

    if status == "Cancelado":
        return {
            "sla_horas": sla_horas,
            "sla_status": "Cancelado",
            "sla_cumprido": None,
            "sla_restante_minutos": None,
        }

    if status == "Concluído":
        resolved_dt = parse_iso_datetime(resolvido_em_iso, "resolvido_em") if resolvido_em_iso else ref
        on_time = resolved_dt <= sla_limite
        diff_minutes = int((sla_limite - resolved_dt).total_seconds() // 60)
        return {
            "sla_horas": sla_horas,
            "sla_status": "Concluído no Prazo" if on_time else "Concluído em Atraso",
            "sla_cumprido": on_time,
            "sla_restante_minutos": diff_minutes,
        }

    remaining_seconds = (sla_limite - ref).total_seconds()
    remaining_minutes = int(remaining_seconds // 60)

    if remaining_seconds < 0:
        sla_status = "Vencido"
        cumprido = False
    else:
        warning_threshold = max(30, int(sla_horas * 60 * 0.25))
        sla_status = "Em Atenção" if remaining_minutes <= warning_threshold else "No Prazo"
        cumprido = True

    return {
        "sla_horas": sla_horas,
        "sla_status": sla_status,
        "sla_cumprido": cumprido,
        "sla_restante_minutos": remaining_minutes,
    }


class HelpDeskDatabase:
    """Repositório SQLite para chamados de TI e agenda técnica anti-conflito."""

    def __init__(self, db_path: str | Path = "helpdesk.db", seed: bool = True) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()
        if seed:
            self.ensure_seed_data()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        """Cria o esquema de tabelas e índices caso ainda não existam."""
        with self._connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    codigo TEXT UNIQUE,
                    titulo TEXT NOT NULL,
                    descricao TEXT NOT NULL DEFAULT '',
                    solicitante TEXT NOT NULL,
                    setor TEXT NOT NULL DEFAULT 'Operações',
                    categoria TEXT NOT NULL DEFAULT 'Suporte Geral',
                    prioridade TEXT NOT NULL DEFAULT 'Média',
                    status TEXT NOT NULL DEFAULT 'Aberto',
                    tecnico TEXT,
                    agendado_para TEXT,
                    duracao_minutos INTEGER NOT NULL DEFAULT 60,
                    criado_em TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL,
                    sla_limite TEXT NOT NULL,
                    resolvido_em TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_prioridade ON tickets(prioridade)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_agenda ON tickets(tecnico, agendado_para)"
            )

    def ensure_seed_data(self) -> None:
        """Popula a base com chamados realistas caso esteja vazia."""
        with self._connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
            if count > 0:
                return

        base_now = now_local()
        today_base = base_now.replace(minute=0, second=0)
        tomorrow_base = (base_now + timedelta(days=1)).replace(hour=9, minute=0, second=0)

        samples = [
            {
                "titulo": "Queda do link VPN corporativo na filial Campinas",
                "descricao": "Usuários remotos sem acesso ao ERP interno após manutenção de roteador.",
                "solicitante": "Mariana Alves",
                "setor": "Financeiro",
                "categoria": "Rede/VPN",
                "prioridade": "Crítica",
                "status": "Em Andamento",
                "tecnico": "Carlos Mendes",
                "agendado_para": format_iso(today_base + timedelta(hours=1)),
                "duracao_minutos": 60,
                "criado_em": format_iso(base_now - timedelta(minutes=75)),
            },
            {
                "titulo": "Servidor de arquivos com disco acima de 95%",
                "descricao": "Alerta crítico de armazenamento no volume compartilhado de projetos.",
                "solicitante": "Eduardo Rocha",
                "setor": "Engenharia",
                "categoria": "Infraestrutura",
                "prioridade": "Crítica",
                "status": "Aberto",
                "tecnico": "Ana Souza",
                "agendado_para": format_iso(today_base + timedelta(hours=2)),
                "duracao_minutos": 90,
                "criado_em": format_iso(base_now - timedelta(hours=2, minutes=20)),
            },
            {
                "titulo": "Substituição de SSD e migração de perfil — Estação 14",
                "descricao": "Notebook apresenta lentidão severa e falhas de leitura SMART.",
                "solicitante": "Juliana Martins",
                "setor": "Comercial",
                "categoria": "Hardware",
                "prioridade": "Alta",
                "status": "Aberto",
                "tecnico": "Rafael Costa",
                "agendado_para": format_iso(today_base + timedelta(hours=3)),
                "duracao_minutos": 60,
                "criado_em": format_iso(base_now - timedelta(hours=1)),
            },
            {
                "titulo": "Provisionamento de acesso MFA e licença Microsoft 365",
                "descricao": "Integração de nova analista de compras com autenticação em dois fatores.",
                "solicitante": "Beatriz Nogueira",
                "setor": "RH",
                "categoria": "Acessos/Segurança",
                "prioridade": "Média",
                "status": "Aguardando Cliente",
                "tecnico": "Fernanda Lima",
                "agendado_para": format_iso(tomorrow_base + timedelta(hours=1)),
                "duracao_minutos": 45,
                "criado_em": format_iso(base_now - timedelta(hours=3)),
            },
            {
                "titulo": "Instalação de cliente PostgreSQL e DBeaver na máquina do BI",
                "descricao": "Configuração de drivers JDBC e acesso somente leitura ao banco analítico.",
                "solicitante": "Lucas Ferreira",
                "setor": "Dados & BI",
                "categoria": "Software",
                "prioridade": "Baixa",
                "status": "Aberto",
                "tecnico": "Ana Souza",
                "agendado_para": format_iso(tomorrow_base + timedelta(hours=3)),
                "duracao_minutos": 60,
                "criado_em": format_iso(base_now - timedelta(hours=4)),
            },
            {
                "titulo": "Manutenção preventiva no switch do 3º andar",
                "descricao": "Atualização de firmware e reorganização do patch panel.",
                "solicitante": "Patrícia Gomes",
                "setor": "Operações",
                "categoria": "Infraestrutura",
                "prioridade": "Alta",
                "status": "Concluído",
                "tecnico": "Carlos Mendes",
                "agendado_para": format_iso(base_now - timedelta(hours=5)),
                "duracao_minutos": 60,
                "criado_em": format_iso(base_now - timedelta(hours=6)),
                "resolvido_em": format_iso(base_now - timedelta(hours=4)),
            },
            {
                "titulo": "Configuração de impressora fiscal no balcão de expedição",
                "descricao": "Impressora perdendo fila após reinicialização do spooler Windows.",
                "solicitante": "Thiago Barros",
                "setor": "Logística",
                "categoria": "Hardware",
                "prioridade": "Média",
                "status": "Concluído",
                "tecnico": "Rafael Costa",
                "agendado_para": None,
                "duracao_minutos": 60,
                "criado_em": format_iso(base_now - timedelta(hours=15)),
                "resolvido_em": format_iso(base_now - timedelta(hours=1)),
            },
        ]

        for sample in samples:
            self.create_ticket(sample)

    def _serialize_row(self, row: sqlite3.Row, reference_time: datetime | None = None) -> dict[str, Any]:
        item = dict(row)
        sla = compute_sla_details(
            prioridade=item["prioridade"],
            status=item["status"],
            sla_limite_iso=item["sla_limite"],
            resolvido_em_iso=item["resolvido_em"],
            reference_time=reference_time,
        )
        item.update(sla)

        if item["agendado_para"]:
            start_dt = parse_iso_datetime(item["agendado_para"], "agendado_para")
            end_dt = start_dt + timedelta(minutes=int(item["duracao_minutos"] or 60))
            item["agendamento_fim"] = format_iso(end_dt)
        else:
            item["agendamento_fim"] = None

        return item

    def _validate_and_normalize_payload(
        self,
        payload: dict[str, Any],
        existing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValidationError("O corpo da requisição deve ser um objeto JSON válido.")

        def pick(key: str, default: Any = None) -> Any:
            if key in payload:
                return payload[key]
            if existing is not None:
                return existing.get(key, default)
            return default

        titulo = str(pick("titulo", "") or "").strip()
        if len(titulo) < 3:
            raise ValidationError("O campo 'titulo' é obrigatório e deve ter pelo menos 3 caracteres.")

        solicitante = str(pick("solicitante", "") or "").strip()
        if len(solicitante) < 2:
            raise ValidationError("O campo 'solicitante' é obrigatório e deve ter pelo menos 2 caracteres.")

        descricao = str(pick("descricao", "") or "").strip()
        setor = str(pick("setor", "Operações") or "Operações").strip() or "Operações"
        categoria = str(pick("categoria", "Suporte Geral") or "Suporte Geral").strip() or "Suporte Geral"
        if categoria not in VALID_CATEGORIES:
            raise ValidationError(
                f"Categoria inválida: '{categoria}'. Valores aceitos: {', '.join(VALID_CATEGORIES)}."
            )

        prioridade = str(pick("prioridade", "Média") or "Média").strip()
        if prioridade not in SLA_HOURS_BY_PRIORITY:
            raise ValidationError(
                f"Prioridade inválida: '{prioridade}'. Valores aceitos: {', '.join(VALID_PRIORITIES)}."
            )

        status = str(pick("status", "Aberto") or "Aberto").strip()
        if status not in VALID_STATUSES:
            raise ValidationError(
                f"Status inválido: '{status}'. Valores aceitos: {', '.join(VALID_STATUSES)}."
            )

        if existing is not None:
            current_status = existing["status"]
            allowed = ALLOWED_STATUS_TRANSITIONS.get(current_status, set())
            if status not in allowed:
                raise InvalidTransitionError(
                    f"Transição de status inválida: não é permitido mudar de '{current_status}' para '{status}'."
                )

        raw_tecnico = pick("tecnico", None)
        tecnico = str(raw_tecnico).strip() if raw_tecnico is not None and str(raw_tecnico).strip() else None

        raw_agendado = pick("agendado_para", None)
        if raw_agendado is not None and str(raw_agendado).strip():
            agendado_dt = parse_iso_datetime(str(raw_agendado), "agendado_para")
            agendado_para: str | None = format_iso(agendado_dt)
        else:
            agendado_para = None

        raw_duracao = pick("duracao_minutos", 60)
        try:
            duracao_minutos = int(raw_duracao if raw_duracao is not None else 60)
        except (TypeError, ValueError) as exc:
            raise ValidationError("O campo 'duracao_minutos' deve ser um número inteiro.") from exc

        if duracao_minutos < 15 or duracao_minutos > 480:
            raise ValidationError("O campo 'duracao_minutos' deve estar entre 15 e 480 minutos.")

        if agendado_para and not tecnico:
            raise ValidationError("Informe o técnico responsável ('tecnico') ao agendar um atendimento.")

        return {
            "titulo": titulo,
            "descricao": descricao,
            "solicitante": solicitante,
            "setor": setor,
            "categoria": categoria,
            "prioridade": prioridade,
            "status": status,
            "tecnico": tecnico,
            "agendado_para": agendado_para,
            "duracao_minutos": duracao_minutos,
        }

    def _check_schedule_conflict(
        self,
        conn: sqlite3.Connection,
        tecnico: str | None,
        agendado_para: str | None,
        duracao_minutos: int,
        status: str,
        exclude_ticket_id: int | None = None,
    ) -> None:
        """Valida se o intervalo do atendimento colide com outro agendamento ativo do mesmo técnico."""
        if not tecnico or not agendado_para or status in CLOSED_STATUSES:
            return

        new_start = parse_iso_datetime(agendado_para, "agendado_para")
        new_end = new_start + timedelta(minutes=duracao_minutos)

        query = """
            SELECT id, codigo, titulo, tecnico, agendado_para, duracao_minutos, status
            FROM tickets
            WHERE LOWER(TRIM(tecnico)) = LOWER(TRIM(?))
              AND agendado_para IS NOT NULL
              AND status NOT IN ('Concluído', 'Cancelado')
        """
        params: list[Any] = [tecnico]
        if exclude_ticket_id is not None:
            query += " AND id != ?"
            params.append(exclude_ticket_id)

        rows = conn.execute(query, params).fetchall()
        for row in rows:
            existing_start = parse_iso_datetime(row["agendado_para"], "agendado_para")
            existing_end = existing_start + timedelta(minutes=int(row["duracao_minutos"] or 60))

            if new_start < existing_end and existing_start < new_end:
                conflict_info = {
                    "ticket_id": row["id"],
                    "codigo": row["codigo"],
                    "titulo": row["titulo"],
                    "tecnico": row["tecnico"],
                    "inicio": format_iso(existing_start),
                    "fim": format_iso(existing_end),
                }
                raise ScheduleConflictError(
                    (
                        f"Conflito de agenda: o técnico '{row['tecnico']}' já possui o atendimento "
                        f"{row['codigo']} ({row['titulo']}) entre "
                        f"{existing_start.strftime('%d/%m/%Y %H:%M')} e {existing_end.strftime('%H:%M')}."
                    ),
                    conflict=conflict_info,
                )

    def create_ticket(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Cria um novo chamado calculando SLA e validando conflitos de agenda."""
        data = self._validate_and_normalize_payload(payload, existing=None)

        if "criado_em" in payload and payload["criado_em"]:
            criado_dt = parse_iso_datetime(str(payload["criado_em"]), "criado_em")
        else:
            criado_dt = now_local()

        criado_em = format_iso(criado_dt)
        sla_limite = format_iso(calculate_sla_deadline(data["prioridade"], criado_dt))

        resolvido_em: str | None = None
        if data["status"] == "Concluído":
            if "resolvido_em" in payload and payload["resolvido_em"]:
                resolvido_em = format_iso(parse_iso_datetime(str(payload["resolvido_em"]), "resolvido_em"))
            else:
                resolvido_em = format_iso(now_local())

        with self._connection() as conn:
            self._check_schedule_conflict(
                conn=conn,
                tecnico=data["tecnico"],
                agendado_para=data["agendado_para"],
                duracao_minutos=data["duracao_minutos"],
                status=data["status"],
                exclude_ticket_id=None,
            )

            cursor = conn.execute(
                """
                INSERT INTO tickets (
                    titulo, descricao, solicitante, setor, categoria, prioridade, status,
                    tecnico, agendado_para, duracao_minutos,
                    criado_em, atualizado_em, sla_limite, resolvido_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["titulo"],
                    data["descricao"],
                    data["solicitante"],
                    data["setor"],
                    data["categoria"],
                    data["prioridade"],
                    data["status"],
                    data["tecnico"],
                    data["agendado_para"],
                    data["duracao_minutos"],
                    criado_em,
                    criado_em,
                    sla_limite,
                    resolvido_em,
                ),
            )
            ticket_id = int(cursor.lastrowid)
            codigo = f"HD-{ticket_id:04d}"
            conn.execute("UPDATE tickets SET codigo = ? WHERE id = ?", (codigo, ticket_id))
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            return self._serialize_row(row)

    def get_ticket(self, ticket_id: int) -> dict[str, Any]:
        """Obtém um chamado pelo ID numérico."""
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Chamado #{ticket_id} não encontrado.")
            return self._serialize_row(row)

    def list_tickets(
        self,
        status: str | None = None,
        prioridade: str | None = None,
        tecnico: str | None = None,
        categoria: str | None = None,
        q: str | None = None,
        somente_agendados: bool = False,
        sla_status: str | None = None,
    ) -> list[dict[str, Any]]:
        """Lista chamados com suporte a múltiplos filtros."""
        clauses: list[str] = []
        params: list[Any] = []

        if status:
            clauses.append("status = ?")
            params.append(status)
        if prioridade:
            clauses.append("prioridade = ?")
            params.append(prioridade)
        if tecnico:
            clauses.append("LOWER(TRIM(COALESCE(tecnico, ''))) = LOWER(TRIM(?))")
            params.append(tecnico)
        if categoria:
            clauses.append("categoria = ?")
            params.append(categoria)
        if somente_agendados:
            clauses.append("agendado_para IS NOT NULL")
        if q:
            like = f"%{q.strip()}%"
            clauses.append(
                "(codigo LIKE ? OR titulo LIKE ? OR descricao LIKE ? OR solicitante LIKE ? OR setor LIKE ? OR COALESCE(tecnico, '') LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM tickets
            {where_sql}
            ORDER BY
                CASE status
                    WHEN 'Aberto' THEN 1
                    WHEN 'Em Andamento' THEN 2
                    WHEN 'Aguardando Cliente' THEN 3
                    WHEN 'Concluído' THEN 4
                    ELSE 5
                END,
                CASE prioridade
                    WHEN 'Crítica' THEN 1
                    WHEN 'Alta' THEN 2
                    WHEN 'Média' THEN 3
                    ELSE 4
                END,
                criado_em DESC
        """
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
            tickets = [self._serialize_row(row) for row in rows]

        if sla_status:
            tickets = [t for t in tickets if t["sla_status"] == sla_status]

        return tickets

    def update_ticket(self, ticket_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Atualiza um chamado existente (parcial ou completo) com validação de transição e agenda."""
        with self._connection() as conn:
            existing_row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            if existing_row is None:
                raise NotFoundError(f"Chamado #{ticket_id} não encontrado.")
            existing = dict(existing_row)

            data = self._validate_and_normalize_payload(payload, existing=existing)

            criado_dt = parse_iso_datetime(existing["criado_em"], "criado_em")
            sla_limite = format_iso(calculate_sla_deadline(data["prioridade"], criado_dt))
            atualizado_em = format_iso(now_local())

            resolvido_em = existing["resolvido_em"]
            if data["status"] == "Concluído" and existing["status"] != "Concluído":
                resolvido_em = atualizado_em
            elif data["status"] != "Concluído":
                resolvido_em = None

            self._check_schedule_conflict(
                conn=conn,
                tecnico=data["tecnico"],
                agendado_para=data["agendado_para"],
                duracao_minutos=data["duracao_minutos"],
                status=data["status"],
                exclude_ticket_id=ticket_id,
            )

            conn.execute(
                """
                UPDATE tickets
                SET titulo = ?, descricao = ?, solicitante = ?, setor = ?, categoria = ?,
                    prioridade = ?, status = ?, tecnico = ?, agendado_para = ?,
                    duracao_minutos = ?, atualizado_em = ?, sla_limite = ?, resolvido_em = ?
                WHERE id = ?
                """,
                (
                    data["titulo"],
                    data["descricao"],
                    data["solicitante"],
                    data["setor"],
                    data["categoria"],
                    data["prioridade"],
                    data["status"],
                    data["tecnico"],
                    data["agendado_para"],
                    data["duracao_minutos"],
                    atualizado_em,
                    sla_limite,
                    resolvido_em,
                    ticket_id,
                ),
            )
            updated_row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            return self._serialize_row(updated_row)

    def transition_status(self, ticket_id: int, new_status: str) -> dict[str, Any]:
        """Atualiza exclusivamente o status de um chamado respeitando a máquina de estados."""
        if not isinstance(new_status, str) or not new_status.strip():
            raise ValidationError("Informe o campo 'status' para atualizar a situação do chamado.")
        return self.update_ticket(ticket_id, {"status": new_status.strip()})

    def delete_ticket(self, ticket_id: int) -> dict[str, Any]:
        """Remove um chamado pelo ID e retorna o registro excluído."""
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Chamado #{ticket_id} não encontrado.")
            serialized = self._serialize_row(row)
            conn.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))
            return serialized

    def list_appointments(
        self,
        tecnico: str | None = None,
        data: str | None = None,
        incluir_encerrados: bool = False,
    ) -> list[dict[str, Any]]:
        """Lista atendimentos agendados ordenados cronologicamente."""
        clauses = ["agendado_para IS NOT NULL"]
        params: list[Any] = []

        if not incluir_encerrados:
            clauses.append("status NOT IN ('Concluído', 'Cancelado')")
        if tecnico:
            clauses.append("LOWER(TRIM(COALESCE(tecnico, ''))) = LOWER(TRIM(?))")
            params.append(tecnico)
        if data:
            clauses.append("agendado_para LIKE ?")
            params.append(f"{data.strip()}%")

        sql = f"""
            SELECT * FROM tickets
            WHERE {' AND '.join(clauses)}
            ORDER BY agendado_para ASC
        """
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._serialize_row(row) for row in rows]

    def get_metrics(self) -> dict[str, Any]:
        """Calcula indicadores operacionais (KPIs), cumprimento de SLA e carga por técnico."""
        tickets = self.list_tickets()
        total = len(tickets)

        by_status = {status: 0 for status in VALID_STATUSES}
        by_priority = {priority: 0 for priority in VALID_PRIORITIES}
        by_technician: dict[str, dict[str, int]] = {
            tech: {"ativos": 0, "agendados": 0, "concluidos": 0}
            for tech in DEFAULT_TECHNICIANS
        }

        ativos = 0
        agendados_ativos = 0
        sla_vencidos = 0
        sla_em_atencao = 0
        sla_avaliados = 0
        sla_cumpridos = 0

        for ticket in tickets:
            st = ticket["status"]
            pr = ticket["prioridade"]
            if st in by_status:
                by_status[st] += 1
            if pr in by_priority:
                by_priority[pr] += 1

            is_active = st not in CLOSED_STATUSES
            if is_active:
                ativos += 1
                if ticket["agendado_para"]:
                    agendados_ativos += 1

            if ticket["sla_status"] == "Vencido":
                sla_vencidos += 1
            elif ticket["sla_status"] == "Em Atenção":
                sla_em_atencao += 1

            if ticket["sla_cumprido"] is not None:
                sla_avaliados += 1
                if ticket["sla_cumprido"]:
                    sla_cumpridos += 1

            tech = ticket.get("tecnico")
            if tech:
                if tech not in by_technician:
                    by_technician[tech] = {"ativos": 0, "agendados": 0, "concluidos": 0}
                if is_active:
                    by_technician[tech]["ativos"] += 1
                    if ticket["agendado_para"]:
                        by_technician[tech]["agendados"] += 1
                elif st == "Concluído":
                    by_technician[tech]["concluidos"] += 1

        taxa_sla = round((sla_cumpridos / sla_avaliados) * 100, 1) if sla_avaliados > 0 else 100.0

        return {
            "total_chamados": total,
            "chamados_ativos": ativos,
            "agendamentos_ativos": agendados_ativos,
            "sla_vencidos": sla_vencidos,
            "sla_em_atencao": sla_em_atencao,
            "taxa_cumprimento_sla": taxa_sla,
            "por_status": by_status,
            "por_prioridade": by_priority,
            "por_tecnico": by_technician,
            "regras_sla_horas": dict(SLA_HOURS_BY_PRIORITY),
            "atualizado_em": format_iso(now_local()),
        }
