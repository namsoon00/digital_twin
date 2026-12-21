"""Register prospective, bounded unit trades from independent RuleBox opinions."""

from datetime import timedelta
from zoneinfo import ZoneInfo

from digital_twin.modules.market_data.contracts import source_session_observation
from .price_recovery_paper import MARKETS, HOLDING_WINDOW, QUOTE_WINDOW, clock, utc, usable_quote, study_identity

KIND = "rulebox-opinion-paper"
PROTOCOL = "rulebox-opinion-paper-v1"
EVENT = "investment.rulebox_opinion_recorded"
COST_BPS = 25


def plan_from_event(event):
    """One unit trial per release/symbol/session/action; no repeated poll fills."""
    value = event.payload
    opinion = value.get("opinion") or {}
    action, market = opinion.get("action"), opinion.get("market")
    variant = opinion.get("paperVariant") or "composed"
    known = clock(event.occurred_at)
    if (event.name != EVENT or opinion.get("paperProtocol") != PROTOCOL
            or (variant, opinion.get("state")) not in {("composed", "selected"), ("candidate-baseline", "candidate-baseline")}
            or opinion.get("paperEligible") is not True
            or opinion.get("orderAuthorized") is not False or action not in {"BUY", "ADD", "TRIM", "SELL"}
            or market not in MARKETS or known is None or not all(value.get(k) for k in
                ("deploymentId", "releaseFingerprint", "subjectCaseId", "candidateFingerprint"))
            or not all(opinion.get(k) for k in ("accountId", "symbol", "worldId", "sourceAboxSnapshotId", "inferenceGenerationId"))):
        return {}
    deadline = clock(opinion.get("validUntil"))
    if deadline is None or known > deadline:
        return {}
    close = known + HOLDING_WINDOW + QUOTE_WINDOW
    session = known.astimezone(ZoneInfo(MARKETS[market])).date().isoformat()
    if (source_session_observation(market, utc(known), utc(known)).get("marketSession") != "regular"
            or source_session_observation(market, utc(close), utc(close)).get("marketSession") != "regular"
            or session != close.astimezone(ZoneInfo(MARKETS[market])).date().isoformat()):
        return {}
    study = {"protocol": PROTOCOL, "mode": "rulebox-opinion", "market": market,
        "accountId": opinion["accountId"], "symbol": opinion["symbol"], "worldId": opinion["worldId"],
        "deploymentId": value["deploymentId"], "releaseFingerprint": value["releaseFingerprint"],
        "subjectCaseId": value["subjectCaseId"], "candidateFingerprint": value["candidateFingerprint"],
        "sourceAboxSnapshotId": opinion["sourceAboxSnapshotId"], "inferenceGenerationId": opinion["inferenceGenerationId"],
        "action": action, "paperVariant": variant, "startDate": session, "endDate": session, "knownAt": utc(known),
        "exitAt": utc(known + HOLDING_WINDOW), "runNotBefore": utc(close), "costBpsPerSide": COST_BPS,
        "opinion": opinion}
    identity = {k: study[k] for k in ("protocol", "accountId", "symbol", "worldId", "deploymentId", "startDate", "action")}
    if variant == "candidate-baseline":
        identity["paperVariant"] = variant
    study["studyId"] = study_identity(identity)
    return study


def settle_opinion(study, observations):
    """Buy then sell, or sell a held unit then repurchase, compared with no action."""
    known, exit_at = clock(study["knownAt"]), clock(study["exitAt"])
    entry_deadline = min(known + QUOTE_WINDOW, clock(study["opinion"]["validUntil"]))
    quotes = sorted((q for row in observations if (q := usable_quote(row, study, study["startDate"]))),
                    key=lambda q: (clock(q["availableAt"]), clock(q["sourceAsOf"]), q["bucketAt"]))
    first = next((q for q in quotes if known < clock(q["sourceAsOf"]) and clock(q["availableAt"]) <= entry_deadline), None)
    last = next((q for q in quotes if exit_at < clock(q["sourceAsOf"]) and clock(q["availableAt"]) <= exit_at + QUOTE_WINDOW), None)
    result = {"status": "unfilled" if not first else "unmeasurable" if not last else "closed",
        "study": study, "eligibleQuoteCount": len(quotes), "decisionEligibility": "research-only",
        "orderAuthorized": False, "entry": first, "exit": last, "netAdvantagePct": None}
    if not first or not last:
        return result
    if first["provider"] != last["provider"]:
        return {**result, "status": "unmeasurable", "reason": "quote-provider-mismatch"}
    cost = study["costBpsPerSide"] / 10000
    buy = study["action"] in {"BUY", "ADD"}
    # Each trial uses a single unit and a common entry-price denominator.
    # A reduction compares simulated cash/reacquisition with retaining that unit.
    cash_delta = (last["price"] * (1 - cost) - first["price"] * (1 + cost)) if buy else (
        first["price"] * (1 - cost) - last["price"] * (1 + cost))
    result.update(entry={**first, "side": "buy" if buy else "sell"}, exit={**last, "side": "sell" if buy else "buy"},
        netAdvantagePct=round(100 * cash_delta / first["price"], 6),
        underlyingReturnPct=round(100 * (last["price"] / first["price"] - 1), 6))
    return result


def run_opinion_paper(study, quotes, now):
    if (study.get("protocol") != PROTOCOL or not clock(now) or clock(now) < clock(study.get("runNotBefore"))):
        raise ValueError("RuleBox paper trial is not ready")
    observations = quotes.load_paper_quote_window(study["accountId"], study["symbol"],
                                                   clock(study["knownAt"]), clock(study["runNotBefore"]))
    return settle_opinion(study, observations)


def recent_trial_performance(jobs):
    """Aggregate a bounded sample by the frozen release and exact rule combination."""
    groups = {}
    for job in jobs:
        study, result = job.request, job.result
        opinion = study.get("opinion") or {}
        key = (study.get("deploymentId"), study.get("action"), study.get("paperVariant") or "composed",
               tuple(sorted(opinion.get("opinionRuleIds") or opinion.get("sourceRuleIds") or [])))
        row = groups.setdefault(key, {"deploymentId": key[0], "action": key[1], "paperVariant": key[2], "ruleIds": list(key[3]),
            "trialCount": 0, "closedCount": 0, "positiveCount": 0, "missingCount": 0, "returns": []})
        row["trialCount"] += 1
        advantage = result.get("netAdvantagePct")
        if result.get("status") == "closed" and type(advantage) in (int, float):
            row["closedCount"] += 1
            row["positiveCount"] += advantage > 0
            row["returns"].append(advantage)
        elif job.status in {"completed", "failed"}:
            row["missingCount"] += 1
    for row in groups.values():
        returns = row.pop("returns")
        row["meanNetAdvantagePct"] = round(sum(returns) / len(returns), 6) if returns else None
    return {"sampleCount": len(jobs), "groups": list(groups.values())}
