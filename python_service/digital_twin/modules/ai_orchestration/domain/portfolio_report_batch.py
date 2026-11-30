"""Bounded source allocation and independent review for wide report batches."""
from collections import Counter

from .portfolio_analysis import encoded, field

BATCH_SIZE = 8
SUBJECT_BYTES = 8500
SOURCE_GROUPS = (
    ("position",),
    ("graph:stock", "graph:crypto-asset", "graph:quote"),
    ("graph:company-financial-state", "company-report:recentFinancials"),
    ("graph:valuation-input-bundle", "graph:valuation-assessment", "graph:earnings-scenario-observation"),
    ("graph:macro-print", "graph:market-proxy-observation"),
    ("reviewed-research", "graph:research-evidence"),
    ("company-report:annualFinancials", "graph:company", "graph:business-profile"),
    ("graph:relative-performance-observation", "graph:price-path", "graph:price-bar"),
    ("graph:data-quality", "graph:coverage-gap", "graph:data-quality-status"),
    ("graph:news-article", "dated-opinion"),
)
PROVENANCE = ("sourceAsOf", "publishedAt", "observedAt", "provider", "source", "sourceUrl", "period", "reportPeriod", "currency", "unit",
              "sourceTimestampPresent", "sourceTimestampState", "freshnessStatus", "freshnessReferenceState",
              "judgementEvidenceUsable", "valuationDecisionEligible", "admission", "governance", "status", "label", "title",
              "reviewStatus", "evidence", "missing")


def shared_market(record):
    data = record["data"]
    if (record["kind"] == "graph:macro-print" and not data.get("accountId") and not data.get("symbol")
            and str(data.get("sourceWorldId") or "").startswith("market:")):
        return record["originalId"], encoded(data)
    return None


def select(records, subjects):
    chosen, common = {}, {}
    counts = Counter()
    by_subject = {symbol: [] for symbol in subjects}
    for record in records.values():
        by_subject[record["symbol"]].append(record)
    for symbol, candidates in by_subject.items():
        candidates.sort(key=lambda r: r["asOf"] or "", reverse=True)
        remaining = SUBJECT_BYTES
        for group in SOURCE_GROUPS:
            for record in candidates:
                if record["kind"] not in group:
                    continue
                identity = shared_market(record)
                if identity in common:
                    chosen[common[identity]]["publicMarketFor"].append(symbol)
                    counts[symbol] += 1
                    break
                size = len(encoded(record).encode()) + 100
                if size > remaining:
                    continue
                source_id = record["sourceId"]
                chosen[source_id] = record
                if identity:
                    common[identity] = source_id
                    chosen[source_id] = {**record, "publicMarketFor": [symbol]}
                counts[symbol] += 1
                remaining -= size
                break
    return chosen, dict(counts)


def review_data(data, draft):
    """Send the cited scalar with its enclosing provenance, once per path."""
    cited = {}
    for claims in draft.values():
        for claim in claims.values():
            for ref in claim["refs"]:
                sid, path = ref["sourceId"], ref["field"]
                record = data["selectedSources"][sid]
                source = cited.setdefault(sid, {k: record[k] for k in ("symbol", "kind", "asOf", "originalId")})
                if record.get("publicMarketFor"):
                    source["publicMarketFor"] = record["publicMarketFor"]
                paths = source.setdefault("fields", {})
                if path in paths:
                    continue
                node = record["data"]
                context = {}
                for part in path.split("."):
                    if isinstance(node, dict):
                        context.update({key: node[key] for key in PROVENANCE if key in node and node[key] is not None})
                        node = node[part]
                    else:
                        node = node[int(part)]
                paths[path] = {"value": field(record["data"], path), "context": context}
    return {k: data[k] for k in ("subjects", "snapshotAt", "quoteUse", "boundary") if k in data} | {
        "draft": draft, "citedSources": cited}


def synthesis_claims(claims, budget):
    result = {key: {k: claim[k] for k in ("status", "reviewStatus")} for key, claim in claims.items()}
    used = len(encoded(result).encode())
    for key, claim in claims.items():
        if claim["status"] == "unknown" or claim["reviewStatus"] != "approved":
            continue
        evidence = [ref for ref in claim["evidence"][:1]
                    if not isinstance(ref["value"], str) or len(ref["value"]) <= 240]
        detail = {"text": claim["text"], "evidence": evidence}
        size = len(encoded(detail).encode())
        if used + size <= budget:
            result[key].update(detail)
            used += size
    return result
