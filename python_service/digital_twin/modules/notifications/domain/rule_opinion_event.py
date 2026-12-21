"""Notify only a newly proven RuleBox research opinion or explicit conflict."""

from copy import deepcopy

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven
from .rule_event_presentation import ACTION_LABELS
from .rule_notification_event import VERSION, fingerprint


def snapshot_opinion(snapshot):
    from digital_twin.modules.decisions.contracts import scoped_market_opinion
    if not snapshot.get("proofIdentityVerified"):
        return {}
    judgment = (snapshot.get("decisionBrief") or {}).get("judgment") or {}
    if any(judgment.get(k) != snapshot.get(k) for k in
           ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId")):
        return {}
    return scoped_market_opinion(judgment)


def opinion_events(current, previous):
    opinion = snapshot_opinion(current)
    if opinion.get("state") not in {"selected", "conflict"}:
        return []
    ids = (opinion.get("opinionRuleIds") or []) + [p["primaryRuleId"] for p in opinion.get("proofs") or []]
    if opinion["state"] == "conflict":
        ids = (opinion.get("marketOpinionRuleIds") or []) + (opinion.get("conflictRuleIds") or [])
    ids = sorted(set(ids))
    rules = {r["id"]: r for r in current.get("rules") or []}
    if not ids or any(not rule_notice_execution_proven(rules.get(rid)) or rules[rid].get("matched") is not True
                      or not rules[rid].get("conditions") for rid in ids):
        return []
    scope = {k: current[k] for k in ("accountId", "symbol", "worldId")}
    key = fingerprint({**scope, "purpose": "rulebox-market-opinion"})
    signature = opinion.get("conclusionFingerprint")
    if not signature:
        return []
    same_scope = previous.get("receiptJobId") and previous.get("deliveredAt") and all(previous.get(k) == v for k, v in scope.items())
    if same_scope:
        old = (previous.get("notificationIntentContinuity") or {}).get(key) or {}
        if old.get("fingerprint") == signature:
            return []
        if snapshot_opinion(previous).get("conclusionFingerprint") == signature:
            return []
    return [{"version": VERSION, **scope, "eventId": "rule-opinion:" + fingerprint([key, signature])[:24],
        "intentKey": key, "intent": {}, "purpose": "context-evidence", "changeKind": "observed",
        "marketOpinion": deepcopy(opinion), "inferenceGenerationId": current["inferenceGenerationId"],
        "sourceAboxSnapshotId": current["sourceAboxSnapshotId"], "transitionId": "", "lifecycleKey": "",
        "hypothesis": {}, "observedAt": current.get("observedAt"), "sourceRuleIds": ids,
        "conditions": [{**deepcopy(c), "ruleId": rid} for rid in ids for c in rules[rid]["conditions"]],
        "nextCheck": {"conditions": [], "tracking": []}, "fingerprint": signature,
        "conclusionFingerprint": signature, "active": True, "eligible": True,
        "reasonCode": "verified-rulebox-opinion-change", "parentJobId": ""}]


def opinion_text(opinion):
    if opinion.get("state") == "conflict":
        return "룰박스 투자 의견 · 매매 대기 (상승·하락 근거가 함께 확인됨)"
    if opinion.get("state") == "selected":
        action = ACTION_LABELS.get(opinion.get("action"))
        if action:
            return "룰박스 투자 의견 · " + action + " 검토 · 조합 성과 검증 중"
    return ""
