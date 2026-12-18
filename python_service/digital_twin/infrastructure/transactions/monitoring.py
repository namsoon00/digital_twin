from digital_twin.modules.market_data.infrastructure import (
    transaction_writes as market_data_writes,
)
from digital_twin.modules.notifications.infrastructure import (
    transaction_writes as notifications_writes,
)
from digital_twin.modules.reasoning.infrastructure import (
    transaction_writes as reasoning_writes,
)
from contextlib import ExitStack
import copy
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List

from digital_twin.modules.notifications.public import NotificationIngressService
from digital_twin.modules.accounts.domain.accounts import AccountConfig, split_symbols
from digital_twin.modules.market_data.domain.crypto_market_signals import CRYPTO_TRANSITION_BASELINE_METADATA_KEY, crypto_transition_baseline
from digital_twin.shared_kernel.events import DomainEvent
from digital_twin.modules.market_data.domain.event_types import EXTERNAL_FACT_CHANGED
from digital_twin.modules.market_data.domain.events import alerts_detected_event, monitoring_cycle_completed_event, snapshot_collected_event
from digital_twin.modules.reasoning.domain.event_types import ONTOLOGY_REASONING_REQUESTED
from digital_twin.modules.news_intelligence.domain.event_types import RESEARCH_EVIDENCE_COLLECTED
from digital_twin.modules.notifications.domain.message_types import MARKET_OBSERVATION
from digital_twin.modules.market_data.domain.market_observations import apply_market_observation_outbox_baselines, apply_market_observation_reasoning_baselines, hydrate_market_observation_baselines, market_observation_delivery_admission, market_observation_delivery_cadence_minutes, market_observation_reasoning_candidates, market_observation_reasoning_symbols
from digital_twin.modules.market_data.domain.market_signal_transitions import prepare_market_signal_transition_metadata
from digital_twin.modules.market_data.domain.price_observation_episodes import persist_price_state, acknowledge_transitions
from digital_twin.modules.market_data.domain.smart_price_observations import movement_cadence
from digital_twin.modules.market_data.domain.price_observation_diagnostics import record_candidates
from digital_twin.modules.reasoning.domain.ontology_projection_input import compact_external_signals_for_ontology, compact_monitor_state_for_ontology, compact_monitor_state_for_reasoning_base, compact_monitor_state_for_reasoning_symbol, reasoning_snapshot_symbols
from digital_twin.modules.reasoning.contracts import compact_monitor_history_state, TEMPORAL_HISTORY_PROJECTION_VERSION
from digital_twin.modules.portfolio.domain.portfolio import AccountSnapshot, AlertEvent, account_snapshot_from_monitor_state, monitor_state_has_live_account_data
from digital_twin.modules.reasoning.domain.reasoning_source_snapshot import build_reasoning_source_snapshot
from digital_twin.modules.reasoning.infrastructure.source_packet_cache import SourcePacketCache
from digital_twin.modules.portfolio.contracts import MonitoringCycleRecordResult, MonitorSnapshotWriteBusy
from digital_twin.modules.reasoning.domain.verified_snapshot_reasoning import verified_monitor_snapshot_reasoning_event
from digital_twin.infrastructure.operational_common import json_dumps
from digital_twin.infrastructure.snapshot_payload_codec import snapshot_json_dumps, snapshot_json_loads, expanded_snapshot_json
from digital_twin.infrastructure.settings import utc_now
from digital_twin.modules.notifications.infrastructure.mysql_notification_jobs import MySQLNotificationJobStore
from digital_twin.infrastructure.mysql_operational_connection import MySQLOperationalConnection
from digital_twin.infrastructure.mysql_operational_events import domain_event_from_row, insert_domain_event_with_connection
from digital_twin.modules.reasoning.infrastructure.mysql_reasoning_ingress import ingress_reasoning_event_with_connection, active_reasoning_engine_with_connection
from digital_twin.modules.reasoning.infrastructure.mysql_rule_boundary_plan import MySQLRuleBoundaryPlan
from digital_twin.infrastructure.mysql_operational_helpers import _json_loads, _sent_key_hash


from digital_twin.modules.notifications.infrastructure.mysql_notification_config import MySQLNotificationTemplateStore
from digital_twin.infrastructure.mysql_market_stores import MySQLModelReviewJobStore


MONITOR_SNAPSHOT_STORAGE_CONTRACT = "monitor-snapshot-storage-v2-bounded-signals"


def bounded_monitor_snapshot_state(state: Dict[str, object], settings=None) -> Dict[str, object]:
    """Remove provider archives from the hot monitor row before MySQL writes.

    Collection and alert detection use the complete in-memory snapshot. Raw
    documents and normalized provider revisions have their own durable stores;
    the monitor row only needs the bounded factual projection used for replay,
    change detection, and the ABox source contract. Keeping those archives in
    this row caused the same multi-megabyte document to be rewritten several
    times in one realtime transaction.
    """

    source = state if isinstance(state, dict) else {}
    # Do not clone the archive just to replace it below. The compactors copy
    # their selected facts and leave the caller-owned provider payload intact.
    result = {
        key: copy.deepcopy(value)
        for key, value in source.items()
        if key != "externalSignals"
    }
    symbols = sorted({
        str(symbol or "").upper().strip()
        for group in ("positions", "watchlist")
        for symbol in (
            (source.get(group) or {}).keys()
            if isinstance(source.get(group), dict)
            else []
        )
        if str(symbol or "").strip()
    })
    signals = source.get("externalSignals")
    if isinstance(signals, dict):
        result["externalSignals"] = compact_external_signals_for_ontology(
            signals,
            target_symbols=symbols or None,
            settings=settings,
        )
    metadata = dict(result.get("metadata") or {})
    metadata["monitorSnapshotStorage"] = {
        "contractVersion": MONITOR_SNAPSHOT_STORAGE_CONTRACT,
        "providerArchivesEmbedded": False,
    }
    result["metadata"] = metadata
    return result


def monitoring_transaction_settings(settings=None) -> Dict[str, object]:
    """Give the atomic monitor commit headroom beyond ordinary point reads."""

    result = dict(settings or {})
    try:
        ordinary_timeout = int(float(result.get("mysqlOperationTimeoutSeconds") or 30))
    except (TypeError, ValueError):
        ordinary_timeout = 30
    try:
        monitor_timeout = int(float(result.get("monitoringMysqlOperationTimeoutSeconds") or 90))
    except (TypeError, ValueError):
        monitor_timeout = 90
    result["mysqlOperationTimeoutSeconds"] = str(max(ordinary_timeout, monitor_timeout, 30))
    return result


def snapshot_state_for_persistence(snapshot: AccountSnapshot, previous: Dict[str, object] = None, settings=None) -> Dict[str, object]:
    """Keep the last verified account data when a provider request fails.

    A temporary authentication failure is operational state, not a new
    portfolio state. Persisting it over the live snapshot made the next live
    cycle lose its price baseline and blocked the TypeDB ABox projection.
    The retained state carries a small failure marker so connection alerts can
    still count consecutive failures and report recovery.
    """
    current = snapshot.to_monitor_state()
    current_metadata = dict(current.get("metadata") or {})
    previous_metadata = (
        dict((previous or {}).get("metadata") or {})
        if isinstance(previous, dict)
        else {}
    )
    crypto_baseline = crypto_transition_baseline(snapshot.external_signals)
    if crypto_baseline:
        current_metadata[CRYPTO_TRANSITION_BASELINE_METADATA_KEY] = crypto_baseline
    elif isinstance(previous_metadata.get(CRYPTO_TRANSITION_BASELINE_METADATA_KEY), dict):
        # A stale or failed CoinGecko request must not erase the last
        # transition boundary. The next fresh observation compares with it.
        current_metadata[CRYPTO_TRANSITION_BASELINE_METADATA_KEY] = copy.deepcopy(
            previous_metadata[CRYPTO_TRANSITION_BASELINE_METADATA_KEY]
        )
    current["metadata"] = current_metadata
    if snapshot.has_live_account_data():
        current = hydrate_market_observation_baselines(current, previous or {})
        current = persist_price_state(current, previous or {}, settings)
    if snapshot.has_live_account_data() or not monitor_state_has_live_account_data(previous or {}):
        return bounded_monitor_snapshot_state(current, settings)

    retained = copy.deepcopy(previous)
    current_metadata = dict(current.get("metadata") or {})
    metadata = dict(retained.get("metadata") or {})
    failure = {
        "mode": str(snapshot.mode or ""),
        "status": str(snapshot.status or ""),
        "generatedAt": str(snapshot.generated_at or ""),
        "connectionFailureStreak": int(current_metadata.get("connectionFailureStreak") or 0),
    }
    metadata["connectionFailureStreak"] = failure["connectionFailureStreak"]
    metadata["lastConnectionFailure"] = failure
    retained["metadata"] = metadata
    return bounded_monitor_snapshot_state(retained, settings)


def reasoning_snapshot_for_persisted_boundary(
    snapshot: AccountSnapshot,
    persisted_state: Dict[str, object],
    *,
    payload_json: str = None,
) -> AccountSnapshot:
    """Rehydrate the exact normalized source boundary used by TypeDB.

    Provider objects can contain representation details that are normalized by
    monitor persistence. Comparing those mutable objects with a JSON-loaded
    previous state produced false company and corporate-action deltas even
    though two consecutive durable snapshots were identical.
    """

    # ``monitor_snapshots.payload_json`` is written with sorted object keys.
    # Canonicalize the in-memory copy the same way before running the delta
    # gate; otherwise a bounded map can select different rows solely because a
    # provider returned the same object in another insertion order.
    canonical_state = (
        snapshot_json_loads(payload_json if payload_json is not None else json_dumps(persisted_state))
        if isinstance(persisted_state, dict)
        else {}
    )
    persisted = account_snapshot_from_monitor_state(canonical_state)
    return persisted or snapshot


def market_observation_followup_symbols(
    events: Iterable[AlertEvent],
    account_id: object,
) -> List[str]:
    """Return raw observation symbols actually queued for notification.

    Only outboxed deterministic observations receive this scheduling marker.
    Suppressed candidates should not consume the live TypeDB priority lane.
    """
    account = str(account_id or "").strip()
    symbols = []
    for event in events or []:
        metadata = dict(getattr(event, "metadata", {}) or {})
        if (
            str(getattr(event, "account_id", "") or "").strip() != account
            or str(getattr(event, "rule", "") or "") != MARKET_OBSERVATION
            or not bool(metadata.get("observationOnly"))
            or metadata.get("reasoningFollowupRequired") is False
        ):
            continue
        symbol = str(getattr(event, "symbol", "") or "").upper().strip()
        if symbol and symbol not in symbols:
            symbols.append(symbol)
    return symbols


class MySQLMarketObservationReasoningAnchorStore(MySQLOperationalConnection):
    """Track queued and TypeDB-completed quote anchors independently."""

    def load(self, account_id: str) -> Dict[str, Dict[str, object]]:
        account = str(account_id or "").strip()
        if not account:
            return {}
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT symbol, completed_price, completed_at, pending_price,
                       pending_event_id, pending_at
                FROM market_observation_reasoning_anchors
                WHERE account_id = %s
                """,
                (account,),
            ).fetchall()
        return {
            str(row.get("symbol") or "").upper().strip(): {
                "completedPrice": float(row.get("completed_price") or 0),
                "completedAt": str(row.get("completed_at") or ""),
                "pendingPrice": float(row.get("pending_price") or 0),
                "pendingEventId": str(row.get("pending_event_id") or ""),
                "pendingAt": str(row.get("pending_at") or ""),
            }
            for row in rows or []
            if str(row.get("symbol") or "").strip()
        }

    @staticmethod
    def apply_to_state(state: Dict[str, object], anchors: Dict[str, Dict[str, object]]) -> Dict[str, object]:
        updated = copy.deepcopy(state or {})
        metadata = dict(updated.get("metadata") or {})
        baselines = dict(metadata.get("marketObservationBaselines") or {})
        changed = False
        for symbol, anchor in dict(anchors or {}).items():
            baseline = dict(baselines.get(symbol) or {})
            completed_price = float(anchor.get("completedPrice") or 0)
            pending_price = float(anchor.get("pendingPrice") or 0)
            if completed_price > 0:
                baseline["price"] = completed_price
                baseline["reasoningPrice"] = completed_price
                baseline["reasoningCompletedAt"] = str(anchor.get("completedAt") or "")
            if pending_price > 0 and str(anchor.get("pendingEventId") or ""):
                baseline["pendingReasoningPrice"] = pending_price
                baseline["pendingReasoningEventId"] = str(anchor.get("pendingEventId") or "")
                baseline["reasoningQueuedAt"] = str(anchor.get("pendingAt") or "")
            else:
                baseline.pop("pendingReasoningPrice", None)
                baseline.pop("pendingReasoningEventId", None)
            if baseline:
                baselines[symbol] = baseline
                changed = True
        if changed:
            metadata["marketObservationBaselines"] = baselines
            updated["metadata"] = metadata
        return updated

    def mark_pending_with_connection(
        self,
        connection,
        account_id: str,
        event_id: str,
        candidates: Iterable[Dict[str, object]],
        stamp: str,
    ) -> int:
        return market_data_writes.mark_reasoning_anchor_pending(
            connection=connection,
            account_id=account_id,
            event_id=event_id,
            candidates=candidates,
            stamp=stamp,
        )

    def complete(
        self,
        event_ids: Iterable[str],
        account_ids: Iterable[str] = None,
        symbols: Iterable[str] = None,
    ) -> Dict[str, object]:
        events = sorted({str(value or "").strip() for value in event_ids or [] if str(value or "").strip()})
        accounts = sorted({str(value or "").strip() for value in account_ids or [] if str(value or "").strip()})
        subjects = sorted({str(value or "").upper().strip() for value in symbols or [] if str(value or "").strip()})
        if not events:
            return {"status": "not-required", "completedCount": 0}
        clauses = ["pending_event_id IN (" + ", ".join(["%s"] * len(events)) + ")"]
        params = list(events)
        if accounts:
            clauses.append("account_id IN (" + ", ".join(["%s"] * len(accounts)) + ")")
            params.extend(accounts)
        if subjects:
            clauses.append("symbol IN (" + ", ".join(["%s"] * len(subjects)) + ")")
            params.extend(subjects)
        stamp = utc_now()
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE market_observation_reasoning_anchors
                SET completed_price = pending_price, completed_at = %s,
                    pending_price = 0, pending_event_id = '', pending_at = '', updated_at = %s
                WHERE """ + " AND ".join(clauses),
                tuple([stamp, stamp] + params),
            )
        return {
            "status": "completed",
            "completedCount": int(getattr(cursor, "rowcount", 0) or 0),
            "eventIds": events,
        }

    def release_pending(self, event_ids: Iterable[str]) -> Dict[str, object]:
        """Release orphaned reservations without advancing their price anchor."""

        events = sorted({
            str(value or "").strip()
            for value in event_ids or []
            if str(value or "").strip()
        })
        if not events:
            return {"status": "not-required", "releasedCount": 0, "eventIds": []}
        stamp = utc_now()
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE market_observation_reasoning_anchors
                SET pending_price = 0, pending_event_id = '', pending_at = '', updated_at = %s
                WHERE pending_event_id IN ("""
                + ", ".join(["%s"] * len(events))
                + ")",
                tuple([stamp] + events),
            )
        return {
            "status": "released",
            "releasedCount": int(getattr(cursor, "rowcount", 0) or 0),
            "eventIds": events,
        }

    def reconcile_completed_reasoning_jobs(
        self,
        deployment_id: str,
    ) -> Dict[str, object]:
        """Repair acknowledgements lost after a verified V2 queue commit.

        ``source_event_id`` is globally unique and a V2 job reaches completed
        only after exact requested-symbol coverage is verified. The repair is
        therefore an idempotent acknowledgement, not a second inference.
        """

        deployment = str(deployment_id or "").strip()
        if not deployment:
            return {
                "status": "not-configured",
                "completedCount": 0,
                "reason": "A V2 deployment id is required for anchor reconciliation.",
            }
        with self.connect() as connection:
            pending = connection.execute(
                """
                SELECT account_id, symbol, pending_event_id, pending_at
                FROM market_observation_reasoning_anchors
                WHERE pending_event_id <> ''
                ORDER BY pending_at ASC
                LIMIT 200
                """,
            ).fetchall()
        if not pending:
            return {"status": "unchanged", "completedCount": 0}

        completed_event_ids = set()
        completed_job_ids = set()
        boundary_verified_job_ids = set()
        active_event_ids = set()
        with self.connect() as connection:
            for anchor in pending:
                pending_event_id = str(anchor.get("pending_event_id") or "").strip()
                source_job = connection.execute(
                    """
                    SELECT scope_key, created_at
                    FROM reasoning_engine_jobs
                    WHERE deployment_id = %s AND source_event_id = %s
                    LIMIT 1
                    """,
                    (deployment, pending_event_id),
                ).fetchone() or {}
                scope_key = str(source_job.get("scope_key") or "").strip()
                if not scope_key:
                    continue
                survivors = connection.execute(
                    """
                    SELECT job_id, source_event_id, request_json, result_json
                    FROM reasoning_engine_jobs
                    WHERE deployment_id = %s
                      AND scope_key = %s
                      AND job_status = 'completed'
                      AND created_at >= %s
                    ORDER BY completed_at ASC
                    LIMIT 10
                    """,
                    (
                        deployment,
                        scope_key,
                        str(source_job.get("created_at") or anchor.get("pending_at") or ""),
                    ),
                ).fetchall()
                for survivor in survivors or []:
                    try:
                        request = json.loads(str(survivor.get("request_json") or "{}"))
                        result = json.loads(str(survivor.get("result_json") or "{}"))
                    except (TypeError, ValueError, json.JSONDecodeError):
                        continue
                    source_event = dict(request.get("sourceEvent") or {})
                    payload = dict(source_event.get("payload") or {})
                    if payload.get("candidateValidationReplay"):
                        continue
                    coalesced = dict(payload.get("coalescedReasoningChanges") or {})
                    source_event_ids = {
                        str(survivor.get("source_event_id") or "").strip(),
                        str(source_event.get("eventId") or source_event.get("event_id") or "").strip(),
                        *{
                            str(value or "").strip()
                            for value in coalesced.get("sourceEventIds") or []
                        },
                    }
                    evaluated_symbols = {
                        str(value or "").upper().strip()
                        for value in result.get("evaluated_symbols") or result.get("evaluatedSymbols") or []
                    }
                    if (
                        pending_event_id in source_event_ids
                        and str(anchor.get("symbol") or "").upper().strip() in evaluated_symbols
                    ):
                        completed_event_ids.add(pending_event_id)
                        completed_job_ids.add(str(survivor.get("job_id") or ""))
                        break

            unresolved = [
                anchor
                for anchor in pending
                if str(anchor.get("pending_event_id") or "").strip() not in completed_event_ids
            ]
            pending_boundaries = [
                str(anchor.get("pending_at") or "")
                for anchor in unresolved
                if str(anchor.get("pending_at") or "")
            ]
            if pending_boundaries:
                oldest_pending_at = min(
                    pending_boundaries
                )
                verified_rows = connection.execute(
                    """
                    SELECT job_id, source_snapshot_at,
                           JSON_EXTRACT(result_json, '$.evaluated_symbols') AS evaluated_symbols_json,
                           JSON_EXTRACT(result_json, '$.account_ids') AS account_ids_json
                    FROM reasoning_engine_jobs
                    WHERE deployment_id = %s
                      AND job_status = 'completed'
                      AND source_snapshot_at >= %s
                      AND COALESCE(JSON_UNQUOTE(JSON_EXTRACT(result_json, '$.insight_dispatch_status')), '') <> 'validation-delivery-blocked'
                    ORDER BY completed_at DESC
                    LIMIT 1000
                    """,
                    (deployment, oldest_pending_at),
                ).fetchall()
                verified_completions = []
                for row in verified_rows or []:
                    try:
                        evaluated_symbols = {
                            str(value or "").upper().strip()
                            for value in json.loads(
                                str(row.get("evaluated_symbols_json") or "[]")
                            )
                        }
                        account_ids = {
                            str(value or "").strip()
                            for value in json.loads(str(row.get("account_ids_json") or "[]"))
                        }
                    except (TypeError, ValueError, json.JSONDecodeError):
                        continue
                    source_snapshot_at = str(row.get("source_snapshot_at") or "")
                    if not source_snapshot_at or not evaluated_symbols or not account_ids:
                        continue
                    verified_completions.append((row, evaluated_symbols, account_ids))

                for anchor in unresolved:
                    pending_event_id = str(anchor.get("pending_event_id") or "").strip()
                    pending_at = str(anchor.get("pending_at") or "")
                    symbol = str(anchor.get("symbol") or "").upper().strip()
                    account_id = str(anchor.get("account_id") or "").strip()
                    for row, evaluated_symbols, account_ids in verified_completions:
                        if (
                            str(row.get("source_snapshot_at") or "") >= pending_at
                            and symbol in evaluated_symbols
                            and account_id in account_ids
                        ):
                            completed_event_ids.add(pending_event_id)
                            job_id = str(row.get("job_id") or "")
                            completed_job_ids.add(job_id)
                            boundary_verified_job_ids.add(job_id)
                            break

            active_rows = connection.execute(
                """
                SELECT source_event_id, request_json
                FROM reasoning_engine_jobs
                WHERE deployment_id = %s
                  AND job_status IN (
                      'queued', 'retry', 'processing',
                      'awaiting_source', 'awaiting_world_projection'
                  )
                """,
                (deployment,),
            ).fetchall()
            for row in active_rows or []:
                source_event_id = str(row.get("source_event_id") or "").strip()
                if source_event_id:
                    active_event_ids.add(source_event_id)
                try:
                    request = json.loads(str(row.get("request_json") or "{}"))
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                source_event = dict(request.get("sourceEvent") or {})
                payload = dict(source_event.get("payload") or {})
                coalesced = dict(payload.get("coalescedReasoningChanges") or {})
                active_event_ids.update({
                    str(value or "").strip()
                    for value in [
                        source_event.get("eventId") or source_event.get("event_id"),
                        *(coalesced.get("sourceEventIds") or []),
                    ]
                    if str(value or "").strip()
                })

        try:
            pending_timeout_seconds = int(
                getattr(self, "runtime_settings", {}).get(
                    "marketObservationReasoningPendingTimeoutSeconds"
                )
                or 3600
            )
        except (TypeError, ValueError):
            pending_timeout_seconds = 3600
        pending_timeout_seconds = max(600, min(pending_timeout_seconds, 86400))
        stale_before = datetime.now(timezone.utc) - timedelta(seconds=pending_timeout_seconds)
        orphan_event_ids = set()
        for anchor in pending:
            pending_event_id = str(anchor.get("pending_event_id") or "").strip()
            if pending_event_id in completed_event_ids or pending_event_id in active_event_ids:
                continue
            pending_at = str(anchor.get("pending_at") or "").strip()
            try:
                pending_datetime = datetime.fromisoformat(pending_at.replace("Z", "+00:00"))
                if pending_datetime.tzinfo is None:
                    pending_datetime = pending_datetime.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
            if pending_datetime <= stale_before:
                orphan_event_ids.add(pending_event_id)

        # Re-run only the completed job's publication transaction. This does
        # not repeat TypeDB inference: it writes the durable receipt and moves
        # the matching anchor atomically using the already persisted result.
        # A failed repair deliberately leaves the anchor pending instead of
        # acknowledging reasoning without proof.
        receipt_repair = self.repair_completed_reasoning_receipts(completed_job_ids)
        repaired_event_ids = set(receipt_repair.get("eventIds") or [])
        repair_errors = list(receipt_repair.get("errors") or [])
        count = len(repaired_event_ids)
        release = self.release_pending(sorted(orphan_event_ids))
        released_count = int(release.get("releasedCount") or 0)
        return {
            "status": "reconciled" if count or released_count else "unchanged",
            "completedCount": count,
            "releasedCount": released_count,
            "eventIds": sorted(completed_event_ids),
            "receiptEventIds": sorted(repaired_event_ids),
            "receiptRepairErrors": repair_errors,
            "releasedEventIds": sorted(orphan_event_ids),
            "reasoningJobIds": sorted(completed_job_ids),
            "boundaryVerifiedReasoningJobIds": sorted(boundary_verified_job_ids),
        }

    def repair_completed_reasoning_receipts(self, completed_job_ids: Iterable[str]) -> Dict[str, object]:
        """Publish receipts for already inferred jobs without repeating inference."""

        job_ids = sorted({str(value or "").strip() for value in completed_job_ids or [] if str(value or "").strip()})
        if not job_ids:
            return {"eventIds": [], "errors": []}
        from digital_twin.modules.reasoning.infrastructure.mysql_engine_runtime import MySQLReasoningEngineJobStore

        job_store = MySQLReasoningEngineJobStore(getattr(self, "runtime_settings", {}) or {})
        with self.connect() as connection:
            placeholders = ",".join(["%s"] * len(job_ids))
            completed_rows = connection.execute(
                "SELECT job_id, result_json FROM reasoning_engine_jobs "
                "WHERE job_id IN (" + placeholders + ") AND job_status = 'completed'",
                tuple(job_ids),
            ).fetchall()
        event_ids = set()
        errors = []
        for row in completed_rows or []:
            try:
                repair = job_store.repair_completed_receipts(
                    str(row.get("job_id") or "")
                )
                event_ids.update(repair.get("eventIds") or [])
            except Exception as error:  # repair is retried on the next monitor cycle
                errors.append(str(error)[:300])
        return {"eventIds": sorted(event_ids), "errors": errors}


class MySQLMonitorStore(MySQLOperationalConnection):
    def __init__(self, settings: Dict[str, str] = None):
        super().__init__(settings)
        self._source_packet_cache = SourcePacketCache()
        self.rule_boundary_plan = MySQLRuleBoundaryPlan()
        self.payload = {"previous": self.load_previous(), "sent": self.load_sent()}

    def load_previous(self) -> Dict[str, object]:
        with self.connect() as connection:
            rows = connection.execute("SELECT account_id, payload_json FROM monitor_snapshots").fetchall()
        previous = {}
        for row in rows:
            previous[row["account_id"]] = snapshot_json_loads(row["payload_json"], {})
        return previous

    def latest_account_state(self, account_id):
        """Cheap revision probe; expand only a changed account's durable row."""
        with self.connect() as connection:
            row = connection.execute("SELECT generated_at FROM monitor_snapshots WHERE account_id=%s", (account_id,)).fetchone()
            cached = self.previous.get(account_id) or {}
            if not row:
                return {}
            if cached.get("generatedAt") == row["generated_at"]:
                return cached
            row = connection.execute("SELECT payload_json FROM monitor_snapshots WHERE account_id=%s", (account_id,)).fetchone()
        state = snapshot_json_loads(row["payload_json"]) if row else {}
        self.previous[account_id] = state
        return state

    def latest_delivered_company_change_report(
        self,
        account_id: str,
        symbol: str,
    ) -> Dict[str, object]:
        """Read the last delivered factual report without loading notification workflows."""

        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT job_id, updated_at, payload_json
                FROM notification_jobs
                WHERE account_id = %s
                  AND symbol = %s
                  AND message_type = 'informationUpdate'
                  AND status = 'done'
                ORDER BY updated_at DESC, job_id DESC
                LIMIT 40
                """,
                (str(account_id or ""), str(symbol or "").upper().strip()),
            ).fetchall()
        for row in rows or []:
            payload = _json_loads(row.get("payload_json"), {})
            context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
            report = context.get("companyChangeReport")
            if not isinstance(report, dict):
                continue
            delivered = dict(report)
            delivered["deliveredAt"] = str(row.get("updated_at") or "")
            delivered["notificationJobId"] = str(row.get("job_id") or "")
            return delivered
        return {}

    def lock_previous_states_with_connection(
        self,
        connection,
        account_ids: Iterable[str],
    ) -> Dict[str, Dict[str, object]]:
        """Lock and load the authoritative account snapshots for one cycle.

        Monitor workers keep an in-memory read model for fast detection. That
        cache is intentionally not a concurrency primitive: another process
        may have advanced an alert anchor since this worker started. Locking
        the account rows in stable order serializes the final outbox admission
        and prevents a stale cycle from restoring an older anchor.
        """

        accounts = sorted({
            str(account_id or "").strip()
            for account_id in account_ids or []
            if str(account_id or "").strip()
        })
        if not accounts:
            return {}
        placeholders = ", ".join(["%s"] * len(accounts))
        rows = connection.execute(
            "SELECT account_id, payload_json FROM monitor_snapshots "
            "WHERE account_id IN (" + placeholders + ") ORDER BY account_id FOR UPDATE",
            tuple(accounts),
        ).fetchall()
        return {
            str(row.get("account_id") or ""): dict(snapshot_json_loads(row.get("payload_json"), {}) or {})
            for row in rows or []
            if str(row.get("account_id") or "").strip()
        }

    def snapshot_metadata(self, account_id: str) -> Dict[str, object]:
        """Read the snapshot boundary without decoding its full payload.

        Isolated ontology scheduling calls this before a TypeDB generation.
        Keeping it narrow prevents a large research archive from becoming a
        prerequisite for learning that a newer source snapshot is still due.
        """
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT account_id, mode, status, generated_at, updated_at
                FROM monitor_snapshots
                WHERE account_id = %s
                LIMIT 1
                """,
                (str(account_id or ""),),
            ).fetchone() or {}
        return {
            "accountId": str(row.get("account_id") or account_id or ""),
            "mode": str(row.get("mode") or ""),
            "status": str(row.get("status") or ""),
            "generatedAt": str(row.get("generated_at") or ""),
            "updatedAt": str(row.get("updated_at") or ""),
        }

    def load_history(self, account_id: str, limit: int = 6) -> List[Dict[str, object]]:
        with self.connect() as connection:
            # New rows carry a compact temporal projection.  Do not deserialize
            # the research archive for every historical snapshot in the live
            # TypeDB path.  A small raw fallback keeps pre-migration history
            # usable until fresh monitor cycles replace it.
            rows = connection.execute(
                """
                SELECT projection_payload_json AS payload_json FROM monitor_snapshot_history
                WHERE account_id = %s
                  AND projection_payload_json <> ''
                ORDER BY generated_at DESC
                LIMIT %s
                """,
                (str(account_id or ""), max(1, int(limit or 6))),
            ).fetchall()
            if not rows:
                rows = connection.execute(
                    """
                    SELECT payload_json FROM monitor_snapshot_history
                    WHERE account_id = %s
                    ORDER BY generated_at DESC
                    LIMIT %s
                    """,
                    (str(account_id or ""), min(6, max(1, int(limit or 6)))),
                ).fetchall()
        history = [snapshot_json_loads(row["payload_json"], {}) for row in reversed(rows)]
        return [item for item in history if item]

    def load_temporal_history(self, account_id: str, limit: int = 6) -> List[Dict[str, object]]:
        """Read the small window input; leave the immutable replay reader intact.

        Older rows fall back to the exact broad projection, never to a newer
        snapshot or an empty-history success. Backfill is explicit maintenance,
        not a write or a full-history migration in this latency-sensitive read.
        """
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT generated_at, temporal_projection_version,
                       temporal_payload_json AS payload_json, 1 AS prepared
                FROM monitor_snapshot_history
                WHERE account_id = %s
                ORDER BY generated_at DESC LIMIT %s
                """,
                (str(account_id or ""), max(1, int(limit or 6))),
            ).fetchall()
            # Do not reference the broad LONGTEXT, even in a CASE/WHERE:
            # InnoDB can still fetch that off-page document. An entirely
            # prepared newest window is the same selection as load_history,
            # because its writer atomically persists both projections.
            if rows and not all(row["temporal_projection_version"] == TEMPORAL_HISTORY_PROJECTION_VERSION
                                and row["payload_json"] for row in rows):
                rows = connection.execute(
                    """
                    SELECT generated_at, projection_payload_json AS payload_json, 0 AS prepared
                    FROM monitor_snapshot_history
                    WHERE account_id = %s AND projection_payload_json <> ''
                    ORDER BY generated_at DESC LIMIT %s
                    """,
                    (str(account_id or ""), max(1, int(limit or 6))),
                ).fetchall()
            if not rows:
                rows = connection.execute(
                    """
                    SELECT generated_at, payload_json, 0 AS prepared FROM monitor_snapshot_history
                    WHERE account_id = %s ORDER BY generated_at DESC LIMIT %s
                    """,
                    (str(account_id or ""), min(6, max(1, int(limit or 6)))),
                ).fetchall()
        history = []
        for row in reversed(rows):
            # A corrupt historical input must fail, not look like absent data.
            value = snapshot_json_loads(row["payload_json"])
            if not isinstance(value, dict):
                raise ValueError("Temporal history snapshot is not an object")
            if row["prepared"] and (not value or value.get("generatedAt") != row["generated_at"]):
                raise ValueError("Temporal history snapshot does not match its source clock")
            if value:
                history.append(value if row["prepared"] else compact_monitor_history_state(value))
        return history

    def backfill_temporal_history(self, account_id: str, limit: int = 96) -> Dict[str, int]:
        """Prepare bounded retained history without changing its source or clocks."""
        with self.connect() as connection:
            candidates = connection.execute(
                """
                SELECT generated_at FROM monitor_snapshot_history
                WHERE account_id = %s AND projection_payload_json <> ''
                  AND (temporal_projection_version <> %s OR temporal_payload_json IS NULL
                       OR temporal_payload_json = '')
                ORDER BY generated_at DESC LIMIT %s
                """,
                (str(account_id or ""), TEMPORAL_HISTORY_PROJECTION_VERSION, max(1, min(500, int(limit)))),
            ).fetchall()
        counts = {"selected": len(candidates), "updated": 0, "racedOrDeleted": 0}
        for candidate in candidates:
            key = (str(account_id or ""), candidate["generated_at"])
            with self.connect() as connection:
                row = connection.execute(
                    """SELECT projection_payload_json, SHA2(projection_payload_json, 256) AS fingerprint
                       FROM monitor_snapshot_history WHERE account_id = %s AND generated_at = %s""",
                    key,
                ).fetchone()
            if not row or not row["projection_payload_json"]:
                counts["racedOrDeleted"] += 1
                continue
            value = snapshot_json_loads(row["projection_payload_json"])
            if not isinstance(value, dict):
                raise ValueError("Temporal history snapshot is not an object")
            prepared = json_dumps(compact_monitor_history_state(value))
            with self.transaction() as connection:
                updated = connection.execute(
                    """
                    UPDATE monitor_snapshot_history
                    SET temporal_payload_json = %s, temporal_projection_version = %s
                    WHERE account_id = %s AND generated_at = %s
                      AND SHA2(projection_payload_json, 256) = %s
                      AND (temporal_projection_version <> %s OR temporal_payload_json IS NULL
                           OR temporal_payload_json = '')
                    """,
                    (prepared, TEMPORAL_HISTORY_PROJECTION_VERSION, *key,
                     row["fingerprint"], TEMPORAL_HISTORY_PROJECTION_VERSION),
                ).rowcount
            counts["updated" if updated else "racedOrDeleted"] += 1
        return counts

    def reasoning_snapshot_state_at(
        self,
        account_id: str,
        generated_at: str,
        target_symbols=None,
    ) -> Dict[str, object]:
        """Read the immutable monitor snapshot named by a reasoning request."""

        del target_symbols  # Historical projection rows are already compact ontology inputs.
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT COALESCE(NULLIF(projection_payload_json, ''), payload_json) AS payload_json
                FROM monitor_snapshot_history
                WHERE account_id = %s AND generated_at = %s
                LIMIT 1
                """,
                (str(account_id or ""), str(generated_at or "")),
            ).fetchone() or {}
        payload = snapshot_json_loads(
            row.get("payload_json"),
            {},
        )
        return dict(payload or {}) if isinstance(payload, dict) else {}

    def reasoning_snapshot_metadata_at(
        self,
        account_id: str,
        generated_at: str,
    ) -> Dict[str, object]:
        state = self.reasoning_snapshot_state_at(account_id, generated_at)
        if not state:
            return {}
        return {
            "accountId": str(state.get("accountId") or account_id or ""),
            "mode": str(state.get("mode") or ""),
            "status": str(state.get("status") or ""),
            "generatedAt": str(state.get("generatedAt") or generated_at or ""),
        }

    def reasoning_source_snapshot_state(
        self,
        snapshot_id: str,
        target_symbols=None,
    ) -> Dict[str, object]:
        """Read one immutable, queue-owned reasoning source packet."""

        del target_symbols  # The packet is already bounded and replayable.
        return self.reasoning_source_snapshot_owned_state(snapshot_id)

    def reasoning_source_snapshot_owned_state(self, snapshot_id: str, timings=None) -> Dict[str, object]:
        """Decode directly into caller-owned facts, without an expanded JSON round trip."""
        started = time.perf_counter()
        try:
            serialized = self._reasoning_source_snapshot_payload(snapshot_id)
        finally:
            if timings is not None:
                timings["inputSourcePacketReadMs"] = round((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        try:
            payload = snapshot_json_loads(serialized, {})
        except json.JSONDecodeError:
            payload = {}
        finally:
            if timings is not None:
                timings["inputSourcePacketDecodeMs"] = round((time.perf_counter() - started) * 1000)
        return payload if isinstance(payload, dict) else {}

    def reasoning_source_snapshot_json(self, snapshot_id: str) -> str:
        """Compatibility port for consumers that need expanded serialized facts."""
        return expanded_snapshot_json(self._reasoning_source_snapshot_payload(snapshot_id))

    def _reasoning_source_snapshot_payload(self, snapshot_id: str) -> str:
        """Read an exact packet, rechecking durable authority on every cache hit.

        Missing rows and DB failures never fall back to cached data. Corrections
        load both fingerprint and payload from the same new row read. The cache
        belongs to this repository/database instance, not a process global.
        """
        snapshot_id = str(snapshot_id or "")
        cached = self._source_packet_cache.get(snapshot_id)
        with self.connect() as connection:
            if cached is not None:
                row = connection.execute(
                    "SELECT /* operation:reasoning-source-authority */ fingerprint FROM verified_reasoning_source_snapshots "
                    "WHERE snapshot_id = %s LIMIT 1",
                    (snapshot_id,),
                ).fetchone() or {}
                if row and str(row.get("fingerprint") or "") == cached[0]:
                    return cached[1]
                self._source_packet_cache.discard(snapshot_id)
            row = connection.execute(
                """
                SELECT /* operation:reasoning-source-payload */ fingerprint, payload_json
                FROM verified_reasoning_source_snapshots
                WHERE snapshot_id = %s
                LIMIT 1
                """,
                (snapshot_id,),
            ).fetchone() or {}
            if not row:
                from ..mysql_history_archive import read_archived_row
                row = read_archived_row(connection, "verified_reasoning_source_snapshots",
                                        {"snapshot_id": snapshot_id}) or {}
        # Cache encoded storage bytes, not the much larger expanded document.
        # Evidence envelopes are verified on every decode, including cache hits.
        payload_json = row.get("payload_json") or ""
        self._source_packet_cache.put(snapshot_id, str(row.get("fingerprint") or ""), payload_json)
        return payload_json

    def reasoning_source_snapshot_metadata(self, snapshot_id: str) -> Dict[str, object]:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT snapshot_id, account_id, provider, mode, status,
                       generated_at, contract_version, fingerprint
                FROM verified_reasoning_source_snapshots
                WHERE snapshot_id = %s
                LIMIT 1
                """,
                (str(snapshot_id or ""),),
            ).fetchone() or {}
            if not row:
                from ..mysql_history_archive import read_archived_row
                row = read_archived_row(connection, "verified_reasoning_source_snapshots",
                                        {"snapshot_id": str(snapshot_id or "")}) or {}
        if not row:
            return {}
        return {
            "snapshotId": str(row.get("snapshot_id") or ""),
            "accountId": str(row.get("account_id") or ""),
            "provider": str(row.get("provider") or ""),
            "mode": str(row.get("mode") or ""),
            "status": str(row.get("status") or ""),
            "generatedAt": str(row.get("generated_at") or ""),
            "contractVersion": str(row.get("contract_version") or ""),
            "fingerprint": str(row.get("fingerprint") or ""),
        }

    def load_sent(self) -> Dict[str, object]:
        with self.connect() as connection:
            rows = connection.execute("SELECT sent_key, sent_at FROM monitor_sent").fetchall()
        return {row["sent_key"]: row["sent_at"] for row in rows}

    @property
    def previous(self) -> Dict[str, object]:
        return self.payload["previous"]

    @property
    def sent(self) -> Dict[str, object]:
        return self.payload["sent"]

    def refresh_market_observation_reasoning_anchors(self, account_id: str) -> Dict[str, object]:
        account = str(account_id or "").strip()
        state = self.previous.get(account) or {}
        if not account or not isinstance(state, dict):
            return state
        try:
            anchors = MySQLMarketObservationReasoningAnchorStore(self.runtime_settings).load(account)
        except Exception:
            return state
        updated = MySQLMarketObservationReasoningAnchorStore.apply_to_state(state, anchors)
        self.previous[account] = updated
        return updated

    def upsert_snapshot_state_with_connection(
        self,
        connection,
        account_id: str,
        state: Dict[str, object],
        stamp: str = "",
        previous_state: Dict[str, object] = None,
        active_engine_version: str = "",
    ) -> str:
        updated_at = stamp or utc_now()
        generated_at = str(state.get("generatedAt") or updated_at)
        reasoning_state = dict(state or {})
        reasoning_state["generatedAt"] = generated_at
        temporal_projection = compact_monitor_state_for_ontology(
            state,
            settings=self.runtime_settings,
        )
        source_snapshot = build_reasoning_source_snapshot(
            account_id,
            reasoning_state,
            previous_state=previous_state,
            settings=self.runtime_settings,
        )
        # Reuse only values prepared from this transaction's final state and
        # locked previous state. Never carry these across monitor cycles.
        references = str(self.runtime_settings.get("snapshotEvidenceReferencesEnabled", "0")) == "1"
        payload_json = snapshot_json_dumps(state, references=references)
        previous_projection = (
            (source_snapshot["payload"].get("metadata") or {}).get("previousMonitorState") or {}
            if isinstance(previous_state, dict) and previous_state else {}
        )
        market_data_writes.upsert_monitor_snapshot(
            connection=connection,
            account_id=account_id,
            generated_at=generated_at,
            state=state,
            updated_at=updated_at,
            payload_json=payload_json,
        )
        # V2 consumes the immutable source packet below. Do not maintain a
        # second, mutable per-symbol V1 copy of the same evidence. Read the
        # durable control pointer in this transaction, never a stale env flag.
        engine_version = active_engine_version or active_reasoning_engine_with_connection(connection)["engineVersion"]
        if engine_version == "v2":
            connection.execute("DELETE FROM monitor_snapshot_reasoning_inputs WHERE account_id = %s", (account_id,))
        else:
            self.upsert_reasoning_snapshot_inputs_with_connection(
                connection, account_id, state, generated_at=generated_at,
                stamp=updated_at, previous_state=previous_state,
                previous_projection=previous_projection,
            )
        market_data_writes.upsert_monitor_snapshot_history(
            connection=connection,
            account_id=account_id,
            generated_at=generated_at,
            state=state,
            temporal_projection=temporal_projection,
            updated_at=updated_at,
            payload_json=payload_json,
            references=references,
        )
        reasoning_writes.insert_verified_source_snapshot(
            connection=connection,
            source_snapshot=source_snapshot,
            updated_at=updated_at,
            references=references,
        )
        return payload_json

    def upsert_reasoning_snapshot_inputs_with_connection(
        self,
        connection,
        account_id: str,
        state: Dict[str, object],
        *,
        generated_at: str = "",
        stamp: str = "",
        previous_state: Dict[str, object] = None,
        previous_projection: Dict[str, object] = None,
    ) -> None:
        return reasoning_writes.upsert_reasoning_snapshot_inputs(
            connection=connection,
            account_id=account_id,
            state=state,
            generated_at=generated_at,
            stamp=stamp,
            previous_state=previous_state,
            _runtime_settings=self.runtime_settings,
            previous_projection=previous_projection,
        )

    def upsert_snapshot_state(
        self,
        account_id: str,
        state: Dict[str, object],
        previous_state: Dict[str, object] = None,
    ) -> None:
        with self.transaction() as connection:
            self.upsert_snapshot_state_with_connection(
                connection,
                account_id,
                state,
                previous_state=previous_state,
            )

    def backfill_reasoning_snapshot_inputs(self, account_ids: Iterable[str] = None) -> int:
        """Seed current target-scoped inputs once during a rolling rollout.

        This is a cache-only migration helper. It locks and reads the current
        source row in the same transaction as the cache write, so it cannot
        overwrite a newer monitor generation with a stale process-local copy.
        Normal monitor commits keep the cache current afterwards.
        """

        requested = sorted({
            str(account_id or "").strip()
            for account_id in account_ids or []
            if str(account_id or "").strip()
        })
        with self.transaction() as connection:
            sql = "SELECT account_id, generated_at, payload_json FROM monitor_snapshots"
            params = ()
            if requested:
                placeholders = ", ".join(["%s"] * len(requested))
                sql += " WHERE account_id IN (" + placeholders + ")"
                params = tuple(requested)
            rows = connection.execute(sql + " FOR UPDATE", params).fetchall()
            count = 0
            stamp = utc_now()
            for row in rows:
                state = snapshot_json_loads(row.get("payload_json"), {})
                if not isinstance(state, dict):
                    continue
                self.upsert_reasoning_snapshot_inputs_with_connection(
                    connection,
                    str(row.get("account_id") or ""),
                    state,
                    generated_at=str(row.get("generated_at") or state.get("generatedAt") or stamp),
                    stamp=stamp,
                )
                count += 1
        return count

    def save_snapshot(self, snapshot: AccountSnapshot) -> None:
        previous_state = self.previous.get(snapshot.account_id)
        state = snapshot_state_for_persistence(snapshot, previous_state)
        self.upsert_snapshot_state(snapshot.account_id, state, previous_state=previous_state)
        self.previous[snapshot.account_id] = state

    def sent_entries(self, events: Iterable[AlertEvent], stamp: str) -> Dict[str, str]:
        entries: Dict[str, str] = {}
        for event in events:
            entries[event.key] = stamp
            entries[event.cadence_key()] = stamp
        return entries

    def mark_sent_with_connection(self, connection, events: Iterable[AlertEvent], stamp: str) -> Dict[str, str]:
        return notifications_writes.mark_monitor_alerts_sent(
            connection=connection,
            events=events,
            stamp=stamp,
            _sent_entries=self.sent_entries,
        )

    def mark_sent(self, events: Iterable[AlertEvent]) -> None:
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self.transaction() as connection:
            entries = self.mark_sent_with_connection(connection, events, stamp)
        self.sent.update(entries)

    def record_cycle(
        self,
        account_ids: List[str],
        snapshots: List[AccountSnapshot],
        alert_events: List[AlertEvent],
        dry_run: bool = False,
        delivery_guard=None,
        source_snapshot_replay: bool = False,
        expected_previous=None,
        required_deployment_id="",
    ):
        from digital_twin.infrastructure.operational_store import monitoring_cycle_recorder
        from digital_twin.infrastructure.time_series_factory import build_versioned_time_series_store

        return monitoring_cycle_recorder(
            self.runtime_settings,
            self,
            build_versioned_time_series_store(self.runtime_settings),
        ).record_cycle(
            account_ids,
            snapshots,
            alert_events,
            dry_run=dry_run,
            delivery_guard=delivery_guard,
            source_snapshot_replay=source_snapshot_replay,
            expected_previous=expected_previous,
            required_deployment_id=required_deployment_id,
        )

    def write(self) -> None:
        pass


class MySQLOntologyReasoningMonitorStore(MySQLMonitorStore):
    """Read only the target-scoped source cache used by live TypeDB replay.

    ``MySQLMonitorStore`` deliberately retains the complete provider archive
    for research and notification reconstruction.  The reasoning worker must
    not load that archive merely to materialise one selected symbol.  This
    adapter is intentionally read-only and is only valid with
    ``source_snapshot_replay=True``.
    """

    def __init__(self, settings: Dict[str, str] = None):
        # Do not call ``MySQLMonitorStore.__init__``: its normal role is to
        # deserialize every raw monitor snapshot.  A persistent sidecar must
        # start without that cost even before it knows which symbol is next.
        MySQLOperationalConnection.__init__(self, settings)
        self._source_packet_cache = SourcePacketCache()
        self.payload = {"previous": {}, "sent": self.load_sent()}
        self._reasoning_state_cache = {}

    def load_previous(self) -> Dict[str, object]:
        return {}

    @staticmethod
    def _symbols(target_symbols) -> List[str]:
        return sorted({
            str(symbol or "").upper().strip()
            for symbol in target_symbols or []
            if str(symbol or "").strip()
        })

    @staticmethod
    def _merge_external_signals(base: Dict[str, object], incoming: Dict[str, object]) -> Dict[str, object]:
        result = copy.deepcopy(base or {}) if isinstance(base, dict) else {}
        for key, value in (incoming or {}).items():
            if isinstance(value, dict) and isinstance(result.get(key), dict):
                result[key] = {**result[key], **copy.deepcopy(value)}
            else:
                result[key] = copy.deepcopy(value)
        return result

    def legacy_snapshot_state(self, account_id: str) -> Dict[str, object]:
        """Use one raw account row only while a rolling upgrade builds cache."""

        try:
            with self.connect() as connection:
                row = connection.execute(
                    "SELECT payload_json FROM monitor_snapshots WHERE account_id = %s LIMIT 1",
                    (str(account_id or ""),),
                ).fetchone() or {}
        except Exception:
            return {}
        payload = snapshot_json_loads(row.get("payload_json"), {})
        return dict(payload or {}) if isinstance(payload, dict) else {}

    def reasoning_snapshot_state(
        self,
        account_id: str,
        target_symbols=None,
    ) -> Dict[str, object]:
        """Rehydrate only the base row and the selected symbol input rows."""

        normalized_account_id = str(account_id or "").strip()
        selected_symbols = self._symbols(target_symbols)
        cache_key = (normalized_account_id, tuple(selected_symbols))
        if cache_key in self._reasoning_state_cache:
            state = self._reasoning_state_cache[cache_key]
            return copy.deepcopy(state) if isinstance(state, dict) else {}
        if not normalized_account_id:
            return {}
        selection_sql = ""
        params = [normalized_account_id]
        if selected_symbols:
            placeholders = ", ".join(["%s"] * len(selected_symbols))
            selection_sql = " AND (symbol = '' OR symbol IN (" + placeholders + "))"
            params.extend(selected_symbols)
        try:
            with self.connect() as connection:
                rows = connection.execute(
                    "SELECT generated_at, symbol, payload_json "
                    "FROM monitor_snapshot_reasoning_inputs "
                    "WHERE account_id = %s" + selection_sql,
                    tuple(params),
                ).fetchall()
        except Exception:
            rows = []
        base_row = next((row for row in rows if not str(row.get("symbol") or "")), None)
        if not base_row:
            # Older deployments have the raw source and mailbox event but no
            # cache table yet. Correctness wins for that one rolling-upgrade
            # turn; subsequent monitor commits populate the small rows.
            fallback = self.legacy_snapshot_state(normalized_account_id)
            if fallback:
                self.payload["previous"][normalized_account_id] = fallback
            return copy.deepcopy(fallback)
        base = snapshot_json_loads(base_row.get("payload_json"), {})
        if not isinstance(base, dict):
            return {}
        expected_generated_at = str(base_row.get("generated_at") or base.get("generatedAt") or "")
        state = copy.deepcopy(base)
        state["accountId"] = str(state.get("accountId") or normalized_account_id)
        state["generatedAt"] = str(state.get("generatedAt") or expected_generated_at)
        signals = dict(state.get("externalSignals") or {}) if isinstance(state.get("externalSignals"), dict) else {}
        for row in rows:
            symbol = str(row.get("symbol") or "").upper().strip()
            if not symbol or str(row.get("generated_at") or "") != expected_generated_at:
                continue
            payload = snapshot_json_loads(row.get("payload_json"), {})
            source_signals = payload.get("externalSignals") if isinstance(payload, dict) else {}
            if isinstance(source_signals, dict):
                signals = self._merge_external_signals(signals, source_signals)
        if signals:
            state["externalSignals"] = signals
        self._reasoning_state_cache[cache_key] = copy.deepcopy(state)
        self.payload["previous"][normalized_account_id] = copy.deepcopy(state)
        return copy.deepcopy(state)

    def save_snapshot(self, _snapshot: AccountSnapshot) -> None:
        raise RuntimeError("Ontology reasoning snapshot replay store is read-only")

    def upsert_snapshot_state_with_connection(self, *_args, **_kwargs) -> None:
        raise RuntimeError("Ontology reasoning snapshot replay store must not persist source snapshots")

class MySQLMonitoringCycleRecorder(MySQLOperationalConnection):
    # Preserve the account lock and atomic outbox boundary. A contended
    # statement rolls back the cycle so the next turn can use current inputs.
    _lock_wait_timeout_seconds = 5

    def __init__(
        self,
        settings: Dict[str, str] = None,
        monitor_store: MySQLMonitorStore = None,
        market_time_series_store=None,
        notification_ingress=None,
        snapshot_write_turn=None,
    ):
        effective_settings = monitoring_transaction_settings(settings)
        self.monitor_store = monitor_store
        self.market_time_series_store = market_time_series_store
        self.snapshot_write_turn = snapshot_write_turn
        super().__init__(effective_settings)
        if self.monitor_store is None:
            self.monitor_store = MySQLMonitorStore(effective_settings)
        self.rule_boundary_plan = getattr(self.monitor_store, "rule_boundary_plan", None) or MySQLRuleBoundaryPlan()
        if self.market_time_series_store is None:
            from digital_twin.infrastructure.time_series_factory import build_versioned_time_series_store

            self.market_time_series_store = build_versioned_time_series_store(effective_settings)
        if not callable(getattr(self.market_time_series_store, "record_snapshots_with_connection", None)):
            raise TypeError(
                "Monitoring cycle recorder requires a transaction-compatible market time-series store"
            )
        self.market_observation_anchor_store = MySQLMarketObservationReasoningAnchorStore(
            self.runtime_settings
        )
        self.notification_ingress = notification_ingress or NotificationIngressService(
            template_renderer=MySQLNotificationTemplateStore(self.runtime_settings).render,
            settings=self.runtime_settings,
        )

    def account_context_map(self) -> Dict[str, AccountConfig]:
        try:
            with self.connect() as connection:
                rows = connection.execute(
                    """
                    SELECT id, label, provider, enabled, watchlist_symbols, quiet_hours_enabled,
                           quiet_hours_start, quiet_hours_end, quiet_hours_timezone,
                           message_delivery_level, notification_detail_level, investment_strategy_profile
                    FROM service_accounts
                    """
                ).fetchall()
        except Exception:  # noqa: BLE001 - monitoring delivery should continue without strategy lookup.
            rows = []
        accounts: Dict[str, AccountConfig] = {}
        for row in rows:
            account = AccountConfig(
                account_id=row["id"],
                label=row["label"],
                provider=row["provider"],
                base_url=self.runtime_settings.get("tossApiBaseUrl", ""),
                client_id="",
                client_secret="",
                account_seq="",
                watchlist_symbols=split_symbols(row["watchlist_symbols"] or ""),
                enabled=bool(row["enabled"]),
                quiet_hours_enabled=bool(row["quiet_hours_enabled"]),
                quiet_hours_start=row["quiet_hours_start"] or "22:00",
                quiet_hours_end=row["quiet_hours_end"] or "05:00",
                quiet_hours_timezone=row["quiet_hours_timezone"] or "Asia/Seoul",
                message_delivery_level=row["message_delivery_level"] or self.runtime_settings.get("messageDeliveryLevel", "absoluteBeginner"),
                notification_detail_level=row["notification_detail_level"] or self.runtime_settings.get("notificationDetailLevel", "concise"),
                investment_strategy_profile=row["investment_strategy_profile"] or self.runtime_settings.get("investmentStrategyProfile", "balanced"),
            )
            accounts[account.account_id] = account
        return accounts

    def guard_market_observation_delivery_with_connection(
        self,
        connection,
        events: Iterable[AlertEvent],
        previous_states: Dict[str, Dict[str, object]],
        now: datetime = None,
    ):
        """Apply a transactionally authoritative raw quote duplicate guard."""

        source_events = list(events or [])
        current = now or datetime.now(timezone.utc)
        cadence_minutes = market_observation_delivery_cadence_minutes(self.runtime_settings)
        accepted: List[AlertEvent] = []
        suppressed: List[Dict[str, object]] = []
        exclusions = {}
        for event in source_events:
            if str(getattr(event, "rule", "") or "") != MARKET_OBSERVATION:
                accepted.append(event)
                continue
            admission = market_observation_delivery_admission(
                event,
                previous_states.get(str(getattr(event, "account_id", "") or "")) or {},
            )
            admission["accountId"] = event.account_id
            if not bool(admission.get("accepted")):
                suppressed.append(admission)
                continue
            cadence_key = event.cadence_key()
            row = connection.execute(
                "SELECT sent_key, sent_at FROM monitor_sent "
                "WHERE sent_key_hash = %s LIMIT 1 FOR UPDATE",
                (_sent_key_hash(cadence_key),),
            ).fetchone() or {}
            sent_at = str(row.get("sent_at") or "")
            sent_key = str(row.get("sent_key") or "")
            elapsed_seconds = None
            if sent_at and sent_key == cadence_key:
                try:
                    parsed = datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
                    if not parsed.tzinfo:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    elapsed_seconds = max(
                        0.0,
                        (current.astimezone(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds(),
                    )
                except ValueError:
                    elapsed_seconds = None
            event_cadence = movement_cadence(event, cadence_minutes)
            if elapsed_seconds is not None and elapsed_seconds < event_cadence * 60:
                suppressed.append({
                    **admission,
                    "accepted": False,
                    "reasonCode": "market-observation-cadence",
                    "cadenceMinutes": event_cadence,
                    "elapsedSeconds": round(elapsed_seconds, 3),
                })
                continue
            accepted.append(event)
        for item in suppressed:
            counts = exclusions.setdefault(item["accountId"], {})
            reason = item["reasonCode"]
            counts[reason] = counts.get(reason, 0) + 1
        return accepted, {
            "status": "applied",
            "inputCount": len(source_events),
            "acceptedCount": len(accepted),
            "suppressedCount": len(suppressed),
            "cadenceMinutes": cadence_minutes,
            "suppressions": suppressed[:20],
            "exclusionCountsByAccount": exclusions,
        }

    def record_cycle(
        self,
        account_ids: List[str],
        snapshots: List[AccountSnapshot],
        alert_events: List[AlertEvent],
        dry_run: bool = False,
        delivery_guard=None,
        source_snapshot_replay: bool = False,
        expected_previous=None,
        required_deployment_id="",
    ):
        if dry_run:
            return MonitoringCycleRecordResult(False, 0, "dry-run")
        previous_states = {
            str(account_id or ""): copy.deepcopy(
                self.monitor_store.previous.get(str(account_id or "")) or {}
            )
            for account_id in account_ids or []
            if str(account_id or "")
        }
        snapshot_states = {}
        live_snapshots = []
        observation_candidates_by_account: Dict[str, List[Dict[str, object]]] = {}
        if not source_snapshot_replay:
            live_snapshots = [snapshot for snapshot in snapshots if snapshot.has_live_account_data()]
            observation_candidates_by_account = {
                snapshot.account_id: market_observation_reasoning_candidates(
                    snapshot.metadata if isinstance(snapshot.metadata, dict) else {}
                )
                for snapshot in live_snapshots
            }
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        queued = 0
        sent_entries: Dict[str, str] = {}
        notification_store = MySQLNotificationJobStore(self.runtime_settings)
        model_review_store = MySQLModelReviewJobStore(self.runtime_settings)
        account_contexts = self.account_context_map() if alert_events else {}
        guarded_events = list(alert_events or [])
        delivery_guard_result: Dict[str, object] = {"status": "not-applied"}
        market_observation_guard_result: Dict[str, object] = {"status": "not-applied"}
        if live_snapshots:
            self.rule_boundary_plan.warmup(self.connect)
        with ExitStack() as stack:
            if not source_snapshot_replay and self.snapshot_write_turn:
                lease = stack.enter_context(self.snapshot_write_turn(quote_refresh=expected_previous is not None))
                if not lease.acquired:
                    raise MonitorSnapshotWriteBusy("Monitor snapshot commit is busy")
            connection = stack.enter_context(self.transaction())
            if required_deployment_id:
                control = connection.execute(
                    "SELECT active_deployment_id, delivery_deployment_id FROM reasoning_engine_control WHERE control_id='global' FOR SHARE"
                ).fetchone() or {}
                if (control.get("active_deployment_id") != required_deployment_id
                        or control.get("delivery_deployment_id") != required_deployment_id):
                    raise RuntimeError("Market source delivery ownership changed; retry from current control")
            rule_boundaries = self.rule_boundary_plan.current(connection) if live_snapshots else None
            if not source_snapshot_replay:
                authoritative_states = self.monitor_store.lock_previous_states_with_connection(
                    connection,
                    account_ids,
                )
                previous_states.update(authoritative_states)
                for account_id, generation in (expected_previous or {}).items():
                    if (authoritative_states.get(account_id) or {}).get("generatedAt") != generation:
                        raise RuntimeError("Market source account basis changed; retry from current state")
                for snapshot in live_snapshots:
                    if expected_previous is not None:
                        continue
                    if str(self.runtime_settings.get("marketSourceRefreshEnabled", "0")) != "1":
                        continue
                    snapshot.metadata["accountBasisGeneratedAt"] = snapshot.generated_at
                    snapshot.metadata.pop("marketSourceRefresh", None)
                    from digital_twin.modules.market_data.domain.market_source_refresh import preserve_newer_market_observations
                    prior = account_snapshot_from_monitor_state(authoritative_states.get(snapshot.account_id) or {})
                    if prior and preserve_newer_market_observations(snapshot, prior, stamp):
                        # Rebuild candidates against the final observed prices;
                        # never publish the stale pre-lock comparison.
                        from digital_twin.modules.market_data.contracts import RealtimeMonitor
                        monitor = RealtimeMonitor(self.runtime_settings)
                        fresh_events = monitor.apply_cadence(
                            monitor.events_for_snapshot(snapshot, authoritative_states[snapshot.account_id]), self.monitor_store,
                        )
                        guarded_events = [event for event in guarded_events if event.account_id != snapshot.account_id] + fresh_events
                        observation_candidates_by_account[snapshot.account_id] = market_observation_reasoning_candidates(snapshot.metadata)
                for snapshot in live_snapshots:
                    prepare_market_signal_transition_metadata(
                        snapshot,
                        previous_states.get(snapshot.account_id) or {},
                        self.runtime_settings,
                    )
                snapshot_states = {
                    snapshot.account_id: snapshot_state_for_persistence(
                        snapshot,
                        previous_states.get(snapshot.account_id),
                        self.runtime_settings,
                    )
                    for snapshot in snapshots
                }
                guarded_events, market_observation_guard_result = (
                    self.guard_market_observation_delivery_with_connection(
                        connection,
                        guarded_events,
                        previous_states,
                    )
                )
            if live_snapshots:
                self.market_time_series_store.record_snapshots_with_connection(connection, live_snapshots)
            for snapshot in live_snapshots:
                insert_domain_event_with_connection(connection, snapshot_collected_event(snapshot))
            if callable(delivery_guard) and guarded_events:
                try:
                    guard_value = delivery_guard(connection, list(guarded_events))
                    if isinstance(guard_value, tuple) and len(guard_value) == 2:
                        candidate_events, candidate_details = guard_value
                        guarded_events = list(candidate_events or [])
                        delivery_guard_result = dict(candidate_details or {})
                    elif isinstance(guard_value, dict):
                        candidate_events = guard_value.get("events")
                        if candidate_events is not None:
                            guarded_events = list(candidate_events or [])
                        delivery_guard_result = {
                            key: value
                            for key, value in guard_value.items()
                            if key != "events"
                        }
                    elif guard_value is not None:
                        guarded_events = list(guard_value or [])
                        delivery_guard_result = {"status": "applied"}
                    delivery_guard_result.setdefault("status", "applied")
                except Exception as error:  # noqa: BLE001 - retain the source work for a safe retry.
                    # Continuing would persist the new monitor state while
                    # discarding its only delivery candidate. Roll the cycle
                    # back instead: the reasoning worker releases the mailbox
                    # lease and retries the same latest fact revision.
                    raise RuntimeError(
                        "Notification delivery revision guard failed: " + str(error)[:180]
                    ) from error
            delivered = bool(guarded_events)
            alert_source_event = alerts_detected_event(guarded_events) if guarded_events else None
            outboxed_events: List[AlertEvent] = []
            conversation_market_jobs = []
            if alert_source_event:
                insert_domain_event_with_connection(connection, alert_source_event)
                for event in guarded_events:
                    account_context = account_contexts.get(event.account_id)
                    job = self.notification_ingress.job_from_alert(
                        event,
                        source_event=alert_source_event,
                        account_context=account_context,
                    )
                    if notification_store.enqueue_with_connection(connection, job):
                        queued += 1
                        outboxed_events.append(event)
                        if job.message_type == MARKET_OBSERVATION:
                            conversation_market_jobs.append(job)
                model_review_store.enqueue_from_event_with_connection(connection, alert_source_event)
                # Independent reasoning creates a decision request here, not a
                # delivered customer notification. Only the legacy direct
                # delivery path may advance the fallback cadence clock; V2
                # delivery history is advanced by a successful outbox send.
                if not source_snapshot_replay:
                    sent_entries = self.monitor_store.mark_sent_with_connection(
                        connection,
                        [event for event in guarded_events if not event.metadata.get("priceMovement") or event in outboxed_events],
                        stamp,
                    )
            if outboxed_events:
                for account_id, state in list(snapshot_states.items()):
                    account_events = [event for event in outboxed_events if event.account_id == account_id]
                    if account_events:
                        snapshot_states[account_id] = apply_market_observation_outbox_baselines(state, account_events)
                        snapshot_states[account_id] = acknowledge_transitions(snapshot_states[account_id], account_events)
            # Ordinary price candidates are TypeDB-first. Persist only their
            # pending anchors at the same durable source boundary that creates
            # replay work. The completed anchor advances after TypeDB succeeds.
            for account_id, state in list(snapshot_states.items()):
                candidates = observation_candidates_by_account.get(account_id) or []
                if candidates:
                    snapshot_states[account_id] = apply_market_observation_reasoning_baselines(state, candidates)
            # Persist the source snapshot before publishing its replayable
            # TypeDB work. The two writes share this transaction, so a worker
            # can never see a barrier without the exact snapshot it names.
            snapshot_payloads = {}
            for account_id, state in snapshot_states.items():
                state = record_candidates(state, alert_events or [], outboxed_events,
                                          market_observation_guard_result.get("exclusionCountsByAccount") or {})
                snapshot_states[account_id] = state
                payload_json = self.monitor_store.upsert_snapshot_state_with_connection(
                    connection,
                    account_id,
                    state,
                    stamp,
                    previous_state=previous_states.get(account_id),
                    active_engine_version="v2" if rule_boundaries else "",
                )
                if isinstance(payload_json, str):
                    snapshot_payloads[account_id] = payload_json
            for snapshot in live_snapshots:
                # A material quote candidate is TypeDB-first even when raw
                # delivery is deferred. The old path only forwarded an
                # outboxed raw alert, so a cumulative move could advance its
                # durable baseline without ever receiving the intended graph
                # follow-up. Preserve both candidates and immediately sent
                # observations; de-duplication is per current snapshot.
                followup_symbols = list(dict.fromkeys([
                    *market_observation_reasoning_symbols(
                        snapshot.metadata if isinstance(snapshot.metadata, dict) else {}
                    ),
                    *market_observation_followup_symbols(
                        outboxed_events,
                        snapshot.account_id,
                    ),
                ]))
                reasoning_snapshot = reasoning_snapshot_for_persisted_boundary(
                    snapshot,
                    snapshot_states.get(snapshot.account_id) or {},
                    payload_json=snapshot_payloads.pop(snapshot.account_id, None),
                )
                reasoning_event = verified_monitor_snapshot_reasoning_event(
                    reasoning_snapshot,
                    previous_states.get(snapshot.account_id),
                    self.runtime_settings,
                    observation_followup_symbols=followup_symbols,
                    rule_boundaries=rule_boundaries,
                )
                if not reasoning_event:
                    continue
                insert_domain_event_with_connection(connection, reasoning_event)
                ingress_reasoning_event_with_connection(connection, reasoning_event)
                for market_job in conversation_market_jobs:
                    if market_job.account_id == snapshot.account_id:
                        notification_store.bind_market_conversation_event(connection, market_job, reasoning_event.event_id)
                self.market_observation_anchor_store.mark_pending_with_connection(
                    connection,
                    snapshot.account_id,
                    reasoning_event.event_id,
                    observation_candidates_by_account.get(snapshot.account_id) or [],
                    stamp,
                )
            insert_domain_event_with_connection(
                connection,
                monitoring_cycle_completed_event(list(account_ids or []), len(snapshots), len(guarded_events), False, delivered),
            )
        self.monitor_store.previous.update(snapshot_states)
        self.monitor_store.sent.update(sent_entries)
        return MonitoringCycleRecordResult(
            delivered,
            queued,
            "queued=" + str(queued),
            delivered_events=list(guarded_events),
            details={
                "deliveryGuard": delivery_guard_result,
                "marketObservationGuard": market_observation_guard_result,
                "inputEventCount": len(alert_events or []),
                "deliveredEventCount": len(guarded_events),
                "suppressedEventCount": max(0, len(alert_events or []) - len(guarded_events)),
                "sourceSnapshotReplay": bool(source_snapshot_replay),
            },
        )

class MySQLEventLog(MySQLOperationalConnection):
    def handle(self, event: DomainEvent) -> None:
        with self.transaction() as connection:
            insert_domain_event_with_connection(connection, event)
            if str(getattr(event, "name", "") or "") == ONTOLOGY_REASONING_REQUESTED:
                ingress_reasoning_event_with_connection(connection, event)

    def research_evidence_events_after(
        self,
        after_occurred_at: str = "",
        after_event_id: str = "",
        limit: int = 100,
    ) -> List[DomainEvent]:
        """Read a stable page for durable news-notification reconciliation."""

        bounded = max(1, min(500, int(limit or 100)))
        after_time = str(after_occurred_at or "1970-01-01T00:00:00Z").strip()
        after_id = str(after_event_id or "").strip()
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, name, aggregate_id, occurred_at,
                       correlation_id, payload_json, event_json
                FROM domain_events
                WHERE name = %s
                  AND (
                    occurred_at > %s
                    OR (occurred_at = %s AND event_id > %s)
                  )
                ORDER BY occurred_at, event_id
                LIMIT %s
                """,
                (RESEARCH_EVIDENCE_COLLECTED, after_time, after_time, after_id, bounded),
            ).fetchall()
        return [domain_event_from_row(row) for row in rows]

    def external_fact_events_after(
        self,
        after_occurred_at: str = "",
        after_event_id: str = "",
        limit: int = 100,
    ) -> List[DomainEvent]:
        """Read durable external fact changes for official-evidence projection."""

        bounded = max(1, min(500, int(limit or 100)))
        after_time = str(after_occurred_at or "1970-01-01T00:00:00Z").strip()
        after_id = str(after_event_id or "").strip()
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, name, aggregate_id, occurred_at,
                       correlation_id, payload_json, event_json
                FROM domain_events
                WHERE name = %s
                  AND (
                    occurred_at > %s
                    OR (occurred_at = %s AND event_id > %s)
                  )
                ORDER BY occurred_at, event_id
                LIMIT %s
                """,
                (EXTERNAL_FACT_CHANGED, after_time, after_time, after_id, bounded),
            ).fetchall()
        return [domain_event_from_row(row) for row in rows]

    def claim_external_fact_projection_events(
        self,
        consumer_id: str,
        projector_version: str,
        worker_id: str,
        limit: int = 100,
        lease_seconds: int = 120,
    ) -> List[Dict[str, object]]:
        """Lease durable external-fact deliveries without a timestamp cursor."""

        bounded = max(1, min(500, int(limit or 100)))
        now = datetime.now(timezone.utc)
        stamp = now.isoformat().replace("+00:00", "Z")
        lease_until = (now + timedelta(seconds=max(15, int(lease_seconds or 120)))).isoformat().replace("+00:00", "Z")
        owner = str(worker_id or "external-fact-projector")[:191]
        claimed = []
        with self.transaction() as connection:
            rows = connection.execute(
                """
                SELECT delivery.event_id, events.name, events.aggregate_id,
                       events.occurred_at, events.correlation_id,
                       events.payload_json, events.event_json
                FROM external_fact_projection_deliveries delivery
                INNER JOIN domain_events events ON events.event_id = delivery.event_id
                WHERE delivery.consumer_id = %s
                  AND delivery.projector_version = %s
                  AND (
                    delivery.delivery_status IN ('pending', 'failed')
                    OR (
                      delivery.delivery_status = 'processing'
                      AND delivery.lease_until < %s
                    )
                  )
                ORDER BY delivery.created_at, delivery.event_id
                LIMIT %s
                FOR UPDATE SKIP LOCKED
                """,
                (str(consumer_id or "")[:96], str(projector_version or "")[:96], stamp, bounded),
            ).fetchall()
            for row in rows:
                lease_token = uuid.uuid4().hex
                cursor = connection.execute(
                    """
                    UPDATE external_fact_projection_deliveries
                    SET delivery_status = 'processing', lease_owner = %s,
                        lease_token = %s, lease_until = %s,
                        attempt_count = attempt_count + 1, updated_at = %s
                    WHERE consumer_id = %s AND projector_version = %s
                      AND event_id = %s
                      AND (
                        delivery_status IN ('pending', 'failed')
                        OR (delivery_status = 'processing' AND lease_until < %s)
                      )
                    """,
                    (
                        owner,
                        lease_token,
                        lease_until,
                        stamp,
                        str(consumer_id or "")[:96],
                        str(projector_version or "")[:96],
                        row.get("event_id"),
                        stamp,
                    ),
                )
                if int(cursor.rowcount or 0) == 1:
                    claimed.append({
                        "event": domain_event_from_row(row),
                        "leaseToken": lease_token,
                    })
        return claimed

    def complete_external_fact_projection_event(
        self,
        consumer_id: str,
        projector_version: str,
        event_id: str,
        lease_token: str,
    ) -> bool:
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE external_fact_projection_deliveries
                SET delivery_status = 'completed', lease_owner = '', lease_token = '',
                    lease_until = '', last_error = '', completed_at = %s, updated_at = %s
                WHERE consumer_id = %s AND projector_version = %s AND event_id = %s
                  AND delivery_status = 'processing' AND lease_token = %s
                """,
                (
                    stamp,
                    stamp,
                    str(consumer_id or "")[:96],
                    str(projector_version or "")[:96],
                    str(event_id or "")[:191],
                    str(lease_token or "")[:64],
                ),
            )
        return int(cursor.rowcount or 0) == 1

    def fail_external_fact_projection_event(
        self,
        consumer_id: str,
        projector_version: str,
        event_id: str,
        lease_token: str,
        error: object,
    ) -> bool:
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE external_fact_projection_deliveries
                SET delivery_status = 'failed', lease_owner = '', lease_token = '',
                    lease_until = '', last_error = %s, updated_at = %s
                WHERE consumer_id = %s AND projector_version = %s AND event_id = %s
                  AND delivery_status = 'processing' AND lease_token = %s
                """,
                (
                    str(error or "")[:500],
                    stamp,
                    str(consumer_id or "")[:96],
                    str(projector_version or "")[:96],
                    str(event_id or "")[:191],
                    str(lease_token or "")[:64],
                ),
            )
        return int(cursor.rowcount or 0) == 1

    def unmaterialized_reasoning_events(self, limit: int = 0) -> List[DomainEvent]:
        """Read only legacy reasoning events missing a mailbox ingress row.

        This is a bounded, low-frequency repair path for an interrupted
        ingress transaction. Direct/non-fungible work has its own indexed
        mailbox-event query below, so normal scheduler and status reads do
        not need to scan the append-only event log.
        """
        bounded = max(1, min(1000, int(limit or 200)))
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT events.event_id, events.name, events.aggregate_id, events.occurred_at,
                       events.correlation_id, events.payload_json, events.event_json
                FROM domain_events events
                LEFT JOIN ontology_reasoning_mailbox_events mailbox
                  ON mailbox.event_id = events.event_id
                WHERE events.name = %s
                  AND mailbox.event_id IS NULL
                ORDER BY events.occurred_at DESC, events.event_id DESC
                LIMIT %s
                """,
                (ONTOLOGY_REASONING_REQUESTED, bounded),
            ).fetchall()
        return [domain_event_from_row(row) for row in reversed(rows)]

    def unmaterialized_reasoning_engine_events(
        self,
        deployment_id: str,
        after_occurred_at: str = "",
        limit: int = 0,
    ) -> List[DomainEvent]:
        """Repair recent source events missing the independent V2 inbox.

        Queue compaction moves represented source identities from the job's
        primary ``source_event_id`` into ``reasoning_engine_job_sources``.
        Both locations are therefore part of the durable ingress boundary.
        Ignoring the lineage table makes every coalesced predecessor look
        unmaterialized and recreates old work on every repair pass.
        """

        bounded = max(1, min(200, int(limit or 20)))
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT events.event_id, events.name, events.aggregate_id,
                       events.occurred_at, events.correlation_id,
                       events.payload_json, events.event_json
                FROM domain_events events
                WHERE events.name = %s
                  AND events.occurred_at >= %s
                  AND NOT EXISTS (
                    SELECT 1
                    FROM reasoning_engine_jobs jobs
                    WHERE jobs.deployment_id = %s
                      AND jobs.source_event_id = events.event_id
                  )
                  AND NOT EXISTS (
                    SELECT 1
                    FROM reasoning_engine_job_sources sources
                    WHERE sources.deployment_id = %s
                      AND sources.source_event_id = events.event_id
                  )
                ORDER BY events.occurred_at DESC, events.event_id DESC
                LIMIT %s
                """,
                (
                    ONTOLOGY_REASONING_REQUESTED,
                    str(after_occurred_at or "1970-01-01T00:00:00Z"),
                    str(deployment_id or ""),
                    str(deployment_id or ""),
                    bounded,
                ),
            ).fetchall()
        return [domain_event_from_row(row) for row in reversed(rows)]

    def reasoning_ingress_repair_page(
        self,
        after_occurred_at: str = "",
        after_event_id: str = "",
        limit: int = 0,
    ) -> Dict[str, object]:
        """Advance a small indexed page of legacy mailbox-ingress recovery.

        Event ingress is atomic in the normal path, so recovery is exceptional.
        The former anti-join scanned the append-only event log on every retry.
        This cursor page scans only event identifiers in index order, then
        loads full payloads solely for rows that genuinely lack a mailbox
        marker. The cursor advances even when every scanned event is already
        materialized.
        """
        bounded = max(1, min(250, int(limit or 100)))
        after_time = str(after_occurred_at or "")
        after_id = str(after_event_id or "")
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, occurred_at
                FROM domain_events
                WHERE name = %s
                  AND (
                    occurred_at > %s
                    OR (occurred_at = %s AND event_id > %s)
                  )
                ORDER BY occurred_at, event_id
                LIMIT %s
                """,
                (ONTOLOGY_REASONING_REQUESTED, after_time, after_time, after_id, bounded),
            ).fetchall()
            event_ids = [str(row.get("event_id") or "").strip() for row in rows or []]
            event_ids = [event_id for event_id in event_ids if event_id]
            materialized = set()
            if event_ids:
                placeholders = ", ".join(["%s"] * len(event_ids))
                marker_rows = connection.execute(
                    "SELECT event_id FROM ontology_reasoning_mailbox_events "
                    "WHERE event_id IN (" + placeholders + ")",
                    tuple(event_ids),
                ).fetchall()
                materialized = {
                    str(row.get("event_id") or "").strip()
                    for row in marker_rows or []
                    if str(row.get("event_id") or "").strip()
                }
            missing_ids = [event_id for event_id in event_ids if event_id not in materialized]
            event_rows = []
            if missing_ids:
                placeholders = ", ".join(["%s"] * len(missing_ids))
                event_rows = connection.execute(
                    """
                    SELECT event_id, name, aggregate_id, occurred_at,
                           correlation_id, payload_json, event_json
                    FROM domain_events
                    WHERE event_id IN (""" + placeholders + ")",
                    tuple(missing_ids),
                ).fetchall()
        rows_by_id = {
            str(row.get("event_id") or "").strip(): row
            for row in event_rows or []
            if str(row.get("event_id") or "").strip()
        }
        events = [
            domain_event_from_row(rows_by_id[event_id])
            for event_id in missing_ids
            if event_id in rows_by_id
        ]
        last = (rows or [])[-1] if rows else {}
        return {
            "events": events,
            "cursor": {
                "occurredAt": str(last.get("occurred_at") or after_time),
                "eventId": str(last.get("event_id") or after_id),
            },
            "scannedCount": len(event_ids),
            "recoveredEventCount": len(events),
            "exhausted": len(rows or []) < bounded,
        }

    def direct_pending_reasoning_events(self, limit: int = 0) -> List[DomainEvent]:
        """Read non-fungible reasoning handoffs from their durable marker.

        Direct handoffs store the complete source event in
        ``ontology_reasoning_mailbox_events``. Querying the marker by state
        avoids repeatedly joining and scanning the append-only event log just
        to find a handful of pending research acknowledgements.
        """
        bounded = max(1, min(250, int(limit or 50)))
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, occurred_at, event_json
                FROM ontology_reasoning_mailbox_events events
                LEFT JOIN ontology_reasoning_work_items work
                  ON work.mailbox_key = CONCAT('direct:', events.event_id)
                 AND work.source_event_id = events.event_id
                WHERE events.state = 'direct-pending'
                  AND (
                    work.mailbox_key IS NULL
                    OR work.work_state = 'queued'
                    OR (work.work_state = 'retrying' AND (work.not_before_at = '' OR work.not_before_at <= %s))
                    OR (work.work_state = 'running' AND (work.lease_until = '' OR work.lease_until <= %s))
                  )
                ORDER BY events.occurred_at, events.event_id
                LIMIT %s
                """,
                (utc_now(), utc_now(), bounded),
            ).fetchall()
        events = []
        for row in rows or []:
            payload = _json_loads(row.get("event_json"), {})
            if not payload:
                continue
            event = DomainEvent.from_dict(payload)
            if str(event.name or "") != ONTOLOGY_REASONING_REQUESTED:
                continue
            events.append(event)
        return events

    def insert_event_dict(self, event: Dict[str, object]) -> None:
        self.handle(DomainEvent.from_dict(event))

    def get(self, event_id: str):
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT event_id, name, aggregate_id, occurred_at,
                       correlation_id, payload_json, event_json
                FROM domain_events WHERE event_id = %s
                """,
                (str(event_id or "").strip(),),
            ).fetchone()
        return domain_event_from_row(row) if row else None

    def events(self, name: str = "", aggregate_id: str = "", limit: int = 0) -> List[DomainEvent]:
        clauses = []
        params = []
        if name:
            clauses.append("name = %s")
            params.append(name)
        if aggregate_id:
            clauses.append("aggregate_id = %s")
            params.append(aggregate_id)
        sql = "SELECT event_id, name, aggregate_id, occurred_at, correlation_id, payload_json, event_json FROM domain_events"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY occurred_at, event_id"
        if limit:
            sql += " LIMIT %s"
            params.append(int(limit))
        with self.connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [domain_event_from_row(row) for row in rows]

    def recent_events(self, name: str = "", aggregate_id: str = "", limit: int = 0) -> List[DomainEvent]:
        clauses = []
        params = []
        if name:
            clauses.append("name = %s")
            params.append(name)
        if aggregate_id:
            clauses.append("aggregate_id = %s")
            params.append(aggregate_id)
        sql = "SELECT event_id, name, aggregate_id, occurred_at, correlation_id, payload_json, event_json FROM domain_events"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY occurred_at DESC, event_id DESC"
        if limit:
            sql += " LIMIT %s"
            params.append(int(limit))
        with self.connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [domain_event_from_row(row) for row in reversed(rows)]

    def latest_events(self, limit: int = 12) -> List[DomainEvent]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT event_id, name, aggregate_id, occurred_at, correlation_id, payload_json, event_json FROM domain_events ORDER BY occurred_at DESC, event_id DESC LIMIT %s",
                (max(1, min(200, int(limit or 12))),),
            ).fetchall()
        return [domain_event_from_row(row) for row in reversed(rows)]

    def latest_events_by_name(self, names: Iterable[str]) -> Dict[str, DomainEvent]:
        result = {}
        with self.connect() as connection:
            for name in [str(item or "").strip() for item in names or [] if str(item or "").strip()]:
                row = connection.execute(
                    "SELECT event_id, name, aggregate_id, occurred_at, correlation_id, payload_json, event_json FROM domain_events WHERE name = %s ORDER BY occurred_at DESC, event_id DESC LIMIT 1",
                    (name,),
                ).fetchone()
                if row:
                    result[name] = domain_event_from_row(row)
        return result

    def event_counts(self) -> Dict[str, int]:
        with self.connect() as connection:
            rows = connection.execute("SELECT name, COUNT(*) AS count FROM domain_events GROUP BY name").fetchall()
        return {row["name"]: int(row["count"] or 0) for row in rows}
