"""Prepare private source review and arm-blinded grading packets for FinDER."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from uuid import uuid4

from context import digest, locator, sha
from pilot import DATASET_SHA256, write_json


def source_packet(dataset, queues):
    import pyarrow.parquet as parquet

    if sha(dataset.read_bytes()) != DATASET_SHA256:
        raise ValueError("FinDER snapshot mismatch")
    candidates = {entry["id"] for queue in queues for entry in queue["proposed_candidates"]}
    rows = parquet.read_table(dataset, columns=["_id", "text", "references"]).to_pylist()
    items = [{"id": row["_id"], "question": row["text"], "lines": locator(row["references"])}
             for row in rows if row["_id"] in candidates]
    if len(items) != len(candidates):
        raise ValueError("candidate queue has unknown or duplicate dataset IDs")
    return {"dataset_sha256": DATASET_SHA256, "candidate_count": len(items), "items": items}


def blind(cohort, trials, arms):
    if digest({k: v for k, v in cohort.items() if k != "cohort_hash"}) != cohort["cohort_hash"]:
        raise ValueError("unverified cohort digest")
    cases = {row["id"]: row for row in cohort["cases"]}
    by_case = defaultdict(dict)
    for trial in trials:
        case, arm = trial["case"], trial["arm"]
        if case not in cases or arm not in arms or arm in by_case[case]:
            raise ValueError("unknown case, unexpected arm, or duplicate trial")
        if trial["query_hash"] != cases[case]["query_hash"] or trial["source_hash"] != cases[case]["source_hash"]:
            raise ValueError("trial differs from the frozen question or candidate evidence")
        by_case[case][arm] = trial
    if set(by_case) != set(cases) or any(group.keys() != arms for group in by_case.values()):
        raise ValueError("each case requires every registered arm")
    packet, key = [], {}
    for case, group in by_case.items():
        controls = ("query_hash", "source_hash", "model_digest", "budget_digest", "seed")
        if (len({tuple(trial[field] for field in controls) for trial in group.values()}) != 1
                or any(not trial["model_digest"] or not trial["budget_digest"] for trial in group.values())):
            raise ValueError("candidate evidence, model, budget, and seed must match across arms")
        for arm, trial in group.items():
            blind_id = uuid4().hex
            packet.append({"id": blind_id, "case": case, "answer": trial["answer"]})
            key[blind_id] = {"arm": arm, "case": case, "group": cases[case]["group"]}
    packet.sort(key=lambda row: row["id"])
    return {"cohort_hash": cohort["cohort_hash"], "rows": packet}, key


def score(cohort, reviews, key, grades):
    if digest(reviews) != cohort["review_manifest_sha256"]:
        raise ValueError("review manifest differs from the frozen rubric")
    rubrics = {row["id"]: row for row in reviews["items"] if row.get("decision") == "accepted"}
    by_id = {row["id"]: row for row in grades}
    if len(by_id) != len(grades) or set(by_id) != set(key):
        raise ValueError("grading must cover every blinded trial exactly once")
    totals, comparison = defaultdict(Counter), defaultdict(dict)
    for ident, grade in by_id.items():
        trial = key[ident]
        rubric = rubrics[trial["case"]]
        claim_grades = grade["claims"]
        if len(claim_grades) != len(rubric["required_claims"]):
            raise ValueError("grade is missing a required claim")
        semantic = grade["answer_correct"] is True and grade["extra_material_error"] is False
        strict = semantic and all(
            observed["correct"] is True and observed["verified_original_support"] is True
            and any(set(option) <= set(observed["cited_line_ids"]) for option in expected["support_sets"])
            for observed, expected in zip(claim_grades, rubric["required_claims"], strict=True)
        )
        totals[trial["group"], trial["arm"]].update(n=1, strict=int(strict), answer_correct=int(semantic))
        comparison[trial["case"]][trial["arm"]] = strict
    return {"arms": {f"{group}/{arm}": value for (group, arm), value in sorted(totals.items())},
            "paired": dict(comparison)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    prepare = modes.add_parser("prepare")
    prepare.add_argument("--dataset", type=Path, required=True)
    prepare.add_argument("--queue", type=Path, action="append", required=True)
    hide = modes.add_parser("blind")
    hide.add_argument("--cohort", type=Path, required=True)
    hide.add_argument("--trials", type=Path, required=True)
    hide.add_argument("--arm", action="append", required=True)
    hide.add_argument("--private-key", type=Path, required=True)
    grade = modes.add_parser("score")
    for flag in ("cohort", "reviews", "private-key", "grades"):
        grade.add_argument(f"--{flag}", type=Path, required=True)
    for command in (prepare, hide, grade):
        command.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    def read(path):
        return json.loads(path.read_text())

    if args.mode == "prepare":
        result = source_packet(args.dataset, [read(path) for path in args.queue])
    elif args.mode == "blind":
        result, key = blind(read(args.cohort), read(args.trials), set(args.arm))
        write_json(args.private_key, key)
    else:
        result = score(read(args.cohort), read(args.reviews), read(args.private_key), read(args.grades))
    write_json(args.out, result)


if __name__ == "__main__":
    main()
