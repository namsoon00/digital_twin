"""A receipt-backed notification for a proven entry review condition."""

from copy import deepcopy
from datetime import datetime

from digital_twin.modules.model_registry.contracts import ENTRY_WAIT_RULE_ID as RULE_ID
from digital_twin.modules.reasoning.contracts import compiled_rule_execution_completed

from .rule_notification_event import VERSION, decision_state, fingerprint


PROOF_VERSION = "compiled-entry-wait-evidence-v1"
PURPOSE = "entry-wait"
SCOPE = ("accountId", "symbol", "worldId")
IDENTITY = (*SCOPE, "inferenceGenerationId", "sourceAboxSnapshotId")


def _clock(value):
    try:
        stamp = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return stamp if stamp.tzinfo is not None else None
    except ValueError:
        return None


def entry_wait_observation(relation):
    proof = relation.get("entryWaitEvaluation") or {}
    graph = relation.get("graphStoreInference") or {}
    expected = {**relation, "symbol": (relation.get("subject") or {}).get("symbol")}
    if (proof.get("version") != PROOF_VERSION or not compiled_rule_execution_completed(graph)
            or proof.get("ruleId") != RULE_ID or not proof.get("ruleFingerprint")
            or RULE_ID not in graph["compiledExecutionProof"]["evaluatedRuleIds"]
            or proof.get("symbol") not in graph["targetSymbols"]
            or proof.get("state") not in {"applied", "released"}
            or not proof.get("bands") or not _clock(proof.get("sourceAsOf"))
            or any(not expected.get(k) or proof.get(k) != expected[k] for k in IDENTITY)
            or any(proof[k] != graph.get(k) for k in IDENTITY if k != "symbol")):
        return {}
    return proof


def entry_wait_events(current, previous):
    evaluation = current.get("entryWaitEvaluation") or {}
    if (not current.get("proofIdentityVerified") or evaluation.get("version") != PROOF_VERSION
            or any(not current.get(k) or evaluation.get(k) != current[k] for k in IDENTITY)):
        return []
    source_at, state = _clock(evaluation.get("sourceAsOf")), evaluation.get("state")
    if not source_at or state not in {"applied", "released"}:
        return []
    scope = {k: current[k] for k in SCOPE}
    key = fingerprint({**scope, "ruleId": RULE_ID, "purpose": PURPOSE, "ruleFingerprint": evaluation["ruleFingerprint"]})
    received = bool(previous.get("receiptJobId") and previous.get("deliveredAt")
                    and all(previous.get(k) == current[k] for k in SCOPE))
    continuity = previous.get("notificationIntentContinuity") or {} if received else {}
    receipt = continuity.get(key) or {}
    old = receipt.get("entryWaitState") or {}
    old_state, old_clock = old.get("state"), _clock(old.get("sourceAsOf"))
    if (old_state == state or (old_clock and source_at <= old_clock)
            or (state == "released" and (old_state != "applied" or not old_clock))):
        return []
    # Prefer the same average that was shown in the successful waiting notice.
    candidates = {k: band for k, band in evaluation["bands"].items()
                  if (band["position"] == "inside") == (state == "applied")}
    if state == "released":
        candidates = {k: band for k, band in candidates.items() if k == old.get("level")}
    if not candidates:
        return []
    level = max(candidates, key=lambda k: candidates[k]["days"])
    record = {**evaluation, "level": level}
    signature = fingerprint({"state": state, "level": level, "sourceAsOf": evaluation["sourceAsOf"]})
    before, after = decision_state(previous), decision_state(current)
    return [{"version": VERSION, **scope, "eventId": "rule-entry-wait:" + fingerprint([key, signature])[:24],
        "intentKey": key, "purpose": PURPOSE, "changeKind": "entry-wait-" + state,
        "inferenceGenerationId": current["inferenceGenerationId"], "sourceAboxSnapshotId": current["sourceAboxSnapshotId"],
        "entryWaitState": deepcopy(record), "previousEntryWaitState": deepcopy(old), "sourceRuleIds": [RULE_ID],
        "observedAt": evaluation["sourceAsOf"], "eligible": True, "fingerprint": signature, "active": state == "applied",
        "reasonCode": "verified-entry-wait-change", "parentJobId": "",
        "decisionImpact": {"status": "unchanged" if before == after else "changed", "previous": before, "current": after}}]
