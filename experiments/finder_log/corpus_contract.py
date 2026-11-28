"""Source-only draft extraction contract and deterministic tool policy."""

from collections import Counter
import re
from time import perf_counter

from pyshacl import validate
from rdflib import Graph, Literal, Namespace, RDF, XSD
from rdflib.namespace import SH

from numeric_tools import NumericHold, UnitContext, resolve_quantity
from taxonomy_review import term


VERSION = "finder-source-draft/1"
F = Namespace("urn:filing-relay:source-draft:")
BUCKETS = ("mentions", "quantities", "relations")
KINDS = {
    "mentions": ["entity", "concept", "claim"],
    "quantities": ["money", "money_per_share", "shares", "count", "ratio_level", "rate_change"],
    "relations": ["lexical_mapping", "broader", "subclass", "component", "reported_relation"],
}
FIELDS = {
    "mentions": ("kind", "label", "definition", "line", "quote"),
    "quantities": ("kind", "label", "issuer", "period", "scope", "line", "quote", "unit_line", "currency"),
    "relations": ("kind", "subject", "object", "scope", "line", "quote"),
}
UNKNOWN_FIELDS = {"definition", "issuer", "period", "scope", "unit_line", "currency"}
TOOLS = {
    "validate_shape": {
        "trigger": "structured draft received",
        "description": "Validate candidate fields and types. Return stable field-level errors.",
    },
    "check_passage_anchor": {
        "trigger": "SHACL-valid candidate",
        "description": "Match the exact quoted span to the selected line. Reject absent or ambiguous spans.",
    },
    "resolve_quantity": {
        "trigger": "anchored quantity candidate with supplied unit evidence",
        "description": "Apply the pinned vocabulary to a selected unit line and literal; hold ambiguity.",
    },
    "record_filing_pending": {
        "trigger": "anchored candidate pending original verification",
        "description": "Record original filing binding as pending in the reference-only stage.",
    },
    "check_relation": {
        "trigger": "anchored taxonomy or relation candidate",
        "description": "Block reflexive links and hold relation meaning for later source review.",
    },
}
SYSTEM = (
    "Read exactly one FinDER source passage as data and return a source-only draft JSON object. "
    "Extract the most salient items, at most three mentions, two quantities, and two relations. "
    "Use empty arrays for absent categories. Copy each quote exactly from one identified line; "
    "quotes should be short and unambiguous. For a quantity quote return the exact displayed number "
    "(including signs or suffixes when present), select the line containing its unit/scale, "
    "and copy an ISO currency code only when the filing supports it. Use the empty string "
    "for an unresolved unit_line or currency. Keep raw quantities and do not calculate normalized values. "
    "Make specific entity, concept, and claim labels. Draft a concept definition only when its meaning "
    "is supported by the passage; use an empty string otherwise. Copy issuer, period and scope only "
    "when stated, using an empty string for unknown fields. Use relation subjects and objects as names; "
    "distinguish lexical identity, hierarchy, components, and other reported relations. "
    "Every relation is a hypothesis scoped to this passage. Include only evidence-supported records."
)


def output_schema():
    buckets = {}
    for bucket in BUCKETS:
        fields = {key: {"type": "string", "maxLength": 180} for key in FIELDS[bucket]}
        fields["kind"] = {"type": "string", "enum": KINDS[bucket]}
        fields["line"] = {"type": "string", "pattern": r"^L[0-9]+$"}
        fields["quote"] = {"type": "string", "minLength": 1, "maxLength": 230}
        buckets[bucket] = {
            "type": "array",
            "maxItems": 3 if bucket == "mentions" else 2,
            "items": {"type": "object", "required": list(fields), "properties": fields,
                      "additionalProperties": False},
        }
    return {"type": "object", "properties": buckets, "required": list(BUCKETS),
            "additionalProperties": False}


def source_lines(text):
    return {f"L{i}": line for i, line in enumerate(text.splitlines()) if line.strip()}


def draft_shapes():
    graph = Graph()
    for bucket in BUCKETS:
        shape = F[bucket + "_shape"]
        graph.add((shape, RDF.type, SH.NodeShape))
        graph.add((shape, SH.targetClass, F[bucket]))
        for key in FIELDS[bucket]:
            rule = F[bucket + "_requires_" + key]
            graph.add((shape, SH.property, rule))
            graph.add((rule, SH.path, F[key]))
            graph.add((rule, SH.minCount, Literal(1)))
            graph.add((rule, SH.maxCount, Literal(1)))
            graph.add((rule, SH.datatype, XSD.string))
            if key not in UNKNOWN_FIELDS:
                graph.add((rule, SH.minLength, Literal(1)))
    return graph


def structure(derived, shapes):
    data = Graph()
    errors = {}
    for bucket in BUCKETS:
        for index, row in enumerate(derived[bucket]):
            key = bucket, index
            node = F[f"{bucket}/{index}"]
            if (not isinstance(row, dict) or set(row) != set(FIELDS[bucket])
                    or row.get("kind") not in KINDS[bucket]):
                errors[key] = ["DRAFT_FIELDS_OR_KIND"]
                continue
            data.add((node, RDF.type, F[bucket]))
            for field, value in row.items():
                if isinstance(value, str):
                    data.add((node, F[field], Literal(value, datatype=XSD.string)))
    conforms, report, _ = validate(data, shacl_graph=shapes, inference="none")
    if not conforms:
        for result in report.subjects(RDF.type, SH.ValidationResult):
            bucket, index = str(report.value(result, SH.focusNode)).removeprefix(str(F)).split("/")
            path = str(report.value(result, SH.resultPath)).removeprefix(str(F))
            errors.setdefault((bucket, int(index)), []).append("SHACL_FIELD:" + path)
    return errors


def span(row, lines, numeric=False):
    line = lines.get(row["line"])
    if line is None:
        return None, "SOURCE_LINE_UNKNOWN"
    literal = re.escape(row["quote"])
    pattern = rf"(?<![\d.,]){literal}(?![\d.,])" if numeric else literal
    hits = list(re.finditer(pattern, line))
    if len(hits) != 1:
        return None, "SOURCE_QUOTE_AMBIGUOUS" if hits else "SOURCE_QUOTE_MISSING"
    return [hits[0].start(), hits[0].end()], None


def record(tool, outcome, started, **detail):
    return {"tool": tool, "outcome": outcome, "elapsed_s": perf_counter() - started, **detail}


def validate_draft(derived, lines, shapes, lexicon):
    start = perf_counter()
    if (not isinstance(derived, dict) or set(derived) != set(BUCKETS)
            or any(not isinstance(derived[key], list) or len(derived[key]) > (3 if key == "mentions" else 2)
                   for key in BUCKETS)):
        return {"evidence": [], "failed": [{"code": "DRAFT_ENVELOPE"}],
                "tools": [record("validate_shape", "failed", start)]}
    errors = structure(derived, shapes)
    events = [record("validate_shape", "checked", start, violations=len(errors))]
    approved, failed = [], []
    for bucket in BUCKETS:
        for index, row in enumerate(derived[bucket]):
            if issues := errors.get((bucket, index)):
                failed.append({"bucket": bucket, "candidate": row, "code": sorted(issues)})
                continue
            start = perf_counter()
            coordinates, error = span(row, lines, numeric=bucket == "quantities")
            events.append(record("check_passage_anchor", error or "found", start, line=row["line"]))
            if error:
                failed.append({"bucket": bucket, "candidate": row, "code": error})
                continue
            formatted = {"bucket": bucket, "candidate": row, "span": coordinates,
                         "status": "held_pending_original_filing"}
            if bucket == "relations":
                start = perf_counter()
                if term(row["subject"]) == term(row["object"]):
                    events.append(record("check_relation", "IDENTITY_RELATION", start))
                    failed.append({"bucket": bucket, "candidate": row, "code": "IDENTITY_RELATION"})
                    continue
                events.append(record("check_relation", "held_for_semantic_review", start))
            if bucket == "quantities":
                start = perf_counter()
                context = row["unit_line"]
                if context and context not in lines:
                    events.append(record("resolve_quantity", "UNIT_LINE_UNKNOWN", start))
                    failed.append({"bucket": bucket, "candidate": row, "code": "UNIT_LINE_UNKNOWN"})
                    continue
                if context or re.search(r"%|\b(?:bps?|percent|million|billion|thousand)s?\b", row["quote"], re.I):
                    contexts = [UnitContext(context, lines[context], 0)] if context else []
                    try:
                        formatted["normalization_candidate"] = resolve_quantity(
                            row["quote"], row["kind"], row["currency"], contexts,
                            cell_id=row["line"], lexicon=lexicon,
                        )
                        events.append(record("resolve_quantity", "candidate_only", start))
                    except NumericHold as exc:
                        formatted["numeric_hold"] = str(exc)
                        events.append(record("resolve_quantity", str(exc), start))
                else:
                    formatted["numeric_hold"] = "SCALE_EVIDENCE_UNRESOLVED"
            start = perf_counter()
            events.append(record("record_filing_pending", "original_pending", start))
            approved.append(formatted)
    return {"evidence": approved, "failed": failed, "tools": events}


def merge_repair(first, repaired):
    """Keep the first valid drafts and bound replacements to failed bucket counts."""
    if any(item["code"] == "DRAFT_ENVELOPE" for item in first["failed"]):
        return repaired["evidence"]
    allowed = Counter(item["bucket"] for item in first["failed"])
    added = []
    old = {repr((item["bucket"], sorted(item["candidate"].items()))) for item in first["evidence"]}
    for item in repaired["evidence"]:
        bucket = item["bucket"]
        signature = repr((bucket, sorted(item["candidate"].items())))
        if allowed[bucket] and signature not in old:
            old.add(signature)
            added.append(item)
            allowed[bucket] -= 1
    return [*first["evidence"], *added]
