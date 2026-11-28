const byId = id => document.getElementById(id);
const element = (tag, content, className) => {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (className) node.className = className;
  return node;
};

const labels = {
  TurnoverCost: "매출원가", ClosingInventory: "기말 재고", ReportingBasis: "공시 표시 기준",
  LossAccrual: "인식한 충당금", ProceedingStatus: "소송 상태", RiskExposure: "공시된 위험",
  FY2024Comparative: "FY2024 공시 비교 범위", FY2023AsReported: "FY2023 공시 당시 범위",
  event: "소송 식별", risk: "위험 확인", charge: "충당금 확인", inv22: "FY2022 기말 재고",
  inv23: "FY2023 기말 재고", inv24: "FY2024 기말 재고", cost23: "FY2023 매출원가",
  cost24: "FY2024 매출원가", basis: "보고 범위 확인",
};
const relabel = value => labels[value] || value;
const state = {cases: {}, scenario: "scope", run: null, selected: null, worker: null, busy: false, stage: -1};
const output = byId("output");
const reviewChoices = ["왜 어긋났나요?", "근거로 다시 검증", "여기서 보류"];
const composer = element("form", undefined, "composer");
const input = element("input");
input.type = "text";
input.id = "chat-input";
input.name = "message";
input.maxLength = 480;
input.required = true;
input.autocomplete = "off";
const send = element("button", "전송", "action");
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
    const anchor = element("a", "SEC 10-K 원문 열기", "source");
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
  const held = run?.review_status === "hold";
  const status = pending ? pill("사용자 검토 대기", "negative") :
    (run?.answer ? pill(held ? "사용자 보류" : "검증 결과", held ? "negative" : "positive") : null);
  const {box, body} = pane("chat", "채팅", status);
  body.classList.add("stack");
  if (run) body.append(message("사용자", run.question, "user"));
  else body.append(element("p", "예시 질문을 선택하거나 Johnson Controls 재고회전율을 직접 물어보세요.", "summary"));
  const warning = run?.gate.status === "blocked" || run?.checks.before?.conforms === false;
  if (run?.draft) {
    const speaker = run.scenario === "route" ? "전달 시도 · 오류 주입" :
      (run.draft.includes("7.78") ? "모델 초안 · 실측 재생" : "계산 후보");
    body.append(message(speaker, run.draft, warning ? "rejected" : ""));
  }
  if (run?.decision) body.append(message(warning ? "불일치 검출" : "검증 통과", run.decision, warning ? "rejected" : ""));
  for (const turn of run?.turns || []) {
    body.append(message("사용자", turn.message, "user"));
    if (turn.reply) body.append(message("검증 근거", turn.reply, ""));
  }
  if (run?.answer) {
    const final = message(held ? "보류 기록" : "검증된 답변", run.answer, held ? "rejected" : "accepted");
    if (run.calculation) final.append(element("div", run.calculation, "formula"));
    const sources = element("div", undefined, "answer-sources");
    sources.append(element("span", "채택 근거", "label"));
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
  input.placeholder = pending ? "검토 메시지를 입력하세요…" : "금융 질문을 입력하세요…";
  input.setAttribute("aria-label", pending ? "검토 메시지" : "금융 질문");
  input.disabled = state.busy;
  send.disabled = state.busy;
  controls.append(composer);
  box.append(controls);
  return box;
}

function graph(run) {
  const {box, body} = pane("graph", "근거 그래프", run?.facts.length ? pill(`확인한 사실 ${run.facts.length}개`) : null);
  const known = run?.facts || [];
  const entities = [...known];
  if (run?.candidate && !known.some(fact => fact.id === run.candidate.fact_id)) {
    entities.unshift({...run.candidate, id: run.candidate.fact_id, year: run.candidate.period,
      blocked: run.checks.before?.conforms === false, candidate: true});
  }
  if (!entities.length) {
    body.append(element("p", "선택된 사실과 연결된 공시가 여기에 표시됩니다.", "summary"));
    return box;
  }

  const selected = entities.find(fact => fact.id === state.selected) || entities[0];
  const chooser = element("select", undefined, "fact-select");
  chooser.id = "fact-select";
  chooser.setAttribute("aria-label", "확인할 사실");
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
    element("span", selected.blocked ? "결합 보류" : (selected.candidate ? "후보 사실" : "확인한 사실"),
      selected.blocked ? "node negative" : "node"),
    element("span", "EVIDENCED_BY →", "edge"), element("span", "원문", "node"));
  body.append(chooser, path);
  recordLine(body, "보고 범위", relabel(selected.scope));
  evidence(body, selected.evidence);
  body.append(details("사실 필드와 출처 ID", selected));
  if (run.query) body.append(details("실행한 Cypher", run.query));
  return box;
}

function check(box, title, report) {
  const row = recordLine(box, title, `${relabel(report.actual)} → ${relabel(report.expected)}`);
  if (report.fact_id === state.selected) row.classList.add("linked");
  row.append(pill(report.conforms ? "적합" : "위반", report.conforms ? "positive" : "negative"));
  const constraints = new Set(report.findings.map(finding => `${finding.path} · ${finding.constraint}`));
  for (const constraint of constraints) row.append(element("div", constraint, "constraint"));
  const link = element("button", "근거 보기", "inline-link");
  link.type = "button";
  link.addEventListener("click", () => showFact(report.fact_id));
  row.append(link);
}

function shacl(run) {
  const before = run?.checks.before;
  const batch = run?.checks.after || [];
  const status = batch.length ? pill(`재검증 적합 ${batch.filter(row => row.conforms).length}/${batch.length}`, "positive") :
    (before ? pill(before.conforms ? "후보 적합" : "범위 불일치", before.conforms ? "positive" : "negative") : null);
  const {box, body} = pane("shacl", "SHACL 검증", status);
  if (!before) {
    body.append(element("p", "초안의 사실이 질문의 범위와 맞는지 검사합니다.", "summary"));
    return box;
  }
  check(body, "정정 전 후보", before);
  for (const receipt of batch) {
    const amount = receipt.amount.replace(/^[-0-9]+/, value => value.replace(/\B(?=(\d{3})+(?!\d))/g, ","));
    check(body, `정정 후 · ${amount}`, receipt);
  }
  if (run.shapes) body.append(details("Shapes와 검증 영수증", {shapes: run.shapes, ...run.checks}));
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
  const {box, body} = pane("agents", "에이전트 행동 그래프",
    session?.allowed_edges ? pill(`실제 전달 ${session.observed_edges.length}개`) : null);
  if (!session?.allowed_edges) {
    body.append(element("p", "질문이 들어오면 역할별 작업이 배정됩니다. 실제로 전달된 근거는 실행 후 표시됩니다.", "summary"));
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

  const reviewState = run.review_status === "hold" ? "사용자 보류" :
    (run.answer ? "검사 완료" : (run.checks.before ? "검토 관문" : "검사 대기"));
  for (const [role, [x, y]] of Object.entries(positions)) {
    const jobs = Object.entries(work).filter(([, owner]) => owner === role);
    let title = role;
    let subtitle = `작업 ${jobs.length}개`;
    if (role === "Question") [title, subtitle] = ["질문 분해", "담당 역할 배정"];
    if (role === "Assembler") [title, subtitle] = ["Assembler", run.answer ? "결과 기록" : "근거 수집"];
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
  for (const [kind, name] of [["assigned", "작업 배정"], ["allowed", "허용 전달"],
    ["observed", "실제 전달"], ["checked", "검증 흐름"], ["blocked", "차단"]]) {
    if (kind !== "blocked" || run.gate.status === "blocked") legend.append(element("span", name, kind));
  }
  body.append(legend);
  const paths = recordLine(body, session.pattern === "star" ? "고정 스타" : "온톨로지 라우팅",
    `허용 ${session.allowed_edges.length}개 · 실제 ${edges.length}개 · 재조회 ${calls.length}회`);
  if (run.candidate_calls?.length) {
    paths.append(element("div", `초안 근거 조회 ${run.candidate_calls.length}회`, "constraint"));
  }
  if (session.workers.length > workers.length) {
    paths.append(element("div", `작업 미배정 역할 ${session.workers.length - workers.length}개`, "constraint"));
  }
  if (run.gate.status === "blocked") {
    paths.append(element("div", `${run.gate.sender} → ${run.gate.receiver} 차단`, "blocked-path"));
  }
  if (state.worker && workers.includes(state.worker)) {
    const jobs = Object.entries(work).filter(([, owner]) => owner === state.worker);
    for (const [step] of jobs) {
      const status = session.requirements[step]?.status;
      const name = status === "verified" ? "확인" : (status ? "근거 부족" : "배정");
      const row = recordLine(body, state.worker, relabel(step));
      row.append(pill(name, status === "verified" ? "positive" : (status ? "negative" : "")));
      const used = calls.filter(call => call.step === step);
      if (used.length) row.append(details("도구 입력과 결과", used));
    }
  } else {
    const missing = calls.find(call => call.result.status !== "found");
    if (missing) recordLine(body, relabel(missing.step), "근거 부족");
  }
  body.append(details("배정 · 허용 경로 · 실제 전달", {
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
  byId("title").textContent = run ? task.title : "답변 검증";
  byId("description").textContent = run ? task.description : "에이전트 작업 분기부터 검증과 사용자 개입까지";
  byId("origin").textContent = run ? task.origin : "Filing Relay";
  const label = state.busy ? "실행 중" : pending ? "검토 대기" :
    run?.review_status === "hold" ? "보류" : run?.answer ? "검증 완료" : "질문 대기";
  byId("state").textContent = label;
  byId("state").className = "state" + (pending ? " negative" : run?.answer && !state.busy && label !== "보류" ? " positive" : "");
  byId("pattern").disabled = state.busy || pending;
  const restart = byId("new-chat");
  restart.disabled = state.busy;
  restart.hidden = !run;
  for (const button of byId("cases").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(Boolean(run) && button.dataset.case === state.scenario));
    button.disabled = state.busy || pending;
  }
  [...byId("stages").children].forEach((step, index) => {
    const skipped = (label === "보류" && index === 3) || (run?.review_status === "complete" && index === 2);
    const current = index === state.stage;
    step.className = skipped ? "skipped" : (current ? "current" : (index < state.stage ? "seen" : ""));
    if (index === 2) step.textContent = skipped ? "자동 진행" : "사용자 검토";
    if (index === 3) step.textContent = skipped ? "재조회 생략" : "근거 재조회";
    if (current) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  });
  renderPanes(scrollChat);
  const footer = byId("session-footer");
  footer.textContent = run?.session ?
    `Run ${run.session.request_id}${run.session.release ?
      `  ·  Financial release ${run.session.release.slice(0, 12)}  ·  Routing policy ${run.session.policy.slice(0, 12)}` : ""}` : "";
  if (run?.session && state.traceTimeline) {
    const timeline = element("a", "실행 타임라인");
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
  if (!response.ok) throw new Error(body.detail || "서버 요청에 실패했습니다.");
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
      if (run.session.request_id !== data.session.request_id) throw new Error("실행 ID가 일치하지 않습니다.");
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
    if (!response.ok) throw new Error((await response.json()).detail || "서버 요청에 실패했습니다.");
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
    if (buffer || !finished) throw new Error("검증 결과를 받기 전에 연결이 종료됐습니다.");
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
    const restart = element("button", "새 질문", "action");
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
