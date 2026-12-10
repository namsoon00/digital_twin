"""Bounded source allocation and independent review for wide report batches."""
from collections import Counter, defaultdict

from digital_twin.modules.news_intelligence.contracts import (
    STATEMENT_PERIOD_POLICY, STATEMENT_RATIOS, STATEMENT_CALCULATION_LABELS,
    original_statement_rows, select_statements, statement_calculation, statement_metric,
)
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


def _statement_display(row):
    duration = {"quarterly": "단일 분기", "year-to-date": "누적", "annual": "연간", "instant": "기말 잔액"}
    scope = {"consolidated": "연결", "separate": "별도"}
    authority = {"official-filing": "공식 공시", "official-preliminary": "공식 잠정실적",
                 "external-aggregate": "외부 집계"}
    period = row["periodEnd"] or "종료일 미확인"
    if row["durationBasis"] != "instant":
        period = (row["periodStart"] or "시작일 미확인") + " ~ " + period
    return " · ".join((period, duration.get(row["durationBasis"], "기간 기준 미확인"),
                       scope.get(row["scope"], "연결 범위 미확인"), row["currency"] or "통화 미확인",
                       "단위 " + (row["unit"] or "미확인"), authority[row["sourceClass"]],
                       row["accountingStandard"] or "회계 기준 미확인",
                       "원문 확인" if row["statementState"] == "confirmed" else "확정 근거 미확인"))


def statement_excerpt(company, symbol, cutoff):
    evidence = company.get("evidence") or {}
    documents = evidence.get("statementDocuments") or evidence.get("documents") or []
    by_document = {doc["documentId"]: doc for doc in documents if doc.get("documentId")}
    entries = evidence.get("statementCandidates") or [
        entry for group in ("annualFinancials", "recentFinancials") for entry in evidence.get(group, [])]
    candidates = [row for entry in entries for row in entry.get("metrics", [])]
    candidates.extend(evidence.get("statementOriginals", []))
    candidates.extend(original_statement_rows(documents))
    metrics = [metric for row in candidates
               if (metric := statement_metric(row, by_document.get(row.get("sourceDocumentId"), {}),
                                              symbol=symbol, cutoff=cutoff)) is not None]
    selected = select_statements(metrics, documents, cutoff)
    by_series = {}
    incomplete = defaultdict(list)
    for metric in selected:
        # Keep incompatible bases separately while ranking authority ahead of date.
        key = tuple(metric.get(k) for k in ("key", "durationBasis", "scope", "currency", "unit", "accountingStandard"))
        by_series.setdefault(key, []).append(metric)
        if metric["sourceClass"] == "official-filing" and any(not value for value in key):
            incomplete[metric["key"]].append(metric)
    result, calculations = [], []
    ranks = {"official-filing": 2, "official-preliminary": 1, "external-aggregate": 0}
    protection = {}
    for row in selected:
        key = row["key"]
        protection[key] = max(protection.get(key, 0), ranks[row["sourceClass"]])
    for series in by_series.values():
        current = max(series, key=lambda row: (ranks[row["sourceClass"]], row["periodEnd"]))
        if ranks[current["sourceClass"]] < protection[current["key"]]:
            continue
        if any(other["periodEnd"] > current["periodEnd"] and all(
                not other[k] or not current[k] or other[k] == current[k]
                for k in ("durationBasis", "scope", "currency", "unit", "accountingStandard"))
                for other in incomplete[current["key"]]):
            continue  # Do not present an older value as current through a missing dimension.
        result.append({**current, "statementDisplay": _statement_display(current)})
        for previous in sorted(series, key=lambda row: row["periodEnd"], reverse=True):
            if computed := statement_calculation("yearOverYear", current, previous):
                calculations.append({**computed, "label": (current.get("label") or current["key"]) + " 전년 동기 증감률",
                                     "statementDisplay": _statement_display(current) + " ↔ " + _statement_display(previous)})
                break
    for operation, (numerator, denominator) in STATEMENT_RATIOS.items():
        for left in result:
            if left["key"] != numerator:
                continue
            for right in result:
                if right["key"] == denominator and (computed := statement_calculation(operation, left, right)):
                    calculations.append({**computed, "label": STATEMENT_CALCULATION_LABELS[operation],
                                         "statementDisplay": _statement_display(left)})
    priority = ("operatingIncome", "revenue", "operatingCashFlow", "netIncome", "freeCashFlow")
    result.sort(key=lambda row: (row["periodEnd"], row.get("sourceDocumentId", "")), reverse=True)
    result.sort(key=lambda row: (-ranks[row["sourceClass"]], row["statementState"] != "confirmed",
                                 priority.index(row["key"]) if row["key"] in priority else len(priority)))
    status = "confirmed" if any(row["statementState"] == "confirmed" for row in result) else "unconfirmed"
    return {"financialPeriodPolicy": STATEMENT_PERIOD_POLICY, "statementState": status,
            "metrics": result, "calculations": calculations}


def _bounded_statements(record, remaining):
    if not record:
        return None
    data = record["data"]
    kept = {"financialPeriodPolicy": STATEMENT_PERIOD_POLICY, "metrics": [], "calculations": []}
    kept["omittedExcerptMetrics"] = len(data["metrics"])
    kept["omittedCalculations"] = len(data["calculations"])
    # Reserve a complete calculation when it fits alongside the first metric.
    # Additional results keep the original priority order.
    first_calc = data["calculations"][:1]
    if first_calc and len(encoded({**record, "data": {**kept, "metrics": data["metrics"][:1],
                       "calculations": first_calc}}).encode()) + 100 <= remaining:
        kept["calculations"] = first_calc
        kept["omittedCalculations"] -= 1
    for key, count in (("metrics", "omittedExcerptMetrics"), ("calculations", "omittedCalculations")):
        for row in data[key][len(kept[key]):]:
            # Preserve the whole selected row and both calculation operands.
            # Once exhausted, never fill the space from lower-ranked history.
            trial = {**kept, key: [*kept[key], row], count: kept[count] - 1}
            if len(encoded({**record, "data": trial}).encode()) + 100 > remaining:
                break
            kept = trial
    result = {**record, "data": kept}
    return result if len(encoded(result).encode()) + 100 <= remaining else None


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


def select(records, subjects, *, prioritize=False, focus=None, financial_policy=""):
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
    if financial_policy == STATEMENT_PERIOD_POLICY:
        legacy = {"company-report:recentFinancials", "company-report:annualFinancials", "graph:company-financial-state"}
        core = (("position",), ("reviewed-research",), ("graph:stock", "graph:crypto-asset", "graph:quote"),
                ("graph:macro-print",))
        reserved = legacy | {kind for group in core for kind in group}
        groups = (*core, ("company-report:statements",),
                  *(tuple(kind for kind in group if kind not in reserved) for group in groups))
    for symbol, candidates in by_subject.items():
        candidates.sort(key=lambda r: r["asOf"] or "", reverse=True)
        if focus and symbol == focus.get("symbol"):
            candidates.sort(key=lambda r: not (r["kind"] == "reviewed-research" and r["originalId"] == focus["caseId"]))
        remaining = SUBJECT_BYTES
        for group in groups:
            group_candidates = candidates
            if group == ("company-report:statements",):
                report = _bounded_statements(next((r for r in candidates if r["kind"] in group), None), remaining)
                group_candidates = [report] if report else []
            if prioritize and group == ("company-report:recentFinancials",):
                recent = recent_financial_record(candidates, remaining)
                group_candidates = [recent] if recent else []
            for record in group_candidates:
                if record["kind"] not in group or (prioritize and record["kind"] != "company-report:statements" and not citation_fields(record)):
                    continue
                identity = shared_market(record)
                if identity in common:
                    chosen[common[identity]]["publicMarketFor"].append(symbol)
                    counts[symbol] += 1
                    break
                size = len(encoded(record).encode()) + 100
                if size > remaining:
                    continue
                if prioritize and record["kind"] == "reviewed-research":
                    tracked = (financial_policy == STATEMENT_PERIOD_POLICY and focus
                               and symbol == focus.get("symbol") and record["originalId"] == focus["caseId"])
                    if size > (4200 if tracked else 3000):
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
        from .portfolio_report_evidence import CONTEXT_FIELDS, STATEMENT_CONTEXT
        provenance = tuple(dict.fromkeys((*provenance, *CONTEXT_FIELDS,
            *(STATEMENT_CONTEXT if data.get("financialPeriodPolicy") == STATEMENT_PERIOD_POLICY else ()))))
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
    return {k: data[k] for k in ("subjects", "snapshotAt", "quoteUse", "boundary", "financialPeriodPolicy", "statementAvailability") if k in data} | {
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
