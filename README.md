# HelpDesk & Agendamentos API

API REST e painel web para gestão de chamados de TI com cálculo automático de SLA, máquina de estados para transições de status e validação anti-conflito de agendamentos técnicos (HTTP 409).

Demo publicada no GitHub Pages: https://rafel057.github.io/helpdesk-agendamentos-api/

## Arquitetura e requisitos

O backend foi implementado apenas com a biblioteca padrão do Python 3.10+ (`http.server`, `sqlite3`, `json`, `urllib`, `datetime`, `unittest`), sem dependências externas. O mesmo servidor expõe a API REST, a especificação OpenAPI 3.0.3 (`/api/openapi.json`), o Swagger UI (`/docs`) e os arquivos estáticos do painel web (`docs/`).

Quando o painel é aberto em hospedagem estática (como o GitHub Pages), o frontend detecta automaticamente a indisponibilidade de `/api/tickets` e alterna para o modo **Demo Local** usando `localStorage`, mantendo as mesmas regras de SLA, transições de status e detecção de conflitos de agenda.

## Regras de negócio

### Cálculo de SLA por prioridade

O prazo (`sla_limite`) é calculado na abertura do chamado e recalculado caso a prioridade seja alterada.

| Prioridade | Prazo SLA |
| :--- | :--- |
| Crítica | 2 horas |
| Alta | 4 horas |
| Média | 12 horas |
| Baixa | 24 horas |

Classificações retornadas em `sla_status`: `No Prazo`, `Em Atenção` (últimos 25% do prazo, mínimo de 30 minutos), `Vencido`, `Concluído no Prazo`, `Concluído em Atraso` e `Cancelado`.

### Agenda técnica e bloqueio de conflitos (HTTP 409)

- Um chamado com `agendado_para` exige um `tecnico` atribuído (caso contrário retorna `400 Bad Request`).
- O sistema bloqueia sobreposição no intervalo `[início, fim)` para o mesmo técnico em chamados ativos, retornando `409 Conflict` com os dados do atendimento conflitante.
- Atendimentos consecutivos (ex.: `10:00–11:00` e `11:00–12:00`), paralelos entre técnicos distintos ou em horários liberados por chamados concluídos/cancelados são permitidos.

### Transições de status (HTTP 422)

Fluxo permitido entre `Aberto`, `Em Andamento`, `Aguardando Cliente`, `Concluído` e `Cancelado`:

- Chamados `Concluído` ou `Cancelado` só podem retornar para `Aberto` (reabertura).
- Ao concluir um chamado, `resolvido_em` é preenchido automaticamente; ao reabrir, o campo é limpo.
- Transições fora do fluxo retornam `422 Unprocessable Entity`.

## Estrutura do repositório

```text
helpdesk-agendamentos-api/
├── app.py              # Servidor HTTP REST, OpenAPI 3.0, Swagger UI (/docs) e arquivos estáticos
├── database.py         # Persistência SQLite, regras de SLA, transições e validação anti-conflito
├── docs/               # Painel web (servido localmente e publicado no GitHub Pages)
│   ├── index.html
│   ├── styles.css
│   └── app.js          # Auto-detecção da API Python vs. fallback localStorage
├── tests/
│   └── test_api.py     # Suíte unittest (CRUD, SLA, conflito 409, status 422 e métricas)
├── .gitignore
└── README.md
```

## Execução local

### Iniciar o servidor

```bash
python app.py
```

Endereços padrão:

- Painel web: `http://127.0.0.1:8000/`
- Swagger UI: `http://127.0.0.1:8000/docs`
- OpenAPI JSON: `http://127.0.0.1:8000/api/openapi.json`

Opções de linha de comando:

```bash
python app.py --host 0.0.0.0 --port 8080 --db meus_chamados.db --no-seed
```

### Executar testes

```bash
python -m unittest discover -s tests -v
```

## Endpoints da API

| Método | Rota | Descrição | Códigos HTTP |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/health` | Status da API, regras de SLA e transições permitidas | `200` |
| `GET` | `/api/tickets` | Lista chamados (`status`, `prioridade`, `tecnico`, `categoria`, `q`, `somente_agendados`, `sla_status`) | `200` |
| `POST` | `/api/tickets` | Cria chamado com SLA automático e validação de agenda | `201`, `400`, `409` |
| `GET` | `/api/tickets/{id}` | Consulta um chamado por ID | `200`, `404` |
| `PUT` / `PATCH` | `/api/tickets/{id}` | Atualiza chamado, recalcula SLA e revalida conflitos/status | `200`, `400`, `404`, `409`, `422` |
| `PATCH` | `/api/tickets/{id}/status` | Atualiza somente o status validando o fluxo | `200`, `400`, `404`, `422` |
| `DELETE` | `/api/tickets/{id}` | Remove um chamado do SQLite | `200`, `404` |
| `GET` | `/api/agendamentos` | Lista atendimentos agendados por ordem cronológica (`tecnico`, `data`, `incluir_encerrados`) | `200` |
| `GET` | `/api/metrics` | Retorna KPIs, taxa de cumprimento de SLA e carga por técnico | `200` |
| `GET` | `/api/openapi.json` | Especificação OpenAPI 3.0.3 | `200` |
| `GET` | `/docs` | Interface Swagger UI | `200` |

## Exemplos com curl

### Listar chamados de prioridade Crítica

```bash
curl "http://127.0.0.1:8000/api/tickets?prioridade=Cr%C3%ADtica"
```

### Criar chamado com agendamento técnico

```bash
curl -X POST http://127.0.0.1:8000/api/tickets \
  -H "Content-Type: application/json" \
  -d '{
    "titulo": "Troca de fonte redundante no servidor de arquivos",
    "descricao": "Alarme sonoro na fonte 2 do rack principal.",
    "solicitante": "Roberto Lima",
    "setor": "Infraestrutura",
    "categoria": "Hardware",
    "prioridade": "Crítica",
    "tecnico": "Ana Souza",
    "agendado_para": "2026-12-20T10:00",
    "duracao_minutos": 60
  }'
```

### Validar bloqueio anti-conflito (HTTP 409)

```bash
curl -i -X POST http://127.0.0.1:8000/api/tickets \
  -H "Content-Type: application/json" \
  -d '{
    "titulo": "Instalação de nobreak no setor fiscal",
    "solicitante": "Camila Prado",
    "tecnico": "Ana Souza",
    "agendado_para": "2026-12-20T10:30",
    "duracao_minutos": 45
  }'
```

Resposta `409 Conflict`:

```json
{
  "erro": "Conflito de agenda: o técnico 'Ana Souza' já possui o atendimento HD-0008 (Troca de fonte redundante no servidor de arquivos) entre 20/12/2026 10:00 e 11:00.",
  "codigo": "CONFLITO_AGENDA",
  "detalhes": {
    "ticket_id": 8,
    "codigo": "HD-0008",
    "titulo": "Troca de fonte redundante no servidor de arquivos",
    "tecnico": "Ana Souza",
    "inicio": "2026-12-20T10:00:00",
    "fim": "2026-12-20T11:00:00"
  }
}
```

### Atualizar status de um chamado

```bash
curl -X PATCH http://127.0.0.1:8000/api/tickets/1/status \
  -H "Content-Type: application/json" \
  -d '{"status": "Concluído"}'
```

### Consultar métricas de SLA

```bash
curl http://127.0.0.1:8000/api/metrics
```
