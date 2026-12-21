"""Small persisted inbox fields, independent of the immutable evidence packet."""

import json
import time
from datetime import datetime, timezone


PRESENTATION_PATHS = (
    "notificationContent.kind", "notificationContent.subject", "notificationSubject",
    "symbolDisplayName", "displayTarget", "target", "rawSymbol",
    "notificationDecisionMode", "notificationWriterProvenance.aiAuthored",
    "notificationWriterProvenance.writerRole", "notificationAiValidatedResponse.action",
    "validatedDecisionResponse.action", "notificationInferenceResponse.action",
    "decisionPublication.outcomeKind", "ontologyRelationContext.decision.selectedRuleId",
    "ontologyRelationContext.engine", "reasoningDeliveryTrigger.facts.cryptoTransitions",
    "reasoningDeliveryTrigger.facts.confirmedSignalTransitions",
    "customerInvestmentDocument.headline", "customerInvestmentDocument.lead",
    "notificationContent.summary",
)


def presentation_json(context):
    context = context if isinstance(context, dict) else {}
    metadata = context.get("metadata") if isinstance(context.get("metadata"), dict) else {}

    def at(source, path):
        for key in path.split("."):
            if not isinstance(source, dict):
                return None
            source = source.get(key)
        return source

    fields = {}
    for path in PRESENTATION_PATHS:
        value = at(context, path)
        if value is None or value == "null":
            value = at(metadata, path)
        if value is not None and value != "null":
            fields[path] = value
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":"))


def backfill_list_presentations(connection, limit=100, budget_seconds=5):
    """Resumable startup migration; never alter messages, evidence or timestamps.

    Load one legacy packet at a time. A concurrent writer wins over this
    projection through both the null and source-version predicates.
    """
    started = time.monotonic()
    checkpoint_id = "maintenance:notification-list-presentation-v1"
    checkpoint = connection.execute(
        "SELECT payload_json FROM service_runtime_checkpoints WHERE checkpoint_id = %s",
        (checkpoint_id,),
    ).fetchone()
    try:
        after = json.loads(checkpoint["payload_json"]).get("after") if checkpoint else None
    except (ValueError, TypeError, AttributeError):
        after = None
    if not isinstance(after, str):
        after = None
    # Limit the primary-key range before filtering missing projections. When
    # every row is already projected, searching for NULL before LIMIT can scan
    # the entire notification history on every maintenance turn.
    seek = " WHERE job_id > %s" if after is not None else ""
    params = (after,) if after is not None else ()
    rows = connection.execute(
        "SELECT /*+ MAX_EXECUTION_TIME(1500) */ job_id, updated_at, "
        "list_presentation_json IS NULL AS needs_projection FROM notification_jobs FORCE INDEX (PRIMARY)"
        + seek + " ORDER BY job_id LIMIT %s",
        (*params, max(1, min(100, int(limit)))),
    ).fetchall()
    changed = 0
    position = after
    if not rows:
        position = None
    for row in rows:
        if time.monotonic() - started >= budget_seconds:
            break
        if row["needs_projection"]:
            original = connection.execute(
                "SELECT payload_json FROM notification_jobs WHERE job_id = %s "
                "AND updated_at = %s AND list_presentation_json IS NULL",
                (row["job_id"], row["updated_at"]),
            ).fetchone()
            if original:
                payload = json.loads(original["payload_json"])
                projected = presentation_json(payload.get("context"))
                changed += int(connection.execute(
                    "UPDATE notification_jobs SET list_presentation_json = %s "
                    "WHERE job_id = %s AND updated_at = %s AND list_presentation_json IS NULL",
                    (projected, row["job_id"], row["updated_at"]),
                ).rowcount or 0)
        position = row["job_id"]
    # Revisit the beginning after the end of each sweep, including rows inserted
    # or changed behind the cursor. Never advance past an unprocessed row.
    if position != after:
        connection.execute(
            "INSERT INTO service_runtime_checkpoints (checkpoint_id, payload_json, updated_at) VALUES (%s, %s, %s) "
            "ON DUPLICATE KEY UPDATE payload_json=VALUES(payload_json),updated_at=VALUES(updated_at)",
            (checkpoint_id, json.dumps({"after": position}), datetime.now(timezone.utc).isoformat()),
        )
    return changed
