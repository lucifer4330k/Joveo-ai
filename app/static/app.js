// Talent Market Scout: web client.
// Streams graph progress over SSE, renders the two pauses, resumes the same
// thread, and draws the brief. All server text goes through textContent.
"use strict";

const STOPS = [
  { id: "intake", name: "Read the request", kind: "LLM" },
  { id: "clarify", name: "Ask you to clarify", kind: "pause" },
  { id: "plan_search", name: "Plan the search", kind: "LLM", group: true },
  { id: "approve_plan", name: "You approve the plan", kind: "pause" },
  { id: "gather", name: "Choose searches", kind: "LLM", group: true },
  { id: "tools", name: "Call the jobs API", kind: "tool" },
  { id: "collect", name: "Remove duplicates", kind: "code" },
  { id: "broaden", name: "Broaden the search", kind: "code" },
  { id: "analyse_batch", name: "Analyse in batches", kind: "LLM", group: true },
  { id: "aggregate", name: "Compute statistics", kind: "code" },
  { id: "write_brief", name: "Write the brief", kind: "LLM", group: true },
  { id: "validate_brief", name: "Check every number", kind: "code" },
  { id: "finalize", name: "Finalise", kind: "code" },
];
const ORDER = STOPS.map((s) => s.id);
const $ = (sel, root = document) => root.querySelector(sel);

const state = {
  thread: null, es: null, seq: 0, auto: false, counters: {}, visited: new Set(), plan: null,
  userId: (/^[\w-]{1,64}$/.test(localStorage.getItem("scout-user") || "") && localStorage.getItem("scout-user")) || (() => {
    const id = "web-" + crypto.randomUUID().replace(/-/g, "");
    localStorage.setItem("scout-user", id);
    return id;
  })(),
};

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k === "style") n.setAttribute("style", v);
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined) n.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return n;
}

// ---------------------------------------------------------------- route
function buildRoute() {
  const ol = $("#stops");
  ol.replaceChildren(el("span", { class: "progress", "aria-hidden": "true" }));
  for (const s of STOPS) {
    ol.append(el("li", { class: "stop" + (s.group ? " group-start" : ""), id: "stop-" + s.id },
      el("span", { class: "node", "aria-hidden": "true" }),
      el("span", {}, el("span", { class: "name" }, s.name, el("span", { class: "kind", text: s.kind })),
        el("span", { class: "meta", id: "meta-" + s.id }))));
  }
}

function setStop(id, cls) {
  const n = $("#stop-" + id);
  if (!n) return;
  n.classList.remove("active", "wait", "done", "skipped");
  if (cls) n.classList.add(cls);
  const label = cls === "wait" ? "waiting for you" : cls === "active" ? "running" : cls === "done" ? "done" : "";
  n.setAttribute("aria-label", `${STOPS.find((s) => s.id === id).name}${label ? ": " + label : ""}`);
}

function clearActive() {
  document.querySelectorAll(".stop.active").forEach((n) => {
    n.classList.remove("active");
    if (state.visited.has(n.id.slice(5))) n.classList.add("done");
  });
}

function progressTo(id) {
  const ol = $("#stops"), stop = $("#stop-" + id), bar = $(".progress", ol);
  if (!stop || !bar) return;
  const h = stop.offsetTop + 10 - 10;
  if (h > parseFloat(bar.style.height || 0)) bar.style.height = h + "px";
}

function meta(id, text) { const m = $("#meta-" + id); if (m) m.textContent = text; }

function predictNext(ev) {
  switch (ev.node) {
    case "intake": return null; // either an interrupt (clarify) or plan_search follows
    case "clarify": return "intake";
    case "plan_search": return state.auto ? "gather" : null;
    case "approve_plan": return "gather";
    case "gather": return ev.calls && ev.calls.length ? "tools" : "collect";
    case "tools": return "gather";
    case "collect": return "analyse_batch";
    case "broaden": return "gather";
    case "analyse_batch": return "aggregate";
    case "aggregate": return "write_brief";
    case "write_brief": return "validate_brief";
    case "validate_brief": return ev.errors && ev.errors.length ? "write_brief" : "finalize";
    default: return null;
  }
}

function onNode(ev) {
  clearActive();
  state.visited.add(ev.node);
  setStop(ev.node, "done");
  progressTo(ev.node);
  const c = state.counters;
  if (ev.node === "clarify") meta("clarify", `round ${ev.clarify_rounds ?? ++c.clarify} of 2`);
  if (ev.node === "tools") { c.calls = (c.calls || 0) + (ev.fetches || []).length; meta("tools", `${c.calls} call${c.calls === 1 ? "" : "s"} this attempt`); }
  if (ev.node === "broaden") { meta("broaden", `retry ${ev.fetch_attempt} of 2`); c.calls = 0; }
  if (ev.node === "collect") meta("collect", `${ev.relevant} relevant · ${ev.duplicates} duplicates`);
  if (ev.node === "analyse_batch") { c.batches = (c.batches || 0) + 1; meta("analyse_batch", `${c.batches} batch${c.batches === 1 ? "" : "es"} done (parallel)`); }
  if (ev.node === "approve_plan") meta("approve_plan", "approved");
  if (ev.node === "write_brief") meta("write_brief", `draft ${ev.brief_attempts ?? 1} of 2`);
  if (ev.node === "validate_brief") meta("validate_brief", ev.errors && ev.errors.length ? `${ev.errors.length} issue(s): rewriting` : "every number traced");
  const next = predictNext(ev);
  if (next) setStop(next, "active");
  logLine(ev.label, ev.detail, ev);
}

function finishRoute() {
  clearActive();
  for (const s of STOPS) if (!state.visited.has(s.id)) setStop(s.id, "skipped");
  progressTo("finalize");
}

// ---------------------------------------------------------------- log
function logLine(who, what, ev = {}, cls = "") {
  $("#log-panel").hidden = false;
  const body = el("div", { class: "what" }, what || "");
  if (ev.node === "tools" && ev.fetches) {
    body.replaceChildren(el("div", { class: "stamps" }, ev.fetches.map((f) =>
      el("span", { class: "stamp" + (f.status === "error" ? " bad" : ""), title: f.error || "" },
        `${f.query} · p${f.page} · ${f.status === "error" ? "error" : f.results + " results"}`))));
  }
  const li = el("li", { class: cls }, el("span", { class: "who", text: who }), body);
  const log = $("#log");
  log.append(li);
  log.scrollTop = log.scrollHeight;
}

// ---------------------------------------------------------------- streaming
function listen(after = 0) {
  if (state.es) state.es.close();
  const es = new EventSource(`/api/runs/${state.thread}/events?after=${after}`);
  state.es = es;
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    state.seq = ev.seq + 1;
    if (ev.type === "node") onNode(ev);
    else if (ev.type === "interrupt") onInterrupt(ev.payload);
    else if (ev.type === "done") onDone(ev);
    else if (ev.type === "error") onError(ev.message);
  };
  es.addEventListener("end", () => es.close());
  es.onerror = () => { es.close(); setTimeout(() => recover(), 1200); };
}

async function recover() {
  if (!state.thread) return;
  const r = await fetch(`/api/runs/${state.thread}`);
  if (!r.ok) return;
  const s = await r.json();
  if (s.status === "waiting_for_user") onInterrupt(s.interrupt);
  else if (s.status === "done") onDone(s);
  else if (s.status === "running") listen(state.seq);
}

// Readable message from a failed response: FastAPI's {detail}, a 422 list, or plain text.
async function apiError(r) {
  const text = await r.text();
  try {
    const d = JSON.parse(text).detail;
    if (Array.isArray(d)) return d.map((x) => x.msg).join("; ");
    if (d) return String(d);
  } catch { /* not JSON */ }
  return text.slice(0, 200) || `${r.status} ${r.statusText}`;
}

async function start(request) {
  resetRun();
  state.auto = $("#auto").checked;
  setBusy(true);
  try {
    const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request, auto_approve: state.auto, user_id: state.userId }) });
    if (!r.ok) throw new Error(await apiError(r));
    const { thread_id } = await r.json();
    state.thread = thread_id;
    history.replaceState(null, "", "#run=" + thread_id);
    $("#thread").textContent = "thread " + thread_id;
    setStop("intake", "active");
    logLine("Started", `“${request}”`);
    listen(0);
  } catch (e) { onError(String(e.message || e)); }
}

async function resume(value) {
  hidePauses();
  try {
    const r = await fetch(`/api/runs/${state.thread}/resume`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ value }) });
    if (!r.ok) throw new Error(await apiError(r));
    const { after } = await r.json();
    listen(after);
  } catch (e) { onError(String(e.message || e)); }
}

// ---------------------------------------------------------------- pauses
function hidePauses() { $("#clarify").hidden = true; $("#plan").hidden = true; }

function optionsFor(q) {
  const city = q.match(/such as (.+)\?$/);
  if (city) return ["The whole state", ...city[1].split(/,\s*|\s+or\s+/).map((s) => s.trim()).filter(Boolean)];
  if (/Shall I use that/i.test(q)) {
    const alt = q.match(/do you mean (.+)\?$/);
    return ["Yes, use that", ...(alt ? alt[1].split(/\s+or\s+|,\s*/).map((s) => s.trim()) : [])];
  }
  const m = q.match(/:\s*(.+)\?$/);
  if (m && /,| or /.test(m[1])) return m[1].split(/,\s*|\s+or\s+/).map((s) => s.trim()).filter(Boolean);
  return [];
}

function onInterrupt(p) {
  setBusy(false);
  clearActive();
  if (p.type === "clarify") {
    setStop("clarify", "wait");
    meta("clarify", `round ${p.round} of ${p.max_rounds}: waiting`);
    logLine("Paused", `${p.questions.length} question(s) for you`, {}, "pause-line");
    const form = $("#clarify-form");
    $("#clarify-sub").textContent = p.ambiguities && p.ambiguities.length
      ? `The request is ambiguous: ${p.ambiguities.join("; ")}.` : "";
    form.replaceChildren();
    p.questions.forEach((q, i) => {
      const input = el("input", { id: "a" + i, name: "a" + i, type: "text", autocomplete: "off" });
      const opts = optionsFor(q).map((o) => el("button", { type: "button", class: "chip", "aria-pressed": "false",
        onclick: (e) => { input.value = o; form.querySelectorAll(`[data-q="${i}"]`).forEach((b) => b.setAttribute("aria-pressed", "false")); e.currentTarget.setAttribute("aria-pressed", "true"); } , "data-q": i }, o));
      form.append(el("div", { class: "q" }, el("label", { for: "a" + i, text: q }), opts.length ? el("div", { class: "opts" }, opts) : null, input));
    });
    form.append(el("div", { class: "actions" },
      el("button", { type: "submit", class: "btn amber" }, "Send answers"),
      el("span", { class: "round", text: p.round < p.max_rounds ? `Round ${p.round} of ${p.max_rounds}. Unsure? Leave it blank and the agent will ask once more.`
        : "Last round: a blank or vague answer means the agent picks the most common reading and says so." })));
    form.onsubmit = (e) => { e.preventDefault(); resume(p.questions.map((_, i) => $("#a" + i).value.trim())); };
    $("#clarify").hidden = false;
    $("#a0").focus();
  } else if (p.type === "approve_plan") {
    setStop("approve_plan", "wait");
    meta("approve_plan", "waiting for you");
    logLine("Paused", p.error ? "Plan edit rejected: please fix and resubmit" : "Search plan ready for review", {}, "pause-line");
    renderPlan(p);
  }
}

const PLAN_FIELDS = [
  ["title_variants", "Job titles to search", "list", "Comma-separated, most specific first (1–5)."],
  ["where", "Location", "text", "City or state. Leave empty for the whole country."],
  ["country", "Country code", "text", "Two letters, e.g. in, us, gb."],
  ["max_days_old", "Posted within (days)", "number", ""],
  ["distance_km", "Radius (km)", "number", "Optional."],
  ["exclude_terms", "Exclude title words", "list", "Comma-separated, e.g. civil, sales."],
  ["broader_titles", "Broader titles if too few results", "list", ""],
];

function renderPlan(p) {
  state.plan = p.plan;
  const form = $("#plan-form");
  form.replaceChildren();
  if (p.error) form.append(el("p", { class: "plan-error", role: "alert", text: "That edit was not accepted: " + p.error }));
  for (const [key, label, type, hint] of PLAN_FIELDS) {
    const v = p.error && state.lastEdit && key in state.lastEdit ? state.lastEdit[key] : p.plan[key];
    const input = el("input", { id: "pf-" + key, name: key, type: type === "number" ? "number" : "text",
      value: Array.isArray(v) ? v.join(", ") : v ?? "", min: type === "number" ? "1" : null });
    form.append(el("div", { class: "field" + (type === "list" ? " wide" : "") },
      el("label", { for: "pf-" + key, text: label }), input, hint ? el("span", { class: "hint", text: hint }) : null));
  }
  form.append(el("div", { class: "actions" },
    el("button", { type: "submit", class: "btn amber", id: "plan-go" }, "Approve and search"),
    el("span", { class: "hint", id: "plan-state", text: "No changes" })));
  const diff = () => {
    const out = {};
    for (const [key, , type] of PLAN_FIELDS) {
      const raw = $("#pf-" + key).value.trim();
      let val = type === "list" ? raw.split(",").map((s) => s.trim()).filter(Boolean)
        : type === "number" ? (raw === "" ? null : Number(raw)) : raw;
      if (JSON.stringify(val) !== JSON.stringify(state.plan[key] ?? (type === "number" ? null : ""))) out[key] = val;
    }
    return out;
  };
  form.oninput = () => {
    const n = Object.keys(diff()).length;
    $("#plan-go").textContent = n ? "Save edits and search" : "Approve and search";
    $("#plan-state").textContent = n ? `${n} field${n > 1 ? "s" : ""} changed` : "No changes";
  };
  form.oninput();  // a rejected edit is redrawn with the user's values: label them as changes
  form.onsubmit = (e) => {
    e.preventDefault();
    const d = diff();
    state.lastEdit = d;
    resume(Object.keys(d).length ? { action: "edit", plan: d } : { action: "approve" });
  };
  $("#plan").hidden = false;
  $("#pf-title_variants").focus();
}

// ---------------------------------------------------------------- brief
const money = (v, cur) => {
  if (v == null) return "n/a";
  const sym = { INR: "₹", USD: "$", GBP: "£", EUR: "€", AUD: "A$", CAD: "C$", SGD: "S$" }[cur] ?? cur + " ";
  // Same half-up rounding as scout/analysis/salary.py fmt_money, so page and brief agree.
  if (cur === "INR") return v >= 1e7 ? `${sym}${(Math.floor(v / 1e5 + 0.5) / 100).toFixed(2)}Cr` : `${sym}${(Math.floor(v / 1e4 + 0.5) / 10).toFixed(1)}L`;
  return v >= 1000 ? `${sym}${Math.floor(v / 1000 + 0.5)}k` : `${sym}${Math.floor(v + 0.5)}`;
};
const pct = (x) => `${Math.round(x * 100)}%`;

function bars(list, items, max) {
  list.replaceChildren(...items.map((it, i) => el("li", { class: "bar" + (it.agency ? " agency" : "") },
    el("span", { class: "lbl" }, it.label, it.agency ? el("span", { class: "tag", text: "agency" }) : null),
    el("span", { class: "val", text: it.value }),
    el("span", { class: "track", "aria-hidden": "true" },
      el("span", { class: "fill", style: `--w:${Math.max(2, (it.n / (max || 1)) * 100)}%;--d:${0.25 + i * 0.05}s` })))));
}

function onDone(ev) {
  setBusy(false);
  hidePauses();
  finishRoute();
  logLine("Done", "Brief ready. Every figure below traces to posting IDs.");
  if (state.es) state.es.close();
  renderBrief(ev.brief, ev.stats || {}, ev.markdown);
}

function renderBrief(b, s, markdown) {
  const root = $("#brief");
  root.replaceChildren($("#tpl-brief").content.cloneNode(true));
  root.querySelectorAll(".reveal").forEach((n, i) => n.style.setProperty("--i", i));
  $(".brief-title", root).textContent = `${b.role}, ${b.location}`;
  $(".summary", root).textContent = b.summary;
  const notes = b.run_notes;
  if (/synthetic/i.test(notes.data_source)) {
    const d = $(".demo-note", root);
    d.hidden = false;
    d.textContent = "Demo data: no Adzuna key is configured, so these postings come from the built-in synthetic market. Add keys to .env for real figures.";
  }
  $("[data-dl=json]", root).href = `/api/runs/${state.thread}/brief.json`;
  $("[data-dl=md]", root).href = `/api/runs/${state.thread}/brief.md`;
  $("[data-copy]", root).onclick = async (e) => {
    await navigator.clipboard.writeText(markdown || "");
    e.currentTarget.textContent = "Copied";
    setTimeout(() => (e.currentTarget.textContent = "Copy Markdown"), 1600);
  };

  // outlook
  const o = b.hiring_outlook, sec = $(".outlook", root);
  sec.dataset.r = o.rating;
  $(".outlook-rating", root).replaceChildren(o.rating, el("small", { text: `Hiring outlook · ${o.confidence} confidence` }));
  const colour = { Favourable: "var(--green)", Competitive: "var(--amber-fill)", "Hard to fill": "var(--red)" }[o.rating];
  const g = $(".gauge", root);
  g.setAttribute("aria-label", `Score ${o.score} of 6`);
  g.replaceChildren(...[0, 1, 2, 3, 4, 5].map((i) => el("span", { class: i < o.score ? "on" : "", style: `--c:${colour};animation-delay:${0.35 + i * 0.08}s` })));
  $(".outlook-reason", root).textContent = `${o.reason} (score ${o.score}/6)`;

  // insights
  $(".insights", root).replaceChildren(...b.insights.map((ins) => el("li", { class: "insight" },
    el("span", { class: "dim", text: ins.dimension[0].toUpperCase() + ins.dimension.slice(1) }),
    el("span", { class: "finding", text: ins.finding }),
    el("span", { class: "ev" }, el("span", { class: "conf " + ins.confidence, text: ins.confidence }),
      el("span", { class: "n", text: `${ins.evidence_count} posting${ins.evidence_count === 1 ? "" : "s"}` })),
    ins.sample_posting_ids.length ? el("details", {}, el("summary", { text: "Show evidence" }),
      el("div", { class: "ids", text: `${ins.stat_key}: ${ins.sample_posting_ids.join(", ")}` })) : null)));

  // pay
  const pay = $(".pay", root), band = b.recommendations.salary_band, comp = s.comp;
  if (band) {
    const lo = band.low * 0.8, hi = band.high * 1.2, at = (v) => `${((v - lo) / (hi - lo)) * 100}%`;
    pay.replaceChildren(
      el("p", { class: "headline", text: money(band.median, band.currency) }),
      el("p", { class: "sub", text: `median per year · middle 50% from ${band.n_disclosed} disclosed salaries` }),
      el("div", { class: "range", role: "img", "aria-label": `Middle 50%: ${money(band.low, band.currency)} to ${money(band.high, band.currency)}` },
        el("span", { class: "axis" }),
        el("span", { class: "iqr", style: `left:${at(band.low)};width:calc(${at(band.high)} - ${at(band.low)})` }),
        el("span", { class: "med", style: `left:${at(band.median)}` }),
        el("span", { class: "tick", style: `left:${at(band.low)}`, text: money(band.low, band.currency) }),
        el("span", { class: "tick", style: `left:${at(band.high)}`, text: money(band.high, band.currency) })),
      el("p", { class: "sub", text: comp ? `${pct(comp.disclosure_share)} of postings disclose pay; ${comp.n_predicted_excluded} estimated salaries were left out.` : "" }));
  } else {
    pay.replaceChildren(el("p", { class: "none", text: comp && comp.n_disclosed
      ? `Only ${comp.n_disclosed} postings state a usable salary, too few for a reliable range (minimum 5).`
      : "No posting states a salary, so no range is reported. Stating pay is a way to stand out." }));
  }

  // skills, employers, recency
  const skills = s.skills || [];
  bars($(".skills", root), skills.slice(0, 8).map((k) => ({ label: k.name, value: pct(k.share), n: k.share })), skills[0]?.share);
  const emps = s.top_employers || [];
  bars($(".employers", root), emps.slice(0, 6).map((e) => ({ label: e.name, value: `${e.count}`, n: e.count, agency: e.is_agency })), emps[0]?.count);
  const rec = Object.entries(s.recency || {});
  const recMax = Math.max(1, ...rec.map(([, v]) => v));
  bars($(".recency", root), rec.map(([k, v]) => ({ label: k, value: `${v}`, n: v })), recMax);
  if (!skills.length) $(".skills", root).replaceChildren(el("li", { text: "No skills evidence." }));
  if (!emps.length) $(".employers", root).replaceChildren(el("li", { text: "No employers found." }));
  if (!rec.length) $(".recency", root).replaceChildren(el("li", { text: "No postings." }));

  // recommendations
  const r = b.recommendations;
  $(".reco-list", root).replaceChildren(
    el("dt", { text: "Advertise as" }), el("dd", { text: r.job_title }),
    el("dt", { text: "Salary band" }), el("dd", { text: band ? `${money(band.low, band.currency)} – ${money(band.high, band.currency)} per year (median ${money(band.median, band.currency)})` : "Not enough disclosed pay to recommend a band" }),
    el("dt", { text: "Lead the ad with" }), el("dd", {}, r.lead_skills.length ? el("span", { class: "skillset" }, r.lead_skills.map((k) => el("span", { text: k }))) : "No skills evidence"));

  // run notes
  const list = (title, items, code = false) => items && items.length
    ? el("div", {}, el("h4", { text: title }), el("ul", {}, items.map((x) => el("li", {}, code ? el("code", { text: x }) : x)))) : null;
  $(".notes-body", root).replaceChildren(...[
    el("div", { class: "facts" },
      el("span", {}, el("b", { text: "Fetched " }), String(notes.postings_fetched)),
      el("span", {}, el("b", { text: "After dedupe " }), String(notes.postings_after_dedupe)),
      el("span", {}, el("b", { text: "Analysed " }), String(notes.postings_analysed)),
      el("span", {}, el("b", { text: "Fetch attempts " }), String(notes.fetch_attempts)),
      el("span", {}, el("b", { text: "Model " }), notes.model),
      el("span", {}, el("b", { text: "Data " }), notes.data_source)),
    list("Questions and answers", notes.questions_and_answers.map((q) => `${q.question} → ${q.answer}`)),
    list("Searches run", notes.search_queries, true),
    list("Assumptions", notes.assumptions),
    list("Warnings", notes.warnings),
  ].filter(Boolean));  // replaceChildren would print an empty list's null as text

  root.hidden = false;
  root.classList.remove("show");
  void root.offsetWidth;
  root.classList.add("show");
  root.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
}

// ---------------------------------------------------------------- misc
function onError(msg) {
  setBusy(false);
  const box = $("#error");
  box.hidden = false;
  box.replaceChildren(el("strong", { text: "The run stopped. " }), msg, " Your progress is checkpointed; start a new request or reload to reattach.");
  logLine("Error", msg, {}, "err");
}

function setBusy(on) {
  const b = $("#go");
  b.disabled = on;
  $("span", b).textContent = on ? "Scouting…" : "Scout the market";
}

function resetRun() {
  if (state.es) state.es.close();
  Object.assign(state, { thread: null, seq: 0, counters: {}, visited: new Set(), plan: null });
  buildRoute();
  hidePauses();
  $("#log").replaceChildren();
  $("#log-panel").hidden = true;
  $("#error").hidden = true;
  $("#brief").hidden = true;
}

async function loadMeta() {
  try {
    const m = await (await fetch("/api/meta")).json();
    $("#mode").replaceChildren(
      el("span", { class: "pill " + (m.llm_live ? "live" : "demo"), title: m.model, text: m.llm_live ? "Claude connected" : "Offline reasoning" }),
      el("span", { class: "pill " + (m.jobs_live ? "live" : "demo"), title: m.data_source, text: m.jobs_live ? "Live Adzuna data" : "Demo job data" }));
  } catch { $("#mode").textContent = "Server unreachable"; }
}

document.addEventListener("DOMContentLoaded", async () => {
  buildRoute();
  loadMeta();
  $("#ask-form").addEventListener("submit", (e) => { e.preventDefault(); const v = $("#req").value.trim(); if (v) start(v); });
  document.querySelectorAll("[data-ex]").forEach((b) => b.addEventListener("click", () => { $("#req").value = b.dataset.ex; $("#req").focus(); }));
  const m = location.hash.match(/run=([\w-]+)/);
  if (m) { // deep link: reattach to a run from the checkpointer
    state.thread = m[1];
    $("#thread").textContent = "thread " + m[1];
    const r = await fetch(`/api/runs/${m[1]}`);
    if (r.ok) {
      const s = await r.json();
      $("#log-panel").hidden = false;
      logLine("Reattached", `Run ${m[1]} is ${s.status.replaceAll("_", " ")}.`);
      if (s.status === "waiting_for_user") onInterrupt(s.interrupt);
      else if (s.status === "done") { STOPS.forEach((st) => setStop(st.id, "done")); renderBrief(s.brief, s.stats, s.markdown); }
      else if (s.status === "running") listen(0);
    }
  }
});
