"""MySQL projection for material-event to notification coverage."""


from datetime import datetime, timedelta, timezone
import hashlib
from typing import Dict, Mapping

from digital_twin.modules.reasoning.contracts import ALERT_COVERAGE_CONTRACT_VERSION, derive_coverage_outcome, derive_delivery_eligibility, evaluate_alert_coverage_health, evaluate_subject_decision_lifecycle_health, material_event_assessment
from digital_twin.modules.notifications.domain.context_observation_notifications import is_typedb_context_observation_notification
from digital_twin.modules.notifications.domain.message_types import INVESTMENT_INSIGHT
from digital_twin.modules.notifications.domain.price_delivery_metrics import latency_summary, timestamp
from digital_twin.infrastructure.mysql_operational_connection import MySQLOperationalConnection
from digital_twin.infrastructure.mysql_operational_helpers import _json_loads
from digital_twin.infrastructure.operational_common import json_dumps
from digital_twin.infrastructure.settings import utc_now


def _text(value: object) -> str:
    return " ".join(str(value or "").strip().split())


def _upper(value: object) -> str:
    return _text(value).upper()


def _mapping(value: object) -> Dict[str, object]:
    if isinstance(value, Mapping):
        return dict(value)
    return _json_loads(value, {}) if value else {}


def _utc_iso(value: datetime) -> str:
    current = value
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _coverage_id(deployment_id: str, source_event_id: str, account_id: str, symbol: str) -> str:
    raw = "|".join([deployment_id, source_event_id, account_id, symbol])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _event_context(payload: Mapping[str, object]) -> Dict[str, object]:
    values = dict(payload or {})
    context = values.get("context")
    return dict(context) if isinstance(context, Mapping) else values


_SOURCE_KEY = ("created_at", "source_event_id", "account_id", "symbol", "survivor_job_id")
_PAGE_SIZE = 64


class MySQLInvestmentAlertCoverageStore(MySQLOperationalConnection):
    """Build a durable operational projection from existing source-of-truth rows."""

    def _source_page(self, connection, deployment_id, start, end, cursor):
        # The index ends with the remaining primary-key column, survivor_job_id.
        after = tuple(cursor or (start, "", "", "", ""))
        columns = ", ".join(_SOURCE_KEY)
        return connection.execute(
            f"""
            SELECT * FROM reasoning_engine_job_sources
            WHERE deployment_id = %s AND created_at >= %s AND created_at <= %s
              AND ({columns}) > (%s, %s, %s, %s, %s)
            ORDER BY {columns}
            LIMIT %s
            """,
            (deployment_id, max(start, after[0]), end, *after, _PAGE_SIZE),
        ).fetchall()


    def _pending_sources(self, connection, deployment_id, cutoff, ready_before):
        return connection.execute(
            """
            SELECT DISTINCT source.*
            FROM (
                SELECT survivor_job_id, source_event_id, account_id, symbol
                FROM investment_alert_coverage
                WHERE deployment_id = %s AND terminal = 0 AND updated_at <= %s
                  AND event_at >= %s
                ORDER BY updated_at, coverage_id LIMIT %s
            ) AS pending
            JOIN reasoning_engine_job_sources AS source
              ON source.survivor_job_id = pending.survivor_job_id
             AND source.source_event_id = pending.source_event_id
             AND source.account_id IN (pending.account_id, '')
             AND source.symbol = pending.symbol
            WHERE source.deployment_id = %s AND source.created_at >= %s
            """,
            (deployment_id, ready_before, cutoff, _PAGE_SIZE, deployment_id, cutoff),
        ).fetchall()


    def _selected_sources(self, connection, deployment_id, cutoff, current):
        stamp = _utc_iso(current)
        connection.execute(
            "INSERT IGNORE INTO investment_alert_coverage_scan (deployment_id, progress_json) VALUES (%s, '{}')",
            (deployment_id,),
        )
        progress = _mapping(connection.execute(
            "SELECT progress_json FROM investment_alert_coverage_scan WHERE deployment_id = %s FOR UPDATE",
            (deployment_id,),
        ).fetchone()["progress_json"])
        fresh_start = max(cutoff, _utc_iso(current - timedelta(minutes=10)))
        fresh = self._source_page(connection, deployment_id,
                             cutoff if progress.get("freshCursor") else fresh_start,
                             stamp, progress.get("freshCursor"))
        if fresh:
            progress["freshCursor"] = [fresh[-1][column] for column in _SOURCE_KEY]

        # The rolling pass covers older and late-committed rows behind the live cursor.
        history = []
        if stamp >= str(progress.get("nextHistoryAt") or ""):
            history = self._source_page(connection, deployment_id, cutoff, stamp, progress.get("historyCursor"))
            if len(history) < _PAGE_SIZE:
                progress["historyCursor"] = []
                progress["historyComplete"] = True
                progress["nextHistoryAt"] = _utc_iso(current + timedelta(minutes=5))
            else:
                progress["historyCursor"] = [history[-1][column] for column in _SOURCE_KEY]

        pending = self._pending_sources(
            connection, deployment_id, cutoff, _utc_iso(current - timedelta(seconds=15))
        )
        sources = {
            tuple(row[column] for column in _SOURCE_KEY): row for row in [*fresh, *pending, *history]
        }
        return [sources[key] for key in sorted(sources)], progress, len(fresh), len(history), len(pending)


    def _verified_delivery_latency(self, connection, jobs):
        if not jobs:
            return {"verifiedReceipts": 0, "sourceToReceipt": latency_summary([])}
        placeholders = ", ".join(["%s"] * len(jobs))
        rows = connection.execute(
            """
            SELECT receipt.job_id, MIN(receipt.completed_at) AS delivered_at
            FROM notification_delivery_attempts AS receipt
            JOIN notification_jobs AS job ON job.job_id = receipt.job_id
            WHERE receipt.job_id IN (""" + placeholders + """)
              AND receipt.audience = 'account' AND receipt.channel = 'accountNotification'
              AND receipt.status = 'delivered' AND receipt.completed_at <> ''
              AND JSON_TYPE(JSON_EXTRACT(receipt.metadata_json, '$.receiptVerified')) = 'BOOLEAN'
              AND JSON_UNQUOTE(JSON_EXTRACT(receipt.metadata_json, '$.receiptVerified')) = 'true'
              AND job.is_mock = 0 AND job.data_quality = 'actual'
            GROUP BY receipt.job_id
            """,
            tuple(jobs),
        ).fetchall()
        intervals = {
            "sourceToIngress": ("sourceAt", "ingressAt"),
            "reasoningQueueWait": ("reasoningQueuedAt", "reasoningClaimedAt"),
            "reasoningExecution": ("reasoningClaimedAt", "reasoningCompletedAt"),
            "notificationQueueWait": ("notificationQueuedAt", "notificationClaimedAt"),
            "notificationClaimToReceipt": ("notificationClaimedAt", "receiptAt"),
            "sourceToReceipt": ("sourceAt", "receiptAt"),
        }
        samples = {key: [] for key in intervals}
        for row in rows:
            clocks = {**jobs[row["job_id"]], "receiptAt": row["delivered_at"]}
            for key, (first, last) in intervals.items():
                start, end = timestamp(clocks.get(first)), timestamp(clocks.get(last))
                if start is not None and end is not None and start <= end:
                    samples[key].append((end - start).total_seconds())
        return {"verifiedReceipts": len(rows), **{
            key: latency_summary(values) for key, values in samples.items()
        }}

    def _notification_rows(self, connection, job_ids, cutoff):
        if not job_ids:
            return {}
        placeholders = ", ".join(["%s"] * len(job_ids))
        rows = connection.execute(
            """
            SELECT job.job_id, job.status, job.last_error, job.updated_at, job.created_at,
                   job.processing_started_at,
                   JSON_OBJECT('investmentSubjectDecisionCaseId', audit.case_id,
                               'deliverySuppressionReason', audit.delivery_reason,
                               'suppressionReason', audit.suppression_reason,
                               'cooldownDecision', audit.cooldown,
                               'finalAiDeliveryGate', audit.final_gate,
                               'preAiDeferredDeliveryDecision', audit.pre_ai_gate) AS payload_json
            FROM notification_jobs AS job FORCE INDEX (PRIMARY)
            JOIN JSON_TABLE(
                IF(JSON_VALID(job.payload_json),
                    IF(JSON_TYPE(JSON_EXTRACT(job.payload_json, '$.context')) = 'OBJECT',
                        JSON_EXTRACT(job.payload_json, '$.context'), job.payload_json),
                    JSON_OBJECT()),
                '$' COLUMNS (
                    case_id VARCHAR(191) PATH '$.investmentSubjectDecisionCaseId' NULL ON ERROR,
                    delivery_reason VARCHAR(1000) PATH '$.deliverySuppressionReason' NULL ON ERROR,
                    suppression_reason VARCHAR(1000) PATH '$.suppressionReason' NULL ON ERROR,
                    cooldown VARCHAR(191) PATH '$.cooldownDecision' NULL ON ERROR,
                    final_gate JSON PATH '$.finalAiDeliveryGate',
                    pre_ai_gate JSON PATH '$.preAiDeferredDeliveryDecision'
                )
            ) AS audit
            WHERE job.job_id IN (""" + placeholders + """)
              AND job.message_type = %s AND job.created_at >= %s
            """,
            (*sorted(job_ids), INVESTMENT_INSIGHT, cutoff),
        ).fetchall()
        return {
            _text(row["job_id"]): {**row, "context": _event_context(_mapping(row.pop("payload_json")))}
            for row in rows
        }

    def reconcile(
        self,
        deployment_id: str,
        *,
        lookback_hours: int = 24,
        deadline_seconds: int = 300,
        starvation_min_candidates: int = 8,
        now: datetime = None,
        include_summary: bool = True,
    ) -> Dict[str, object]:
        clean_deployment = _text(deployment_id)
        if not clean_deployment:
            return {"status": "deployment-required", "updatedCount": 0}
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff = _utc_iso(current - timedelta(hours=max(1, int(lookback_hours or 24))))
        stamp = _utc_iso(current)
        with self.transaction() as connection:
            source_rows, progress, fresh_count, history_count, pending_count = self._selected_sources(
                connection, clean_deployment, cutoff, current
            )
            job_ids = tuple(sorted({row["survivor_job_id"] for row in source_rows}))
            event_ids = tuple(sorted({row["source_event_id"] for row in source_rows}))
            jobs, events = {}, {}
            if job_ids:
                placeholders = ", ".join(["%s"] * len(job_ids))
                rows = connection.execute(
                    "SELECT job_id, job_status, result_json, last_error, completed_at, "
                    "updated_at AS job_updated_at, created_at AS job_created_at, claimed_at "
                    "FROM reasoning_engine_jobs WHERE deployment_id = %s "
                    "AND job_id IN (" + placeholders + ")",
                    (clean_deployment, *job_ids),
                ).fetchall()
                for row in rows:
                    result = _mapping(row.pop("result_json"))
                    case_id = _text(result.get("reasoning_case_id") or result.get("reasoningCaseId"))
                    jobs[row["job_id"]] = (row, result, case_id)
                placeholders = ", ".join(["%s"] * len(event_ids))
                rows = connection.execute(
                    "SELECT event_id, name AS event_name, occurred_at, payload_json "
                    "FROM domain_events WHERE event_id IN (" + placeholders + ")",
                    event_ids,
                ).fetchall()
                events = {
                    row["event_id"]: (row, _mapping(row.pop("payload_json"))) for row in rows
                }

            parsed_rows = []
            reasoning_case_ids = set()
            for source in source_rows:
                job = jobs.get(source["survivor_job_id"])
                if job is None:
                    continue
                job_row, result, reasoning_case_id = job
                event_row, event_payload = events.get(source["source_event_id"], ({}, {}))
                if reasoning_case_id:
                    reasoning_case_ids.add(reasoning_case_id)
                parsed_rows.append(({**source, **job_row, **event_row}, result, event_payload, reasoning_case_id))

            subject_rows = []
            if reasoning_case_ids:
                placeholders = ",".join(["%s"] * len(reasoning_case_ids))
                subject_rows = connection.execute(
                    """
                    SELECT subject_case_id, batch_case_id, account_id, symbol,
                           inference_generation_id, candidate_fingerprint,
                           stage, outcome_kind, ai_request_id,
                           notification_job_id, payload_json,
                           created_at, updated_at, completed_at
                    FROM investment_subject_decision_cases
                    WHERE batch_case_id IN (""" + placeholders + ")",
                    tuple(sorted(reasoning_case_ids)),
                ).fetchall()
            subjects = {
                (
                    _text(row.get("batch_case_id")),
                    _text(row.get("account_id")),
                    _upper(row.get("symbol")),
                ): dict(row)
                for row in subject_rows or []
            }
            ai_request_ids = {
                _text(row.get("ai_request_id"))
                for row in subject_rows or []
                if _text(row.get("ai_request_id"))
            }
            ai_requests = {}
            if ai_request_ids:
                placeholders = ",".join(["%s"] * len(ai_request_ids))
                request_rows = connection.execute(
                    "SELECT request_id, status, last_error, updated_at "
                    "FROM ai_inference_requests WHERE request_id IN (" + placeholders + ")",
                    tuple(sorted(ai_request_ids)),
                ).fetchall()
                ai_requests = {
                    _text(item.get("request_id")): dict(item)
                    for item in request_rows or []
                }

            notifications_by_subject = {}
            notification_ids = {
                _text(subject.get("notification_job_id"))
                for subject in subjects.values()
                if _text(subject.get("notification_job_id"))
            }
            notifications_by_id = self._notification_rows(connection, notification_ids, cutoff)
            fallback_ids = {
                _text(subject.get("subject_case_id"))
                for subject in subjects.values()
                if _text(subject.get("subject_case_id"))
                and _text(subject.get("notification_job_id")) not in notifications_by_id
            }
            if fallback_ids:
                # Resolve case and job identities using the covering index
                # before touching any of the multi-megabyte job payloads.
                placeholders = ", ".join(["%s"] * len(fallback_ids))
                fallbacks = connection.execute(
                    """
                    SELECT coverage_subject_case_id, job_id
                    FROM notification_jobs FORCE INDEX (idx_notification_jobs_coverage_subject)
                    WHERE coverage_subject_case_id IN (""" + placeholders + """)
                      AND message_type = %s AND created_at >= %s
                    ORDER BY coverage_subject_case_id, created_at DESC, job_id DESC
                    """,
                    (*sorted(fallback_ids), INVESTMENT_INSIGHT, cutoff),
                ).fetchall()
                fallback_jobs = {row["job_id"] for row in fallbacks}
                fallback_rows = {
                    **notifications_by_id,
                    **self._notification_rows(connection, fallback_jobs - notifications_by_id.keys(), cutoff),
                }
                for fallback in fallbacks:
                    subject_case_id = _text(fallback["coverage_subject_case_id"])
                    job = fallback_rows.get(fallback["job_id"])
                    if not job or subject_case_id not in fallback_ids:
                        continue
                    if _text(job["context"].get("investmentSubjectDecisionCaseId")) == subject_case_id:
                        notifications_by_subject.setdefault(subject_case_id, job)

            values = []
            for row, result, event_payload, reasoning_case_id in parsed_rows:
                symbol = _upper(row.get("symbol"))
                if not symbol:
                    continue
                candidate_events = [
                    dict(item)
                    for item in result.get("candidate_events") or []
                    if isinstance(item, Mapping)
                    and _upper(item.get("symbol")) == symbol
                ]
                candidate_accounts = {
                    _text(item.get("accountId"))
                    for item in candidate_events
                    if _text(item.get("accountId"))
                }
                accounts = {
                    _text(row.get("account_id")),
                    _text(event_payload.get("accountId")),
                    *{
                        _text(item)
                        for item in result.get("account_ids") or []
                        if _text(item)
                    },
                    *candidate_accounts,
                }
                accounts.discard("")
                if not accounts:
                    accounts = {"default"}
                internal_shard = str(row.get("source_event_id") or "").startswith("reasoning-shard:")
                for account_id in sorted(accounts):
                    candidate = next((
                        item for item in candidate_events
                        if not _text(item.get("accountId")) or _text(item.get("accountId")) == account_id
                    ), None)
                    candidate_present = bool(
                        candidate
                        and not is_typedb_context_observation_notification(
                            (candidate or {}).get("metadata") or {}
                        )
                    )
                    material, material_reason = material_event_assessment(
                        event_payload,
                        symbol,
                        candidate_present=candidate_present,
                    )
                    if internal_shard:
                        material = False
                        material_reason = "internal-reasoning-shard"
                    subject = subjects.get((reasoning_case_id, account_id, symbol)) or {}
                    if not candidate:
                        # A batch can include subjects unrelated to this source
                        # row. Only its own candidate may determine delivery.
                        subject = {}
                    subject_payload = _mapping(subject.get("payload_json"))
                    subject_case_id = _text(subject.get("subject_case_id"))
                    notification_job_id = _text(subject.get("notification_job_id"))
                    notification = (
                        notifications_by_id.get(notification_job_id)
                        or notifications_by_subject.get(subject_case_id)
                        or {}
                    )
                    if notification and not notification_job_id:
                        notification_job_id = _text(notification.get("job_id"))
                    notification_context = _mapping(notification.get("context"))
                    suppression_reason = _text(
                        notification_context.get("deliverySuppressionReason")
                        or notification_context.get("suppressionReason")
                    )
                    publication = _mapping(subject_payload.get("publication"))
                    ai_request = ai_requests.get(_text(subject.get("ai_request_id"))) or {}
                    outcome = derive_coverage_outcome({
                        "notificationStatus": notification.get("status"),
                        "notificationError": notification.get("last_error"),
                        "suppressionReason": suppression_reason,
                        "subjectStage": subject.get("stage"),
                        "subjectDeliveryState": subject_payload.get("deliveryState"),
                        "subjectDeliveryReason": subject_payload.get("deliveryReason"),
                        "aiRequestStatus": ai_request.get("status"),
                        "aiRequestError": ai_request.get("last_error"),
                        "publicationDelivered": bool(publication.get("deliveredAt")),
                        "reasoningJobStatus": row.get("job_status"),
                        "reasoningResultStatus": result.get("status"),
                        "candidatePresent": candidate_present,
                        "reasonCode": result.get("reason_code"),
                        "reason": result.get("reason") or row.get("last_error"),
                    })
                    eligibility = derive_delivery_eligibility({
                        "candidatePresent": candidate_present,
                        "notificationStatus": notification.get("status"),
                        "subjectStage": subject.get("stage"),
                        "subjectOutcomeKind": subject.get("outcome_kind"),
                        "subjectDeliveryState": subject_payload.get("deliveryState"),
                        "subjectDeliveryEligible": subject_payload.get("deliveryEligible"),
                        "subjectDeliveryReasonCode": subject_payload.get("deliveryReasonCode"),
                        "subjectDeliveryValueClass": subject_payload.get("deliveryValueClass"),
                        "publicationDelivered": bool(publication.get("deliveredAt")),
                        "suppressionReason": suppression_reason,
                        "cooldownDecision": notification_context.get("cooldownDecision"),
                        "finalAiDeliveryGate": notification_context.get("finalAiDeliveryGate"),
                        "preAiDeferredDeliveryDecision": notification_context.get(
                            "preAiDeferredDeliveryDecision"
                        ),
                    })
                    source_event_id = _text(row.get("source_event_id"))
                    coverage_id = _coverage_id(
                        clean_deployment, source_event_id, account_id, symbol
                    )
                    root_event_id = _text(event_payload.get("sourceEventId"))
                    event_at = _text(
                        event_payload.get("sourceObservedAt")
                        or row.get("occurred_at")
                        or row.get("source_snapshot_at")
                        or row.get("created_at")
                    )
                    terminal_at = ""
                    if bool(outcome.get("terminal")):
                        terminal_at = _text(
                            notification.get("updated_at")
                            or subject.get("updated_at")
                            or row.get("completed_at")
                            or row.get("job_updated_at")
                            or stamp
                        )
                    payload = {
                        "contractVersion": ALERT_COVERAGE_CONTRACT_VERSION,
                        "reasoningResultStatus": _text(result.get("status")),
                        "reasoningJobStatus": _text(row.get("job_status")),
                        "candidatePresent": candidate_present,
                        "candidateEventKey": _text((candidate or {}).get("key")),
                        "subjectStage": _text(subject.get("stage")),
                        "subjectOutcomeKind": _text(subject.get("outcome_kind")),
                        "subjectDeliveryState": _text(subject_payload.get("deliveryState")),
                        "subjectDeliveryReason": _text(subject_payload.get("deliveryReason")),
                        "subjectDeliveryEligible": subject_payload.get("deliveryEligible"),
                        "subjectDeliveryReasonCode": _text(subject_payload.get("deliveryReasonCode")),
                        "subjectDeliveryValueClass": _text(subject_payload.get("deliveryValueClass")),
                        "aiRequestStatus": _text(ai_request.get("status")),
                        "notificationStatus": _text(notification.get("status")),
                        "suppressionReason": suppression_reason,
                        "pushEligible": bool(eligibility.get("eligible")),
                        "pushEligibilityDetermined": bool(eligibility.get("determined")),
                        "pushEligibilityReasonCode": _text(eligibility.get("reasonCode")),
                        "pushValueClass": _text(eligibility.get("pushValueClass")),
                        "representationMode": _text(row.get("representation_mode")),
                        "latencyClocks": {
                            "sourceAt": _text(event_payload.get("sourceObservedAt") or row.get("source_snapshot_at")),
                            "ingressAt": _text(row.get("created_at")),
                            "reasoningQueuedAt": _text(row.get("job_created_at")),
                            "reasoningClaimedAt": _text(row.get("claimed_at")),
                            "reasoningCompletedAt": _text(row.get("completed_at")),
                            "notificationQueuedAt": _text(notification.get("created_at")),
                            "notificationClaimedAt": _text(notification.get("processing_started_at")),
                        },
                    }
                    values.append((
                        coverage_id,
                        clean_deployment,
                        source_event_id,
                        root_event_id,
                        _text(event_payload.get("sourceEventName") or row.get("event_name")),
                        account_id,
                        symbol,
                        int(material),
                        material_reason[:500],
                        _text(outcome.get("state")) or "RECEIVED",
                        int(bool(outcome.get("terminal"))),
                        _text(outcome.get("reasonCode"))[:96],
                        _text(outcome.get("reason"))[:500],
                        _text(row.get("survivor_job_id")),
                        reasoning_case_id,
                        subject_case_id,
                        _text(
                            subject.get("inference_generation_id")
                            or next(iter(result.get("inference_generation_ids") or []), "")
                        ),
                        _text(subject.get("candidate_fingerprint"))[:64],
                        int(candidate_present),
                        notification_job_id,
                        _text(notification.get("status"))[:32],
                        event_at,
                        _text(row.get("completed_at")),
                        terminal_at,
                        json_dumps(payload),
                        stamp,
                        stamp,
                        _text(row.get("created_at")) + "|" + _text(row.get("survivor_job_id")),
                    ))

            if values:
                connection.executemany(
                    """
                    INSERT INTO investment_alert_coverage (
                        coverage_id, deployment_id, source_event_id,
                        root_source_event_id, source_event_name, account_id,
                        symbol, material, material_reason, coverage_state,
                        terminal, reason_code, reason, survivor_job_id,
                        reasoning_case_id, subject_case_id,
                        inference_generation_id, candidate_fingerprint,
                        candidate_present, notification_job_id,
                        notification_status, event_at, reasoning_completed_at,
                        terminal_at, payload_json, created_at, updated_at, source_representation_key
                    ) VALUES (
                    """ + ", ".join(["%s"] * len(values[0])) + """)
                    ON DUPLICATE KEY UPDATE
                    """ + ", ".join(
                        f"{column} = IF(VALUES(source_representation_key) >= source_representation_key, "
                        f"VALUES({column}), {column})"
                        for column in (
                            "root_source_event_id", "source_event_name", "material", "material_reason",
                            "coverage_state", "terminal", "reason_code", "reason", "survivor_job_id",
                            "reasoning_case_id", "subject_case_id", "inference_generation_id",
                            "candidate_fingerprint", "candidate_present", "notification_job_id",
                            "notification_status", "event_at", "reasoning_completed_at", "terminal_at",
                            "payload_json", "updated_at", "source_representation_key",
                        )
                    ),
                    values,
                )
            connection.execute(
                "UPDATE investment_alert_coverage_scan SET progress_json = %s WHERE deployment_id = %s",
                (json_dumps(progress), clean_deployment),
            )
        projection_ready = bool(progress.get("historyComplete")) and fresh_count < _PAGE_SIZE
        result = {
            "status": "ok" if projection_ready else "projection-in-progress",
            "updatedCount": len(values),
            "newSourceCount": fresh_count,
            "historySourceCount": history_count,
            "pendingSourceCount": pending_count,
        }
        if not include_summary or not projection_ready:
            return result
        return {**result, **self.summary(
            clean_deployment,
            lookback_hours=lookback_hours,
            deadline_seconds=deadline_seconds,
            starvation_min_candidates=starvation_min_candidates,
            now=current,
        )}

    def summary(
        self,
        deployment_id: str = "",
        *,
        lookback_hours: int = 24,
        deadline_seconds: int = 300,
        starvation_min_candidates: int = 8,
        now: datetime = None,
    ) -> Dict[str, object]:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff = _utc_iso(current - timedelta(hours=max(1, int(lookback_hours or 24))))
        clean_deployment = _text(deployment_id)
        delivered_jobs = {}
        with self.connect() as connection:
            if not clean_deployment:
                row = connection.execute(
                    "SELECT deployment_id FROM investment_alert_coverage "
                    "ORDER BY updated_at DESC LIMIT 1"
                ).fetchone()
                clean_deployment = _text((row or {}).get("deployment_id"))
            rows = []
            subject_lifecycle_rows = []
            if clean_deployment:
                rows = connection.execute(
                    """
                    SELECT coverage_id, source_event_id, account_id, symbol,
                           material, material_reason, coverage_state, terminal,
                           reason_code, reason, candidate_present,
                           notification_job_id, notification_status,
                           event_at, created_at, updated_at, payload_json
                    FROM investment_alert_coverage
                    WHERE deployment_id = %s AND event_at >= %s
                    ORDER BY event_at DESC, coverage_id DESC
                    """,
                    (clean_deployment, cutoff),
                ).fetchall()
                subject_lifecycle_rows = connection.execute(
                    """
                    SELECT subject_case_id, stage, outcome_kind, payload_json,
                           created_at, updated_at, completed_at
                    FROM investment_subject_decision_cases
                    WHERE deployment_id = %s AND created_at >= %s
                    ORDER BY updated_at DESC, subject_case_id DESC
                    LIMIT 5000
                    """,
                    (clean_deployment, cutoff),
                ).fetchall()
                for row in rows or []:
                    job_id = _text(row.get("notification_job_id"))
                    if job_id and row.get("notification_status") == "done" and job_id not in delivered_jobs:
                        clocks = _mapping(_mapping(row.get("payload_json")).get("latencyClocks"))
                        if clocks:
                            delivered_jobs[job_id] = clocks
                    if len(delivered_jobs) >= 100:
                        break
            delivery_latency = self._verified_delivery_latency(connection, delivered_jobs)
        records = [{
            "coverageId": _text(row.get("coverage_id")),
            "sourceEventId": _text(row.get("source_event_id")),
            "accountId": _text(row.get("account_id")),
            "symbol": _upper(row.get("symbol")),
            "material": bool(row.get("material")),
            "materialReason": _text(row.get("material_reason")),
            "state": _text(row.get("coverage_state")),
            "terminal": bool(row.get("terminal")),
            "reasonCode": _text(row.get("reason_code")),
            "reason": _text(row.get("reason")),
            "candidatePresent": bool(row.get("candidate_present")),
            "pushEligible": bool(_mapping(row.get("payload_json")).get("pushEligible")),
            "pushEligibilityDetermined": bool(
                _mapping(row.get("payload_json")).get("pushEligibilityDetermined")
            ),
            "pushEligibilityReasonCode": _text(
                _mapping(row.get("payload_json")).get("pushEligibilityReasonCode")
            ),
            "pushValueClass": _text(_mapping(row.get("payload_json")).get("pushValueClass")),
            "notificationJobId": _text(row.get("notification_job_id")),
            "notificationStatus": _text(row.get("notification_status")),
            "eventAt": _text(row.get("event_at")),
            "createdAt": _text(row.get("created_at")),
            "updatedAt": _text(row.get("updated_at")),
        } for row in rows or []]
        health = evaluate_alert_coverage_health(
            records,
            now=current,
            deadline_seconds=deadline_seconds,
            starvation_min_candidates=starvation_min_candidates,
        )
        lifecycle_records = []
        for row in subject_lifecycle_rows or []:
            payload = _mapping(row.get("payload_json"))
            abstention = _mapping(payload.get("abstention"))
            publication = _mapping(payload.get("publication"))
            dispatch = _mapping(payload.get("inferenceDispatchDecision"))
            final_decision = _mapping(payload.get("finalDecision"))
            errors = [item for item in payload.get("errors") or [] if isinstance(item, Mapping)]
            lifecycle_records.append({
                "subjectCaseId": _text(row.get("subject_case_id")),
                "stage": _text(row.get("stage")),
                "deliveryState": _text(payload.get("deliveryState")),
                "deliveryReason": _text(payload.get("deliveryReason")),
                "deliveryReasonCode": _text(payload.get("deliveryReasonCode")),
                "abstentionReasonCode": _text(abstention.get("reasonCode")),
                "publicationOutcomeKind": _text(publication.get("outcomeKind") or row.get("outcome_kind")),
                "dispatchReasonCode": _text(dispatch.get("reasonCode")),
                "finalAction": _text(final_decision.get("action")),
                "lastErrorReason": _text((errors[-1] if errors else {}).get("reason")),
                "createdAt": _text(row.get("created_at")),
                "updatedAt": _text(row.get("updated_at")),
                "completedAt": _text(row.get("completed_at")),
            })
        lifecycle = evaluate_subject_decision_lifecycle_health(
            lifecycle_records,
            now=current,
            deadline_seconds=deadline_seconds,
        )
        if health.get("state") == "healthy" and lifecycle.get("state") != "healthy":
            health = {**health, "state": lifecycle["state"], "reason": lifecycle["reason"]}
        health["decisionLifecycle"] = lifecycle
        state_counts = {}
        for record in records:
            state = _text(record.get("state")) or "UNKNOWN"
            state_counts[state] = state_counts.get(state, 0) + 1
        return {
            "deploymentId": clean_deployment,
            "lookbackHours": max(1, int(lookback_hours or 24)),
            "health": health,
            "decisionLifecycle": lifecycle,
            "stateCounts": state_counts,
            "recordCount": len(records),
            "deliveryLatency": {"jobSampleLimit": 100, **delivery_latency},
            "latest": records[:40],
            "checkedAt": _utc_iso(current),
        }

    def load_health_state(self, deployment_id: str) -> Dict[str, object]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM investment_alert_coverage_health "
                "WHERE deployment_id = %s",
                (_text(deployment_id),),
            ).fetchone()
        return _mapping((row or {}).get("payload_json"))

    def save_health_state(self, deployment_id: str, payload: Mapping[str, object]) -> None:
        stamp = utc_now()
        values = dict(payload or {})
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO investment_alert_coverage_health (
                    deployment_id, health_state, incident_id,
                    consecutive_observations, payload_json, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    health_state = VALUES(health_state),
                    incident_id = VALUES(incident_id),
                    consecutive_observations = VALUES(consecutive_observations),
                    payload_json = VALUES(payload_json),
                    updated_at = VALUES(updated_at)
                """,
                (
                    _text(deployment_id),
                    _text(values.get("state")) or "healthy",
                    _text(values.get("incidentId")),
                    int(values.get("consecutiveObservations") or 0),
                    json_dumps(values),
                    stamp,
                    stamp,
                ),
            )
