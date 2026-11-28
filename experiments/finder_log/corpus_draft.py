"""Run one private vLLM engine over the pinned, reference-only FinDER input."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from context import digest, dumps
from corpus_contract import SYSTEM, TOOLS, VERSION, draft_shapes, merge_repair, output_schema, source_lines, validate_draft
from numeric_tools import vocabulary
from reference_manifest import sha256 as file_sha
from registry import Registry
from trace_extraction import metrics, now, save
from trace_stream import collect


WINDOW = 16
CANARY = 16


def load_inputs(intake, scope):
    manifest = json.loads((intake / "manifest.json").read_text())
    receipt = json.loads(scope.read_text())
    path = intake / "model-input" / "references.jsonl"
    with path.open(encoding="utf-8") as stream:
        corpus = [json.loads(line) for line in stream]
    ids = [row["reference_sha256"] for row in corpus]
    member_hash = sha256("\n".join(ids).encode()).hexdigest()
    if (receipt["scope_approved"] is not True or len(ids) != receipt["unique_references"]
            or len(ids) != manifest["distinct_reference_texts"] or ids != sorted(set(ids))
            or receipt["dataset_sha256"] != manifest["dataset_sha256"]
            or member_hash != receipt["membership_sha256"]
            or not file_sha(path) == manifest["model_input_sha256"] == receipt["reference_file_sha256"]
            or any(set(row) != {"reference_sha256", "text"}
                   or sha256(row["text"].encode()).hexdigest() != row["reference_sha256"] for row in corpus)):
        raise ValueError("FinDER input differs from the frozen source-only manifest")
    return manifest, corpus


def compress(path, data):
    temporary = path.with_suffix(".tmp")
    with temporary.open("xb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=3) as stream:
            stream.write(dumps(data).encode())
        raw.flush()
        os.fsync(raw.fileno())
    temporary.rename(path)


def request_body(model, source, feedback=None):
    return {
        "model": model, "temperature": 0, "seed": 1, "max_tokens": 1152,
        "stream": True, "stream_options": {"include_usage": True}, "return_token_ids": True,
        "thinking_token_budget": 96, "structured_outputs": {"json": output_schema()},
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": dumps({"source_lines": source, "repair": feedback})}],
    }


def inference(args, folder, stage, source, feedback=None):
    request = request_body(args.model, source, feedback)
    started_at = now()
    save(folder / f"{stage}-start.json", {"started_at": started_at, "request": request})
    start = perf_counter()
    offsets, frames, response, error = [], [], None, None

    def observe(stream):
        for line in stream:
            if line.startswith(b"data: "):
                offsets.append(round(perf_counter() - start, 6))
                frames.append(line.decode("utf-8", errors="replace"))
            yield line

    try:
        req = Request(args.endpoint + "/chat/completions", data=dumps(request).encode(),
                      headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=180) as stream:
            response = collect(observe(stream), start)
        del response["stream_events"]
        usage, choice = response["usage"], response["choices"][0]
        if (len(response["prompt_token_ids"] or []) != usage["prompt_tokens"]
                or len(choice["token_ids"]) != usage["completion_tokens"]):
            error = "TOKEN_LEDGER_MISMATCH"
    except HTTPError as exc:
        error = {"http_status": exc.code, "body": exc.read(2048).decode(errors="replace")}
    except (OSError, ValueError) as exc:
        error = {"error": type(exc).__name__, "detail": str(exc)}
    path = folder / f"{stage}.json.gz"
    compress(path, {"request_sha": digest(request), "started_at": started_at, "finished_at": now(),
                    "elapsed_s": perf_counter() - start, "response": response,
                    "error": error, "sse_offsets_s": offsets, "sse_frames": frames})
    return recorded_outcome(args.root, path, stage, response, error)


def recorded_outcome(root, path, stage, response, error):
    usage = response["usage"] if response else {}
    choice = response["choices"][0] if response else {}
    receipt = {"stage": stage, "http_id": response["id"] if response else "",
               "error": error, "sha": file_sha(path), "trace": str(path.relative_to(root)),
               "prompt": usage.get("prompt_tokens", 0), "decode": usage.get("completion_tokens", 0),
               "cached": (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
               "finish": choice.get("finish_reason", ""),
               "first_text_ms": (response or {}).get("first_text_ms") or 0.0}
    answer = None
    if choice.get("finish_reason") == "stop" and error is None:
        try:
            answer = json.loads(choice["message"]["content"])
        except ValueError:
            pass
    return answer, receipt


def repair_feedback(before, first):
    if before["failed"] and first["error"] is None and first["finish"] == "stop":
        return {"instruction": "Return replacements for failed candidates only. Omit unsupported items.",
                "failures": before["failed"]}
    return None


def reference(args, row, lexicon):
    ident = row["reference_sha256"]
    folder = args.root / "cases" / ident[:2] / ident
    folder.mkdir(parents=True)
    source = source_lines(row["text"])
    shapes = draft_shapes()
    initial, first = inference(args, folder, "extract", source)
    before = validate_draft(initial, source, shapes, lexicon)
    calls, after = [first], None
    if (feedback := repair_feedback(before, first)) is not None:
        repair, second = inference(args, folder, "repair", source, feedback)
        calls.append(second)
        after = validate_draft(repair, source, shapes, lexicon)
    return complete_reference(args.root, ident, folder, before, after, calls)


def complete_reference(root, ident, folder, before, after, calls):
    evidence = merge_repair(before, after) if after is not None else before["evidence"]
    status = "held_pending_original_filing" if evidence else "no_anchored_candidate"
    if calls[0]["error"] is not None:
        status = "model_request_failure"
    summary = {"id": ident, "status": status, "evidence_count": len(evidence),
               "anchored_quantities": sum(item["bucket"] == "quantities" for item in evidence),
               "receipt": str((folder / "receipt.json").relative_to(root))}
    save(folder / "receipt.json", summary | {"evidence": evidence, "initial_gate": before,
                                           "repair_gate": after, "calls": calls, "published": 0})
    return summary | {"receipt_sha": file_sha(folder / "receipt.json"), "calls": calls}


def project(conn, outcomes):
    for outcome in outcomes:
        conn.execute(
            "MATCH (r:CorpusDraftRun {id:'finder-full'}) "
            "CREATE (r)-[:HAS_REFERENCE]->(:DraftReference {id:$id,status:$status,"
            "evidence_count:$evidence_count,quantity_count:$anchored_quantities,"
            "receipt:$receipt,receipt_sha:$receipt_sha})",
            {key: value for key, value in outcome.items() if key != "calls"},
        )
        for call in outcome["calls"]:
            conn.execute(
                "MATCH (c:DraftReference {id:$id}) "
                "CREATE (c)-[:OBSERVED_CALL]->(:ModelCall {stage:$stage,http_id:$http_id,"
                "trace:$trace,trace_sha:$sha,prompt_tokens:$prompt,completion_tokens:$decode,"
                "cached_tokens:$cached,finish:$finish,first_text_ms:$first_text_ms,error:$error})",
                call | {"id": outcome["id"], "error": dumps(call["error"])},
            )
    conn.commit()


def run(args, manifest, corpus):
    lexicon, lexicon_sha = vocabulary()
    stats = Counter()
    sample_indexes = {i * len(corpus) // CANARY for i in range(CANARY)}
    sample = [row for i, row in enumerate(corpus) if i in sample_indexes]
    rest = [row for i, row in enumerate(corpus) if i not in sample_indexes]
    save(args.root / "run-config.json",
         {"intake": manifest, "protocol": VERSION, "vocabulary_sha256": lexicon_sha,
          "model": args.model, "tools": TOOLS, "window": WINDOW,
          "canary": [row["reference_sha256"] for row in sample], "publication_enabled": False})
    registry = Registry(args.root / "relate-store")
    try:
        conn = registry.conn
        conn.execute("CREATE (:CorpusDraftRun {id:'finder-full',model:$model,protocol:$protocol,"
                     "input_sha:$input_sha,vocabulary_sha:$vocabulary_sha})",
                     {"model": args.model, "protocol": VERSION, "input_sha": manifest["model_input_sha256"],
                      "vocabulary_sha": lexicon_sha})
        conn.commit()
        with ThreadPoolExecutor(max_workers=WINDOW) as pool:
            for phase, rows in (("canary", sample), ("full", rest)):
                if phase == "full":
                    save(args.root / "full-started.json", {"started_at": now(), "canary": dict(stats),
                                                         "references_total": len(corpus)})
                for offset in range(0, len(rows), WINDOW):
                    if shutil.disk_usage(args.root).free < 4 * 1024**3:
                        raise RuntimeError("free disk fell below 4 GiB")
                    window = rows[offset:offset + WINDOW]
                    before = metrics(args.endpoint)
                    outcomes = list(pool.map(lambda row: reference(args, row, lexicon), window))
                    after = metrics(args.endpoint)
                    compress(args.root / f"metrics-{phase}-{offset:04d}.json.gz",
                             {"before": before, "after": after, "reference_ids": [v["id"] for v in outcomes]})
                    project(conn, outcomes)
                    failures = sum(call["error"] is not None for v in outcomes for call in v["calls"])
                    stats.update({"completed": len(window), "attempts": sum(len(v["calls"]) for v in outcomes),
                                  "with_anchored_candidates": sum(bool(v["evidence_count"]) for v in outcomes),
                                  "anchored_quantities": sum(v["anchored_quantities"] for v in outcomes),
                                  "trace_errors": failures})
                    stats.update(v["status"] for v in outcomes)
                    if phase == "canary" and (failures or not stats["with_anchored_candidates"]
                                              or "error" in before or "error" in after):
                        raise RuntimeError(f"canary failed qualification: {dict(stats)}")
                    save(args.root / "progress.json", {"phase": phase, "updated_at": now(),
                                                      "references_total": len(corpus), **stats})
                    if phase == "full" and failures >= len(window) / 2:
                        raise RuntimeError("half a full window had model or token-ledger errors")
        save(args.root / "terminal.json", {"status": "complete", "at": now(), **stats})
    except BaseException as exc:
        save(args.root / "terminal.json", {"status": "failed", "at": now(),
                                          "error": f"{type(exc).__name__}: {exc}", **stats})
        raise
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser()
    for name in ("root", "intake", "scope"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--check-input", action="store_true")
    args = parser.parse_args()
    manifest, corpus = load_inputs(args.intake, args.scope)
    if args.check_input:
        print(dumps({"input": manifest["model_input_sha256"], "references": len(corpus)}))
    else:
        run(args, manifest, corpus)


if __name__ == "__main__":
    main()
