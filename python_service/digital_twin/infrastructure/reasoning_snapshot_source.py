"""Read the latest verified monitor snapshot for bounded ontology replay."""

import copy
import json
import time
from datetime import datetime, timezone
from typing import Dict

from digital_twin.modules.portfolio.domain.portfolio import AccountSnapshot, PortfolioSummary, account_snapshot_from_monitor_state, monitor_state_has_live_account_data, utc_now_iso


def _timestamp(value: object):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class LatestMonitorSnapshotReasoningSource:
    """Provide TypeDB projection with persisted current facts, never a refetch.

    The source monitor owns provider collection and persists its verified
    snapshot first.  The isolated reasoning worker then reads that state.  If
    the selected mailbox revision is newer than the stored source snapshot,
    it returns an explicit non-live placeholder so the runner retries after a
    monitor refresh instead of reasoning from stale facts.
    """

    def __init__(self, monitor_store, settings: Dict[str, object] = None, now_provider=None):
        self.monitor_store = monitor_store
        self.settings = dict(settings or {})
        self.now_provider = now_provider or (lambda: datetime.now(timezone.utc))

    def monitor_interval_seconds(self) -> int:
        try:
            configured = int(float(str(self.settings.get("monitorAccountIntervalSeconds") or "180")))
        except (TypeError, ValueError):
            configured = 180
        return max(30, min(3600, configured))

    def retry_after_seconds(self) -> int:
        try:
            configured = int(float(str(self.settings.get("ontologyReasoningProjectionRetrySeconds") or "30")))
        except (TypeError, ValueError):
            configured = 30
        return max(5, min(self.monitor_interval_seconds(), configured))

    def maximum_snapshot_age_seconds(self) -> int:
        # This is a source-freshness bound derived from the existing monitor
        # cadence. It is not an investment threshold or a decision rule.
        return max(60, min(3600, self.monitor_interval_seconds() * 2))

    def exact_boundary_required(self, reasoning_context: Dict[str, object] = None) -> bool:
        context = reasoning_context if isinstance(reasoning_context, dict) else {}
        is_v2_request = bool(
            str(context.get("reasoningEngineDeploymentId") or "").strip()
            or str(context.get("reasoningRequestContractVersion") or "").strip()
        )
        return is_v2_request and str(
            self.settings.get("reasoningEngineV2RequireSourceBoundary") or "1"
        ).strip().lower() not in {"0", "false", "no", "off", "disabled"}

    @staticmethod
    def target_symbols(reasoning_context: Dict[str, object] = None):
        context = reasoning_context if isinstance(reasoning_context, dict) else {}
        return [
            str(symbol or "").upper().strip()
            for symbol in context.get("targetSymbols") or []
            if str(symbol or "").strip()
        ]

    @staticmethod
    def source_snapshot_boundary(
        account_id: str,
        reasoning_context: Dict[str, object] = None,
    ) -> Dict[str, object]:
        context = reasoning_context if isinstance(reasoning_context, dict) else {}
        candidates = list(context.get("verifiedSourceSnapshots") or [])
        singular = context.get("verifiedSourceSnapshot")
        if isinstance(singular, dict):
            candidates.append(singular)
        for value in candidates:
            if not isinstance(value, dict):
                continue
            boundary_account = str(value.get("accountId") or "").strip()
            if boundary_account and boundary_account != str(account_id or "").strip():
                continue
            if str(value.get("snapshotId") or value.get("generatedAt") or "").strip():
                return dict(value)
        return {}

    def current_state(
        self,
        account_id: str,
        reasoning_context: Dict[str, object] = None,
        *,
        timings=None,
    ) -> Dict[str, object]:
        boundary = self.source_snapshot_boundary(account_id, reasoning_context)
        boundary_snapshot_id = str(boundary.get("snapshotId") or "").strip()
        owned_reader = getattr(self.monitor_store, "reasoning_source_snapshot_owned_state", None)
        if boundary_snapshot_id and callable(owned_reader):
            try:
                state = owned_reader(boundary_snapshot_id, timings=timings)
            except Exception:
                return {}
            return state if isinstance(state, dict) else {}
        serialized_reader = getattr(self.monitor_store, "reasoning_source_snapshot_json", None)
        if boundary_snapshot_id and callable(serialized_reader):
            try:
                # Decoding an immutable string already gives this caller its
                # own mutable state. Avoid another full provider-archive copy.
                state = json.loads(serialized_reader(boundary_snapshot_id) or "{}")
            except Exception:
                return {}
            return state if isinstance(state, dict) else {}
        source_packet_reader = getattr(
            self.monitor_store,
            "reasoning_source_snapshot_state",
            None,
        )
        if boundary_snapshot_id and callable(source_packet_reader):
            try:
                state = source_packet_reader(
                    boundary_snapshot_id,
                    target_symbols=self.target_symbols(reasoning_context),
                )
            except Exception:
                state = None
            # Never replace an explicitly named immutable packet with a newer
            # mutable snapshot. Missing packets are terminal replay gaps.
            return copy.deepcopy(state) if isinstance(state, dict) else {}
        boundary_generated_at = str(boundary.get("generatedAt") or "").strip()
        point_in_time_reader = getattr(self.monitor_store, "reasoning_snapshot_state_at", None)
        if boundary_generated_at and callable(point_in_time_reader):
            try:
                state = point_in_time_reader(
                    str(account_id or ""),
                    boundary_generated_at,
                    target_symbols=self.target_symbols(reasoning_context),
                )
            except Exception:
                state = None
            if isinstance(state, dict) and state:
                return copy.deepcopy(state)
            # A named historical boundary is immutable. Falling through to a
            # newer mutable snapshot would make replay results non-reproducible.
            return {}
        if boundary_generated_at:
            return {}
        reader = getattr(self.monitor_store, "reasoning_snapshot_state", None)
        if callable(reader):
            try:
                state = reader(
                    str(account_id or ""),
                    target_symbols=self.target_symbols(reasoning_context),
                )
            except Exception:
                state = None
            if isinstance(state, dict):
                return copy.deepcopy(state)
        previous = getattr(self.monitor_store, "previous", {}) or {}
        state = previous.get(str(account_id or "")) if isinstance(previous, dict) else {}
        return copy.deepcopy(state) if isinstance(state, dict) else {}

    def current_state_metadata(
        self,
        account_id: str,
        reasoning_context: Dict[str, object] = None,
    ) -> Dict[str, object]:
        """Read only the durable source boundary needed before TypeDB work.

        The full persisted monitor snapshot can contain a sizeable research
        archive.  A stale-source check must not deserialize or copy that
        payload before it knows a current snapshot exists.  MySQL-backed
        stores expose a narrow metadata read; lightweight compatibility
        stores retain the in-memory fallback.
        """
        boundary = self.source_snapshot_boundary(account_id, reasoning_context)
        boundary_snapshot_id = str(boundary.get("snapshotId") or "").strip()
        source_packet_reader = getattr(
            self.monitor_store,
            "reasoning_source_snapshot_metadata",
            None,
        )
        if boundary_snapshot_id and callable(source_packet_reader):
            try:
                value = source_packet_reader(boundary_snapshot_id)
            except Exception:
                # A failed database read is not proof that an immutable packet
                # was deleted. Keep the request eligible for source retry.
                return {"snapshotId": boundary_snapshot_id, "accountId": account_id,
                        "mode": "deferred", "status": "Reasoning source metadata read failed",
                        "sourceReadFailed": True}
            if isinstance(value, dict) and value:
                return dict(value)
            return {
                "snapshotId": boundary_snapshot_id,
                "accountId": str(account_id or ""),
                "mode": "missing",
                "status": "Immutable reasoning source packet is unavailable",
                "generatedAt": str(boundary.get("generatedAt") or ""),
                "permanentMissing": True,
            }
        boundary_generated_at = str(boundary.get("generatedAt") or "").strip()
        point_in_time_reader = getattr(self.monitor_store, "reasoning_snapshot_metadata_at", None)
        if boundary_generated_at and callable(point_in_time_reader):
            try:
                value = point_in_time_reader(str(account_id or ""), boundary_generated_at)
            except Exception:
                return {"accountId": account_id, "mode": "deferred",
                        "status": "Point-in-time source metadata read failed", "sourceReadFailed": True}
            if isinstance(value, dict) and value:
                return dict(value)
            return {
                "accountId": str(account_id or ""),
                "mode": "missing",
                "status": "Point-in-time monitor snapshot is unavailable",
                "generatedAt": boundary_generated_at,
                "permanentMissing": True,
            }
        if boundary_generated_at:
            return {
                "accountId": str(account_id or ""),
                "mode": "missing",
                "status": "Point-in-time monitor snapshot reader is unavailable",
                "generatedAt": boundary_generated_at,
                "permanentMissing": True,
            }
        if self.exact_boundary_required(reasoning_context):
            return {
                "accountId": str(account_id or ""),
                "mode": "missing",
                "status": "An exact reasoning source boundary is required",
                "generatedAt": "",
                "permanentMissing": True,
            }
        reader = getattr(self.monitor_store, "snapshot_metadata", None)
        if callable(reader):
            try:
                value = reader(str(account_id or ""))
            except Exception:  # noqa: BLE001 - the authoritative replay remains fail-safe below.
                value = None
            if isinstance(value, dict):
                return dict(value)
        previous = getattr(self.monitor_store, "previous", {}) or {}
        state = previous.get(str(account_id or "")) if isinstance(previous, dict) else {}
        if not isinstance(state, dict):
            return {}
        return {
            "accountId": str(state.get("accountId") or state.get("account_id") or account_id or ""),
            "mode": str(state.get("mode") or ""),
            "status": str(state.get("status") or ""),
            "generatedAt": str(state.get("generatedAt") or state.get("generated_at") or ""),
        }

    def snapshot_freshness_at(self, generated_at: object, reasoning_context: Dict[str, object] = None) -> Dict[str, object]:
        """Evaluate a compact persisted source timestamp without rehydration."""
        source_context = dict(reasoning_context or {})
        snapshot_at = _timestamp(generated_at)
        source_at_text = str(source_context.get("sourceObservedAt") or "").strip()
        source_at = _timestamp(source_at_text)
        now = self.now_provider()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)
        if not snapshot_at:
            return {
                "status": "deferred",
                "reason": "The stored monitor snapshot has no usable source timestamp.",
                "retryAfterSeconds": self.retry_after_seconds(),
                "sourceObservedAt": source_at_text,
                "snapshotGeneratedAt": str(generated_at or ""),
            }
        if source_at and snapshot_at < source_at:
            return {
                "status": "deferred",
                "reason": "The latest monitor snapshot predates the requested fact revision.",
                "retryAfterSeconds": self.retry_after_seconds(),
                "sourceObservedAt": source_at_text,
                "snapshotGeneratedAt": str(generated_at or ""),
                "snapshotLagSeconds": max(0, int((source_at - snapshot_at).total_seconds())),
            }
        age_seconds = max(0, int((now - snapshot_at).total_seconds()))
        if not source_at and age_seconds > self.maximum_snapshot_age_seconds():
            return {
                "status": "deferred",
                "reason": "The requested fact has no source timestamp and the stored monitor snapshot is too old to replay safely.",
                "retryAfterSeconds": self.retry_after_seconds(),
                "sourceObservedAt": source_at_text,
                "snapshotGeneratedAt": str(generated_at or ""),
                "snapshotAgeSeconds": age_seconds,
            }
        return {
            "status": "ready",
            "reason": "The latest verified monitor snapshot covers the requested source revision.",
            "sourceObservedAt": source_at_text,
            "snapshotGeneratedAt": str(generated_at or ""),
            "snapshotAgeSeconds": age_seconds,
            "sourceTimestampState": "verified" if source_at else "unknown",
        }

    def snapshot_freshness(self, snapshot: AccountSnapshot, reasoning_context: Dict[str, object] = None) -> Dict[str, object]:
        return self.snapshot_freshness_at(snapshot.generated_at, reasoning_context)

    def preflight(self, accounts, reasoning_context: Dict[str, object] = None) -> Dict[str, object]:
        """Prove source freshness before claiming a mailbox or opening TypeDB.

        This is intentionally a timestamp/control-plane check only.  It does
        not use any source field as an investment condition and it never
        advances, releases, or acknowledges queued work.
        """
        account_rows = []
        for account in accounts or []:
            account_id = str(getattr(account, "account_id", "") or "").strip()
            if not account_id:
                continue
            metadata = self.current_state_metadata(account_id, reasoning_context)
            if not monitor_state_has_live_account_data(metadata):
                account_rows.append({
                    "accountId": account_id,
                    "status": "rejected" if metadata.get("permanentMissing") else "deferred",
                    "permanent": bool(metadata.get("permanentMissing")),
                    "reason": (
                        "The immutable reasoning source packet is unavailable and cannot be recreated safely."
                        if metadata.get("permanentMissing")
                        else "The source metadata read failed; retry instead of rejecting the request."
                        if metadata.get("sourceReadFailed")
                        else "No verified live monitor snapshot is available for this account."
                    ),
                    "retryAfterSeconds": self.retry_after_seconds(),
                    "sourceObservedAt": str((reasoning_context or {}).get("sourceObservedAt") or ""),
                    "snapshotGeneratedAt": str(metadata.get("generatedAt") or ""),
                })
                continue
            account_rows.append({
                "accountId": account_id,
                **self.snapshot_freshness_at(metadata.get("generatedAt"), reasoning_context),
            })
        deferred = [item for item in account_rows if str(item.get("status") or "") != "ready"]
        if deferred:
            first = deferred[0]
            return {
                "ready": False,
                "permanent": bool(first.get("permanent")),
                "status": (
                    "rejected-source-snapshot"
                    if first.get("permanent")
                    else "deferred-source-snapshot"
                ),
                "reason": str(first.get("reason") or "The latest verified monitor snapshot is not ready."),
                "retryAfterSeconds": max(1, int(first.get("retryAfterSeconds") or self.retry_after_seconds())),
                "accounts": account_rows,
            }
        return {
            "ready": True,
            "status": "ready",
            "reason": "All selected accounts have a persisted monitor snapshot covering this source revision.",
            "accounts": account_rows,
        }

    def unavailable_snapshot(self, account, replay: Dict[str, object]) -> AccountSnapshot:
        return AccountSnapshot(
            account_id=str(getattr(account, "account_id", "") or ""),
            account_label=str(getattr(account, "label", "") or "투자 계좌"),
            provider=str(getattr(account, "provider", "") or ""),
            mode="deferred",
            status="Reasoning source snapshot is not ready",
            generated_at=utc_now_iso(),
            portfolio=PortfolioSummary(0.0, 0.0, 0.0, [], [], 0.0),
            metadata={"reasoningSnapshotReplay": dict(replay or {})},
        )

    def __call__(self, account, reasoning_context: Dict[str, object] = None) -> AccountSnapshot:
        return self.read_owned_snapshot(account, reasoning_context=reasoning_context)

    def read_owned_snapshot(self, account, reasoning_context: Dict[str, object] = None, timings=None) -> AccountSnapshot:
        """Return an isolated snapshot; only top-level metadata needs replacing."""
        started = time.perf_counter()
        state = self.current_state(
            getattr(account, "account_id", ""),
            reasoning_context=reasoning_context,
            timings=timings,
        )
        if timings is not None:
            timings["inputSourceStateReadMs"] = round((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        snapshot = account_snapshot_from_monitor_state(state, take_ownership=True)
        if timings is not None:
            timings["inputSnapshotRehydrateMs"] = round((time.perf_counter() - started) * 1000)
        if not snapshot or not snapshot.has_live_account_data():
            return self.unavailable_snapshot(
                account,
                {
                    "status": "deferred",
                    "reason": "No verified live monitor snapshot is available for this account.",
                    "retryAfterSeconds": self.retry_after_seconds(),
                    "sourceObservedAt": str((reasoning_context or {}).get("sourceObservedAt") or ""),
                },
            )
        freshness = self.snapshot_freshness(snapshot, reasoning_context)
        if str(freshness.get("status") or "") != "ready":
            return self.unavailable_snapshot(account, freshness)
        # The rehydrator owns the freshly read tree. Only these top-level replay
        # fields are replaced; do not copy the frozen previous-state tree again.
        metadata = dict(snapshot.metadata or {})
        account_context = getattr(account, "ontology_account_context", None)
        if callable(account_context):
            metadata["accountContext"] = dict(account_context() or {})
        metadata["reasoningSnapshotReplay"] = {
            **freshness,
            "mode": "persisted-verified-monitor-snapshot",
        }
        snapshot.metadata = metadata
        return snapshot
