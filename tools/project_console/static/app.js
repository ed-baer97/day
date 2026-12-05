/* LPG Project Control Center — zero-dependency vanilla ES6 UI */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const SUBSYSTEM_COLORS = {
  backend: "#22c58b",
  frontend: "#38bdf8",
  "station-edge": "#f59e0b",
  tools: "#a78bfa",
  adr: "#f472b6",
  deploy: "#94a3b8",
  hardware: "#fb7185",
  root: "#cbd5e1",
};

let activeLogSource = null; // { type: "service" | "check", id: string }
let logPollTimer = null;
let graphData = null;

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function apiGet(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status}: ${await r.text()}`);
  return r.json();
}

async function apiPost(url, body = {}) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${r.status}: ${await r.text()}`);
  return r.json();
}

function switchTab(tabName) {
  $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  $$(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  if (tabName === "graph" && !graphData) {
    void loadGraph();
  }
  if (tabName === "ops") {
    void refreshOps();
  }
}

/* ---------- OVERVIEW ---------- */
async function loadOverview() {
  try {
    const data = await apiGet("/api/overview");
    const st = data.rag_status;
    const stats = st.stats;
    const map = data.repo_map;
    const git = data.git;

    $("#ragModelBadge").textContent = `${st.active_embedder} · ${st.db_size_kb} КБ`;
    $("#gitBranchPill").textContent = git.available
      ? `git: ${git.branch} (${git.changed_count} изм.)`
      : "git: недоступен";
    $("#lastIndexedLabel").textContent = stats.last_indexed_at
      ? `индекс: ${stats.last_indexed_at.replace("T", " ").replace("+00:00", " UTC")}`
      : "";

    const missingEmb = Number(st.chunks_missing_embeddings || 0);
    const embSub = missingEmb > 0
      ? `нет векторов: ${missingEmb}`
      : st.is_semantic
        ? "семантика ON"
        : "hash fallback";
    const kpis = [
      { label: "Файлов в RAG", val: stats.files, sub: `${st.stale_changed_files} устаревших` },
      {
        label: "Эмбеддинги / Чанки",
        val: `${stats.embeddings ?? 0} / ${stats.chunks ?? 0}`,
        sub: embSub,
      },
      { label: "Символов (AST)", val: stats.symbols, sub: `${map.cli_commands.length} CLI-команд` },
      { label: "Рёбер импортов", val: stats.edges, sub: "граф зависимостей" },
      { label: "FastAPI эндпоинтов", val: map.endpoints_count, sub: "backend/app/routers" },
      { label: "ADR решений", val: data.adrs.length, sub: "docs/adr/" },
    ];
    $("#kpiGrid").innerHTML = kpis
      .map(
        (k) => `<div class="kpi">
          <div class="kpi-label">${esc(k.label)}</div>
          <div class="kpi-val">${esc(k.val)}</div>
          <div class="kpi-sub">${esc(k.sub)}</div>
        </div>`
      )
      .join("");

    // Subsystems bars
    const entries = Object.entries(map.subsystems || {}).sort(
      (a, b) => b[1].files + b[1].tests - (a[1].files + a[1].tests)
    );
    const maxTotal = Math.max(1, ...entries.map(([, v]) => v.files + v.tests));
    $("#subsystemsList").innerHTML = entries
      .map(([name, v]) => {
        const total = v.files + v.tests;
        const pct = Math.round((total / maxTotal) * 100);
        const color = SUBSYSTEM_COLORS[name] || "#22c58b";
        return `<div class="bar-row">
          <span style="font-family:var(--mono)">${esc(name)}</span>
          <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:${color}"></div></div>
          <span class="muted" style="text-align:right">${v.files} / ${v.tests}t</span>
        </div>`;
      })
      .join("");

    // Core modules
    $("#coreModulesList").innerHTML = (map.core_modules_by_fan_in || [])
      .slice(0, 10)
      .map(
        (m) => `<div class="list-item clickable" data-inspect="${esc(m.rel_path)}">
          <span>${esc(m.rel_path)}</span>
          <span class="badge ok">← ${m.imported_by_count}</span>
        </div>`
      )
      .join("");

    $$("[data-inspect]").forEach((el) =>
      el.addEventListener("click", () => {
        switchTab("graph");
        void inspectFile(el.dataset.inspect);
      })
    );

    // Endpoints
    $("#endpointsCountBadge").textContent = String(map.endpoints_count || 0);
    $("#endpointsList").innerHTML = (map.endpoints || [])
      .map(
        (ep) => `<div class="list-item">
          <span><strong>${esc(ep.endpoint)}</strong></span>
          <span class="muted">${esc(ep.rel_path)}:${ep.line}</span>
        </div>`
      )
      .join("");

    // Git panel
    $("#gitChangesBadge").textContent = String(git.changed_count || 0);
    if (!git.available) {
      $("#gitPanel").innerHTML = `<p class="muted">${esc(git.error || "Git недоступен")}</p>`;
    } else {
      const filesHtml = (git.changed_files || []).length
        ? `<div class="list-compact" style="margin-bottom:12px">${git.changed_files
            .map(
              (f) => `<div class="list-item">
                <span>${esc(f.path)}</span>
                <span class="badge warn">${esc(f.status)}</span>
              </div>`
            )
            .join("")}</div>`
        : `<p class="muted">Рабочее дерево чистое.</p>`;

      const commitsHtml = (git.commits || [])
        .map(
          (c) => `<div class="list-item">
            <span><strong>${esc(c.hash)}</strong> ${esc(c.subject)}</span>
            <span class="muted">${esc(c.date)}</span>
          </div>`
        )
        .join("");

      $("#gitPanel").innerHTML = `${filesHtml}<div class="list-compact">${commitsHtml}</div>`;
    }

    renderAdrList(data.adrs || []);
    renderServices(data.services || []);
    renderChecks(data.checks || []);
  } catch (err) {
    toast(`Ошибка загрузки обзора: ${err.message}`);
  }
}

/* ---------- RAG SEARCH ---------- */
async function runSearch(queryOverride) {
  const q = (queryOverride ?? $("#searchInput").value).trim();
  if (!q) return;
  if (queryOverride) $("#searchInput").value = q;

  const mode = $("#searchMode").value;
  const sub = $("#searchSubsystem").value;
  const includeTests = $("#searchTests").checked;

  $("#searchMeta").textContent = "Поиск…";
  $("#searchResults").innerHTML = "";

  try {
    if (mode === "symbol") {
      const res = await apiGet(
        `/api/rag/symbol?name=${encodeURIComponent(q)}&subsystem=${encodeURIComponent(sub)}`
      );
      $("#searchMeta").textContent = `Найдено символов: ${res.count}`;
      $("#searchResults").innerHTML = (res.symbols || [])
        .map(
          (s) => `<div class="result-card">
            <div class="result-head">
              <span class="result-path">${esc(s.qualified_name)} · ${esc(s.rel_path)}:${s.start_line}-${s.end_line}</span>
              <div class="row-gap">
                <span class="badge">${esc(s.subsystem)} / ${esc(s.kind)}</span>
                <button class="btn btn-sm" data-rel="${esc(s.rel_path)}">Связи файла</button>
              </div>
            </div>
            <div class="muted">${esc(s.signature)}</div>
            ${s.docstring ? `<p style="margin:6px 0 4px">${esc(s.docstring)}</p>` : ""}
            <div class="muted" style="margin-top:6px">
              <strong>Импортирует (${s.imports_files.length}):</strong> ${esc(s.imports_files.join(", ") || "—")}<br/>
              <strong>Импортируется из (${s.imported_by.length}):</strong> ${esc(s.imported_by.join(", ") || "—")}
            </div>
          </div>`
        )
        .join("") || `<p class="muted">Совпадений не найдено.</p>`;
    } else {
      const res = await apiGet(
        `/api/rag/search?q=${encodeURIComponent(q)}&subsystem=${encodeURIComponent(sub)}&include_tests=${includeTests}&top_k=10`
      );
      $("#searchMeta").textContent = `Найдено: ${res.count} · модель: ${res.model_id} · тесты: ${res.include_tests ? "да" : "нет"}`;
      $("#searchResults").innerHTML = (res.results || [])
        .map(
          (r) => `<div class="result-card">
            <div class="result-head">
              <span class="result-path">${esc(r.rel_path)}:${r.start_line}-${r.end_line}${r.symbol_name ? ` [${esc(r.symbol_name)}]` : ""}</span>
              <div class="row-gap">
                <span class="badge ok">score ${r.score}</span>
                <span class="badge">${esc(r.subsystem)} / ${esc(r.kind)}</span>
                <button class="btn btn-sm" data-rel="${esc(r.rel_path)}">Связи</button>
              </div>
            </div>
            <div class="muted">${esc(r.summary)}</div>
            <pre class="code-snippet">${esc(r.snippet)}</pre>
          </div>`
        )
        .join("") || `<p class="muted">Ничего не найдено.</p>`;
    }

    $$("[data-rel]").forEach((btn) =>
      btn.addEventListener("click", () => {
        switchTab("graph");
        void inspectFile(btn.dataset.rel);
      })
    );
  } catch (err) {
    $("#searchMeta").textContent = `Ошибка: ${err.message}`;
  }
}

/* ---------- DEPENDENCY GRAPH (SVG) ---------- */
async function loadGraph() {
  const sub = $("#graphSubsystem").value;
  const maxNodes = $("#graphMaxNodes").value;
  try {
    graphData = await apiGet(
      `/api/rag/graph?subsystem=${encodeURIComponent(sub)}&max_nodes=${maxNodes}`
    );
    renderGraph(graphData);
  } catch (err) {
    toast(`Ошибка графа: ${err.message}`);
  }
}

function renderGraph(data) {
  const svg = $("#depGraphSvg");
  const W = 920;
  const H = 620;
  const cx = W / 2;
  const cy = H / 2;
  const nodes = data.nodes || [];
  const links = data.links || [];

  if (!nodes.length) {
    svg.innerHTML = `<text x="${cx}" y="${cy}" text-anchor="middle" fill="#8ea9a1">Нет связей для выбранного фильтра</text>`;
    return;
  }

  // Group nodes by subsystem on concentric arcs so layout is clean and deterministic
  const sorted = [...nodes].sort((a, b) => {
    if (a.subsystem !== b.subsystem) return a.subsystem.localeCompare(b.subsystem);
    return b.in_degree - a.in_degree;
  });

  const pos = new Map();
  const n = sorted.length;
  sorted.forEach((node, i) => {
    const angle = (2 * Math.PI * i) / n - Math.PI / 2;
    const isCore = node.in_degree >= 5;
    const rx = isCore ? 165 : 365;
    const ry = isCore ? 120 : 250;
    pos.set(node.id, {
      x: cx + rx * Math.cos(angle),
      y: cy + ry * Math.sin(angle),
    });
  });

  const linksSvg = links
    .map((l, idx) => {
      const a = pos.get(l.source);
      const b = pos.get(l.target);
      if (!a || !b) return "";
      return `<line class="graph-link" data-idx="${idx}" data-src="${esc(l.source)}" data-dst="${esc(l.target)}" x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}" />`;
    })
    .join("");

  const nodesSvg = sorted
    .map((node) => {
      const p = pos.get(node.id);
      const r = Math.min(14, 5 + Math.sqrt(node.in_degree + 1) * 1.8);
      const color = SUBSYSTEM_COLORS[node.subsystem] || "#22c58b";
      return `<g class="graph-node" data-id="${esc(node.id)}" transform="translate(${p.x.toFixed(1)},${p.y.toFixed(1)})">
        <circle r="${r.toFixed(1)}" fill="${color}" stroke="#0c1412" stroke-width="1.5">
          <title>${esc(node.id)} (in:${node.in_degree}, out:${node.out_degree})</title>
        </circle>
        <text dx="${(r + 4).toFixed(1)}" dy="3">${esc(node.label)}</text>
      </g>`;
    })
    .join("");

  svg.innerHTML = `<g class="links">${linksSvg}</g><g class="nodes">${nodesSvg}</g>`;

  $$("#depGraphSvg .graph-node").forEach((g) => {
    g.addEventListener("click", () => {
      const id = g.dataset.id;
      highlightNode(id);
      void inspectFile(id);
    });
  });
}

function highlightNode(nodeId) {
  $$("#depGraphSvg .graph-link").forEach((line) => {
    line.classList.remove("hl-in", "hl-out");
    if (line.dataset.src === nodeId) line.classList.add("hl-out");
    if (line.dataset.dst === nodeId) line.classList.add("hl-in");
  });
}

async function inspectFile(relPath) {
  const box = $("#fileInspector");
  box.innerHTML = `<h3>${esc(relPath)}</h3><p class="muted">Загрузка связей…</p>`;
  try {
    const data = await apiGet(`/api/rag/related?path=${encodeURIComponent(relPath)}`);
    const imports = (data.imports || [])
      .map((i) => i.dst_path || i.dst_module)
      .filter(Boolean);
    const importedBy = data.imported_by || [];
    const symbols = data.symbols || [];
    const related = data.semantically_related || [];

    box.innerHTML = `
      <h3 style="word-break:break-all">${esc(data.rel_path)}</h3>
      <h4>Импортируется из (${importedBy.length})</h4>
      <div class="list-compact">
        ${importedBy.map((p) => `<div class="list-item clickable" data-jump="${esc(p)}">${esc(p)}</div>`).join("") || `<span class="muted">Никем не импортируется</span>`}
      </div>
      <h4>Импортирует (${imports.length})</h4>
      <div class="list-compact">
        ${imports.slice(0, 20).map((p) => `<div class="list-item">${esc(p)}</div>`).join("") || `<span class="muted">—</span>`}
      </div>
      <h4>Символы (${symbols.length})</h4>
      <div class="list-compact">
        ${symbols.slice(0, 20).map((s) => `<div class="list-item"><span>${esc(s.name)}</span><span class="muted">:${s.start_line}</span></div>`).join("") || `<span class="muted">—</span>`}
      </div>
      <h4>Семантически близкие файлы и ADR</h4>
      <div class="list-compact">
        ${related.map((r) => `<div class="list-item clickable" data-jump="${esc(r.rel_path)}"><span>${esc(r.rel_path)}</span><span class="badge">${r.similarity}</span></div>`).join("") || `<span class="muted">—</span>`}
      </div>
    `;
    $$("[data-jump]").forEach((el) =>
      el.addEventListener("click", () => {
        highlightNode(el.dataset.jump);
        void inspectFile(el.dataset.jump);
      })
    );
  } catch (err) {
    box.innerHTML = `<h3>${esc(relPath)}</h3><p class="muted">Ошибка: ${esc(err.message)}</p>`;
  }
}

/* ---------- ADRS ---------- */
function renderAdrList(adrs) {
  $("#adrList").innerHTML = adrs
    .map(
      (a) => `<div class="list-item clickable" data-adr="${esc(a.filename)}">
        <span>${esc(a.title)}</span>
        <span class="muted">${esc(a.filename)}</span>
      </div>`
    )
    .join("");
  $$("[data-adr]").forEach((el) =>
    el.addEventListener("click", () => void openAdr(el.dataset.adr))
  );
}

function renderMarkdownLite(md) {
  const lines = md.split(/\r?\n/);
  let html = "";
  let inCode = false;
  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      html += inCode ? "</code></pre>" : "<pre><code>";
      inCode = !inCode;
      continue;
    }
    if (inCode) {
      html += esc(line) + "\n";
      continue;
    }
    if (line.startsWith("### ")) html += `<h3>${esc(line.slice(4))}</h3>`;
    else if (line.startsWith("## ")) html += `<h2>${esc(line.slice(3))}</h2>`;
    else if (line.startsWith("# ")) html += `<h1>${esc(line.slice(2))}</h1>`;
    else if (line.startsWith("- ")) html += `<div>• ${esc(line.slice(2))}</div>`;
    else if (line.trim()) html += `<p>${esc(line)}</p>`;
  }
  return html;
}

async function openAdr(filename) {
  try {
    const data = await apiGet(`/api/adrs/${encodeURIComponent(filename)}`);
    $("#adrViewer").innerHTML = `
      <div class="card-head">
        <span class="badge">${esc(data.rel_path)}</span>
      </div>
      <div>${renderMarkdownLite(data.content)}</div>
    `;
  } catch (err) {
    toast(`Ошибка чтения ADR: ${err.message}`);
  }
}

function showNewAdrForm() {
  $("#adrViewer").innerHTML = `
    <h3>Новое архитектурное решение (ADR)</h3>
    <form id="adrCreateForm" class="adr-form">
      <input type="text" id="adrTitle" placeholder="Название решения (например: Интеграция фискальных чеков ОФД)" required />
      <input type="text" id="adrSlug" placeholder="slug-латиницей (например: ofd-fiscal-ingest)" required />
      <input type="text" id="adrModules" placeholder="Затрагиваемые модули (например: backend/app/routers/ingest.py)" />
      <textarea id="adrContext" rows="4" placeholder="Контекст: какая проблема решается?" required></textarea>
      <textarea id="adrDecision" rows="4" placeholder="Решение: что и как делаем?" required></textarea>
      <textarea id="adrConsequences" rows="3" placeholder="Последствия и инварианты (опционально)"></textarea>
      <div class="row-gap">
        <button type="submit" class="btn btn-primary">Сохранить и проиндексировать в RAG</button>
      </div>
    </form>
  `;
  $("#adrCreateForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const created = await apiPost("/api/adrs", {
        title: $("#adrTitle").value,
        slug: $("#adrSlug").value,
        modules: $("#adrModules").value || "backend/app/...",
        context: $("#adrContext").value,
        decision: $("#adrDecision").value,
        consequences: $("#adrConsequences").value,
      });
      toast(`Создан ${created.filename} и добавлен в RAG`);
      await loadOverview();
      await openAdr(created.filename);
    } catch (err) {
      toast(`Ошибка создания ADR: ${err.message}`);
    }
  });
}

/* ---------- SERVICES & CHECKS ---------- */
function renderServices(items) {
  $("#servicesList").innerHTML = items
    .map(
      (s) => `<div class="ops-item">
        <div>
          <div class="ops-title">${esc(s.title)} <span class="badge ${esc(s.status)}">${esc(s.status)}</span></div>
          <div class="ops-desc">${esc(s.description)}</div>
        </div>
        <div class="ops-actions">
          ${s.url ? `<a class="btn btn-sm" href="${esc(s.url)}" target="_blank" rel="noreferrer">Открыть ↗</a>` : ""}
          ${
            s.status === "running"
              ? `<button class="btn btn-sm btn-danger" data-svc-stop="${esc(s.id)}">Стоп</button>`
              : `<button class="btn btn-sm btn-primary" data-svc-start="${esc(s.id)}">Старт</button>`
          }
          <button class="btn btn-sm" data-svc-log="${esc(s.id)}">Лог</button>
        </div>
      </div>`
    )
    .join("");

  $$("[data-svc-start]").forEach((b) =>
    b.addEventListener("click", async () => {
      const id = b.dataset.svcStart;
      await apiPost(`/api/services/${id}/start`);
      activeLogSource = { type: "service", id };
      toast(`Запущен ${id}`);
      await refreshOps();
    })
  );
  $$("[data-svc-stop]").forEach((b) =>
    b.addEventListener("click", async () => {
      const id = b.dataset.svcStop;
      await apiPost(`/api/services/${id}/stop`);
      toast(`Остановлен ${id}`);
      await refreshOps();
    })
  );
  $$("[data-svc-log]").forEach((b) =>
    b.addEventListener("click", async () => {
      activeLogSource = { type: "service", id: b.dataset.svcLog };
      await pollActiveLog();
    })
  );
}

function renderChecks(items) {
  $("#checksList").innerHTML = items
    .map(
      (c) => `<div class="ops-item">
        <div>
          <div class="ops-title">
            ${esc(c.title)}
            <span class="badge ${esc(c.status)}">${esc(c.status)}${c.duration_sec != null ? ` (${c.duration_sec}с)` : ""}</span>
          </div>
          <div class="ops-desc">${esc(c.description)}</div>
        </div>
        <div class="ops-actions">
          ${
            c.status === "running"
              ? `<button class="btn btn-sm btn-danger" data-chk-stop="${esc(c.id)}">Стоп</button>`
              : `<button class="btn btn-sm btn-primary" data-chk-run="${esc(c.id)}">Запустить</button>`
          }
          <button class="btn btn-sm" data-chk-log="${esc(c.id)}">Лог</button>
        </div>
      </div>`
    )
    .join("");

  $$("[data-chk-run]").forEach((b) =>
    b.addEventListener("click", async () => {
      const id = b.dataset.chkRun;
      await apiPost(`/api/checks/${id}/run`);
      activeLogSource = { type: "check", id };
      toast(`Запущена проверка ${id}`);
      await refreshOps();
    })
  );
  $$("[data-chk-stop]").forEach((b) =>
    b.addEventListener("click", async () => {
      const id = b.dataset.chkStop;
      await apiPost(`/api/checks/${id}/stop`);
      toast(`Проверка ${id} остановлена`);
      await refreshOps();
    })
  );
  $$("[data-chk-log]").forEach((b) =>
    b.addEventListener("click", async () => {
      activeLogSource = { type: "check", id: b.dataset.chkLog };
      await pollActiveLog();
    })
  );
}

async function pollActiveLog() {
  if (!activeLogSource) return;
  const endpoint =
    activeLogSource.type === "service"
      ? `/api/services/${activeLogSource.id}`
      : `/api/checks/${activeLogSource.id}`;
  try {
    const detail = await apiGet(endpoint);
    $("#logTitle").textContent = `Журнал: ${detail.title}`;
    const badge = $("#logStatusBadge");
    badge.textContent = detail.status;
    badge.className = `badge ${detail.status}`;
    $("#logViewer").textContent = detail.logs || "(пока нет вывода)";
  } catch (err) {
    $("#logViewer").textContent = `Ошибка чтения лога: ${err.message}`;
  }
}

async function refreshOps() {
  const [services, checks] = await Promise.all([apiGet("/api/services"), apiGet("/api/checks")]);
  renderServices(services);
  renderChecks(checks);
  await pollActiveLog();
}

/* ---------- INIT ---------- */
function init() {
  $$(".tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));

  $("#btnTheme").addEventListener("click", () => {
    const html = document.documentElement;
    html.dataset.theme = html.dataset.theme === "dark" ? "light" : "dark";
  });

  $("#btnReindex").addEventListener("click", async () => {
    const btn = $("#btnReindex");
    btn.disabled = true;
    btn.textContent = "↻ Индексация…";
    try {
      const res = await apiPost("/api/rag/reindex", { force: false });
      toast(`RAG обновлён: +${res.indexed} изм., -${res.deleted} уд. (${res.elapsed_ms} мс)`);
      graphData = null;
      await loadOverview();
    } catch (err) {
      toast(`Ошибка переиндексации: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "↻ Переиндексировать";
    }
  });

  $("#searchForm").addEventListener("submit", (e) => {
    e.preventDefault();
    void runSearch();
  });
  $$(".chip").forEach((c) => c.addEventListener("click", () => void runSearch(c.dataset.q)));

  $("#btnReloadGraph").addEventListener("click", () => void loadGraph());
  $("#graphSubsystem").addEventListener("change", () => void loadGraph());
  $("#graphMaxNodes").addEventListener("change", () => void loadGraph());

  $("#btnNewAdr").addEventListener("click", showNewAdrForm);

  void loadOverview();
  logPollTimer = setInterval(() => {
    if ($("#tab-ops").classList.contains("active")) {
      void refreshOps();
    }
  }, 1200);
  window.addEventListener("beforeunload", () => clearInterval(logPollTimer));
}

init();
