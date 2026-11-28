"""Check source bindings and taxonomic graph structure before semantic review."""

from collections import Counter, defaultdict


KINDS = {"concept", "lexical_mapping", "broader", "subclass", "component"}
HIERARCHY = {"broader", "subclass"}


def term(value):
    return " ".join(value.casefold().split())


def reachable(graph, start, end):
    todo, seen = [start], set()
    while todo:
        current = todo.pop()
        if current == end:
            return True
        if current not in seen:
            seen.add(current)
            todo.extend(graph.get(current, ()))
    return False


def review_taxonomy(proposals, evidence):
    """Return only deterministic findings. A reviewer still decides meaning and scope."""
    findings = [[] for _ in proposals]
    signatures = Counter()
    normalized = {}
    graphs = defaultdict(lambda: defaultdict(set))
    for index, item in enumerate(proposals):
        issues = findings[index]
        if not isinstance(item, dict):
            issues.append("DRAFT_FIELDS")
            continue
        kind = item.get("kind")
        subject, predicate_object = item.get("subject"), item.get("object")
        scope = item.get("scope")
        support = item.get("support")
        if (not isinstance(kind, str) or kind not in KINDS
                or not all(isinstance(x, str) and x.strip() for x in (subject, scope))
                or not isinstance(support, list) or not support
                or any(not isinstance(ref, str) for ref in support)):
            issues.append("DRAFT_FIELDS")
            continue
        if not isinstance(predicate_object, str) or not predicate_object.strip():
            issues.append("MISSING_CONCEPT_DEFINITION" if kind == "concept" else "MISSING_RELATION_ENDPOINT")
            continue
        edge = kind, term(subject), term(predicate_object), scope
        normalized[index] = edge
        signatures[edge] += 1
        docs = {evidence[ref]["filing"] for ref in support if ref in evidence}
        if any(ref not in evidence for ref in support):
            issues.append("UNRESOLVED_WITNESS")
        if scope == "cross_filing":
            if len(docs) < 2:
                issues.append("CROSS_FILING_SUPPORT_REQUIRED")
            if kind == "component":
                issues.append("FILING_COMPONENT_REQUIRES_LOCAL_SCOPE")
        elif len(docs) != 1 or scope not in docs:
            issues.append("SCOPE_WITNESS_MISMATCH")
        if kind == "lexical_mapping" and edge[1] == edge[2]:
            issues.append("IDENTITY_ALIAS")
        if kind in HIERARCHY:
            graphs[kind, scope][edge[1]].add(edge[2])
    for index, (kind, subject, target, scope) in normalized.items():
        if signatures[kind, subject, target, scope] > 1:
            findings[index].append("DUPLICATE_PROPOSAL")
        if kind in HIERARCHY and reachable(graphs[kind, scope], target, subject):
            findings[index].append("HIERARCHY_CYCLE")
    return [{"index": index, "status": "hold" if issues else "semantic_review",
             "issues": sorted(issues)} for index, issues in enumerate(findings)]
