"""Freeze matched search candidates and evidence-link hypotheses for FinDER."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from context import digest
from corpus_contract import source_lines
from corpus_resume import graph_refs
from pilot import DATASET_SHA256, tokens
from registry import Registry
from shared_memory import ReferenceIndex
from taxonomy_review import term
from trace_extraction import save


TOP_K = 8
CHAR_CAP = 4800
DOMAINS = Path(__file__).with_name("domains.json")
ROLE_CUES = {
    "Accounting": r"accounting policy|recognition criteria|accounting principle|measurement basis|revenue recognition",
    "Company overview": r"business overview|our business|business segment|company overview|principal products",
    "Financials": r"consolidated statements?|operating income|balance sheets?|net income|cash flows",
    "Footnotes": r"note \d|see note|reconciliation|gross basis|net basis|components of",
    "Governance": r"board of directors|audit committee|executive officer|governance",
    "Legal": r"legal proceedings|litigat|lawsuit|court|settlement",
    "Risk": r"risk factors|adverse effect|exposure|could harm|uncertaint",
    "Shareholder return": r"repurchase|dividend|capital return|shares outstanding",
}
GENERIC = set("company companies group group s we our us customers revenue net income management consolidated subsidiaries board corporation business committee".split())


def read(path):
    return json.loads(path.read_bytes())


def excerpt(text, question):
    if len(text) <= CHAR_CAP:
        return {"text": text, "start": 0}
    query = Counter(tokens(question))
    starts = [0, *range(CHAR_CAP // 2, len(text) - CHAR_CAP, CHAR_CAP // 2), len(text) - CHAR_CAP]
    start = max(starts, key=lambda pos: len(query.keys() & set(tokens(text[pos:pos + CHAR_CAP]))))
    return {"text": text[start:start + CHAR_CAP], "start": start}


def role_for(text, fallback):
    counts = {name: len(re.findall(pattern, text, flags=re.IGNORECASE)) for name, pattern in ROLE_CUES.items()}
    return max(counts, key=lambda name: (counts[name], name == fallback)) if any(counts.values()) else fallback


def role_groups(sources, fallback):
    groups = defaultdict(list)
    for ref, source in sources.items():
        groups[role_for(source["text"], fallback)].append(ref)
    ranked = sorted(groups, key=lambda role: (-len(groups[role]), role != fallback, role))
    if len(ranked) > 2:
        groups[ranked[0]].extend(ref for role in ranked[2:] for ref in groups[role])
    return {role: groups[role] for role in ranked[:2]}


def read_anchors(passages, stores):
    rows = {}
    source_for = {item["sha256"]: item for item in passages}
    for store in stores:
        for row in graph_refs(store):
            ident = row["id"]
            assert ident in source_for and ident not in rows
            receipt = (store.parent / row["receipt"]).read_bytes()
            assert sha256(receipt).hexdigest() == row["sha"]
            source = source_for[ident]
            lines = source_lines(source["text"])
            anchors = []
            for entry in json.loads(receipt)["evidence"]:
                cand = entry["candidate"]
                start, end = entry["span"]
                assert lines[cand["line"]][start:end] == cand["quote"]
                bucket = entry["bucket"]
                if bucket == "mentions" and cand["kind"] == "entity":
                    key = term(cand["label"])
                    if (len(key) >= 5 and any(w not in GENERIC for w in key.split())
                            and key in term(cand["quote"])):
                        anchors.append({"key": key, "kind": "entity_mention", "quote": cand["quote"]})
                elif bucket == "relations" and cand["kind"] in {"component", "reported_relation"}:
                    left, right = term(cand["subject"]), term(cand["object"])
                    quote = term(cand["quote"])
                    if len(left) >= 4 and len(right) >= 4 and left in quote and right in quote:
                        anchors.append({"key": left + " / " + right, "kind": cand["kind"], "quote": cand["quote"]})
            rows[source["id"]] = sorted({(a["key"], a["kind"], a["quote"]) for a in anchors})
    assert len(rows) == len(passages)
    return rows


def graph_context(db, questions, passages, anchors, domains):
    db.execute("CREATE CONSTRAINT link_passage IF NOT EXISTS FOR (p:LinkPassage) REQUIRE p.id IS UNIQUE")
    db.execute("CREATE CONSTRAINT link_case IF NOT EXISTS FOR (q:LinkCase) REQUIRE q.id IS UNIQUE")
    db.execute("CREATE CONSTRAINT link_term IF NOT EXISTS FOR (t:LinkTerm) REQUIRE t.id IS UNIQUE")
    db.execute("UNWIND $rows AS row CREATE (:LinkPassage {id:row.id, sha:row.sha})",
               {"rows": [{"id": str(p["id"]), "sha": p["sha256"]} for p in passages]})
    db.execute("UNWIND $rows AS row CREATE (:LinkDomain {id:row.id, terms:row.terms, rule:row.rule})",
               {"rows": [{"id": key, "terms": value[:-1], "rule": value[-1]} for key, value in domains.items()]})
    grouped = defaultdict(list)
    for passage, values in anchors.items():
        for key, kind, quote in values:
            grouped[(key, kind)].append({"passage": str(passage), "quote": quote})
    keys = [{"id": digest([key, kind]), "name": key, "kind": kind, "occurrences": occurrences}
            for (key, kind), occurrences in grouped.items()]
    for start in range(0, len(keys), 300):
        db.execute("UNWIND $rows AS row CREATE (t:LinkTerm {id:row.id,name:row.name,kind:row.kind}) "
                   "WITH row,t UNWIND row.occurrences AS a MATCH (p:LinkPassage {id:a.passage}) "
                   "CREATE (p)-[:MENTIONS {quote:a.quote}]->(t)", {"rows": keys[start:start + 300]})
        db.commit()
    for start in range(0, len(questions), 200):
        db.execute("UNWIND $rows AS row CREATE (q:LinkCase {id:row.id,category:row.category}) "
                   "WITH row,q UNWIND row.refs AS ref MATCH (p:LinkPassage {id:ref.id}) "
                   "CREATE (q)-[:CANDIDATE {mode:ref.mode}]->(p)", {"rows": questions[start:start + 200]})
        db.commit()
    matches = db.execute("MATCH (q:LinkCase)-[a:CANDIDATE]->(p:LinkPassage)-[m:MENTIONS]->(t:LinkTerm) "
                         "RETURN q.id AS id,a.mode AS mode,p.id AS p,t.name AS name,t.kind AS kind,m.quote AS quote").fetchall()
    grouped = defaultdict(list)
    for row in matches:
        grouped[(row["id"], row["mode"])].append(row)
    rule_rows = db.execute("MATCH (d:LinkDomain) RETURN d.id AS id,d.terms AS terms,d.rule AS rule").fetchall()
    policies = {row["id"]: {"terms": row["terms"], "rule": row["rule"]} for row in rule_rows}
    assert set(policies) == set(domains)
    return grouped, policies


def evidence_links(records, excerpts):
    grouped = defaultdict(dict)
    for row in records:
        ref = row["p"]
        if row["quote"] in excerpts[ref]["text"]:
            grouped[(row["name"], row["kind"])][ref] = row["quote"]
    links = [{"label": key, "kind": kind, "sources": value}
             for (key, kind), value in grouped.items() if len(value) > 1]
    return sorted(links, key=lambda item: (-len(item["sources"]), item["kind"], item["label"]))[:8]


def necessity(matrix):
    rows = read(matrix / "necessity-ablation" / "verdicts.json")
    result = {}
    for ident, row in rows.items():
        if row["state"] != "multiple_necessary":
            continue
        subsets = {frozenset(check["refs"]): check["sufficient"] for check in row["checks"]}
        full = max(subsets, key=len)
        needed = sorted(ref[1:] for ref in full if subsets[full - {ref}] is False)
        if len(needed) >= 2:
            result[ident] = needed
    return result


def freeze(root, fixture, matrix, stores):
    fixture_id = read(fixture / "finder-input.json")
    assert fixture_id["dataset_sha256"] == DATASET_SHA256
    questions, passages = (fixture_id[key] for key in ("questions", "passages"))
    passages_for = {str(p["id"]): p for p in passages}
    index = ReferenceIndex([{"references": [p["text"] for p in passages]}])
    assert len(index.docs) == len(passages)
    anchors = read_anchors(passages, stores)
    domains = read(DOMAINS)
    packets, graph_rows = [], []
    for question in questions:
        ranked = index.ranked_ids(question["question"], TOP_K)
        bm25 = [str(passages[position]["id"]) for position in ranked]
        provided = list(dict.fromkeys(map(str, question["refs"])))
        ids = {"bm25": bm25}
        if len(provided) > 1:
            ids["provided"] = provided
        scopes = {mode: {ref: excerpt(passages_for[ref]["text"], question["question"]) for ref in refs}
                  for mode, refs in ids.items()}
        packets.append({"id": question["finder_id"], "index": question["id"], "q": question["question"],
                        "category": question["category"], "scopes": scopes})
        graph_rows.append({"id": question["finder_id"], "category": question["category"],
                           "refs": [{"id": ref, "mode": mode} for mode, refs in ids.items() for ref in refs]})
    registry = Registry(root / "evidence-relate")
    try:
        matches, policies = graph_context(registry.conn, graph_rows, passages, anchors, domains)
        registry.conn.flush()
    finally:
        registry.close()
    scores_only = {}
    gold = {row["id"]: row["answer"] for row in read(fixture / "finder-gold.json")}
    silver = necessity(matrix)
    for row, question in zip(packets, questions, strict=True):
        provided = sorted({str(ref) for ref in question["refs"]})
        scores_only[row["id"]] = {"answer": gold[row["index"]], "provided": provided,
                                  "silver_essential": silver.get(row["id"], [])}
        row["links"] = {mode: evidence_links(matches[(row["id"], mode)], clips)
                        for mode, clips in row["scopes"].items()}
        if "provided" in row["scopes"]:
            row["routes"] = role_groups(row["scopes"]["provided"], row["category"])
    retrieval = Counter(questions=len(packets))
    for q in packets:
        flags = scores_only[q["id"]]
        retrieved = set(q["scopes"]["bm25"])
        target = set(flags["provided"])
        retrieval["gold_slots"] += len(target)
        retrieval["matched_slots"] += len(target & retrieved)
        retrieval["all_provided_retrieved"] += target <= retrieved
        retrieval["some_provided_retrieved"] += bool(target & retrieved)
        retrieval["bm25_with_hypotheses"] += bool(q["links"]["bm25"])
        if len(target) > 1:
            retrieval["multi_questions"] += 1
            retrieval["multi_all_retrieved"] += target <= retrieved
            retrieval["multi_with_hypotheses"] += bool(q["links"]["provided"])
            retrieval["provided_multirole"] += len(q["routes"]) > 1
    assert retrieval["questions"] == 5703 and retrieval["multi_questions"] == 384 and len(silver) == 15
    save(root / "packet.json", {"questions": packets, "policies": policies})
    save(root / "gold.json", scores_only)
    save(root / "freeze.json", {"dataset": DATASET_SHA256, "questions": len(packets), "top_k": TOP_K,
                                "source_char_cap": CHAR_CAP, "passages": len(passages),
                                "anchored_mentions": sum(map(len, anchors.values())), "screen": len(silver),
                                "packet": digest({"questions": packets, "policies": policies}),
                                "gold": digest(scores_only), "retrieval": dict(retrieval)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("draft_stores", type=Path, nargs=2)
    args = parser.parse_args()
    freeze(args.root, args.fixture, args.matrix, args.draft_stores)
