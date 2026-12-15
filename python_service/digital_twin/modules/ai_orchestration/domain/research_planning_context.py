"""Question-specific planning context. The original evidence stays in the case store."""
from copy import deepcopy
import json

PROMPT_VERSION = "independent-research-plan-v5-compact-question"
MAX_PROMPT_BYTES = 48 * 1024
IDENTITY = ("caseId", "accountId", "symbol", "worldId", "capability", "revision", "status", "questionContract")


def fields(value, keys):
    return {key: deepcopy(value[key]) for key in keys if key in value}


def excerpt(text, maximum):
    return str(text or "").encode()[:maximum].decode("utf-8", errors="ignore")


def texts(values, limit, width=320):
    return list(dict.fromkeys(excerpt(x, width) for x in values if isinstance(x, str) and x))[:limit]


def compact_case(case, due):
    base = {**fields(case, IDENTITY), "planDue": due}
    if not due:
        return base  # A known, identical contract may be a merge target.
    answer = case.get("latestSourceAnswer") or {}
    review = case.get("questionAssessment") or {}
    progress = case.get("evidenceProgress") or {}
    resolution = case.get("answerResolution") or {}
    returned = (case.get("lastResearch") or {}).get("result") or {}
    plan = case.get("researchPlan") or {}
    purpose = case.get("questionPurpose") or {}
    recovery = returned.get("sourceRecovery") or {}
    confirmed = texts((x.get("text") for x in (review.get("answerParts") or {}).get("confirmed", [])), 3)
    failed_routes = {}
    for issue in recovery.get("issues", []):
        route = {key: excerpt(issue[key], 96) for key in ("cause", "code", "host", "planningAction") if key in issue}
        failed_routes[json.dumps(route, sort_keys=True)] = route
    previous = fields(plan, ("action",))
    for key in ("reason", "resumeWhen"):
        if isinstance(plan.get(key), str):
            previous[key] = excerpt(plan[key], 320)
    source_limits = {"evidenceId": 192, "title": 150, "publishedAt": 40, "periodEnd": 40, "provider": 48, "sourceType": 48}
    sources = [{key: excerpt(s[key], limit) for key, limit in source_limits.items() if key in s}
               for s in (review.get("sources") or answer.get("sources") or [])[:4]]
    base.update(question=excerpt(case.get("question"), 640), **fields(case, ("researchRequest", "researchAttempts",
        "sourceFollowUpOpportunity", "sourceRouteOpportunity")))
    base["missingRequirements"] = texts(
        [x for record in (review, progress, resolution, answer) for x in (record.get("missingRequirements") or [])], 8)
    if answer or review:
        text = review.get("answer") or answer.get("text") or ""
        base["knownAnswer"] = {"status": review.get("status") or answer.get("status"),
                               "confirmed": confirmed or texts([text], 1, 600), "sources": sources}
    if previous:
        base["previousPlan"] = previous
    if failed_routes:
        base["attemptedRoutes"] = list(failed_routes.values())[-6:]
    if returned.get("stopReason"):
        base["lastStopReason"] = excerpt(returned["stopReason"], 120)
    if purpose:
        base["questionPurpose"] = {"decisionRelevance": excerpt(purpose.get("decisionRelevance"), 320),
            "evidenceTasks": [{key: excerpt(task[key], 160) for key in ("target", "period", "answerCriterion") if key in task}
                              for task in purpose.get("evidenceTasks", [])[:3]]}
    return base


def select(cases):
    due = [case for case in cases if case.get("planDue")][:5]
    contracts = [case["questionContract"] for case in due if case.get("questionContract")]
    merge_targets = [case for case in cases if not case.get("planDue") and case.get("questionContract") in contracts]
    return ([compact_case(case, True) for case in due]
            + [compact_case(case, False) for case in merge_targets[:5 - len(due)]])
