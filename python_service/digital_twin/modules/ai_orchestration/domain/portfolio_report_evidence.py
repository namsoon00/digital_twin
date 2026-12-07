"""Server-issued citations for the exact scalars supplied to the report author."""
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
    if kind.startswith("company-report:"):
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
    for part in path.split("."):
        if isinstance(value, dict):
            details.update({key: value[key] for key in CONTEXT_FIELDS if key in value and value[key] not in (None, "")})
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


def briefing(row):
    claims = row["claims"]
    research = claims["research"]
    risk = claims["risks"]
    sources = row["sources"]
    facts = dict.fromkeys((ref["sourceId"], ref["field"]) for k in ("research", "value", "business", "portfolio")
                          for ref in claims[k]["refs"] if sources[ref["sourceId"]]["kind"] in
                          {"position", "reviewed-research", "company-report:recentFinancials", "company-report:annualFinancials"})
    evidence = []
    for source_id, path in list(facts)[:2]:
        source = sources[source_id]
        label = next((label for key, label, _ in citation_fields(source) if key == path), path)
        if path in POSITION_FIELDS:
            label = {"account_weight_pct": "계좌 비중 (%)", "account_value_krw": "원화 평가액"}.get(path, "계좌 스냅샷")
        detail = context(source["data"], path)
        unit = "%" if path.endswith("changePct") else detail.get("currency", "") if path.startswith("metrics.") else ""
        period = detail.get("previousPeriod" if path.endswith("previousValue") else "period", "")
        evidence.append({"sourceId": source_id, "field": path, "label": label, "period": period, "unit": unit,
                         "asOf": source["asOf"], "value": field(source["data"], path)})
    change = research["text"] if research["reviewStatus"] == "approved" and research["status"] != "unknown" else "이전 판단이 달라졌는지 확인하지 못했습니다."
    next_check = (risk["text"] if risk["reviewStatus"] == "approved" and risk["status"] != "unknown" else
                  next((missing for key in ("value", "business", "research") for missing in claims[key]["missing"]
                        if claims[key]["reviewStatus"] == "approved"), "공시의 실적·현금흐름과 기존 질문의 미확인 항목을 대조합니다."))
    return {"symbol": row["symbol"], "name": row["name"], "weightPct": row.get("position", {}).get("account_weight_pct"),
            "change": change, "nextCheck": next_check, "evidence": evidence}



def company_highlights(subjects):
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
            result.append({"symbol": subject["symbol"], "dimension": dimension})
            break
        if len(result) == 3:
            break
    return result
