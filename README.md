# HelpDesk & Agendamentos API

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Zero Dependencies](https://img.shields.io/badge/Dependências-Zero%20(Stdlib)-10B981?style=for-the-badge)
![SQLite](https://img.shields.io/badge/Banco-SQLite-003B57?style=for-the-badge&logo=sqlite&logoColor=white)
![OpenAPI 3.0](https://img.shields.io/badge/OpenAPI-3.0%20%2F%20Swagger-85EA2D?style=for-the-badge&logo=swagger&logoColor=black)
![GitHub Pages](https://img.shields.io/badge/Demo%20Online-GitHub%20Pages-222222?style=for-the-badge&logo=github)

**Sistema de Chamados de TI com cálculo automático de SLA, validação anti-conflito de agendamentos técnicos (HTTP 409), documentação Swagger UI e Painel Web interativo.**

🔗 **Demo Interativa Online (GitHub Pages):** https://rafel057.github.io/helpdesk-agendamentos-api/

---

## Visão Geral

O **HelpDesk & Agendamentos API** foi projetado com arquitetura limpa usando **exclusivamente a biblioteca padrão do Python** (`http.server`, `sqlite3`, `json`, `urllib`, `datetime`, `unittest`). Isso garante execução imediata em qualquer máquina com Python 3.10+ sem necessidade de instalar pacotes externos.

### Principais Funcionalidades

- **CRUD Completo de Chamados** com persistência em SQLite, código sequencial (`HD-0001`), busca textual e múltiplos filtros.
- **Cálculo Automático de SLA por Prioridade**:
  | Prioridade | Prazo SLA |
  | :--- | :--- |
  | **Crítica** | `2 horas` |
  | **Alta** | `4 horas` |
  | **Média** | `12 horas` |
  | **Baixa** | `24 horas` |
  - Recálculo automático ao alterar prioridade e classificação dinâmica em tempo real (`No Prazo`, `Em Atenção`, `Vencido`, `Concluído no Prazo`, `Concluído em Atraso`, `Cancelado`).
- **Validação Anti-Conflito de Agenda (HTTP 409 Conflict)**:
  - Impede que um mesmo técnico tenha dois atendimentos ativos sobrepostos no intervalo `[início, fim)`.
  - Permite atendimentos consecutivos (ex.: `10:00–11:00` e `11:00–12:00`), atendimentos simultâneos com técnicos diferentes e reutilização de horários de chamados concluídos ou cancelados.
- **Máquina de Estados de Status (HTTP 422)**:
  - Controla transições válidas entre `Aberto`, `Em Andamento`, `Aguardando Cliente`, `Concluído` e `Cancelado`, registrando automaticamente `resolvido_em`.
- **Painel Web Híbrido (Ao Vivo + Modo Demo Local)**:
  - Quando executado localmente com `python app.py`, conecta-se diretamente à API REST Python + SQLite.
  - Quando hospedado estaticamente no GitHub Pages (`docs/`), detecta automaticamente a ausência da API e ativa o **Modo Demo Local (`localStorage`)** com os mesmos cálculos de SLA, bloqueio anti-conflito e KPIs.
- **Documentação Interativa OpenAPI 3.0 / Swagger UI** servida em `/docs` e `/api/openapi.json`.

---

## Estrutura do Projeto

```text
helpdesk-agendamentos-api/
├── app.py              # Servidor HTTP REST, OpenAPI 3.0, Swagger UI (/docs) e static server
├── database.py         # Persistência SQLite, regras de SLA, transições e anti-conflito
├── docs/               # Painel Web (também publicado no GitHub Pages)
│   ├── index.html
│   ├── styles.css
│   └── app.js          # Auto-detecção API Python ao vivo vs Modo Demo Local (localStorage)
├── tests/
│   └── test_api.py     # Suíte unittest cobrindo CRUD, SLA, conflito 409, status e métricas
├── .gitignore
└── README.md
```

---

## Como Executar Localmente

### 1. Subir o servidor REST + Painel Web

```bash
python app.py
```

Após iniciar, acesse:

- **Painel Web:** http://127.0.0.1:8000/
- **Swagger UI (Interativo):** http://127.0.0.1:8000/docs
- **Contrato OpenAPI JSON:** http://127.0.0.1:8000/api/openapi.json

> Opções de linha de comando disponíveis:
> `python app.py --host 0.0.0.0 --port 8080 --db meus_chamados.db --no-seed`

### 2. Executar os Testes Automatizados

```bash
python -m unittest discover -s tests -v
```

---

## Endpoints da API REST

| Método | Rota | Descrição | Códigos HTTP |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/health` | Status da API, regras de SLA e transições permitidas | `200` |
| `GET` | `/api/tickets` | Lista chamados (filtros: `status`, `prioridade`, `tecnico`, `categoria`, `q`, `somente_agendados`, `sla_status`) | `200` |
| `POST` | `/api/tickets` | Cria chamado com cálculo automático de SLA e proteção anti-conflito | `201`, `400`, `409` |
| `GET` | `/api/tickets/{id}` | Retorna os detalhes de um chamado específico | `200`, `404` |
| `PUT` / `PATCH` | `/api/tickets/{id}` | Atualiza chamado (recalcula SLA e valida conflitos/status) | `200`, `400`, `404`, `409`, `422` |
| `PATCH` | `/api/tickets/{id}/status` | Atualiza apenas o status validando a máquina de estados | `200`, `400`, `404`, `422` |
| `DELETE` | `/api/tickets/{id}` | Remove um chamado da base SQLite | `200`, `404` |
| `GET` | `/api/agendamentos` | Lista atendimentos agendados ordenados cronologicamente (`tecnico`, `data`, `incluir_encerrados`) | `200` |
| `GET` | `/api/metrics` | Retorna KPIs, taxa de cumprimento de SLA e carga por técnico | `200` |
| `GET` | `/api/openapi.json` | Especificação OpenAPI 3.0.3 | `200` |
| `GET` | `/docs` | Interface interativa Swagger UI | `200` |

---

## Exemplos com `curl`

### Listar chamados ativos com prioridade Crítica

```bash
curl "http://127.0.0.1:8000/api/tickets?prioridade=Cr%C3%ADtica"
```

### Criar um chamado com agendamento técnico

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

### Testar bloqueio anti-conflito (retorna `HTTP 409 Conflict`)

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

Exemplo de resposta `409 Conflict`:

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

### Consultar métricas e cumprimento de SLA

```bash
curl http://127.0.0.1:8000/api/metrics
```
