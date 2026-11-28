const byId = id => document.getElementById(id);
const element = (tag, content, className) => {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (className) node.className = className;
  return node;
};

const labels = {
  TurnoverCost: "Cost of sales", ClosingInventory: "Closing inventory", ReportingBasis: "Reporting basis",
  LossAccrual: "Recorded accrual", ProceedingStatus: "Proceeding status", RiskExposure: "Disclosed risk",
  FY2024Comparative: "FY2024 comparative scope", FY2023AsReported: "FY2023 as-reported scope",
  event: "Identify proceeding", risk: "Check risk", charge: "Check accrual", inv22: "FY2022 closing inventory",
  inv23: "FY2023 closing inventory", inv24: "FY2024 closing inventory", cost23: "FY2023 cost of sales",
  cost24: "FY2024 cost of sales", basis: "Check reporting scope",
};
const relabel = value => labels[value] || value;
const state = {cases: {}, scenario: "scope", run: null, selected: null, worker: null, busy: false, stage: -1};
const output = byId("output");
const reviewChoices = ["Explain", "Recheck", "Hold"];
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
  return {box, body};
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
    const anchor = element("a", "Open SEC 10-K", "source");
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
  renderPanes();
  byId("fact-select").focus();
}

function chat(run) {
  const pending = run?.review_status === "pending";
  const heldByReviewer = run?.review_status === "hold";
  const held = heldByReviewer || run?.generation?.status === "held";
  const status = pending ? pill("Review required", "negative") :
    (run?.answer ? pill(heldByReviewer ? "Held by reviewer" : (held ? "Model output held" : "Verification result"),
      held ? "negative" : "positive") : null);
  const {box, body} = pane("chat", "Chat", status);
  body.classList.add("stack");
  if (run) body.append(message("You", run.question, "user"));
  else body.append(element("p", "Choose an example or ask about Johnson Controls’ inventory turnover.", "summary"));
  const warning = run?.gate.status === "blocked" || run?.checks.before?.conforms === false;
  if (run?.draft) {
    const speaker = run.scenario === "route" ? "Attempted handoff · injected case" :
      (run.draft.includes("7.78") ? "Model draft · recorded run" : "Candidate calculation");
    body.append(message(speaker, run.draft, warning ? "rejected" : ""));
  }
  if (run?.decision) body.append(message(warning ? "Mismatch detected" : "Validation passed", run.decision, warning ? "rejected" : ""));
  for (const turn of run?.turns || []) {
    body.append(message("You", turn.message, "user"));
    if (turn.reply) body.append(message("Verification notes", turn.reply, ""));
  }
  if (run?.answer) {
    const final = message(held ? "Held answer" : "Verified answer", run.answer, held ? "rejected" : "accepted");
    if (run.calculation) final.append(element("div", run.calculation, "formula"));
    const sources = element("div", undefined, "answer-sources");
    sources.append(element("span", "Accepted evidence", "label"));
    for (const receipt of run.checks.after) {
      const fact = run.facts.find(item => item.id === receipt.fact_id);
      if (!fact) continue;
      const button = element("button", `FY${fact.year} ${relabel(fact.concept)}`, "source-chip");
      button.type = "button";
      button.addEventListener("click", () => showFact(fact.id));
      sources.append(button);
    }
    if (sources.childElementCount > 1) final.append(sources);
    body.append(final);
  }
  const controls = element("div", undefined, "chat-controls");
  if (pending) {
    const choices = element("div", undefined, "review-choices");
    for (const choice of reviewChoices) {
      const button = element("button", choice, "choice");
      button.type = "button";
      button.disabled = state.busy;
      button.addEventListener("click", () => sendChat(choice));
      choices.append(button);
    }
    controls.append(choices);
  }
  input.maxLength = pending ? 160 : 480;
  input.placeholder = pending ? "Enter a review action…" : "Ask a financial question…";
  input.setAttribute("aria-label", pending ? "Review action" : "Financial question");
  input.disabled = state.busy;
  send.disabled = state.busy;
  controls.append(composer);
  box.append(controls);
  return box;
}

function graph(run) {
  const {box, body} = pane("graph", "Evidence graph", run?.facts.length ? pill(`Verified facts: ${run.facts.length}`) : null);
  const known = run?.facts || [];
  const entities = [...known];
  if (run?.candidate && !known.some(fact => fact.id === run.candidate.fact_id)) {
    entities.unshift({...run.candidate, id: run.candidate.fact_id, year: run.candidate.period,
      blocked: run.checks.before?.conforms === false, candidate: true});
  }
  if (!entities.length) {
    body.append(element("p", "Select a fact to see its linked source.", "summary"));
    return box;
  }

  const selected = entities.find(fact => fact.id === state.selected) || entities[0];
  const chooser = element("select", undefined, "fact-select");
  chooser.id = "fact-select";
  chooser.setAttribute("aria-label", "Fact to inspect");
  for (const fact of entities) {
    const option = element("option", `FY${fact.year} · ${relabel(fact.concept)} · ${fact.value}`);
    option.value = fact.id;
    chooser.append(option);
  }
  chooser.value = selected.id;
  chooser.addEventListener("change", () => showFact(chooser.value));
  const path = element("div", undefined, "path");
  path.append(element("span", relabel(selected.concept), "node"),
    element("span", "← INSTANCE_OF", "edge"),
    element("span", selected.blocked ? "Held for review" : (selected.candidate ? "Candidate fact" : "Verified fact"),
      selected.blocked ? "node negative" : "node"),
    element("span", "EVIDENCED_BY →", "edge"), element("span", "Source", "node"));
  body.append(chooser, path);
  recordLine(body, "Reporting scope", relabel(selected.scope));
  evidence(body, selected.evidence);
  body.append(details("Fact fields and source IDs", selected));
  if (run.query) body.append(details("Executed Cypher", run.query));
  return box;
}

function check(box, title, report) {
  const row = recordLine(box, title, `${relabel(report.actual)} → ${relabel(report.expected)}`);
  if (report.fact_id === state.selected) row.classList.add("linked");
  row.append(pill(report.conforms ? "Pass" : "Violation", report.conforms ? "positive" : "negative"));
  const constraints = new Set(report.findings.map(finding => `${finding.path} · ${finding.constraint}`));
  for (const constraint of constraints) row.append(element("div", constraint, "constraint"));
  const link = element("button", "View evidence", "inline-link");
  link.type = "button";
  link.addEventListener("click", () => showFact(report.fact_id));
  row.append(link);
}

function shacl(run) {
  const before = run?.checks.before;
  const batch = run?.checks.after || [];
  const status = batch.length ? pill(`Recheck passed ${batch.filter(row => row.conforms).length}/${batch.length}`, "positive") :
    (before ? pill(before.conforms ? "Candidate passed" : "Scope mismatch", before.conforms ? "positive" : "negative") : null);
  const {box, body} = pane("shacl", "SHACL validation", status);
  if (!before) {
    body.append(element("p", "Checks whether draft facts match the question’s scope.", "summary"));
    return box;
  }
  check(body, "Candidate before recheck", before);
  for (const receipt of batch) {
    const amount = receipt.amount.replace(/^[-0-9]+/, value => value.replace(/\B(?=(\d{3})+(?!\d))/g, ","));
    check(body, `After recheck · ${amount}`, receipt);
  }
  if (run.shapes) body.append(details("Shapes and validation receipts", {shapes: run.shapes, ...run.checks}));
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
    assigned: "#658aa4", allowed: "#b1c2d0", observed: "#187853", blocked: "#ab4938", checked: "#77579b",
  }[kind];
  context.lineWidth = kind === "observed" || kind === "blocked" ? 2.9 : 2;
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
  const {box, body} = pane("agents", "Agent execution graph",
    session?.allowed_edges ? pill(`Observed paths: ${session.observed_edges.length}`) : null);
  if (!session?.allowed_edges) {
    body.append(element("p", "Assigned tasks and observed evidence handoffs appear as the request runs.", "summary"));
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

  const reviewState = run.review_status === "hold" ? "Held by reviewer" :
    (run.answer ? "Checks passed" : (run.checks.before ? "Review gate" : "Awaiting checks"));
  for (const [role, [x, y]] of Object.entries(positions)) {
    const jobs = Object.entries(work).filter(([, owner]) => owner === role);
    let title = role;
    let subtitle = `Tasks: ${jobs.length}`;
    if (role === "Question") [title, subtitle] = ["Split question", "Assign roles"];
    if (role === "Assembler") [title, subtitle] = ["Assembler", run.answer ? "Record result" : "Collect evidence"];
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
      renderPanes();
      if (role === "Review") document.querySelector("#shacl .pane-body").focus();
      else if (role === "Assembler" && run.answer) {
        const conversation = document.querySelector("#chat .pane-body");
        conversation.focus();
        conversation.scrollTop = conversation.scrollHeight;
      } else document.querySelector(`.agent-node[data-role="${role}"]`).focus();
    });
    chart.append(button);
  }
  body.append(chart);
  const legend = element("div", undefined, "graph-legend");
  for (const [kind, name] of [["assigned", "Task assignments"], ["allowed", "Allowed handoff"],
    ["observed", "Observed handoff"], ["checked", "Validation"], ["blocked", "Blocked"]]) {
    if (kind !== "blocked" || run.gate.status === "blocked") legend.append(element("span", name, kind));
  }
  body.append(legend);
  const paths = recordLine(body, session.pattern === "star" ? "Fixed star" : "Ontology-guided routing",
    `Allowed paths: ${session.allowed_edges.length} · observed: ${edges.length} · tool reads: ${calls.length}`);
  if (run.candidate_calls?.length) {
    paths.append(element("div", `Draft evidence reads: ${run.candidate_calls.length}`, "constraint"));
  }
  if (session.workers.length > workers.length) {
    paths.append(element("div", `Roles without tasks: ${session.workers.length - workers.length}`, "constraint"));
  }
  if (run.gate.status === "blocked") {
    paths.append(element("div", `${run.gate.sender} → ${run.gate.receiver} blocked`, "blocked-path"));
  }
  if (state.worker && workers.includes(state.worker)) {
    const jobs = Object.entries(work).filter(([, owner]) => owner === state.worker);
    for (const [step] of jobs) {
      const status = session.requirements[step]?.status;
      const name = status === "verified" ? "Verified" : (status ? "Evidence unavailable" : "Assigned");
      const row = recordLine(body, state.worker, relabel(step));
      row.append(pill(name, status === "verified" ? "positive" : (status ? "negative" : "")));
      const used = calls.filter(call => call.step === step);
      if (used.length) row.append(details("Tool inputs and results", used));
    }
  } else {
    const missing = calls.find(call => call.result.status !== "found");
    if (missing) recordLine(body, relabel(missing.step), "Evidence unavailable");
  }
  body.append(details("Assignments, allowed paths, and observed handoffs", {
    assignments: work, workers: session.workers, allowed: session.allowed_edges,
    observed: session.handoffs, dependencies: run.dependencies,
    candidate_calls: run.candidate_calls, calls,
  }));
  return box;
}

function renderPanes(scrollChat = false) {
  const run = state.run;
  const scroll = Array.from(output.children, pane => pane.querySelector(".pane-body").scrollTop);
  output.replaceChildren(chat(run), agentGraph(run), shacl(run), graph(run));
  scroll.forEach((offset, index) => { output.children[index].querySelector(".pane-body").scrollTop = offset; });
  if (scrollChat) {
    const conversation = output.querySelector("#chat .pane-body");
    conversation.scrollTop = conversation.scrollHeight;
  }
}

function render(scrollChat) {
  const task = state.cases[state.scenario];
  if (!task) return;
  const run = state.run;
  const pending = run?.review_status === "pending";
  const held = run?.review_status === "hold";
  byId("title").textContent = run ? task.title : "Answer review";
  byId("description").textContent = run ? task.description : "Follow an answer from task assignment through validation and review.";
  byId("origin").textContent = run ? task.origin : "Filing Relay";
  const label = state.busy ? "Running" : pending ? "Awaiting review" :
    held ? "Held" : run?.answer ? "Verified" : "Ready for a question";
  byId("state").textContent = label;
  byId("state").className = "state" + (pending ? " negative" : run?.answer && !state.busy && !held ? " positive" : "");
  byId("pattern").disabled = state.busy || pending;
  const restart = byId("new-chat");
  restart.disabled = state.busy;
  restart.hidden = !run;
  for (const button of byId("cases").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(Boolean(run) && button.dataset.case === state.scenario));
    button.disabled = state.busy || pending;
  }
  [...byId("stages").children].forEach((step, index) => {
    const skipped = (held && index === 3) || (run?.review_status === "complete" && index === 2);
    const current = index === state.stage;
    step.className = skipped ? "skipped" : (current ? "current" : (index < state.stage ? "seen" : ""));
    if (index === 2) step.textContent = skipped ? "Automatic" : "Reviewer decision";
    if (index === 3) step.textContent = skipped ? "Recheck skipped" : "Recheck evidence";
    if (current) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  });
  renderPanes(scrollChat);
  const footer = byId("session-footer");
  footer.textContent = run?.session ?
    `Run ${run.session.request_id}${run.session.release ?
      `  ·  Financial release ${run.session.release.slice(0, 12)}  ·  Routing policy ${run.session.policy.slice(0, 12)}` : ""}` : "";
  if (run?.session && state.traceTimeline) {
    const timeline = element("a", "Execution timeline");
    timeline.href = "/observability?run=" + encodeURIComponent(run.session.request_id);
    footer.append("  ·  ", timeline);
  }
}

function showError(text) {
  byId("alert").textContent = text;
  byId("alert").hidden = !text;
}

async function fetchJson(path) {
  const response = await fetch(path);
  const body = await response.json();
  if (!response.ok) throw new Error(body.detail || "The server request failed.");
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
      if (run.session.request_id !== data.session.request_id) throw new Error("The run ID does not match.");
      state.run = data;
      state.stage = event === "review" ? 2 : 4;
      setRunUrl(data.session.request_id);
      break;
    case "error": throw new Error(data.detail);
  }
  render(["start", "draft", "validation", "review", "complete"].includes(event));
}

async function sendChat(value) {
  const message = value.trim();
  if (!message || state.busy) return;
  const checkpoint = state.run?.review_status === "pending" ? state.run.session.request_id : null;
  const path = checkpoint ? "/api/review/" + checkpoint : "/api/chat";
  const body = checkpoint ? {message} : {question: message, pattern: byId("pattern").value};
  input.value = "";
  state.busy = true;
  showError("");
  render();
  try {
    const response = await fetch(path, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error((await response.json()).detail || "The server request failed.");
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
    if (buffer || !finished) throw new Error("The connection closed before review completed.");
  } catch (error) {
    if (checkpoint) {
      try {
        state.run = await fetchJson("/api/run/" + checkpoint);
        state.stage = state.run.review_status === "pending" ? 2 : 4;
      } catch {
        // Keep the existing review visible if the server is unavailable.
      }
    }
    input.value = message;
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
    const restart = element("button", "New question", "action");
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
        input.value = task.question;
        input.focus();
      });
      byId("cases").append(button);
    }
    const previous = new URL(location.href).searchParams.get("run");
    if (previous && /^[a-f0-9]{32}$/.test(previous)) {
      state.run = await fetchJson("/api/run/" + previous);
      state.scenario = state.run.scenario;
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
