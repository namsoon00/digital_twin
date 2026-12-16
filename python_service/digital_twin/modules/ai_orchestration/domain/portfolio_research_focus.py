"""Carry one original holding question across daily reports without renewing its evidence."""
from copy import deepcopy
from datetime import timedelta, timezone

from digital_twin.modules.decisions.contracts import narrative_presentation_errors
from digital_twin.modules.news_intelligence.contracts import source_requirement_id
from .portfolio_report import digest, instant
from .question_answer import CAUSE_LABELS, outstanding_requirements
from .research_work import contract_key

LABELS = {"baseline": "추적 시작", "waiting": "새 검토 답변 대기", "updated": "검토 답변 갱신",
          "resolved": "질문 해결", "unreviewed": "첫 검토 답변 대기"}
IMPACT = {"strengthened": "강화", "weakened": "약화", "withdrawn": "철회", "unchanged": "유지", "new": "최초 의견"}


def candidates(cases, answers, account, symbol, world, cutoff=None):
    # The scoped SQL reads only kind=question. Older payloads omit this default.
    by_case = {a["caseId"]: a for a in answers}
    result = []
    for case in cases:
        contract = case.get("questionContract") or {}
        if (case.get("kind", "question") != "question" or case.get("capability") != "research"
                or any(case.get(k) != v for k, v in (("accountId", account), ("symbol", symbol), ("worldId", world)))
                or not all(contract.get(k) for k in ("target", "period", "answerCriterion"))):
            continue
        answer = by_case.get(case["caseId"]) or {}
        if case.get("status") not in {"open", "waiting", "review-needed", "blocked"} and answer.get("answerStatus") != "answered":
            continue
        question = case.get("question", "")
        gaps = outstanding_requirements(answer)
        for gap in gaps:
            gap["requirementId"] = source_requirement_id(contract, gap["requirement"])
        target = gaps[0]["requirement"] if gaps else contract["answerCriterion"]
        if (not question or len(question) > 500 or len(target) > 600
                or narrative_presentation_errors("NO_ACTION", [question, target])):
            continue
        cited = {s["factId"] for s in answer.get("sources", []) if s.get("factId") in answer.get("evidenceIds", [])}
        confirmed = [deepcopy(part) for part in (answer.get("answerParts") or {}).get("confirmed", [])
                     if part.get("text") and part.get("evidenceIds") and set(part["evidenceIds"]) <= cited]
        purpose = case.get("questionPurpose") or {}
        tasks = deepcopy(purpose.get("evidenceTasks") or [contract])
        plan = {"originalContract": deepcopy(contract), "evidenceTasks": tasks, "confirmed": confirmed, "gaps": gaps,
                "decisionRelevance": purpose.get("decisionRelevance", "")}
        if cited and not confirmed and answer.get("answer"):
            plan["reviewedAnswer"] = answer["answer"]
        fresh = False
        if cutoff and (guard := case.get("researchRepeat")) and guard.get("planned"):
            from . import research_repeat as repeat
            fresh = bool(set(repeat.materials(case)) - set(guard.get("plannedMaterials", []))
                         and repeat.planning_due(case, cutoff))
        result.append({"freshOpportunity": fresh, "caseId": case["caseId"], "contractKey": contract_key(contract), "worldId": world,
            "symbol": symbol, "question": question, "need": target, "evidencePlan": plan, "answerStatus": answer.get("answerStatus", ""),
            "reviewKey": digest(answer) if answer else "", "at": answer.get("at", ""),
            "reviewInputId": answer.get("researchReviewInputId", ""), "evidenceIds": answer.get("evidenceIds", []),
            "sources": [s for s in answer.get("sources", []) if s.get("factId") in answer.get("evidenceIds", [])],
            "impact": IMPACT.get((answer.get("judgmentImpact") or {}).get("opinionChange"), ""),
            "lastConclusion": (answer.get("judgmentImpact") or {}).get("reason", ""),
            "open": case.get("status") in {"open", "waiting", "review-needed", "blocked"}})
    return result


def select(source, previous):
    """Continue the same contract, then prefer a previously cited partial on the largest holding."""
    previous = previous or {}
    old = previous.get("researchFocus") or {}
    holdings = sorted((s for s in source["subjects"] if s["scope"] == "holding"),
                      key=lambda s: (-(s.get("position", {}).get("account_weight_pct") or 0), s["symbol"]))
    choices = []
    for rank, subject in enumerate(holdings):
        prev = next((s for s in previous.get("subjects", []) if s["symbol"] == subject["symbol"] and s["scope"] == "holding"), {})
        claim = prev.get("claims", {}).get("research", {})
        cited = {src["originalId"] for r in claim.get("refs", []) if (src := prev["sources"].get(r["sourceId"]))
                 and src["kind"] == "reviewed-research" and claim.get("reviewStatus") == "approved"}
        for row in subject.get("focusCandidates", []):
            same = all(row[k] == old.get(k) for k in ("symbol", "worldId", "caseId", "contractKey"))
            if row["answerStatus"] in {"dismissed", "answered"} or not row["open"]:
                if not (same and row["answerStatus"] == "answered" and old.get("state") != "resolved"):
                    continue
            progressed = same and row["reviewKey"] and row["reviewKey"] != old.get("reviewKey")
            ready = old.get("state") in {"waiting", "unreviewed"} and row.get("freshOpportunity")
            choices.append(((not progressed, not ready, not same, rank, row["caseId"] not in cited, row["answerStatus"] != "partial",
                             row["caseId"]), row, same, subject))
    if not choices:
        return {}
    _, row, same, subject = min(choices, key=lambda entry: entry[0])
    focus = deepcopy(row)
    focus.pop("open")
    focus["state"] = ("resolved" if focus["answerStatus"] == "answered" else "unreviewed" if not row["reviewKey"]
                      else "baseline" if not same else "waiting" if old.get("reviewKey") == row["reviewKey"] else "updated")
    def document_versions(row):
        return {(s.get("documentHash"), s.get("sourceRevision") or "") for s in row.get("sources", [])}

    versions = document_versions(focus)
    prior_versions = document_versions(old)
    focus["citedDocumentChange"] = (
        "unmeasured" if not same or not versions or not prior_versions or not all(key for key, _ in versions | prior_versions)
        else "added-or-revised" if versions - prior_versions
        else "unchanged" if versions == prior_versions else "fewer-citations")
    if (focus["citedDocumentChange"] == "added-or-revised" and old.get("lastConclusion")
            and focus.get("lastConclusion") and old["lastConclusion"] != focus["lastConclusion"]):
        focus["previousConclusion"] = old["lastConclusion"]
    focus["resolvedSincePrevious"] = focus["state"] == "resolved"
    focus["opinionChangeSincePrevious"] = (focus["impact"] if focus["state"] in {"updated", "resolved"}
                                          and focus["impact"] in {"강화", "약화", "철회"} else "")
    if same and old.get("evidencePlan") and focus.get("evidencePlan"):
        def source_versions(row):
            return {s["factId"]: (s.get("documentHash") or s["factId"], s.get("sourceRevision") or "")
                    for s in row["sources"]}
        prior_sources, current_sources = source_versions(old), source_versions(focus)
        prior_parts = {(part["text"], frozenset(prior_sources[k] for k in part["evidenceIds"]))
                       for part in old["evidencePlan"]["confirmed"]}
        prior_coverage = set(prior_sources.values())
        for part in focus["evidencePlan"]["confirmed"]:
            citations = frozenset(current_sources[k] for k in part["evidenceIds"])
            part["comparison"] = ("new-citation" if citations - prior_coverage else
                                  "retained" if (part["text"], citations) in prior_parts else "changed-explanation")
    focus["answerSetKey"] = digest(sorted(digest(a) for a in subject.get("answers", [])))
    return focus


def reusable_claim(focus, previous, selected):
    if not previous or focus.get("state") != "waiting" or focus["answerSetKey"] != previous.get("researchFocus", {}).get("answerSetKey"):
        return None
    prior = next((s for s in previous["subjects"] if s["symbol"] == focus["symbol"] and s["scope"] == "holding"), {})
    claim = prior.get("claims", {}).get("research", {})
    refs = claim.get("refs") or []
    if (claim.get("reviewStatus") != "approved" or claim.get("status") not in {"partial", "supported"}
            or not refs or any((s := selected.get(r["sourceId"])) is None or s != prior["sources"].get(r["sourceId"])
                               or s["kind"] != "reviewed-research" or s["originalId"] != focus["caseId"] for r in refs)):
        return None
    return {**deepcopy(claim), "reviewedInReport": claim.get("reviewedInReport") or previous["reportId"]}


def evidence_details(plan):
    rows = []
    def add(label, text, ids=()):
        if text and not narrative_presentation_errors("NO_ACTION", [text]):
            rows.append({"label": label, "text": text, "evidenceIds": list(ids)})
    add("질문이 중요한 이유", plan["decisionRelevance"])
    contract = plan["originalContract"]
    add("완료 기준", " · ".join(contract[k] for k in ("target", "period", "answerCriterion")))
    for task in plan["evidenceTasks"]:
        if task != contract:
            add("필요한 근거", " · ".join(task[k] for k in ("target", "period", "answerCriterion")))
    for part in plan["confirmed"]:
        add(confirmation_label(part), part["text"], part["evidenceIds"])
    add("당시 검토 답변", plan.get("reviewedAnswer", ""))
    for gap in plan["gaps"]:
        label = "보강 자료" if gap.get("role") == "supplementary" else "남은 확인"
        add(label, gap["requirement"])
        if gap.get("nextAction"):
            add(CAUSE_LABELS[gap["cause"]], gap["nextAction"])
    return rows


def confirmation_label(part):
    return {"new-citation": "이 질문에서 새로 인용한 근거로 확인", "retained": "이전과 같은 근거·설명",
            "changed-explanation": "기존 근거를 다시 검토한 내용"}.get(part.get("comparison"), "당시 확인된 사실")


def report_progress(focus, results, *, show_periods=False):
    focus = deepcopy(focus)
    focus["label"] = LABELS[focus["state"]]
    focus["researchClaimReused"] = any(s["symbol"] == focus["symbol"] and
        s["claims"]["research"].get("reviewedInReport") for s in results)
    lines = [("기존 질문 · " if show_periods else "우선 조사 · ") + focus["question"],
             "조사 진행 · " + focus["label"]]
    plan = focus.get("evidencePlan") or {}
    if plan:
        focus["evidenceDetails"] = evidence_details(plan)
    at = instant(focus["at"])
    if show_periods:
        period = (plan.get("originalContract") or {}).get("period")
        if period:
            lines.append("질문 대상 기간 · " + period)
        if at:
            day = at.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
            lines.append("마지막 답변 검토일 · " + day + " KST")
        if focus["state"] == "waiting":
            focus["summaryLines"] = [*lines, "남은 확인 · " + focus["need"]]
    if plan.get("confirmed"):
        order = {"new-citation": 0, "changed-explanation": 1}
        first = min(plan["confirmed"], key=lambda part: order.get(part.get("comparison"), 2))
        source = next(s for s in focus["sources"] if s["factId"] == first["evidenceIds"][0])
        lines.append(confirmation_label(first) + " · " + first["text"])
        if source.get("title"):
            period_label = " · 자료 기간 종료 " if show_periods else " · "
            label = source["title"] + (period_label + source["periodEnd"] if source.get("periodEnd") else "")
            extra = len(set(first["evidenceIds"])) - 1
            lines.append("인용 자료 · " + label + (f" 외 {extra}건" if extra else ""))
    if at and focus["impact"]:
        day = at.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
        lines.append(f"마지막 검토 의견 · {focus['impact']}" + ("" if show_periods else f" ({day} KST)"))
    if focus.get("previousConclusion") and len(focus["previousConclusion"]) <= 250:
        lines.append("이전 판단 · " + focus["previousConclusion"])
    if focus.get("lastConclusion") and (plan or len(focus["lastConclusion"]) <= 250):
        label = "새 근거 검토 후 판단" if focus.get("previousConclusion") else "당시 판단"
        lines.append(label + " · " + focus["lastConclusion"])
    if focus.get("citedDocumentChange") == "added-or-revised":
        lines.append("직전 답변과 비교해 새 문서 또는 개정본을 인용했습니다.")
    if focus["state"] != "resolved":
        lines.append("확인할 자료 · " + focus["need"])
        gap = next(iter(plan.get("gaps", [])), {})
        if gap.get("nextAction") and not narrative_presentation_errors("NO_ACTION", [gap["nextAction"]]):
            lines.append("다음 확인 · " + gap["nextAction"])
    wait = {"research-attempt-limit": "같은 질문의 조사 횟수 한도에 도달했습니다.",
            "unchanged-research-material": "확인 가능한 원문에 변화가 없어 추가 조사를 보류했습니다.",
            "awaiting-publication": "예정된 발표나 관측에서 새 자료가 들어오면 다시 확인합니다.",
            "not-due": "기존 조사의 다음 확인 시각을 기다립니다.",
            "source-state-unavailable": "자료 저장소를 확인할 수 없어 조사를 보류했습니다."}
    if focus.get("workStatus") in wait:
        lines.append(wait[focus["workStatus"]])
    focus["lines"] = lines
    return focus
