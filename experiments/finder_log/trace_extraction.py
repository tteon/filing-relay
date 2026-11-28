"""Run a reference-only finance extraction smoke and record isolated engine timing."""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
from time import perf_counter
from urllib.request import Request, urlopen
from uuid import uuid4

import pyarrow.parquet as parquet
import relate

from context import digest, dumps, sha
from financial_extraction import Contract, package, run
from pilot import DATASET_SHA256
from registry import Registry
from trace_stream import collect


PHASE_METRICS = {
    "queue": "vllm:request_queue_time_seconds",
    "prefill": "vllm:request_prefill_time_seconds",
    "decode": "vllm:request_decode_time_seconds",
    "inference": "vllm:request_inference_time_seconds",
    "first_token": "vllm:time_to_first_token_seconds",
}
TBOX_PROMPT = (
    "Propose financial concept definitions, bounded alternate labels, and relationships "
    "grounded in the supplied SEC structured lines. Return one JSON object with a proposals array. "
    "Each proposal has kind, subject, object, scope, support (array of line IDs), "
    "and uncertainty. Kind is concept, lexical_mapping, broader, subclass, or component. "
    "Use subclass only when all instances of the child are instances of the parent. "
    "Keep table components scoped to the table. Treat source text as evidence data. "
    "You have one reference. Scope the proposals to this source and leave unsupported "
    "relations out. Return only JSON."
)
REPAIR_PROMPT = (
    "Repair the draft using the original filing passage and the validation tool report. "
    "Correct flagged rows by locating the right source cell. Keep already verified rows. "
    "Return the entire corrected JSON array. Omit any fact the source cannot support."
)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def save(path, value):
    payload = dumps(value)
    temporary = path.with_suffix(".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.rename(path)


def metrics(endpoint):
    stamp = now()
    try:
        with urlopen(endpoint.removesuffix("/v1") + "/metrics", timeout=10) as response:
            return {"observed_at": stamp, "text": response.read().decode()}
    except (OSError, ValueError) as exc:
        return {"observed_at": stamp, "error": type(exc).__name__}


def phase_deltas(before, after):
    """Attribute a histogram delta only for one observation on a private engine."""
    def samples(scrape, metric):
        pattern = re.compile(r"^" + re.escape(metric) + r"(?:\{([^}]*)\})? ([^ ]+)(?: .*)?$")
        found = {}
        for line in scrape.get("text", "").splitlines():
            match = pattern.fullmatch(line)
            if match:
                value = float(match[2])
                if math.isfinite(value):
                    found[match[1] or ""] = value
        return found

    changes = {}
    for phase, name in PHASE_METRICS.items():
        old_count, new_count = (samples(s, name + "_count") for s in (before, after))
        old_sum, new_sum = (samples(s, name + "_sum") for s in (before, after))
        change = {"status": "unattributed", "seconds": None}
        if set(old_count) == set(new_count) == set(old_sum) == set(new_sum) and new_count:
            counts = [new_count[k] - old_count[k] for k in new_count]
            seconds = [new_sum[k] - old_sum[k] for k in new_sum]
            change["observations"] = sum(counts)
            if sum(counts) == 1 and min(counts) >= 0 and min(seconds) >= 0:
                if all(count != 0 or elapsed == 0 for count, elapsed in zip(counts, seconds)):
                    change = {"status": "one_isolated_observation", "observations": 1,
                              "seconds": sum(seconds)}
        changes[phase] = change
    return changes


def validation_feedback(contract, proposals, target, cells):
    reports = contract.check(proposals, target, cells)
    verified = set()
    issues = []
    for index, report in enumerate(reports):
        if report["stage"] == "verified":
            verified.add(proposals[index]["metric"])
        else:
            issues.append({"index": index, "stage": report["stage"], "issues": report["issues"]})
    return {"verified_metrics": sorted(verified),
            "missing_metrics": sorted(cells.keys() - verified), "issues": issues}


def clean(feedback):
    return not feedback["issues"] and not feedback["missing_metrics"]


def repair_probe(trace, system, passage, original, initial, initial_attempt):
    contract = Contract(package())
    target, _, cells = contract.prepare(passage, "HALLIBURTON COMPANY", 2023, original)
    initial_feedback = validation_feedback(contract, initial, target, cells)
    draft = deepcopy(initial)
    synthetic = clean(initial_feedback)
    if synthetic:
        # Exercise the recovery path while preserving the clean initial result.
        draft[0]["amount"] = "0" if draft[0]["amount"] != "0" else "1"
    feedback = validation_feedback(contract, draft, target, cells)
    if clean(feedback):
        raise ValueError("repair probe requires a validation failure")
    pre = {"tool": "validate_abox", "mode": "seeded_invalid_amount" if synthetic else "natural_error",
           "initial_attempt": initial_attempt, "draft": draft,
           "initial_feedback": initial_feedback, "feedback": feedback}
    save(trace.root / "repair-tool-input.json", pre)
    payload = {"source": passage, "draft": draft, "validation": feedback}
    fixed, receipt = trace.infer("abox_repair", system + "\n" + REPAIR_PROMPT, dumps(payload), 2048)
    after = validation_feedback(contract, fixed, target, cells)
    accepted = clean(after)
    verdict = {
        "mode": pre["mode"], "initial_attempt": initial_attempt, "repair_attempt": receipt["attempt"],
        "accepted_by_validator": accepted, "adopted_for_publication": accepted and not synthetic,
        "initial_missing": len(initial_feedback["missing_metrics"]),
        "before": feedback, "after": after,
    }
    save(trace.root / "repair-tool-verdict.json", verdict)
    return (fixed if verdict["adopted_for_publication"] else initial), receipt, verdict


class ExtractionTrace:
    def __init__(self, root, endpoint, model, thinking_budget=None):
        self.root = root
        self.endpoint = endpoint
        self.model = model
        self.thinking_budget = thinking_budget
        self.graph = root / "relate-store"
        self.artifacts = root / "attempts"
        self.artifacts.mkdir()

    def infer(self, step, system, prompt, cap):
        attempt = uuid4().hex
        folder = self.artifacts / attempt
        folder.mkdir()
        request = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "temperature": 0, "seed": 1, "max_tokens": cap,
            "stream": True, "stream_options": {"include_usage": True},
            "return_token_ids": True,
        }
        if self.thinking_budget is not None:
            request["thinking_token_budget"] = self.thinking_budget
        before = metrics(self.endpoint)
        save(folder / "start.json", {"attempt": attempt, "step": step, "started_at": now(),
                                    "request": request, "before": before})
        started = perf_counter()
        response, error = None, None
        wire = []

        def observed(stream):
            for line in stream:
                arrival = perf_counter() - started
                if line.startswith(b"data: "):
                    wire.append({"elapsed_s": arrival, "sse": line.decode("utf-8")})
                yield line

        try:
            req = Request(self.endpoint + "/chat/completions", data=dumps(request).encode(),
                          headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=120) as stream:
                response = collect(observed(stream), started)
            response.pop("stream_events")
        except (OSError, ValueError) as exc:
            error = type(exc).__name__
        elapsed = perf_counter() - started
        after = metrics(self.endpoint)
        phases = phase_deltas(before, after) if response else {}
        result = {
            "attempt": attempt, "step": step, "request_sha": digest(request), "finished_at": now(),
            "elapsed_seconds": elapsed, "response": response, "error": error, "after": after,
            "engine_phases": phases, "observed_sse": wire,
        }
        save(folder / "finish.json", result)
        answer = None
        if response and response["choices"][0]["finish_reason"] == "stop":
            content = response["choices"][0]["message"]["content"].strip()
            fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, re.S)
            try:
                answer = json.loads(fenced[1] if fenced else content)
            except ValueError:
                pass
        return answer, result

    def link(self, results, extraction, candidate, repair=None):
        registry = Registry(self.graph)
        try:
            count = 0
            for result in results:
                response = result["response"] or {}
                usage = response.get("usage", {})
                choice = (response.get("choices") or [{}])[0]
                phases = result["engine_phases"]
                attempt = result["attempt"]
                folder = self.artifacts / attempt
                row = registry.conn.execute(
                    "MATCH (e:ExtractionRun {id:$run}) "
                    "CREATE (e)-[:OBSERVED_CALL]->(m:ModelCall {id:$id,stage:$stage,model:$model,"
                    "http_id:$http,status:$status,prompt_tokens:$prompt,completion_tokens:$completion,"
                    "cached_tokens:$cached,prefill_s:$prefill,decode_s:$decode,queue_s:$queue,"
                    "first_text_ms:$ttft,elapsed_s:$elapsed,request_sha:$request,"
                    "artifact_path:$path,start_sha:$start_hash,finish_sha:$finish_hash}) "
                    "RETURN m.id AS id",
                    {"run": extraction["run_id"], "id": attempt, "stage": result["step"],
                     "model": self.model, "http": response.get("id"),
                     "status": result["error"] or choice.get("finish_reason"),
                     "prompt": usage.get("prompt_tokens"), "completion": usage.get("completion_tokens"),
                     "cached": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                     "prefill": phases.get("prefill", {}).get("seconds"),
                     "decode": phases.get("decode", {}).get("seconds"),
                     "queue": phases.get("queue", {}).get("seconds"),
                     "ttft": response.get("first_text_ms"), "elapsed": result["elapsed_seconds"],
                     "request": result["request_sha"], "path": str(folder.relative_to(self.root)),
                     "start_hash": sha((folder / "start.json").read_bytes()),
                     "finish_hash": sha((folder / "finish.json").read_bytes())},
                ).fetchone()
                count += int(row is not None)
            registry.conn.execute(
                "MATCH (m:ModelCall {id:$id}) "
                "CREATE (m)-[:PROPOSED_TAXONOMY]->(:TaxonomyDraft {status:'draft',"
                "source_hash:$source,candidates:$candidates})",
                {"id": results[0]["attempt"], "source": extraction["source_hash"],
                 "candidates": dumps(candidate)},
            )
            if repair is not None:
                for name in ("repair-tool-input.json", "repair-tool-verdict.json"):
                    if not (self.root / name).is_file():
                        raise ValueError("missing repair tool trace")
                registry.conn.execute(
                    "MATCH (a:ModelCall {id:$initial}), (b:ModelCall {id:$repair}) "
                    "CREATE (a)-[:CHECKED_BY]->(t:ValidationCall {tool:'validate_abox',mode:$mode,"
                    "accepted:$accepted,adopted:$adopted,input_sha:$input,verdict_sha:$verdict}) "
                    "-[:TRIGGERED_REPAIR]->(b)",
                    {"initial": repair["initial_attempt"], "repair": repair["repair_attempt"],
                     "mode": repair["mode"], "accepted": repair["accepted_by_validator"],
                     "adopted": repair["adopted_for_publication"],
                     "input": sha((self.root / "repair-tool-input.json").read_bytes()),
                     "verdict": sha((self.root / "repair-tool-verdict.json").read_bytes())},
                )
            registry.conn.commit()
            registry.conn.flush()
        finally:
            registry.close()
        return count


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", required=True, type=Path)
    cli.add_argument("--data", required=True, type=Path)
    cli.add_argument("--sec-html", required=True, type=Path)
    cli.add_argument("--endpoint", required=True)
    cli.add_argument("--model", required=True)
    cli.add_argument("--thinking-budget", type=int)
    cli.add_argument("--repair-probe", action="store_true",
                     help="test a single validator-guided repair, injecting a wrong amount if initially clean")
    cli.add_argument("--taxonomy-only", action="store_true",
                     help="capture taxonomy candidates without making an ABox model request")
    cli.add_argument("--max-taxonomy-candidates", type=int)
    args = cli.parse_args()
    if not re.fullmatch(r"http://127\.0\.0\.1:\d+/v1", args.endpoint):
        cli.error("requires a dedicated loopback endpoint")
    if args.repair_probe and args.taxonomy_only:
        cli.error("repair probe requires an ABox model request")
    if args.max_taxonomy_candidates is not None and args.max_taxonomy_candidates < 1:
        cli.error("taxonomy candidate limit must be positive")
    if sha(args.data.read_bytes()) != DATASET_SHA256:
        cli.error("unexpected FinDER snapshot")
    rows = parquet.read_table(args.data, columns=["_id", "references"]).to_pylist()
    source, = next(row["references"] for row in rows if row["_id"] == "7520e2d6")
    original = {"text": args.sec_html.read_bytes().decode(), "cik": "45012"}
    trace = ExtractionTrace(args.root, args.endpoint, args.model, args.thinking_budget)
    lines = {f"L{i}": line for i, line in enumerate(source.splitlines()) if line.strip()}
    tbox_system = TBOX_PROMPT
    if args.max_taxonomy_candidates is not None:
        tbox_system += (
            f" Return at most {args.max_taxonomy_candidates} proposals. "
            "Prefer distinct, source-supported concepts. Use short phrases, omit identity aliases, "
            "and omit repeated relationships."
        )
    candidate, tbox = trace.infer("taxonomy_draft", tbox_system, dumps(lines), 2048)
    attempts = [tbox]
    repair = None

    def extract(system, passage):
        nonlocal repair
        claims, abox = trace.infer("authored_tbox_abox", system, passage, 2048)
        attempts.append(abox)
        if args.repair_probe:
            claims, correction, repair = repair_probe(
                trace, system, passage, original, claims, abox["attempt"]
            )
            attempts.append(correction)
            if repair["adopted_for_publication"]:
                abox = correction
        return claims, {"model": args.model, "attempt": abox["attempt"],
                        "request_sha": abox["request_sha"]}

    extract_abox = (lambda *_: ([], None)) if args.taxonomy_only else extract
    extraction = run(trace.graph, source, "HALLIBURTON COMPANY", 2023, extract_abox, original)
    linked = trace.link(attempts, extraction, candidate, repair)
    graph = relate.connect(str(trace.graph), read_only=True)
    try:
        saved = graph.execute(
            "MATCH (:ExtractionRun {id:$id})-[:OBSERVED_CALL]->(m:ModelCall) "
            "RETURN m.id AS id,m.artifact_path AS path,m.start_sha AS start_sha,m.finish_sha AS finish_sha",
            {"id": extraction["run_id"]},
        ).fetchall()
        for row in saved:
            folder = args.root / row["path"]
            for name in ("start", "finish"):
                if sha((folder / (name + ".json")).read_bytes()) != row[name + "_sha"]:
                    raise ValueError("trace artifact hash differs after reopen")
    finally:
        graph.close()
    if len(saved) != len(attempts) or linked != len(attempts):
        raise ValueError("trace call count differs after reopen")
    candidate_rows = candidate.get("proposals", []) if isinstance(candidate, dict) else []
    attempts_summary = []
    for attempt in attempts:
        response = attempt["response"] or {}
        choice = (response.get("choices") or [{}])[0]
        attempts_summary.append({
            "stage": attempt["step"], "id": attempt["attempt"], "http_id": response.get("id"),
            "usage": response.get("usage"), "finish": choice.get("finish_reason"),
            "error": attempt["error"], "first_text_ms": response.get("first_text_ms"),
            "elapsed_s": attempt["elapsed_seconds"], "engine_phases": attempt["engine_phases"],
            "sse_frames": len(attempt["observed_sse"]),
            "prompt_ids": len(response.get("prompt_token_ids") or ()),
            "completion_ids": len(choice.get("token_ids") or ()),
        })
    save(args.root / "aggregate.json", {
        "model": args.model, "dataset_sha": DATASET_SHA256, "run_id": extraction["run_id"],
        "thinking_token_budget": args.thinking_budget,
        "taxonomy_only": args.taxonomy_only,
        "max_taxonomy_candidates": args.max_taxonomy_candidates,
        "source_sha": extraction["source_hash"], "filing_sha": sha(original["text"].encode()),
        "authored_ontology_sha": extraction["ontology_hash"],
        "verification_level": extraction["verification_level"],
        "abox_stages": dict(Counter(r["stage"] for r in extraction["reports"])),
        "taxonomy_draft_candidates": len(candidate_rows),
        "taxonomy_proposals_with_resolving_line_ids": sum(
            1 for item in candidate_rows
            if isinstance(item, dict) and isinstance(item.get("support"), list) and item["support"]
            and all(isinstance(key, str) and key in lines for key in item["support"])
        ),
        "published_induced_tbox": 0, "trace_links_reopened": len(saved), "attempts": attempts_summary,
        "repair_probe": repair,
    })


if __name__ == "__main__":
    main()
