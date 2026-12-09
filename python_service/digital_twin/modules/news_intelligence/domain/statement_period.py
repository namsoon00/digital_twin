"""Point-in-time selection and arithmetic for attributable statement metrics."""

from collections import defaultdict
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re
from zoneinfo import ZoneInfo


POLICY = "statement-period-v2"
AUTHORITY = {"external-aggregate": 0, "official-preliminary": 1, "official-filing": 2}
DIMENSIONS = ("periodStart", "periodEnd", "durationBasis", "scope", "currency", "unit", "accountingStandard")
RATIOS = {"operatingMargin": ("operatingIncome", "revenue"), "netMargin": ("netIncome", "revenue"),
          "cashConversion": ("operatingCashFlow", "netIncome"), "freeCashFlowMargin": ("freeCashFlow", "revenue"),
          "debtToEquity": ("totalDebt", "equity")}
CALCULATION_LABELS = {"operatingMargin": "영업이익률", "netMargin": "순이익률", "cashConversion": "현금 전환율",
                      "freeCashFlowMargin": "잉여현금흐름률", "debtToEquity": "차입금 대비 자기자본 비율"}
RECEIPT = re.compile(r"\d{14}|\d{10}-\d{2}-\d{6}")
SEC_STATEMENT_TAGS = {
    "RevenueFromContractWithCustomerExcludingAssessedTax": ("revenue", "매출액"),
    "OperatingIncomeLoss": ("operatingIncome", "영업이익"),
    "NetIncomeLoss": ("netIncome", "당기순이익"),
    "NetCashProvidedByUsedInOperatingActivities": ("operatingCashFlow", "영업현금흐름"),
    "PaymentsToAcquirePropertyPlantAndEquipment": ("capitalExpenditure", "설비투자"),
    "Assets": ("totalAssets", "자산총계"), "Liabilities": ("totalLiabilities", "부채총계"),
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": ("equity", "자본총계"),
}
DART_STATEMENT_TAGS = {
    "Revenue": ("revenue", "매출액"), "OperatingIncomeLoss": ("operatingIncome", "영업이익"),
    "ProfitLoss": ("netIncome", "당기순이익"),
    "CashFlowsFromUsedInOperatingActivities": ("operatingCashFlow", "영업현금흐름"),
    "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": ("capitalExpenditure", "설비투자"),
    "Assets": ("totalAssets", "자산총계"), "Liabilities": ("totalLiabilities", "부채총계"),
    "Equity": ("equity", "자본총계"),
}


def day(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else None
    except ValueError:
        return None


def timestamp(value, *, date_zone=None):
    if not isinstance(value, str):
        return None
    if date_zone and re.fullmatch(r"\d{8}", value):
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    if date_zone and (parsed := day(value)):
        # Date-only filings become known at the end of the local filing day.
        return datetime.combine(parsed, time.max, ZoneInfo(date_zone)).astimezone(timezone.utc)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except ValueError:
        return None


def numeric(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _source_family(row):
    provider = str(row.get("provider") or "").casefold()
    document = str(row.get("sourceDocumentId") or "")
    if not RECEIPT.fullmatch(document):
        return ""
    if provider in {"opendart", "opendart xbrl"} and len(document) == 14:
        return "dart"
    if provider == "sec edgar" and "-" in document:
        return "sec"
    return ""


def _authority(row, family, document):
    form = str(row.get("form") or document.get("form") or "").upper().removesuffix("/A")
    if family == "dart" and (row.get("reportCode") in {"11011", "11012", "11013", "11014"}
                             or document.get("reportClass") == "periodic-statement"):
        return "official-filing"
    if family == "sec" and form in {"10-K", "10-Q", "20-F", "40-F"}:
        return "official-filing"
    if family and (document.get("reportClass") == "preliminary-results"
                   or (form == "8-K" and "2.02" in [part.strip() for part in str(document.get("items") or "").split(",")])):
        return "official-preliminary"
    return "external-aggregate"


def _verified_original(row, document, family, cutoff, symbol):
    refs = [ref for ref in row.get("sourceReferences", []) if isinstance(ref, dict)
            and ref.get("subjectKey") == symbol and ref.get("revisionId")
            and (fetched := timestamp(ref.get("fetchedAt"))) and fetched <= cutoff]
    if (family == "dart" and row.get("originContract") == POLICY
            and row.get("archiveHash") and row.get("instanceHash") and row.get("contextId")
            and any(ref.get("datasetId") == "opendart.xbrl_facts" and ref.get("revisionPersistence") == "retained"
                    and str(ref.get("providerRevision") or "").endswith(":" + str(row.get("archiveRevision") or "!"))
                    for ref in refs)):
        return True
    # A document URL or excerpt alone cannot verify a metric. A matched
    # original needs a stored document revision and a structured exact fact.
    observed = timestamp(document.get("observedAt"))
    if not (family and document.get("bodyVerified") is True and document.get("sourceRevision")
            and observed and observed <= cutoff):
        return False
    exact = ("sourceMetric", "value", *DIMENSIONS)
    return any(all((fact.get(key) == row.get(key)) or (
                       key == "periodStart" and row["durationBasis"] == "instant" and not fact.get(key)) or (
                       key == "durationBasis" and not fact.get(key) and _sec_basis(
                           str(document.get("form") or ""), row["key"], fact) == row["durationBasis"])
                   for key in exact) and row.get("sourceMetric")
               for fact in document.get("verifiedStatementMetrics", []) if isinstance(fact, dict))


def _period_valid(row):
    start, end = day(row.get("periodStart")), day(row.get("periodEnd"))
    basis = row.get("durationBasis")
    if not end:
        return False
    if basis == "instant":
        return not row.get("periodStart") or start == end
    if not start or start > end:
        return False
    span = (end - start).days + 1
    return {"quarterly": 75 <= span <= 105, "annual": 350 <= span <= 385,
            "year-to-date": 75 <= span <= 385}.get(basis, False)


def _unit_valid(row):
    currency, unit = row.get("currency"), row.get("unit")
    return bool(re.fullmatch(r"[A-Z]{3}", str(currency or ""))
                and unit == (currency + "/share" if row.get("key") == "earningsPerShare" else currency))


def statement_metric(raw, document, *, symbol, cutoff):
    """Project known metadata only; missing time, scope or original stays visible."""
    row = {k: raw[k] for k in ("key", "label", "value", *DIMENSIONS, "provider", "sourceDocumentId", "sourceMetric",
                               "sourceUrl", "publishedAt", "form", "reportCode", "derived") if k in raw}
    row["periodEnd"] = row.get("periodEnd") or raw.get("period") or ""
    row["scope"] = {"CFS": "consolidated", "OFS": "separate"}.get(row.get("scope"), row.get("scope"))
    if row["scope"] not in {"consolidated", "separate"}:
        row["scope"] = ""
    for key in ("periodStart", "durationBasis", "currency", "unit", "accountingStandard"):
        row[key] = str(row.get(key) or "").strip()
    family = _source_family(row)
    # Only an exact original SEC fact can supply the missing consolidation
    # scope. Never use the old "official-filing" value as a scope.
    if family == "sec" and not row["scope"]:
        match = next((fact for fact in document.get("verifiedStatementMetrics", [])
                      if isinstance(fact, dict) and all(fact.get(k) == row.get(k) for k in
                          ("sourceMetric", "value", "periodStart", "periodEnd", "currency", "unit", "accountingStandard"))), {})
        if match.get("scope") == "consolidated":
            row["scope"] = "consolidated"
    zone = "Asia/Seoul" if family == "dart" else "America/New_York" if family == "sec" else None
    publication = document.get("publicTime") or document.get("publishedAt") or row.get("publishedAt")
    published = timestamp(publication, date_zone=zone)
    observed = timestamp(document.get("observedAt"))
    limit = timestamp(cutoff)
    if not limit or (published and published > limit) or (observed and observed > limit):
        return None
    if raw.get("originContract") == POLICY:
        source_times = [t for ref in raw.get("sourceReferences", []) if (t := timestamp(ref.get("fetchedAt")))]
        if source_times and min(source_times) > limit:
            return None
    if day(row["periodEnd"]) and day(row["periodEnd"]) > limit.date():
        return None
    row["sourceClass"] = _authority(row, family, document)
    row["publishedAt"] = published.isoformat() if published else ""
    if row["durationBasis"] == "instant" and not row["periodStart"]:
        row["periodStart"] = row["periodEnd"]
    row["documentRevision"] = raw.get("instanceHash") if raw.get("originContract") == POLICY else document.get("sourceRevision") or ""
    row.update({k: raw[k] for k in ("archiveHash", "instanceHash", "contextId") if raw.get(k)})
    correction = {k: document[k] for k in ("correctsSourceDocumentId", "correctionState") if document.get(k)}
    if str(row.get("form") or "").upper().endswith("/A"):
        correction.setdefault("correctionState", "amendment")
    row.update(correction)
    row["selectionIssues"] = [issue for ok, issue in (
        (numeric(row.get("value")), "invalid-value"), (_period_valid(row), "period-unverified"),
        (bool(row["scope"]), "scope-unverified"), (_unit_valid(row), "unit-unverified"),
        (row["accountingStandard"] in {"K-IFRS", "US-GAAP", "IFRS", "K-GAAP"}, "accounting-standard-unverified"),
        (published is not None and day(row["periodEnd"]) is not None and published.date() >= day(row["periodEnd"]), "publication-unverified"),
        (row["sourceClass"] == "official-filing", "reference-source"),
        (not row.get("derived") and _verified_original({**raw, **row}, document, family, limit, symbol), "original-unverified"),
    ) if not ok]
    row["statementState"] = "unconfirmed" if row["selectionIssues"] else "confirmed"
    if raw.get("originContract") == POLICY:
        row["sourceReferences"] = [{k: ref[k] for k in ("datasetId", "revisionId", "fetchedAt") if k in ref}
                                   for ref in raw.get("sourceReferences", [])]
    identity = [symbol, row.get("key"), *(row.get(k) for k in DIMENSIONS)]
    row["statementMetricId"] = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:24]
    return row


def dart_original_statement_rows(payload, references):
    documents = payload.get("documents") or [payload]
    for document in documents:
        for fact in document.get("statementFacts", []):
            metric = DART_STATEMENT_TAGS.get(fact.get("sourceMetric"))
            if not metric:
                continue
            yield {**fact, "key": metric[0], "label": metric[1], "provider": "OpenDART XBRL",
                   "originContract": POLICY, "publishedAt": document.get("receiptDate") or document["receiptNo"][:8],
                   "sourceDocumentId": document["receiptNo"], "reportCode": document.get("reportCode"),
                   "archiveHash": document.get("archiveHash"), "instanceHash": document.get("instanceHash"),
                   "archiveRevision": payload.get("archiveHash"),
                   "sourceReferences": references, "sourceUrl": document.get("sourceUrl")}


def _sec_basis(form, metric, fact):
    start, end = day(fact.get("periodStart")), day(fact.get("periodEnd"))
    if not end or (fact.get("periodStart") and not start):
        return ""
    balance = metric in {"totalAssets", "totalLiabilities", "equity"}
    if not start:
        return "instant" if balance else ""
    if balance:
        return ""
    span = (end - start).days + 1
    if form in {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}:
        return "annual" if 350 <= span <= 385 else ""
    if form in {"10-Q", "10-Q/A"} and 75 <= span <= 300:
        return "year-to-date" if span > 105 or metric in {"operatingCashFlow", "capitalExpenditure"} else "quarterly"
    return ""


def original_statement_rows(documents):
    """Build report metrics from exact original tags, including amendments."""
    for document in documents:
        if document.get("kind") != "SEC 공시" or document.get("bodyVerified") is not True:
            continue
        form = str(document.get("form") or "")
        for fact in document.get("verifiedStatementMetrics", []):
            metric = SEC_STATEMENT_TAGS.get(fact.get("sourceMetric"))
            basis = _sec_basis(form, metric[0], fact) if metric else ""
            if not basis:
                continue
            yield {**fact, "key": metric[0], "label": metric[1], "provider": "SEC EDGAR", "form": form,
                   "durationBasis": basis, "sourceDocumentId": document["documentId"], "sourceUrl": document.get("url")}


def _correction_document(document, cutoff):
    family = "dart" if document.get("kind") == "공시" else "sec" if document.get("kind") == "SEC 공시" else ""
    document_id = str(document.get("documentId") or "")
    if not family or not RECEIPT.fullmatch(document_id):
        return None
    zone = "Asia/Seoul" if family == "dart" else "America/New_York"
    published = timestamp(document.get("publicTime") or document.get("publishedAt"), date_zone=zone)
    observed = timestamp(document.get("observedAt"))
    status = document.get("correctionState")
    target = str(document.get("correctsSourceDocumentId") or "")
    if (status not in {"amendment", "correction"} and not target) or (published and published > cutoff) or (observed and observed > cutoff):
        return None
    if (target and target != document_id and RECEIPT.fullmatch(target) and len(target) == len(document_id)
            and published and observed and document.get("bodyVerified") is True and document.get("sourceRevision")):
        return document_id, target, published, True, document.get("reportDate")
    return document_id, target, published, False, document.get("reportDate")


def select_statements(rows, documents, cutoff):
    """Resolve authority and supersession before any prompt or count limit."""
    limit = timestamp(cutoff)
    if not limit:
        return []
    known_corrections = [item for doc in documents if (item := _correction_document(doc, limit))]
    replaces = defaultdict(set)
    latest_clocks = {row["sourceDocumentId"]: timestamp(row["publishedAt"]) for row in rows
                     if row.get("sourceDocumentId") and timestamp(row["publishedAt"])}
    known_corrections = [(document, target, published,
                         verified and (target not in latest_clocks or latest_clocks[target] < published), period)
                         for document, target, published, verified, period in known_corrections]
    for document, target, _, verified, _ in known_corrections:
        if verified:
            replaces[target].add(document)
    invalid_edges = {target for target, replacements in replaces.items() if len(replacements) != 1}
    for target in replaces:
        visited = {target}
        cursor = target
        while len(replaces.get(cursor, ())) == 1:
            cursor = next(iter(replaces[cursor]))
            if cursor in visited:
                invalid_edges.update(visited)
                break
            visited.add(cursor)
    periods = defaultdict(list)
    official_slots = defaultdict(list)
    for row in rows:
        periods[row["statementMetricId"]].append(row)
        if row["sourceClass"] == "official-filing":
            official_slots[row["key"], row["periodEnd"], row["durationBasis"]].append(row)
    resolved = []
    for candidates in periods.values():
        rank = max(AUTHORITY[row["sourceClass"]] for row in candidates)
        peers = [row for row in candidates if AUTHORITY[row["sourceClass"]] == rank]
        active = [row for row in peers if row.get("sourceDocumentId") not in replaces]
        selected = max(active or peers, key=lambda row: (row["statementState"] == "confirmed", row["publishedAt"],
                       str(row.get("sourceDocumentId") or ""), str(row.get("documentRevision") or "")))
        issues = list(selected["selectionIssues"])
        if not active or any(row.get("sourceDocumentId") in invalid_edges for row in peers):
            issues.append("replacement-not-confirmed")
        if rank and len({row.get("value") for row in active if numeric(row.get("value"))}) > 1:
            issues.append("conflicting-statements")
        slot = official_slots[selected["key"], selected["periodEnd"], selected["durationBasis"]]
        if rank == 2 and any(other["statementMetricId"] != selected["statementMetricId"]
                and other.get("sourceDocumentId") not in replaces and numeric(other.get("value"))
                and other["value"] != selected["value"] and any(not other[k] or not selected[k] for k in DIMENSIONS)
                and all(not other[k] or not selected[k] or other[k] == selected[k] for k in DIMENSIONS) for other in slot):
            issues.append("conflicting-incomplete-statement")
        selected_id = selected.get("sourceDocumentId")
        if any(not verified and (selected_id in {doc, target} or (
                not target and selected_id and len(doc) == len(selected_id)
                and (not period or period == selected.get("periodEnd"))
                and (published is None or not timestamp(selected["publishedAt"])
                     or published >= timestamp(selected["publishedAt"]))))
                for doc, target, published, verified, period in known_corrections):
            issues.append("correction-lineage-unverified")
        if selected.get("correctionState") and not any(
                verified and doc == selected_id for doc, _, _, verified, _ in known_corrections):
            issues.append("correction-lineage-unverified")
        resolved.append({**selected, "selectionIssues": issues, "statementState": "unconfirmed" if issues else "confirmed"})
    return resolved


def calculation(kind, left, right):
    """Compute only allowlisted operations over exact compatible operands."""
    if any(not isinstance(row, dict) or row.get("statementState") != "confirmed" or row.get("selectionIssues")
           or row.get("sourceClass") != "official-filing" or not row.get("statementMetricId")
           or not row.get("documentRevision") or not row.get("sourceDocumentId") or not timestamp(row.get("publishedAt"))
           or not _period_valid(row) or not _unit_valid(row)
           or not numeric(row.get("value")) for row in (left, right)):
        return None
    comparison = ("durationBasis", "scope", "currency", "unit", "accountingStandard", "provider")
    if any(left.get(key) != right.get(key) for key in comparison) or right["value"] <= 0:
        return None
    if kind == "yearOverYear":
        if left["key"] != right["key"] or left.get("sourceMetric") != right.get("sourceMetric"):
            return None
        fields = ["periodEnd"] if left["durationBasis"] == "instant" else ["periodEnd", "periodStart"]
        if any(not 350 <= (day(left[key]) - day(right[key])).days <= 385 for key in fields):
            return None
        if len(fields) == 2 and abs((day(left["periodEnd"]) - day(left["periodStart"])).days
                                   - (day(right["periodEnd"]) - day(right["periodStart"])).days) > 8:
            return None
    elif (RATIOS.get(kind) != (left["key"], right["key"])
          or not left.get("sourceDocumentId") or left["sourceDocumentId"] != right.get("sourceDocumentId")
          or any(left.get(key) != right.get(key) for key in DIMENSIONS)):
        return None
    try:
        a, b = Decimal(str(left["value"])), Decimal(str(right["value"]))
        value = float(round((a - b if kind == "yearOverYear" else a) / b * 100, 4))
    except (InvalidOperation, OverflowError):
        return None
    if not numeric(value):
        return None
    return {"operation": kind, "value": value, "unit": "%", "operands": [left, right]}


def statement_numeric_eligible(row, cutoff):
    published, limit = timestamp(row.get("publishedAt")), timestamp(cutoff)
    return bool(row.get("statementState") == "confirmed" and not row.get("selectionIssues")
                and row.get("statementMetricId") and row.get("sourceClass") == "official-filing"
                and row.get("documentRevision") and _source_family(row) and published and limit and published <= limit
                and row.get("scope") in {"consolidated", "separate"}
                and row.get("accountingStandard") in {"K-IFRS", "US-GAAP", "IFRS", "K-GAAP"}
                and _period_valid(row) and _unit_valid(row) and numeric(row.get("value")))
