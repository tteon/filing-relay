"""Read-only audit of saved FinDER handoffs, model payloads, and Relate links."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

import pyarrow.parquet as parquet
import relate


def load(path):
    return json.loads(path.read_text())


def digest(data):
    wire = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(wire.encode()).hexdigest()


def audit(root, path):
    manifest = load(root / "manifest.json")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == manifest["dataset_sha256"]
    by_id = {row["_id"]: row for row in parquet.read_table(path).to_pylist()}
    captures = load(root / "specialists.json")
    cases = load(root / "cases.json")
    actual = {}
    package_by_category = {pack[0]: pack[1:] for pack in manifest["package_pins"]}
    recorded = []
    complete_pair_count = 0
    format_changes = 0
    for index, case in enumerate(cases):
        category, case_id = case["category"], case["case_id"]
        actual.setdefault(category, []).append(case_id)
        row = by_id[case_id]
        assert (row["category"], row["reasoning"], row["answer"]) == (
            category, case["reasoning"], case["reference"]
        )
        passages = {f"P{i}": ref for i, ref in enumerate(row["references"], 1)}
        base = f"Question: {row['text']}\n\nPassages:\n"
        base += "\n\n".join(f"[{k}]\n{v}" for k, v in passages.items())
        handoff = load(root / f"handoff-{index:02}.json")
        envelope = handoff["context"]
        assert handoff["case_id"] == case_id and handoff["passages_hash"] == digest(passages)
        assert case["handoff_hash"] == digest(handoff)
        assert case["passages_hash"] == handoff["passages_hash"]
        pack = envelope["package"]
        assert envelope["binding"] == pack["category"] == category
        assert package_by_category[category] == [envelope["revision"], digest(pack)]
        assert envelope["package_hash"] == case["package_hash"] == digest(pack)
        assert envelope["revision"] == case["revision"] == 1
        expected_draft = None if case["findings"] else case["draft"]
        assert handoff["draft"] == expected_draft
        if expected_draft:
            for claim in expected_draft["claims"]:
                assert claim["kind"] in pack["terms"]
                assert claim["quote"].strip() and claim["quote"] in passages[claim["passage"]]
        worker_pid, responses = captures[category]
        assert case["worker_pid"] == worker_pid != case["reviewer_pid"]
        response = responses[case_id]
        if expected_draft is not None:
            text = response["content"].strip()
            fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
            assert expected_draft == json.loads(fenced[1] if fenced else text)
        worker_msg = (
            pack["worker_prompt"] + "\nAllowed kinds: " + ", ".join(pack["terms"]) +
            "\nCategory guidance: " + pack["guidance"]
        )
        assert response["request_hash"] == case["worker_request"]
        assert response["request"]["messages"] == [
            {"role": "system", "content": worker_msg}, {"role": "user", "content": base}
        ]
        assert set(case["answers"]) == {"structured", "text"}
        rendered = {}
        for arm, answer in case["answers"].items():
            messages = answer["request"]["messages"]
            assert messages[0] == {"role": "system", "content": pack["reviewer_prompt"]}
            expected_prefix = base + f"\n\nCategory guidance: {pack['guidance']}\n\nAnalyst draft:\n"
            assert messages[1]["role"] == "user"
            assert messages[1]["content"].startswith(expected_prefix)
            rendered[arm] = messages[1]["content"][len(expected_prefix):]
        if expected_draft is None:
            assert rendered["text"] == rendered["structured"] == "No validated draft is available."
        else:
            assert json.loads(rendered["structured"]) == expected_draft
            labels = [f"Status: {expected_draft['status']}"]
            for claim in expected_draft["claims"]:
                labels.append("\n".join(f"{key.title()}: {claim[key]}"
                                        for key in ("kind", "statement", "passage", "quote")))
            assert rendered["text"] == "\n\n".join(labels)
            format_changes += 1
        complete_pair_count += all(
            receipt.get("finish_reason") == "stop" and bool((receipt.get("content") or "").strip())
            for receipt in case["answers"].values()
        )
        recorded.extend([response, *case["answers"].values()])
    assert actual == manifest["cases"]
    assert len({case["case_id"] for case in cases}) == 16
    for receipt in recorded:
        request = receipt["request"]
        assert receipt["request_hash"] == digest(request)
        assert request["model"] == manifest["model"]
        assert request["temperature"] == 0 and request["max_tokens"] == 512
        assert request["chat_template_kwargs"] == {"enable_thinking": False}
        if "response" in receipt:
            response = receipt["response"]
            choice = response["choices"][0]
            assert receipt["content"] == choice["message"]["content"]
            assert receipt["finish_reason"] == choice["finish_reason"]
            assert receipt["usage"] == response.get("usage", {})

    connection = relate.connect(str(root / "bindings.relate"), read_only=True)
    try:
        linked = connection.execute(
            "MATCH (e:Execution)-[:USED_CONTEXT]->(r:Revision)<-[:HAS_REVISION]-(a:AgentBinding)"
            "-[:HEAD]->(head:Revision) "
            "RETURN e.case_id AS id, e.payload AS payload, r.seq AS used, head.seq AS head, "
            "r.package_hash AS package_hash, a.name AS category"
        ).fetchall()
        assert len(linked) == 16
        linked_by_id = {link["id"]: link for link in linked}
        assert len(linked_by_id) == 16
        for case in cases:
            linked_case = linked_by_id[case["case_id"]]
            assert (linked_case["used"], linked_case["head"]) == (1, 2)
            assert linked_case["category"] == case["category"]
            assert linked_case["package_hash"] == case["package_hash"]
            payload = json.loads(linked_case["payload"])
            assert payload["handoff_hash"] == case["handoff_hash"]
            assert payload["worker_request"] == case["worker_request"]
            assert payload["draft_hash"] == digest(case["draft"])
            assert payload["answers"] == {key: value["request_hash"] for key, value in case["answers"].items()}
    finally:
        connection.close()

    return {
        "dataset_hash_verified": True,
        "verified_paired_inputs_and_handoffs": len(cases),
        "review_pairs_with_format_change": format_changes,
        "verified_saved_requests": len(recorded),
        "complete_review_pairs": complete_pair_count,
        "distinct_successful_response_ids": len({r["response"]["id"] for r in recorded if "response" in r}),
        "observed_outcomes": dict(Counter(r.get("finish_reason") or r.get("error") for r in recorded)),
        "read_only_verified_execution_links_v1_under_head_v2": len(linked),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("dataset", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.result, args.dataset), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
