"""Synthetic routing scenarios with source slices, exact scope and explicit negatives."""

from context import sha
from financial_extraction import package
from ontology_tools import install


ISSUER = "DEMO SUPPLY CO"
EVENT = "demo-remediation-2023"
TAXONOMY = """
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .

f:RevenueNote a f:EvidenceConcept ; f:evidenceKind f:note ;
    skos:prefLabel "service revenue scope" .
f:ProceedingStatus a f:EvidenceConcept ; f:evidenceKind f:legal ;
    skos:prefLabel "remediation proceeding" .
f:RiskExposure a f:EvidenceConcept ; f:evidenceKind f:risk ;
    skos:prefLabel "remediation exposure" .
f:LossAccrual a f:Metric ; skos:prefLabel "recorded remediation loss" .
"""


def record(concept, period, value, quote, *, unit="", kind="quantity", subject="", binding="",
           section="Consolidated statements", scope="Consolidated"):
    source = section + "\n" + quote
    return {"concept": concept, "issuer": ISSUER, "period": period, "scope": scope,
            "value": value, "unit": unit, "kind": kind, "subject": subject, "binding": binding,
            "evidence": {"quote": quote, "source_sha": sha(source.encode()), "section": section,
                         "span": [len(section) + 1, len(source)], "synthetic": True}}


def need(ident, concept, period=2023, **other):
    return {"id": ident, "concept": concept, "issuer": ISSUER, "period": period, "scope": "Consolidated"} | other


def scenario_packet():
    authored = package()
    authored["ontology"] += TAXONOMY
    rows = [
        record("ServiceRevenue", 2023, "120", "2023 consolidated service revenue was USD 120 million.",
               unit="USDMillion"),
        record("ServiceRevenue", 2022, "100", "2022 consolidated service revenue was USD 100 million.",
               unit="USDMillion"),
        record("RevenueNote", 2023, "intra-group sales are eliminated",
               "Consolidated service revenue excludes intra-group sales.", kind="note", section="Note 2 Revenue"),
        record("ProceedingStatus", 2023, "pending", "The remediation proceeding remains pending.",
               kind="legal", binding=EVENT, section="Item 3 Legal Proceedings"),
        record("RiskExposure", 2023, "additional costs are possible",
               "The pending remediation proceeding could require additional costs.", kind="risk",
               subject=EVENT, section="Item 1A Risk Factors"),
        record("LossAccrual", 2023, "4", "A USD 4 million charge was recorded for the remediation proceeding.",
               unit="USDMillion", subject=EVENT, section="Note 9 Contingencies"),
        record("LossAccrual", 2023, "90", "USD 90 million was accrued for a separate matter.",
               unit="USDMillion", subject="another-matter", section="Note 9 Contingencies"),
    ]
    return authored, rows


def cases():
    legal = need("event", "remediation proceeding")
    risk = need("risk", "remediation exposure", subject_from="event")
    loss = need("charge", "recorded remediation loss", subject_from="event")
    return {
        "one-category": {"question": "What was 2023 service revenue?", "needs": [need("current", "Services")]},
        "two-categories": {"question": "How much did service revenue grow, and were intra-group sales included?",
                           "needs": [need("current", "Services"), need("prior", "Service revenue", 2022),
                                     need("basis", "service revenue scope")], "difference": ["current", "prior"]},
        "dependent-three-categories": {
            "question": "What is the status of the remediation proceeding, the disclosed risk and the recorded loss?",
            "needs": [risk, loss, legal],
        },
        "missing-bridge": {
            "question": "What risk and accrual apply to this proceeding in 2022?",
            "needs": [entry | {"period": 2022} for entry in (legal, risk, loss)],
        },
        "wrong-scope": {"question": "What was the North segment's 2023 service revenue?",
                        "needs": [need("current", "Services", scope="NorthSegment")]},
    }


def demo(registry):
    from ontology_routing import execute

    authored, rows = scenario_packet()
    snapshot = install(registry, authored, rows, "synthetic")
    return {"origin": "synthetic", "snapshot": snapshot, "cases": {
        name: {mode: execute(registry, snapshot, request, mode) for mode in ("star", "ontology")}
        for name, request in cases().items()
    }}
