"""Bounded FinDER oracle-evidence pilot with isolated category workers."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from importlib.metadata import version
import json
from multiprocessing import get_context
import os
from pathlib import Path
import re
from statistics import mean
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from context import digest, dumps, packages, sha, validate_draft, verify
from filing_telemetry import failed, span, trace_headers
from registry import Registry


DATASET_SHA256 = "213395beb38a075dcc7b23f8e213ccbd2768df0f5c615479c33e10ce8cc267f1"
SEED = "finder-log-20261123"
MAX_EVIDENCE_CHARS = 12000
ARMS = ("structured", "text")


def write_json(path, value):
    with path.open("x", encoding="utf-8") as file:
        file.write(dumps(value) + "\n")


def selected_rows(path):
    import pyarrow.parquet as parquet

    snapshot_hash = sha(path.read_bytes())
    if snapshot_hash != DATASET_SHA256:
        raise ValueError(f"unexpected FinDER snapshot: {snapshot_hash}")
    rows = parquet.read_table(path).to_pylist()
    grouped = {}
    for row in sorted(rows, key=lambda item: digest([SEED, item["_id"]])):
        if sum(map(len, row["references"])) <= MAX_EVIDENCE_CHARS:
            grouped.setdefault(row["category"], []).append(row)
    chosen = {}
    for category, candidates in grouped.items():
        qualitative = [row for row in candidates if not row["reasoning"]]
        quantitative = [row for row in candidates if row["reasoning"]]
        chosen[category] = [qualitative[0], (quantitative or qualitative[1:])[0]]
    return chosen


def case_input(row):
    return {
        "case_id": row["_id"],
        "question": row["text"],
        "passages": {f"P{index}": text for index, text in enumerate(row["references"], 1)},
    }


def sources(case):
    return "\n\n".join(f"[{key}]\n{text}" for key, text in case["passages"].items())


def llm_call(endpoint, model, system, prompt, *, request_id=None, json_object=False):
    request = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 512,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if json_object:
        request["response_format"] = {"type": "json_object"}
    receipt = {"request_hash": digest(request), "request": request}
    started = perf_counter()
    with span("gen_ai.chat", {"gen_ai.operation.name": "chat", "gen_ai.provider.name": "vllm",
                              "gen_ai.request.model": model, "gen_ai.request.max_tokens": 512}, kind="CLIENT") as trace:
        try:
            headers = {"Content-Type": "application/json"}
            if request_id:
                headers["X-Request-Id"] = request_id
                trace.set_attribute("filing.run_id", request_id)
            wire = Request(endpoint + "/chat/completions", data=dumps(request).encode(),
                           headers=trace_headers(headers))
            with urlopen(wire, timeout=60) as response:
                body = json.load(response)
                code = getattr(response, "status", None)
                if isinstance(code, int):
                    trace.set_attribute("http.response.status_code", code)
            receipt["response"] = body
            if isinstance(body.get("id"), str):
                trace.set_attribute("gen_ai.response.id", body["id"])
            choice = body["choices"][0]
            receipt["content"] = choice["message"]["content"]
            receipt["finish_reason"] = choice["finish_reason"]
            receipt["usage"] = body.get("usage", {})
            if isinstance(receipt["usage"], dict):
                for field, key in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")):
                    value = receipt["usage"].get(field)
                    if type(value) is int:
                        trace.set_attribute(f"gen_ai.usage.{key}", value)
            if choice["finish_reason"]:
                trace.set_attribute("gen_ai.response.finish_reasons", [choice["finish_reason"]])
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError, IndexError) as exc:
            receipt["error"] = type(exc).__name__
            failed(trace, receipt["error"])
            if isinstance(exc, HTTPError):
                receipt["http_status"] = exc.code
                trace.set_attribute("http.response.status_code", exc.code)
    receipt["elapsed_ms"] = round(1000 * (perf_counter() - started), 3)
    return receipt


def finished(receipt):
    return receipt.get("finish_reason") == "stop" and bool(
        (receipt.get("content") or "").strip()
    )


def pinned(envelope_file, pin):
    envelope = json.loads(Path(envelope_file).read_text())
    pack = verify(envelope, *pin)
    return envelope, pack


def specialist(envelope_file, pin, cases, endpoint, model):
    _, pack = pinned(envelope_file, pin)
    system = (pack["worker_prompt"] + "\nAllowed kinds: " + ", ".join(pack["terms"]) +
              "\nCategory guidance: " + pack["guidance"])
    outputs = {}
    for case in cases:
        prompt = f"Question: {case['question']}\n\nPassages:\n{sources(case)}"
        outputs[case["case_id"]] = llm_call(endpoint, model, system, prompt)
    return os.getpid(), outputs


def parse_draft(receipt):
    if not finished(receipt):
        return None, ["worker_incomplete"]
    content = receipt["content"].strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, re.DOTALL)
    try:
        return json.loads(fence[1] if fence else content), []
    except ValueError:
        return None, ["invalid_json"]


def draft_text(draft):
    lines = [f"Status: {draft['status']}"]
    for claim in draft["claims"]:
        lines.append(
            f"Kind: {claim['kind']}\nStatement: {claim['statement']}\n"
            f"Passage: {claim['passage']}\nQuote: {claim['quote']}"
        )
    return "\n\n".join(lines)


def review(handoff_file, handoff_hash, pin, case, endpoint, model):
    handoff = json.loads(Path(handoff_file).read_text())
    if digest(handoff) != handoff_hash:
        raise ValueError("handoff digest mismatch")
    if handoff["case_id"] != case["case_id"] or handoff["passages_hash"] != digest(case["passages"]):
        raise ValueError("handoff source mismatch")
    envelope = handoff["context"]
    pack = verify(envelope, *pin)
    draft = handoff["draft"]
    if draft is None:
        rendered = dict.fromkeys(ARMS, "No validated draft is available.")
    else:
        if validate_draft(envelope, case["passages"], draft):
            raise ValueError("reviewer received a nonconforming draft")
        rendered = {"structured": dumps(draft), "text": draft_text(draft)}
    order = ARMS if int(digest([SEED, case["case_id"]]), 16) % 2 == 0 else ARMS[::-1]
    answers = {}
    for arm in order:
        prompt = (f"Question: {case['question']}\n\nPassages:\n{sources(case)}"
                  f"\n\nCategory guidance: {pack['guidance']}\n\nAnalyst draft:\n{rendered[arm]}")
        answers[arm] = llm_call(endpoint, model, pack["reviewer_prompt"], prompt)
    return os.getpid(), answers


def case_pin(envelope):
    return envelope["binding"], envelope["revision"], envelope["package_hash"]


def expect_rejection(func):
    try:
        func()
    except ValueError:
        return
    raise AssertionError("expected rejection")


def qualification(output):
    pack = next(pack for pack in packages() if pack["category"] == "Financials")
    registry = Registry(output / "qualification.relate")
    try:
        original = registry.change("Financials", 0, pack)
        assert registry.read("Financials") == (original, True)
        revised = registry.change("Financials", 1, {**pack, "guidance": "Updated."})
        assert registry.read("Financials") == (revised, True)
        expect_rejection(lambda: registry.change("Financials", 1, pack))
        retired = registry.change("Financials", 2)
        assert registry.read("Financials") == (retired, False)
        expect_rejection(lambda: registry.change("Financials", 3, pack))
        registry.conn.flush()
    finally:
        registry.close()
    registry = Registry(output / "qualification.relate")
    try:
        assert registry.read("Financials", 1) == (original, True)
        assert registry.read("Financials", 2) == (revised, True)
        assert registry.read("Financials") == (retired, False)
        assert registry.totals() == {"AgentBinding": 1, "Revision": 3, "Execution": 0}
    finally:
        registry.close()

    path = output / "qualification-context.json"
    write_json(path, original)
    envelope, _ = pinned(path, case_pin(original))
    tampered = deepcopy(envelope)
    tampered["package"]["worker_prompt"] += " Changed."
    expect_rejection(lambda: verify(tampered, *case_pin(original)))
    expect_rejection(lambda: verify(revised, *case_pin(original)))
    passages = {"P1": "Revenue was zero.", "P2": "Operating income was 10."}
    claim = {"kind": "FinancialMetric", "statement": "Revenue was zero.",
             "passage": "P1", "quote": "Revenue was zero."}
    draft = {"status": "supported", "claims": [claim]}
    assert not validate_draft(envelope, passages, draft)
    assert not validate_draft(envelope, passages, {"status": "insufficient", "claims": []})
    controls = {
        "known_wrong_passage": ({"passage": "P2"}, "quote_absent_from_passage"),
        "unknown_passage": ({"passage": "P3"}, "shacl_nonconformant"),
        "foreign_ontology_kind": ({"kind": "LegalProceeding"}, "shacl_nonconformant"),
        "missing_quote": ({"quote": ""}, "shacl_nonconformant"),
    }
    for replacement, expected in controls.values():
        invalid = {"status": "supported", "claims": [{**claim, **replacement}]}
        assert expected in validate_draft(envelope, passages, invalid)
    assert validate_draft(envelope, passages, {"status": "supported", "claims": []})
    return {
        "registry_crud_stale_write_and_reopen": True,
        "import_tamper_and_wrong_revision_rejected": True,
        "accepted_grounded_and_abstained_drafts": 2,
        "rejected_invalid_drafts": [*controls, "supported_without_claims"],
    }


def tokens(text):
    return re.findall(r"\w+(?:[.,]\d+)*", text.casefold())


def score(answer, reference):
    actual, gold = tokens(answer), tokens(reference)
    common = sum((Counter(actual) & Counter(gold)).values())
    return actual == gold, 2 * common / (len(actual) + len(gold)) if actual or gold else 0.0


def call_stats(receipts):
    return {
        "attempts": len(receipts),
        "completed": sum(map(finished, receipts)),
        "finish_reasons": dict(Counter(r.get("finish_reason") or r.get("error", "unknown") for r in receipts)),
        "prompt_tokens": sum(r.get("usage", {}).get("prompt_tokens", 0) for r in receipts),
        "completion_tokens": sum(r.get("usage", {}).get("completion_tokens", 0) for r in receipts),
    }


def aggregate(cases):
    result = {}
    usable = [case for case in cases if not case["findings"] and case["draft"]["status"] == "supported"]
    for label, group in (("all", cases), ("validated_supported_draft", usable)):
        paired = [case for case in group if all(finished(r) for r in case["answers"].values())]
        result[label] = {
            "cases": len(group),
            "complete_pairs": len(paired),
            "normalized_answer_agreement": sum(
                tokens(c["answers"]["structured"]["content"]) == tokens(c["answers"]["text"]["content"])
                for c in paired
            ),
            "arms": {},
        }
        for arm in ARMS:
            scores = [score(case["answers"][arm]["content"], case["reference"]) for case in paired]
            result[label]["arms"][arm] = {
                **call_stats([case["answers"][arm] for case in group]),
                "normalized_exact": sum(exact for exact, _ in scores),
                "mean_token_f1": round(mean(f1 for _, f1 in scores), 4) if scores else None,
            }
    return result


def run(output, data, endpoint, model):
    chosen = selected_rows(data)
    packs = {pack["category"]: pack for pack in packages()}
    if chosen.keys() != packs.keys():
        raise ValueError("dataset and worker categories differ")
    registry = Registry(output / "bindings.relate")
    start = perf_counter()
    try:
        envelopes = {category: registry.change(category, 0, pack) for category, pack in packs.items()}
        files = {}
        for index, (category, envelope) in enumerate(envelopes.items()):
            path = output / f"context-{index}.json"
            write_json(path, envelope)
            files[category] = path
        write_json(output / "manifest.json", {
            "dataset_sha256": DATASET_SHA256,
            "seed": SEED,
            "endpoint": endpoint,
            "model": model,
            "package_pins": [case_pin(envelope) for envelope in envelopes.values()],
            "cases": {key: [r["_id"] for r in rows] for key, rows in chosen.items()},
            "versions": {name: version(name) for name in ("relate-db", "pyshacl", "rdflib", "pyarrow")},
        })

        context = get_context("spawn")
        workers = {}
        category_batches = list(chosen.items())
        for offset in range(0, len(category_batches), 4):
            with ProcessPoolExecutor(max_workers=4, mp_context=context, max_tasks_per_child=1) as pool:
                specialists = {
                    category: pool.submit(
                        specialist, files[category], case_pin(envelopes[category]),
                        [case_input(row) for row in rows], endpoint, model,
                    )
                    for category, rows in category_batches[offset:offset + 4]
                }
                workers.update({category: job.result() for category, job in specialists.items()})
        assert len({pid for pid, _ in workers.values()}) == len(packs)
        write_json(output / "specialists.json", workers)

        # Advance every current binding. In-flight tasks still carry the original revision.
        for category, pack in packs.items():
            registry.change(category, 1, {
                **pack, "guidance": pack["guidance"] + " This is the next registry revision.",
            })

        cases = []
        jobs = []
        with ProcessPoolExecutor(max_workers=4, mp_context=context) as pool:
            for category, rows in chosen.items():
                envelope = envelopes[category]
                for row in rows:
                    case = case_input(row)
                    worker_pid, captures = workers[category]
                    receipt = captures[row["_id"]]
                    draft, findings = parse_draft(receipt)
                    if not findings:
                        findings = validate_draft(envelope, case["passages"], draft)
                    handoff = {
                        "case_id": case["case_id"], "context": envelope,
                        "passages_hash": digest(case["passages"]),
                        "draft": None if findings else draft,
                    }
                    handoff_hash = digest(handoff)
                    handoff_file = output / f"handoff-{len(cases):02}.json"
                    write_json(handoff_file, handoff)
                    cases.append({
                        "case_id": case["case_id"], "category": category,
                        "reasoning": row["reasoning"], "reference": row["answer"],
                        "revision": envelope["revision"], "package_hash": envelope["package_hash"],
                        "passages_hash": digest(case["passages"]), "worker_pid": worker_pid,
                        "draft": draft, "findings": findings, "worker_request": receipt["request_hash"],
                        "handoff_hash": handoff_hash,
                    })
                    jobs.append(pool.submit(review, handoff_file, handoff_hash, case_pin(envelope),
                                            case, endpoint, model))
            for case, job in zip(cases, jobs, strict=True):
                reviewer_pid, answers = job.result()
                assert reviewer_pid != case["worker_pid"]
                case.update(reviewer_pid=reviewer_pid, answers=answers)
                registry.record(envelopes[case["category"]], {
                    k: v for k, v in case.items() if k not in {"reference", "answers", "draft"}
                } | {"answers": {arm: r["request_hash"] for arm, r in answers.items()},
                     "draft_hash": digest(case["draft"])})
        write_json(output / "cases.json", cases)
        registry.conn.flush()
    finally:
        registry.close()

    registry = Registry(output / "bindings.relate")
    try:
        for category, envelope in envelopes.items():
            assert registry.read(category, 1) == (envelope, True)
            assert registry.read(category)[0]["revision"] == 2
        totals = registry.totals()
        assert totals == {"AgentBinding": 8, "Revision": 16, "Execution": 16}
        execution_versions = registry.conn.execute(
            "MATCH (:Execution)-[:USED_CONTEXT]->(r:Revision) "
            "RETURN r.seq AS revision, count(r) AS n",
        ).fetchall()
        assert len(execution_versions) == 1
        assert execution_versions[0]["revision"] == 1 and execution_versions[0]["n"] == 16
    finally:
        registry.close()

    return {
        "elapsed_s": round(perf_counter() - start, 3),
        "dataset_sha256": DATASET_SHA256,
        "model": model,
        "cases_by_category": {key: len(rows) for key, rows in chosen.items()},
        "quantitative_cases": sum(case["reasoning"] for case in cases),
        "unique_category_workers": len({pid for pid, _ in workers.values()}),
        "unique_review_workers": len({case["reviewer_pid"] for case in cases}),
        "relate_reopen_totals": totals,
        "executions_on_original_revision_after_head_update": totals["Execution"],
        "specialist": call_stats([receipt for _, captures in workers.values() for receipt in captures.values()]),
        "draft_status": dict(Counter(case["draft"]["status"] for case in cases if not case["findings"])),
        "draft_findings": dict(Counter(f for case in cases for f in set(case["findings"]))),
        "draft_status_by_category": {
            category: dict(Counter(
                "+".join(sorted(set(case["findings"]))) if case["findings"] else case["draft"]["status"]
                for case in cases if case["category"] == category
            )) for category in chosen
        },
        "qa_diagnostics": aggregate(cases),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--endpoint", default="http://127.0.0.1:8001/v1")
    parser.add_argument("--model", default="gemma-4-26b-a4b")
    args = parser.parse_args()
    if not re.fullmatch(r"http://127\.0\.0\.1:\d+/v1", args.endpoint):
        parser.error("choose a B200 loopback vLLM endpoint")
    args.out = args.out.resolve()
    args.out.mkdir(mode=0o700)
    result = {"qualification": qualification(args.out)}
    if args.data:
        result["pilot"] = run(args.out, args.data, args.endpoint, args.model)
    write_json(args.out / "aggregate.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
