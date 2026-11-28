"""Freeze an explicitly reviewed FinDER cohort before benchmark inference."""

import argparse
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import re

from context import digest, locator, sha
from pilot import DATASET_SHA256, write_json


def necessary_passages(claims, line_index):
    """Enumerate single-passage sufficiency and recompute every removal from accepted supports."""
    passages = {line.split(":")[0] for line in line_index}
    if not claims:
        raise ValueError("required claims are missing")
    alternatives = []
    for claim in claims:
        supports = claim.get("support_sets")
        if (not claim.get("text") or not supports
                or any(not option or any(line not in line_index for line in option) for option in supports)):
            raise ValueError("a claim has no reviewed support or references an unknown line")
        alternatives.append([{name.split(":")[0] for name in option} for option in supports])
    necessary = {passage for passage in passages if any(
        all(passage in option for option in claim) for claim in alternatives)}
    sufficient = {passage for passage in passages if all(
        {passage} in claim for claim in alternatives)}
    return necessary, sufficient


def check_source_review(review, lines, forbidden_issuers, forbidden_filings, source_dir):
    if not review.get("blinded_to_arms") or not review.get("blinded_to_answers") or not review.get("support_census_complete"):
        raise ValueError("independent pre-generation review and all-passage support census required")
    document_ids, issuer_ids = set(), set()
    by_line = {}
    for source in review.get("original_sources", ()):
        cik, filing = source["cik"], source["accession"]
        url = source["url"]
        if (not re.fullmatch(r"[0-9]{10}", cik)
                or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", filing)
                or not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/"
                                    + str(int(cik)) + "/" + filing.replace("-", "") + r"/[^/?#]+", url)):
            raise ValueError("source is missing a canonical SEC filing identity")
        if cik in forbidden_issuers or filing in forbidden_filings:
            raise ValueError("source identity overlaps development")
        document_ids.add(filing)
        issuer_ids.add(cik)
        content_hash = source["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", content_hash):
            raise ValueError("source is missing a content hash")
        raw = (source_dir / content_hash).read_bytes()
        if sha(raw) != content_hash:
            raise ValueError("original source hash mismatch")
        for anchor in source["anchors"]:
            ref, excerpt = anchor["line_id"], anchor["original_text"]
            if (ref not in lines or not excerpt.strip() or not anchor["location"].strip()
                    or excerpt.encode() not in raw):
                raise ValueError("source anchor does not resolve in the verified source text")
            by_line[ref] = (cik, filing)
    supported = {line for claim in review["required_claims"] for option in claim["support_sets"] for line in option}
    if not supported <= by_line.keys():
        raise ValueError("every reviewed support line needs an original source anchor")
    if {line.split(":")[0] for line in by_line} != {line.split(":")[0] for line in lines}:
        raise ValueError("the source census must resolve every candidate passage")
    if set(review["filing_ids"]) != document_ids or review["issuer_id"] not in issuer_ids:
        raise ValueError("review summary and complete source identities differ")
    calculations = review.get("calculation_receipts", ())
    if review.get("requires_calculation") and not calculations:
        raise ValueError("the numerical rubric requires an independent calculation receipt")
    for calculation in calculations:
        operands = calculation["operands"]
        if any(item["line_id"] not in supported for item in operands):
            raise ValueError("a calculation operand lacks reviewed evidence")
        numbers = [Decimal(item["value"]) for item in operands]
        match calculation["operation"], numbers:
            case "difference", [a, b]:
                value = a - b
            case "turnover", [cost, opening, closing]:
                value = 2 * cost / (opening + closing)
            case "ratio", [a, b]:
                value = a / b
            case "percent_change", [new, old]:
                value = 100 * (new - old) / old
            case _:
                raise ValueError("unsupported calculation or operand count")
        places = calculation["decimal_places"]
        if not isinstance(places, int) or not 0 <= places <= 12 or not value.is_finite():
            raise ValueError("invalid calculation result or rounding precision")
        if value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP) != Decimal(calculation["value"]):
            raise ValueError("calculation does not replay")
    return sorted(issuer_ids)


def freeze(dataset, reviews, *, source_dir=None):
    import pyarrow.parquet as pq

    if sha(dataset.read_bytes()) != DATASET_SHA256:
        raise ValueError("FinDER snapshot mismatch")
    accepted = [r for r in reviews["items"] if r.get("decision")=="accepted"]
    ids = {r["id"] for r in accepted}
    counts = Counter(r.get("group") for r in accepted)
    if counts != {"single":24,"multi":24} or len(ids)!=48:
        raise ValueError(f"primary evaluation requires 24 reviewed single + 24 reviewed multi; got {dict(counts)}")
    if source_dir is None:
        raise ValueError("the original SEC source archive is required to lock the primary evaluation")
    items = {r["_id"]:r for r in pq.read_table(dataset).to_pylist() if r["_id"] in ids}
    if set(items)!=ids:
        raise ValueError("review contains unknown FinDER IDs")
    dev_issuers = set(reviews["development_issuers"])
    dev_filings = set(reviews["development_filings"])
    locked=[]
    for review in accepted:
        key=review["id"]
        row=items[key]
        lines=locator(row["references"])
        required={"reviewer","issuer_id","filing_ids","required_claims"}
        if any(not review.get(field) for field in required):
            raise ValueError(f"{key}: missing review evidence")
        claims=review["required_claims"]
        necessary, sufficient = necessary_passages(claims, lines)
        issuers = check_source_review(review, lines, dev_issuers, dev_filings, source_dir)
        if review["group"]=="multi":
            if sufficient or len(necessary) < 2:
                raise ValueError(f"{key}: two individually necessary references required")
        elif not sufficient:
            raise ValueError(f"{key}: a single passage must cover every required claim")
        locked.append({"id":key,"group":review["group"],"issuer_id":review["issuer_id"],
                       "all_issuer_ids":issuers,"filing_ids":review["filing_ids"],"reviewer":review["reviewer"],
                       "query_hash":digest(row["text"]),
                       "source_hash":digest(lines),
                       "indispensable_passages": sorted(necessary),
                       "rubric_hash":digest(review)})
    body={"dataset_sha256":DATASET_SHA256,"review_manifest_sha256":digest(reviews),
          "by_group":dict(counts),"cases":sorted(locked,key=lambda x:x["id"])}
    return body | {"cohort_hash":digest(body)}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--reviews",type=Path,required=True)
    p.add_argument("--original-sources",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    write_json(args.out,freeze(args.data,json.loads(args.reviews.read_text()),source_dir=args.original_sources))
