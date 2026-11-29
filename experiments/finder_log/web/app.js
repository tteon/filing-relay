const byId = id => document.getElementById(id);
const element = (tag, content, className) => {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (className) node.className = className;
  return node;
};

const labels = {
  TurnoverCost: "Cost of Sales", ClosingInventory: "Closing Inventory", ReportingBasis: "Reporting Basis",
  LossAccrual: "Loss Accrual", ProceedingStatus: "Proceeding Status", RiskExposure: "Risk Exposure",
  FY2024Comparative: "FY2024 Comparative Basis", FY2023AsReported: "FY2023 As-Reported Basis",
  event: "Proceeding ID", risk: "Risk Disclosure", charge: "Recorded Accrual", inv22: "FY2022 Inventory",
  inv23: "FY2023 Inventory", inv24: "FY2024 Inventory", cost23: "FY2023 Cost of Sales",
  cost24: "FY2024 Cost of Sales", basis: "Reporting Scope",
};
const relabel = value => labels[value] || value;

const SHACL_PRESETS = {
  scope: `@prefix f: <urn:filing-relay:workbench:> .
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

f:CandidateShape a sh:NodeShape ;
  sh:targetClass f:Candidate ;
  sh:property [ sh:path f:requiredContext ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ] ;
  sh:property [ sh:path f:context ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ;
    sh:equals f:requiredContext ; sh:message "The fact context must equal the task context." ] ;
  sh:property [ sh:path f:amount ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:decimal ] ;
  sh:property [ sh:path f:factId ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ] .`,
  strict_decimal: `@prefix f: <urn:filing-relay:workbench:> .
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

f:CandidateShape a sh:NodeShape ;
  sh:targetClass f:Candidate ;
  sh:property [ sh:path f:requiredContext ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ] ;
  sh:property [ sh:path f:context ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ;
    sh:equals f:requiredContext ; sh:message "Comparative reporting scope must match exactly." ] ;
  sh:property [ sh:path f:amount ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:decimal ;
    sh:minExclusive 0 ; sh:message "Financial amounts must be strictly positive decimals." ] ;
  sh:property [ sh:path f:factId ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ] .`,
};

const state = {
  cases: {}, scenario: "scope", run: null, selected: null, worker: null,
  busy: false, stage: -1, tab: "shacl", shaclDraft: "",
};
const output = byId("output");

const composer = element("form", undefined, "composer");
const input = element("input");
input.type = "text";
input.id = "chat-input";
input.name = "message";
input.maxLength = 480;
input.required = true;
input.autocomplete = "off";
const send = element("button", "Send", "action");
send.type = "submit";
composer.append(input, send);
composer.addEventListener("submit", event => {
  event.preventDefault();
  sendChat(input.value);
});

function pill(title, variant = "") {
  return element("span", title, "pill " + variant);
}

function details(title, value) {
  const box = element("details");
  box.append(element("summary", title));
  box.append(element("pre", typeof value === "string" ? value : JSON.stringify(value, null, 2), "code"));
  return box;
}

function pane(id, title, status) {
  const box = element("section", undefined, "panel");
  box.id = id;
  box.setAttribute("aria-labelledby", id + "-title");
  const top = element("header", undefined, "pane-head");
  const heading = element("h2", title);
  heading.id = id + "-title";
  top.append(heading);
  if (status) top.append(status);
  const body = element("div", undefined, "pane-body");
  body.tabIndex = 0;
  box.append(top, body);
  return {box, body, top};
}

function recordLine(box, label, value) {
  const row = element("div", undefined, "row");
  row.append(element("span", label, "label"), element("strong", value));
  box.append(row);
  return row;
}

function evidence(box, proof) {
  const block = element("div", undefined, "proof");
  block.append(element("div", proof.section, "label"), element("p", proof.quote));
  if (proof.url) {
    const anchor = element("a", "Open SEC 10-K Source Filing ↗", "source");
    anchor.href = proof.url;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    block.append(anchor);
  }
  box.append(block);
}

function message(who, text, type) {
  const box = element("div", undefined, "message " + type);
  box.append(element("span", who, "speaker"), element("p", text));
  return box;
}

function showFact(id) {
  state.selected = id;
  state.tab = "evidence";
  renderPanes();
  const sel = byId("fact-select");
  if (sel) sel.focus();
}

function chat(run) {
  const pending = run?.review_status === "pending";
  const heldByReviewer = run?.review_status === "hold";
  const held = heldByReviewer || run?.generation?.status === "held";
  const status = pending ? pill("Analyst Review Required", "negative") :
    (run?.answer ? pill(heldByReviewer ? "Held by Analyst" : (held ? "Model Output Held" : "Verified Answer"), held ? "negative" : "positive") : pill("Chat-First Workbench"));
  const {box, body} = pane("chat", "Analyst Conversation", status);
  body.classList.add("stack");

  if (!run) {
    const empty = element("div", undefined, "chat-empty");
    empty.append(
      element("h3", "Verify SEC Filing Facts Before Answering"),
      element("p", "Start with a real SEC scenario below or type a question. Filing Relay intercepts scope mismatches via SHACL and blocks unauthorized agent handoffs via Relate MAY_SEND policies."),
    );
    const starters = element("div", undefined, "starter-grid");
    for (const key of ["scope", "route"]) {
      const task = state.cases[key];
      if (!task) continue;
      const btn = element("button", undefined, "starter-btn");
      btn.type = "button";
      btn.append(element("strong", `${key === "scope" ? "Scenario 1 · Live SHACL Repair" : "Scenario 2 · Relate Policy Gate"} — ${task.title}`), document.createTextNode(task.question));
      btn.addEventListener("click", () => sendChat(task.question));
      starters.append(btn);
    }
    empty.append(starters);
    body.append(empty);
  } else {
    body.append(message("Financial Analyst", run.question, "user"));
    const warning = run?.gate.status === "blocked" || run?.checks.before?.conforms === false;
    if (run?.draft) {
      const speaker = run.scenario === "route" ? "Injected Agent Handoff · Policy Test" :
        (run.draft.includes("7.78") ? "Unverified LLM Draft · Wrong Comparative Scope" : "Candidate Draft");
      body.append(message(speaker, run.draft, warning ? "rejected" : ""));
    }
    if (run?.decision) {
      body.append(message(warning ? "Filing Relay Guardrail Triggered" : "Guardrail Passed", run.decision, warning ? "rejected" : ""));
    }
    for (const turn of run?.turns || []) {
      body.append(message("Financial Analyst", turn.message, "user"));
      if (turn.reply) body.append(message("Relate & SHACL Explanation", turn.reply, ""));
    }
    if (run?.answer) {
      const final = message(held ? "Answer Held Safely" : "Verified Filing Relay Answer", run.answer, held ? "rejected" : "accepted");
      if (run.calculation) final.append(element("div", run.calculation, "formula"));
      if (run.custom_shacl_applied) {
        final.append(element("div", `Live SHACL Rule Applied · SHA-256 ${run.shapes_sha256.slice(0, 12)}`, "constraint"));
      }
      const sources = element("div", undefined, "answer-sources");
      sources.append(element("span", "Verified Citations:", "label"));
      for (const receipt of run.checks.after) {
        const fact = run.facts.find(item => item.id === receipt.fact_id);
        if (!fact) continue;
        const button = element("button", `FY${fact.year} ${relabel(fact.concept)} ($${fact.value}M)`, "source-chip");
        button.type = "button";
        button.addEventListener("click", () => showFact(fact.id));
        sources.append(button);
      }
      if (sources.childElementCount > 1) final.append(sources);
      body.append(final);
    }
  }

  const controls = element("div", undefined, "chat-controls");
  if (pending) {
    const choices = element("div", undefined, "review-choices");
    const primaryText = run.scenario === "scope" ? "Apply SHACL Rule & Recheck" : "Recheck with Relate";
    const opts = [
      ["Why did this fail?", "why", false],
      [primaryText, "recheck", true],
      ["Hold Answer", "hold", false],
    ];
    for (const [label, cmd, isPrimary] of opts) {
      const button = element("button", label, "choice" + (isPrimary ? " primary-choice" : ""));
      button.type = "button";
      button.disabled = state.busy;
      button.addEventListener("click", () => {
        const customShapes = isPrimary && state.shaclDraft.trim() ? state.shaclDraft : null;
        sendChat(isPrimary ? label : cmd, customShapes);
      });
      choices.append(button);
    }
    controls.append(choices);
  }
  input.maxLength = pending ? 160 : 480;
  input.placeholder = pending ? "Type 'why', 'recheck', or 'hold'…" : "Ask a cross-domain SEC 10-K filing question…";
  input.setAttribute("aria-label", pending ? "Review command" : "SEC filing question");
  input.disabled = state.busy;
  send.disabled = state.busy;
  controls.append(composer);
  box.append(controls);
  return box;
}

function checkRow(box, title, report) {
  const row = recordLine(box, title, `${relabel(report.actual)} → ${relabel(report.expected)}`);
  if (report.fact_id === state.selected) row.classList.add("linked");
  row.append(pill(report.conforms ? "Conforms" : "Violation", report.conforms ? "positive" : "negative"));
  const constraints = new Set(report.findings.map(finding => `${finding.path} · ${finding.constraint}`));
  for (const constraint of constraints) row.append(element("div", constraint, "constraint"));
  const link = element("button", "Inspect Fact", "inline-link");
  link.type = "button";
  link.addEventListener("click", () => showFact(report.fact_id));
  row.append(link);
}

function renderShaclContent(body, run) {
  const before = run?.checks.before;
  const batch = run?.checks.after || [];
  if (!before) {
    body.append(element("p", "When a filing question runs, pySHACL validates candidate numeric facts, units, and comparative reporting scopes here.", "summary"));
    return;
  }
  checkRow(body, "Pre-Check Candidate", before);
  for (const receipt of batch) {
    const amount = receipt.amount.replace(/^[-0-9]+/, value => value.replace(/\B(?=(\d{3})+(?!\d))/g, ","));
    checkRow(body, `Verified · $${amount}M`, receipt);
  }

  // Interactive Live SHACL Rule Editor
  const pending = run.review_status === "pending";
  if (!state.shaclDraft && run.shapes) state.shaclDraft = run.shapes.trim();
  const editor = element("div", undefined, "shacl-editor-box");
  const head = element("div", undefined, "shacl-editor-head");
  head.append(
    element("strong", pending ? "Interactive SHACL Rule Editor (Live pySHACL)" : "Persisted SHACL Shape (Relate Audit)"),
    pill(`SHA ${run.shapes_sha256 ? run.shapes_sha256.slice(0, 8) : "live"}`, run.custom_shacl_applied ? "positive" : ""),
  );
  editor.append(head);

  if (pending) {
    const presets = element("div", undefined, "preset-row");
    const p1 = element("button", "Preset: Comparative Scope (sh:equals)", "preset-btn");
    p1.type = "button";
    p1.addEventListener("click", () => { state.shaclDraft = SHACL_PRESETS.scope; renderPanes(); });
    const p2 = element("button", "Preset: + Positive Decimal (minExclusive 0)", "preset-btn");
    p2.type = "button";
    p2.addEventListener("click", () => { state.shaclDraft = SHACL_PRESETS.strict_decimal; renderPanes(); });
    presets.append(p1, p2);
    editor.append(presets);
  }

  const ta = element("textarea", undefined, "shacl-textarea");
  ta.id = "shacl-rule-editor";
  ta.value = state.shaclDraft || run.shapes || "";
  ta.readOnly = !pending;
  ta.setAttribute("aria-label", "SHACL Turtle Rule");
  ta.addEventListener("input", () => { state.shaclDraft = ta.value; });
  editor.append(ta);

  if (pending) {
    const actions = element("div", undefined, "shacl-editor-actions");
    actions.append(element("span", "Runs live pySHACL & commits shapes_sha256 to Relate", "shacl-hint"));
    const applyBtn = element("button", "Apply SHACL Rule & Recheck →", "action emerald");
    applyBtn.id = "apply-shacl-btn";
    applyBtn.type = "button";
    applyBtn.disabled = state.busy;
    applyBtn.addEventListener("click", () => sendChat("Apply SHACL Rule & Recheck", ta.value));
    actions.append(applyBtn);
    editor.append(actions);
  }
  body.append(editor);
}

function renderEvidenceContent(body, run) {
  const known = run?.facts || [];
  const entities = [...known];
  if (run?.candidate && !known.some(fact => fact.id === run.candidate.fact_id)) {
    entities.unshift({...run.candidate, id: run.candidate.fact_id, year: run.candidate.period,
      blocked: run.checks.before?.conforms === false, candidate: true});
  }
  if (!entities.length) {
    body.append(element("p", "Verified facts, SEC 10-K verbatim quotes, and executed Relate Cypher queries appear here.", "summary"));
    return;
  }
  const selected = entities.find(fact => fact.id === state.selected) || entities[0];
  const chooser = element("select", undefined, "fact-select");
  chooser.id = "fact-select";
  chooser.setAttribute("aria-label", "Select fact to inspect");
  for (const fact of entities) {
    const option = element("option", `FY${fact.year} · ${relabel(fact.concept)} · ${fact.value}`);
    option.value = fact.id;
    chooser.append(option);
  }
  chooser.value = selected.id;
  chooser.addEventListener("change", () => showFact(chooser.value));

  const path = element("div", undefined, "path");
  path.append(
    element("span", relabel(selected.concept), "node"),
    element("span", "← INSTANCE_OF", "edge"),
    element("span", selected.blocked ? "Held (Scope Mismatch)" : (selected.candidate ? "Candidate Fact" : "Verified Fact"),
      selected.blocked ? "node negative" : "node"),
    element("span", "EVIDENCED_BY →", "edge"),
    element("span", "SEC Filing", "node"),
  );
  body.append(chooser, path);
  recordLine(body, "Reporting Scope", relabel(selected.scope));
  evidence(body, selected.evidence);
  if (run.query) {
    const det = details("Executed Relate Cypher", run.query);
    det.open = true;
    body.append(det);
  }
  body.append(details("Fact Payload & Source Hash", selected));
}

function inspector(run) {
  const box = element("section", undefined, "panel");
  box.id = "inspector";
  const top = element("header", undefined, "pane-head");
  const tabs = element("div", undefined, "tabs");
  tabs.setAttribute("role", "tablist");

  const t1 = element("button", "SHACL Rules & Editor", "tab-btn");
  t1.type = "button";
  t1.id = "tab-shacl";
  t1.setAttribute("role", "tab");
  t1.setAttribute("aria-selected", String(state.tab === "shacl"));
  t1.addEventListener("click", () => { state.tab = "shacl"; renderPanes(); });

  const t2 = element("button", `Evidence & Cypher${run?.facts?.length ? ` (${run.facts.length})` : ""}`, "tab-btn");
  t2.type = "button";
  t2.id = "tab-evidence";
  t2.setAttribute("role", "tab");
  t2.setAttribute("aria-selected", String(state.tab === "evidence"));
  t2.addEventListener("click", () => { state.tab = "evidence"; renderPanes(); });

  tabs.append(t1, t2);
  top.append(tabs);

  const before = run?.checks.before;
  const batch = run?.checks.after || [];
  if (batch.length) top.append(pill(`SHACL ${batch.filter(r => r.conforms).length}/${batch.length} Pass`, "positive"));
  else if (before) top.append(pill(before.conforms ? "SHACL Conforms" : "SHACL Violation", before.conforms ? "positive" : "negative"));

  const body = element("div", undefined, "pane-body");
  body.tabIndex = 0;
  if (state.tab === "shacl") renderShaclContent(body, run);
  else renderEvidenceContent(body, run);

  box.append(top, body);
  return box;
}

function arrow(context, from, to, kind) {
  const [x1, y1] = from;
  const [x2, y2] = to;
  const dx = Math.sign(x2 - x1);
  const dy = Math.sign(y2 - y1);
  const start = dx ? [x1 + dx * 91, y1] : [x1 + 70, y1 + dy * 12];
  const end = dx ? [x2 - dx * 91, y2] : [x2 + 70, y2 - dy * 12];
  const bend = dx ? [(start[0] + end[0]) / 2, (start[1] + end[1]) / 2 + dx * 16] :
    [Math.max(x1, x2) + 158, (y1 + y2) / 2];
  const [ex, ey] = end;
  const [cx, cy] = bend;
  const angle = Math.atan2(ey - cy, ex - cx);
  context.strokeStyle = {
    assigned: "#64748b", allowed: "#cbd5e1", observed: "#059669", blocked: "#dc2626", checked: "#7c3aed",
  }[kind];
  context.lineWidth = kind === "observed" || kind === "blocked" ? 3.0 : 2;
  context.setLineDash(kind === "observed" ? [] : [6, 5]);
  context.beginPath();
  context.moveTo(...start);
  context.quadraticCurveTo(cx, cy, ex, ey);
  context.stroke();
  context.setLineDash([]);
  context.beginPath();
  context.moveTo(ex - 10 * Math.cos(angle - 0.45), ey - 10 * Math.sin(angle - 0.45));
  context.lineTo(ex, ey);
  context.lineTo(ex - 10 * Math.cos(angle + 0.45), ey - 10 * Math.sin(angle + 0.45));
  context.stroke();
}

function agentGraph(run) {
  const session = run?.session;
  const calls = run?.calls || [];
  const {box, body} = pane("agents", "Relate Agent Handoff Graph",
    session?.allowed_edges ? pill(`${session.observed_edges.length} Authorized Transfers`, session.observed_edges.length ? "positive" : "") : null);
  if (!session?.allowed_edges) {
    body.append(element("p", "Ask a question to visualize specialist assignments, MAY_SEND policies, and observed SENT handoffs inside Relate.", "summary"));
    return box;
  }
  const work = session.assignments || Object.fromEntries(
    Object.entries(session.requirements).map(([step, need]) => [step, need.worker]));
  const workers = [...new Set(Object.values(work).filter(Boolean))];
  const positions = {Question: [105, 129], Assembler: [672, 87], Review: [672, 186]};
  workers.forEach((worker, index) => {
    positions[worker] = [368, workers.length === 1 ? 129 : 43 + index * 164 / (workers.length - 1)];
  });
  const chart = element("div", undefined, "agent-graph");
  const canvas = element("canvas");
  canvas.width = 800;
  canvas.height = 250;
  canvas.setAttribute("aria-hidden", "true");
  chart.append(canvas);
  const context = canvas.getContext("2d");
  const edges = session.observed_edges;
  const line = (from, to, kind) => {
    if (positions[from] && positions[to]) arrow(context, positions[from], positions[to], kind);
  };
  workers.forEach(worker => line("Question", worker, "assigned"));
  for (const [from, to] of session.allowed_edges) {
    if (!edges.some(([sender, receiver]) => sender === from && receiver === to)) line(from, to, "allowed");
  }
  for (const [from, to] of edges) line(from, to, "observed");
  if (run.gate.status === "blocked") line(run.gate.sender, run.gate.receiver, "blocked");
  if (run.checks.before) line("Question", "Review", "checked");
  if (run.checks.after.length) line("Assembler", "Review", "checked");

  const reviewState = run.review_status === "hold" ? "Held" :
    (run.answer ? "Verified" : (run.checks.before ? "Gate Paused" : "Pending"));
  for (const [role, [x, y]] of Object.entries(positions)) {
    const jobs = Object.entries(work).filter(([, owner]) => owner === role);
    let title = role;
    let subtitle = `${jobs.length} task${jobs.length === 1 ? "" : "s"}`;
    if (role === "Question") [title, subtitle] = ["Question", "Task Split"];
    if (role === "Assembler") [title, subtitle] = ["Assembler", run.answer ? "Cited Answer" : "Waiting"];
    if (role === "Review") [title, subtitle] = ["SHACL", reviewState];
    const button = element("button", title, "agent-node");
    button.type = "button";
    button.dataset.role = role;
    button.style.left = `${100 * x / canvas.width}%`;
    button.style.top = `${100 * y / canvas.height}%`;
    button.append(element("small", subtitle));
    const statuses = jobs.map(([step]) => session.requirements[step]?.status).filter(Boolean);
    if (statuses.includes("not_found")) button.classList.add("warning");
    else if (statuses.includes("verified")) button.classList.add("finished");
    if (role === "Review") {
      if (run.checks.after.length) button.classList.add("finished");
      else if (run.checks.before?.conforms === false) button.classList.add("warning");
    }
    button.setAttribute("aria-pressed", String(state.worker === role));
    button.addEventListener("click", () => {
      state.worker = role;
      if (role === "Review") state.tab = "shacl";
      renderPanes();
    });
    chart.append(button);
  }
  body.append(chart);

  const legend = element("div", undefined, "graph-legend");
  for (const [kind, name] of [["assigned", "Assigned"], ["allowed", "MAY_SEND"],
    ["observed", "SENT (Verified)"], ["checked", "SHACL"], ["blocked", "BLOCKED"]]) {
    if (kind !== "blocked" || run.gate.status === "blocked") legend.append(element("span", name, kind));
  }
  body.append(legend);
  const paths = recordLine(body, session.pattern === "star" ? "Fixed Star" : "Relate Ontology Routing",
    `${session.allowed_edges.length} MAY_SEND · ${edges.length} SENT · ${calls.length} Tool Calls`);
  if (run.gate.status === "blocked") {
    paths.append(element("div", `BLOCKED: ${run.gate.sender} → ${run.gate.receiver} (no MAY_SEND edge)`, "blocked-path"));
  }
  return box;
}

function renderPanes(scrollChat = false) {
  const run = state.run;
  const scroll = Array.from(output.children, paneEl => paneEl.querySelector(".pane-body")?.scrollTop || 0);
  output.replaceChildren(chat(run), agentGraph(run), inspector(run));
  scroll.forEach((offset, index) => {
    const pb = output.children[index]?.querySelector(".pane-body");
    if (pb) pb.scrollTop = offset;
  });
  if (scrollChat) {
    const conversation = output.querySelector("#chat .pane-body");
    if (conversation) conversation.scrollTop = conversation.scrollHeight;
  }
}

function render(scrollChat) {
  const task = state.cases[state.scenario];
  if (!task) return;
  const run = state.run;
  const pending = run?.review_status === "pending";
  byId("title").textContent = run ? task.title : "SEC Filing Verification Chat";
  byId("description").textContent = run ? task.description : "Ask a cross-domain SEC filing question. Relate validates scope rules (SHACL) and handoff policies (MAY_SEND) before answering.";
  byId("origin").textContent = run ? task.origin : "Filing Relay · Built on Relate by Neo4j";
  const label = state.busy ? "Running…" : pending ? "Review Required" :
    run?.review_status === "hold" ? "Held" : run?.answer ? "Verified" : "Ready";
  byId("state").textContent = label;
  byId("state").className = "state" + (pending ? " negative" : run?.answer && !state.busy && label !== "Held" ? " positive" : "");
  byId("pattern").disabled = state.busy || pending;
  const restart = byId("new-chat");
  if (restart) {
    restart.disabled = state.busy;
    restart.hidden = !run;
  }
  for (const button of byId("cases").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(Boolean(run) && button.dataset.case === state.scenario));
    button.disabled = state.busy || pending;
  }
  [...byId("stages").children].forEach((step, index) => {
    const skipped = (label === "Held" && index === 3) || (run?.review_status === "complete" && index === 2);
    const current = index === state.stage;
    step.className = skipped ? "skipped" : (current ? "current" : (index < state.stage ? "seen" : ""));
    if (index === 2) step.textContent = skipped ? "Auto-Passed" : "Analyst Gate";
    if (index === 3) step.textContent = skipped ? "Recheck Skipped" : "Relate Recheck";
    if (current) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  });
  renderPanes(scrollChat);
  const footer = byId("session-footer");
  footer.textContent = run?.session ?
    `Run ${run.session.request_id}${run.session.release ?
      `  ·  Ontology Release ${run.session.release.slice(0, 12)}  ·  Policy ${run.session.policy.slice(0, 12)}` : ""}` : "";
}

function showError(text) {
  byId("alert").textContent = text;
  byId("alert").hidden = !text;
}

async function fetchJson(path) {
  const response = await fetch(path);
  const body = await response.json();
  if (!response.ok) throw new Error(body.detail || "Server request failed.");
  return body;
}

function setRunUrl(id) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("run", id);
  else url.searchParams.delete("run");
  history.replaceState(null, "", url);
}

function update(event, data) {
  const run = state.run;
  switch (event) {
    case "start":
      state.scenario = data.case;
      state.shaclDraft = "";
      state.tab = data.case === "scope" ? "shacl" : "evidence";
      state.run = {
        scenario: data.case, question: data.question, review_status: "starting",
        session: {request_id: data.request_id, pattern: data.pattern, handoffs: [], observed_edges: [], requirements: {}},
        facts: [], calls: [], checks: {before: null, after: []}, gate: {}, dependencies: [], turns: [],
      };
      state.worker = null;
      state.selected = null;
      state.stage = -1;
      setRunUrl();
      break;
    case "draft":
      Object.assign(run, data);
      state.stage = 1;
      break;
    case "validation":
      run.checks.before = data.before;
      run.gate = data.gate;
      run.decision = data.decision;
      if (data.before && !data.before.conforms) state.tab = "shacl";
      break;
    case "plan":
      Object.assign(run.session, data);
      run.dependencies = data.dependencies;
      state.stage = run.review_status === "pending" ? 3 : 0;
      break;
    case "step":
      run.session.requirements[data.id] = {status: data.outcome.status};
      for (const call of data.outcome.calls) run.calls.push({...call, step: data.id, elapsed: call.elapsed_ms});
      if (data.outcome.status === "verified") {
        const fact = data.outcome.fact;
        if (!run.facts.some(item => item.id === fact.fact_id)) {
          run.facts.push({...fact, id: fact.fact_id, year: fact.period, evidence: data.outcome.evidence});
        }
      }
      for (const handoff of data.handoffs) {
        run.session.handoffs.push(handoff);
        if (!run.session.observed_edges.some(([from, to]) => from === handoff.sender && to === handoff.receiver)) {
          run.session.observed_edges.push([handoff.sender, handoff.receiver]);
        }
      }
      break;
    case "batch":
      run.checks.after = data.receipts;
      break;
    case "review":
    case "complete":
      if (run.session.request_id !== data.session.request_id) throw new Error("Run ID mismatch.");
      state.run = data;
      state.shaclDraft = data.shapes ? data.shapes.trim() : state.shaclDraft;
      state.stage = event === "review" ? 2 : 4;
      if (event === "complete" && data.scenario === "route") state.tab = "evidence";
      setRunUrl(data.session.request_id);
      break;
    case "error": throw new Error(data.detail);
  }
  render(["start", "draft", "validation", "review", "complete"].includes(event));
}

async function sendChat(value, customShapes = null) {
  const messageText = value.trim();
  if (!messageText || state.busy) return;
  const checkpoint = state.run?.review_status === "pending" ? state.run.session.request_id : null;
  const path = checkpoint ? "/api/review/" + checkpoint : "/api/chat";
  const body = checkpoint
    ? (customShapes ? {message: messageText, shapes: customShapes} : {message: messageText})
    : {question: messageText, pattern: byId("pattern").value};
  input.value = "";
  state.busy = true;
  showError("");
  render();
  try {
    const response = await fetch(path, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error((await response.json()).detail || "Server request failed.");
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    let finished = false;
    try {
      while (true) {
        const {done, value: chunk} = await reader.read();
        if (done) break;
        buffer += chunk;
        const records = buffer.split("\n");
        buffer = records.pop();
        for (const line of records) {
          const {event, data} = JSON.parse(line);
          update(event, data);
          finished = event === "review" || event === "complete";
          if (["plan", "draft", "validation", "step", "batch"].includes(event)) {
            await new Promise(resolve => setTimeout(resolve, 160));
          }
        }
      }
    } finally {
      reader.releaseLock();
    }
    if (buffer || !finished) throw new Error("Stream ended before verification completed.");
  } catch (error) {
    if (checkpoint) {
      try {
        state.run = await fetchJson("/api/run/" + checkpoint);
        state.stage = state.run.review_status === "pending" ? 2 : 4;
      } catch {}
    }
    input.value = messageText;
    showError(error.message);
  } finally {
    state.busy = false;
    render();
    input.focus({preventScroll: true});
  }
}

function clearChat() {
  state.run = null;
  state.worker = null;
  state.selected = null;
  state.shaclDraft = "";
  state.tab = "shacl";
  state.stage = -1;
  input.value = "";
  setRunUrl();
  showError("");
  render();
  input.focus({preventScroll: true});
}

async function init() {
  try {
    const config = await fetchJson("/api/config");
    state.cases = config.cases;
    state.traceTimeline = config.trace_timeline;
    const restart = element("button", "+ New Chat", "action");
    restart.id = "new-chat";
    restart.type = "button";
    restart.addEventListener("click", clearChat);
    byId("pattern").after(restart);
    for (const key of ["scope", "route"]) {
      const task = state.cases[key];
      const button = element("button", task.title, "case");
      button.type = "button";
      button.dataset.case = key;
      button.append(element("small", task.description));
      button.addEventListener("click", () => {
        if (state.run) clearChat();
        input.value = task.question;
        input.focus();
      });
      byId("cases").append(button);
    }
    const previous = new URL(location.href).searchParams.get("run");
    if (previous && /^[a-f0-9]{32}$/.test(previous)) {
      state.run = await fetchJson("/api/run/" + previous);
      state.scenario = state.run.scenario;
      state.shaclDraft = state.run.shapes ? state.run.shapes.trim() : "";
      byId("pattern").value = state.run.session.pattern;
      state.stage = state.run.review_status === "pending" ? 2 : 4;
    }
    render(Boolean(state.run));
  } catch (error) {
    showError(error.message);
    render();
  }
}

init();
