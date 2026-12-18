import unittest
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from digital_twin.modules.market_data.application.monitoring_service import MonitorRunner
from digital_twin.modules.accounts.domain.accounts import AccountConfig
from digital_twin.modules.outcomes.domain.event_types import INVESTMENT_FOLLOW_UP_TRANSITIONED
from digital_twin.modules.reasoning.domain.event_types import ONTOLOGY_REASONING_REQUESTED
from digital_twin.modules.reasoning.domain.ontology_projection_audit import projection_source_snapshot
from digital_twin.modules.market_data.domain.monitoring import RealtimeMonitor
from digital_twin.modules.portfolio.domain.portfolio import AlertEvent, AccountSnapshot, PortfolioSummary, Position, account_snapshot_from_monitor_state
from digital_twin.modules.portfolio.contracts import MonitoringCycleRecordResult
from digital_twin.modules.reasoning.domain.reasoning_source_snapshot import build_reasoning_source_snapshot
from digital_twin.infrastructure.mysql_monitoring_stores import (
    MySQLMonitoringCycleRecorder,
    reasoning_snapshot_for_persisted_boundary,
)
from digital_twin.modules.reasoning.domain.verified_snapshot_reasoning import verified_monitor_snapshot_reasoning_event
from digital_twin.infrastructure.ontology_projection import PortfolioOntologyProjectionRecorder
from digital_twin.infrastructure.event_bus import EventBus
from digital_twin.infrastructure.reasoning_snapshot_source import LatestMonitorSnapshotReasoningSource
from digital_twin.infrastructure.service_factory import (
    ActiveDeploymentWorldProjectionSink,
    FrozenReasoningSnapshotSource,
    active_versioned_reasoning_queue_state,
)


class SnapshotStore:
    def __init__(self, state):
        self.previous = {"acct": state}
        self.sent = {}


class EmptyMonitor:
    def events_for_snapshot(self, _snapshot, _previous):
        return []

    def apply_cadence(self, events, _store, force=False):
        return list(events or [])


class CapturingCycleRecorder:
    def __init__(self):
        self.source_snapshot_replay = None
        self.snapshots = []

    def record_cycle(
        self,
        _account_ids,
        _snapshots,
        _events,
        dry_run=False,
        delivery_guard=None,
        source_snapshot_replay=False,
    ):
        self.source_snapshot_replay = source_snapshot_replay
        self.snapshots = list(_snapshots or [])
        return MonitoringCycleRecordResult(False, 0, "ok")


def account():
    return AccountConfig(
        account_id="acct",
        label="Test",
        provider="toss",
        base_url="",
        client_id="",
        client_secret="",
        account_seq="",
        watchlist_symbols=["AAPL"],
    )


def monitor_state(generated_at="2026-07-29T00:02:00Z"):
    return {
        "accountId": "acct",
        "accountLabel": "Test",
        "provider": "toss",
        "mode": "live",
        "status": "ok",
        "generatedAt": generated_at,
        "portfolio": {
            "total": 1000.0,
            "invested": 700.0,
            "cash": 300.0,
            "markets": [],
            "sectors": [],
            "concentration": 70.0,
        },
        "positions": {
            "AAPL": {"symbol": "AAPL", "name": "Apple", "market": "US", "currency": "USD", "quantity": 1.0, "current_price": 100.0},
        },
        "decisions": {},
        "externalSignals": {},
        "watchlist": {},
        "metadata": {},
    }


class ReasoningSnapshotReplayTests(unittest.TestCase):
    def test_reasoning_delta_uses_the_exact_persisted_snapshot_boundary(self):
        previous = monitor_state("2026-07-29T00:01:00Z")
        current = monitor_state()
        original = deepcopy(current)
        frozen = build_reasoning_source_snapshot("acct", current, previous_state=previous)
        self.assertEqual(original, current)
        current["positions"]["AAPL"]["current_price"] = 999.0
        previous["portfolio"]["total"] = 999.0
        self.assertEqual(100.0, frozen["payload"]["positions"]["AAPL"]["current_price"])
        self.assertEqual(1000.0, frozen["payload"]["metadata"]["previousMonitorState"]["portfolio"]["total"])
        previous = monitor_state("2026-07-29T00:01:00Z")
        corporate_action = {
            "dividend:AAPL:20260730": {
                "eventId": "dividend:AAPL:20260730",
                "eventType": "dividend",
                "recordDate": "20260730",
                "cashDividendPerCommonShare": 1.0,
            },
        }
        previous["externalSignals"] = {"corporateActions": {"AAPL": corporate_action}}
        previous = account_snapshot_from_monitor_state(previous).to_monitor_state()
        persisted = deepcopy(previous)
        persisted["generatedAt"] = "2026-07-29T00:02:00Z"
        collected = account_snapshot_from_monitor_state(persisted)
        # Simulate a provider-native object that was normalized/reconciled by
        # the monitor persistence boundary before reasoning ingress.
        collected.external_signals = {"corporateActions": {"AAPL": {}}}

        reasoning_snapshot = reasoning_snapshot_for_persisted_boundary(collected, persisted)
        event = verified_monitor_snapshot_reasoning_event(reasoning_snapshot, previous)

        self.assertIsNone(event)
        self.assertEqual(corporate_action, reasoning_snapshot.external_signals["corporateActions"]["AAPL"])

    def test_corporate_action_map_order_cannot_create_a_reasoning_delta(self):
        event_ids = ["dividend:AAPL:" + str(index).zfill(2) for index in range(24)]
        actions = {
            event_id: {
                "eventId": event_id,
                "eventType": "dividend",
                "recordDate": "20260730",
                "eventLifecycleState": "completed",
                "cashDividendPerCommonShare": 1.0,
            }
            for event_id in event_ids
        }
        previous = monitor_state("2026-07-29T00:01:00Z")
        previous["externalSignals"] = {
            "corporateActions": {"AAPL": dict(reversed(list(actions.items())))},
        }
        previous = account_snapshot_from_monitor_state(previous).to_monitor_state()
        persisted = monitor_state("2026-07-29T00:02:00Z")
        persisted["externalSignals"] = {
            "corporateActions": {"AAPL": actions},
        }

        reasoning_snapshot = reasoning_snapshot_for_persisted_boundary(
            account_snapshot_from_monitor_state(persisted),
            persisted,
        )
        event = verified_monitor_snapshot_reasoning_event(reasoning_snapshot, previous)

        self.assertIsNone(event)

    def test_background_workers_ignore_rollback_candidate_backlog(self):
        class Registry:
            def control(self):
                return SimpleNamespace(
                    active_deployment_id="v2-active",
                    delivery_deployment_id="v2-active",
                    candidate_deployment_id="v2-rollback",
                )

            def get(self, _deployment_id):
                return {"engineVersion": "v2", "status": "active"}

        class Jobs:
            def live_queue_state(self, deployment_id):
                return {
                    "deploymentId": deployment_id,
                    "effectivePendingCount": 9 if deployment_id == "v2-rollback" else 0,
                    "processingCount": 0,
                    "queuedCount": 0,
                }

        state = active_versioned_reasoning_queue_state(
            Registry(), Jobs(), configured_v2_deployment_id="v2-active"
        )

        self.assertEqual(["v2-active"], state["deploymentIds"])
        self.assertEqual(0, state["effectivePendingCount"])

    def test_missing_named_packet_is_permanently_rejected(self):
        class MissingPacketStore(SnapshotStore):
            def reasoning_source_snapshot_metadata(self, _snapshot_id):
                return {}

            def reasoning_source_snapshot_state(self, _snapshot_id, target_symbols=None):
                return {}

        source = LatestMonitorSnapshotReasoningSource(MissingPacketStore(monitor_state()))
        result = source.preflight([account()], {
            "verifiedSourceSnapshot": {
                "snapshotId": "reasoning-source:missing",
                "accountId": "acct",
                "generatedAt": "2026-07-29T00:02:00Z",
            },
        })

        self.assertFalse(result["ready"])
        self.assertTrue(result["permanent"])
        self.assertEqual("rejected-source-snapshot", result["status"])

    def test_v2_request_without_an_exact_source_boundary_is_rejected(self):
        source = LatestMonitorSnapshotReasoningSource(SnapshotStore(monitor_state()))

        result = source.preflight([account()], {
            "reasoningEngineDeploymentId": "ontology-v2-production-r4",
            "sourceObservedAt": "2026-07-29T00:02:00Z",
        })

        self.assertFalse(result["ready"])
        self.assertTrue(result["permanent"])
        self.assertEqual("rejected-source-snapshot", result["status"])

    def test_failed_metadata_read_is_retryable_not_missing_source(self):
        class UnavailableStore(SnapshotStore):
            def reasoning_source_snapshot_metadata(self, _snapshot_id):
                raise OSError("database unavailable")

            def reasoning_snapshot_metadata_at(self, _account_id, _generated_at):
                raise OSError("database unavailable")

        source = LatestMonitorSnapshotReasoningSource(UnavailableStore(monitor_state()))
        boundary = {"accountId": "acct", "generatedAt": "2026-07-29T00:02:00Z"}
        for value in (boundary, {**boundary, "snapshotId": "reasoning-source:one"}):
            result = source.preflight([account()], {"verifiedSourceSnapshot": value})
            self.assertFalse(result["ready"])
            self.assertFalse(result["permanent"])
            self.assertEqual("deferred-source-snapshot", result["status"])
            self.assertIn("metadata read failed", result["reason"])

    def test_source_reads_the_exact_verified_history_boundary(self):
        class PointInTimeStore(SnapshotStore):
            def __init__(self):
                super().__init__(monitor_state("2026-07-29T00:05:00Z"))
                self.requested = []

            def reasoning_snapshot_metadata_at(self, account_id, generated_at):
                self.requested.append((account_id, generated_at, "metadata"))
                return {
                    "accountId": account_id,
                    "mode": "live",
                    "status": "ok",
                    "generatedAt": generated_at,
                }

            def reasoning_snapshot_state_at(self, account_id, generated_at, target_symbols=None):
                self.requested.append((account_id, generated_at, tuple(target_symbols or [])))
                return monitor_state(generated_at)

        store = PointInTimeStore()
        source = LatestMonitorSnapshotReasoningSource(
            store,
            now_provider=lambda: datetime(2026, 7, 29, 0, 6, tzinfo=timezone.utc),
        )
        context = {
            "sourceObservedAt": "2026-07-29T00:02:00Z",
            "targetSymbols": ["AAPL"],
            "verifiedSourceSnapshots": [{
                "accountId": "acct",
                "generatedAt": "2026-07-29T00:02:00Z",
            }],
        }

        self.assertTrue(source.preflight([account()], context)["ready"])
        snapshot = source(account(), context)

        self.assertEqual("2026-07-29T00:02:00Z", snapshot.generated_at)
        self.assertIn(("acct", "2026-07-29T00:02:00Z", ("AAPL",)), store.requested)

    def test_preflight_reads_only_the_snapshot_boundary_before_replay(self):
        class MetadataStore(SnapshotStore):
            def __init__(self):
                super().__init__({})
                self.metadata_calls = []

            def snapshot_metadata(self, account_id):
                self.metadata_calls.append(account_id)
                return {
                    "accountId": account_id,
                    "mode": "live",
                    "status": "ok",
                    "generatedAt": "2026-07-29T00:02:00Z",
                }

        store = MetadataStore()
        source = LatestMonitorSnapshotReasoningSource(
            store,
            now_provider=lambda: datetime(2026, 7, 29, 0, 3, tzinfo=timezone.utc),
        )

        result = source.preflight([account()], {"sourceObservedAt": "2026-07-29T00:04:00Z"})

        self.assertFalse(result["ready"])
        self.assertEqual("deferred-source-snapshot", result["status"])
        self.assertEqual(["acct"], store.metadata_calls)
        self.assertIn("predates", result["reason"])

    def test_immutable_shadow_input_is_not_compacted_a_second_time(self):
        state = monitor_state()
        state["metadata"] = {
            "ontology": {"previousStateAvailable": True},
            "monitorStateHistory": [
                {"generatedAt": "2026-07-28T%02d:00:00Z" % hour}
                for hour in range(12)
            ],
            "reasoningSnapshotReplay": {
                "status": "ready",
                "mode": "immutable-shadow-input",
                "immutableInput": True,
                "snapshotGeneratedAt": state["generatedAt"],
            },
        }
        immutable_state = deepcopy(state)
        runner = MonitorRunner(
            [account()],
            store=SnapshotStore(monitor_state("2026-07-29T00:00:00Z")),
            monitor=EmptyMonitor(),
            snapshot_builder=lambda _account, reasoning_context=None: account_snapshot_from_monitor_state(
                deepcopy(immutable_state)
            ),
            event_sender=lambda *_args, **_kwargs: None,
            cycle_recorder=CapturingCycleRecorder(),
            ontology_projection_enabled=False,
            source_snapshot_replay=True,
        )

        runner.run_once(symbol_filter=["AAPL"])

        replayed = runner.last_reasoning_source_states["acct"]
        self.assertEqual(
            12,
            len((replayed.get("metadata") or {}).get("monitorStateHistory") or []),
        )
        self.assertTrue(
            ((replayed.get("metadata") or {}).get("reasoningSnapshotReplay") or {}).get(
                "immutableInput"
            )
        )

    def test_normal_monitor_ignores_a_stale_replay_marker_and_commits_a_source_snapshot(self):
        snapshot = AccountSnapshot(
            account_id="acct",
            account_label="Test",
            provider="toss",
            mode="live",
            status="ok",
            generated_at="2026-07-29T00:02:00Z",
            portfolio=PortfolioSummary(1000.0, 700.0, 300.0, [], [], 70.0),
            positions=[Position(symbol="AAPL", name="Apple", market="US", currency="USD", quantity=1.0)],
            metadata={"reasoningSnapshotReplay": {"status": "ready"}},
        )
        recorder = CapturingCycleRecorder()
        runner = MonitorRunner(
            [account()],
            store=SnapshotStore(monitor_state()),
            monitor=EmptyMonitor(),
            snapshot_builder=lambda _account: snapshot,
            event_sender=lambda *_args, **_kwargs: None,
            cycle_recorder=recorder,
        )

        runner.run_once()

        self.assertFalse(recorder.source_snapshot_replay)
        self.assertNotIn("reasoningSnapshotReplay", recorder.snapshots[0].metadata)

    def test_normal_monitor_queues_verified_snapshot_without_inline_typedb(self):
        snapshot = account_snapshot_from_monitor_state(monitor_state())
        source_positions = deepcopy(snapshot.positions)
        snapshot.metadata["monitorStateHistory"] = [{"stale": True}]
        snapshot.metadata["previousMonitorState"] = {"stale": True}
        recorder = CapturingCycleRecorder()
        projected = []

        class ProjectionRecorder:
            def record_snapshot(self, _snapshot, **_kwargs):
                projected.append(True)

        runner = MonitorRunner(
            [account()],
            store=SnapshotStore(monitor_state()),
            monitor=EmptyMonitor(),
            snapshot_builder=lambda _account: snapshot,
            event_sender=lambda *_args, **_kwargs: None,
            cycle_recorder=recorder,
            ontology_projection_recorder=ProjectionRecorder(),
            ontology_projection_enabled=False,
        )

        runner.store.load_history = Mock(side_effect=AssertionError("ordinary collection must not load archives"))
        runner.store.load_temporal_history = Mock(side_effect=AssertionError("V2 owns temporal inputs"))
        with patch("digital_twin.modules.market_data.application.monitoring_service.frozen_monitor_state_for_reasoning",
                   side_effect=AssertionError("ordinary collection must not freeze V1 shadow input")):
            runner.run_once()

        self.assertEqual([], projected)
        self.assertEqual({}, runner.last_reasoning_source_states)
        self.assertEqual(source_positions, recorder.snapshots[0].positions)
        self.assertNotIn("monitorStateHistory", recorder.snapshots[0].metadata)
        self.assertNotIn("previousMonitorState", recorder.snapshots[0].metadata)
        self.assertFalse(runner.last_collection_timings["acct"]["reasoningInputPrepared"])
        self.assertEqual(0, runner.last_collection_timings["acct"]["historyReadMs"])
        self.assertNotIn("last_collection_timings", recorder.snapshots[0].metadata)
        self.assertEqual("queued-verified-monitor-snapshot", recorder.snapshots[0].metadata["ontology"]["projection"]["status"])

        pending_snapshot = recorder.snapshots[0]
        previous = pending_snapshot.to_monitor_state()
        events = RealtimeMonitor().events_for_snapshot(pending_snapshot, previous)
        pending_state = pending_snapshot.metadata["ontology"]["inferenceMissingState"]
        reason_code, reason, detail = RealtimeMonitor().ontology_inference_missing_reason(pending_snapshot)

        self.assertFalse(any(event.rule == "ontologyInferenceMissing" for event in events))
        self.assertFalse(pending_state["missing"])
        self.assertTrue(pending_state["pending"])
        self.assertEqual("queued-verified-monitor-snapshot", pending_state["status"])
        self.assertEqual("", reason_code)
        self.assertEqual("", reason)
        self.assertTrue(detail["pending"])
        self._assert_replay_monitor_uses_prepared_temporal_history_and_preserves_read_failure()

    def _assert_replay_monitor_uses_prepared_temporal_history_and_preserves_read_failure(self):
        from digital_twin.modules.reasoning.domain.ontology_projection_input import compact_monitor_history_state
        history = [monitor_state("2026-07-29T00:00:00Z")]
        prepared = [compact_monitor_history_state(row) for row in history]
        store = SnapshotStore(monitor_state())
        store.load_temporal_history = Mock(return_value=prepared)
        store.load_history = Mock(side_effect=AssertionError("must not reload broad history"))
        runner = MonitorRunner([account()], store, EmptyMonitor(), lambda _: None, lambda *_: None,
                               source_snapshot_replay=True)
        self.assertEqual(prepared, runner.load_snapshot_history("acct"))
        store.load_temporal_history.assert_called_once_with("acct", limit=96)
        store.load_temporal_history.side_effect = RuntimeError("history unavailable")
        with self.assertRaisesRegex(RuntimeError, "history unavailable"):
            runner.load_snapshot_history("acct")
        del store.load_temporal_history
        store.load_history = Mock(return_value=history)
        self.assertEqual(prepared, runner.load_snapshot_history("acct"))

    def test_normal_monitor_observes_decision_outcomes_after_source_commit(self):
        snapshot = account_snapshot_from_monitor_state(monitor_state())
        order = []

        class Recorder(CapturingCycleRecorder):
            def record_cycle(self, *args, **kwargs):
                order.append("source-commit")
                return super().record_cycle(*args, **kwargs)

        class OutcomeObserver:
            def observe_snapshot(self, observed_snapshot):
                order.append("outcome-observation")
                return {
                    "status": "observed",
                    "targetCount": 1,
                    "savedOutcomeCount": 1,
                    "generatedAt": observed_snapshot.generated_at,
                    "observedAt": observed_snapshot.generated_at,
                    "followUpObservation": {
                        "status": "transitioned",
                        "transitionCount": 1,
                        "transitions": [{
                            "conditionId": "decision-follow-up:1",
                            "sourceConditionId": "follow-up:ma20",
                            "episodeId": "decision-episode:1",
                            "symbol": "AAPL",
                            "field": "ma20Distance",
                            "operator": ">=",
                            "threshold": 0,
                            "purpose": "strengthen",
                            "previousValue": -0.1,
                            "currentValue": 0.2,
                            "status": "satisfied",
                            "transitionKind": "false-to-true",
                            "transitionId": "follow-up-transition:1",
                            "transitionAt": observed_snapshot.generated_at,
                            "transitionVerified": True,
                        }],
                    },
                }

        event_bus = EventBus()
        runner = MonitorRunner(
            [account()],
            store=SnapshotStore(monitor_state()),
            monitor=EmptyMonitor(),
            snapshot_builder=lambda _account: snapshot,
            event_sender=lambda *_args, **_kwargs: None,
            cycle_recorder=Recorder(),
            investment_outcome_observer=OutcomeObserver(),
            event_publisher=event_bus,
        )

        runner.run_once()

        self.assertEqual(["source-commit", "outcome-observation"], order)
        self.assertEqual("observed", runner.last_investment_outcome_results["acct"]["status"])
        self.assertEqual(
            [INVESTMENT_FOLLOW_UP_TRANSITIONED, ONTOLOGY_REASONING_REQUESTED],
            [event.name for event in event_bus.published],
        )
        request = event_bus.published[-1]
        self.assertEqual("decision-follow-up-transition", request.payload["trigger"])
        self.assertEqual(["AAPL"], request.payload["symbols"])
        self.assertEqual(
            "DecisionFollowUpCondition",
            request.payload["sourceFacts"][0]["factType"],
        )
        self.assertEqual(
            ["DecisionFollowUpCondition", "TechnicalIndicator"],
            request.payload["factTypes"],
        )
        dependency_keys = request.payload["factChangeContract"][
            "dependencyKeysBySymbol"
        ]["AAPL"]
        self.assertIn("kind:decision-follow-up-condition", dependency_keys)
        self.assertIn("kind:stock:field:ma20distance", dependency_keys)
        self.assertTrue(
            request.payload["factChangeContract"][
                "dependencyKeysCompleteBySymbol"
            ]["AAPL"]
        )
        self.assertEqual(
            "reasoning-requested",
            runner.last_investment_outcome_results["acct"]["followUpReasoning"]["status"],
        )
        original_ids = [event.event_id for event in event_bus.published]
        original_barrier = request.payload["verifiedSourceSnapshot"]
        observation = OutcomeObserver().observe_snapshot(snapshot)
        original_at = snapshot.generated_at
        observation["followUpObservation"]["transitions"][0]["sourceSnapshotObservedAt"] = original_at
        snapshot.generated_at = "2026-09-16T00:00:00Z"
        runner.publish_follow_up_transition_reasoning(snapshot, observation)
        self.assertEqual(original_ids, [event.event_id for event in event_bus.published[-2:]])
        self.assertEqual(original_barrier, event_bus.published[-1].payload["verifiedSourceSnapshot"])


if __name__ == "__main__":
    unittest.main()
