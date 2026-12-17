"""Delivery value of a proven observation; never choose an investment action."""


from digital_twin.modules.model_registry.contracts import rule_notification_intent
from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven

from .investment_notice_change import DecisionView, qualification_pending_rules
from .rule_dispatch_validity import rule_event_proof


VERSION = "rule-notice-delivery-value-v3"


def verified_observation(event, current):
    """Notice authority is separate from permission to execute a trade.

    Only a material event selected by the frozen notification contract qualifies.
    Price refreshes, drafts, unbound proofs and quarantined claims do not.
    Freshness and receipt/cadence checks still apply at admission and dispatch.
    """
    intent = event.get("intent") or {}
    return bool(current.get("proofIdentityVerified") and event.get("eligible") is True
        and event.get("reasonCode") == "verified-customer-evidence-change"
        and intent.get("claimContractId") and intent.get("claimFingerprint")
        and event.get("changeKind") in {"observed", "reactivated", "support-added", "counter-removed", "mixed-evidence"}
        and not premise_correction(event)
        and (event.get("evidenceUse") or {}).get("qualification") in {"shadow", "observed", "limited-active", "active"}
        and all(current.get(k) and event.get(k) == current[k]
                for k in ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId"))
        and rule_event_proof(event, current)["allowed"])


def eligible_actions(snapshot, event=None):
    judgment = (snapshot.get("decisionBrief") or {}).get("judgment") or {}
    if judgment.get("authority") != "typedb-materialized-synthesis" or any(
        not snapshot.get(k) or judgment.get(k) != snapshot[k]
        for k in ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId")
    ):
        return set()
    rules = set((event or {}).get("sourceRuleIds") or [])
    return {g["action"] for g in judgment.get("candidateGroups") or []
            if g.get("executionEligible") is True and g.get("action")
            and (event is None or rules.intersection(g.get("supportingRuleIds") or []))
            and g["action"] not in (judgment.get("blockedActions") or [])}


def delivered_baseline(current, previous):
    return bool(previous.get("receiptJobId") and previous.get("deliveredAt") and all(
        current.get(k) and current[k] == previous.get(k) for k in ("accountId", "symbol", "worldId")))


def delivered_predecessor(event, current, previous):
    if not delivered_baseline(current, previous):
        return False
    parent = event.get("parentJobId")
    intent = event.get("intent") or {}
    if not intent.get("claimContractId") or not intent.get("claimFingerprint"):
        return False
    entries = list((previous.get("notificationIntentContinuity") or {}).values())
    if parent == previous["receiptJobId"]:
        entries += [{**row, "rootJobId": parent} for row in previous.get("customerEvents") or []]
    return bool(parent and any(
        row.get("rootJobId") == parent and row.get("purpose") == event.get("purpose")
        and (row.get("intent") or {}).get("claimContractId") == intent.get("claimContractId")
        and (row.get("intent") or {}).get("claimFingerprint") == intent.get("claimFingerprint")
        for row in entries))


def already_reported_after_expiry(event, current, previous):
    """An internal expiry is not a new customer-visible rule transition."""
    if (event.get("changeKind") != "reactivated" or event.get("previousState") != "expired"
            or event.get("evidenceChanges") or not previous.get("proofIdentityVerified")
            or not delivered_baseline(current, previous)):
        return False
    intent = event.get("intent") or {}
    rule_id, claim = intent.get("ruleId"), intent.get("claimFingerprint")
    if not rule_id or not claim or rule_id not in (event.get("sourceRuleIds") or []):
        return False
    for rule in previous.get("rules") or []:
        if (rule.get("id") != rule_id or rule.get("matched") is not True
                or rule.get("referenceOnly") or rule.get("evidenceUsableForJudgement") is not True
                or not rule_notice_execution_proven(rule)):
            continue
        saved = rule_notification_intent(rule.get("claimContract")) or {}
        if saved.get("claimContractId") == intent.get("claimContractId") and saved.get("claimFingerprint") == claim:
            return True
    return False


def already_reported_reactivation(event, current, previous):
    """A recheck after an internal invalidation need not notify twice."""
    ids = set(event.get("sourceRuleIds") or [])
    intent = event.get("intent") or {}
    key = event.get("intentKey")
    impact = event.get("decisionImpact") or {}
    if (event.get("changeKind") != "reactivated" or event.get("previousState") != "invalidated"
            or event.get("evidenceChanges") or impact.get("status") != "unchanged"
            or not key or not ids or not intent.get("claimFingerprint")
            or not previous.get("proofIdentityVerified") or not delivered_baseline(current, previous)):
        return False
    # The actual last delivery must have reported those conditions, not a
    # correction, a different claim, or a source interruption.
    if not any(row.get("intentKey") == key and row.get("purpose") == "hypothesis-evidence"
            and row.get("active") is True and row.get("changeKind") in {"observed", "reactivated", "support-added"}
            and row.get("intent") == intent and set(row.get("sourceRuleIds") or []) == ids
            for row in previous.get("customerEvents") or []):
        return False
    def proven_claims(snapshot):
        return {rule["id"]: rule["claimContract"] for rule in snapshot.get("rules") or []
                if rule.get("id") in ids and rule.get("matched") is True and not rule.get("referenceOnly")
                and rule.get("evidenceUsableForJudgement") is True and rule_notice_execution_proven(rule)
                and (rule.get("claimContract") or {}).get("ruleFingerprint")}
    before = proven_claims(previous)
    return before.keys() == ids and before == proven_claims(current)


def unchanged_watchlist_entry(event, current, previous):
    """A new supporting observation is not a new pending entry decision."""
    if (not delivered_baseline(current, previous)
            or event.get("changeKind") not in {"observed", "reactivated", "support-added"}
            or (event.get("decisionImpact") or {}).get("status") != "unchanged"
            or any(row.get("kind") != "support-added" for row in event.get("evidenceChanges") or [])):
        return False
    now, last = DecisionView.read(current), DecisionView.read(previous)
    if (not now or not last or now.quantity != 0 or last.quantity != 0
            or now.final != "NO_ACTION" or last.final != "NO_ACTION"
            or now.visible() != ("BUY",) or last.visible() != ("BUY",)
            or "BUY" not in qualification_pending_rules(previous)):
        return False
    key = event.get("intentKey")
    # If the user was told this premise stopped, its return can be actionable news.
    if any(key and row.get("intentKey") == key and premise_correction(row)
           for row in previous.get("customerEvents") or []):
        return False
    continuity = (previous.get("notificationIntentContinuity") or {}).get(key) or {}
    if premise_correction(continuity):
        return False
    ids = set(event.get("sourceRuleIds") or [])
    support = {r.get("ruleId") for r in current["decisionBrief"].get("candidates") or []
               if r.get("action") == "BUY" and r.get("evidenceRole") == "support"
               and r.get("decisionEffect") == "support" and r.get("executionEligible") is False}
    return bool(ids and ids <= support & qualification_pending_rules(current).get("BUY", set()))


def delivery_value(event, current, previous):
    if event.get("purpose") != "hypothesis-evidence" or event.get("outcome") or event.get("strategyPhases"):
        return {"version": VERSION, "allowed": True, "reasonCode": "separate-notice-contract"}
    before = eligible_actions(previous) if delivered_baseline(current, previous) else set()
    after = eligible_actions(current)
    received = delivered_predecessor(event, current, previous)
    correction = premise_correction(event)
    added = eligible_actions(current, event) - before
    removed = eligible_actions(previous, event) - after if received else set()
    changed = bool(added or removed)
    repeated = already_reported_after_expiry(event, current, previous)
    reactivation = already_reported_reactivation(event, current, previous)
    verified = not (repeated or reactivation) and verified_observation(event, current)
    unchanged_entry = verified and unchanged_watchlist_entry(event, current, previous)
    observation = verified and not unchanged_entry
    allowed = changed or (received and correction) or observation
    return {"version": VERSION, "allowed": allowed,
            "previousEligibleActions": sorted(before), "currentEligibleActions": sorted(after),
            "addedEligibleActions": sorted(added), "removedEligibleActions": sorted(removed),
            "deliveredPredecessor": received,
            "observationOnly": bool(observation and not changed), "executionAuthorized": False,
            "reasonCode": "eligible-response-changed" if changed else "delivered-premise-correction" if allowed
                          and received and correction else "verified-observation-change" if observation
                          else "same-reported-rule-after-expiry" if repeated
                          else "same-reported-rule-after-reactivation" if reactivation
                          else "unchanged-pending-watchlist-entry" if unchanged_entry
                          else "hypothesis_evidence_history_only",
            "reason": "검증된 대응 후보가 달라졌습니다." if changed else
                      "앞서 전달한 설명의 반대 근거 또는 해제 조건을 확인했습니다." if received and correction else
                      "검증 중인 관찰: 규칙의 근거 조건이 새로 확인됐습니다. 매매 대응 자격을 부여하지 않습니다." if observation else
                      "직전 발송에서도 같은 규칙이 성립했습니다. 내부 만료 후 재확인은 상세 이력에 남깁니다." if repeated else
                      "직전 알림과 확인된 조건·매매 판단이 같아 내부 재확인은 상세 이력에 남깁니다." if reactivation else
                      "새 지지 근거는 확인됐지만 신규 매수 검토와 성과 검증 대기 상태는 그대로여서 웹 이력에 남깁니다." if unchanged_entry else
                      "가설 근거는 달라졌지만 새로 사용할 대응이나 앞선 판단의 철회가 없어 상세 이력에 남깁니다."}


def has_receipt_correction(packet):
    """Only an admitted correction to a delivered claim can bypass repeat cadence."""
    current, previous = packet.get("current") or {}, packet.get("previous") or {}
    if not packet.get("eligible"):
        return False
    for event in packet.get("customerEvents") or []:
        if not event.get("eligible"):
            continue
        if (event.get("purpose") == "entry-wait" and event.get("changeKind") == "entry-wait-released"
                and (event.get("previousEntryWaitState") or {}).get("state") == "applied"
                and previous.get("receiptJobId") and previous.get("deliveredAt")):
            return True
        if event.get("purpose") != "hypothesis-evidence":
            continue
        value = delivery_value(event, current, previous)
        if value.get("deliveredPredecessor") and (value.get("removedEligibleActions")
                or premise_correction(event)):
            return True
    return False


def premise_correction(event):
    return event.get("changeKind") in {"invalidated", "counter-added", "support-removed"} or any(
        c.get("kind") in {"counter-added", "support-removed"} for c in event.get("evidenceChanges") or [])
