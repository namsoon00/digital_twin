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
    ("graph:macro-print",),
    ("reviewed-research", "graph:research-evidence"),
    ("company-report:annualFinancials", "graph:company", "graph:business-profile"),
    ("graph:relative-performance-observation", "graph:price-path", "graph:price-bar"),
    ("graph:market-proxy-observation",),
    ("graph:data-quality", "graph:coverage-gap", "graph:data-quality-status"),
    ("graph:news-article", "dated-opinion"),
)
PROVENANCE = ("sourceAsOf", "publishedAt", "observedAt", "provider", "source", "sourceUrl", "period", "reportPeriod", "currency", "unit",
              "sourceTimestampPresent", "sourceTimestampState", "freshnessStatus", "freshnessReferenceState",
              "judgementEvidenceUsable", "valuationDecisionEligible", "admission", "governance", "status", "label", "title",
              "reviewStatus", "evidence", "missing", "frequency", "durationBasis", "scope", "official", "derived",
              "sourceDocumentId", "sourceMetric", "sourceReferences", "previousPeriod", "currentPeriod", "basis")
FINANCIAL_METRICS = ("revenue", "operatingIncome", "netIncome", "operatingCashFlow", "freeCashFlow", "capitalExpenditure",
                     "totalDebt", "stockBasedCompensation", "earningsPerShare")
FINANCIAL_FIELDS = ("key", "label", "value", "period", "periodStart", "durationBasis", "currency", "unit", "scope",
                    "official", "derived", "provider", "sourceDocumentId", "sourceMetric", "sourceUrl")
QUOTE_FIELDS = ("id", "label", "symbol", "kind", "market", "currency", "currentPrice", "previousClose", "priceChangeRate",
                "changeRate", "change24h", "change7d", "ma5", "ma20", "ma60", "ma5Distance", "ma20Distance", "ma60Distance",
                "ma20Slope", "ma60Slope", "volume", "volume24h", "volumeRatio", "marketCap", "positionAccountWeight",
                "positionRole", "profitLossRate", "investorFlowComplete", "foreignNetVolume", "institutionNetVolume",
                "investorFlowSourceAsOf", "source", "provider", "asOf", "sourceAsOf", "sourceTimestampPresent", "sourceTimestampState",
                "judgementEvidenceUsable", "freshnessStatus", "freshnessReferenceState", "freshnessGateReason", "maxAgeMinutes",
                "marketSessionStatus", "admission", "governance", "sourceWorldId", "sourceSnapshotId", "sourceEntityId")


def quote_excerpt(fact):
    return {key: fact[key] for key in QUOTE_FIELDS if key in fact}


def financial_excerpt(entry, *, include_operating_adjustments=False):
    """Keep whole reported values with their scope, periods and source identity."""
    candidates = {row.get("key"): row for row in entry.get("metrics", []) if isinstance(row, dict)}
    metrics = []
    keys = FINANCIAL_METRICS
    adjustment = candidates.get("cryptoAssetUnrealizedGainLossOperating") or {}
    include_adjustment = (include_operating_adjustments and adjustment.get("value") is not None
                          and adjustment.get("official") is True
                          and bool(adjustment.get("sourceDocumentId") or adjustment.get("sourceUrl")))
    if include_adjustment:
        keys = (*keys[:2], "cryptoAssetUnrealizedGainLossOperating", *keys[2:])
    for key in keys:
        row = candidates.get(key) or {}
        if row.get("value") is None:
            continue
        metric = {key: row[key] for key in FINANCIAL_FIELDS if key in row}
        if row.get("sourceReferences"):
            metric["sourceReferences"] = row["sourceReferences"][:1]
        comparison = row.get("comparison") or {}
        if comparison:
            metric["comparison"] = {key: comparison[key] for key in ("basis", "previousPeriod", "previousValue",
                "currentPeriod", "currentValue", "changePct", "previousSource", "source") if key in comparison}
        metrics.append(metric)
        if len(metrics) == (6 if include_adjustment else 5):
            break
    return {key: entry[key] for key in ("observationId", "period", "frequency", "publishedAt") if key in entry} | {"metrics": metrics}


def shared_market(record):
    data = record["data"]
    if (record["kind"] == "graph:macro-print" and not data.get("accountId") and not data.get("symbol")
            and str(data.get("sourceWorldId") or "").startswith("market:")):
        return record["originalId"], encoded(data)
    return None


def recent_financial_record(candidates, remaining):
    """Choose by reporting period and attributable official figures within the subject budget."""
    def order(record):
        data = record["data"]
        metrics = data["metrics"]
        attributable = sum(m.get("official") is True and bool(m.get("sourceDocumentId") or m.get("sourceUrl"))
                           for m in metrics)
        return data["period"], attributable, data.get("publishedAt") or "", record["asOf"] or "", record["sourceId"]

    def fits(record):
        return len(encoded(record).encode()) + 100 <= remaining

    def bounded(record):
        if fits(record):
            return record
        # Keep whole measurements with their own dates, basis and source. A
        # single large comparison should not evict every figure in a filing.
        metrics = record["data"]["metrics"]
        core = ("operatingIncome", "operatingCashFlow", "cryptoAssetUnrealizedGainLossOperating", "freeCashFlow")
        ordered = sorted(metrics, key=lambda m: core.index(m["key"]) if m["key"] in core else len(core))
        kept = []
        for metric in ordered:
            proposal = {**record, "data": {**record["data"], "metrics": [*kept, metric],
                                            "omittedExcerptMetrics": len(metrics) - len(kept) - 1}}
            if fits(proposal):
                kept.append(metric)
        if kept:
            return {**record, "data": {**record["data"], "metrics": kept, "omittedExcerptMetrics": len(metrics) - len(kept)}}
        return None

    financials = (bounded(r) for r in candidates if r["kind"] == "company-report:recentFinancials"
                  and r["data"].get("period") and r["data"].get("metrics"))
    return max((r for r in financials if r), key=order, default=None)


def select(records, subjects, *, prioritize=False, focus=None):
    chosen, common = {}, {}
    counts = Counter()
    by_subject = {symbol: [] for symbol in subjects}
    for record in records.values():
        by_subject[record["symbol"]].append(record)
    groups = SOURCE_GROUPS
    if prioritize:
        from .portfolio_report_evidence import citation_fields
        groups = (("position",), ("reviewed-research",), ("company-report:recentFinancials",), ("dated-opinion",),
                  *(tuple(kind for kind in group if kind not in {"position", "reviewed-research", "company-report:recentFinancials", "dated-opinion"})
                    for group in SOURCE_GROUPS))
    for symbol, candidates in by_subject.items():
        candidates.sort(key=lambda r: r["asOf"] or "", reverse=True)
        if focus and symbol == focus.get("symbol"):
            candidates.sort(key=lambda r: not (r["kind"] == "reviewed-research" and r["originalId"] == focus["caseId"]))
        remaining = SUBJECT_BYTES
        for group in groups:
            group_candidates = candidates
            if prioritize and group == ("company-report:recentFinancials",):
                recent = recent_financial_record(candidates, remaining)
                group_candidates = [recent] if recent else []
            for record in group_candidates:
                if record["kind"] not in group or (prioritize and not citation_fields(record)):
                    continue
                identity = shared_market(record)
                if identity in common:
                    chosen[common[identity]]["publicMarketFor"].append(symbol)
                    counts[symbol] += 1
                    break
                size = len(encoded(record).encode()) + 100
                if size > remaining or (prioritize and record["kind"] == "reviewed-research" and size > 3000):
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


def review_data(data, draft, *, prioritize=False):
    """Send the cited scalar with its enclosing provenance, once per path."""
    cited = {}
    provenance = PROVENANCE
    if prioritize:
        from .portfolio_report_evidence import CONTEXT_FIELDS
        provenance = tuple(dict.fromkeys((*provenance, *CONTEXT_FIELDS)))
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
                        context.update({key: node[key] for key in provenance if key in node and node[key] is not None})
                        node = node[part]
                    else:
                        node = node[int(part)]
                paths[path] = {"value": field(record["data"], path), "context": context}
    return {k: data[k] for k in ("subjects", "snapshotAt", "quoteUse", "boundary", "financialPeriodPolicy") if k in data} | {
        "draft": draft, "citedSources": cited}


def synthesis_claims(claims, budget, *, preserve_sources=False):
    result = {key: {k: claim[k] for k in ("status", "reviewStatus")} for key, claim in claims.items()}
    used = len(encoded(result).encode())
    remaining = {}
    for key, claim in claims.items():
        if claim["status"] == "unknown" or claim["reviewStatus"] != "approved":
            continue
        evidence = [ref for ref in (claim["evidence"] if preserve_sources else claim["evidence"][:1])
                    if not isinstance(ref["value"], str) or len(ref["value"]) <= (500 if preserve_sources else 240)]
        if preserve_sources and not evidence:
            continue
        detail = {"text": claim["text"], "evidence": evidence[:1]}
        size = len(encoded(detail).encode())
        if used + size <= budget:
            result[key].update(detail)
            used += size
            if preserve_sources:
                remaining[key] = evidence[1:]
    for key, witnesses in remaining.items():
        for witness in witnesses:
            size = len(encoded(witness).encode()) + 1
            if used + size <= budget:
                result[key]["evidence"].append(witness)
                used += size
    return result
