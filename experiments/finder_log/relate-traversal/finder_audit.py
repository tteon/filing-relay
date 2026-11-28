"""Audit the full corpus's execution counters and numeric-literal evidence reachability."""

from collections import Counter, OrderedDict, defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
import sys


NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")


def literals(text):
    return {Decimal(token.replace(",", "")) for token in NUMBER.findall(text)}


def load(path):
    return json.loads(Path(path).read_text())


def lines(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


def evidence(packet, gold, index):
    passages = {p["id"]: p for p in packet["passages"]}
    for p in passages.values():
        assert sha256(p["text"].encode()).hexdigest() == p["sha256"]
    stats = defaultdict(Counter)
    question_load = []
    assert len(packet["questions"]) == len(gold) == len(index) == 5703
    for q, answer, rows in zip(packet["questions"], gold, index):
        assert q["id"] == answer["id"] == rows["id"]
        expected = [(ref, s["start"], s["end"]) for ref in q["refs"]
                    for s in passages[ref]["spans"] if s["numeric"]]
        found = [tuple(loc) for loc in rows["source_locations"]]
        assert Counter(found) == Counter(expected), q["id"]
        retrieved = set().union(*(literals(passages[p]["text"][start:end]) for p, start, end in found))
        original = set().union(*(literals(passages[p]["text"]) for p in q["refs"]))
        target = literals(answer["answer"])
        question_load.append((len(q["refs"]), sum(len(passages[p]["spans"]) for p in q["refs"])))
        for category in ("All", q["category"]):
            s = stats[category]
            s["questions"] += 1
            s["numeric_answers"] += bool(target)
            s["answer_literal_count"] += len(target)
            s["literal_matches_graph"] += len(target & retrieved)
            s["literal_matches_raw"] += len(target & original)
            s["fully_reachable_graph"] += bool(target) and target <= retrieved
            s["fully_reachable_raw"] += bool(target) and target <= original
    return dict(stats), question_load


def reconstruct(loads, cell, budget):
    n, width, offset = len(loads), cell["width"], cell["repeat"] * 1249
    counts = dict(prefix_runs=0, prefix_hops=0, suffix_runs=0, suffix_hops=0, hits=0,
                  evictions=0, oversized=0, peak_charged_bytes=0)
    for start in range(0, 3 * n, width):
        workspace = OrderedDict()
        retained = 0
        for i in range(start, min(start + width, 3 * n)):
            q = ((i // 3 if cell["clustered"] else i % n) + offset) % n
            refs, spans = loads[q]
            counts["suffix_runs"] += 1
            counts["suffix_hops"] += spans
            if q in workspace:
                counts["hits"] += 1
                workspace.move_to_end(q)
                continue
            counts["prefix_runs"] += 1
            counts["prefix_hops"] += refs
            charge = 160 + 8 * refs
            if budget == 0:
                continue
            if charge > budget:
                counts["oversized"] += 1
                continue
            while charge + retained > budget:
                retained -= workspace.popitem(last=False)[1]
                counts["evictions"] += 1
            workspace[q] = charge
            retained += charge
            counts["peak_charged_bytes"] = max(counts["peak_charged_bytes"], retained)
    return counts


def audit(packet, gold, index, records):
    coverage, loads = evidence(packet, gold, index)
    assert records[0]["dataset_sha256"] == packet["dataset_sha256"]
    assert records[1] == {"type": "oracle", "pairs": 17109, "exact_equal": True}
    assert records[-1] == {"type": "complete", "questions": 5703}
    assert len(records) == 41 and records[-2] == {"type": "persisted", "mode": "directory", "pairs": 17109,
                                                 "exact_equal": True}
    contract = records[-3]
    assert contract["type"] == "contract" and len(set(contract["snapshots"])) == 3
    cells = records[2:-3]
    observed = {(c["width"], c["clustered"], c["budget_bytes"], c["repeat"]) for c in cells}
    expected = {(w, clustered, b, r) for w in (3, 24, 96) for clustered in (True, False)
                for b in (192, 65536) for r in range(3)}
    assert observed == expected and len(cells) == len(expected)
    groups = defaultdict(list)
    for c in cells:
        assert c["type"] == "cell" and c["exact_equal"] and c["requests_per_arm"] == 17109
        for arm, budget in [("independent", 0), ("reuse", c["budget_bytes"])]:
            for key, value in reconstruct(loads, c, budget).items():
                assert c[arm][key] == value, (arm, key, c)
        groups[(c["width"], c["clustered"], c["budget_bytes"])].append(c)

    summaries = []
    for (width, clustered, budget), group in sorted(groups.items()):
        summary = dict(width=width, clustered=clustered, budget_bytes=budget)
        for arm in ("independent", "reuse"):
            summary[arm] = {key: median(cell[arm][key] for cell in group) for key in group[0][arm]}
        for key in ("p50_batch_ns", "p95_batch_ns"):
            summary[key + "_median_paired_pct_change"] = median(
                100 * (c["reuse"][key] / c["independent"][key] - 1) for c in group)
        summaries.append(summary)
    return dict(graph=records[0], category_coverage=coverage, source_slots=sum(refs for refs, _ in loads),
                cells=len(cells), requests_per_arm=sum(c["requests_per_arm"] for c in cells), oracle=records[1],
                contract=contract, persisted=records[-2], groups=summaries)


if __name__ == "__main__":
    packet, gold, index, log = sys.argv[1:]
    print(json.dumps(audit(load(packet), load(gold), lines(index), lines(log)), indent=2))
