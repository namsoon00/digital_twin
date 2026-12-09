"""Check a new report against its frozen evidence and the last saved analysis."""
from .portfolio_analysis import field
from .portfolio_report import instant, known
from .portfolio_report_batch import shared_market
from .portfolio_report_evidence import context
from .portfolio_report_evidence import statement_citation, validate_statement_claim
from digital_twin.modules.news_intelligence.contracts import STATEMENT_PERIOD_POLICY


def _citations(subject, claim, cutoff):
    for ref in claim.get("refs", []):
        source = subject["sources"].get(ref["sourceId"])
        if not source or not known(source.get("asOf"), cutoff):
            continue
        if source["symbol"] != subject["symbol"] and (
            subject["symbol"] not in source.get("publicMarketFor", []) or not shared_market(source)
        ):
            continue
        try:
            value = field(source["data"], ref["field"])
            details = context(source["data"], ref["field"])
        except (ValueError, KeyError, IndexError):
            continue
        yield source, ref["field"], value, details


def _reviewed(claim):
    return claim.get("reviewStatus") == "approved" and claim.get("status") in {"supported", "partial"}


def _financial(citation, cutoff):
    source, path, value, details = citation
    if not source["kind"].startswith("company-report:") or type(value) not in (int, float):
        return False
    if source["kind"] == "company-report:statements":
        try:
            statement_citation(source, path)
        except ValueError:
            return False
        return True
    period = details.get("previousPeriod") if path.endswith("previousValue") else details.get("period")
    published = details.get("publishedAt")
    return bool(
        (details.get("sourceDocumentId") or details.get("sourceUrl"))
        and known(period, cutoff)
        and (not published or known(published, cutoff))
        and (path.endswith("changePct") or details.get("unit") or details.get("currency"))
    )


def _holding(subject, previous, prior_created_at, cutoff):
    claims = subject["claims"]
    evidence = {}
    for dimension in ("business", "value", "portfolio", "research", "risks"):
        claim = claims.get(dimension, {})
        evidence[dimension] = list(_citations(subject, claim, cutoff)) if _reviewed(claim) else []
    research = claims.get("research", {})
    prior_research = (previous or {}).get("claims", {}).get("research", {})
    comparison = "no-prior-review"
    if _reviewed(prior_research) and _reviewed(research):
        comparison = "same-text" if prior_research["text"] == research["text"] else "changed-text"
    has_impact = any(
        source["kind"] == "reviewed-research"
        and path.startswith("judgmentImpact.")
        and source["data"].get("judgmentImpact", {}).get("effect")
        and source["data"]["judgmentImpact"].get("reason")
        for source, path, _, _ in evidence["research"]
    )
    has_new_answer = bool(instant(prior_created_at) and any(
        source["kind"] == "reviewed-research" and instant(source["asOf"]) > instant(prior_created_at)
        for source, _, _, _ in evidence["research"]
    ))
    financial = {dimension: any(_financial(citation, cutoff) for citation in evidence[dimension])
                 for dimension in ("business", "value")}
    position = subject.get("position", {}).get("account_weight_pct")
    weight = type(position) in (int, float) and any(
        source["kind"] == "position" and path == "account_weight_pct" and position == value
        for source, path, value, _ in evidence["portfolio"]
    )
    return {"symbol": subject["symbol"], "comparison": comparison, "reviewedResearchImpact": has_impact,
            "newReviewedAnswerCited": has_new_answer, "datedBusinessEvidence": financial["business"],
            "datedValuationEvidence": financial["value"], "weightBacked": weight,
            "nextCheck": "reviewed-narrative" if evidence["risks"] else "missing"}


def review_new_report(report, previous=None):
    previous = previous if previous and previous["accountId"] == report["accountId"] else None
    previous_subjects = {row["symbol"]: row for row in previous["subjects"]} if previous else {}
    prior_created_at = previous["createdAt"] if previous else None
    holdings = [
        _holding(row, previous_subjects.get(row["symbol"]), prior_created_at, report["createdAt"])
        for row in report["subjects"] if row["scope"] == "holding"
    ]
    overall = report["overall"]
    focus = report.get("researchFocus") or {}
    trace = {}
    if report.get("financialPeriodPolicy") == STATEMENT_PERIOD_POLICY:
        cutoff = report.get("analysisStartedAt") or report["createdAt"]
        for subject in report["subjects"]:
            for dimension, claim in subject["claims"].items():
                if _reviewed(claim):
                    validate_statement_claim(dimension, claim, subject["sources"], cutoff=cutoff)
        for dimension, claim in overall.items():
            if _reviewed(claim):
                validate_statement_claim(dimension, claim, report["overallSources"], synthesis=True, cutoff=cutoff)
        trace["financialPeriodPolicy"] = STATEMENT_PERIOD_POLICY
    if plan := focus.get("evidencePlan"):
        sources = {s["factId"] for s in focus["sources"] if s.get("sourceUrl") or s.get("documentHash")
                   or (s.get("reportObservationId") and s.get("evidenceId"))}
        confirmed = plan["confirmed"]
        trace["questionEvidence"] = {"caseId": focus["caseId"], "confirmedParts": len(confirmed),
            "traceableParts": sum(bool(part["evidenceIds"]) and set(part["evidenceIds"]) <= sources for part in confirmed),
            "outstanding": len(plan["gaps"]), "withNextAction": sum(bool(gap.get("nextAction")) for gap in plan["gaps"]),
            "reviewedImpactRecorded": bool(focus.get("reviewInputId") and focus.get("lastConclusion"))}
    return {"version": "portfolio-report-quality-v1", "priorReportCreatedAt": prior_created_at,
            **trace, "holdings": holdings, "overallSections": len(overall),
            "overallSectionsReviewed": sum(_reviewed(claim) for claim in overall.values())}
