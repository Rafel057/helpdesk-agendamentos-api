(function () {
  "use strict";

  const STORAGE_KEY = "helpdesk_agendamentos_demo_v1";
  const THEME_STORAGE_KEY = "helpdesk_theme_v2";

  const SLA_HOURS_BY_PRIORITY = {
    "Crítica": 2,
    "Alta": 4,
    "Média": 12,
    "Baixa": 24,
  };

  const VALID_STATUSES = [
    "Aberto",
    "Em Andamento",
    "Aguardando Cliente",
    "Concluído",
    "Cancelado",
  ];

  const CLOSED_STATUSES = new Set(["Concluído", "Cancelado"]);

  const ALLOWED_STATUS_TRANSITIONS = {
    "Aberto": ["Aberto", "Em Andamento", "Aguardando Cliente", "Concluído", "Cancelado"],
    "Em Andamento": ["Em Andamento", "Aberto", "Aguardando Cliente", "Concluído", "Cancelado"],
    "Aguardando Cliente": ["Aguardando Cliente", "Em Andamento", "Concluído", "Cancelado"],
    "Concluído": ["Concluído", "Aberto"],
    "Cancelado": ["Cancelado", "Aberto"],
  };

  const DEFAULT_TECHNICIANS = [
    "Ana Souza",
    "Carlos Mendes",
    "Fernanda Lima",
    "Rafael Costa",
  ];

  const state = {
    mode: "detecting", // "live" | "demo"
    tickets: [],
    appointments: [],
    metrics: null,
    activeTab: "chamados",
    editingTicket: null,
    filters: {
      q: "",
      status: "",
      prioridade: "",
      tecnico: "",
      somente_agendados: false,
    },
  };

  /* -------------------- Tema (Dark / Light) -------------------- */

  function getStoredTheme() {
    try {
      const saved = localStorage.getItem(THEME_STORAGE_KEY);
      return saved === "light" ? "light" : "dark";
    } catch (_err) {
      return "dark";
    }
  }

  function applyTheme(theme, persist) {
    const normalized = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", normalized);

    const toggleBtn = document.getElementById("btn-theme-toggle");
    if (toggleBtn) {
      const nextLabel =
        normalized === "dark" ? "Alternar para tema claro" : "Alternar para tema escuro";
      toggleBtn.setAttribute("aria-label", nextLabel);
      toggleBtn.setAttribute("title", nextLabel);
      toggleBtn.setAttribute("aria-pressed", String(normalized === "light"));
    }

    if (persist) {
      try {
        localStorage.setItem(THEME_STORAGE_KEY, normalized);
      } catch (_err) {
        // Ignora indisponibilidade de localStorage
      }
    }
  }

  function toggleTheme() {
    const current = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
    applyTheme(current === "dark" ? "light" : "dark", true);
  }

  /* -------------------- Utilitários de Data e Texto -------------------- */

  function pad(n) {
    return String(n).padStart(2, "0");
  }

  function formatLocalIso(date) {
    return (
      date.getFullYear() +
      "-" +
      pad(date.getMonth() + 1) +
      "-" +
      pad(date.getDate()) +
      "T" +
      pad(date.getHours()) +
      ":" +
      pad(date.getMinutes()) +
      ":" +
      pad(date.getSeconds())
    );
  }

  function parseLocalIso(str) {
    if (!str) return null;
    const cleaned = String(str).trim().replace(" ", "T").replace(/Z$/, "");
    const match = cleaned.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?/);
    if (!match) return null;
    return new Date(
      Number(match[1]),
      Number(match[2]) - 1,
      Number(match[3]),
      Number(match[4]),
      Number(match[5]),
      Number(match[6] || 0),
      0
    );
  }

  function addMinutes(date, minutes) {
    return new Date(date.getTime() + minutes * 60000);
  }

  function addHours(date, hours) {
    return new Date(date.getTime() + hours * 3600000);
  }

  function formatDateTimeBR(isoStr) {
    const dt = parseLocalIso(isoStr);
    if (!dt) return "—";
    return `${pad(dt.getDate())}/${pad(dt.getMonth() + 1)}/${dt.getFullYear()} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  }

  function formatTimeBR(isoStr) {
    const dt = parseLocalIso(isoStr);
    if (!dt) return "—";
    return `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  }

  function formatDateHeadingBR(dateKey) {
    const parts = dateKey.split("-").map(Number);
    const dt = new Date(parts[0], parts[1] - 1, parts[2]);
    return dt.toLocaleDateString("pt-BR", {
      weekday: "long",
      day: "2-digit",
      month: "long",
      year: "numeric",
    });
  }

  function formatMinutesHuman(minutes) {
    if (minutes === null || minutes === undefined) return "—";
    const abs = Math.abs(minutes);
    const h = Math.floor(abs / 60);
    const m = abs % 60;
    const text = h > 0 ? `${h}h ${m}min` : `${m}min`;
    return minutes < 0 ? `Atrasado há ${text}` : `Restam ${text}`;
  }

  function escapeHtml(str) {
    return String(str === null || str === undefined ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function prioritySlug(prioridade) {
    const map = {
      "Crítica": "critica",
      "Alta": "alta",
      "Média": "media",
      "Baixa": "baixa",
    };
    return map[prioridade] || "media";
  }

  function slaBadgeClass(slaStatus) {
    if (slaStatus === "Vencido" || slaStatus === "Concluído em Atraso") return "badge-sla-overdue";
    if (slaStatus === "Em Atenção") return "badge-sla-warn";
    if (slaStatus === "No Prazo" || slaStatus === "Concluído no Prazo") return "badge-sla-ok";
    return "badge-sla-neutral";
  }

  /* -------------------- Engine Local Demo (localStorage) -------------------- */

  function computeSlaDetails(ticket) {
    const now = new Date();
    const slaLimite = parseLocalIso(ticket.sla_limite);
    const slaHoras = SLA_HOURS_BY_PRIORITY[ticket.prioridade] || 12;

    if (ticket.status === "Cancelado") {
      return {
        sla_horas: slaHoras,
        sla_status: "Cancelado",
        sla_cumprido: null,
        sla_restante_minutos: null,
      };
    }

    if (ticket.status === "Concluído") {
      const resolvedDt = ticket.resolvido_em ? parseLocalIso(ticket.resolvido_em) : now;
      const onTime = resolvedDt <= slaLimite;
      const diffMinutes = Math.floor((slaLimite.getTime() - resolvedDt.getTime()) / 60000);
      return {
        sla_horas: slaHoras,
        sla_status: onTime ? "Concluído no Prazo" : "Concluído em Atraso",
        sla_cumprido: onTime,
        sla_restante_minutos: diffMinutes,
      };
    }

    const remainingMs = slaLimite.getTime() - now.getTime();
    const remainingMinutes = Math.floor(remainingMs / 60000);

    if (remainingMs < 0) {
      return {
        sla_horas: slaHoras,
        sla_status: "Vencido",
        sla_cumprido: false,
        sla_restante_minutos: remainingMinutes,
      };
    }

    const warningThreshold = Math.max(30, Math.floor(slaHoras * 60 * 0.25));
    return {
      sla_horas: slaHoras,
      sla_status: remainingMinutes <= warningThreshold ? "Em Atenção" : "No Prazo",
      sla_cumprido: true,
      sla_restante_minutos: remainingMinutes,
    };
  }

  function enrichTicket(raw) {
    const item = Object.assign({}, raw);
    const sla = computeSlaDetails(item);
    Object.assign(item, sla);

    if (item.agendado_para) {
      const start = parseLocalIso(item.agendado_para);
      const end = addMinutes(start, Number(item.duracao_minutos || 60));
      item.agendamento_fim = formatLocalIso(end);
    } else {
      item.agendamento_fim = null;
    }
    return item;
  }

  function createSeedDemoData() {
    const now = new Date();
    now.setSeconds(0, 0);
    const todayBase = new Date(now);
    todayBase.setMinutes(0, 0, 0);

    const tomorrowBase = new Date(now);
    tomorrowBase.setDate(tomorrowBase.getDate() + 1);
    tomorrowBase.setHours(9, 0, 0, 0);

    const rawList = [
      {
        titulo: "Queda do link VPN corporativo na filial Campinas",
        descricao: "Usuários remotos sem acesso ao ERP interno após manutenção de roteador.",
        solicitante: "Mariana Alves",
        setor: "Financeiro",
        categoria: "Rede/VPN",
        prioridade: "Crítica",
        status: "Em Andamento",
        tecnico: "Carlos Mendes",
        agendado_para: formatLocalIso(addHours(todayBase, 1)),
        duracao_minutos: 60,
        criado_em: formatLocalIso(addMinutes(now, -75)),
      },
      {
        titulo: "Servidor de arquivos com disco acima de 95%",
        descricao: "Alerta crítico de armazenamento no volume compartilhado de projetos.",
        solicitante: "Eduardo Rocha",
        setor: "Engenharia",
        categoria: "Infraestrutura",
        prioridade: "Crítica",
        status: "Aberto",
        tecnico: "Ana Souza",
        agendado_para: formatLocalIso(addHours(todayBase, 2)),
        duracao_minutos: 90,
        criado_em: formatLocalIso(addMinutes(now, -140)),
      },
      {
        titulo: "Substituição de SSD e migração de perfil — Estação 14",
        descricao: "Notebook apresenta lentidão severa e falhas de leitura SMART.",
        solicitante: "Juliana Martins",
        setor: "Comercial",
        categoria: "Hardware",
        prioridade: "Alta",
        status: "Aberto",
        tecnico: "Rafael Costa",
        agendado_para: formatLocalIso(addHours(todayBase, 3)),
        duracao_minutos: 60,
        criado_em: formatLocalIso(addHours(now, -1)),
      },
      {
        titulo: "Provisionamento de acesso MFA e licença Microsoft 365",
        descricao: "Integração de nova analista de compras com autenticação em dois fatores.",
        solicitante: "Beatriz Nogueira",
        setor: "RH",
        categoria: "Acessos/Segurança",
        prioridade: "Média",
        status: "Aguardando Cliente",
        tecnico: "Fernanda Lima",
        agendado_para: formatLocalIso(addHours(tomorrowBase, 1)),
        duracao_minutos: 45,
        criado_em: formatLocalIso(addHours(now, -3)),
      },
      {
        titulo: "Instalação de cliente PostgreSQL e DBeaver na máquina do BI",
        descricao: "Configuração de drivers JDBC e acesso somente leitura ao banco analítico.",
        solicitante: "Lucas Ferreira",
        setor: "Dados & BI",
        categoria: "Software",
        prioridade: "Baixa",
        status: "Aberto",
        tecnico: "Ana Souza",
        agendado_para: formatLocalIso(addHours(tomorrowBase, 3)),
        duracao_minutos: 60,
        criado_em: formatLocalIso(addHours(now, -4)),
      },
      {
        titulo: "Manutenção preventiva no switch do 3º andar",
        descricao: "Atualização de firmware e reorganização do patch panel.",
        solicitante: "Patrícia Gomes",
        setor: "Operações",
        categoria: "Infraestrutura",
        prioridade: "Alta",
        status: "Concluído",
        tecnico: "Carlos Mendes",
        agendado_para: formatLocalIso(addHours(now, -5)),
        duracao_minutos: 60,
        criado_em: formatLocalIso(addHours(now, -6)),
        resolvido_em: formatLocalIso(addHours(now, -4)),
      },
      {
        titulo: "Configuração de impressora fiscal no balcão de expedição",
        descricao: "Impressora perdendo fila após reinicialização do spooler Windows.",
        solicitante: "Thiago Barros",
        setor: "Logística",
        categoria: "Hardware",
        prioridade: "Média",
        status: "Concluído",
        tecnico: "Rafael Costa",
        agendado_para: null,
        duracao_minutos: 60,
        criado_em: formatLocalIso(addHours(now, -15)),
        resolvido_em: formatLocalIso(addHours(now, -1)),
      },
    ];

    const records = rawList.map((item, idx) => {
      const id = idx + 1;
      const criadoDt = parseLocalIso(item.criado_em);
      const slaLimite = formatLocalIso(addHours(criadoDt, SLA_HOURS_BY_PRIORITY[item.prioridade]));
      return {
        id: id,
        codigo: `HD-${String(id).padStart(4, "0")}`,
        titulo: item.titulo,
        descricao: item.descricao,
        solicitante: item.solicitante,
        setor: item.setor,
        categoria: item.categoria,
        prioridade: item.prioridade,
        status: item.status,
        tecnico: item.tecnico,
        agendado_para: item.agendado_para,
        duracao_minutos: item.duracao_minutos,
        criado_em: item.criado_em,
        atualizado_em: item.criado_em,
        sla_limite: slaLimite,
        resolvido_em: item.resolvido_em || null,
      };
    });

    return { nextId: records.length + 1, tickets: records };
  }

  const DemoStore = {
    load() {
      try {
        const raw = localStorage.getItem(STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (parsed && Array.isArray(parsed.tickets)) return parsed;
        }
      } catch (_err) {
        // Fallback para seed padrão
      }
      const seeded = createSeedDemoData();
      this.save(seeded);
      return seeded;
    },

    save(db) {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(db));
    },

    reset() {
      const seeded = createSeedDemoData();
      this.save(seeded);
      return seeded;
    },

    validateConflict(tickets, tecnico, agendadoPara, duracaoMinutos, status, excludeId) {
      if (!tecnico || !agendadoPara || CLOSED_STATUSES.has(status)) return;
      const newStart = parseLocalIso(agendadoPara);
      const newEnd = addMinutes(newStart, duracaoMinutos);
      const techNorm = tecnico.trim().toLowerCase();

      for (const t of tickets) {
        if (excludeId !== null && t.id === excludeId) continue;
        if (!t.tecnico || !t.agendado_para || CLOSED_STATUSES.has(t.status)) continue;
        if (t.tecnico.trim().toLowerCase() !== techNorm) continue;

        const exStart = parseLocalIso(t.agendado_para);
        const exEnd = addMinutes(exStart, Number(t.duracao_minutos || 60));

        if (newStart < exEnd && exStart < newEnd) {
          const err = new Error(
            `Conflito de agenda (HTTP 409): o técnico '${t.tecnico}' já possui o atendimento ${t.codigo} (${t.titulo}) entre ${formatDateTimeBR(t.agendado_para)} e ${formatTimeBR(formatLocalIso(exEnd))}.`
          );
          err.status = 409;
          throw err;
        }
      }
    },

    listTickets(filters) {
      const db = this.load();
      let items = db.tickets.map(enrichTicket);

      if (filters.status) items = items.filter((t) => t.status === filters.status);
      if (filters.prioridade) items = items.filter((t) => t.prioridade === filters.prioridade);
      if (filters.tecnico) {
        const techLower = filters.tecnico.toLowerCase();
        items = items.filter((t) => (t.tecnico || "").toLowerCase() === techLower);
      }
      if (filters.somente_agendados) items = items.filter((t) => Boolean(t.agendado_para));
      if (filters.q) {
        const q = filters.q.trim().toLowerCase();
        items = items.filter((t) =>
          [t.codigo, t.titulo, t.descricao, t.solicitante, t.setor, t.tecnico || ""]
            .join(" ")
            .toLowerCase()
            .includes(q)
        );
      }

      const statusOrder = { "Aberto": 1, "Em Andamento": 2, "Aguardando Cliente": 3, "Concluído": 4, "Cancelado": 5 };
      const prioOrder = { "Crítica": 1, "Alta": 2, "Média": 3, "Baixa": 4 };

      items.sort((a, b) => {
        const sDiff = (statusOrder[a.status] || 9) - (statusOrder[b.status] || 9);
        if (sDiff !== 0) return sDiff;
        const pDiff = (prioOrder[a.prioridade] || 9) - (prioOrder[b.prioridade] || 9);
        if (pDiff !== 0) return pDiff;
        return String(b.criado_em).localeCompare(String(a.criado_em));
      });

      return { total: items.length, itens: items };
    },

    listAppointments() {
      const db = this.load();
      const items = db.tickets
        .filter((t) => t.agendado_para && !CLOSED_STATUSES.has(t.status))
        .map(enrichTicket)
        .sort((a, b) => String(a.agendado_para).localeCompare(String(b.agendado_para)));
      return { total: items.length, itens: items };
    },

    createTicket(payload) {
      const db = this.load();
      const titulo = String(payload.titulo || "").trim();
      const solicitante = String(payload.solicitante || "").trim();
      if (titulo.length < 3) throw new Error("O campo 'titulo' é obrigatório e deve ter pelo menos 3 caracteres.");
      if (solicitante.length < 2) throw new Error("O campo 'solicitante' é obrigatório e deve ter pelo menos 2 caracteres.");

      const tecnico = payload.tecnico ? String(payload.tecnico).trim() : null;
      const agendadoPara = payload.agendado_para ? formatLocalIso(parseLocalIso(payload.agendado_para)) : null;
      const duracao = Number(payload.duracao_minutos || 60);
      if (agendadoPara && !tecnico) {
        throw new Error("Informe o técnico responsável ao agendar um atendimento.");
      }

      const status = payload.status || "Aberto";
      const prioridade = payload.prioridade || "Média";
      this.validateConflict(db.tickets, tecnico, agendadoPara, duracao, status, null);

      const now = new Date();
      const criadoEm = formatLocalIso(now);
      const slaLimite = formatLocalIso(addHours(now, SLA_HOURS_BY_PRIORITY[prioridade] || 12));
      const id = db.nextId++;

      const record = {
        id: id,
        codigo: `HD-${String(id).padStart(4, "0")}`,
        titulo: titulo,
        descricao: String(payload.descricao || "").trim(),
        solicitante: solicitante,
        setor: String(payload.setor || "Operações").trim() || "Operações",
        categoria: payload.categoria || "Suporte Geral",
        prioridade: prioridade,
        status: status,
        tecnico: tecnico,
        agendado_para: agendadoPara,
        duracao_minutos: duracao,
        criado_em: criadoEm,
        atualizado_em: criadoEm,
        sla_limite: slaLimite,
        resolvido_em: status === "Concluído" ? criadoEm : null,
      };

      db.tickets.push(record);
      this.save(db);
      return enrichTicket(record);
    },

    updateTicket(id, payload) {
      const db = this.load();
      const index = db.tickets.findIndex((t) => t.id === id);
      if (index === -1) throw new Error(`Chamado #${id} não encontrado.`);

      const current = db.tickets[index];
      const nextStatus = payload.status !== undefined ? payload.status : current.status;
      const allowed = ALLOWED_STATUS_TRANSITIONS[current.status] || [];
      if (!allowed.includes(nextStatus)) {
        throw new Error(`Transição de status inválida: não é permitido mudar de '${current.status}' para '${nextStatus}'.`);
      }

      const titulo = String(payload.titulo !== undefined ? payload.titulo : current.titulo).trim();
      const solicitante = String(payload.solicitante !== undefined ? payload.solicitante : current.solicitante).trim();
      if (titulo.length < 3) throw new Error("O campo 'titulo' deve ter pelo menos 3 caracteres.");
      if (solicitante.length < 2) throw new Error("O campo 'solicitante' deve ter pelo menos 2 caracteres.");

      const tecnico =
        payload.tecnico !== undefined
          ? payload.tecnico
            ? String(payload.tecnico).trim()
            : null
          : current.tecnico;

      const rawAg = payload.agendado_para !== undefined ? payload.agendado_para : current.agendado_para;
      const agendadoPara = rawAg ? formatLocalIso(parseLocalIso(rawAg)) : null;
      const duracao = Number(payload.duracao_minutos !== undefined ? payload.duracao_minutos : current.duracao_minutos);

      if (agendadoPara && !tecnico) {
        throw new Error("Informe o técnico responsável ao agendar um atendimento.");
      }

      this.validateConflict(db.tickets, tecnico, agendadoPara, duracao, nextStatus, id);

      const prioridade = payload.prioridade !== undefined ? payload.prioridade : current.prioridade;
      const criadoDt = parseLocalIso(current.criado_em);
      const slaLimite = formatLocalIso(addHours(criadoDt, SLA_HOURS_BY_PRIORITY[prioridade] || 12));
      const nowIso = formatLocalIso(new Date());

      let resolvidoEm = current.resolvido_em;
      if (nextStatus === "Concluído" && current.status !== "Concluído") {
        resolvidoEm = nowIso;
      } else if (nextStatus !== "Concluído") {
        resolvidoEm = null;
      }

      const updated = Object.assign({}, current, {
        titulo: titulo,
        descricao: payload.descricao !== undefined ? String(payload.descricao || "").trim() : current.descricao,
        solicitante: solicitante,
        setor: payload.setor !== undefined ? String(payload.setor || "Operações").trim() || "Operações" : current.setor,
        categoria: payload.categoria !== undefined ? payload.categoria : current.categoria,
        prioridade: prioridade,
        status: nextStatus,
        tecnico: tecnico,
        agendado_para: agendadoPara,
        duracao_minutos: duracao,
        atualizado_em: nowIso,
        sla_limite: slaLimite,
        resolvido_em: resolvidoEm,
      });

      db.tickets[index] = updated;
      this.save(db);
      return enrichTicket(updated);
    },

    deleteTicket(id) {
      const db = this.load();
      const index = db.tickets.findIndex((t) => t.id === id);
      if (index === -1) throw new Error(`Chamado #${id} não encontrado.`);
      const [removed] = db.tickets.splice(index, 1);
      this.save(db);
      return removed;
    },

    getMetrics() {
      const all = this.listTickets({}).itens;
      const byStatus = {};
      VALID_STATUSES.forEach((s) => (byStatus[s] = 0));
      const byPriority = { "Crítica": 0, "Alta": 0, "Média": 0, "Baixa": 0 };
      const byTech = {};
      DEFAULT_TECHNICIANS.forEach((t) => (byTech[t] = { ativos: 0, agendados: 0, concluidos: 0 }));

      let ativos = 0;
      let agendadosAtivos = 0;
      let slaVencidos = 0;
      let slaAtencao = 0;
      let avaliados = 0;
      let cumpridos = 0;

      for (const ticket of all) {
        byStatus[ticket.status] = (byStatus[ticket.status] || 0) + 1;
        byPriority[ticket.prioridade] = (byPriority[ticket.prioridade] || 0) + 1;

        const isActive = !CLOSED_STATUSES.has(ticket.status);
        if (isActive) {
          ativos++;
          if (ticket.agendado_para) agendadosAtivos++;
        }

        if (ticket.sla_status === "Vencido") slaVencidos++;
        else if (ticket.sla_status === "Em Atenção") slaAtencao++;

        if (ticket.sla_cumprido !== null) {
          avaliados++;
          if (ticket.sla_cumprido) cumpridos++;
        }

        if (ticket.tecnico) {
          if (!byTech[ticket.tecnico]) byTech[ticket.tecnico] = { ativos: 0, agendados: 0, concluidos: 0 };
          if (isActive) {
            byTech[ticket.tecnico].ativos++;
            if (ticket.agendado_para) byTech[ticket.tecnico].agendados++;
          } else if (ticket.status === "Concluído") {
            byTech[ticket.tecnico].concluidos++;
          }
        }
      }

      const taxa = avaliados > 0 ? Math.round((cumpridos / avaliados) * 1000) / 10 : 100.0;

      return {
        total_chamados: all.length,
        chamados_ativos: ativos,
        agendamentos_ativos: agendadosAtivos,
        sla_vencidos: slaVencidos,
        sla_em_atencao: slaAtencao,
        taxa_cumprimento_sla: taxa,
        por_status: byStatus,
        por_prioridade: byPriority,
        por_tecnico: byTech,
      };
    },
  };

  /* -------------------- Camada de Acesso (Live API ou Demo) -------------------- */

  async function detectApiMode() {
    if (window.location.protocol === "file:") {
      return "demo";
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 2000);
    try {
      const response = await fetch("/api/tickets", {
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      clearTimeout(timer);
      const contentType = response.headers.get("content-type") || "";
      if (!response.ok || !contentType.includes("application/json")) {
        return "demo";
      }
      const data = await response.json();
      if (data && Array.isArray(data.itens)) {
        return "live";
      }
      return "demo";
    } catch (_err) {
      clearTimeout(timer);
      return "demo";
    }
  }

  async function apiRequest(url, options) {
    const response = await fetch(url, {
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      ...options,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = new Error(payload.erro || `Erro HTTP ${response.status}`);
      err.status = response.status;
      err.detalhes = payload.detalhes || null;
      throw err;
    }
    return payload;
  }

  const Service = {
    async listTickets(filters) {
      if (state.mode === "demo") {
        return DemoStore.listTickets(filters);
      }
      const params = new URLSearchParams();
      if (filters.status) params.set("status", filters.status);
      if (filters.prioridade) params.set("prioridade", filters.prioridade);
      if (filters.tecnico) params.set("tecnico", filters.tecnico);
      if (filters.q) params.set("q", filters.q);
      if (filters.somente_agendados) params.set("somente_agendados", "true");
      const qs = params.toString();
      return apiRequest(qs ? `/api/tickets?${qs}` : "/api/tickets", { method: "GET" });
    },

    async listAppointments() {
      if (state.mode === "demo") {
        return DemoStore.listAppointments();
      }
      return apiRequest("/api/agendamentos", { method: "GET" });
    },

    async getMetrics() {
      if (state.mode === "demo") {
        return DemoStore.getMetrics();
      }
      return apiRequest("/api/metrics", { method: "GET" });
    },

    async createTicket(payload) {
      if (state.mode === "demo") {
        return DemoStore.createTicket(payload);
      }
      return apiRequest("/api/tickets", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },

    async updateTicket(id, payload) {
      if (state.mode === "demo") {
        return DemoStore.updateTicket(id, payload);
      }
      return apiRequest(`/api/tickets/${id}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
    },

    async transitionStatus(id, status) {
      if (state.mode === "demo") {
        return DemoStore.updateTicket(id, { status: status });
      }
      return apiRequest(`/api/tickets/${id}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status: status }),
      });
    },

    async deleteTicket(id) {
      if (state.mode === "demo") {
        return DemoStore.deleteTicket(id);
      }
      return apiRequest(`/api/tickets/${id}`, { method: "DELETE" });
    },
  };

  /* -------------------- Renderização da Interface -------------------- */

  function showToast(message, type) {
    const container = document.getElementById("toast-container");
    const toast = document.createElement("div");
    toast.className = `toast toast-${type || "info"}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.remove();
    }, 4200);
  }

  function renderModeBadge() {
    const badge = document.getElementById("mode-badge");
    const text = document.getElementById("mode-badge-text");
    const resetBtn = document.getElementById("btn-reset-demo");

    badge.classList.remove("mode-loading", "mode-live", "mode-demo");
    if (state.mode === "live") {
      badge.classList.add("mode-live");
      text.textContent = "API Python";
      badge.title = "Conectado ao backend REST em Python + SQLite";
      resetBtn.classList.add("hidden");
    } else {
      badge.classList.add("mode-demo");
      text.textContent = "Demo Local";
      badge.title = "Ambiente estático com persistência em localStorage e regras de SLA/anti-conflito locais";
      resetBtn.classList.remove("hidden");
    }
  }

  function renderKpis(metrics) {
    if (!metrics) return;
    document.getElementById("kpi-total").textContent = String(metrics.total_chamados);
    document.getElementById("kpi-ativos").textContent = String(metrics.chamados_ativos);
    document.getElementById("kpi-sla-rate").textContent = `${metrics.taxa_cumprimento_sla}%`;

    const alertCount = metrics.sla_vencidos + metrics.sla_em_atencao;
    const alertEl = document.getElementById("kpi-sla-alert");
    alertEl.textContent = String(alertCount);
    alertEl.classList.toggle("kpi-value-alert", alertCount > 0);

    document.getElementById("kpi-sla-alert-sub").textContent =
      `${metrics.sla_vencidos} vencidos · ${metrics.sla_em_atencao} em atenção`;
    document.getElementById("kpi-agendados").textContent = String(metrics.agendamentos_ativos);

    const concluidos = (metrics.por_status && metrics.por_status["Concluído"]) || 0;
    document.getElementById("kpi-total-sub").textContent = `${concluidos} concluídos`;
  }

  function populateTechnicianFilter(metrics) {
    const select = document.getElementById("filter-tecnico");
    const currentVal = select.value;
    const names = new Set(DEFAULT_TECHNICIANS);
    if (metrics && metrics.por_tecnico) {
      Object.keys(metrics.por_tecnico).forEach((name) => names.add(name));
    }

    const sorted = Array.from(names).sort();
    select.innerHTML =
      '<option value="">Todos os técnicos</option>' +
      sorted.map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t)}</option>`).join("");
    select.value = currentVal;
  }

  function renderTicketsTable() {
    const tbody = document.getElementById("tickets-tbody");
    document.getElementById("tab-count-chamados").textContent = String(state.tickets.length);

    if (state.tickets.length === 0) {
      tbody.innerHTML = `
        <tr>
          <td colspan="6" class="empty-state">
            Nenhum chamado encontrado com os filtros atuais.
          </td>
        </tr>`;
      return;
    }

    tbody.innerHTML = state.tickets
      .map((t) => {
        const allowed = ALLOWED_STATUS_TRANSITIONS[t.status] || VALID_STATUSES;
        const statusOptions = VALID_STATUSES.map((st) => {
          const disabled = !allowed.includes(st) ? "disabled" : "";
          const selected = st === t.status ? "selected" : "";
          return `<option value="${escapeHtml(st)}" ${selected} ${disabled}>${escapeHtml(st)}</option>`;
        }).join("");

        const slaHint =
          t.status === "Cancelado"
            ? "SLA suspenso"
            : t.status === "Concluído"
              ? `Resolvido: ${formatDateTimeBR(t.resolvido_em)}`
              : `${formatMinutesHuman(t.sla_restante_minutos)} · Limite ${formatDateTimeBR(t.sla_limite)}`;

        const scheduleBlock = t.agendado_para
          ? `<div class="schedule-time">${formatDateTimeBR(t.agendado_para)} – ${formatTimeBR(t.agendamento_fim)} (${t.duracao_minutos} min)</div>`
          : `<div class="schedule-none">Sem visita agendada</div>`;

        return `
          <tr>
            <td class="ticket-title-cell">
              <div class="ticket-code-row">
                <span class="ticket-code">${escapeHtml(t.codigo)}</span>
                <span class="ticket-cat">${escapeHtml(t.categoria)}</span>
              </div>
              <div class="ticket-title">${escapeHtml(t.titulo)}</div>
              <div class="ticket-meta">${escapeHtml(t.solicitante)} · ${escapeHtml(t.setor)}</div>
            </td>
            <td>
              <span class="badge badge-priority-${prioritySlug(t.prioridade)}">${escapeHtml(t.prioridade)}</span>
              <div class="sla-detail">Meta: ${t.sla_horas}h</div>
            </td>
            <td>
              <select class="status-select-inline" data-action="status" data-id="${t.id}" aria-label="Alterar status de ${escapeHtml(t.codigo)}">
                ${statusOptions}
              </select>
            </td>
            <td>
              <span class="badge ${slaBadgeClass(t.sla_status)}">${escapeHtml(t.sla_status)}</span>
              <div class="sla-detail">${escapeHtml(slaHint)}</div>
            </td>
            <td>
              <div class="schedule-box">
                <span class="schedule-tech">${escapeHtml(t.tecnico || "Não atribuído")}</span>
                ${scheduleBlock}
              </div>
            </td>
            <td class="col-actions">
              <div class="row-actions">
                <button class="btn btn-ghost btn-sm" type="button" data-action="edit" data-id="${t.id}">Editar</button>
                <button class="btn btn-danger-ghost btn-sm" type="button" data-action="delete" data-id="${t.id}">Excluir</button>
              </div>
            </td>
          </tr>`;
      })
      .join("");
  }

  function renderAgenda() {
    const container = document.getElementById("agenda-container");
    document.getElementById("tab-count-agenda").textContent = String(state.appointments.length);

    if (state.appointments.length === 0) {
      container.innerHTML = `
        <div class="panel-card empty-state">
          Nenhum atendimento agendado no momento. Use <strong>Agendar visita</strong> para reservar um horário técnico.
        </div>`;
      return;
    }

    const groups = new Map();
    for (const item of state.appointments) {
      const dateKey = String(item.agendado_para).slice(0, 10);
      if (!groups.has(dateKey)) groups.set(dateKey, []);
      groups.get(dateKey).push(item);
    }

    let html = "";
    for (const [dateKey, items] of groups.entries()) {
      const cards = items
        .map(
          (t) => `
          <article class="agenda-card">
            <div class="agenda-card-top">
              <span class="agenda-slot-pill">${formatTimeBR(t.agendado_para)} – ${formatTimeBR(t.agendamento_fim)} (${t.duracao_minutos} min)</span>
              <span class="badge badge-priority-${prioritySlug(t.prioridade)}">${escapeHtml(t.prioridade)}</span>
            </div>
            <div class="ticket-code-row">
              <span class="ticket-code">${escapeHtml(t.codigo)}</span>
              <span class="badge ${slaBadgeClass(t.sla_status)}">${escapeHtml(t.sla_status)}</span>
            </div>
            <div class="ticket-title">${escapeHtml(t.titulo)}</div>
            <div class="ticket-meta">
              <strong>Técnico:</strong> ${escapeHtml(t.tecnico)}<br />
              <strong>Solicitante:</strong> ${escapeHtml(t.solicitante)} (${escapeHtml(t.setor)})
            </div>
            <div class="row-actions agenda-card-footer">
              <button class="btn btn-ghost btn-sm" type="button" data-action="edit" data-id="${t.id}">Reagendar / Editar</button>
            </div>
          </article>`
        )
        .join("");

      html += `
        <section class="agenda-day-group">
          <h3 class="agenda-day-title">${escapeHtml(formatDateHeadingBR(dateKey))}</h3>
          <div class="agenda-cards">${cards}</div>
        </section>`;
    }

    container.innerHTML = html;
  }

  function renderMetricsPanel(metrics) {
    if (!metrics) return;

    const techContainer = document.getElementById("tech-workload-list");
    const techEntries = Object.entries(metrics.por_tecnico || {});
    const maxActive = Math.max(1, ...techEntries.map(([, stats]) => stats.ativos));

    techContainer.innerHTML = techEntries
      .map(([name, stats]) => {
        const pct = Math.round((stats.ativos / maxActive) * 100);
        return `
          <div class="bar-row">
            <div class="bar-header">
              <strong>${escapeHtml(name)}</strong>
              <span class="muted">${stats.ativos} ativos · ${stats.agendados} agendados · ${stats.concluidos} concluídos</span>
            </div>
            <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
          </div>`;
      })
      .join("");

    const total = Math.max(1, metrics.total_chamados);
    const statusContainer = document.getElementById("status-breakdown");
    statusContainer.innerHTML = Object.entries(metrics.por_status || {})
      .map(([st, count]) => {
        const pct = Math.round((count / total) * 100);
        return `
          <div class="bar-row">
            <div class="bar-header">
              <span>${escapeHtml(st)}</span>
              <strong>${count} (${pct}%)</strong>
            </div>
            <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
          </div>`;
      })
      .join("");

    const prioContainer = document.getElementById("priority-breakdown");
    prioContainer.innerHTML = Object.entries(metrics.por_prioridade || {})
      .map(([pr, count]) => {
        const pct = Math.round((count / total) * 100);
        return `
          <div class="bar-row">
            <div class="bar-header">
              <span>${escapeHtml(pr)}</span>
              <strong>${count} (${pct}%)</strong>
            </div>
            <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
          </div>`;
      })
      .join("");
  }

  /* -------------------- Modal de Chamado -------------------- */

  function updateSlaPreviewTag() {
    const prio = document.getElementById("field-prioridade").value;
    const hours = SLA_HOURS_BY_PRIORITY[prio] || 12;
    document.getElementById("sla-preview-tag").textContent = `SLA: ${hours}h`;
  }

  function updateTechSlotsHint() {
    const tech = document.getElementById("field-tecnico").value;
    const hintBox = document.getElementById("tech-slots-hint");
    if (!tech) {
      hintBox.classList.add("hidden");
      return;
    }

    const editingId = state.editingTicket ? state.editingTicket.id : null;
    const busy = state.appointments.filter(
      (a) => a.tecnico && a.tecnico.toLowerCase() === tech.toLowerCase() && a.id !== editingId
    );

    if (busy.length === 0) {
      hintBox.innerHTML = `<strong>Agenda de ${escapeHtml(tech)}:</strong> nenhum horário ocupado.`;
    } else {
      const list = busy
        .map((b) => `${formatDateTimeBR(b.agendado_para)}–${formatTimeBR(b.agendamento_fim)} (${escapeHtml(b.codigo)})`)
        .join(" · ");
      hintBox.innerHTML = `<strong>Horários ocupados de ${escapeHtml(tech)}:</strong> ${list}`;
    }
    hintBox.classList.remove("hidden");
  }

  function setFormError(message) {
    const box = document.getElementById("form-error");
    if (!message) {
      box.textContent = "";
      box.classList.add("hidden");
      return;
    }
    box.textContent = message;
    box.classList.remove("hidden");
  }

  function openTicketModal(ticket, prefillAppointment) {
    state.editingTicket = ticket || null;
    setFormError("");

    const isEdit = Boolean(ticket);
    document.getElementById("modal-title").textContent = isEdit
      ? `Editar chamado ${ticket.codigo}`
      : prefillAppointment
        ? "Agendar visita técnica"
        : "Novo chamado";

    document.getElementById("field-id").value = isEdit ? String(ticket.id) : "";
    document.getElementById("field-titulo").value = isEdit ? ticket.titulo : "";
    document.getElementById("field-solicitante").value = isEdit ? ticket.solicitante : "";
    document.getElementById("field-setor").value = isEdit ? ticket.setor : "Operações";
    document.getElementById("field-categoria").value = isEdit ? ticket.categoria : "Suporte Geral";
    document.getElementById("field-prioridade").value = isEdit ? ticket.prioridade : "Média";
    document.getElementById("field-tecnico").value = isEdit ? ticket.tecnico || "" : prefillAppointment ? "Ana Souza" : "";
    document.getElementById("field-duracao").value = isEdit ? String(ticket.duracao_minutos || 60) : "60";
    document.getElementById("field-descricao").value = isEdit ? ticket.descricao || "" : "";

    const agField = document.getElementById("field-agendado");
    if (isEdit && ticket.agendado_para) {
      agField.value = String(ticket.agendado_para).slice(0, 16);
    } else if (prefillAppointment) {
      const nextHour = addHours(new Date(), 2);
      nextHour.setMinutes(0, 0, 0);
      agField.value = formatLocalIso(nextHour).slice(0, 16);
    } else {
      agField.value = "";
    }

    const statusSelect = document.getElementById("field-status");
    const allowed = isEdit ? ALLOWED_STATUS_TRANSITIONS[ticket.status] || VALID_STATUSES : VALID_STATUSES;
    statusSelect.innerHTML = VALID_STATUSES.map((st) => {
      const disabled = !allowed.includes(st) ? "disabled" : "";
      const selected = (isEdit ? ticket.status : "Aberto") === st ? "selected" : "";
      return `<option value="${escapeHtml(st)}" ${selected} ${disabled}>${escapeHtml(st)}</option>`;
    }).join("");

    updateSlaPreviewTag();
    updateTechSlotsHint();

    document.getElementById("ticket-modal").classList.remove("hidden");
    document.getElementById("field-titulo").focus();
  }

  function closeTicketModal() {
    document.getElementById("ticket-modal").classList.add("hidden");
    state.editingTicket = null;
  }

  function openApiModal() {
    const banner = document.getElementById("api-live-banner");
    const linkSwagger = document.getElementById("link-swagger");
    const linkOpenApi = document.getElementById("link-openapi");

    if (state.mode === "live") {
      banner.innerHTML =
        "<strong>Backend Python + SQLite conectado.</strong> Os endpoints abaixo podem ser testados no Swagger UI (<code>/docs</code>) ou inspecionados via <code>/api/openapi.json</code>.";
      linkSwagger.classList.remove("disabled-link");
      linkOpenApi.classList.remove("disabled-link");
    } else {
      banner.innerHTML =
        "<strong>Ambiente estático (Demo Local):</strong> sem servidor Python ativo, o painel opera sobre <code>localStorage</code> mantendo as mesmas regras de SLA e bloqueio anti-conflito (HTTP 409). Para usar o banco SQLite e o Swagger UI localmente, execute <code>python app.py</code> e acesse <code>http://127.0.0.1:8000/docs</code>.";
      linkSwagger.classList.add("disabled-link");
      linkOpenApi.classList.add("disabled-link");
    }

    document.getElementById("api-modal").classList.remove("hidden");
  }

  function closeApiModal() {
    document.getElementById("api-modal").classList.add("hidden");
  }

  /* -------------------- Ciclo de Dados e Eventos -------------------- */

  async function refreshAll() {
    try {
      const [ticketsRes, appointmentsRes, metricsRes] = await Promise.all([
        Service.listTickets(state.filters),
        Service.listAppointments(),
        Service.getMetrics(),
      ]);

      state.tickets = ticketsRes.itens || [];
      state.appointments = appointmentsRes.itens || [];
      state.metrics = metricsRes;

      renderKpis(state.metrics);
      populateTechnicianFilter(state.metrics);
      renderTicketsTable();
      renderAgenda();
      renderMetricsPanel(state.metrics);
    } catch (err) {
      showToast(`Erro ao carregar dados: ${err.message}`, "error");
    }
  }

  function bindEvents() {
    // Tabs
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        state.activeTab = target;
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-panel").forEach((panel) => {
          panel.classList.toggle("active", panel.id === `tab-${target}`);
        });
      });
    });

    // Filtros
    let searchTimer = null;
    document.getElementById("filter-q").addEventListener("input", (e) => {
      state.filters.q = e.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(refreshAll, 180);
    });

    document.getElementById("filter-status").addEventListener("change", (e) => {
      state.filters.status = e.target.value;
      refreshAll();
    });

    document.getElementById("filter-prioridade").addEventListener("change", (e) => {
      state.filters.prioridade = e.target.value;
      refreshAll();
    });

    document.getElementById("filter-tecnico").addEventListener("change", (e) => {
      state.filters.tecnico = e.target.value;
      refreshAll();
    });

    document.getElementById("filter-agendados").addEventListener("change", (e) => {
      state.filters.somente_agendados = e.target.checked;
      refreshAll();
    });

    document.getElementById("btn-clear-filters").addEventListener("click", () => {
      state.filters = { q: "", status: "", prioridade: "", tecnico: "", somente_agendados: false };
      document.getElementById("filter-q").value = "";
      document.getElementById("filter-status").value = "";
      document.getElementById("filter-prioridade").value = "";
      document.getElementById("filter-tecnico").value = "";
      document.getElementById("filter-agendados").checked = false;
      refreshAll();
    });

    // Botões principais
    const themeToggleBtn = document.getElementById("btn-theme-toggle");
    if (themeToggleBtn) {
      themeToggleBtn.addEventListener("click", toggleTheme);
    }
    document.getElementById("btn-new-ticket").addEventListener("click", () => openTicketModal(null, false));
    document.getElementById("btn-new-appointment").addEventListener("click", () => openTicketModal(null, true));
    document.getElementById("btn-open-api").addEventListener("click", openApiModal);

    document.getElementById("btn-reset-demo").addEventListener("click", () => {
      if (state.mode !== "demo") return;
      DemoStore.reset();
      showToast("Base de demonstração restaurada.", "info");
      refreshAll();
    });

    // Fechar modais
    document.getElementById("btn-close-ticket-modal").addEventListener("click", closeTicketModal);
    document.getElementById("btn-cancel-ticket").addEventListener("click", closeTicketModal);
    document.getElementById("btn-close-api-modal").addEventListener("click", closeApiModal);

    document.getElementById("ticket-modal").addEventListener("click", (e) => {
      if (e.target.id === "ticket-modal") closeTicketModal();
    });
    document.getElementById("api-modal").addEventListener("click", (e) => {
      if (e.target.id === "api-modal") closeApiModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeTicketModal();
        closeApiModal();
      }
    });

    // Preview SLA e agenda do técnico no modal
    document.getElementById("field-prioridade").addEventListener("change", updateSlaPreviewTag);
    document.getElementById("field-tecnico").addEventListener("change", updateTechSlotsHint);

    // Submissão do formulário de chamado
    document.getElementById("ticket-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      setFormError("");

      const payload = {
        titulo: document.getElementById("field-titulo").value.trim(),
        solicitante: document.getElementById("field-solicitante").value.trim(),
        setor: document.getElementById("field-setor").value.trim() || "Operações",
        categoria: document.getElementById("field-categoria").value,
        prioridade: document.getElementById("field-prioridade").value,
        status: document.getElementById("field-status").value,
        tecnico: document.getElementById("field-tecnico").value || null,
        agendado_para: document.getElementById("field-agendado").value || null,
        duracao_minutos: Number(document.getElementById("field-duracao").value || 60),
        descricao: document.getElementById("field-descricao").value.trim(),
      };

      try {
        if (state.editingTicket) {
          const updated = await Service.updateTicket(state.editingTicket.id, payload);
          showToast(`Chamado ${updated.codigo} atualizado.`, "success");
        } else {
          const created = await Service.createTicket(payload);
          showToast(`Chamado ${created.codigo} aberto (SLA: ${created.sla_horas}h).`, "success");
        }
        closeTicketModal();
        await refreshAll();
      } catch (err) {
        setFormError(err.message);
      }
    });

    // Ações delegadas na tabela e na agenda
    document.getElementById("tickets-tbody").addEventListener("change", async (e) => {
      const target = e.target;
      if (target.dataset.action !== "status") return;
      const id = Number(target.dataset.id);
      const newStatus = target.value;
      try {
        const updated = await Service.transitionStatus(id, newStatus);
        showToast(`${updated.codigo} atualizado para "${updated.status}".`, "success");
        await refreshAll();
      } catch (err) {
        showToast(err.message, "error");
        await refreshAll();
      }
    });

    function handleActionClick(e) {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const id = Number(btn.dataset.id);
      const action = btn.dataset.action;

      const ticket =
        state.tickets.find((t) => t.id === id) || state.appointments.find((t) => t.id === id);

      if (action === "edit" && ticket) {
        openTicketModal(ticket, false);
      } else if (action === "delete" && ticket) {
        if (!window.confirm(`Excluir o chamado ${ticket.codigo} (${ticket.titulo})?`)) {
          return;
        }
        Service.deleteTicket(id)
          .then(() => {
            showToast(`Chamado ${ticket.codigo} removido.`, "info");
            return refreshAll();
          })
          .catch((err) => showToast(err.message, "error"));
      }
    }

    document.getElementById("tickets-tbody").addEventListener("click", handleActionClick);
    document.getElementById("agenda-container").addEventListener("click", handleActionClick);

    // Copiar cURL
    document.getElementById("btn-copy-curl").addEventListener("click", () => {
      const text = document.getElementById("curl-example").textContent;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard
          .writeText(text)
          .then(() => showToast("Comando cURL copiado.", "success"))
          .catch(() => showToast("Não foi possível copiar automaticamente.", "error"));
      }
    });
  }

  async function init() {
    applyTheme(getStoredTheme(), false);
    bindEvents();
    state.mode = await detectApiMode();
    renderModeBadge();
    await refreshAll();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
