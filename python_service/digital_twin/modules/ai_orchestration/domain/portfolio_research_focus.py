"""Carry one original holding question across daily reports without renewing its evidence."""
from copy import deepcopy
from datetime import timedelta, timezone

from digital_twin.modules.decisions.contracts import narrative_presentation_errors
from .portfolio_report import digest, instant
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
        missing = next((v for v in answer.get("missingRequirements", []) if isinstance(v, str) and v), "")
        target = missing or contract["answerCriterion"]
        if (not question or max(len(question), len(target)) > 500
                or narrative_presentation_errors("NO_ACTION", [question, target])):
            continue
        fresh = False
        if cutoff and (guard := case.get("researchRepeat")) and guard.get("planned"):
            from . import research_repeat as repeat
            fresh = bool(set(repeat.materials(case)) - set(guard.get("plannedMaterials", []))
                         and repeat.planning_due(case, cutoff))
        result.append({"freshOpportunity": fresh, "caseId": case["caseId"], "contractKey": contract_key(contract), "worldId": world,
            "symbol": symbol, "question": question, "need": target, "answerStatus": answer.get("answerStatus", ""),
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
    hashes = {s.get("documentHash") for s in focus["sources"]}
    prior_hashes = {s.get("documentHash") for s in old.get("sources", [])}
    focus["citedDocumentChange"] = ("unmeasured" if not same or not hashes or not prior_hashes or not all(hashes | prior_hashes)
                                    else "added-or-revised" if hashes - prior_hashes
                                    else "unchanged" if hashes == prior_hashes else "fewer-citations")
    focus["resolvedSincePrevious"] = focus["state"] == "resolved"
    focus["opinionChangeSincePrevious"] = (focus["impact"] if focus["state"] in {"updated", "resolved"}
                                          and focus["impact"] in {"강화", "약화", "철회"} else "")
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


def report_progress(focus, results):
    focus = deepcopy(focus)
    focus["label"] = LABELS[focus["state"]]
    focus["researchClaimReused"] = any(s["symbol"] == focus["symbol"] and
        s["claims"]["research"].get("reviewedInReport") for s in results)
    lines = ["우선 조사 · " + focus["question"], "조사 진행 · " + focus["label"]]
    at = instant(focus["at"])
    if at and focus["impact"]:
        day = at.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
        lines.append(f"마지막 검토 의견 · {focus['impact']} ({day} KST)")
    if focus.get("lastConclusion") and len(focus["lastConclusion"]) <= 250:
        lines.append("당시 판단 · " + focus["lastConclusion"])
    if focus.get("citedDocumentChange") == "added-or-revised":
        lines.append("직전 검토 답변에 없던 문서 본문이 인용됐습니다.")
    if focus["state"] != "resolved":
        lines.append("확인할 자료 · " + focus["need"])
    wait = {"research-attempt-limit": "같은 질문의 조사 횟수 한도에 도달했습니다.",
            "unchanged-research-material": "확인 가능한 원문에 변화가 없어 추가 조사를 보류했습니다.",
            "not-due": "기존 조사의 다음 확인 시각을 기다립니다.",
            "source-state-unavailable": "자료 저장소를 확인할 수 없어 조사를 보류했습니다."}
    if focus.get("workStatus") in wait:
        lines.append(wait[focus["workStatus"]])
    focus["lines"] = lines
    return focus
