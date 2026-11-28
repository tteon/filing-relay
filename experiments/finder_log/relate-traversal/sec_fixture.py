"""Resolve exact, uniquely valued USD facts from prior SEC Company Facts captures."""

import hashlib
import json
import sys
from datetime import date
from pathlib import Path

TAGS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "OperatingIncomeLoss",
    "Liabilities",
)


def periods(records, duration):
    selected = {}
    for entry in records:
        if entry["form"] != "10-K" or ("start" in entry) != duration:
            continue
        if duration:
            days = (date.fromisoformat(entry["end"]) - date.fromisoformat(entry["start"])).days
            if not 350 <= days <= 380:
                continue
        selected.setdefault((entry["accn"], entry["end"]), []).append(entry)
    return selected


def extract(source):
    raw = source.read_bytes()
    data = json.loads(raw)
    gaap = data["facts"]["us-gaap"]
    emitted = set()
    digest = hashlib.sha256(raw).hexdigest()
    for revenue_tag in (TAGS[0], "Revenues", "SalesRevenueNet"):
        tags = (revenue_tag, *TAGS[1:])
        by_tag = [periods(gaap.get(tag, {}).get("units", {}).get("USD", []), i != 2)
                  for i, tag in enumerate(tags)]
        for accession, end in sorted(set.intersection(*(set(p) for p in by_tag)) - emitted):
            matched = [p[(accession, end)] for p in by_tag]
            unique = [{(e.get("start", ""), e["val"]) for e in entries} for entries in matched]
            if any(len(items) != 1 for items in unique):
                continue
            revenue, op_income, liabilities = (next(iter(items)) for items in unique)
            if revenue[0] != op_income[0]:
                continue
            emitted.add((accession, end))
            yield {
                "company": str(data["cik"]).zfill(10), "issuer": data["entityName"], "accession": accession,
                "start": revenue[0], "end": end, "unit": "USD", "tags": tags,
                "sha256": digest, "values": [revenue[1], op_income[1], liabilities[1]],
            }


if __name__ == "__main__":
    inputs = sorted({path for folder in sys.argv[1:]
                     for path in Path(folder).glob("*-companyfacts.json")})
    rows = [row for path in inputs for row in extract(path)]
    if not inputs or len({row["company"] for row in rows}) != len(inputs):
        raise ValueError("expected resolved 10-K facts for every distinct captured issuer")
    print(json.dumps(rows, indent=2))
