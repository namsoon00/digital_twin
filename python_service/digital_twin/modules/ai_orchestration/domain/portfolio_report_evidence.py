"""Server-issued citations for the exact scalars supplied to the report author."""
import re

from digital_twin.modules.news_intelligence.contracts import STATEMENT_PERIOD_POLICY, statement_calculation, statement_numeric_eligible
from .portfolio_analysis import field


POSITION_FIELDS = ("account_weight_pct", "account_value_krw", "account_value_basis", "portfolio_total_krw",
                   "quantity", "average_price", "current_price", "currency", "market", "valuation_fx_state")
FACT_FIELDS = ("currentPrice", "previousClose", "priceChangeRate", "changeRate", "ma20", "ma60", "ma20Slope", "ma60Slope",
               "volumeRatio", "positionAccountWeight", "profitLossRate", "value", "rate", "sector", "industry",
               "expectedEPS", "fairValue", "marketCap", "change24h", "relativeReturnPct", "label", "summary", "title",
               "text", "historicalDocumentReference.text", "questionSourceReference.text")
CONTEXT_FIELDS = ("period", "periodStart", "publishedAt", "currency", "unit", "frequency", "durationBasis", "scope",
                  "sourceDocumentId", "sourceUrl", "provider", "official", "derived", "basis", "previousPeriod", "currentPeriod",
                  "sourceAsOf", "sourceTimestampPresent", "sourceTimestampState", "freshnessStatus", "freshnessReferenceState",
                  "judgementEvidenceUsable", "valuationDecisionEligible", "admission", "governance", "reviewStatus", "status",
                  "answerStatus", "missingRequirements", "omittedMissingRequirements", "authority", "currentValidity",
                  "question", "weight_basis", "source_as_of", "freshness_status", "valuation_fx_state", "account_value_basis", "evidence")
STATEMENT_CONTEXT = ("periodEnd", "accountingStandard", "statementMetricId", "statementState", "statementDisplay",
                     "sourceClass", "documentRevision", "correctsSourceDocumentId", "selectionIssues", "operation", "operands",
                     "key", "sourceMetric", "contextId", "instanceHash")
FINANCIAL_LANGUAGE = re.compile(r"재무|실적|이익|매출|수익성|현금흐름|현금 전환|배율|증감률|차입|부채|자기자본|EPS|FCF", re.I)
COMPARISON_LANGUAGE = re.compile(r"증가|감소|증감|개선|악화|늘었|줄었|성장률|대비|전년|전분기|마진|이익률|전환율|비율|배율|상승|하락")
DIRECTION = (
    (re.compile(r"증가|늘었|상승|성장|개선"), 1),
    (re.compile(r"감소|줄었|하락|둔화|악화"), -1),
)


def compact_answer(answer):
    # Keep exact clauses with their original qualification; skip a long clause
    # rather than changing the answer by cutting it at a byte boundary.
    result = {k: answer[k] for k in ("caseId", "question", "at", "answerStatus", "authority", "currentValidity",
        "researchReviewInputId") if k in answer}
    result["missingRequirements"] = [text for text in answer.get("missingRequirements", [])[:2] if isinstance(text, str) and len(text.encode()) <= 450]
    result["omittedMissingRequirements"] = len(answer.get("missingRequirements", [])) - len(result["missingRequirements"])
    result["sources"] = answer.get("sources", [])[:2]
    text = answer.get("answer", "")
    if isinstance(text, str) and len(text.encode()) <= 1300:
        result["answer"] = text
    parts = (answer.get("answerParts") or {}).get("confirmed") or []
    result["confirmed"] = [{k: part[k] for k in ("text", "evidenceIds") if k in part} for part in parts
                          if isinstance(part.get("text"), str) and len(part["text"].encode()) <= 650][:1]
    impact = answer.get("judgmentImpact") or {}
    result["judgmentImpact"] = {k: impact[k] for k in ("effect", "evidenceRelation", "reason") if isinstance(impact.get(k), str)
                                and len(impact[k].encode()) <= 550}
    return result


def citation_fields(record):
    """Readable names and paths stay in code; the model receives only IDs."""
    kind, data = record["kind"], record["data"]
    if kind == "company-report:statements":
        candidates = [(f"{group}.{i}.value", row.get("label") or row["key"])
                      for group in ("metrics", "calculations") for i, row in enumerate(data[group])
                      if group == "calculations" or row["statementState"] == "confirmed"]
    elif kind.startswith("company-report:"):
        candidates = [(f"metrics.{i}.{suffix}", (m.get("label") or m["key"]) + amount)
                      for i, m in enumerate(data.get("metrics", [])) for suffix, amount in
                      (("value", ""), ("comparison.previousValue", " · 비교 기간 값"), ("comparison.changePct", " · 변화율"))]
    elif kind == "reviewed-research":
        candidates = [(key, label) for key, label in (("answer", "검토된 답변"), ("confirmed.0.text", "확인된 답변 일부"),
            ("judgmentImpact.effect", "이전 의견에 미친 영향"), ("judgmentImpact.reason", "이전 의견에 미친 영향의 근거"),
            ("judgmentImpact.evidenceRelation", "검토된 근거와 의견의 관계"))]
    elif kind == "position":
        candidates = [(k, k) for k in POSITION_FIELDS]
    elif kind == "reviewed-report-section":
        candidates = [("position." + k, k) for k in POSITION_FIELDS] + [(f"claims.{k}.text", k) for k in data.get("claims", {})]
    else:
        candidates = [(k, k) for k in FACT_FIELDS + ("hypothesis", "counterEvidence")]
    result = []
    for path, label in candidates:
        try:
            value = field(data, path)
        except ValueError:
            continue
        if not isinstance(value, str) or len(value.encode()) <= 1500:
            result.append((path, label, value))
    return result


def context(data, path):
    value, details = data, {}
    fields = (*CONTEXT_FIELDS, *STATEMENT_CONTEXT) if data.get("financialPeriodPolicy") == STATEMENT_PERIOD_POLICY else CONTEXT_FIELDS
    for part in path.split("."):
        if isinstance(value, dict):
            details.update({key: value[key] for key in fields if key in value and value[key] not in (None, "")})
            value = value[part]
        else:
            value = value[int(part)]
    return details


def synthesis_witness(record, reference):
    path = reference["field"]
    detail = context(record["data"], path)
    if record["kind"] == "reviewed-research":
        impact = record["data"].get("judgmentImpact", {})
        if impact:
            detail["judgmentImpact"] = impact
    label = next((label for key, label, _ in citation_fields(record) if key == path), path)
    return {**reference, "label": label, "context": detail}


def citation_catalog(data):
    evidence, references = [], {}
    for source_id, record in sorted(data["selectedSources"].items()):
        fields, contexts = [], []
        for path, label, value in citation_fields(record):
            key = "F" + str(len(references) + 1)
            references[key] = {"sourceId": source_id, "field": path}
            detail = context(record["data"], path)
            if detail not in contexts:
                contexts.append(detail)
            fields.append([key, label, value, contexts.index(detail)])
        if fields:
            evidence.append({"symbol": record["symbol"], "kind": record["kind"], "asOf": record["asOf"],
                             "appliesTo": record.get("publicMarketFor", []), "fields": fields, "contexts": contexts})
    return {"columns": ["근거 ID", "항목", "값", "자료 설명 번호(0부터)"], "sources": evidence}, references


def validate_priority_citations(symbol, dimension, claim, data):
    if claim["status"] == "unknown":
        return
    sources = data["selectedSources"]
    own = [src for src in sources.values() if src["symbol"] == symbol]
    cited = [(sources[ref["sourceId"]], ref["field"]) for ref in claim["refs"]]
    focus = data.get("holdingQuestion") or {}
    if dimension == "research" and focus.get("symbol") == symbol and not any(
            src["kind"] == "reviewed-research" and src["originalId"] == focus["caseId"] for src, _ in cited):
        raise ValueError("priority research requires this question's reviewed answer")
    if dimension == "research" and not any(src["kind"] == "reviewed-research" for src, _ in cited):
        raise ValueError("report research claim requires reviewed answer")
    if dimension in {"business", "value"} and any(src["kind"].startswith("company-report:") for src in own):
        valuation = {"graph:valuation-input-bundle", "graph:valuation-assessment"} if dimension == "value" else set()
        if not any(src["kind"].startswith("company-report:") or src["kind"] in valuation for src, _ in cited):
            raise ValueError("report company claim requires available filing or valuation evidence")
    if dimension == "portfolio" and any(src["kind"] == "position" and "account_weight_pct" in src["data"] for src in own):
        if not any(src["kind"] == "position" and path == "account_weight_pct" for src, path in cited):
            raise ValueError("report holding claim requires a verified weight")


def statement_citation(record, path):
    if record["kind"] != "company-report:statements":
        return None
    target = re.fullmatch(r"(metrics|calculations)\.(0|[1-9]\d*)\.value", path)
    if not target:
        raise ValueError("invalid statement citation")
    rows = record["data"].get(target[1], [])
    index = int(target[2])
    if index >= len(rows):
        raise ValueError("invalid statement index")
    row = rows[index]
    if target[1] == "metrics":
        if row.get("statementState") != "confirmed" or row.get("selectionIssues") or not row.get("statementMetricId"):
            raise ValueError("statement citation is unconfirmed")
    else:
        verify_calculation(row)
    return row


def statement_link_detail(record, path):
    if record["kind"] == "company-report:statements":
        row = statement_citation(record, path)
        operands = row.get("operands") or [row]
        return {"text": row["statementDisplay"], "url": row.get("sourceUrl") or operands[0].get("sourceUrl", ""),
                "publications": list(dict.fromkeys(x["publishedAt"] for x in operands if x.get("publishedAt")))}
    if record["kind"] == "reviewed-report-section" and path.startswith("claims."):
        witnesses = record["data"]["claims"][path.split(".")[1]].get("evidence", [])
        labels = [w["context"]["statementDisplay"] for w in witnesses
                  if w.get("context", {}).get("statementDisplay")]
        return {"text": " / ".join(dict.fromkeys(labels)), "url": ""}
    return {"text": "", "url": ""}


def verify_calculation(row):
    operands = row.get("operands", [])
    result = statement_calculation(row.get("operation"), *operands) if len(operands) == 2 else None
    if not result or result["value"] != row.get("value") or row.get("unit") != "%":
        raise ValueError("statement calculation does not match operands")


def validate_statement_claim(dimension, claim, records, *, synthesis=False, cutoff=""):
    if claim["status"] == "unknown":
        return
    evidence = []
    for ref in claim["refs"]:
        source = records[ref["sourceId"]]
        path = ref["field"]
        if source["kind"] == "company-report:statements":
            evidence.append(statement_citation(source, path))
        elif synthesis and source["kind"] == "reviewed-report-section" and path.startswith("claims."):
            prior = source["data"]["claims"][path.split(".")[1]]
            for witness in prior.get("evidence", []):
                if witness.get("kind") != "company-report:statements":
                    continue
                row = {**witness["context"], "value": witness["value"]}
                if row.get("operation"):
                    verify_calculation(row)
                elif row.get("statementState") != "confirmed" or row.get("selectionIssues"):
                    raise ValueError("unconfirmed statement in synthesis")
                evidence.append(row)
    financial_text = bool(FINANCIAL_LANGUAGE.search(claim["text"]))
    if financial_text and not evidence:
        raise ValueError("financial claim lacks confirmed statement evidence")
    if cutoff and any(not statement_numeric_eligible(operand, cutoff)
                      for row in evidence for operand in (row.get("operands") or [row])):
        raise ValueError("statement publication or dimensions not valid at report cutoff")
    if (financial_text or (evidence and dimension in {"business", "value"})) and COMPARISON_LANGUAGE.search(claim["text"]):
        operations = {row.get("operation") for row in evidence}
        named = {
            "영업이익률": "operatingMargin", "순이익률": "netMargin", "현금 전환율": "cashConversion",
            "잉여현금흐름률": "freeCashFlowMargin", "전년": "yearOverYear",
        }
        required = {operation for term, operation in named.items() if term in claim["text"]}
        if ("전분기" in claim["text"] or not (operations - {None}) or not required <= operations):
            raise ValueError("financial comparison requires server calculation")
        directions = {sign for pattern, sign in DIRECTION if pattern.search(claim["text"])}
        if directions:
            names = (("잉여현금흐름", "freeCashFlow"), ("영업현금흐름", "operatingCashFlow"), ("매출", "revenue"),
                     ("영업이익", "operatingIncome"), ("순이익", "netIncome"), ("차입", "totalDebt"), ("부채", "totalLiabilities"))
            metrics = {metric for name, metric in names if name in claim["text"]}
            matching = {row["operands"][0]["key"] for row in evidence
                        if row.get("operation") == "yearOverYear"
                        and directions == {1 if row["value"] > 0 else -1 if row["value"] < 0 else 0}}
            if not matching or not metrics or not metrics <= matching:
                raise ValueError("financial direction does not match server comparison")


def briefing(row):
    claims = row["claims"]
    research = claims["research"]
    risk = claims["risks"]
    sources = row["sources"]
    facts = dict.fromkeys((ref["sourceId"], ref["field"]) for k in ("research", "value", "business", "portfolio")
                          for ref in claims[k]["refs"] if sources[ref["sourceId"]]["kind"] in
                          {"position", "reviewed-research", "company-report:recentFinancials", "company-report:annualFinancials",
                           "company-report:statements"})
    evidence = []
    for source_id, path in list(facts)[:2]:
        source = sources[source_id]
        label = next((label for key, label, _ in citation_fields(source) if key == path), path)
        if path in POSITION_FIELDS:
            label = {"account_weight_pct": "계좌 비중 (%)", "account_value_krw": "원화 평가액"}.get(path, "계좌 스냅샷")
        detail = context(source["data"], path)
        unit = "%" if path.endswith("changePct") else detail.get("currency", "") if path.startswith("metrics.") else ""
        period = detail.get("previousPeriod" if path.endswith("previousValue") else "period", "")
        if detail.get("statementDisplay"):
            unit = detail.get("unit", "")
            period = detail.get("periodEnd", "")
        evidence.append({"sourceId": source_id, "field": path, "label": label, "period": period, "unit": unit,
                         "asOf": source["asOf"], "value": field(source["data"], path),
                         **({"statementDisplay": detail["statementDisplay"]} if detail.get("statementDisplay") else {})})
    change = research["text"] if research["reviewStatus"] == "approved" and research["status"] != "unknown" else "이전 판단이 달라졌는지 확인하지 못했습니다."
    next_check = (risk["text"] if risk["reviewStatus"] == "approved" and risk["status"] != "unknown" else
                  next((missing for key in ("value", "business", "research") for missing in claims[key]["missing"]
                        if claims[key]["reviewStatus"] == "approved"), "공시의 실적·현금흐름과 기존 질문의 미확인 항목을 대조합니다."))
    return {"symbol": row["symbol"], "name": row["name"], "weightPct": row.get("position", {}).get("account_weight_pct"),
            "change": change, "nextCheck": next_check, "evidence": evidence,
            **({"statementAvailability": row["sourceCoverage"]["statementAvailability"]}
               if "statementAvailability" in row.get("sourceCoverage", {}) else {})}



def cited_periods(subject, claim):
    durations = {"quarterly": "단일 분기", "year-to-date": "누적", "annual": "연간", "instant": "기말 잔액"}
    labels = {}
    for ref in claim["refs"]:
        row = statement_citation(subject["sources"][ref["sourceId"]], ref["field"])
        if not row:
            continue
        for index, operand in enumerate(row.get("operands") or [row]):
            end, duration = operand.get("periodEnd"), durations.get(operand.get("durationBasis"))
            if end and duration:
                comparison = row.get("operation") == "yearOverYear" and index == 1
                labels[(end, duration, comparison)] = f"{end} 종료 ({'전년 비교 · ' if comparison else ''}{duration})"
    return [labels[key] for key in sorted(labels, reverse=True)]


def company_highlights(subjects, *, show_periods=False):
    """A bounded index into approved company findings, never a portfolio conclusion."""
    result = []
    for subject in sorted(subjects, key=lambda s: s["scope"] != "holding"):
        for dimension in ("business", "value"):
            claim = subject["claims"][dimension]
            if claim.get("reviewStatus") != "approved" or claim["status"] not in {"supported", "partial"}:
                continue
            refs = [subject["sources"][r["sourceId"]] for r in claim["refs"]]
            if not any(r["symbol"] == subject["symbol"] and (r["kind"].startswith("company-report:")
                       or r["kind"] in {"graph:valuation-input-bundle", "graph:valuation-assessment"}) for r in refs):
                continue
            highlight = {"symbol": subject["symbol"], "dimension": dimension}
            if show_periods:
                highlight["statementPeriods"] = cited_periods(subject, claim)
            result.append(highlight)
            break
        if len(result) == 3:
            break
    return result
