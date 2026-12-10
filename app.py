"""Servidor HTTP REST + Painel Web + Swagger UI usando apenas a biblioteca padrão do Python."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from database import (
    ALLOWED_STATUS_TRANSITIONS,
    DEFAULT_TECHNICIANS,
    SLA_HOURS_BY_PRIORITY,
    VALID_CATEGORIES,
    VALID_PRIORITIES,
    VALID_STATUSES,
    HelpDeskDatabase,
    InvalidTransitionError,
    NotFoundError,
    ScheduleConflictError,
    ValidationError,
)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DOCS_DIR = BASE_DIR / "docs"
DEFAULT_DB_PATH = BASE_DIR / "helpdesk.db"

TICKET_ID_RE = re.compile(r"^/api/tickets/(\d+)$")
TICKET_STATUS_RE = re.compile(r"^/api/tickets/(\d+)/status$")

SWAGGER_HTML = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Swagger UI — HelpDesk &amp; Agendamentos API</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css" />
  <style>
    body { margin: 0; background: #0f172a; font-family: system-ui, -apple-system, sans-serif; }
    .topbar-custom {
      display: flex; align-items: center; justify-content: space-between;
      padding: 12px 24px; background: #1e293b; border-bottom: 1px solid #334155; color: #f8fafc;
    }
    .topbar-custom a {
      color: #38bdf8; text-decoration: none; font-weight: 600; font-size: 0.9rem;
      padding: 6px 12px; border: 1px solid #38bdf8; border-radius: 6px;
    }
    .topbar-custom a:hover { background: rgba(56, 189, 248, 0.12); }
    #swagger-ui { background: #ffffff; min-height: calc(100vh - 56px); }
  </style>
</head>
<body>
  <div class="topbar-custom">
    <strong>HelpDesk &amp; Agendamentos API — Documentação Interativa (OpenAPI 3.0)</strong>
    <a href="/">← Voltar ao Painel Web</a>
  </div>
  <div id="swagger-ui"></div>
  <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
  <script>
    window.onload = function () {
      window.ui = SwaggerUIBundle({
        url: '/api/openapi.json',
        dom_id: '#swagger-ui',
        deepLinking: true,
        displayRequestDuration: true,
        presets: [SwaggerUIBundle.presets.apis]
      });
    };
  </script>
</body>
</html>
"""


def build_openapi_spec() -> dict[str, Any]:
    """Constrói a especificação OpenAPI 3.0.3 da API em português."""
    ticket_schema = {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 1},
            "codigo": {"type": "string", "example": "HD-0001"},
            "titulo": {"type": "string", "example": "Queda do link VPN corporativo"},
            "descricao": {"type": "string", "example": "Usuários remotos sem acesso ao ERP."},
            "solicitante": {"type": "string", "example": "Mariana Alves"},
            "setor": {"type": "string", "example": "Financeiro"},
            "categoria": {"type": "string", "enum": list(VALID_CATEGORIES)},
            "prioridade": {"type": "string", "enum": list(VALID_PRIORITIES)},
            "status": {"type": "string", "enum": list(VALID_STATUSES)},
            "tecnico": {"type": "string", "nullable": True, "example": "Carlos Mendes"},
            "agendado_para": {"type": "string", "format": "date-time", "nullable": True, "example": "2026-12-11T10:00:00"},
            "agendamento_fim": {"type": "string", "format": "date-time", "nullable": True, "example": "2026-12-11T11:00:00"},
            "duracao_minutos": {"type": "integer", "example": 60, "minimum": 15, "maximum": 480},
            "criado_em": {"type": "string", "format": "date-time"},
            "atualizado_em": {"type": "string", "format": "date-time"},
            "sla_limite": {"type": "string", "format": "date-time"},
            "resolvido_em": {"type": "string", "format": "date-time", "nullable": True},
            "sla_horas": {"type": "integer", "example": 2},
            "sla_status": {"type": "string", "example": "No Prazo"},
            "sla_cumprido": {"type": "boolean", "nullable": True},
            "sla_restante_minutos": {"type": "integer", "nullable": True},
        },
    }

    ticket_input = {
        "type": "object",
        "required": ["titulo", "solicitante"],
        "properties": {
            "titulo": {"type": "string", "minLength": 3, "example": "Troca de switch no 2º andar"},
            "descricao": {"type": "string", "example": "Portas PoE sem alimentação."},
            "solicitante": {"type": "string", "minLength": 2, "example": "Lucas Ferreira"},
            "setor": {"type": "string", "default": "Operações"},
            "categoria": {"type": "string", "enum": list(VALID_CATEGORIES), "default": "Suporte Geral"},
            "prioridade": {"type": "string", "enum": list(VALID_PRIORITIES), "default": "Média"},
            "status": {"type": "string", "enum": list(VALID_STATUSES), "default": "Aberto"},
            "tecnico": {"type": "string", "nullable": True, "example": "Ana Souza"},
            "agendado_para": {"type": "string", "nullable": True, "example": "2026-12-11T14:00"},
            "duracao_minutos": {"type": "integer", "default": 60, "minimum": 15, "maximum": 480},
        },
    }

    error_schema = {
        "type": "object",
        "properties": {
            "erro": {"type": "string"},
            "codigo": {"type": "string"},
            "detalhes": {"type": "object", "nullable": True},
        },
    }

    return {
        "openapi": "3.0.3",
        "info": {
            "title": "HelpDesk & Agendamentos API",
            "version": "1.0.0",
            "description": (
                "API REST em Python (biblioteca padrão + SQLite) para gestão de chamados de TI "
                "com cálculo automático de SLA por prioridade (Crítica 2h, Alta 4h, Média 12h, Baixa 24h), "
                "máquina de estados de atendimento e validação anti-conflito de agenda técnica (HTTP 409)."
            ),
        },
        "servers": [{"url": "/", "description": "Servidor local"}],
        "tags": [
            {"name": "Sistema", "description": "Verificação de saúde e metadados"},
            {"name": "Chamados", "description": "Operações CRUD e transição de status de chamados"},
            {"name": "Agendamentos", "description": "Agenda de visitas técnicas com proteção anti-conflito"},
            {"name": "Métricas", "description": "Indicadores de SLA e carga operacional"},
        ],
        "paths": {
            "/api/health": {
                "get": {
                    "tags": ["Sistema"],
                    "summary": "Verificar saúde da API",
                    "responses": {"200": {"description": "Serviço operacional"}},
                }
            },
            "/api/tickets": {
                "get": {
                    "tags": ["Chamados"],
                    "summary": "Listar chamados com filtros",
                    "parameters": [
                        {"name": "status", "in": "query", "schema": {"type": "string", "enum": list(VALID_STATUSES)}},
                        {"name": "prioridade", "in": "query", "schema": {"type": "string", "enum": list(VALID_PRIORITIES)}},
                        {"name": "tecnico", "in": "query", "schema": {"type": "string"}},
                        {"name": "categoria", "in": "query", "schema": {"type": "string", "enum": list(VALID_CATEGORIES)}},
                        {"name": "q", "in": "query", "schema": {"type": "string"}, "description": "Busca textual"},
                        {"name": "somente_agendados", "in": "query", "schema": {"type": "boolean"}},
                        {"name": "sla_status", "in": "query", "schema": {"type": "string"}},
                    ],
                    "responses": {
                        "200": {
                            "description": "Lista de chamados",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "total": {"type": "integer"},
                                            "itens": {"type": "array", "items": {"$ref": "#/components/schemas/Ticket"}},
                                        },
                                    }
                                }
                            },
                        }
                    },
                },
                "post": {
                    "tags": ["Chamados"],
                    "summary": "Criar novo chamado (com SLA automático e anti-conflito)",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/TicketInput"}}},
                    },
                    "responses": {
                        "201": {
                            "description": "Chamado criado com sucesso",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Ticket"}}},
                        },
                        "400": {
                            "description": "Erro de validação",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
                        },
                        "409": {
                            "description": "Conflito de horário na agenda do técnico",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
                        },
                    },
                },
            },
            "/api/tickets/{id}": {
                "get": {
                    "tags": ["Chamados"],
                    "summary": "Consultar chamado por ID",
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {
                        "200": {
                            "description": "Detalhes do chamado",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Ticket"}}},
                        },
                        "404": {"description": "Chamado não encontrado"},
                    },
                },
                "put": {
                    "tags": ["Chamados"],
                    "summary": "Atualizar chamado (completo ou parcial)",
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/TicketInput"}}},
                    },
                    "responses": {
                        "200": {"description": "Chamado atualizado"},
                        "400": {"description": "Dados inválidos"},
                        "404": {"description": "Chamado não encontrado"},
                        "409": {"description": "Conflito de agendamento"},
                        "422": {"description": "Transição de status inválida"},
                    },
                },
                "patch": {
                    "tags": ["Chamados"],
                    "summary": "Atualizar parcialmente um chamado",
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/TicketInput"}}},
                    },
                    "responses": {
                        "200": {"description": "Chamado atualizado"},
                        "409": {"description": "Conflito de agendamento"},
                        "422": {"description": "Transição de status inválida"},
                    },
                },
                "delete": {
                    "tags": ["Chamados"],
                    "summary": "Excluir chamado",
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {
                        "200": {"description": "Chamado removido"},
                        "404": {"description": "Chamado não encontrado"},
                    },
                },
            },
            "/api/tickets/{id}/status": {
                "patch": {
                    "tags": ["Chamados"],
                    "summary": "Alterar status do chamado respeitando o fluxo permitido",
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["status"],
                                    "properties": {"status": {"type": "string", "enum": list(VALID_STATUSES)}},
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {"description": "Status atualizado"},
                        "404": {"description": "Chamado não encontrado"},
                        "422": {"description": "Transição de status inválida"},
                    },
                }
            },
            "/api/agendamentos": {
                "get": {
                    "tags": ["Agendamentos"],
                    "summary": "Listar atendimentos agendados por ordem cronológica",
                    "parameters": [
                        {"name": "tecnico", "in": "query", "schema": {"type": "string"}},
                        {"name": "data", "in": "query", "schema": {"type": "string", "example": "2026-12-11"}},
                        {"name": "incluir_encerrados", "in": "query", "schema": {"type": "boolean"}},
                    ],
                    "responses": {"200": {"description": "Agenda de atendimentos"}},
                }
            },
            "/api/metrics": {
                "get": {
                    "tags": ["Métricas"],
                    "summary": "Obter KPIs de atendimento, cumprimento de SLA e carga por técnico",
                    "responses": {"200": {"description": "Métricas consolidadas"}},
                }
            },
        },
        "components": {
            "schemas": {
                "Ticket": ticket_schema,
                "TicketInput": ticket_input,
                "Error": error_schema,
            }
        },
    }


def _parse_bool(value: str | None) -> bool:
    if not value:
        return False
    return value.strip().lower() in {"1", "true", "sim", "yes", "on"}


class HelpDeskHTTPServer(ThreadingHTTPServer):
    """Servidor HTTP multithread com referência ao repositório SQLite e pasta de arquivos estáticos."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        db: HelpDeskDatabase,
        docs_dir: Path,
    ) -> None:
        self.db = db
        self.docs_dir = docs_dir.resolve()
        self.openapi_spec = build_openapi_spec()
        super().__init__(server_address, HelpDeskRequestHandler)


class HelpDeskRequestHandler(BaseHTTPRequestHandler):
    """Manipulador de rotas REST (/api/*, /docs) e arquivos estáticos (docs/)."""

    server: HelpDeskHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        if os.environ.get("HELPDESK_QUIET_LOGS") == "1":
            return
        super().log_message(format, *args)

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(
        self,
        status: int,
        message: str,
        code: str,
        detalhes: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {"erro": message, "codigo": code}
        if detalhes is not None:
            payload["detalhes"] = detalhes
        self._send_json(status, payload)

    def _read_json_body(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", "0") or "0")
        if content_length <= 0:
            raise ValidationError("O corpo da requisição JSON não pode estar vazio.")
        if content_length > 1_048_576:
            raise ValidationError("O corpo da requisição excede o limite de 1 MB.")

        raw = self.rfile.read(content_length)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("JSON malformado no corpo da requisição.") from exc

        if not isinstance(decoded, dict):
            raise ValidationError("O corpo da requisição deve ser um objeto JSON.")
        return decoded

    def _handle_exception(self, exc: Exception) -> None:
        if isinstance(exc, ValidationError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc), "ERRO_VALIDACAO")
        elif isinstance(exc, InvalidTransitionError):
            self._send_error_json(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc), "TRANSICAO_INVALIDA")
        elif isinstance(exc, NotFoundError):
            self._send_error_json(HTTPStatus.NOT_FOUND, str(exc), "NAO_ENCONTRADO")
        elif isinstance(exc, ScheduleConflictError):
            self._send_error_json(
                HTTPStatus.CONFLICT,
                str(exc),
                "CONFLITO_AGENDA",
                detalhes=exc.conflict,
            )
        else:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "Erro interno ao processar a solicitação.",
                "ERRO_INTERNO",
            )

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        try:
            if path == "/api/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "servico": "HelpDesk & Agendamentos API",
                        "versao": "1.0.0",
                        "banco": "SQLite",
                        "regras_sla_horas": SLA_HOURS_BY_PRIORITY,
                        "tecnicos_padrao": list(DEFAULT_TECHNICIANS),
                        "transicoes_permitidas": {k: sorted(v) for k, v in ALLOWED_STATUS_TRANSITIONS.items()},
                    },
                )
                return

            if path == "/api/openapi.json":
                self._send_json(HTTPStatus.OK, self.server.openapi_spec)
                return

            if path in {"/docs", "/docs/"}:
                self._send_html(HTTPStatus.OK, SWAGGER_HTML)
                return

            if path == "/api/tickets":
                items = self.server.db.list_tickets(
                    status=query.get("status", [None])[0],
                    prioridade=query.get("prioridade", [None])[0],
                    tecnico=query.get("tecnico", [None])[0],
                    categoria=query.get("categoria", [None])[0],
                    q=query.get("q", [None])[0],
                    somente_agendados=_parse_bool(query.get("somente_agendados", [None])[0]),
                    sla_status=query.get("sla_status", [None])[0],
                )
                self._send_json(HTTPStatus.OK, {"total": len(items), "itens": items})
                return

            ticket_match = TICKET_ID_RE.match(path)
            if ticket_match:
                ticket_id = int(ticket_match.group(1))
                ticket = self.server.db.get_ticket(ticket_id)
                self._send_json(HTTPStatus.OK, ticket)
                return

            if path == "/api/agendamentos":
                items = self.server.db.list_appointments(
                    tecnico=query.get("tecnico", [None])[0],
                    data=query.get("data", [None])[0],
                    incluir_encerrados=_parse_bool(query.get("incluir_encerrados", [None])[0]),
                )
                self._send_json(HTTPStatus.OK, {"total": len(items), "itens": items})
                return

            if path == "/api/metrics":
                self._send_json(HTTPStatus.OK, self.server.db.get_metrics())
                return

            if path.startswith("/api/"):
                self._send_error_json(HTTPStatus.NOT_FOUND, f"Endpoint '{path}' não encontrado.", "ROTA_NAO_ENCONTRADA")
                return

            self._serve_static(path)
        except Exception as exc:
            self._handle_exception(exc)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/tickets":
                payload = self._read_json_body()
                created = self.server.db.create_ticket(payload)
                self._send_json(HTTPStatus.CREATED, created)
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, f"Endpoint '{path}' não encontrado.", "ROTA_NAO_ENCONTRADA")
        except Exception as exc:
            self._handle_exception(exc)

    def do_PUT(self) -> None:
        self._handle_update()

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        status_match = TICKET_STATUS_RE.match(path)
        if status_match:
            try:
                ticket_id = int(status_match.group(1))
                payload = self._read_json_body()
                updated = self.server.db.transition_status(ticket_id, payload.get("status", ""))
                self._send_json(HTTPStatus.OK, updated)
            except Exception as exc:
                self._handle_exception(exc)
            return

        self._handle_update()

    def _handle_update(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            ticket_match = TICKET_ID_RE.match(path)
            if ticket_match:
                ticket_id = int(ticket_match.group(1))
                payload = self._read_json_body()
                updated = self.server.db.update_ticket(ticket_id, payload)
                self._send_json(HTTPStatus.OK, updated)
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, f"Endpoint '{path}' não encontrado.", "ROTA_NAO_ENCONTRADA")
        except Exception as exc:
            self._handle_exception(exc)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            ticket_match = TICKET_ID_RE.match(path)
            if ticket_match:
                ticket_id = int(ticket_match.group(1))
                removed = self.server.db.delete_ticket(ticket_id)
                self._send_json(
                    HTTPStatus.OK,
                    {"mensagem": f"Chamado {removed['codigo']} removido com sucesso.", "chamado": removed},
                )
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, f"Endpoint '{path}' não encontrado.", "ROTA_NAO_ENCONTRADA")
        except Exception as exc:
            self._handle_exception(exc)

    def _serve_static(self, raw_path: str) -> None:
        rel_path = "index.html" if raw_path in {"", "/"} else raw_path.lstrip("/")
        candidate = (self.server.docs_dir / rel_path).resolve()

        try:
            candidate.relative_to(self.server.docs_dir)
        except ValueError:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Acesso negado ao caminho solicitado.", "ACESSO_NEGADO")
            return

        if candidate.is_dir():
            candidate = candidate / "index.html"

        if not candidate.exists() or not candidate.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, "Arquivo não encontrado.", "ARQUIVO_NAO_ENCONTRADO")
            return

        content_type, _ = mimetypes.guess_type(str(candidate))
        if content_type is None:
            content_type = "application/octet-stream"
        elif content_type.startswith(("text/", "application/javascript", "application/json")):
            content_type = f"{content_type}; charset=utf-8"

        data = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | Path = DEFAULT_DB_PATH,
    seed: bool = True,
    docs_dir: Path | None = None,
) -> HelpDeskHTTPServer:
    """Instancia o servidor HTTP configurado com SQLite e arquivos estáticos."""
    db = HelpDeskDatabase(db_path=db_path, seed=seed)
    return HelpDeskHTTPServer((host, port), db=db, docs_dir=docs_dir or DEFAULT_DOCS_DIR)


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor HelpDesk & Agendamentos API")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"), help="Host de escuta (padrão: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")), help="Porta HTTP (padrão: 8000)")
    parser.add_argument("--db", default=os.environ.get("HELPDESK_DB", str(DEFAULT_DB_PATH)), help="Caminho do banco SQLite")
    parser.add_argument("--no-seed", action="store_true", help="Inicia o banco vazio sem chamados de exemplo")
    args = parser.parse_args()

    server = create_server(host=args.host, port=args.port, db_path=args.db, seed=not args.no_seed)
    actual_host, actual_port = server.server_address
    print(f"HelpDesk & Agendamentos API em execução em http://{actual_host}:{actual_port}")
    print(f"  • Painel Web:    http://{actual_host}:{actual_port}/")
    print(f"  • Swagger UI:    http://{actual_host}:{actual_port}/docs")
    print(f"  • OpenAPI JSON:  http://{actual_host}:{actual_port}/api/openapi.json")
    print("Pressione Ctrl+C para encerrar.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando servidor...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
