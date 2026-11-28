"""Versioned numeric interpretation and checkable facts for Filing Relay."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from hashlib import sha256
import json
from pathlib import Path
import re

NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
DISPLAY = re.compile(
    rf"(?P<negative>\()?\s*(?P<sign>[+\-−])?\s*(?P<symbol>[$€£])?\s*"
    rf"(?P<number>{NUMBER})\s*(?P<suffix>%|b(?:asis points?|ps?)|percentage points?|"
    r"percent|pp|thousands?|millions?|billions?)?\s*(?P<close>\))?",
    re.I,
)
DECIMAL = re.compile(r"-?[0-9]{1,30}(?:\.[0-9]{1,12})?")
CURRENCIES = {"$": {"USD", "CAD", "AUD", "NZD"}, "€": {"EUR"}, "£": {"GBP"}}
KINDS = {"money", "money_per_share", "shares", "count", "ratio_level", "rate_change"}
PER_SHARE_EXCEPTION = re.compile(r"\bexcept\b[^\n]{0,70}\bper[- ]share\b", re.I)


class NumericHold(ValueError):
    """Return a machine-readable reason while preserving the original source."""


@dataclass(frozen=True)
class UnitContext:
    id: str
    text: str
    rank: int


def vocabulary():
    raw = Path(__file__).with_name("numeric_vocabulary.json").read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def shifted(number, exponent):
    with localcontext() as ctx:
        ctx.prec = 80
        return format(Decimal(number).scaleb(exponent), "f")


def choose_rules(rules, contexts, kind=None):
    matches = [
        (ctx.rank, name, rule["exponent"], ctx.id)
        for ctx in contexts
        for name, rule in rules.items()
        if re.search(rule["pattern"], ctx.text, re.I)
    ]
    if not matches:
        raise NumericHold("SCALE_UNRESOLVED")
    relevant = [m for m in matches if m[0] == max(item[0] for item in matches)]
    identities = {(m[1], m[2]) for m in relevant}
    if len(identities) != 1:
        raise NumericHold("SCALE_CONFLICT")
    name, exponent = identities.pop()
    if kind is not None and rules[name]["kind"] != kind:
        raise NumericHold("QUANTITY_KIND_MISMATCH")
    return name, exponent, sorted({m[3] for m in relevant})


def resolve_quantity(raw, kind, currency, contexts, *, cell_id, lexicon):
    """Normalize a bound source cell. Scope and unit contexts come from the source adapter."""
    if kind not in KINDS:
        raise NumericHold("QUANTITY_KIND_UNSUPPORTED")
    rendered = raw.strip()
    if rendered.casefold() in lexicon["missing"]:
        raise NumericHold("VALUE_MISSING")
    match = DISPLAY.fullmatch(rendered)
    if not match or bool(match["negative"]) != bool(match["close"]):
        raise NumericHold("VALUE_FORMAT_UNRESOLVED")
    if match["negative"] and match["sign"]:
        raise NumericHold("SIGN_CONFLICT")
    sign = "-" if match["negative"] or match["sign"] in {"-", "−"} else ""
    number = sign + match["number"].replace(",", "")
    if not DECIMAL.fullmatch(number):
        raise NumericHold("VALUE_OUTSIDE_DECIMAL_CONTRACT")
    money = kind in {"money", "money_per_share"}
    symbol = match["symbol"]
    if money and (not currency or not re.fullmatch(r"[A-Z]{3}", currency)):
        raise NumericHold("CURRENCY_UNRESOLVED")
    if symbol and (not money or currency not in CURRENCIES[symbol]):
        raise NumericHold("CURRENCY_CONFLICT")
    suffix = match["suffix"]
    if suffix:
        contexts = [*contexts, UnitContext(cell_id, suffix, 4)]
    is_rate = kind in {"ratio_level", "rate_change"}
    if suffix and bool(re.search(r"%|percent|^b(?:asis|p)|^pp$", suffix, re.I)) != is_rate:
        raise NumericHold("QUANTITY_KIND_MISMATCH")
    if is_rate:
        name, exponent, anchors = choose_rules(lexicon["rate"], contexts, kind)
    else:
        if any(re.search(rule["pattern"], context.text, re.I)
               for context in contexts if context.rank >= 2
               for rule in lexicon["rate"].values()):
            raise NumericHold("QUANTITY_KIND_MISMATCH")
        exceptions = [ctx.id for ctx in contexts if PER_SHARE_EXCEPTION.search(ctx.text)]
        if kind == "money_per_share" and exceptions:
            contexts = [*contexts, *(UnitContext(ref, "unscaled", 2) for ref in exceptions)]
        name, exponent, anchors = choose_rules(lexicon["magnitude"], contexts)
    unit = currency if kind == "money" else f"{currency}/share" if kind == "money_per_share" else kind
    return {"raw": raw, "raw_decimal": number, "normalized": shifted(number, exponent),
            "exponent": exponent, "unit": unit, "kind": kind, "rule": name, "rule_anchors": anchors}


def bound_observation(candidate, evidence):
    if not isinstance(candidate, dict) or not isinstance(candidate.get("anchor"), str):
        return None, ["ANCHOR_REQUIRED"]
    source = evidence.get(candidate["anchor"])
    if source is None:
        return None, ["ANCHOR_UNKNOWN"]
    issues = [
        "IDENTITY_MISMATCH:" + key
        for key in ("issuer", "filing", "period", "scope", "metric")
        if candidate.get(key) != source.get(key)
    ]
    if issues:
        return None, issues
    if candidate.get("kind") != source["kind"] or candidate.get("unit") != source["unit"]:
        return None, ["UNIT_OR_KIND_MISMATCH"]
    return source, []


def verify_numeric_fact(candidate, evidence):
    """Check identity before value. The source adapter selects the observation independently."""
    source, issues = bound_observation(candidate, evidence)
    if issues:
        return issues
    if candidate.get("scale10") != source["exponent"]:
        return ["SCALE_CONFLICT"]
    amount = candidate.get("value")
    if not isinstance(amount, str) or not DECIMAL.fullmatch(amount):
        return ["VALUE_NOT_DECIMAL"]
    if Decimal(amount) != Decimal(source["normalized"]):
        return ["VALUE_MISMATCH"]
    return []


def project_numeric_fact(candidate, evidence):
    """Materialize value and scale from source after verifying the candidate's semantic binding."""
    source, issues = bound_observation(candidate, evidence)
    if issues:
        return None, issues
    projected = {**candidate, "value": source["normalized"], "scale10": source["exponent"]}
    issues = verify_numeric_fact(projected, evidence)
    return (None if issues else projected), issues
