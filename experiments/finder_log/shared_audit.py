"""Independent verification of saved shared-memory / APC paired requests."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re

import pyarrow.parquet as parquet

from audit import digest, load
from context import sha
from shared_memory import ReferenceIndex


def arm_answer(capture):
    if capture["finish_reason"] != "stop":
        return {}
    text = capture["content"].strip()
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    try:
        decoded = json.loads(match[1] if match else text)
    except ValueError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def numeric_check(capture):
    parsed = arm_answer(capture)
    text = parsed.get("answer", "").casefold()
    number = re.search(r"(?<![\d.,])(?:9,948|9948)(?![\d,])", text)
    scaled = re.search(r"(?<![\d.,])9\.948\s*billion", text)
    unit = "million" in text if number else bool(scaled)
    return bool((number or scaled) and unit and "service" in text)


def moody_check(capture):
    text = arm_answer(capture).get("answer", "").casefold()
    return ("probable" in text and bool(re.search(r"reasonabl\w*\s+\w*estimat", text)))


def audit(root, dataset):
    summary = load(root / "aggregate.json")
    provenance = load(root / "provenance.json")
    assert sha(dataset.read_bytes()) == summary["dataset_sha256"]
    table = parquet.read_table(dataset).to_pylist()
    source = {r["_id"]: r for r in table}
    index = ReferenceIndex(table)
    workers = provenance["workers"]
    assert len(workers) == len({w["pid"] for w in workers.values()}) == 8
    assert len({(w["device"], w["inode"], w["prefix_hash"], w["seals"], w["bytes"])
                for w in workers.values()}) == 1
    seen_ids, shared_salts, isolated_salts = set(), set(), set()
    seen_rows = set()
    counter = Counter()
    cache_values = {}
    case_checks = {}
    names = {"shared_top2", "isolated_top2", "all6", "oracle_one", "oracle_seeded6"}
    expected_counts = Counter()
    for case_path in sorted(root.glob("case-*.json")):
        row = load(case_path)
        assert row["case_id"] not in seen_rows
        seen_rows.add(row["case_id"])
        data = source[row["case_id"]]
        category = data["category"]
        expected_counts[category] += 1
        assert row["category"] == category and row["worker_pid"] == workers[category]["pid"]
        candidates = index.rank(data["text"])
        gold = set(data["references"])
        expected_passages = {
            "shared_top2": candidates[:2], "isolated_top2": candidates[:2], "all6": candidates,
            "oracle_one": data["references"][:1],
            "oracle_seeded6": data["references"][:1] + [p for p in candidates if p not in gold][:5],
        }
        assert row["gold_hits_at_2"] == len(gold.intersection(candidates[:2]))
        assert row["gold_hits_at_6"] == len(gold.intersection(candidates))
        assert set(row["arms"]) == names
        for name, capture in row["arms"].items():
            assert capture["response_id"] not in seen_ids
            seen_ids.add(capture["response_id"])
            request = capture["request"]
            assert digest(request) == capture["request_hash"]
            system, user = request["messages"]
            assert sha(system["content"].encode()) == workers[category]["prefix_hash"]
            prompt_tail = "\n\n".join(f"[P{i}]\n{p}" for i, p in enumerate(expected_passages[name], 1))
            assert user["content"] == (
                f"Category: {category}\nQuestion: {data['text']}\n\nCandidate passages:\n{prompt_tail}"
            )
            if name == "shared_top2":
                shared_salts.add(request["cache_salt"])
            else:
                assert request["cache_salt"] not in isolated_salts
                isolated_salts.add(request["cache_salt"])
            usage = capture["usage"]
            counter["prompt_tokens"] += usage["prompt_tokens"]
            cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            if cached is not None:
                counter["usage_cached"] += cached
                counter["cache_details"] += 1
            if name in {"shared_top2", "isolated_top2"}:
                cache_values[(row["case_id"], name)] = cached
        assert {k: v for k, v in row["arms"]["shared_top2"]["request"].items() if k != "cache_salt"} == {
            k: v for k, v in row["arms"]["isolated_top2"]["request"].items() if k != "cache_salt"
        }
        key = row["case_id"]
        check = {"7520e2d6": numeric_check, "cacf8fdb": moody_check}.get(key)
        if check is not None:
            case_checks[key] = {
                name: {"key_answer_check": check(capture), "exact_quote_anchor": row["diagnostics"][name]["anchored"]}
                for name, capture in sorted(row["arms"].items()) if name != "isolated_top2"
            }
    assert len(expected_counts) == 8 and set(expected_counts.values()) == {2}
    assert len(seen_ids) == 80
    assert len(shared_salts) == 1 and shared_salts.isdisjoint(isolated_salts) and len(isolated_salts) == 64
    deltas = summary["counter_deltas"]
    assert counter["prompt_tokens"] == deltas["vllm:prompt_tokens_total"]
    if counter["cache_details"] == len(seen_ids):
        assert counter["usage_cached"] == deltas["vllm:prompt_tokens_cached_total"]
    assert deltas["vllm:external_prefix_cache_hits_total"] == 0
    return {
        "verified_requests": len(seen_ids),
        "verified_workers_same_backing_object": len(workers),
        "verified_cases_rank_and_prompt": len(seen_rows),
        "same_prompt_distinct_salt_pairs": len(seen_rows),
        "all_request_prompt_tokens_match_vllm_counter": True,
        "request_cache_usage_count": counter["cache_details"],
        "request_cache_usage_matches_vllm_counter": counter["cache_details"] == len(seen_ids),
        "shared_top2_hits_pair_count": sum(bool(value) for (key, arm), value in cache_values.items()
                                         if arm == "shared_top2"),
        "isolated_top2_hits_pair_count": sum(bool(value) for (key, arm), value in cache_values.items()
                                           if arm == "isolated_top2"),
        "external_prefix_cache_hit_tokens": 0,
        "targeted_reference_checks": case_checks,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("dataset", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.result, args.dataset), ensure_ascii=False, indent=2))
