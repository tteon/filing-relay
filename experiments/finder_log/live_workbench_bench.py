"""Compare workbench routing on one live SEC question and verify OTLP correlation."""

import argparse
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import statistics
import subprocess
import sys
from threading import Lock, Thread
from time import monotonic, sleep
from urllib.request import Request, urlopen

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from filing_telemetry import recent_spans


def collector(port):
    records = []
    mutex = Lock()

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", 0))
            if self.path != "/v1/traces" or not 0 < size <= 8 * 1024 * 1024:
                self.send_error(400)
                return
            batch = ExportTraceServiceRequest.FromString(self.rfile.read(size))
            rows = []
            for resource in batch.resource_spans:
                attrs = {item.key: item.value.string_value for item in resource.resource.attributes}
                for scope in resource.scope_spans:
                    for entry in scope.spans:
                        values = {item.key: getattr(item.value, item.value.WhichOneof("value"))
                                  for item in entry.attributes
                                  if item.value.WhichOneof("value") in {"string_value", "int_value", "double_value",
                                                                        "bool_value"}}
                        rows.append({"name": entry.name, "kind": entry.kind, "service": attrs.get("service.name"),
                                     "trace_id": entry.trace_id.hex(), "span_id": entry.span_id.hex(),
                                     "parent_id": entry.parent_span_id.hex(), "attributes": values})
            with mutex:
                records.extend(rows)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()

    return ThreadingHTTPServer(("127.0.0.1", port), Receiver), records, mutex


def submit(base, pattern):
    payload = json.dumps({"case": "scope", "pattern": pattern}).encode()
    req = Request(base + "/api/run", data=payload, headers={"Origin": base, "Content-Type": "application/json"})
    started = monotonic()
    with urlopen(req, timeout=70) as response:
        body = json.load(response)
    elapsed = monotonic() - started
    entry = body["generation"]
    receipt = entry.get("receipt", {})
    return {"run_id": body["session"]["request_id"], "pattern": pattern, "duration_s": elapsed,
            "verified": entry["status"] == "verified", "answer": body["answer"],
            "calculator": entry.get("calculator", False),
            "operand_ids": entry.get("operand_ids", []), "usage": receipt.get("usage", {}),
            "model_response_id": receipt.get("response", {}).get("id"), "proposal": receipt.get("content"),
            "tool_calls": body["session"]["tool_calls"], "handoffs": len(body["session"]["handoffs"])}


def correlate(rows, app, server):
    by_run = defaultdict(list)
    for entry in app:
        if ident := entry["attributes"].get("filing.run_id"):
            by_run[ident].append(entry)
    for row in rows:
        spans = by_run[row["run_id"]]
        named = {entry["name"]: entry for entry in spans}
        names = {"review.replay", "filing.request", "gen_ai.chat", "relate.persist_execution",
                 "validation.turnover_inputs", "validation.generated_answer"}
        if row["calculator"]:
            names.add("tool.decimal_turnover")
        if not names <= named.keys():
            continue
        client = named["gen_ai.chat"]["context"]
        trace_id, span_id = (client[key].removeprefix("0x") for key in ("trace_id", "span_id"))
        engine = [entry for entry in server if entry["trace_id"] == trace_id
                  and entry["attributes"].get("gen_ai.request.id") == row["model_response_id"]
                  and entry["kind"] == 2 and entry["parent_id"] == span_id]
        if engine:
            row["trace_id"] = trace_id
            row["engine"] = engine
            row["app_spans"] = sorted(names)


def measure(args):
    args.out.mkdir()
    http, records, mutex = collector(args.otlp_port)
    Thread(target=http.serve_forever, daemon=True).start()
    app_trace = args.out / "app-spans.jsonl"
    try:
        with (args.out / "web.log").open("w") as log, subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("web_demo.py")), "--port", "0",
             "--vllm-endpoint", args.endpoint, "--vllm-model", args.model, "--trace-file", str(app_trace),
             "--store", str(args.out / "relate"), *(["--calculator"] if args.calculator else [])],
            stdout=subprocess.PIPE, stderr=log, text=True,
        ) as child:
            try:
                banner = child.stdout.readline().strip()
                if not banner.startswith("Filing Relay http://127.0.0.1:"):
                    raise RuntimeError("workbench startup failed")
                base = banner.rsplit(" ", 1)[1]
                warmup = [submit(base, arm) for arm in ("star", "ontology")]
                rows = []
                for window in range(args.rounds):
                    order = ("star", "ontology") if window % 2 == 0 else ("ontology", "star")
                    for arm in order:
                        for _ in range(args.repeats):
                            rows.append(submit(base, arm) | {"window": window})
                for _ in range(30):
                    with mutex:
                        correlate(rows, recent_spans(app_trace, byte_limit=16 * 1024 * 1024), records)
                    if all("engine" in row for row in rows):
                        break
                    sleep(1)
            finally:
                child.terminate()
    finally:
        http.shutdown()
        http.server_close()
    arms = {}
    for arm in ("star", "ontology"):
        trials = [row for row in rows if row["pattern"] == arm]
        durations = sorted(row["duration_s"] for row in trials)
        valid = sum(row["verified"] for row in trials)
        arms[arm] = {"requests": len(trials), "verified": valid,
                     "traced": sum("engine" in row for row in trials),
                     "p50_ms": 1000 * statistics.median(durations),
                     "p95_ms": 1000 * durations[(95 * len(durations) + 99) // 100 - 1],
                     "verified_per_second": valid / sum(durations),
                     "usage": trials[0]["usage"], "tool_calls": trials[0]["tool_calls"],
                     "handoffs": trials[0]["handoffs"]}
    result = {"arms": arms, "rows": rows, "warmup": warmup, "server_spans_received": len(records),
              "model": args.model, "rounds": args.rounds, "repeats": args.repeats}
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    (args.out / "server-spans.json").write_text(json.dumps(records, indent=2) + "\n")
    print(json.dumps(arms, indent=2))
    if not all("engine" in row for row in rows):
        raise SystemExit("incomplete trace correlation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--otlp-port", type=int, default=37678)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--calculator", action="store_true")
    args = parser.parse_args()
    if args.rounds < 1 or args.repeats < 1:
        parser.error("rounds and repeats must be positive")
    measure(args)
