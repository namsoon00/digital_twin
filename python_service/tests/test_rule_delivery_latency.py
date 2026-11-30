"""Latency reductions preserve source history and committed delivery authority."""

from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from stabilization_database import StabilizationDatabaseCase
from digital_twin.modules.outcomes.infrastructure.performance_report_cache import ExactPerformanceReportCache
from digital_twin.modules.notifications.infrastructure.notification.wakeup import NotificationWakeSignal
from digital_twin.modules.notifications.infrastructure.mysql_notification_jobs import MySQLNotificationJobStore
from digital_twin.modules.notifications.infrastructure import mysql_investment_alert_coverage as coverage_storage
from digital_twin.infrastructure.schedulers import NotificationQueueScheduler
from digital_twin.infrastructure.graph_writer_guard import LocalGraphWriterGuard
from digital_twin.modules.reasoning.application.independent_reasoning_engine import IndependentReasoningJobRunner, V2ReasoningEngine
from test_independent_reasoning_engine import descriptor, source_event, FakeAssembler, FakeExecutor, FakeCandidateBuilder


class RuleDeliveryLatencyTests(TestCase):
    def test_managed_delivery_omits_durable_cache_capability_without_changing_source_settings(self):
        from digital_twin.infrastructure import operational_store
        from digital_twin.infrastructure.composition import reasoning
        from digital_twin.modules.reasoning.domain.reasoning_engine_versions import EngineControlState

        stores = Mock()
        registry = stores.reasoning_engine_registry_store.return_value
        registry.control.return_value = EngineControlState('live', 'live', 'candidate')
        registry.get.side_effect = lambda deployment: {'engineVersion': 'v2', 'graphStoreBinding': deployment}
        with ExitStack() as stack:
            stack.enter_context(patch('digital_twin.infrastructure.operational_store', stores))
            stack.enter_context(patch('digital_twin.infrastructure.composition.runtime_support.ontology_graph_single_writer_enabled', return_value=False))
            stack.enter_context(patch('digital_twin.infrastructure.composition.runtime_support.typedb_capacity_guard', return_value=lambda: {'ready': True}))
            stack.enter_context(patch('digital_twin.modules.reasoning.infrastructure.mysql_reasoning_ingress.MySQLReasoningIngressRouter'))
            builder = stack.enter_context(patch.object(reasoning, 'build_v2_reasoning_engine'))
            for role, deployment, enabled in [
                ('delivery', 'live', False), ('active', 'live', False),
                ('active', 'other', True), ('candidate', 'candidate', True), ('configured', 'live', True),
            ]:
                with self.subTest(role=role, deployment=deployment):
                    reasoning.build_v2_reasoning_job_runner({'fixture': True}, worker_role=role, deployment_id=deployment)
                    self.assertIs(enabled, builder.call_args.kwargs['persistent_graph_cache_enabled'])

        configured = {'ontologyProjectionGraphPersistentCacheEnabled': '1', 'ontologyProjectionGraphCacheEnabled': '1'}
        binding = SimpleNamespace(candidate_rulebox={}, rulebox_release_preflight={}, rulebox_fingerprint='rules',
                                  release_identity={'releaseFingerprint': 'frozen'}, release_artifact_persistence={})
        launch = SimpleNamespace(configured=configured, platform=Mock(), descriptor=descriptor(),
                                 deployment_health={}, candidate_settings=dict(configured), store_settings=dict(configured))
        warmup = SimpleNamespace(runtime_rulebox_catalog={}, compiled_ontology_release={}, runtime_world_partition={})
        delivery = SimpleNamespace(delivery_authorized=lambda: False, subject_decision_orchestrator=None,
                                   ai_insight_handoff_service=None, insight_dispatch_service=None)
        stores.reset_mock()
        with ExitStack() as stack:
            stack.enter_context(patch('digital_twin.infrastructure.operational_store', stores))
            stack.enter_context(patch('digital_twin.infrastructure.composition.reasoning_launch.prepare_v2_launch', return_value=launch))
            stack.enter_context(patch('digital_twin.infrastructure.composition.reasoning_binding.bind_v2_release', return_value=binding))
            stack.enter_context(patch('digital_twin.infrastructure.ontology_graph_store.ontology_repository_from_settings'))
            stack.enter_context(patch('digital_twin.infrastructure.time_series_factory.build_time_series_adapters', return_value={descriptor().time_series_backend_id: Mock()}))
            stack.enter_context(patch('digital_twin.infrastructure.statistical_signal_factory.build_statistical_signal_pipeline_service'))
            stack.enter_context(patch('digital_twin.infrastructure.composition.reasoning_warmup.warm_v2_release', return_value=warmup))
            stack.enter_context(patch('digital_twin.infrastructure.composition.reasoning_release_health.record_v2_release_health'))
            stack.enter_context(patch('digital_twin.infrastructure.composition.reasoning_delivery.wire_v2_decision_services', return_value=delivery))
            stack.enter_context(patch('digital_twin.infrastructure.composition.outcomes.build_hypothesis_lifecycle_service'))
            stack.enter_context(patch('digital_twin.infrastructure.event_bus.default_event_bus'))
            recorder = stack.enter_context(patch('digital_twin.infrastructure.ontology_projection.PortfolioOntologyProjectionRecorder'))
            for enabled in [False, True]:
                engine = reasoning.build_v2_reasoning_engine(configured, persistent_graph_cache_enabled=enabled)
                port = recorder.call_args.kwargs['graph_assembly_cache_store']
                self.assertIs(stores.ontology_graph_assembly_cache_store.return_value if enabled else None, port)
                self.assertEqual(configured, recorder.call_args.kwargs['settings'])
                self.assertEqual(configured, engine.settings)
                self.assertEqual(int(enabled), stores.ontology_graph_assembly_cache_store.call_count)
                self.assertEqual('frozen', engine.release_identity()['releaseFingerprint'])

    def test_ready_delivery_burst_removes_sleeps_and_retains_candidate_writer_turns(self):
        with tempfile.TemporaryDirectory() as directory:
            guard = LocalGraphWriterGuard('live', 'delivery', Path(directory))
            candidate = LocalGraphWriterGuard('candidate', 'candidate', Path(directory))
            turns, sleeps = [], []

            def next_lane(deployment_id):
                self.assertEqual(descriptor().deployment_id, deployment_id)
                self.assertFalse(guard.status()['acquired'])
                self.assertFalse(guard.status()['deliveryIntent'])
                return 'CONTEXT'

            runner = IndependentReasoningJobRunner(
                SimpleNamespace(next_lane=next_lane), SimpleNamespace(descriptor=descriptor),
                SimpleNamespace(), deployment_role='delivery', graph_writer_guard=guard,
            )
            runner.worker_liveness_loop = lambda *_: None
            runner.prepare_queue_turn = lambda: {'status': 'ready'}

            def run(_preparation):
                self.assertTrue(guard.status()['acquired'])
                turns.append(len(turns) + 1)
                return {'status': 'completed', 'processedCount': 1}

            def sleep(seconds):
                sleeps.append((len(turns), seconds))
                self.assertTrue(candidate.acquire()['acquired'])
                self.assertFalse(guard.acquire()['acquired'])
                guard.release()
                candidate.release()

            runner._run_once = run
            with patch('digital_twin.modules.reasoning.application.independent_reasoning_engine.time.sleep', side_effect=sleep):
                runner.watch(should_retire=lambda: len(turns) == 7)
            self.assertEqual([(3, 5), (6, 5)], sleeps)
            self.assertEqual(list(range(1, 8)), turns)
            self.assertFalse(guard.status()['acquired'])
            self.assertTrue(candidate.acquire()['acquired'])
            candidate.release()

    def test_watch_fast_path_requires_progress_and_due_work_and_never_bypasses_backoff(self):
        completed = {'status': 'completed', 'processedCount': 1}
        queue = SimpleNamespace(next_lane=Mock(return_value='REALTIME'))
        runner = IndependentReasoningJobRunner(
            queue, SimpleNamespace(descriptor=descriptor), SimpleNamespace(), deployment_role='delivery',
        )
        for role, result in [
            ('candidate', completed), ('configured', completed),
            *[('delivery', {'status': status, 'processedCount': 1}) for status in
              ['idle', 'retry', 'failed', 'excluded', 'deferred', 'lease-lost', 'inactive-control-binding']],
            ('delivery', {'status': 'completed', 'processedCount': 0}),
            ('delivery', {**completed, 'retryAfterSeconds': 12}),
            ('delivery', {**completed, 'graphWriterBackoff': {'retryAfterSeconds': 12}}),
            ('delivery', {**completed, 'result': {'retryable': True}}),
        ]:
            with self.subTest(role=role, result=result):
                runner.deployment_role = role
                queue.next_lane.reset_mock()
                runner._consecutive_delivery_turns = 2
                self.assertEqual(5, runner.watch_delay_seconds(result, 5))
                self.assertEqual(0, runner._consecutive_delivery_turns)
                queue.next_lane.assert_not_called()
        runner.deployment_role = 'active'
        for response in ['', RuntimeError('queue unavailable')]:
            queue.next_lane.side_effect = response if isinstance(response, Exception) else None
            queue.next_lane.return_value = response
            self.assertEqual(5, runner.watch_delay_seconds(completed, 5))
        queue.next_lane.side_effect = None
        queue.next_lane.return_value = 'CONTEXT'
        self.assertEqual([0, 0, 5, 0], [runner.watch_delay_seconds(completed, 5) for _ in range(4)])
        runner.queue = SimpleNamespace()
        self.assertEqual(5, runner.watch_delay_seconds(completed, 5))
        runner.worker_liveness_loop = lambda *_: None
        runner.run_watch_turn = Mock(return_value=completed)
        with patch('digital_twin.modules.reasoning.application.independent_reasoning_engine.time.sleep') as sleep:
            runner.watch(should_retire=lambda: True)
            sleep.assert_not_called()
            runner.run_watch_turn.assert_called_once()

    def test_optional_database_cache_omission_preserves_graphs_memory_hits_and_source_identity(self):
        from digital_twin.infrastructure import ontology_projection as api
        from projection_input_fixture import PersistentCache, RULES, clear_caches, recorder, source_snapshot

        clear_caches(api)
        self.addCleanup(clear_caches, api)
        source = source_snapshot()
        persistent = PersistentCache()
        replay = recorder(api, source, cache=True, persistent=persistent)
        expected = replay.build_graph_assembly(deepcopy(source), RULES)
        self.assertEqual(['get', 'put'], persistent.calls)
        clear_caches(api)
        live = recorder(api, source, cache=True, persistent=persistent)
        # Match delivery composition: omit the optional port, not source settings.
        live.graph_assembly_cache_store = None
        before = deepcopy(live.settings)
        actual = live.build_graph_assembly(deepcopy(source), RULES)
        self.assertEqual(asdict(expected[0]), asdict(actual[0]))
        self.assertEqual(asdict(expected[1]), asdict(actual[1]))
        self.assertEqual(replay.last_runtime_contexts, live.last_runtime_contexts)
        self.assertEqual(before, live.settings)
        self.assertEqual(['get', 'put'], persistent.calls)
        self.assertFalse(actual[2]['runtimeStages'].get('graphAssemblyPersistentCacheStored', 0))
        actual[0].worldview['callerMutation'] = True
        hit = live.build_graph_assembly(deepcopy(source), RULES)
        self.assertEqual('hit', hit[2]['status'])
        self.assertEqual('memory', hit[2]['cacheLayer'])
        self.assertEqual(asdict(expected[0]), asdict(hit[0]))
        changed = deepcopy(source)
        changed.positions[0].current_price += 1
        changed.positions[0].source_as_of = '2026-07-20T00:02:00Z'
        changed.generated_at = changed.positions[0].source_as_of
        self.assertNotEqual('hit', live.build_graph_assembly(changed, RULES)[2]['status'])
        # A new replay process still reuses the persisted original input.
        clear_caches(api)
        restored = recorder(api, source, cache=True, persistent=persistent)
        restored_result = restored.build_graph_assembly(deepcopy(source), RULES)
        self.assertEqual('persistent', restored_result[2]['cacheLayer'])
        self.assertEqual(asdict(expected[1]), asdict(restored_result[1]))

    def test_source_reads_release_writer_but_native_inference_rechecks_claim_and_control(self):
        with tempfile.TemporaryDirectory() as directory:
            guard = LocalGraphWriterGuard('live', 'delivery', Path(directory))
            contender = LocalGraphWriterGuard('active', 'active', Path(directory))
            background = LocalGraphWriterGuard('candidate', 'candidate', Path(directory))
            executor = FakeExecutor()
            original_execute = executor.execute
            def execute(request, snapshots):
                self.assertTrue(guard.status()['acquired'])
                self.assertFalse(contender.acquire()['acquired'])
                contender.release()
                return original_execute(request, snapshots)
            executor.execute = execute
            prepared = []
            def prepare(request, snapshots, progress_callback=None):
                self.assertFalse(guard.status()['acquired'])
                self.assertTrue(contender.acquire()['acquired'])
                contender.release()
                prepared.append((request.request_id, snapshots[0].account_id))
            executor.prepare_inputs = prepare
            assembler = FakeAssembler()
            def assemble(request):
                self.assertFalse(guard.status()['acquired'])
                self.assertEqual('delivery-waiting', background.acquire()['status'])
                self.assertTrue(contender.acquire()['acquired'])
                contender.release()
                return FakeAssembler().assemble(request)
            assembler.assemble = assemble
            queue = SimpleNamespace(heartbeat=lambda ids, worker, seconds, claimed_tokens:
                ids == ['job:1'] and claimed_tokens == {'job:1': 'original-claim'})
            engine = V2ReasoningEngine(descriptor(), assembler, executor, FakeCandidateBuilder())
            runner = IndependentReasoningJobRunner(queue, engine, SimpleNamespace(), graph_writer_guard=guard)
            runner.job_transitions.remember([{'jobId': 'job:1', 'claimedAt': 'original-claim'}])
            runner.prepare_queue_turn = lambda: {'status': 'ready'}
            runner.control_binding_status = Mock(return_value={'selected': True})
            runner.execution_readiness = Mock(return_value={'ready': True})
            runner._run_once = lambda _: engine.consume([source_event()], input_assembly_scope=
                lambda: runner.unlocked_input_assembly(['job:1'], threading.Event()))
            result = runner.run_once()
            self.assertNotEqual('deferred', result['status'])
            self.assertEqual(1, len(prepared))
            self.assertEqual('acct', prepared[0][1])
            self.assertIn('inputContextPreparationMs', result['stage_durations_ms'])
            runner.control_binding_status.assert_called_once()
            runner.execution_readiness.assert_called_once()
            self.assertFalse(guard.status()['acquired'])
            self.assertTrue(background.acquire()['acquired'])
            background.release()

    def test_source_preparation_cannot_execute_after_writer_claim_or_deployment_changes(self):
        failures = ['busy', 'lease-lost', 'lease-unknown', 'deployment', 'readiness', 'source-error']
        cases = [('delivery', failure) for failure in failures]
        cases += [('candidate', failure) for failure in failures]
        for role, failure in cases:
            with self.subTest(role=role, failure=failure), tempfile.TemporaryDirectory() as directory:
                guard = LocalGraphWriterGuard('live', role, Path(directory))
                contender = LocalGraphWriterGuard('active', 'active', Path(directory))
                executor = Mock()
                queue = SimpleNamespace(heartbeat=Mock(return_value=failure != 'lease-lost'))
                if failure == 'lease-unknown': queue.heartbeat.side_effect = RuntimeError('offline')
                assembler = FakeAssembler()
                def assemble(request):
                    self.assertFalse(guard.status()['acquired'])
                    if failure == 'source-error': raise RuntimeError('source unavailable')
                    if failure == 'busy':
                        guard._expire_preparation_grace(guard._preparation_token)
                        self.assertTrue(contender.acquire()['acquired'])
                    return FakeAssembler().assemble(request)
                assembler.assemble = assemble
                engine = V2ReasoningEngine(descriptor(), assembler, executor, FakeCandidateBuilder())
                runner = IndependentReasoningJobRunner(queue, engine, SimpleNamespace(), graph_writer_guard=guard)
                runner.prepared_input_wait_seconds = lambda: 0
                runner.prepare_queue_turn = lambda: {'status': 'ready'}
                runner.control_binding_status = lambda _: {'selected': failure != 'deployment'}
                runner.execution_readiness = lambda: {'ready': failure != 'readiness'}
                runner._run_once = lambda _: engine.consume([source_event()], input_assembly_scope=
                    lambda: runner.unlocked_input_assembly(['job:1'], threading.Event()))
                try:
                    if failure == 'source-error':
                        with self.assertRaisesRegex(RuntimeError, 'source unavailable'): runner.run_once()
                    else:
                        result = runner.run_once()
                        self.assertEqual('deferred', result['status'])
                        self.assertTrue(result['retryable'])
                        if failure == 'busy':
                            self.assertEqual('typedb-graph-writer-owned', result['reason_code'])
                            self.assertTrue(contender.status()['acquired'])
                    executor.execute.assert_not_called()
                    self.assertFalse(guard.status()['acquired'])
                    self.assertFalse(guard.status()['grantedTurnReserved'])
                finally:
                    contender.release()

    def test_short_candidate_input_keeps_granted_turn_and_rechecks_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            guard = LocalGraphWriterGuard('candidate', 'candidate', Path(directory))
            delivery = LocalGraphWriterGuard('active', 'delivery', Path(directory))
            prepared = FakeAssembler().assemble(None)
            assembler = Mock()
            def assemble(request):
                self.assertFalse(guard.status()['acquired'])
                self.assertGreater(guard.status()['inputPreparationGraceSeconds'], 12)
                self.assertEqual('granted-turn-reserved', delivery.acquire()['status'])
                return prepared
            assembler.assemble.side_effect = assemble
            executor = FakeExecutor()
            execute = executor.execute
            def run_native(request, snapshots):
                self.assertTrue(guard.status()['acquired'])
                self.assertIs(prepared['snapshots'][0], snapshots[0])
                self.assertFalse(delivery.acquire()['acquired'])
                return execute(request, snapshots)
            executor.execute = Mock(side_effect=run_native)
            engine = V2ReasoningEngine(descriptor(), assembler, executor, FakeCandidateBuilder())
            heartbeat = Mock(return_value=True)
            runner = IndependentReasoningJobRunner(SimpleNamespace(heartbeat=heartbeat), engine,
                SimpleNamespace(), graph_writer_guard=guard)
            runner.prepare_queue_turn = lambda: {'status': 'ready'}
            runner.control_binding_status = Mock(return_value={'selected': True})
            runner.execution_readiness = Mock(return_value={'ready': True})
            runner._run_once = lambda _: engine.consume([source_event()], input_assembly_scope=
                lambda: runner.unlocked_input_assembly(['job:1'], threading.Event()))
            result = runner.run_once()
            self.assertNotEqual('deferred', result['status'])
            assembler.assemble.assert_called_once()
            executor.execute.assert_called_once()
            heartbeat.assert_called_once()
            runner.control_binding_status.assert_called_once()
            runner.execution_readiness.assert_called_once()
            self.assertLess(result['stage_durations_ms']['preparedInputWriterWaitMs'], 1000)
            self.assertIsNone(guard._preparation_timer)
            self.assertTrue(delivery.acquire()['acquired'])
            delivery.release()

    def test_candidate_prepares_once_despite_delivery_arriving_during_source_read(self):
        with tempfile.TemporaryDirectory() as directory:
            guard = LocalGraphWriterGuard('candidate', 'candidate', Path(directory))
            delivery = LocalGraphWriterGuard('active', 'delivery', Path(directory))
            prepared = FakeAssembler().assemble(None)
            waiting = threading.Event()
            finished = threading.Event()
            results, errors = [], []
            claims = []
            assembler = FakeAssembler()
            def assemble(request):
                self.assertFalse(guard.status()['acquired'])
                # Model a source read that outlasted its bounded grace.
                guard._expire_preparation_grace(guard._preparation_token)
                self.assertFalse(guard.status()['grantedTurnReserved'])
                self.assertTrue(delivery.acquire()['acquired'])
                self.assertTrue(delivery.status()['deliveryIntent'])
                return prepared
            assembler.assemble = Mock(side_effect=assemble)
            executor = FakeExecutor()
            original = executor.execute
            def execute(request, snapshots):
                self.assertTrue(guard.status()['acquired'])
                self.assertIs(prepared['snapshots'][0], snapshots[0])
                self.assertFalse(delivery.acquire()['acquired'])
                return original(request, snapshots)
            executor.execute = Mock(side_effect=execute)
            engine = V2ReasoningEngine(descriptor(), assembler, executor, FakeCandidateBuilder())
            def heartbeat(ids, worker, seconds, claimed_tokens):
                claims.append(dict(claimed_tokens))
                return ids == ['job:1'] and claimed_tokens == {'job:1': 'original-claim'}
            runner = IndependentReasoningJobRunner(
                SimpleNamespace(heartbeat=heartbeat), engine, SimpleNamespace(),
                graph_writer_guard=guard)
            runner.job_transitions.remember([{'jobId': 'job:1', 'claimedAt': 'original-claim'}])
            runner.prepare_queue_turn = lambda: {'status': 'ready'}
            runner.control_binding_status = lambda _: {'selected': True}
            runner.execution_readiness = lambda: {'ready': True}
            runner._run_once = lambda _: engine.consume([source_event()], input_assembly_scope=
                lambda: runner.unlocked_input_assembly(['job:1'], threading.Event()))
            runner.record_progress = lambda stage, payload: waiting.set()
            def run():
                try:
                    results.append(runner.run_once())
                except BaseException as error:
                    errors.append(error)
                finally:
                    finished.set()
            worker = threading.Thread(target=run)
            worker.start()
            try:
                self.assertTrue(waiting.wait(3))
                self.assertTrue(delivery.status()['acquired'])
                self.assertFalse(guard.status()['acquired'])
                self.assertFalse(guard.status()['grantedTurnReserved'])
                executor.execute.assert_not_called()
                self.assertFalse(finished.is_set())
                # The engine is suspended with its exact input, without a
                # native transaction or candidate reservation blocking delivery.
                time.sleep(0.02)
            finally:
                delivery.release()
                worker.join(timeout=4)
            self.assertFalse(worker.is_alive())
            self.assertEqual([], errors)
            result = results[0]
            self.assertNotEqual('deferred', result['status'])
            assembler.assemble.assert_called_once()
            executor.execute.assert_called_once()
            self.assertGreaterEqual(len(claims), 2)
            self.assertGreater(result['stage_durations_ms']['preparedInputWriterWaitMs'], 0)
            self.assertGreaterEqual(result['duration_ms'], result['stage_durations_ms']['preparedInputWriterWaitMs'])
            self.assertTrue(delivery.acquire()['acquired'])
            delivery.release()

    def test_retained_input_rechecks_authority_after_a_delivery_turn(self):
        for failure in ['lease-lost', 'lease-unknown', 'deployment', 'readiness', 'shutdown']:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                guard = LocalGraphWriterGuard('candidate', 'candidate', Path(directory))
                delivery = LocalGraphWriterGuard('live', 'delivery', Path(directory))
                executor = Mock()
                queue = SimpleNamespace(heartbeat=Mock(return_value=True))
                state = {'changed': False}
                lease_lost = threading.Event()
                assembler = Mock()
                def assemble(request):
                    guard._expire_preparation_grace(guard._preparation_token)
                    self.assertTrue(delivery.acquire()['acquired'])
                    return FakeAssembler().assemble(request)
                assembler.assemble.side_effect = assemble
                engine = V2ReasoningEngine(descriptor(), assembler, executor, FakeCandidateBuilder())
                runner = IndependentReasoningJobRunner(queue, engine, SimpleNamespace(), graph_writer_guard=guard)
                runner.prepare_queue_turn = lambda: {'status': 'ready'}
                runner.control_binding_status = lambda _: {'selected': not (state['changed'] and failure == 'deployment')}
                runner.execution_readiness = lambda: {'ready': not (state['changed'] and failure == 'readiness')}
                runner._run_once = lambda _: engine.consume([source_event()], input_assembly_scope=
                    lambda: runner.unlocked_input_assembly(['job:1'], lease_lost))
                def finish_delivery(_seconds):
                    state['changed'] = True
                    delivery.release()
                    if failure == 'lease-lost': queue.heartbeat.return_value = False
                    if failure == 'lease-unknown': queue.heartbeat.side_effect = RuntimeError('connection lost')
                    if failure == 'shutdown': runner.shutdown()
                with patch.object(lease_lost, 'wait', side_effect=finish_delivery):
                    result = runner.run_once()
                self.assertEqual('deferred', result['status'])
                self.assertEqual({
                    'lease-lost': 'reasoning-claim-lost', 'lease-unknown': 'reasoning-claim-unverified',
                    'deployment': 'inactive-control-binding', 'readiness': 'execution-not-ready',
                    'shutdown': 'reasoning-worker-stopped',
                }[failure], result['reason_code'])
                assembler.assemble.assert_called_once()
                executor.execute.assert_not_called()
                self.assertFalse(guard.status()['acquired'])
                self.assertFalse(guard.status()['grantedTurnReserved'])
                self.assertTrue(delivery.acquire()['acquired'])
                delivery.release()

    def test_prepared_candidate_reserves_only_after_bounded_wait(self):
        with tempfile.TemporaryDirectory() as directory:
            guard = LocalGraphWriterGuard('candidate', 'candidate', Path(directory))
            delivery = LocalGraphWriterGuard('active', 'delivery', Path(directory))
            runner = IndependentReasoningJobRunner(
                SimpleNamespace(heartbeat=lambda *args: True), SimpleNamespace(descriptor=descriptor),
                SimpleNamespace(), graph_writer_guard=guard,
            )
            runner.control_binding_status = lambda _: {'selected': True}
            runner.record_progress = lambda *args: None
            lease_lost = threading.Event()
            elapsed = [0]
            self.assertTrue(delivery.acquire()['acquired'])
            def wait(_seconds):
                self.assertFalse(guard.status()['acquired'])
                self.assertTrue(delivery.status()['acquired'])
                if elapsed[0] < 10:
                    self.assertFalse(guard.status()['grantedTurnReserved'])
                    elapsed[0] = 10
                else:
                    self.assertTrue(guard.status()['grantedTurnReserved'])
                    delivery.release()
                    self.assertFalse(delivery.acquire()['acquired'])
            try:
                with patch('digital_twin.modules.reasoning.application.independent_reasoning_engine.time.monotonic',
                           side_effect=lambda: elapsed[0]), patch.object(lease_lost, 'wait', side_effect=wait):
                    runner.resume_prepared_input(['job:1'], lease_lost)
                self.assertTrue(guard.status()['acquired'])
            finally:
                guard.release()
                delivery.release()
            self.assertTrue(delivery.acquire()['acquired'])
            delivery.release()

    def test_waiting_candidate_claim_gets_a_turn_and_cancellation_frees_it(self):
        for cancellation in ('none', 'idle', 'unselected'):
            with self.subTest(cancellation=cancellation), tempfile.TemporaryDirectory() as directory:
                guard = LocalGraphWriterGuard('candidate', 'candidate', Path(directory))
                delivery = LocalGraphWriterGuard('active', 'delivery', Path(directory))
                class Queue:
                    ready = True
                    def next_lane(self, deployment): return 'GOVERNANCE' if self.ready else ''
                queue = Queue()
                runner = IndependentReasoningJobRunner(queue, SimpleNamespace(descriptor=descriptor),
                    SimpleNamespace(), graph_writer_guard=guard, deployment_role='candidate')
                runner.prepare_queue_turn = lambda: {'status': 'ready'}
                runner._run_once = Mock(return_value={'status': 'completed'})
                self.assertTrue(delivery.acquire()['acquired'])
                with patch('digital_twin.modules.reasoning.application.independent_reasoning_engine.time.monotonic', return_value=0):
                    runner.run_once()
                self.assertFalse(guard.status()['grantedTurnReserved'])
                with patch('digital_twin.modules.reasoning.application.independent_reasoning_engine.time.monotonic', return_value=10):
                    runner.run_once()
                self.assertTrue(guard.status()['grantedTurnReserved'])
                self.assertTrue(delivery.status()['acquired'])
                runner._run_once.assert_not_called()
                if cancellation == 'idle':
                    queue.ready = False
                    runner.run_once()
                elif cancellation == 'unselected':
                    runner.prepare_queue_turn = lambda: {'status': 'inactive-control-binding'}
                    runner.run_once()
                delivery.release()
                if cancellation == 'none':
                    self.assertFalse(delivery.acquire()['acquired'])
                    runner.run_once()
                    runner._run_once.assert_called_once()
                self.assertFalse(guard.status()['grantedTurnReserved'])
                self.assertTrue(delivery.acquire()['acquired'])
                delivery.release()

    def test_retained_input_wait_honors_server_backoff_and_claim_loss_without_a_writer(self):
        for failure in ['backoff', 'lease-lost']:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                guard = LocalGraphWriterGuard('candidate', 'candidate', Path(directory))
                delivery = LocalGraphWriterGuard('live', 'delivery', Path(directory))
                lease_lost = threading.Event()
                runner = IndependentReasoningJobRunner(
                    SimpleNamespace(heartbeat=lambda *args: True), SimpleNamespace(descriptor=descriptor),
                    SimpleNamespace(), graph_writer_guard=guard,
                )
                runner.control_binding_status = lambda _: {'selected': True}
                runner.execution_readiness = lambda: {'ready': True}
                self.assertTrue(guard.acquire()['acquired'])
                def finish(_seconds):
                    self.assertFalse(guard.status()['acquired'])
                    if failure == 'backoff':
                        guard._cooldown_path.unlink()
                    else:
                        lease_lost.set()
                try:
                    with patch.object(lease_lost, 'wait', side_effect=finish):
                        if failure == 'lease-lost':
                            from digital_twin.modules.reasoning.application.independent_reasoning_engine import InputPreparationDeferred
                            with self.assertRaises(InputPreparationDeferred):
                                with runner.unlocked_input_assembly(['job:1'], lease_lost):
                                    guard._expire_preparation_grace(guard._preparation_token)
                                    self.assertTrue(delivery.acquire()['acquired'])
                        else:
                            with runner.unlocked_input_assembly(['job:1'], lease_lost):
                                guard._cooldown_path.write_text(json.dumps({'until': time.time() + 10, 'failures': 1}))
                            self.assertTrue(guard.status()['acquired'])
                finally:
                    guard.release()
                    delivery.release()

    def test_unusable_source_returns_its_reason_without_waiting_for_a_native_writer(self):
        for role in ['delivery', 'candidate']:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as directory:
                guard = LocalGraphWriterGuard('candidate', role, Path(directory))
                delivery = LocalGraphWriterGuard('live', 'delivery', Path(directory))
                assembler, executor = Mock(), Mock()
                def assemble(request):
                    guard._expire_preparation_grace(guard._preparation_token)
                    self.assertTrue(delivery.acquire()['acquired'])
                    return {'status': 'deferred', 'snapshots': [], 'preflight': {
                        'ready': False, 'status': 'source-snapshot-missing',
                        'reason': 'Exact source history is unavailable.',
                    }}
                assembler.assemble.side_effect = assemble
                engine = V2ReasoningEngine(descriptor(), assembler, executor, FakeCandidateBuilder())
                runner = IndependentReasoningJobRunner(
                    SimpleNamespace(), engine, SimpleNamespace(), graph_writer_guard=guard,
                )
                runner.prepare_queue_turn = lambda: {'status': 'ready'}
                runner.resume_prepared_input = Mock(side_effect=AssertionError('No native work is ready'))
                runner._run_once = lambda _: engine.consume([source_event()], input_assembly_scope=
                    lambda: runner.unlocked_input_assembly(['job:1'], threading.Event()))
                try:
                    result = runner.run_once()
                    self.assertEqual('source-snapshot-missing', result['reason_code'])
                    self.assertEqual(0, result['stage_durations_ms']['preparedInputWriterWaitMs'])
                    runner.resume_prepared_input.assert_not_called()
                    executor.execute.assert_not_called()
                    self.assertFalse(guard.status()['acquired'])
                    self.assertTrue(delivery.status()['acquired'])
                finally:
                    delivery.release()

    def test_exact_report_reuse_preserves_repairs_scope_thresholds_and_mutation_isolation(self):
        cache = ExactPerformanceReportCache(2)
        evaluator = Mock(side_effect=lambda rows, minimum_sample_count: {'rows': deepcopy(rows), 'minimum': minimum_sample_count})
        rows = [{'accountId': 'one', 'outcomes': [{'observedAt': 'now', 'return': 1}]}]
        expected = cache.evaluate(rows, 5, evaluator)
        expected['rows'].clear()
        self.assertEqual(rows, cache.evaluate(rows, 5, evaluator)['rows'])
        self.assertEqual(1, evaluator.call_count)
        for field, value in [('return', -1), ('observedAt', 'later')]:
            changed = deepcopy(rows); changed[0]['outcomes'][0][field] = value
            self.assertEqual(changed, cache.evaluate(changed, 5, evaluator)['rows'])
        changed = deepcopy(rows); changed[0]['accountId'] = 'two'
        cache.evaluate(changed, 5, evaluator)
        cache.evaluate(changed, 6, evaluator)
        cache.evaluate(rows, 5, evaluator)
        self.assertEqual(6, evaluator.call_count)
        failing = Mock(side_effect=RuntimeError('unavailable'))
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, 'unavailable'):
                cache.evaluate(rows, 5, failing)
        self.assertEqual(2, failing.call_count)

    def test_committed_enqueue_wakes_but_rollback_and_suppression_do_not(self):
        store = object.__new__(MySQLNotificationJobStore)
        events = []; signal = Mock(); signal.notify.side_effect = lambda: events.append('wake')
        store.delivery_wakeup = Mock(return_value=signal)
        @contextmanager
        def transaction():
            events.append('begin'); yield object(); events.append('commit')
        store.transaction = transaction; store.enqueue_with_connection = Mock(return_value=True)
        self.assertTrue(store.enqueue(object()))
        self.assertEqual(['begin', 'commit', 'wake'], events)
        events.clear(); store.enqueue_with_connection.return_value = False
        self.assertFalse(store.enqueue(object())); self.assertEqual(['begin', 'commit'], events)
        events.clear(); store.enqueue_with_connection.side_effect = RuntimeError('rollback')
        with self.assertRaisesRegex(RuntimeError, 'rollback'): store.enqueue(object())
        self.assertEqual(['begin'], events)

    def test_cross_process_wake_is_bounded_isolated_and_recovers_when_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            signal = NotificationWakeSignal(path=Path(directory)/'wake')
            before = signal.version()
            subprocess.run([sys.executable, '-c',
                'from digital_twin.modules.notifications.infrastructure.notification.wakeup import NotificationWakeSignal; import sys; NotificationWakeSignal(path=sys.argv[1]).notify()',
                str(signal.path)], check=True)
            self.assertNotEqual(before, signal.version())
            sleep = Mock(); signal.wait(before, lambda: True, 30, clock=lambda: 0, sleep=sleep)
            sleep.assert_not_called()
            ticks = iter([0, 1, 2]); signal.wait(signal.version(), lambda: True, 2, clock=lambda: next(ticks), sleep=sleep)
            self.assertEqual([((1.0,),), ((1.0,),)], [(c.args,) for c in sleep.call_args_list])
            bad = NotificationWakeSignal(path=Path(directory)/'missing'/'wake'); bad.notify()
            self.assertIsNone(bad.version())
            self.assertNotEqual(NotificationWakeSignal({'mysqlDatabase': 'a'}).path,
                                NotificationWakeSignal({'mysqlDatabase': 'b'}).path)

    def test_notification_scheduler_observes_wakes_during_delivery_and_keeps_polling_fallback(self):
        wake = Mock(); wake.version.return_value = 'before-claim'
        runner = SimpleNamespace(run_once=Mock(return_value=0))
        scheduler = NotificationQueueScheduler(runner, 30, error_reporter=Mock(),
            lifetime=SimpleNamespace(should_retire=lambda: False), wakeup=wake)
        wake.wait.side_effect = lambda *args: scheduler.stop()
        with patch('digital_twin.infrastructure.schedulers.install_stop_handlers'):
            scheduler.run_forever()
        self.assertEqual('before-claim', wake.wait.call_args.args[0])
        self.assertEqual(1, runner.run_once.call_count)

    def test_coverage_can_block_without_delaying_delivery(self):
        auditing, release_audit, audit_finished = (threading.Event() for _ in range(3))

        def audit():
            auditing.set()
            try:
                release_audit.wait(3)
            finally:
                audit_finished.set()
            return {}

        runner = SimpleNamespace(run_once=Mock())
        scheduler = NotificationQueueScheduler(
            runner, 30, error_reporter=Mock(), coverage_turn_factory=lambda: audit,
            lifetime=SimpleNamespace(should_retire=lambda: True),
        )

        def deliver(**kwargs):
            self.assertTrue(auditing.wait(2))
            self.assertFalse(audit_finished.is_set())
            return 0

        runner.run_once.side_effect = deliver
        try:
            with patch("digital_twin.infrastructure.schedulers.install_stop_handlers"):
                scheduler.run_forever()
            self.assertTrue(scheduler.coverage_stop.is_set())
            runner.run_once.assert_called_once()
        finally:
            release_audit.set()
            self.assertTrue(audit_finished.wait(2))

    def test_coverage_reserves_one_connection_in_a_separate_pool(self):
        from digital_twin.infrastructure.composition.notifications import build_investment_alert_coverage_turn

        settings = {"mysqlConnectionPoolSize": "2", "_mysqlPoolRole": "realtime"}
        with patch("digital_twin.infrastructure.operational_store", create=True) as stores:
            turn = build_investment_alert_coverage_turn(settings)
        self.assertTrue(callable(turn))
        for store in (stores.reasoning_engine_registry_store, stores.investment_alert_coverage_store):
            self.assertEqual("alert-coverage", store.call_args.args[0]["_mysqlPoolRole"])
            self.assertEqual("1", store.call_args.args[0]["mysqlConnectionPoolSize"])
        stores.notification_job_store.assert_called_once_with(settings)
        self.assertEqual("realtime", settings["_mysqlPoolRole"])


class RuleLatencyHistoryTests(StabilizationDatabaseCase):
    def _coverage_source(self, event_id, job_id, stamp, *, result=None, deployment=None, status="completed",
                         account="coverage-account", mode="direct"):
        deployment = deployment or self.deployment
        stamp = stamp.isoformat().replace("+00:00", "Z")
        self.sql(
            "INSERT IGNORE INTO domain_events (event_id,name,occurred_at,payload_json,event_json) "
            "VALUES (%s,'coverage-fixture',%s,%s,'{}')",
            (event_id, stamp, json.dumps({"sourceObservedAt": stamp})),
        )
        self.sql(
            "INSERT INTO reasoning_engine_jobs (job_id,deployment_id,source_event_id,source_boundary_json,"
            "scope_key,input_fingerprint,request_json,result_json,job_status,last_error,created_at,updated_at) "
            "VALUES (%s,%s,%s,'{}','','','{}',%s,%s,'',%s,%s)",
            (job_id, deployment, job_id, json.dumps(result or {}), status, stamp, stamp),
        )
        self.sql(
            "INSERT INTO reasoning_engine_job_sources (deployment_id,survivor_job_id,source_event_id,"
            "account_id,symbol,source_snapshot_at,representation_mode,created_at) "
            "VALUES (%s,%s,%s,%s,'AAA',%s,%s,%s)",
            (deployment, job_id, event_id, account, stamp, mode, stamp),
        )

    def test_coverage_pages_resume_and_older_lineage_cannot_replace_newer_outcome(self):
        store = coverage_storage.MySQLInvestmentAlertCoverageStore(self.settings)
        now = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
        prefix = self.deployment + ":"
        event = prefix + "overlap"
        for i in range(4):
            self._coverage_source(prefix + "old-" + str(i), prefix + "old-job-" + str(i), now - timedelta(hours=1))
        self._coverage_source(event, prefix + "old-survivor", now - timedelta(minutes=30), status="queued")
        self._coverage_source(event, prefix + "new-survivor", now - timedelta(minutes=1), mode="coalesced")
        self._coverage_source(prefix + "foreign", prefix + "foreign-job", now - timedelta(minutes=1),
                              deployment=prefix + "other")
        with patch.object(coverage_storage, "_PAGE_SIZE", 2):
            with patch.object(coverage_storage, "derive_coverage_outcome", side_effect=RuntimeError("audit write failed")):
                with self.assertRaisesRegex(RuntimeError, "audit write failed"):
                    store.reconcile(self.deployment, now=now)
            self.assertIsNone(self.sql(
                "SELECT deployment_id FROM investment_alert_coverage_scan WHERE deployment_id = %s",
                (self.deployment,),
            ))
            first = store.reconcile(self.deployment, now=now)
            self.assertEqual("projection-in-progress", first["status"])
            self.assertEqual(1, first["newSourceCount"])
            replacement = coverage_storage.MySQLInvestmentAlertCoverageStore(self.settings)
            second = replacement.reconcile(self.deployment, now=now + timedelta(seconds=5))
            self.assertEqual(0, second["newSourceCount"])
            last = replacement.reconcile(self.deployment, now=now + timedelta(seconds=10))
            self.assertEqual("projection-in-progress", last["status"])
            last = replacement.reconcile(self.deployment, now=now + timedelta(seconds=15))
        self.assertEqual(5, last["recordCount"])
        self.assertEqual(
            prefix + "new-survivor",
            self.sql("SELECT survivor_job_id FROM investment_alert_coverage "
                     "WHERE deployment_id=%s AND source_event_id=%s", (self.deployment, event))["survivor_job_id"],
        )

    def test_coverage_revisits_pending_subject_and_uses_verified_receipt_once(self):
        store = coverage_storage.MySQLInvestmentAlertCoverageStore(self.settings)
        now = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
        source = now - timedelta(seconds=60)
        prefix = self.deployment + ":"
        batch, case, job = prefix + "batch", prefix + "case", prefix + "alert"
        self._coverage_source(prefix + "source", prefix + "run", source, status="processing",
                              result={"reasoning_case_id": batch, "candidate_events": [
                                  {"symbol": "AAA", "accountId": "coverage-account"}
                              ]})
        stamp = source.isoformat().replace("+00:00", "Z")
        queued = (source + timedelta(seconds=20)).isoformat().replace("+00:00", "Z")
        claimed = (source + timedelta(seconds=25)).isoformat().replace("+00:00", "Z")
        receipt = (source + timedelta(seconds=35)).isoformat().replace("+00:00", "Z")
        self.sql(
            "INSERT INTO investment_subject_decision_cases (subject_case_id,batch_case_id,request_id,"
            "deployment_id,account_id,symbol,payload_json,created_at,updated_at) "
            "VALUES (%s,%s,%s,%s,'coverage-account','AAA','{}',%s,%s)",
            (case, batch, batch, self.deployment, stamp, stamp),
        )
        first = store.reconcile(self.deployment, now=now)
        self.assertFalse(first["latest"][0]["terminal"])
        self.sql(
            "INSERT INTO notification_jobs (job_id,account_id,message_type,symbol,created_at,updated_at,"
            "processing_started_at,status,last_error,text,payload_json) "
            "VALUES (%s,'coverage-account','investmentInsight','AAA',%s,%s,%s,'done','','',%s)",
            (job, queued, receipt, claimed, json.dumps({"context": {
                "investmentSubjectDecisionCaseId": case,
                "finalAiDeliveryGate": {"decision": "send", "pushValueClass": "fixture"},
                "relationChangeEvidence": {"largePayload": "x" * 10000},
            }})),
        )
        for index, (completed, verified) in enumerate(((claimed, "true"), (receipt, True), (receipt, True))):
            self.sql(
                "INSERT INTO notification_delivery_attempts (attempt_id,job_id,channel,audience,status,reason,"
                "metadata_json,started_at,completed_at) VALUES "
                "(%s,%s,'accountNotification','account','delivered','',%s,%s,%s)",
                (job + str(index), job, json.dumps({"receiptVerified": verified}), claimed, completed),
            )
        second = store.reconcile(self.deployment, now=now + timedelta(seconds=20))
        self.assertEqual(1, second["pendingSourceCount"])
        self.assertEqual(job, second["latest"][0]["notificationJobId"])
        self.assertTrue(second["latest"][0]["terminal"])
        self.assertEqual("fixture", second["latest"][0]["pushValueClass"])
        with store.connect() as connection:
            notification_context = store._notification_rows(connection, {job}, stamp)[job]["context"]
        self.assertNotIn("relationChangeEvidence", notification_context)
        self.assertEqual(1, second["deliveryLatency"]["verifiedReceipts"])
        self.assertEqual(35, second["deliveryLatency"]["sourceToReceipt"]["p95Seconds"])
        self.assertEqual(5, second["deliveryLatency"]["notificationQueueWait"]["p95Seconds"])

    def test_shadow_history_limits_identities_before_payloads_without_changing_scope_or_ties(self):
        stamp = '2026-10-24T00:00:00Z'; future = '2026-10-25T00:00:00Z'
        for index, (account, symbol, observed, orphan) in enumerate([
                (self.deployment, 'AAA', stamp, False), (self.deployment, 'AAA', stamp, False),
                ('other', 'AAA', stamp, False), (self.deployment, 'BBB', stamp, False),
                (self.deployment, 'AAA', future, False), (self.deployment, 'AAA', stamp, True)]):
            identity = self.deployment + ':' + str(index)
            if not orphan:
                episode = {'accountId': account, 'symbol': symbol, 'hypothesisId': identity,
                           'hypothesis': {'claim': 'preserve', 'audit': 'x'*10000}, 'observedFromAt': stamp}
                self.sql('INSERT INTO investment_hypothesis_observation_episodes '
                    '(episode_id,account_id,symbol,claim_identity,payload_json,created_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s)',
                    (identity,account,symbol,identity,json.dumps(episode),stamp,stamp))
            self.sql('INSERT INTO investment_hypothesis_observation_outcomes '
                '(outcome_id,observation_episode_id,account_id,symbol,observed_at,payload_json,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)',
                (identity,identity,account,symbol,observed,json.dumps({'price':index}),stamp))
        rows = self.decisions.shadow_performance_episodes(account_id=self.deployment,symbol='AAA',limit=1,as_of=stamp)
        self.assertEqual([self.deployment+':1'], [r['episodeId'] for r in rows])
        self.assertEqual(10000, len(rows[0]['hypothesisSet']['hypotheses'][0]['audit']))
        self.assertEqual(stamp, rows[0]['outcomes'][0]['observedAt'])
        rows = self.decisions.shadow_performance_episodes(account_id=self.deployment,symbol='AAA',limit=2,as_of=stamp)
        self.assertEqual([self.deployment+':1',self.deployment+':0'], [r['episodeId'] for r in rows])
