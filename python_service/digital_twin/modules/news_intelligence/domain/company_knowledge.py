"""Canonical company facts for the ontology KnowledgeWorld.

Provider payloads remain durable in the external-signal MySQL cache.  This
module extracts a bounded, source-aware company view for the live ABox.  It
may calculate accounting ratios from reported facts, but it never classifies
an investment as attractive or risky; that remains a TypeDB RuleBox concern.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from digital_twin.shared_kernel.json_memo import json_memoized
from digital_twin.modules.portfolio.contracts import normalize_dividend_yield
from digital_twin.modules.news_intelligence.domain.financial_reporting import (
    FINANCIAL_PERIOD_SELECTION_VERSION, FINANCIAL_REPORTING_VERSION, GROWTH_FIELDS, current_financial_state,
    dart_reporting_date, financial_comparison, financial_period_sort_key,
    reporting_period_end, compact_financial_evidence, bind_financial_report_contract,
    financial_report_contract_assessment,
)


COMPANY_KNOWLEDGE_VERSION = "company-knowledge-v1"
COMPANY_KNOWLEDGE_CACHE_VERSION = "company-knowledge-cache-v6-source-series"
COMPANY_VALUATION_CONTEXT_VERSION = "company-valuation-context-v1"

# Operational revision precision only. These values suppress a new company
# projection for an insignificant provider rounding change; TypeDB RuleBox
# still owns every investment threshold and receives the unrounded facts.
VALUATION_MATERIAL_REVISION_DIGITS = {
    "peRatio": 1,
    "forwardPE": 1,
    "pbr": 1,
    "pegRatio": 1,
    "bookValue": 2,
    "trailingEPS": 2,
    "returnOnEquity": 3,
    "returnOnAssets": 3,
    "returnOnEquityPct": 1,
    "returnOnAssetsPct": 1,
    "enterpriseToEbitda": 1,
    "dividendYield": 3,
    "dividendYieldPct": 1,
    "beta": 2,
}

# These multiples are recomputed from the current market price by upstream
# vendors. MarketWorld already schedules a reasoning turn when that price move
# is material, and the turn reads the latest values below. Keeping them in the
# company-fact routing fingerprint would create a second TypeDB turn for the
# same quote tick. The values remain in CompanyKnowledge and factRevision.
MARKET_DERIVED_VALUATION_FIELDS = {
    "peRatio",
    "forwardPE",
    "pbr",
    "pegRatio",
    "enterpriseToEbitda",
    "dividendYield",
    "dividendYieldPct",
}

COMPANY_VALUATION_RULE_ID_FRAGMENTS = (
    "quality_valuation",
    "valuation_stretch",
    "value_trap",
    "unsupported_rerating",
    "forward_expectation",
)

PROVIDER_PRIORITY = {
    "opendart": 100,
    "sec edgar": 100,
    "금융위원회": 100,
    "공공데이터포털": 100,
    "kis open api": 90,
    "alpha vantage": 70,
    "yfinance": 60,
}

STATEMENT_ALIASES = {
    "revenue": ("total revenue", "operating revenue", "revenue"),
    "grossProfit": ("gross profit",),
    "operatingIncome": ("operating income", "operating profit"),
    "pretaxIncome": ("pretax income", "income before tax"),
    "taxProvision": ("tax provision", "income tax expense"),
    "interestExpense": ("interest expense non operating", "interest expense"),
    "netIncome": ("net income common stockholders", "net income", "net income loss"),
    "netIncomeCommon": ("net income common stockholders",),
    "basicEPS": ("basic eps", "basic earnings per share"),
    "dilutedEPS": ("diluted eps", "diluted earnings per share"),
    "weightedAverageSharesBasic": ("basic average shares", "weighted average shares basic"),
    "weightedAverageSharesDiluted": ("diluted average shares", "weighted average shares diluted"),
    "totalAssets": ("total assets", "assets"),
    "totalLiabilities": ("total liabilities net minority interest", "total liabilities", "liabilities"),
    "equity": ("stockholders equity", "total equity gross minority interest", "stockholders' equity", "equity"),
    "cash": ("cash cash equivalents and short term investments", "cash and cash equivalents", "cash"),
    "totalDebt": ("total debt",),
    "operatingCashFlow": ("operating cash flow", "cash flow from continuing operating activities"),
    "capitalExpenditure": ("capital expenditure", "capital expenditures"),
    "depreciationAmortization": (
        "depreciation and amortization",
        "depreciation amortization depletion",
        "reconciled depreciation",
    ),
    "changeInWorkingCapital": ("change in working capital",),
    "stockBasedCompensation": ("stock based compensation",),
    "freeCashFlow": ("free cash flow",),
    "sharesOutstanding": ("ordinary shares number",),
    "issuedShares": ("share issued", "shares issued"),
    "treasuryShares": ("treasury shares number",),
}

DART_ACCOUNT_ALIASES = {
    "revenue": ("매출액", "영업수익", "수익(매출액)"),
    "grossProfit": ("매출총이익",),
    "operatingIncome": ("영업이익", "영업이익(손실)"),
    "pretaxIncome": ("법인세차감전순이익", "법인세비용차감전순이익", "세전이익"),
    "taxProvision": ("법인세비용", "법인세비용(수익)"),
    "interestExpense": ("이자비용",),
    "netIncome": ("당기순이익", "당기순이익(손실)"),
    "totalAssets": ("자산총계",),
    "totalLiabilities": ("부채총계",),
    "equity": ("자본총계",),
    "cash": ("현금및현금성자산",),
    "operatingCashFlow": ("영업활동으로인한현금흐름", "영업활동 현금흐름"),
    "capitalExpenditure": ("유형자산의취득", "유형자산 취득"),
    "depreciationAmortization": ("감가상각비", "감가상각비및무형자산상각비"),
    "stockBasedCompensation": ("주식기준보상비용", "주식보상비용"),
    "weightedAverageSharesDiluted": ("희석가중평균유통보통주식수", "희석가중평균주식수"),
}

OPEN_DART_XBRL_METRIC_TAGS = {
    "operatingCashFlow": ("CashFlowsFromUsedInOperatingActivities",),
    "capitalExpenditure": ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",),
    "interestExpense": (
        "InterestExpenseFinanceExpense",
        "AdjustmentsForInterestExpense",
        "InterestExpense",
    ),
    "stockBasedCompensation": (
        "ExpenseFromSharebasedPaymentTransactionsWithEmployees",
        "ExpenseFromSharebasedPaymentTransactionsInWhichGoodsOrServicesReceivedDidNotQualifyForRecognitionAsAssets",
        "AdjustmentsForShareBasedPayment",
        "AdjustmentsForSharebasedPayments",
    ),
    "weightedAverageSharesDiluted": (
        "AdjustedWeightedAverageShares",
        "WeightedAverageNumberOfSharesOutstandingDiluted",
    ),
}
OPEN_DART_XBRL_DA_TAGS = {
    "depreciation": (
        "AdjustmentsForDepreciationExpense",
        "DepreciationPropertyPlantAndEquipment",
    ),
    "amortization": (
        "AdjustmentsForAmortisationExpense",
        "AdjustmentsForAmortizationExpense",
        "AmortisationIntangibleAssetsOtherThanGoodwill",
    ),
    "aggregate": (
        "DepreciationAndAmortisationExpense",
        "DepreciationAndAmortizationExpense",
    ),
}
OPEN_DART_XBRL_WORKING_CAPITAL_TAGS = {
    "receivables": (
        "AdjustmentsForDecreaseIncreaseInTradeAccountReceivable",
        "AdjustmentsForDecreaseIncreaseInTradeAndOtherReceivables",
    ),
    "inventory": (
        "AdjustmentsForDecreaseIncreaseInInventories",
        "AdjustmentsForDecreaseIncreaseInInventory",
    ),
    "otherReceivables": (
        "AdjustmentsForDecreaseIncreaseInMiscellaneousReceivables",
        "AdjustmentsForDecreaseIncreaseInOtherReceivables",
    ),
    "otherAssets": (
        "AdjustmentsForDecreaseIncreaseInOtherAssets",
        "AdjustmentsForDecreaseIncreaseInOtherOperatingAssets",
    ),
    "payables": (
        "AdjustmentsForIncreaseDecreaseInTradeAccountPayable",
        "AdjustmentsForIncreaseDecreaseInTradeAndOtherPayables",
    ),
    "otherPayables": (
        "AdjustmentsForIncreaseDecreaseInOtherPayablesOfCashFlowsFromUsedInOperatingActivitiesLineItemsOfCashFlowsFromUsedInOperatingActivitiesTableOfItems",
        "AdjustmentsForIncreaseDecreaseInOtherPayables",
    ),
    "otherLiabilities": (
        "AdjustmentsForIncreaseDecreaseInOtherLiabilities",
        "AdjustmentsForIncreaseDecreaseInOtherOperatingLiabilities",
    ),
    "additionalOtherPayables": (
        "AdjustmentsForIncreasedecreaseInOtherPayables",
    ),
}


def _clean(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def _key(value: object) -> str:
    return re.sub(r"[^a-z0-9가-힣]+", "", _clean(value).lower())


def optional_number(value: object) -> Optional[float]:
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.replace(",", "").strip()
        if value in {"", "-", "--", "N/A", "nan", "None"}:
            return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in {float("inf"), float("-inf")}:
        return None
    return result


def _nonempty(value: object) -> bool:
    return value not in (None, "", [], {}) and not (isinstance(value, float) and value != value)


def provider_priority(value: object) -> int:
    text = _clean(value).lower()
    return next((score for name, score in PROVIDER_PRIORITY.items() if name in text), 0)


def merge_company_overview_rows(*rows: Mapping[str, object]) -> Dict[str, object]:
    """Merge fields independently so an empty provider row cannot mask data.

    The highest-priority non-empty provider owns a conflicting field.  This is
    especially important for Korean PER/PBR/EPS/BPS where the broker snapshot
    is more current than a partially populated global profile.
    """

    result: Dict[str, object] = {}
    owners: Dict[str, Tuple[int, str]] = {}
    providers: List[str] = []
    for source in rows:
        if not isinstance(source, Mapping):
            continue
        provider = _clean(source.get("provider") or source.get("source"))
        if provider and provider not in providers:
            providers.append(provider)
        priority = provider_priority(provider)
        for field, value in source.items():
            if field in {"fieldSources", "sourceProviders"} or not _nonempty(value):
                continue
            current_priority = owners.get(str(field), (-1, ""))[0]
            if field not in result or priority >= current_priority:
                result[str(field)] = value
                owners[str(field)] = (priority, provider)
    if providers:
        result["sourceProviders"] = providers
    result["fieldSources"] = {
        field: provider
        for field, (_priority, provider) in owners.items()
        if provider and field not in {"provider", "source"}
    }
    return result


def _period_sort_key(value: object) -> Tuple[int, str]:
    return financial_period_sort_key(value)


def latest_source_as_of(values: Iterable[object]) -> str:
    """Return the newest provider timestamp across date-only and ISO values."""

    candidates = [_clean(value) for value in values if _clean(value)]
    if not candidates:
        return ""

    def rank(value: str) -> Tuple[float, str]:
        try:
            if re.fullmatch(r"\d{8}", value):
                parsed = datetime.strptime(value, "%Y%m%d").replace(tzinfo=timezone.utc)
            else:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
            return (parsed.timestamp(), value)
        except (TypeError, ValueError, OverflowError):
            return (0.0, value)

    return max(candidates, key=rank)


def _statement_metric_rows(rows: object) -> Dict[str, Mapping[str, object]]:
    result: Dict[str, Mapping[str, object]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        metric = _key(row.get("metric"))
        values = row.get("values") if isinstance(row.get("values"), Mapping) else {}
        if metric and values:
            result[metric] = values
    return result


def _metric_values(metrics: Mapping[str, Mapping[str, object]], aliases: Sequence[str]) -> Mapping[str, object]:
    alias_keys = [_key(alias) for alias in aliases]
    for alias in alias_keys:
        if alias in metrics:
            return metrics[alias]
    for metric, values in metrics.items():
        if any(alias and alias in metric for alias in alias_keys):
            return values
    return {}


def statement_periods(rows_by_statement: Mapping[str, object], *, frequency: str = "annual", currency: str = "") -> List[Dict[str, object]]:
    metric_sets = {
        statement: _statement_metric_rows(rows_by_statement.get(statement))
        for statement in ("incomeStatement", "balanceSheet", "cashFlow")
    }
    values_by_field: Dict[str, Mapping[str, object]] = {}
    metric_names = {}
    for field, aliases in STATEMENT_ALIASES.items():
        statements = ("incomeStatement",) if field in {
            "revenue", "grossProfit", "operatingIncome", "netIncome", "netIncomeCommon",
            "pretaxIncome", "taxProvision", "interestExpense",
            "basicEPS", "dilutedEPS", "weightedAverageSharesBasic", "weightedAverageSharesDiluted",
        } else (
            ("cashFlow",) if field in {
                "operatingCashFlow", "capitalExpenditure", "freeCashFlow",
                "depreciationAmortization", "changeInWorkingCapital", "stockBasedCompensation",
            } else ("balanceSheet",)
        )
        for statement in statements:
            metrics = metric_sets.get(statement, {})
            values = (next((metrics[_key(alias)] for alias in aliases if _key(alias) in metrics), {})
                      if field in {"sharesOutstanding", "issuedShares", "treasuryShares"}
                      else _metric_values(metrics, aliases))
            if values:
                values_by_field[field] = values
                metric_names[field] = next((name for name, data in metric_sets[statement].items() if data is values), "")
                break
    periods = sorted(
        {str(period) for values in values_by_field.values() for period in values},
        key=_period_sort_key,
        reverse=True,
    )[:4]
    result = []
    for period in periods:
        facts = {
            field: optional_number(values.get(period))
            for field, values in values_by_field.items()
        }
        facts = {field: value for field, value in facts.items() if value is not None}
        if facts and reporting_period_end(period):
            period_metric_names = dict(metric_names)
            sources = {field: {
                "provider": "yfinance", "metric": period_metric_names.get(field, field),
                "period": period, "currency": currency if field not in {
                    "sharesOutstanding", "issuedShares", "treasuryShares",
                    "weightedAverageSharesBasic", "weightedAverageSharesDiluted",
                } else "shares",
                "scope": "provider-reported", "official": False,
                "durationBasis": (frequency if field in {
                    "revenue", "grossProfit", "operatingIncome", "netIncome", "netIncomeCommon",
                    "pretaxIncome", "taxProvision", "interestExpense",
                    "basicEPS", "dilutedEPS", "weightedAverageSharesBasic", "weightedAverageSharesDiluted",
                    "operatingCashFlow", "capitalExpenditure", "freeCashFlow",
                    "depreciationAmortization", "changeInWorkingCapital", "stockBasedCompensation",
                } else "instant"),
                **({"shareCountBasis": "issued" if period_metric_names.get(field) == "shareissued" else "ordinary-outstanding"} if field == "sharesOutstanding" else {}),
                **({"shareCountBasis": "weighted-average-basic"} if field == "weightedAverageSharesBasic" else {}),
                **({"shareCountBasis": "weighted-average-diluted"} if field == "weightedAverageSharesDiluted" else {}),
                **({"perShareBasis": "basic"} if field == "basicEPS" else {}),
                **({"perShareBasis": "diluted"} if field == "dilutedEPS" else {}),
                **({"attributionScope": "common-stockholders"} if field == "netIncomeCommon" else {}),
            } for field in facts}
            result.append({"period": period, "periodEnd": reporting_period_end(period).isoformat(),
                           "provider": "yfinance", "frequency": frequency,
                           "comparisonBasis": "quarter-over-quarter" if frequency == "quarterly" else "year-over-year",
                           "financialReportingVersion": FINANCIAL_REPORTING_VERSION,
                           "metricProvenance": sources, **facts})
    return result


def dart_statement_periods(rows: object, basis: Mapping[str, object] = None) -> List[Dict[str, object]]:
    grouped: Dict[str, Dict[str, object]] = {}
    basis = dict(basis or {})
    account_ids = {
        "ifrs-full_Revenue": "revenue", "ifrs-full_GrossProfit": "grossProfit",
        "dart_OperatingIncomeLoss": "operatingIncome", "ifrs-full_ProfitLoss": "netIncome",
        "ifrs-full_ProfitLossBeforeTax": "pretaxIncome",
        "ifrs-full_IncomeTaxExpenseContinuingOperations": "taxProvision",
        "ifrs-full_InterestExpense": "interestExpense", "dart_InterestExpense": "interestExpense",
        "ifrs-full_Assets": "totalAssets", "ifrs-full_Liabilities": "totalLiabilities",
        "ifrs-full_Equity": "equity", "ifrs-full_CashAndCashEquivalents": "cash",
        "ifrs-full_CashFlowsFromUsedInOperatingActivities": "operatingCashFlow",
        "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": "capitalExpenditure",
        "ifrs-full_DepreciationAndAmortisationExpense": "depreciationAmortization",
        "ifrs-full_SharebasedPaymentTransactionExpense": "stockBasedCompensation",
        "ifrs-full_WeightedAverageNumberOfSharesOutstandingDiluted": "weightedAverageSharesDiluted",
        "ifrs-full_CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings": "debtCurrentAggregate",
        "ifrs-full_CurrentLoansReceivedAndCurrentPortionOfNoncurrentLoansReceived": "debtCurrentAggregate",
        "ifrs-full_ShorttermBorrowings": "debtCurrentShortTerm",
        "dart_ShortTermBorrowings": "debtCurrentShortTerm",
        "ifrs-full_CurrentPortionOfLongtermBorrowings": "debtCurrentPortion",
        "dart_CurrentPortionOfBonds": "debtCurrentBonds",
        "ifrs-full_CurrentPortionOfNoncurrentBondsIssued": "debtCurrentBonds",
        "ifrs-full_LongtermBorrowings": "debtNoncurrentBorrowings",
        "dart_LongTermBorrowingsGross": "debtNoncurrentBorrowings",
        "ifrs-full_NoncurrentPortionOfNoncurrentLoansReceived": "debtNoncurrentBorrowings",
        "ifrs-full_NoncurrentPortionOfNoncurrentBondsIssued": "debtNoncurrentBonds",
        "ifrs-full_CurrentLeaseLiabilities": "debtCurrentLease",
        "ifrs-full_NoncurrentLeaseLiabilities": "debtNoncurrentLease",
    }
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        if row.get("sj_div") == "SCE" or row.get("account_detail") not in (None, "", "-"):
            continue
        account = _key(row.get("account_nm") or row.get("accountName"))
        if not account:
            continue
        field = account_ids.get(row.get("account_id"))
        if not field:
            field = next((
                candidate for candidate, aliases in DART_ACCOUNT_ALIASES.items()
                if account in {_key(alias) for alias in aliases}
            ), "")
        if not field:
            continue
        code = _clean(row.get("reprt_code") or basis.get("reportCode"))
        year = row.get("bsns_year") or basis.get("businessYear")
        balance = row.get("sj_div") == "BS" or field in {
            "totalAssets", "totalLiabilities", "equity", "cash", "totalDebt",
            "debtCurrentAggregate", "debtCurrentShortTerm", "debtCurrentPortion", "debtCurrentBonds",
            "debtNoncurrentBorrowings", "debtNoncurrentBonds", "debtCurrentLease", "debtNoncurrentLease",
        }
        interim = code not in {"", "11011"}
        income = row.get("sj_div") in {"IS", "CIS"}
        # The full-statement API has no *_dt fields. IS/CIS interim
        # amounts are three-month values; CF amounts are cumulative.
        periods = [("thstrm_dt", "thstrm_amount", 0), ("frmtrm_dt", "frmtrm_q_amount" if interim and income else "frmtrm_amount", 1)]
        if not interim:
            periods.append(("bfefrmtrm_dt", "bfefrmtrm_amount", 2))
        for period_field, amount_field, prior in periods:
            if interim and row.get("sj_div") == "CF" and prior:
                if optional_number(row.get("frmtrm_add_amount")) is not None:
                    amount_field = "frmtrm_add_amount"
                elif (optional_number(row.get("frmtrm_q_amount")) is not None
                      and any(label in _clean(row.get("frmtrm_q_nm")) for label in ("분기", "반기"))):
                    amount_field = "frmtrm_q_amount"
                elif not any(label in _clean(row.get("frmtrm_nm")) for label in ("분기", "반기")):
                    # A prior full-year cash-flow total is not prior YTD.
                    continue
            period = _clean(row.get(period_field)) or dart_reporting_date(year, code, prior=prior, balance=balance)
            value = optional_number(row.get(amount_field))
            if period and value is not None:
                parsed = reporting_period_end(period)
                if not parsed:
                    continue
                period_key = parsed.isoformat()
                frequency = "interim" if interim else "annual"
                group_key = period_key + "|" + frequency
                target = grouped.setdefault(group_key, {"period": period_key, "periodEnd": period_key, "provider": "OpenDART",
                    "officialSource": True, "frequency": frequency,
                    "comparisonBasis": "year-over-year", "financialReportingVersion": FINANCIAL_REPORTING_VERSION,
                    "metricProvenance": {}})
                target[field] = value
                receipt = _clean(row.get("rcept_no"))
                target["metricProvenance"][field] = {
                    "provider": "OpenDART", "official": True, "period": period_key,
                    "currency": row.get("currency") or "", "scope": basis.get("scope") or row.get("fs_div") or "unspecified",
                    "metric": row.get("account_id") or row.get("account_nm"), "amountField": amount_field,
                    "reportCode": code, "receiptNo": receipt,
                    "fiscalYear": str(year or ""),
                    "accountingStandard": "K-IFRS" if str(row.get("account_id") or "").startswith("ifrs") else "",
                    "publishedAt": str(basis.get("publishedAt") or basis.get("receiptDate") or ""),
                    "sourceUrl": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + receipt if receipt else "",
                    "durationBasis": "instant" if balance else "quarterly" if interim and income else "year-to-date" if interim else "annual",
                }
    for target in grouped.values():
        provenance = target.get("metricProvenance") if isinstance(target.get("metricProvenance"), Mapping) else {}
        current_aggregate = optional_number(target.get("debtCurrentAggregate"))
        current_components = [
            field for field in ("debtCurrentShortTerm", "debtCurrentPortion", "debtCurrentBonds")
            if optional_number(target.get(field)) is not None
        ]
        current_fields = ["debtCurrentAggregate"] if current_aggregate is not None else current_components
        noncurrent_fields = [
            field for field in ("debtNoncurrentBorrowings", "debtNoncurrentBonds")
            if optional_number(target.get(field)) is not None
        ]
        # Require evidence for both maturity buckets. Missing debt is never
        # interpreted as a zero balance. An aggregate current line takes
        # precedence over its disclosed subcomponents to prevent double count.
        if current_fields and noncurrent_fields:
            debt_fields = [
                field for field in (*current_fields, *noncurrent_fields, "debtCurrentLease", "debtNoncurrentLease")
                if optional_number(target.get(field)) is not None
            ]
            values = [optional_number(target.get(field)) for field in debt_fields]
            target["totalDebt"] = sum(values)
            first = dict(provenance.get(debt_fields[0]) or {})
            provenance["totalDebt"] = {
                **first,
                "metric": " + ".join(_clean((provenance.get(field) or {}).get("metric") or field) for field in debt_fields),
                "derived": True,
                "calculation": "sum official current/noncurrent borrowings and reported lease liabilities",
                "componentMetrics": [_clean((provenance.get(field) or {}).get("metric") or field) for field in debt_fields],
                "componentValues": values,
            }
        for field in (
            "debtCurrentAggregate", "debtCurrentShortTerm", "debtCurrentPortion", "debtCurrentBonds",
            "debtNoncurrentBorrowings", "debtNoncurrentBonds", "debtCurrentLease", "debtNoncurrentLease",
        ):
            target.pop(field, None)
            provenance.pop(field, None)
        target["metricProvenance"] = provenance
    return sorted(
        (row for row in grouped.values() if len(row) > 1),
        key=lambda row: (_period_sort_key(row.get("period")), row.get("frequency") == "annual"),
        reverse=True,
    )[:6]


def dart_xbrl_statement_periods(payload: Mapping[str, object]) -> List[Dict[str, object]]:
    """Normalize original XBRL candidates without mixing report identities."""

    source = dict(payload or {}) if isinstance(payload, Mapping) else {}
    if isinstance(source.get("documents"), list):
        return [row for document in source["documents"][:2] if isinstance(document, Mapping)
                for row in dart_xbrl_statement_periods(document)]
    interim = _clean(source.get("reportCode") or "11011") != "11011"
    facts = [dict(item) for item in source.get("candidateFacts") or [] if isinstance(item, Mapping)]
    receipt = _clean(source.get("receiptNo"))
    archive_hash = _clean(source.get("archiveHash"))
    instance_hash = _clean(source.get("instanceHash"))
    business_year = _clean(source.get("businessYear"))
    source_url = _clean(source.get("sourceUrl"))

    def members(fact: Mapping[str, object]) -> List[str]:
        return [
            _clean(item.get("member")).rsplit(":", 1)[-1]
            for item in fact.get("dimensions") or []
            if isinstance(item, Mapping) and _clean(item.get("member"))
        ]

    def fact_score(fact: Mapping[str, object]):
        values = members(fact)
        return (
            -_period_sort_key(fact.get("periodStart"))[0] if interim else 0,
            1 if "ReportedAmountMember" in values else 0,
            1 if "OrdinarySharesMember" in values else 0,
            -len(values),
            _clean(fact.get("contextId")),
        )

    def select(tags, period: str):
        by_tag = {
            tag: sorted(
                (
                    fact for fact in facts
                    if _clean(fact.get("tag")) == tag
                    and _clean(fact.get("periodEnd")) == period
                    and optional_number(fact.get("value")) is not None
                ),
                key=fact_score,
                reverse=True,
            )
            for tag in tags
        }
        return next((by_tag[tag][0] for tag in tags if by_tag.get(tag)), None)

    def fact_provenance(field: str, fact: Mapping[str, object], *, derived=None):
        unit = _clean(fact.get("unitId"))
        measures = fact.get("unitMeasures") or []
        currency = (str(measures[0]).rsplit(":", 1)[-1] if len(measures) == 1 else "")
        return {
            "provider": "OpenDART XBRL",
            "official": True,
            "metric": _clean(fact.get("tag") or field),
            "period": _clean(fact.get("periodEnd")),
            "periodStart": _clean(fact.get("periodStart")),
            "durationBasis": "year-to-date" if interim else "annual",
            "currency": (currency if re.fullmatch(r"[A-Z]{3}", currency) else "") if field in {"operatingCashFlow", "capitalExpenditure"}
                        else "KRW" if unit.upper() in {"KRW", "KRWEPS"} else unit,
            "scope": "CFS",
            "receiptNo": receipt,
            "fiscalYear": business_year,
            "reportCode": _clean(source.get("reportCode")),
            "accountingStandard": "K-IFRS",
            "sourceUrl": source_url,
            "archiveHash": archive_hash,
            "instanceHash": instance_hash,
            "contextId": _clean(fact.get("contextId")),
            "unitId": unit,
            "decimals": _clean(fact.get("decimals")),
            "publishedAt": _clean(source.get("receiptDate")),
            **({"shareCountBasis": "weighted-average-diluted"} if field == "weightedAverageSharesDiluted" else {}),
            **({"derived": True, **dict(derived)} if isinstance(derived, Mapping) else {}),
        }

    result = []
    for period in sorted({_clean(item.get("periodEnd")) for item in facts if _clean(item.get("periodEnd"))}, reverse=True):
        row = {
            "period": period,
            "periodEnd": period,
            "provider": "OpenDART",
            "frequency": "interim" if interim else "annual",
            "officialSource": True,
            "financialReportingVersion": FINANCIAL_REPORTING_VERSION,
            "metricProvenance": {},
            "xbrlReceiptNo": receipt,
        }
        for field, tags in OPEN_DART_XBRL_METRIC_TAGS.items():
            if interim and field not in {"operatingCashFlow", "capitalExpenditure"}:
                continue
            fact = select(tags, period)
            value = optional_number(fact.get("value")) if isinstance(fact, Mapping) else None
            if value is None:
                continue
            row[field] = value
            row["metricProvenance"][field] = fact_provenance(field, fact)

        if interim:
            if row["metricProvenance"]:
                result.append(row)
            continue

        depreciation = select(OPEN_DART_XBRL_DA_TAGS["depreciation"], period)
        amortization = select(OPEN_DART_XBRL_DA_TAGS["amortization"], period)
        components = [item for item in (depreciation, amortization) if isinstance(item, Mapping)]
        component_values = [optional_number(item.get("value")) for item in components]
        if len(components) == 2 and all(value is not None for value in component_values):
            row["depreciationAmortization"] = sum(component_values)
            row["metricProvenance"]["depreciationAmortization"] = fact_provenance(
                "depreciationAmortization",
                components[0],
                derived={
                    "calculation": "official cash-flow depreciation adjustment + amortization adjustment",
                    "componentMetrics": [_clean(item.get("tag")) for item in components],
                    "componentValues": component_values,
                    "componentContextIds": [_clean(item.get("contextId")) for item in components],
                },
            )
        else:
            aggregate = select(OPEN_DART_XBRL_DA_TAGS["aggregate"], period)
            value = optional_number(aggregate.get("value")) if isinstance(aggregate, Mapping) else None
            if value is not None:
                row["depreciationAmortization"] = value
                row["metricProvenance"]["depreciationAmortization"] = fact_provenance(
                    "depreciationAmortization", aggregate,
                )

        working_capital = {
            name: select(tags, period)
            for name, tags in OPEN_DART_XBRL_WORKING_CAPITAL_TAGS.items()
        }
        required = ("receivables", "inventory", "payables")
        if all(isinstance(working_capital.get(name), Mapping) for name in required):
            wc_components = [item for item in working_capital.values() if isinstance(item, Mapping)]
            wc_values = [optional_number(item.get("value")) for item in wc_components]
            if all(value is not None for value in wc_values):
                row["changeInWorkingCapital"] = sum(wc_values)
                row["metricProvenance"]["changeInWorkingCapital"] = fact_provenance(
                    "changeInWorkingCapital",
                    working_capital["receivables"],
                    derived={
                        "calculation": "sum official operating cash-flow working-capital adjustments",
                        "cashFlowSignConvention": "cash-contribution-positive",
                        "componentMetrics": [_clean(item.get("tag")) for item in wc_components],
                        "componentValues": wc_values,
                        "componentContextIds": [_clean(item.get("contextId")) for item in wc_components],
                    },
                )
        if row["metricProvenance"]:
            result.append(row)
    return result


def merge_dart_xbrl_periods(
    statement_periods: List[Dict[str, object]],
    xbrl_periods: List[Dict[str, object]],
) -> List[Dict[str, object]]:
    result = [dict(item) for item in statement_periods if isinstance(item, Mapping)]
    for xbrl in xbrl_periods:
        period = _clean(xbrl.get("periodEnd") or xbrl.get("period"))
        receipt = _clean(xbrl.get("xbrlReceiptNo"))
        target = next((
            item for item in result
            if _clean(item.get("frequency")) == _clean(xbrl.get("frequency"))
            and _clean(item.get("periodEnd") or item.get("period")) == period
            and receipt in {
                _clean(value.get("receiptNo"))
                for value in (item.get("metricProvenance") or {}).values()
                if isinstance(value, Mapping) and _clean(value.get("receiptNo"))
            }
        ), None)
        if not isinstance(target, dict):
            continue
        provenance = target.get("metricProvenance") if isinstance(target.get("metricProvenance"), Mapping) else {}
        provenance = dict(provenance)
        for field, value in xbrl.items():
            if field in {
                "period", "periodEnd", "provider", "frequency", "officialSource",
                "financialReportingVersion", "metricProvenance", "xbrlReceiptNo",
            } or value is None:
                continue
            existing = provenance.get(field) or {}
            incoming = (xbrl.get("metricProvenance") or {}).get(field) or {}
            if target.get(field) is not None:
                # Corroborate the exact same reported amount, receipt and basis
                # before enriching its metadata. Never borrow another row's dates.
                if (optional_number(target[field]) != optional_number(value)
                        or any(existing.get(key) != incoming.get(key) for key in ("currency", "scope", "durationBasis", "receiptNo"))
                        or not incoming.get("periodStart")):
                    continue
            target[field] = value
            if isinstance((xbrl.get("metricProvenance") or {}).get(field), Mapping):
                provenance[field] = dict(xbrl["metricProvenance"][field])
        target["metricProvenance"] = provenance
    return result


def _safe_ratio(numerator: object, denominator: object, scale: float = 1.0) -> Optional[float]:
    left = optional_number(numerator)
    right = optional_number(denominator)
    if left is None or right in (None, 0):
        return None
    return round(left / right * scale, 4)


def _growth(current: object, previous: object) -> Optional[float]:
    left, right = optional_number(current), optional_number(previous)
    return _safe_ratio(left - right, abs(right), 100.0) if left is not None and right not in (None, 0) else None


def _ratio_percent(value: object) -> Optional[float]:
    numeric = optional_number(value)
    if numeric is None:
        return None
    # yfinance and Alpha Vantage use decimal ratios while broker datasets may
    # already expose percentages. Keep the canonical company contract explicit.
    return round(numeric * 100.0 if abs(numeric) <= 2.0 else numeric, 4)


def _dividend_yield_contract(
    overview: Mapping[str, object],
    info: Mapping[str, object],
) -> Tuple[Optional[float], Optional[float], str]:
    overview_raw = optional_number(overview.get("dividendYield"))
    info_raw = optional_number(info.get("dividendYield"))
    raw = overview_raw if overview_raw is not None else info_raw
    if raw is None:
        return None, None, ""
    provider = _clean(overview.get("provider")).lower() if overview_raw is not None else "yfinance"
    source_unit = _clean(
        overview.get("dividendYieldUnit") if overview_raw is not None else info.get("dividendYieldUnit")
    ).lower()
    if source_unit not in {"ratio", "percent"}:
        source_unit = "percent" if provider == "yfinance" else "ratio"
    normalized = normalize_dividend_yield(raw, source_unit)
    if normalized.status != "valid":
        return None, None, source_unit
    return normalized.ratio, normalized.percent, normalized.source_unit


def _normalize_company_knowledge_row(row: Mapping[str, object]) -> Dict[str, object]:
    """Upgrade cached company rows to the canonical valuation-unit contract."""

    result = dict(row or {})
    valuation = dict(result.get("valuation") or {}) if isinstance(result.get("valuation"), Mapping) else {}
    units = dict(result.get("valuationUnits") or {}) if isinstance(result.get("valuationUnits"), Mapping) else {}
    if valuation and not units.get("dividendYield"):
        overview_providers = {
            _clean(item.get("provider")).lower()
            for item in result.get("provenance", [])
            if isinstance(item, Mapping) and _clean(item.get("scope")).lower() == "overview"
        }
        if overview_providers == {"yfinance"}:
            raw = optional_number(valuation.get("dividendYield"))
            if raw is not None:
                valuation["dividendYield"] = round(raw / 100.0, 8)
                valuation["dividendYieldPct"] = round(raw, 4)
                units = {
                    **units,
                    "dividendYield": "ratio",
                    "dividendYieldPct": "percent",
                    "dividendYieldSourceUnit": "percent",
                }
    result["valuation"] = valuation
    if units:
        result["valuationUnits"] = units
    return result


def enrich_financial_periods(periods: List[Dict[str, object]], info: Mapping[str, object] = None) -> List[Dict[str, object]]:
    result = sorted((dict(row) for row in periods if isinstance(row, Mapping)), key=lambda r: _period_sort_key(r.get("period")), reverse=True)
    info = dict(info or {}) if isinstance(info, Mapping) else {}
    if not result and any(_nonempty(info.get(key)) for key in ("totalRevenue", "netIncomeToCommon", "totalAssets")):
        result.append({
            "period": _clean(info.get("mostRecentQuarter") or "latest-provider-snapshot"),
            "revenue": optional_number(info.get("totalRevenue")),
            "grossProfit": optional_number(info.get("grossProfits")),
            "operatingIncome": optional_number(info.get("operatingIncome")),
            "netIncome": optional_number(info.get("netIncomeToCommon")),
            "cash": optional_number(info.get("totalCash")),
            "totalDebt": optional_number(info.get("totalDebt")),
            "operatingCashFlow": optional_number(info.get("operatingCashflow")),
            "freeCashFlow": optional_number(info.get("freeCashflow")),
            "sharesOutstanding": optional_number(info.get("sharesOutstanding")),
        })
    for index, row in enumerate(result):
        row["financialReportingVersion"] = FINANCIAL_REPORTING_VERSION
        row["comparisonEvidence"] = {}
        row["qualityIssues"] = []
        for field in GROWTH_FIELDS:
            row.pop(field, None)
        if row.get("freeCashFlow") is None and row.get("operatingCashFlow") is not None and row.get("capitalExpenditure") is not None:
            capex = optional_number(row.get("capitalExpenditure")) or 0.0
            row["freeCashFlow"] = round((optional_number(row.get("operatingCashFlow")) or 0.0) + capex, 4) if capex < 0 else round((optional_number(row.get("operatingCashFlow")) or 0.0) - capex, 4)
            sources = dict(row.get("metricProvenance") or {})
            cash_source, capex_source = sources.get("operatingCashFlow", {}), sources.get("capitalExpenditure", {})
            if cash_source.get("durationBasis") != capex_source.get("durationBasis"):
                row.pop("freeCashFlow", None)
            elif cash_source:
                sources["freeCashFlow"] = {**cash_source, "metric": "operatingCashFlow-minus-capitalExpenditure", "derived": True}
                row["metricProvenance"] = sources
        row["grossMarginPct"] = _safe_ratio(row.get("grossProfit"), row.get("revenue"), 100.0)
        row["operatingMarginPct"] = _safe_ratio(row.get("operatingIncome"), row.get("revenue"), 100.0)
        row["netMarginPct"] = _safe_ratio(row.get("netIncome"), row.get("revenue"), 100.0)
        sources = row.get("metricProvenance") or {}
        for ratio, numerator, denominator in (("cashConversionPct", "operatingCashFlow", "netIncome"), ("freeCashFlowMarginPct", "freeCashFlow", "revenue")):
            a, b = sources.get(numerator, {}), sources.get(denominator, {})
            compatible = not a.get("durationBasis") or not b.get("durationBasis") or a["durationBasis"] == b["durationBasis"]
            row[ratio] = _safe_ratio(row.get(numerator), row.get(denominator), 100.0) if compatible else None
        row["debtToEquityPct"] = _safe_ratio(row.get("totalDebt"), row.get("equity"), 100.0)
        row["liabilitiesToAssetsPct"] = _safe_ratio(row.get("totalLiabilities"), row.get("totalAssets"), 100.0)
        for growth_field, field in GROWTH_FIELDS.items():
            previous_rows = [candidate for candidate in result[index + 1:] if field in candidate]
            if not previous_rows:
                continue
            comparisons = [financial_comparison(row, candidate, field) for candidate in previous_rows]
            comparison = next((item for item in comparisons if item["status"] == "verified-comparable"), comparisons[0])
            row["comparisonEvidence"][growth_field] = comparison
            if comparison["status"] == "verified-comparable":
                row[growth_field] = comparison["changePct"]
            elif comparison["reason"] != "missing-comparison-value":
                row["qualityIssues"].append({"field": growth_field, "reason": comparison["reason"]})
        for key in list(row):
            if row.get(key) is None:
                row.pop(key, None)
    return result


def _sec_fact_periods(
    facts: Mapping[str, object],
    *,
    frequency: str,
    cik: str = "",
) -> List[Dict[str, object]]:
    annual_series = facts.get("annualSeries") if isinstance(facts.get("annualSeries"), Mapping) else {}
    annual_components = facts.get("annualComponents") if isinstance(facts.get("annualComponents"), Mapping) else {}
    if frequency == "annual" and annual_series:
        anchors = annual_series.get("revenue") if isinstance(annual_series.get("revenue"), list) else []
        result = []

        def matching_fact(values: object, period: str, accession: str):
            return next((
                item for item in values if isinstance(item, Mapping)
                and _clean(item.get("end")) == period
                and _clean(item.get("accessionNumber")) == accession
            ), None) if isinstance(values, list) else None

        def provenance(field: str, value: Mapping[str, object], *, derived=None, duration_basis="annual"):
            accession = _clean(value.get("accessionNumber"))
            filing_url = ("https://www.sec.gov/Archives/edgar/data/" + str(int(cik)) + "/"
                          + accession.replace("-", "") + "/" + accession + "-index.html"
                          if str(cik).isdigit() and re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) else "")
            return {
                "provider": "SEC EDGAR",
                "metric": _clean(value.get("tag") or field),
                "period": _clean(value.get("end")),
                "filed": _clean(value.get("filed")),
                "form": _clean(value.get("form")).upper(),
                "fiscalPeriod": _clean(value.get("fp")).upper(),
                "fiscalYear": _clean(value.get("fy")),
                "frame": _clean(value.get("frame")),
                "accessionNumber": _clean(value.get("accessionNumber")),
                "periodStart": _clean(value.get("start")),
                "publishedAt": _clean(value.get("filed")),
                "sourceUrl": filing_url,
                "accountingStandard": "US-GAAP",
                "currency": _clean(value.get("unit")),
                "scope": "official-filing",
                "official": True,
                "durationBasis": duration_basis,
                **({"shareCountBasis": "weighted-average-diluted"} if field == "weightedAverageSharesDiluted" else {}),
                **({"derived": True, **dict(derived)} if isinstance(derived, Mapping) else {}),
            }

        for anchor in anchors:
            if not isinstance(anchor, Mapping):
                continue
            period = _clean(anchor.get("end"))
            accession = _clean(anchor.get("accessionNumber"))
            if not period or not accession:
                continue
            row = {
                "period": period,
                "periodEnd": period,
                "provider": "SEC EDGAR",
                "frequency": "annual",
                "comparisonBasis": "year-over-year",
                "officialSource": True,
                "financialReportingVersion": FINANCIAL_REPORTING_VERSION,
                "metricProvenance": {},
            }
            for field, values in annual_series.items():
                fact = matching_fact(values, period, accession)
                amount = optional_number(fact.get("value")) if isinstance(fact, Mapping) else None
                if amount is None:
                    continue
                row[field] = amount
                duration_basis = "instant" if field in {"cash", "totalDebt"} else "annual"
                row["metricProvenance"][field] = provenance(field, fact, duration_basis=duration_basis)

            debt_current = matching_fact(annual_components.get("debtCurrent"), period, accession)
            debt_noncurrent = matching_fact(annual_components.get("debtNoncurrent"), period, accession)
            if isinstance(debt_current, Mapping) and isinstance(debt_noncurrent, Mapping):
                current = optional_number(debt_current.get("value"))
                noncurrent = optional_number(debt_noncurrent.get("value"))
                if current is not None and noncurrent is not None:
                    row["totalDebt"] = current + noncurrent
                    row["metricProvenance"]["totalDebt"] = provenance(
                        "totalDebt",
                        debt_current,
                        duration_basis="instant",
                        derived={
                            "calculation": "current-debt + noncurrent-debt",
                            "componentMetrics": [debt_current.get("tag"), debt_noncurrent.get("tag")],
                            "componentValues": [current, noncurrent],
                        },
                    )

            working_capital_fields = (
                "workingCapitalReceivables", "workingCapitalInventory", "workingCapitalOtherAssets",
                "workingCapitalPayables", "workingCapitalOtherLiabilities",
            )
            working_capital = {
                field: matching_fact(annual_components.get(field), period, accession)
                for field in working_capital_fields
            }
            if all(isinstance(working_capital[field], Mapping) for field in working_capital_fields):
                values = {field: optional_number(working_capital[field].get("value")) for field in working_capital_fields}
                if all(value is not None for value in values.values()):
                    cash_contribution = (
                        -values["workingCapitalReceivables"]
                        -values["workingCapitalInventory"]
                        -values["workingCapitalOtherAssets"]
                        +values["workingCapitalPayables"]
                        +values["workingCapitalOtherLiabilities"]
                    )
                    first = working_capital["workingCapitalReceivables"]
                    row["changeInWorkingCapital"] = cash_contribution
                    row["metricProvenance"]["changeInWorkingCapital"] = provenance(
                        "changeInWorkingCapital",
                        first,
                        derived={
                            "calculation": "-(receivables + inventory + other-operating-assets) + payables + other-operating-liabilities",
                            "cashFlowSignConvention": "cash-contribution-positive",
                            "componentMetrics": [working_capital[field].get("tag") for field in working_capital_fields],
                            "componentValues": [values[field] for field in working_capital_fields],
                        },
                    )
            result.append(row)
        if result:
            return result[:4]

    rows: Dict[str, Dict[str, object]] = {}
    for field, value in dict(facts or {}).items():
        if field == "entityName" or not isinstance(value, Mapping):
            continue
        form = _clean(value.get("form")).upper()
        fiscal_period = _clean(value.get("fp")).upper()
        is_annual = form in {"10-K", "20-F", "40-F"} or fiscal_period == "FY"
        if frequency == "annual" and not is_annual:
            continue
        if frequency == "interim" and (is_annual or form != "10-Q"):
            continue
        period = _clean(value.get("end") or value.get("filed"))
        amount = optional_number(value.get("value"))
        if period and amount is not None:
            start_date = reporting_period_end(value.get("start"))
            end_date = reporting_period_end(value.get("end"))
            frame = _clean(value.get("frame")).upper()
            interim_duration_basis = (
                "year-to-date"
                if "YTD" in frame
                or (
                    start_date is not None
                    and end_date is not None
                    and (end_date - start_date).days > 120
                )
                else "quarterly"
            )
            row = rows.setdefault(period, {
                "period": period,
                "provider": "SEC EDGAR",
                "frequency": frequency,
                "comparisonBasis": (
                    "year-over-year" if frequency == "annual" else "interim-year-over-year"
                ),
                "officialSource": True,
                "financialReportingVersion": FINANCIAL_REPORTING_VERSION,
                "metricProvenance": {},
            })
            row[str(field)] = amount
            row["metricProvenance"][str(field)] = {
                "provider": "SEC EDGAR",
                "metric": _clean(value.get("tag") or field),
                "period": period,
                "filed": _clean(value.get("filed")),
                "form": form,
                "fiscalPeriod": fiscal_period,
                "fiscalYear": _clean(value.get("fy")),
                "frame": _clean(value.get("frame")),
                "accessionNumber": _clean(value.get("accessionNumber")),
                "periodStart": _clean(value.get("start")),
                "publishedAt": _clean(value.get("filed")),
                "accountingStandard": "US-GAAP",
                "currency": _clean(value.get("unit")),
                "scope": "official-filing",
                "official": True,
                "durationBasis": (
                    "instant" if str(field) in {"cash", "totalDebt", "totalAssets", "totalLiabilities", "equity"} and not value.get("start")
                    else "annual"
                    if frequency == "annual"
                    else interim_duration_basis
                ),
                **({"shareCountBasis": "weighted-average-basic"} if field == "weightedAverageSharesBasic" else {}),
                **({"shareCountBasis": "weighted-average-diluted"} if field == "weightedAverageSharesDiluted" else {}),
                **({"perShareBasis": "basic"} if field == "basicEPS" else {}),
                **({"perShareBasis": "diluted"} if field == "dilutedEPS" else {}),
                **({"attributionScope": "common-stockholders"} if field == "netIncomeCommon" else {}),
            }
    # ``sec_company_facts_summary`` contains one latest value per metric, not
    # a historical statement series. Older metric-specific endpoints must not
    # be presented as additional comparable periods. Keep only the newest
    # coherent report boundary for this frequency family.
    ordered_periods = sorted(rows, key=_period_sort_key, reverse=True)
    return [rows[ordered_periods[0]]] if ordered_periods else []


def _compact_executives(yfinance: Mapping[str, object], dart: Mapping[str, object]) -> List[Dict[str, object]]:
    result: List[Dict[str, object]] = []
    seen = set()
    info = yfinance.get("info") if isinstance(yfinance.get("info"), Mapping) else {}
    candidates: List[Tuple[Mapping[str, object], str]] = []
    for row in info.get("companyOfficers") if isinstance(info.get("companyOfficers"), list) else []:
        if isinstance(row, Mapping):
            candidates.append((row, "yfinance"))
    for row in dart.get("executives") if isinstance(dart.get("executives"), list) else []:
        if isinstance(row, Mapping):
            candidates.append((row, "OpenDART"))
    for row, provider in candidates:
        name = _clean(row.get("name") or row.get("nm"))
        title = _clean(row.get("title") or row.get("ofcps") or row.get("position"))
        if not name:
            continue
        key = (_key(name), _key(title))
        if key in seen:
            continue
        seen.add(key)
        result.append({
            "name": name[:120],
            "title": title[:160],
            "role": _clean(row.get("role") or row.get("chrg_job") or row.get("responsibility"))[:200],
            "registeredExecutive": _clean(row.get("rgist_exctv_at"))[:20],
            "tenureEnd": _clean(row.get("tenure_end_on"))[:40],
            "provider": provider,
        })
        if len(result) >= 16:
            break
    return result


def _overview_value(overview: Mapping[str, object], info: Mapping[str, object], *keys: str) -> object:
    for key in keys:
        if _nonempty(overview.get(key)):
            return overview.get(key)
        if _nonempty(info.get(key)):
            return info.get(key)
    return None


def _positive_overview_value(overview: Mapping[str, object], info: Mapping[str, object], *keys: str) -> object:
    """Prefer a usable positive multiple over provider zero sentinels."""

    fallback = None
    for key in keys:
        for source in (overview, info):
            value = source.get(key)
            if not _nonempty(value):
                continue
            if fallback is None:
                fallback = value
            parsed = optional_number(value)
            if parsed is not None and parsed > 0:
                return value
    return fallback


def _nonzero_overview_value(overview: Mapping[str, object], info: Mapping[str, object], *keys: str) -> object:
    """Keep negative earnings meaningful while treating zero as a fallback value."""

    fallback = None
    for key in keys:
        for source in (overview, info):
            value = source.get(key)
            if not _nonempty(value):
                continue
            if fallback is None:
                fallback = value
            parsed = optional_number(value)
            if parsed is not None and parsed != 0:
                return value
    return fallback


def _valuation_facts(overview: Mapping[str, object], info: Mapping[str, object]) -> Dict[str, object]:
    dividend_yield, dividend_yield_pct, _source_unit = _dividend_yield_contract(overview, info)
    return {
        "peRatio": optional_number(_positive_overview_value(overview, info, "peRatio", "trailingPE")),
        "forwardPE": optional_number(_positive_overview_value(overview, info, "forwardPE")),
        "pbr": optional_number(_positive_overview_value(overview, info, "pbr", "priceToBook")),
        "pegRatio": optional_number(_positive_overview_value(overview, info, "pegRatio", "trailingPegRatio")),
        "bookValue": optional_number(_nonzero_overview_value(overview, info, "bookValue", "bps")),
        "trailingEPS": optional_number(_nonzero_overview_value(overview, info, "trailingEPS", "epsTrailingTwelveMonths", "trailingEps")),
        "returnOnEquity": optional_number(_overview_value(overview, info, "returnOnEquity")),
        "returnOnAssets": optional_number(_overview_value(overview, info, "returnOnAssets")),
        "returnOnEquityPct": _ratio_percent(_overview_value(overview, info, "returnOnEquity")),
        "returnOnAssetsPct": _ratio_percent(_overview_value(overview, info, "returnOnAssets")),
        "enterpriseToEbitda": optional_number(_overview_value(overview, info, "enterpriseToEbitda")),
        "dividendYield": dividend_yield,
        "dividendYieldPct": dividend_yield_pct,
        "beta": optional_number(_overview_value(overview, info, "beta")),
    }


def _current_valuation_fragment(external_signals: Mapping[str, object], symbol: str) -> Dict[str, object]:
    """Refresh volatile valuation fields without rebuilding full statements."""

    source = dict(external_signals or {}) if isinstance(external_signals, Mapping) else {}
    overviews = source.get("companyOverviews") if isinstance(source.get("companyOverviews"), Mapping) else {}
    yfinance_rows = source.get("yfinanceData") if isinstance(source.get("yfinanceData"), Mapping) else {}
    overview = overviews.get(symbol) if isinstance(overviews.get(symbol), Mapping) else {}
    yfinance = yfinance_rows.get(symbol) if isinstance(yfinance_rows.get(symbol), Mapping) else {}
    info = yfinance.get("info") if isinstance(yfinance.get("info"), Mapping) else {}
    if not overview and not info:
        return {}
    dividend_yield, _dividend_yield_pct, dividend_source_unit = _dividend_yield_contract(overview, info)
    provenance = []
    if _clean(overview.get("provider")):
        provenance.append({
            "provider": _clean(overview.get("provider")),
            "asOf": _clean(overview.get("fetchedAt")),
            "scope": "overview",
        })
    if info:
        provenance.append({
            "provider": _clean(yfinance.get("provider") or "yfinance"),
            "asOf": _clean(yfinance.get("collectedAt")),
            "scope": "overview-secondary",
        })
    return {
        "schemaVersion": COMPANY_KNOWLEDGE_VERSION,
        "symbol": symbol,
        "companyName": _clean(overview.get("name") or info.get("longName") or symbol),
        "valuation": {
            key: value
            for key, value in _valuation_facts(overview, info).items()
            if value is not None
        },
        "valuationUnits": {
            "dividendYield": "ratio",
            "dividendYieldPct": "percent",
            "dividendYieldSourceUnit": dividend_source_unit,
        } if dividend_yield is not None else {},
        "provenance": provenance,
    }


@json_memoized(max_bytes=8 * 1024 * 1024, max_entries=128)
def build_company_knowledge(
    symbol: object,
    *,
    overview: Mapping[str, object] = None,
    yfinance: Mapping[str, object] = None,
    sec_filing: Mapping[str, object] = None,
    dart_disclosure: Mapping[str, object] = None,
    dart_xbrl: Mapping[str, object] = None,
    source_references=(),
) -> Dict[str, object]:
    symbol = _clean(symbol).upper()
    overview = dict(overview or {}) if isinstance(overview, Mapping) else {}
    yfinance = dict(yfinance or {}) if isinstance(yfinance, Mapping) else {}
    sec_filing = dict(sec_filing or {}) if isinstance(sec_filing, Mapping) else {}
    dart_disclosure = dict(dart_disclosure or {}) if isinstance(dart_disclosure, Mapping) else {}
    dart_xbrl = dict(dart_xbrl or {}) if isinstance(dart_xbrl, Mapping) else {}
    info = yfinance.get("info") if isinstance(yfinance.get("info"), Mapping) else {}

    dart_basis = dart_disclosure.get("financialStatementBasis") if isinstance(dart_disclosure.get("financialStatementBasis"), Mapping) else {}
    secondary_annual = statement_periods(yfinance, currency=_clean(info.get("financialCurrency")))
    annual = list(secondary_annual)
    quarterly = statement_periods({
        "incomeStatement": yfinance.get("quarterlyIncomeStatement"),
        "balanceSheet": yfinance.get("quarterlyBalanceSheet"),
        "cashFlow": yfinance.get("quarterlyCashFlow"),
    }, frequency="quarterly", currency=_clean(info.get("financialCurrency")))
    official_periods = dart_statement_periods(dart_disclosure.get("financialStatements"), dart_basis)
    xbrl_periods = dart_xbrl_statement_periods(dart_xbrl)
    official_periods = merge_dart_xbrl_periods(official_periods, xbrl_periods)
    xbrl_metrics_merged = any(
        _clean(provenance.get("provider")) == "OpenDART XBRL"
        for item in official_periods
        for provenance in (item.get("metricProvenance") or {}).values()
        if isinstance(provenance, Mapping)
    )
    official_annual = [row for row in official_periods if _clean(row.get("frequency")) == "annual"]
    official_interim = [row for row in official_periods if _clean(row.get("frequency")) == "interim"]
    interim = official_interim
    if official_annual:
        annual = official_annual
    if sec_filing.get("facts"):
        sec_annual = _sec_fact_periods(sec_filing.get("facts") or {}, frequency="annual", cik=sec_filing.get("cik") or "")
        sec_interim = _sec_fact_periods(sec_filing.get("facts") or {}, frequency="interim")
        if sec_annual:
            annual = sec_annual
        if sec_interim:
            interim = sec_interim
    annual = enrich_financial_periods(annual, info)
    quarterly = enrich_financial_periods(quarterly, info)
    interim = enrich_financial_periods(interim)
    annual = [bind_financial_report_contract(row, source_references) for row in annual]
    secondary_annual = [
        bind_financial_report_contract(row, source_references)
        for row in enrich_financial_periods(secondary_annual, info)
    ]
    quarterly = [bind_financial_report_contract(row, source_references) for row in quarterly]
    interim = [bind_financial_report_contract(row, source_references) for row in interim]
    valuation_candidates = {}
    for row in [*annual, *secondary_annual]:
        report = row.get("reportContract") if isinstance(row.get("reportContract"), Mapping) else {}
        identity = _clean(report.get("observationId")) or hashlib.sha256(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()[:24]
        valuation_candidates[identity] = row
    executives = _compact_executives(yfinance, dart_disclosure)
    company = dart_disclosure.get("company") if isinstance(dart_disclosure.get("company"), Mapping) else {}
    company_name = _clean(
        company.get("corp_name")
        or company.get("corpName")
        or overview.get("name")
        or info.get("longName")
        or sec_filing.get("companyName")
        or symbol
    )
    latest = current_financial_state({"annual": annual, "interim": interim, "quarterly": quarterly})
    officer_rows = info.get("companyOfficers") if isinstance(info.get("companyOfficers"), list) else []
    first_officer = officer_rows[0] if officer_rows and isinstance(officer_rows[0], Mapping) else {}
    profile = {
        "companyName": company_name,
        "ceoName": _clean(company.get("ceo_nm") or overview.get("ceoName") or first_officer.get("name")),
        "sector": _clean(_overview_value(overview, info, "sector")),
        "industry": _clean(_overview_value(overview, info, "industry")),
        "website": _clean(company.get("hm_url") or info.get("website")),
        "establishedDate": _clean(company.get("est_dt")),
        "fiscalYearEndMonth": _clean(company.get("acc_mt")),
        "marketCapitalization": optional_number(_overview_value(overview, info, "marketCapitalization", "marketCap")),
    }
    dividend_yield, _dividend_yield_pct, dividend_source_unit = _dividend_yield_contract(overview, info)
    valuation = _valuation_facts(overview, info)
    ownership = {
        "institutionalOwnershipPct": (_safe_ratio(info.get("heldPercentInstitutions"), 1, 100.0) if optional_number(info.get("heldPercentInstitutions")) is not None else None),
        "insiderOwnershipPct": (_safe_ratio(info.get("heldPercentInsiders"), 1, 100.0) if optional_number(info.get("heldPercentInsiders")) is not None else None),
    }
    capital = {
        "sharesOutstanding": optional_number(latest.get("sharesOutstanding") if latest.get("sharesOutstanding") is not None else info.get("sharesOutstanding")),
        "floatShares": optional_number(info.get("floatShares")),
        "sharesShort": optional_number(info.get("sharesShort")),
        "totalDebt": optional_number(latest.get("totalDebt") if latest.get("totalDebt") is not None else info.get("totalDebt")),
        "cash": optional_number(latest.get("cash") if latest.get("cash") is not None else info.get("totalCash")),
    }
    sources = []
    for provider, as_of, scope in (
        (overview.get("provider"), overview.get("fetchedAt"), "overview"),
        (
            (yfinance.get("provider") or "yfinance") if yfinance else "",
            yfinance.get("collectedAt"),
            "statements-governance",
        ),
        (sec_filing.get("provider"), (sec_filing.get("latestFiling") or {}).get("filingDate") if isinstance(sec_filing.get("latestFiling"), Mapping) else "", "official-filing"),
        (dart_disclosure.get("provider"), dart_disclosure.get("receiptDate"), "official-filing-company"),
        (dart_xbrl.get("provider"), str(dart_xbrl.get("receiptNo") or "")[:8], "official-filing-xbrl"),
    ):
        if _clean(provider):
            sources.append({"provider": _clean(provider), "asOf": _clean(as_of), "scope": scope})
    coverage_fields = {
        "financialPeriods": len(annual) + len(interim) + len(quarterly),
        "executives": len(executives),
        "valuationFields": len([value for value in valuation.values() if value is not None]),
        "capitalFields": len([value for value in capital.values() if value is not None]),
        "officialSource": any(provider_priority(item.get("provider")) >= 100 for item in sources),
    }
    official_coverage = {
        "profile": bool(company),
        "financials": bool(official_periods or sec_filing.get("facts")),
        "governance": any(
            provider_priority(item.get("provider")) >= 100
            for item in executives
            if isinstance(item, Mapping)
        ),
        "capital": any(value is not None for value in capital.values()) and all(bool((latest.get("metricProvenance") or {}).get(field, {}).get("official"))
                                         for field, value in capital.items() if value is not None),
        # Market multiples still come from market-data vendors even when an
        # official filing is present elsewhere in the same company packet.
        "valuation": False,
        "filings": bool(sec_filing.get("latestFiling") or dart_disclosure.get("receiptNo")),
    }
    missing = []
    if not annual and not interim and not quarterly:
        missing.append("financial-statements")
    if not executives and not profile.get("ceoName"):
        missing.append("executive-governance")
    if coverage_fields["valuationFields"] < 2:
        missing.append("valuation-metrics")
    if coverage_fields["capitalFields"] < 2:
        missing.append("capital-structure")
    data_state = "sufficient" if coverage_fields["financialPeriods"] >= 2 and coverage_fields["valuationFields"] >= 2 else ("partial" if sources else "unavailable")
    payload = {
        "schemaVersion": COMPANY_KNOWLEDGE_VERSION,
        "symbol": symbol,
        "companyName": company_name,
        "profile": {key: value for key, value in profile.items() if _nonempty(value)},
        "valuation": {key: value for key, value in valuation.items() if value is not None},
        "financials": {"annual": annual, "interim": interim, "quarterly": quarterly},
        "valuationFinancialCandidates": list(valuation_candidates.values()),
        "financialIntegrity": {
            "version": FINANCIAL_REPORTING_VERSION,
            "officialInputRows": len(dart_disclosure.get("financialStatements") or []),
            "officialParsedPeriods": len(official_periods),
            "officialXbrlCandidateFacts": sum(
                len(document.get("candidateFacts") or [])
                for document in dart_xbrl.get("documents", [dart_xbrl])
                if isinstance(document, Mapping)
            ),
            "officialXbrlParsedPeriods": len(xbrl_periods),
            "status": "error" if dart_disclosure.get("financialStatements") and not official_periods else "checked",
            "issues": (["official-financial-statements-unparsed"] if dart_disclosure.get("financialStatements") and not official_periods else [])
                      + (["official-xbrl-unmatched-report"] if xbrl_periods and not xbrl_metrics_merged else [])
                      + [issue for rows in (annual, interim, quarterly) for row in rows for issue in row.get("qualityIssues", [])],
        },
        "governance": {"executives": executives, "executiveCount": len(executives)},
        "ownership": {key: value for key, value in ownership.items() if value is not None},
        "capital": {key: value for key, value in capital.items() if value is not None},
        "valuationUnits": {
            "dividendYield": "ratio",
            "dividendYieldPct": "percent",
            "dividendYieldSourceUnit": dividend_source_unit,
        } if dividend_yield is not None else {},
        "provenance": sources,
        "sourceReferences": [dict(item) for item in source_references if isinstance(item, Mapping)],
        "coverage": {
            **coverage_fields,
            "officialCoverage": official_coverage,
            "dataState": data_state,
            "missing": missing,
        },
    }
    revision_payload = _revision_payload(payload)
    revision_source = json.dumps(revision_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload["factRevision"] = hashlib.sha256(revision_source.encode("utf-8")).hexdigest()[:20]
    payload["materialRevision"] = _material_revision(payload)
    payload["materialSectionRevisions"] = _material_section_revisions(payload)
    return payload if sources or annual or quarterly or interim else {}


def _revision_payload(payload: Mapping[str, object]) -> Dict[str, object]:
    result = dict(payload or {})
    result.pop("factRevision", None)
    result.pop("materialRevision", None)
    result.pop("materialSectionRevisions", None)
    result["provenance"] = [
        {"provider": item.get("provider"), "scope": item.get("scope")}
        for item in result.get("provenance", [])
        if isinstance(item, Mapping)
    ]
    return result


def _material_revision(payload: Mapping[str, object]) -> str:
    result = _material_revision_payload(payload)
    source = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:20]


def _material_revision_payload(payload: Mapping[str, object]) -> Dict[str, object]:
    """Return the normalized company facts used by material-change routing."""

    result = _revision_payload(payload)
    # Exact raw-revision lineage belongs in factRevision and audit views. A
    # vendor can revise unrelated fields in the same payload without changing
    # the normalized statement, so lineage-only changes must not schedule a
    # fresh investment reasoning turn.
    result.pop("sourceReferences", None)
    # Only the selected reports own current semantics, not polling lineage
    # retained with alternative whole reports for source audit.
    result.pop("financialReportCandidates", None)
    result.pop("statementReportCandidates", None)
    financials = result.get("financials") if isinstance(result.get("financials"), Mapping) else {}
    result["financials"] = {
        frequency: [
            {
                **dict(item),
                **({"reportContract": {
                    key: value for key, value in item["reportContract"].items()
                    if key not in {"sourceReferences", "observationId", "revisionState"}
                }} if isinstance(item, Mapping) and isinstance(item.get("reportContract"), Mapping) else {}),
            }
            for item in rows if isinstance(item, Mapping)
        ]
        for frequency, rows in financials.items()
        if isinstance(rows, list)
    }
    profile = dict(result.get("profile") or {}) if isinstance(result.get("profile"), Mapping) else {}
    # Market capitalization follows the quote and is already represented by
    # MarketWorld. It must not create a second company-fact reasoning turn.
    profile.pop("marketCapitalization", None)
    result["profile"] = profile
    valuation = result.get("valuation") if isinstance(result.get("valuation"), Mapping) else {}
    result["valuation"] = {
        field: (
            round(optional_number(value), VALUATION_MATERIAL_REVISION_DIGITS[field])
            if field in VALUATION_MATERIAL_REVISION_DIGITS and optional_number(value) is not None
            else value
        )
        for field, value in valuation.items()
    }
    return result


def _material_section_revisions(payload: Mapping[str, object]) -> Dict[str, str]:
    """Fingerprint independently routable company-fact sections.

    The aggregate material revision remains the compatibility boundary. These
    section revisions only tell the reasoning ingress which factual families
    changed, so a valuation refresh cannot reopen governance, financial, and
    capital rules for the same symbol.
    """

    material = _material_revision_payload(payload)
    valuation = material.get("valuation") if isinstance(material.get("valuation"), Mapping) else {}
    structural_valuation = {
        key: value
        for key, value in valuation.items()
        if key not in MARKET_DERIVED_VALUATION_FIELDS
    }
    sections = {
        "identity": {
            "companyName": material.get("companyName"),
            "identifiers": material.get("identifiers") or {},
        },
        "profile": {
            "companyName": material.get("companyName"),
            "profile": material.get("profile") or {},
        },
        "listing": material.get("listing") or {},
        "relationships": material.get("relationships") or {},
        "valuation": {
            "valuation": structural_valuation,
            "valuationUnits": material.get("valuationUnits") or {},
        },
        "financials": material.get("financials") or {},
        "governance": material.get("governance") or {},
        "ownership": material.get("ownership") or {},
        "capital": material.get("capital") or {},
        "coverage": {
            "schemaVersion": material.get("schemaVersion"),
            "coverage": material.get("coverage") or {},
            "provenance": material.get("provenance") or [],
        },
    }
    return {
        section: hashlib.sha256(
            json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()[:20]
        for section, value in sections.items()
    }


@json_memoized(max_bytes=16 * 1024 * 1024, max_entries=128)
def merge_company_knowledge_rows(*rows: Mapping[str, object]) -> Dict[str, object]:
    """Merge account-independent company facts without losing fresh ratios."""

    valid = [_normalize_company_knowledge_row(row) for row in rows if isinstance(row, Mapping) and row]
    if not valid:
        return {}
    result: Dict[str, object] = {
        "schemaVersion": COMPANY_KNOWLEDGE_VERSION,
        "symbol": _clean(next((row.get("symbol") for row in reversed(valid) if row.get("symbol")), "")).upper(),
    }
    from .financial_report_selection import retained_reports, retained_statement_candidates, selected_reports
    excluded_financial_periods: List[Dict[str, object]] = []
    report_candidates = []
    statement_candidates = []
    for source_index, row in enumerate(valid):
        if _nonempty(row.get("companyName")):
            result["companyName"] = row.get("companyName")
        for section in ("identifiers", "profile", "listing", "valuation", "ownership", "capital"):
            incoming = row.get(section) if isinstance(row.get(section), Mapping) else {}
            current = result.get(section) if isinstance(result.get(section), Mapping) else {}
            result[section] = {
                **current,
                **{key: value for key, value in incoming.items() if _nonempty(value)},
            }
        incoming_exposures = row.get("businessExposures") if isinstance(row.get("businessExposures"), list) else []
        current_exposures = result.get("businessExposures") if isinstance(result.get("businessExposures"), list) else []
        if incoming_exposures:
            by_identity = {}
            for item in [*current_exposures, *incoming_exposures]:
                if not isinstance(item, Mapping):
                    continue
                identity = _clean(item.get("exposureId")) or hashlib.sha256(
                    json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
                ).hexdigest()[:20]
                by_identity[identity] = dict(item)
            result["businessExposures"] = [by_identity[key] for key in sorted(by_identity)]
        incoming_units = row.get("valuationUnits") if isinstance(row.get("valuationUnits"), Mapping) else {}
        if incoming_units:
            result["valuationUnits"] = {
                **(result.get("valuationUnits") or {}),
                **incoming_units,
            }
        incoming_financials = row.get("financials") if isinstance(row.get("financials"), Mapping) else {}
        financials = result.get("financials") if isinstance(result.get("financials"), Mapping) else {}
        report_candidates.extend(row.get("financialReportCandidates") or [])
        statement_candidates.extend(row.get("statementReportCandidates") or [])
        for frequency in ("annual", "interim", "quarterly"):
            incoming_periods = incoming_financials.get(frequency) if isinstance(incoming_financials.get(frequency), list) else []
            if incoming_periods:
                eligible_periods = []
                for item in incoming_periods:
                    assessment = financial_report_contract_assessment(item, frequency)
                    if assessment.get("eligible"):
                        eligible_periods.append(dict(item))
                        continue
                    if not isinstance(item, Mapping):
                        continue
                    report = item.get("reportContract") if isinstance(item.get("reportContract"), Mapping) else {}
                    excluded_financial_periods.append({
                        "frequency": frequency,
                        "period": _clean(item.get("periodEnd") or item.get("period")),
                        "provider": _clean(report.get("provider") or item.get("provider")),
                        "reason": str(assessment.get("reason") or "invalid-financial-period"),
                        "financialReportingVersion": _clean(item.get("financialReportingVersion")),
                        "observationId": _clean(report.get("observationId")),
                        "sourceRowIndex": source_index,
                    })
                if not eligible_periods:
                    continue

                report_candidates.extend(eligible_periods)
        statement_candidates = retained_statement_candidates([*statement_candidates, *report_candidates])
        report_candidates = retained_reports(report_candidates, normalize=enrich_financial_periods)
        for frequency in ("annual", "interim", "quarterly"):
            selected = selected_reports(report_candidates, frequency)
            if selected:
                financials[frequency] = enrich_financial_periods(selected)
        result["financials"] = financials
        result["financialReportCandidates"] = report_candidates
        result["statementReportCandidates"] = statement_candidates
        incoming_candidates = (
            row.get("valuationFinancialCandidates")
            if isinstance(row.get("valuationFinancialCandidates"), list)
            else []
        )
        current_candidates = (
            result.get("valuationFinancialCandidates")
            if isinstance(result.get("valuationFinancialCandidates"), list)
            else []
        )
        if incoming_candidates:
            candidates_by_identity = {}
            for item in [*current_candidates, *incoming_candidates]:
                if not isinstance(item, Mapping):
                    continue
                candidate = {**dict(item), "frequency": item.get("frequency") or "annual"}
                if not financial_report_contract_assessment(candidate, "annual").get("eligible"):
                    continue
                report = candidate.get("reportContract") if isinstance(candidate.get("reportContract"), Mapping) else {}
                identity = _clean(report.get("observationId")) or hashlib.sha256(
                    json.dumps(candidate, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
                ).hexdigest()[:20]
                candidates_by_identity[identity] = candidate
            result["valuationFinancialCandidates"] = [
                candidates_by_identity[key] for key in sorted(candidates_by_identity)
            ]
        if row.get("financialIntegrity"):
            result["financialIntegrity"] = dict(row["financialIntegrity"])
        incoming_governance = row.get("governance") if isinstance(row.get("governance"), Mapping) else {}
        incoming_executives = incoming_governance.get("executives") if isinstance(incoming_governance.get("executives"), list) else []
        governance = result.get("governance") if isinstance(result.get("governance"), Mapping) else {}
        current_executives = governance.get("executives") if isinstance(governance.get("executives"), list) else []
        if len(incoming_executives) >= len(current_executives):
            governance = {
                **governance,
                **incoming_governance,
                "executives": [dict(item) for item in incoming_executives if isinstance(item, Mapping)],
            }
        result["governance"] = governance
        incoming_relationships = row.get("relationships") if isinstance(row.get("relationships"), Mapping) else {}
        relationships = result.get("relationships") if isinstance(result.get("relationships"), Mapping) else {}
        for relationship_type in ("affiliates", "subsidiaries"):
            current_rows = relationships.get(relationship_type) if isinstance(relationships.get(relationship_type), list) else []
            incoming_rows = incoming_relationships.get(relationship_type) if isinstance(incoming_relationships.get(relationship_type), list) else []
            by_identity = {}
            for item in [*current_rows, *incoming_rows]:
                if not isinstance(item, Mapping):
                    continue
                identity = (
                    _clean(item.get("corporateRegistrationNumber"))
                    or _clean(item.get("companyName")).lower()
                )
                if not identity:
                    continue
                previous = by_identity.get(identity) or {}
                if _clean(item.get("baseDate")) >= _clean(previous.get("baseDate")):
                    by_identity[identity] = dict(item)
            if by_identity:
                relationships[relationship_type] = sorted(
                    by_identity.values(),
                    key=lambda item: (_clean(item.get("baseDate")), _clean(item.get("companyName"))),
                    reverse=True,
                )[:20]
        result["relationships"] = relationships

    financial_integrity = dict(result.get("financialIntegrity") or {})
    if excluded_financial_periods:
        unique_exclusions = {}
        for item in excluded_financial_periods:
            key = (
                item.get("frequency"), item.get("period"), item.get("provider"),
                item.get("reason"), item.get("observationId"), item.get("sourceRowIndex"),
            )
            unique_exclusions[key] = item
        exclusions = [unique_exclusions[key] for key in sorted(unique_exclusions, key=lambda value: tuple(str(part) for part in value))]
        issues = list(financial_integrity.get("issues") or [])
        if "financial-period-contract-invalid" not in issues:
            issues.append("financial-period-contract-invalid")
        financial_integrity.update({
            "selectionVersion": FINANCIAL_PERIOD_SELECTION_VERSION,
            "excludedPeriods": exclusions,
            "issues": issues,
            "status": "checked-with-exclusions" if any(
                result.get("financials", {}).get(frequency)
                for frequency in ("annual", "interim", "quarterly")
            ) else "error",
        })
    elif financial_integrity:
        financial_integrity["selectionVersion"] = FINANCIAL_PERIOD_SELECTION_VERSION
    if financial_integrity:
        result["financialIntegrity"] = financial_integrity

    provenance_by_key = {}
    for row in valid:
        for item in row.get("provenance", []) if isinstance(row.get("provenance"), list) else []:
            if not isinstance(item, Mapping):
                continue
            key = (_clean(item.get("provider")).lower(), _clean(item.get("scope")).lower())
            if not key[0]:
                continue
            previous = provenance_by_key.get(key) or {}
            if _clean(item.get("asOf")) >= _clean(previous.get("asOf")):
                provenance_by_key[key] = dict(item)
    result["provenance"] = list(provenance_by_key.values())
    source_references = {}
    for row in valid:
        for item in row.get("sourceReferences", []) if isinstance(row.get("sourceReferences"), list) else []:
            if not isinstance(item, Mapping):
                continue
            key = (_clean(item.get("datasetId")), _clean(item.get("revisionId")))
            if key[0] and key[1]:
                source_references[key] = dict(item)
    if source_references:
        result["sourceReferences"] = [source_references[key] for key in sorted(source_references)]

    financials = result.get("financials") if isinstance(result.get("financials"), Mapping) else {}
    executives = (result.get("governance") or {}).get("executives") if isinstance(result.get("governance"), Mapping) else []
    valuation = result.get("valuation") if isinstance(result.get("valuation"), Mapping) else {}
    capital = result.get("capital") if isinstance(result.get("capital"), Mapping) else {}
    relationships = result.get("relationships") if isinstance(result.get("relationships"), Mapping) else {}
    relationship_count = sum(
        len(relationships.get(key) or [])
        for key in ("affiliates", "subsidiaries")
        if isinstance(relationships.get(key), list)
    )
    period_count = sum(len(financials.get(frequency) or []) for frequency in ("annual", "interim", "quarterly"))
    missing = []
    if not period_count:
        missing.append("financial-statements")
    if not executives and not (result.get("profile") or {}).get("ceoName"):
        missing.append("executive-governance")
    if len(valuation) < 2:
        missing.append("valuation-metrics")
    if len(capital) < 2:
        missing.append("capital-structure")
    result["coverage"] = {
        "financialPeriods": period_count,
        "executives": len(executives or []),
        "valuationFields": len(valuation),
        "capitalFields": len(capital),
        "relationshipCount": relationship_count,
        "officialSource": any(provider_priority(item.get("provider")) >= 100 for item in result["provenance"]),
        "officialCoverage": {
            "financials": any(item.get("officialSource") or provider_priority(item.get("provider")) >= 100 for frequency in ("annual", "interim", "quarterly") for item in financials.get(frequency, [])),
            "valuation": any(bool((row.get("coverage") or {}).get("officialCoverage", {}).get("valuation")) for row in valid),
        },
        "dataState": "sufficient" if period_count >= 2 and len(valuation) >= 2 else ("partial" if result["provenance"] else "unavailable"),
        "missing": missing,
    }
    revision_source = json.dumps(_revision_payload(result), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    result["factRevision"] = hashlib.sha256(revision_source.encode("utf-8")).hexdigest()[:20]
    result["materialRevision"] = _material_revision(result)
    result["materialSectionRevisions"] = _material_section_revisions(result)
    return result


def company_knowledge_by_symbol(
    external_signals: Mapping[str, object],
    symbols: Iterable[object],
) -> Dict[str, Dict[str, object]]:
    source = dict(external_signals or {}) if isinstance(external_signals, Mapping) else {}
    result = {}
    for raw_symbol in symbols or []:
        symbol = _clean(raw_symbol).upper()
        if not symbol:
            continue
        lineage = source.get("externalDataLineage") if isinstance(source.get("externalDataLineage"), Mapping) else {}
        financial_references = [
            dict(item) for item in lineage.values()
            if isinstance(item, Mapping)
            and _clean(item.get("subjectKey")).upper() == symbol
            and _clean(item.get("datasetId")) in {
                "opendart.company_facts", "opendart.xbrl_facts", "sec.company_facts",
                "public-data.kr-company-financials",
                "yfinance.fundamental", "yfinance.analyst",
            }
        ]
        payload = build_company_knowledge(
            symbol,
            overview=(source.get("companyOverviews") or {}).get(symbol, {}) if isinstance(source.get("companyOverviews"), Mapping) else {},
            yfinance=(source.get("yfinanceData") or {}).get(symbol, {}) if isinstance(source.get("yfinanceData"), Mapping) else {},
            sec_filing=(source.get("secFilings") or {}).get(symbol, {}) if isinstance(source.get("secFilings"), Mapping) else {},
            dart_disclosure=(source.get("dartDisclosures") or {}).get(symbol, {}) if isinstance(source.get("dartDisclosures"), Mapping) else {},
            dart_xbrl=(source.get("dartXbrlFacts") or {}).get(symbol, {}) if isinstance(source.get("dartXbrlFacts"), Mapping) else {},
            source_references=financial_references,
        )
        if payload:
            result[symbol] = payload
    return result


def company_prompt_context(
    external_signals: Mapping[str, object],
    symbol: object,
) -> Dict[str, object]:
    """Return the bounded company facts that may accompany an AI decision.

    The complete provider payload remains in MySQL and the bounded live ABox.
    A notification only needs the latest comparable period for each reporting
    frequency and a small governance summary. These are facts, not a Python
    investment classification; the AI prompt requires an active TypeDB company
    rule before using them as an action driver.
    """

    normalized_symbol = _clean(symbol).upper()
    groups = external_signals.get("companyKnowledge") if isinstance(external_signals, Mapping) else {}
    stored = groups.get(normalized_symbol) if isinstance(groups, Mapping) else {}
    refreshed = _current_valuation_fragment(external_signals, normalized_symbol)
    payload = merge_company_knowledge_rows(
        stored if isinstance(stored, Mapping) else {},
        refreshed,
    )
    if not payload:
        return {}

    def section(name: str, fields: Sequence[str]) -> Dict[str, object]:
        source = payload.get(name) if isinstance(payload.get(name), Mapping) else {}
        return {
            field: source.get(field)
            for field in fields
            if _nonempty(source.get(field))
        }

    financials = payload.get("financials") if isinstance(payload.get("financials"), Mapping) else {}
    latest_financials: Dict[str, List[Dict[str, object]]] = {}
    financial_fields = (
        "period",
        "periodEnd", "frequency", "comparisonBasis", "provider", "officialSource",
        "metricProvenance", "comparisonEvidence", "derivedMetricEvidence", "qualityIssues", "financialReportingVersion", "reportContract",
        "revenue",
        "revenueGrowthPct",
        "grossProfit",
        "operatingIncome",
        "pretaxIncome", "taxProvision", "interestExpense",
        "operatingIncomeGrowthPct",
        "operatingMarginPct",
        "netIncome",
        "netIncomeCommon", "basicEPS", "dilutedEPS",
        "weightedAverageSharesBasic", "weightedAverageSharesDiluted",
        "netIncomeGrowthPct",
        "netMarginPct",
        "totalAssets",
        "totalLiabilities",
        "equity",
        "debtToEquityPct",
        "cash",
        "totalDebt",
        "operatingCashFlow",
        "capitalExpenditure",
        "depreciationAmortization", "changeInWorkingCapital", "stockBasedCompensation",
        "freeCashFlow",
        "freeCashFlowGrowthPct",
        "freeCashFlowMarginPct",
        "sharesOutstanding",
        "sharesOutstandingGrowthPct",
        "issuedShares", "treasuryShares",
        "sharesGrowthPct",
    )
    for frequency in ("annual", "interim", "quarterly"):
        rows = financials.get(frequency) if isinstance(financials.get(frequency), list) else []
        latest = next((row for row in rows if isinstance(row, Mapping)), None)
        if latest:
            latest_financials[frequency] = [{
                field: latest.get(field)
                for field in financial_fields
                if _nonempty(latest.get(field))
            }]

    governance = payload.get("governance") if isinstance(payload.get("governance"), Mapping) else {}
    executives = []
    for item in governance.get("executives", []) if isinstance(governance.get("executives"), list) else []:
        if not isinstance(item, Mapping):
            continue
        row = {
            field: item.get(field)
            for field in ("name", "title", "role", "age", "yearBorn", "since", "pay")
            if _nonempty(item.get(field))
        }
        if row:
            executives.append(row)
        if len(executives) >= 5:
            break

    provenance_rows = sorted(
        (item for item in payload.get("provenance", []) if isinstance(item, Mapping)),
        key=lambda item: (provider_priority(item.get("provider")), _clean(item.get("asOf"))),
        reverse=True,
    )
    provenance = [
        {
            field: item.get(field)
            for field in ("provider", "scope", "asOf")
            if _nonempty(item.get(field))
        }
        for item in provenance_rows[:8]
    ]

    current_financials = current_financial_state(financials)
    financial_integrity = dict(payload.get("financialIntegrity") or {})
    history_issues = list(financial_integrity.get("issues") or [])
    financial_integrity["issues"] = list(current_financials.get("qualityIssues") or []) + [
        issue for issue in history_issues if isinstance(issue, str)
    ]
    financial_integrity["historyIssueCount"] = len(history_issues)
    financial_integrity["issueScope"] = "current-reporting-period-and-provider-errors"

    result = {
        "schemaVersion": payload.get("schemaVersion") or COMPANY_KNOWLEDGE_VERSION,
        "symbol": normalized_symbol,
        "companyName": payload.get("companyName") or normalized_symbol,
        "factRevision": payload.get("factRevision"),
        "materialRevision": payload.get("materialRevision"),
        "materialSectionRevisions": dict(payload.get("materialSectionRevisions") or {}),
        "financialIntegrity": financial_integrity,
        "currentFinancialState": current_financials,
        "financialEvidence": compact_financial_evidence({"symbol": normalized_symbol, "financials": financials}),
        "judgmentUse": "active-company-rule-only",
        "profile": section("profile", (
            "companyName", "ceoName", "sector", "industry", "establishedDate",
            "fiscalYearEndMonth", "marketCapitalization",
        )),
        "valuation": section("valuation", (
            "peRatio", "forwardPE", "pbr", "pegRatio", "bookValue", "trailingEPS",
            "returnOnEquity", "returnOnEquityPct", "returnOnAssets", "returnOnAssetsPct",
            "enterpriseToEbitda", "dividendYield", "dividendYieldPct", "beta",
        )),
        "latestFinancials": latest_financials,
        "governance": {
            "executiveCount": governance.get("executiveCount"),
            "executives": executives,
        },
        "ownership": section("ownership", ("institutionalOwnershipPct", "insiderOwnershipPct")),
        "capital": section("capital", ("sharesOutstanding", "floatShares", "sharesShort", "totalDebt", "cash")),
        "coverage": section("coverage", (
            "financialPeriods", "executives", "valuationFields", "capitalFields",
            "officialSource", "dataState", "missing",
        )),
        "provenance": provenance,
    }
    return {
        key: value
        for key, value in result.items()
        if _nonempty(value)
    }


def company_valuation_context(
    external_signals: Mapping[str, object],
    symbol: object,
    *,
    price_as_of: object = "",
    currency: object = "",
) -> Dict[str, object]:
    """Build a bounded display and AI contract from canonical company facts."""

    company = company_prompt_context(external_signals, symbol)
    valuation = company.get("valuation") if isinstance(company.get("valuation"), Mapping) else {}
    if not valuation:
        return {}
    latest_financials = company.get("latestFinancials") if isinstance(company.get("latestFinancials"), Mapping) else {}
    period_candidates = []
    for frequency in ("annual", "interim", "quarterly"):
        rows = latest_financials.get(frequency) if isinstance(latest_financials.get(frequency), list) else []
        row = next((item for item in rows if isinstance(item, Mapping)), None)
        if row and _clean(row.get("period")):
            period_candidates.append((_period_sort_key(row.get("period")), frequency, _clean(row.get("period"))))
    _rank, reporting_frequency, reporting_period = max(period_candidates, default=((0, ""), "", ""), key=lambda item: item[0])

    provenance = company.get("provenance") if isinstance(company.get("provenance"), list) else []
    providers = list(dict.fromkeys(
        _clean(item.get("provider"))
        for item in provenance
        if isinstance(item, Mapping) and _clean(item.get("provider"))
    ))
    providers.sort(key=provider_priority, reverse=True)
    providers = providers[:6]
    source_as_of_values = [
        _clean(item.get("asOf"))
        for item in provenance
        if isinstance(item, Mapping) and _clean(item.get("asOf"))
    ]
    coverage = company.get("coverage") if isinstance(company.get("coverage"), Mapping) else {}
    trailing_eps = optional_number(valuation.get("trailingEPS"))
    pe_ratio = optional_number(valuation.get("peRatio"))
    per_status = (
        "not-meaningful-loss"
        if trailing_eps is not None and trailing_eps < 0
        else "not-meaningful-zero-earnings" if trailing_eps == 0
        else "available" if pe_ratio is not None and pe_ratio > 0
        else "missing"
    )
    return {
        "schemaVersion": COMPANY_VALUATION_CONTEXT_VERSION,
        "symbol": _clean(symbol).upper(),
        "companyName": company.get("companyName"),
        "companyFactRevision": company.get("factRevision"),
        "companyMaterialRevision": company.get("materialRevision"),
        "decisionRole": "reference",
        "metrics": dict(valuation),
        "metricCount": len(valuation),
        "currency": _clean(currency),
        "reportingBasis": {
            "period": reporting_period,
            "frequency": reporting_frequency,
        },
        "priceAsOf": _clean(price_as_of),
        "sourceAsOf": latest_source_as_of(source_as_of_values),
        "sourceProviders": providers,
        "dataState": coverage.get("dataState") or "partial",
        "officialSource": bool(coverage.get("officialSource")),
        "missing": list(coverage.get("missing") or [])[:8],
        "perStatus": per_status,
        "judgmentUse": "active-company-valuation-rule-only",
    }


def active_company_valuation_rule_ids(rows: object) -> List[str]:
    result = []
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, Mapping):
            continue
        rule_id = _clean(item.get("ruleId") or item.get("rule_id"))
        action_group = _clean(item.get("actionGroup") or item.get("action_group")).lower()
        if not rule_id.startswith("graph.company."):
            continue
        if action_group == "valuation" or any(fragment in rule_id for fragment in COMPANY_VALUATION_RULE_ID_FRAGMENTS):
            result.append(rule_id)
    return list(dict.fromkeys(result))
