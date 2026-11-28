"""Check original SEC Inline XBRL values using ontology-defined selectors."""

from decimal import Decimal
import re
from xml.etree import ElementTree

from context import sha


NS = {
    "ix": "http://www.xbrl.org/2013/inlineXBRL",
    "xbrli": "http://www.xbrl.org/2003/instance",
    "xbrldi": "http://xbrl.org/2006/xbrldi",
}


def read_facts(text, issuer, cik, year, axis, measure, scale, metrics):
    body = text.encode()
    if len(body) > 16 * 1024 * 1024 or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", body, re.I):
        raise ValueError("unsupported filing XML")
    root = ElementTree.fromstring(body)
    if re.fullmatch(r"[0-9]{1,10}", cik) is None:
        raise ValueError("invalid CIK")
    if not any(n.get("name") == "dei:EntityRegistrantName"
               and "".join(n.itertext()).strip().strip("'\"").casefold() == issuer.casefold()
               for n in root.findall(".//ix:nonNumeric", NS)):
        raise ValueError("filing registrant mismatch")
    contexts = {}
    for c in root.findall(".//xbrli:context", NS):
        identifier = c.find("xbrli:entity/xbrli:identifier", NS)
        if identifier is None or identifier.get("scheme") != "http://www.sec.gov/CIK":
            continue
        if (identifier.text or "").strip().lstrip("0") != cik.lstrip("0"):
            continue
        start = c.findtext("xbrli:period/xbrli:startDate", namespaces=NS)
        end = c.findtext("xbrli:period/xbrli:endDate", namespaces=NS)
        if (start, end) != (f"{year}-01-01", f"{year}-12-31"):
            continue
        dimensions = c.findall(".//xbrldi:explicitMember", NS)
        if len(dimensions) != 1 or dimensions[0].get("dimension") != axis:
            continue
        if c.find(".//xbrldi:typedMember", NS) is not None:
            continue
        contexts[c.get("id")] = dimensions[0].text
    units = {u.get("id") for u in root.findall(".//xbrli:unit", NS)
             if len(u) == 1 and u.findtext("xbrli:measure", namespaces=NS) == measure}
    results = {}
    document_hash = sha(body)
    for metric, (concept, member) in metrics.items():
        matched = []
        for node in root.findall(".//ix:nonFraction", NS):
            ctx = node.get("contextRef")
            if node.get("name") != concept or contexts.get(ctx) != member or node.get("unitRef") not in units:
                continue
            if node.get("scale") != str(scale) or node.get("format") != "ixt:num-dot-decimal":
                continue
            raw = "".join(node.itertext()).strip()
            sign = node.get("sign")
            if (not node.get("id") or sign not in (None, "-")
                    or not re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?", raw)):
                continue
            matched.append({
                "document_sha256": document_hash, "fact_id": node.get("id"), "context_id": ctx,
                "raw": raw, "amount": str(Decimal((sign or "") + raw.replace(",", ""))),
                "concept": concept, "member": member, "scale": scale, "cik": cik,
            })
        if len(matched) == 1:
            results[metric] = matched[0]
    return results
