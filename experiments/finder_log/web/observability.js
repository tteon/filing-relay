const run = document.getElementById("run");
const output = document.getElementById("traces");
const message = document.getElementById("message");
const replay = document.getElementById("replay");
const query = new URL(location.href).searchParams;
let groups = new Map();

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function millis(iso) {
  const parts = /^(.+)\.(\d+)Z$/.exec(iso);
  return parts ? Date.parse(parts[1] + "Z") + Number("0." + parts[2]) * 1000 : Date.parse(iso);
}

function category(span) {
  if (span.status.status_code === "ERROR") return "error";
  if (span.attributes["db.system.name"]) return "db";
  if (span.name.startsWith("gen_ai.")) return "model";
  if (span.name.startsWith("validation.")) return "validation";
  return "request";
}

function describe(span) {
  const a = span.attributes;
  if (span.name.startsWith("gen_ai.")) {
    const tokens = ["input", "output"].map(kind => {
      const value = a["gen_ai.usage." + kind + "_tokens"];
      return value === undefined ? "" : `${kind === "input" ? "Input" : "Output"} ${value} tokens`;
    }).filter(Boolean);
    return [a["gen_ai.request.model"], ...tokens, a["error.type"]].filter(Boolean).join(" · ");
  }
  if (a["filing.validation.conforms"] !== undefined) {
    const result = `${a["filing.validation.candidates"]} checked · ${a["filing.validation.conforms"] ? "Pass" : "Violation found"}`;
    return a["filing.shape.sha256"] ? result + " · Shape " + a["filing.shape.sha256"].slice(0, 12) : result;
  }
  if (a["filing.ontology.release_id"]) {
    return [a["filing.review.status"], "Ontology " + a["filing.ontology.release_id"].slice(0, 12),
      "Routing " + a["filing.routing.policy_id"].slice(0, 12)].join(" · ");
  }
  return a["filing.lookup.status"] ?? a["filing.review.status"] ?? a["error.type"] ?? "";
}

function drawTrace(bucket) {
  const spans = [...bucket.spans].sort((a, b) => a.start - b.start || b.end - a.end);
  const start = spans[0].start;
  const duration = Math.max(...spans.map(span => span.end)) - start || 1;
  const IDs = new Map(spans.map(span => [span.context.span_id, span]));
  const card = node("article");
  card.append(node("h2", `${spans[0].name} · ${duration.toFixed(2)} ms`),
              node("div", `Trace ${spans[0].context.trace_id}`, "trace-id"));
  const rows = node("div", undefined, "rows");
  for (const span of spans) {
    const row = node("div", undefined, "row");
    const name = node("div", span.name, "name");
    let depth = 0;
    let parent = span.parent_id;
    while (parent && IDs.has(parent) && depth < 5) {
      depth++;
      parent = IDs.get(parent).parent_id;
    }
    name.style.paddingInlineStart = `${depth * 10}px`;
    const description = describe(span);
    if (description) name.append(node("small", description));
    const track = node("div", undefined, "track");
    track.setAttribute("aria-hidden", "true");
    const bar = node("div", undefined, "bar " + category(span));
    bar.style.left = `${100 * (span.start - start) / duration}%`;
    bar.style.width = `${Math.max(0.5, 100 * (span.end - span.start) / duration)}%`;
    track.append(bar);
    row.append(name, track, node("div", (span.end - span.start).toFixed(2) + " ms", "ms"));
    rows.append(row);
  }
  card.append(rows);
  return card;
}

function render() {
  const selected = groups.get(run.value);
  const chronological = [...(selected ?? [])].reverse();
  output.replaceChildren(...chronological.map(drawTrace));
  replay.hidden = !selected?.some(bucket => bucket.spans.some(span => span.name.startsWith("review.")));
  if (!replay.hidden) replay.href = "/?run=" + encodeURIComponent(run.value);
}

async function load() {
  const prior = run.value || query.get("run");
  try {
    const response = await fetch("/api/observability");
    if (!response.ok) throw new Error("Could not load the timeline.");
    const data = await response.json();
    const traces = new Map();
    for (const raw of data.spans) {
      const trace = raw.context.trace_id;
      if (!traces.has(trace)) traces.set(trace, {spans: []});
      const bucket = traces.get(trace);
      bucket.spans.push({...raw, start: millis(raw.start_time), end: millis(raw.end_time)});
      bucket.run = raw.attributes["filing.run_id"] ?? bucket.run;
    }
    const ordered = [...traces.entries()].sort((a, b) => Math.max(...b[1].spans.map(s => s.end)) - Math.max(...a[1].spans.map(s => s.end)));
    groups = new Map();
    for (const [id, bucket] of ordered) {
      const key = bucket.run ?? id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(bucket);
    }
    run.replaceChildren(...[...groups.keys()].map(id => {
      const option = node("option", id);
      option.value = id;
      return option;
    }));
    if (groups.has(prior)) run.value = prior;
    message.textContent = data.enabled ? (groups.size ? "" : "No spans yet. Run a case in the workbench.")
      : "Start the server with --trace-file to collect spans.";
    render();
  } catch (error) {
    message.textContent = error.message;
  }
}

run.addEventListener("change", render);
document.getElementById("refresh").addEventListener("click", load);
load();
