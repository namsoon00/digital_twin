"""Read an explicit, graph-authored research opinion without granting execution."""

from hashlib import sha256
import json


VERSION = "rulebox-market-opinion-v1"
SCOPE = ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId")
ACTIONS = {"BUY", "ADD", "HOLD", "TRIM", "SELL"}


def market_opinion(identity, relation, composition, plan, candidates=()):
    """Only admit an opinion explicitly matched by the RuleBox.

    The native action envelope remains authoritative. A candidate or empirical
    qualification alone cannot create an opinion. An unresolved contrasting
    market composition or multiple directional opinions stays under review.
    """
    envelope = relation.get("actionEnvelope") or {}
    authored = [r for r in composition.get("compositions") or [] if r.get("opinionAction") in ACTIONS
                and r.get("code") == "OPINION_" + r["opinionAction"] and r.get("opinionProofs")]
    if not authored:
        return {}
    available = {r["action"]: r for r in [*plan.get("reviewCandidates", []), *plan.get("pendingCandidates", [])]}
    allowed = set(envelope.get("allowedActions") or [])
    blocked = set(envelope.get("blockedActions") or []) | set(plan.get("notApplicableActions") or [])
    matches = []
    for row in authored:
        action = row["opinionAction"]
        group = available.get(action) or {}
        if action not in allowed or action in blocked or not group.get("hypothesisIds"):
            continue
        proofs = [p for p in row["opinionProofs"] if p.get("primaryRuleId") in group.get("supportingRuleIds", []) and p.get("validUntil")]
        if proofs:
            matches.append((row, group, proofs))
    superseded = {action for row, _, _ in matches for action in row.get("supersedesActions") or []}
    matches = [(r, g, p) for r, g, p in matches if r["opinionAction"] not in superseded]
    opposing = any(r.get("code") == "OPPOSING_MARKET_EVIDENCE" for r in composition.get("compositions") or [])
    actions = {row["opinionAction"] for row, _, _ in matches}
    state = "selected"
    if envelope.get("judgementBlocked") or relation.get("dataState") in {"unavailable", "insufficient", "invalid", "failed"}:
        state = "data-blocked"
    elif not matches:
        state = "restricted"
    elif opposing or len(actions) > 1:
        state = "conflict"
    action = next(iter(actions)) if state == "selected" and len(actions) == 1 else None
    selected = [(r, g, p) for r, g, p in matches if r["opinionAction"] == action]
    # The graph verifies a contradictory composition explicitly; missing data
    # does not itself authorize a "wait" opinion.
    verified_conflict = [r for r in composition.get("compositions") or [] if r.get("code") == "OPPOSING_MARKET_EVIDENCE"]
    rule_ids = sorted({r["ruleId"] for r, _, _ in selected})
    validity = min((p["validUntil"] for _, _, proofs in (selected or matches) for p in proofs), default="")
    evidence_ids = sorted({p[k] for _, _, proofs in selected for p in proofs for k in ("primaryRuleId", "confirmationRuleId")})
    qualified_rules = {rid for c in candidates if c.get("action") == action and c.get("executionEligible")
                       for rid in c.get("supportingRuleIds") or []}
    result = {"version": VERSION, "authority": "typedb-materialized-synthesis", **identity,
        "state": state, "action": action, "opinionRuleIds": rule_ids,
        "sourceRuleIds": evidence_ids, "candidateActions": sorted(actions),
        "proofs": [p for _, _, proofs in selected for p in proofs], "validUntil": validity,
        "primaryHypothesesQualified": bool(selected and all(p["primaryRuleId"] in qualified_rules
            for _, _, proofs in selected for p in proofs)),
        "executionQualified": False, "combinationQualification": "research",
        "paperEligible": action in {"BUY", "ADD", "TRIM", "SELL"}, "orderAuthorized": False,
        "market": (relation.get("subject") or {}).get("market") or (relation.get("facts") or {}).get("market"),
        "paperProtocol": "rulebox-opinion-paper-v1",
        "conflictRuleIds": sorted({r["ruleId"] for r in verified_conflict}),
        "marketOpinionRuleIds": sorted({r["ruleId"] for r, _, _ in matches})}
    stable = {k: result[k] for k in ("state", "action", "opinionRuleIds", "sourceRuleIds", "candidateActions", "primaryHypothesesQualified")}
    result["conclusionFingerprint"] = sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
    return result


def scoped_market_opinion(judgment):
    """Read the frozen result only within its exact subject/generation."""
    opinion = judgment.get("marketOpinion") or {}
    if (opinion.get("version") != VERSION or opinion.get("authority") != "typedb-materialized-synthesis"
            or opinion.get("orderAuthorized") is not False
            or any(not judgment.get(k) or opinion.get(k) != judgment[k] for k in SCOPE)
            or (opinion.get("state") == "selected" and (opinion.get("action") not in ACTIONS
                or not opinion.get("opinionRuleIds") or not opinion.get("proofs") or not opinion.get("validUntil")))):
        return {}
    if opinion.get("state") == "selected":
        composition = judgment.get("evidenceComposition") or {}
        if any(composition.get(k) != judgment.get(k) for k in SCOPE):
            return {}
        rows = [r for r in composition.get("compositions") or [] if r.get("ruleId") in opinion["opinionRuleIds"]
                and r.get("opinionAction") == opinion["action"]]
        proofs = [p for r in rows for p in r.get("opinionProofs") or []]
        if (set(opinion["opinionRuleIds"]) != {r["ruleId"] for r in rows}
                or any(p not in proofs or not p.get("validUntil") for p in opinion["proofs"])
                or min(p["validUntil"] for p in opinion["proofs"]) != opinion["validUntil"]):
            return {}
    return opinion


def baseline_paper_candidates(identity, relation, composition, plan):
    """Measure permitted, exactly proven candidates before additional corroboration.

    They remain isolated comparative paper research, including when empirical
    qualification is pending. They do not become market opinions.
    """
    envelope = relation.get("actionEnvelope") or {}
    if envelope.get("judgementBlocked") or relation.get("dataState") in {"unavailable", "insufficient", "invalid", "failed"}:
        return []
    allowed = set(envelope.get("allowedActions") or []) - set(envelope.get("blockedActions") or []) - set(plan.get("notApplicableActions") or [])
    result = []
    for group in [*plan.get("reviewCandidates", []), *plan.get("pendingCandidates", [])]:
        action = group["action"]
        if action not in allowed & {"BUY", "ADD", "TRIM", "SELL"} or not group.get("hypothesisIds"):
            continue
        proofs = [{"sourceRuleId": row["ruleId"], "measurementFingerprint": row["sourceMeasurements"]["measurementFingerprint"],
                   "validUntil": row["validUntil"]} for row in composition.get("evidenceGroups") or []
                  if row.get("ruleId") in group.get("supportingRuleIds", []) and row.get("validUntil")]
        if not proofs:
            continue
        result.append({"version": VERSION, "authority": "typedb-materialized-synthesis", **identity,
            "state": "candidate-baseline", "paperVariant": "candidate-baseline", "action": action,
            "opinionRuleIds": [], "sourceRuleIds": sorted({p["sourceRuleId"] for p in proofs}), "proofs": proofs,
            "validUntil": min(p["validUntil"] for p in proofs), "paperEligible": True, "orderAuthorized": False,
            "executionQualified": False, "combinationQualification": "research",
            "market": (relation.get("subject") or {}).get("market") or (relation.get("facts") or {}).get("market"),
            "paperProtocol": "rulebox-opinion-paper-v1"})
    return result


def scoped_baseline_paper_candidates(judgment):
    composition = judgment.get("evidenceComposition") or {}
    if any(not judgment.get(k) or composition.get(k) != judgment[k] for k in SCOPE):
        return []
    plan = judgment.get("responsePlan") or {}
    groups = {g["action"]: set(g.get("supportingRuleIds") or []) for g in
              [*plan.get("reviewCandidates", []), *plan.get("pendingCandidates", [])]}
    proofs = {(r.get("ruleId"), (r.get("sourceMeasurements") or {}).get("measurementFingerprint"), r.get("validUntil"))
              for r in composition.get("evidenceGroups") or []}
    return [r for r in judgment.get("baselinePaperCandidates") or []
            if r.get("version") == VERSION and r.get("authority") == "typedb-materialized-synthesis"
            and r.get("state") == "candidate-baseline" and r.get("paperVariant") == "candidate-baseline"
            and r.get("orderAuthorized") is False and all(r.get(k) == judgment[k] for k in SCOPE)
            and r.get("proofs") and all(p.get("sourceRuleId") in groups.get(r.get("action"), set())
                and p.get("validUntil") and (p.get("sourceRuleId"), p.get("measurementFingerprint"), p.get("validUntil")) in proofs
                for p in r["proofs"]) and r.get("validUntil") == min(p["validUntil"] for p in r["proofs"])]
