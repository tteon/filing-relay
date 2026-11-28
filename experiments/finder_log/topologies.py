"""Directed communication patterns for FinDER category agents."""

from random import Random

from context import digest


ROLES = {
    "Accounting": "policy", "Footnotes": "policy", "Financials": "policy",
    "Company overview": "issuer", "Governance": "issuer", "Shareholder return": "issuer",
    "Legal": "exposure", "Risk": "exposure",
}
COMPANION = {
    "Accounting": "Financials", "Financials": "Footnotes", "Footnotes": "Accounting",
    "Company overview": "Governance", "Governance": "Legal", "Legal": "Risk",
    "Risk": "Financials", "Shareholder return": "Financials",
}
PATTERNS = {
    "independent": {"kind": "independent"},
    "chain": {"kind": "chain"},
    "ring": {"kind": "ring"},
    "star": {"kind": "star"},
    "tree": {"kind": "tree"},
    "layered": {"kind": "layered"},
    "complete": {"kind": "complete"},
    "community": {"kind": "community"},
    "role_adaptive": {"kind": "role_adaptive"},
    "review_feedback": {"kind": "review_feedback"},
    "task_fused": {"kind": "task_fused"},
    **{f"random_sparse_{seed}": {"kind": "random", "seed": seed, "edges": 7}
       for seed in (101, 202, 303)},
    **{f"random_layer_matched_{seed}": {"kind": "random", "seed": seed, "edges": 15}
       for seed in (101, 202, 303)},
}


def compile_edges(profile, task):
    root = task["category"]
    others = sorted(set(ROLES) - {root})
    order = [root, *others]
    kind = profile["kind"]
    if kind == "independent":
        return []
    if kind == "task_fused":
        return sorted({(peer, root) for peer in task["required_workers"] if peer != root})
    if kind == "chain":
        return [(child, parent) for parent, child in zip(order, order[1:])]
    if kind == "ring":
        return [(child, parent) for parent, child in zip(order, [*order[1:], root])]
    if kind == "star":
        return [(peer, root) for peer in others]
    if kind == "tree":
        return [(order[index], order[(index-1)//2]) for index in range(1, len(order))]
    if kind == "layered":
        middle = others[:3]
        return [(peer, root) for peer in middle] + [(leaf, peer) for leaf in others[3:] for peer in middle]
    if kind == "complete":
        return [(a, b) for a in order for b in order if a != b]
    if kind == "community":
        groups = {role: [a for a in order if ROLES[a] == role] for role in set(ROLES.values())}
        return sorted((a, b) for a in order for b in order if a != b and (
            ROLES[a] == ROLES[b] or (a == groups[ROLES[a]][0] and b == root)
        ))
    if kind in {"role_adaptive", "review_feedback"}:
        companion = COMPANION[root]
        edges = {(companion, root)}
        if kind == "review_feedback":
            edges.add((root, companion))
        else:
            words = set(task["question"].casefold().split())
            for peer, cues in {
                "Footnotes": {"note", "footnote", "notes", "adjustment"},
                "Financials": {"revenue", "margin", "cost", "earnings"},
                "Legal": {"litigation", "regulatory", "proceedings"},
                "Risk": {"uncertainty", "risk", "exposure"},
            }.items():
                if words & cues and root != peer:
                    edges.add((peer, root))
        return sorted(edges)
    if kind == "random":
        # Condition only on node count, edge budget, and seed. Disconnection is measurable.
        population = [(a, b) for a in order for b in order if a != b]
        seed = int(digest([profile["seed"], task["case_id"]]), 16)
        return sorted(Random(seed).sample(population, profile["edges"]))
    raise ValueError(f"unknown topology {kind}")
