"""Finish the uncommitted part of a pinned FinDER draft run in a separate store."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
import json
from pathlib import Path
import shutil
from time import perf_counter

import relate

from context import digest, dumps
from corpus_contract import VERSION, draft_shapes, merge_repair, source_lines, validate_draft
from corpus_draft import (
    WINDOW, complete_reference, compress, inference, load_inputs, project, recorded_outcome, repair_feedback,
    request_body,
)
from numeric_tools import vocabulary
from reference_manifest import sha256 as file_sha
from registry import Registry
from trace_extraction import metrics, now, save
from trace_stream import collect


def membership(values):
    return sha256("\n".join(sorted(values)).encode()).hexdigest()


def graph_refs(path):
    conn = relate.connect(str(path), read_only=True)
    try:
        return [dict(row) for row in conn.execute(
            "MATCH (:CorpusDraftRun)-[:HAS_REFERENCE]->(d:DraftReference) "
            "RETURN d.id AS id,d.status AS status,d.receipt AS receipt,d.receipt_sha AS sha"
        ).fetchall()]
    finally:
        conn.close()


def committed(previous):
    progress = json.loads((previous / "progress.json").read_text())
    ids = []
    metrics_files = sorted(previous.glob("metrics-canary-*.json.gz"))
    metrics_files += sorted(previous.glob("metrics-full-*.json.gz"))
    for path in metrics_files:
        if len(ids) == progress["completed"]:
            break
        with gzip.open(path, "rt") as stream:
            ids.extend(json.load(stream)["reference_ids"])
    graph = graph_refs(previous / "relate-store")
    if (len(ids) != len(set(ids)) or len(ids) != progress["completed"]
            or len(graph) != len(ids) or {row["id"] for row in graph} != set(ids)):
        raise ValueError("archive windows disagree with committed Relate references")
    return set(ids)


def subset(args):
    manifest, corpus = load_inputs(args.intake, args.scope)
    old = committed(args.previous)
    snapshot = {row["reference_sha256"]: row for row in corpus}
    config = json.loads((args.previous / "run-config.json").read_text())
    lexicon, lexicon_sha = vocabulary()
    if (config["intake"] != manifest or config["protocol"] != VERSION
            or config["model"] != args.model or config["vocabulary_sha256"] != lexicon_sha
            or not old <= snapshot.keys()):
        raise ValueError("continuation contract differs from the archived run")
    rows = [snapshot[ident] for ident in sorted(snapshot.keys() - old)]
    return manifest, old, rows, lexicon, lexicon_sha


def load_response(path, request_file, expected):
    request = json.loads(request_file.read_text())
    with gzip.open(path, "rt") as stream:
        trace = json.load(stream)
    if request["request"] != expected or trace["request_sha"] != digest(expected):
        raise ValueError("request pin mismatch")
    if request["started_at"] != trace["started_at"] or trace["error"] is not None:
        raise ValueError("saved request lacks a successful response")
    offsets, frames = trace["sse_offsets_s"], trace["sse_frames"]
    if (not offsets or len(offsets) != len(frames) or offsets != sorted(offsets) or min(offsets) < 0
            or frames[-1].strip() != "data: [DONE]"):
        raise ValueError("saved stream has invalid framing or timing")
    replay = collect((line.encode() for line in frames), perf_counter())
    replay.pop("stream_events")
    replay.pop("first_text_ms")
    response = trace["response"]
    if {k: v for k, v in response.items() if k != "first_text_ms"} != replay:
        raise ValueError("saved stream differs from reconstructed response")
    usage = response["usage"]
    if (len(response["prompt_token_ids"] or ()) != usage["prompt_tokens"]
            or len(response["choices"][0]["token_ids"]) != usage["completion_tokens"]):
        raise ValueError("saved token counts disagree")
    return response


def archived_call(args, folder, stage, source, feedback):
    path = folder / f"{stage}.json.gz"
    request = folder / f"{stage}-start.json"
    if not path.exists():
        return None
    response = load_response(path, request, request_body(args.model, source, feedback))
    parsed, receipt = recorded_outcome(args.previous, path, stage, response, None)
    return parsed, receipt


def recovered(args, old, new, stage, source, feedback):
    if (saved := archived_call(args, old, stage, source, feedback)) is None:
        return None
    parsed, call = saved
    src = args.previous / call["trace"]
    path = new / src.name
    shutil.copyfile(src, path)
    if file_sha(path) != call["sha"]:
        raise ValueError("copied archive trace differs")
    shutil.copyfile(old / f"{stage}-start.json", new / f"{stage}-start.json")
    call["archive_trace"] = call["trace"]
    call["trace"] = str(path.relative_to(args.root))
    call["epoch"] = "archive"
    return parsed, call


def obtain(args, old, new, stage, source, feedback):
    if (value := recovered(args, old, new, stage, source, feedback)) is not None:
        return value
    target = new
    for index in range(3):
        value, call = inference(args, target, stage, source, feedback)
        if call["error"] is None:
            return value, call | {"epoch": "continuation", "physical_requests": index + 1}
        status = call["error"].get("http_status") if isinstance(call["error"], dict) else None
        if status is not None and status not in (408, 429) and status < 500:
            break
        if index < 2:
            target = new / f"{stage}-retry-{index + 1}"
            target.mkdir()
    raise RuntimeError(f"{new.name} {stage}: transport did not recover")


def reference(args, row, lexicon):
    ident = row["reference_sha256"]
    old = args.previous / "cases" / ident[:2] / ident
    folder = args.root / "cases" / ident[:2] / ident
    folder.mkdir(parents=True)
    source = source_lines(row["text"])
    shapes = draft_shapes()
    initial, first = obtain(args, old, folder, "extract", source, None)
    before = validate_draft(initial, source, shapes, lexicon)
    after, calls = None, [first]
    if (feedback := repair_feedback(before, first)) is not None:
        correction, second = obtain(args, old, folder, "repair", source, feedback)
        after = validate_draft(correction, source, shapes, lexicon)
        calls.append(second)
    return complete_reference(args.root, ident, folder, before, after, calls)


def qualify(args, manifest, old, rows, lexicon):
    rescued, unfinished = Counter(), Counter()
    for row in rows:
        ident = row["reference_sha256"]
        folder = args.previous / "cases" / ident[:2] / ident
        if not folder.exists():
            continue
        if folder.joinpath("receipt.json").exists():
            rescued["archive_case_receipts"] += 1
        source = source_lines(row["text"])
        if (value := archived_call(args, folder, "extract", source, None)) is None:
            unfinished["extract"] += 1
            continue
        rescued["extract"] += 1
        before = validate_draft(value[0], source, draft_shapes(), lexicon)
        feedback = repair_feedback(before, value[1])
        if feedback is not None:
            if archived_call(args, folder, "repair", source, feedback) is None:
                unfinished["repair"] += 1
            else:
                rescued["repair"] += 1
    receipt = {"prior_committed": len(old), "prior_membership_sha": membership(old),
               "remaining": len(rows), "remaining_membership_sha": membership(row["reference_sha256"] for row in rows),
               "total": manifest["distinct_reference_texts"], "input_sha": manifest["model_input_sha256"],
               "archived_calls": dict(rescued), "unfinished_archive_calls": dict(unfinished)}
    save(args.root / "qualification.json", receipt)
    print(dumps(receipt))


def saved_gate(value):
    if value is None:
        return None
    return {k: v if k != "tools" else [{a: b for a, b in event.items() if a != "elapsed_s"} for event in v]
            for k, v in value.items()}


def audit(args, old, rows, lexicon):
    store = args.root / "relate-store"
    graph = graph_refs(store)
    expected = {row["reference_sha256"]: row for row in rows}
    ids = {row["id"] for row in graph}
    if len(graph) != len(ids) or ids != expected.keys() or ids & old:
        raise ValueError("combined archive and continuation do not cover the approved references exactly once")
    conn = relate.connect(str(store), read_only=True)
    try:
        links = Counter(tuple(row[k] for k in ("ref", "stage", "http", "trace", "digest"))
                        for row in conn.execute(
                            "MATCH (d:DraftReference)-[:OBSERVED_CALL]->(m:ModelCall) "
                            "RETURN d.id AS ref,m.stage AS stage,m.http_id AS http,m.trace AS trace,m.trace_sha AS digest"
                        ).fetchall())
    finally:
        conn.close()
    counts = Counter()
    http_ids = set()
    for row in graph:
        path = args.root / row["receipt"]
        if file_sha(path) != row["sha"]:
            raise ValueError("receipt digest differs")
        case = json.loads(path.read_text())
        if case["published"] or case["id"] != row["id"] or case["status"] != row["status"]:
            raise ValueError("receipt status differs from staging graph")
        source = source_lines(expected[row["id"]]["text"])
        shapes = draft_shapes()
        gates = []
        feedback = None
        for index, call in enumerate(case["calls"]):
            if call["stage"] != ("repair" if index else "extract") or (index and feedback is None):
                raise ValueError("invalid repair sequence")
            trace = args.root / call["trace"]
            key = (row["id"], call["stage"], call["http_id"], call["trace"], call["sha"])
            if links.pop(key, 0) != 1:
                raise ValueError("trace link differs in the reopened graph")
            if (file_sha(trace) != call["sha"]
                    or (call["epoch"] == "archive" and file_sha(args.previous / call["archive_trace"]) != call["sha"])):
                raise ValueError("trace digest differs")
            response = load_response(trace, trace.parent / f'{call["stage"]}-start.json',
                                     request_body(args.model, source, feedback))
            if call["http_id"] != response["id"] or call["http_id"] in http_ids:
                raise ValueError("HTTP receipt identity differs")
            http_ids.add(call["http_id"])
            parsed, replayed = recorded_outcome(args.root, trace, call["stage"], response, None)
            if any(replayed[k] != call[k] for k in replayed):
                raise ValueError("model call ledger differs")
            gate = validate_draft(parsed, source, shapes, lexicon)
            gates.append(gate)
            feedback = repair_feedback(gate, call) if index == 0 else None
            counts["archived" if call["epoch"] == "archive" else "new"] += 1
        if not gates or feedback is not None:
            raise ValueError("required model call missing")
        before, after = gates[0], gates[1] if len(gates) == 2 else None
        evidence = merge_repair(before, after) if after is not None else before["evidence"]
        if (digest(saved_gate(before)) != digest(saved_gate(case["initial_gate"]))
                or digest(saved_gate(after)) != digest(saved_gate(case["repair_gate"]))
                or digest(evidence) != digest(case["evidence"])):
            raise ValueError("replayed source validation differs")
        counts["receipts"] += 1
    if links:
        raise ValueError("unexpected call links in the reopened graph")
    return {"status": "complete", "prior_refs": len(old), "continuation_refs": len(ids),
            "combined_refs": len(old | ids), "combined_membership_sha": membership(old | ids),
            "verified_ledgers": dict(counts)}


def run(args, manifest, old, rows, lexicon, lexicon_sha):
    plan = json.loads((args.root / "qualification.json").read_text())
    if (len(old) != plan["prior_committed"] or len(rows) != plan["remaining"]
            or membership(old) != plan["prior_membership_sha"]
            or membership(row["reference_sha256"] for row in rows) != plan["remaining_membership_sha"]):
        raise ValueError("qualified reference split changed")
    stats = Counter()
    registry = Registry(args.root / "relate-store")
    try:
        conn = registry.conn
        conn.execute("CREATE (:CorpusDraftRun {id:'finder-full',model:$model,protocol:$protocol,"
                     "input_sha:$input_sha,vocabulary_sha:$vocabulary_sha,prior_refs:$prior})",
                     {"model": args.model, "protocol": VERSION, "input_sha": manifest["model_input_sha256"],
                      "vocabulary_sha": lexicon_sha, "prior": len(old)})
        conn.commit()
        with ThreadPoolExecutor(max_workers=WINDOW) as pool:
            for offset in range(0, len(rows), WINDOW):
                batch = rows[offset:offset + WINDOW]
                if shutil.disk_usage(args.root).free < 4 * 1024**3:
                    raise RuntimeError("free disk fell below original run threshold")
                before = metrics(args.endpoint)
                outcomes = list(pool.map(lambda row: reference(args, row, lexicon), batch))
                after = metrics(args.endpoint)
                calls = [call for row in outcomes for call in row["calls"]]
                project(conn, outcomes)
                compress(args.root / f"metrics-resume-{offset:04d}.json.gz",
                         {"before": before, "after": after, "reference_ids": [v["id"] for v in outcomes],
                          "recovered_calls": sum(c["epoch"] == "archive" for c in calls),
                          "new_requests": sum(c.get("physical_requests", 0) for c in calls)})
                stats.update({"completed": len(batch), "linked_calls": len(calls),
                              "archived_calls": sum(c["epoch"] == "archive" for c in calls),
                              "new_requests": sum(c.get("physical_requests", 0) for c in calls),
                              "with_anchored_candidates": sum(bool(v["evidence_count"]) for v in outcomes),
                              "anchored_quantities": sum(v["anchored_quantities"] for v in outcomes)})
                stats.update(v["status"] for v in outcomes)
                save(args.root / "progress.json", {"updated_at": now(), "remaining_target": len(rows),
                                                  "combined_completed": len(old) + stats["completed"], **stats})
        conn.flush()
    finally:
        registry.close()
    result = audit(args, old, rows, lexicon)
    save(args.root / "terminal.json", result | {"at": now(), **stats})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "previous", "intake", "scope"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--model", required=True)
    steps = parser.add_mutually_exclusive_group()
    steps.add_argument("--qualify", action="store_true")
    steps.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    manifest, old, rows, lexicon, lexicon_sha = subset(args)
    if args.qualify:
        qualify(args, manifest, old, rows, lexicon)
    elif args.audit:
        print(dumps(audit(args, old, rows, lexicon)))
    else:
        try:
            run(args, manifest, old, rows, lexicon, lexicon_sha)
        except BaseException as exc:
            save(args.root / "terminal.json", {"status": "failed", "at": now(),
                                              "error": f"{type(exc).__name__}: {exc}"})
            raise


if __name__ == "__main__":
    main()
