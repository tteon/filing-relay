"""Versioned financial concept and fact views for bounded Relate read tools."""

import json
import re

import relate
from rdflib import RDF, SKOS

from context import digest, dumps
from financial_extraction import Contract, F, recheck, short


def label_key(value):
    return " ".join(value.casefold().split())


def read_concepts(package):
    graph = Contract.graph(package["ontology"])
    concepts = {}
    for node in sorted(set(graph.subjects(RDF.type, F.Metric)) | set(graph.subjects(RDF.type, F.EvidenceConcept))):
        if not str(node).startswith(str(F)) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", short(node)):
            raise ValueError("invalid financial concept ID")
        labels = {short(node), re.sub(r"(?<=[a-z])(?=[A-Z])", " ", short(node))}
        for predicate in (F.rowLabel, SKOS.prefLabel, SKOS.altLabel):
            labels.update(map(str, graph.objects(node, predicate)))
        kind = graph.value(node, F.evidenceKind, any=False)
        scope = graph.value(node, F.queryScope, any=False)
        concepts[short(node)] = {"id": short(node), "kind": short(kind) if kind else "quantity",
                                 "scope": short(scope) if scope else "",
                                 "labels": sorted(labels), "definition": str(graph.value(node, F.definition) or "")}
    if not concepts:
        raise ValueError("financial release must define at least one concept")
    return concepts


def verified_packet(store, run_ids):
    """Replay approved extraction sources and project only original-backed numeric facts."""
    envelope, records = None, []
    conn = relate.connect(str(store), read_only=True)
    try:
        for run_id in sorted(set(run_ids)):
            receipt = recheck(store, run_id)
            if receipt["verification_level"] != "filing_and_excerpt":
                raise ValueError("an original filing is required for release")
            row = conn.execute(
                "MATCH (r:Revision)<-[:USED_ONTOLOGY]-(e:ExtractionRun {id:$id})"
                "-[:READ_SOURCE]->(s:FinancialSource) "
                "RETURN r.envelope AS envelope,e.raw AS raw,s.text AS source,s.sha AS sha",
                {"id": run_id},
            ).fetchone()
            used = json.loads(row["envelope"])
            if used["package_hash"] != receipt["ontology_hash"] or row["sha"] != receipt["source_hash"]:
                raise ValueError("extraction release changed during replay")
            if envelope and used != envelope:
                raise ValueError("source runs must use the same pinned release")
            envelope = used
            raw = json.loads(row["raw"])
            for index, report in enumerate(receipt["reports"]):
                if report["stage"] != "verified" or not report["evidence"].get("original"):
                    continue
                claim, evidence = raw[index], report["evidence"]
                start, end = evidence["header_span"]
                records.append({
                    "concept": claim["metric"], "issuer": claim["issuer"], "period": claim["fiscalYear"],
                    "scope": claim["scope"], "kind": "quantity", "value": claim["amount"], "unit": claim["unit"],
                    "subject": "", "binding": "", "evidence": {
                        "source_sha": row["sha"], "quote": evidence["quote"],
                        "header": row["source"][start:end], "value_span": [evidence["start"], evidence["end"]],
                        "original": evidence["original"], "extraction_run": run_id,
                    },
                })
    finally:
        conn.close()
    if not records:
        raise ValueError("no verified original-backed facts in selected extraction runs")
    return envelope["package"], records


def install(registry, package, records, origin):
    """Commit one immutable release and an explicitly selected fact snapshot."""
    concepts = read_concepts(package)
    release = digest(package)
    facts = {}
    for record in records:
        spec, proof = concepts[record["concept"]], record["evidence"]
        if spec["kind"] != record["kind"] or spec["scope"] not in {"", record["scope"]}:
            raise ValueError("published record violates concept contract")
        if record["kind"] == "quantity" and (not record["unit"] or not re.fullmatch(
                r"-?[0-9]{1,45}(?:\.[0-9]{1,45})?", record["value"])):
            raise ValueError("quantities require a bounded exact decimal and a unit")
        if not proof["quote"] or len(proof["quote"]) > 1200 or len(dumps(proof)) > 8000:
            raise ValueError("evidence must be a bounded resolving slice")
        if origin == "filing_and_excerpt" and not proof.get("original"):
            raise ValueError("original filing provenance is required")
        facts[digest([release, origin, record])] = record
    snapshot = digest([release, origin, sorted(facts)])
    conn = registry.conn
    try:
        if conn.execute("MATCH (s:FactSnapshot {id:$id}) RETURN s.id AS id", {"id": snapshot}).fetchone():
            return snapshot
        conn.execute("MERGE (:FinancialRelease {id:$id,package:$pack})",
                     {"id": release, "pack": dumps(package)})
        for concept in concepts.values():
            conn.execute(
                "MATCH (r:FinancialRelease {id:$release}) "
                "MERGE (c:ReleaseConcept {id:$id,release:$release}) "
                "ON CREATE SET c.kind=$kind,c.spec=$spec MERGE (r)-[:DEFINES]->(c)",
                {"release": release, "id": concept["id"], "kind": concept["kind"], "spec": dumps(concept)},
            )
        conn.execute(
            "MATCH (r:FinancialRelease {id:$release}) CREATE (:FactSnapshot {id:$id,origin:$origin})"
            "-[:USES_RELEASE]->(r)", {"release": release, "id": snapshot, "origin": origin},
        )
        for ident, fact in sorted(facts.items()):
            proof = fact["evidence"]
            fields = {key: value for key, value in fact.items() if key != "evidence"}
            conn.execute(
                "MATCH (s:FactSnapshot {id:$snapshot}), (c:ReleaseConcept {id:$concept,release:$release}) "
                "CREATE (s)-[:INCLUDES]->(f:QueryableFact {id:$id,issuer:$issuer,period:$period,"
                "scope:$scope,subject:$subject,binding:$binding,kind:$kind,value:$value,unit:$unit}), "
                "(f)-[:INSTANCE_OF]->(c), (f)-[:EVIDENCED_BY]->"
                "(:EvidenceSlice {source_sha:$source_sha,payload:$proof})",
                fields | {"id": ident, "snapshot": snapshot, "release": release,
                          "source_sha": proof["source_sha"], "proof": dumps(proof)},
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return snapshot


class FactTools:
    def __init__(self, conn, snapshot):
        self.conn = conn
        self.snapshot = snapshot
        row = conn.execute(
            "MATCH (s:FactSnapshot {id:$snapshot})-[:USES_RELEASE]->(r:FinancialRelease) "
            "RETURN r.id AS id,r.package AS package,s.origin AS origin", {"snapshot": snapshot},
        ).fetchone()
        if row is None:
            raise ValueError("unknown fact snapshot")
        self.release = row["id"]
        self.origin = row["origin"]
        package = json.loads(row["package"])
        if digest(package) != self.release:
            raise ValueError("financial release digest mismatch")
        rows = conn.execute(
            "MATCH (:FinancialRelease {id:$release})-[:DEFINES]->(c:ReleaseConcept) "
            "RETURN c.id AS id,c.spec AS spec ORDER BY c.id", {"release": self.release},
        ).fetchall()
        self.concepts = {row["id"]: json.loads(row["spec"]) for row in rows}
        if len(self.concepts) != len(rows) or self.concepts != read_concepts(package):
            raise ValueError("financial concept projection differs from pinned release")

    def concept(self, label, scope):
        key = label_key(label)
        matches = [concept for concept in self.concepts.values()
                   if concept["scope"] in {"", scope} and key in map(label_key, concept["labels"])]
        return (matches[0], None) if len(matches) == 1 else (
            None, "ambiguous_concept" if matches else "unknown_concept")

    def find_facts(self, concept, issuer, period, scope, subject):
        rows = self.conn.execute(
            "MATCH (:FactSnapshot {id:$snapshot})-[:INCLUDES]->(f:QueryableFact "
            "{issuer:$issuer,period:$period,scope:$scope,subject:$subject})-[:INSTANCE_OF]->"
            "(:ReleaseConcept {id:$concept,release:$release}) "
            "RETURN f.id AS fact_id,f.value AS value,f.kind AS kind,f.unit AS unit,f.binding AS binding "
            "ORDER BY f.id LIMIT 2",
            {"snapshot": self.snapshot, "release": self.release, "concept": concept,
             "issuer": issuer, "period": period, "scope": scope, "subject": subject},
        ).fetchall()
        if len(rows) != 1:
            return {"status": "ambiguous_fact" if rows else "not_found"}
        return {"status": "found", **dict(rows[0]), "concept": concept, "issuer": issuer,
                "period": period, "scope": scope, "subject": subject,
                "release": self.release, "snapshot": self.snapshot}

    def resolve_evidence(self, fact_id, concept, issuer, period, scope, subject):
        rows = self.conn.execute(
            "MATCH (:FactSnapshot {id:$snapshot})-[:INCLUDES]->"
            "(f:QueryableFact {id:$id,issuer:$issuer,period:$period,scope:$scope,subject:$subject})"
            "-[:INSTANCE_OF]->(:ReleaseConcept {id:$concept,release:$release}), "
            "(f)-[:EVIDENCED_BY]->(e:EvidenceSlice) RETURN e.payload AS proof LIMIT 2",
            {"id": fact_id, "snapshot": self.snapshot, "release": self.release, "concept": concept,
             "issuer": issuer, "period": period, "scope": scope, "subject": subject},
        ).fetchall()
        return {"status": "found", "evidence": json.loads(rows[0]["proof"])} if len(rows) == 1 else {
            "status": "not_found"}
