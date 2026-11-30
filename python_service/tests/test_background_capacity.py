import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from digital_twin.infrastructure import background_capacity as api


class BackgroundCapacityTests(unittest.TestCase):
    def test_live_activity_and_quiet_period_defer_only_new_background_turns(self):
        from digital_twin.infrastructure.realtime_activity import RealtimeActivity
        with tempfile.TemporaryDirectory() as directory:
            clock = Mock(return_value=1000)
            live = RealtimeActivity(Path(directory) / 'live.lock', quiet_seconds=20, clock=clock)
            guard = api.BackgroundCapacity(Path(directory) / 'slots', pressure_reader=lambda: 'normal',
                realtime_reader=live.active, emit=Mock())
            with live.turn():
                with guard.acquire() as admitted:
                    self.assertFalse(admitted)
            clock.return_value = 1019
            with guard.acquire() as admitted:
                self.assertFalse(admitted)
            clock.return_value = 1021
            with guard.acquire() as admitted:
                self.assertTrue(admitted)

    def test_warning_pressure_defers_before_claim_with_recovery_hysteresis(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, pressure = Mock(return_value=0), Mock(return_value='warning')
            guard = api.BackgroundCapacity(directory, clock=clock, pressure_reader=pressure, emit=Mock())
            with guard.acquire() as admitted:
                self.assertFalse(admitted)
            pressure.return_value = 'normal'
            clock.return_value = 10
            with guard.acquire() as admitted:
                self.assertFalse(admitted)
            clock.return_value = 31
            with guard.acquire() as admitted:
                self.assertTrue(admitted)

    def test_ai_turns_use_the_first_unlocked_gap(self):
        from digital_twin.infrastructure.realtime_activity import RealtimeActivity
        with tempfile.TemporaryDirectory() as directory:
            live = RealtimeActivity(Path(directory) / "realtime-activity.lock")
            for worker in ("ai-control", "ai-evidence", "model-review"):
                with self.subTest(worker=worker), patch.dict(os.environ, {
                    "ORBIT_BACKGROUND_ADMISSION": "1", "ORBIT_BACKGROUND_WORKER": worker,
                }), patch("digital_twin.infrastructure.settings.data_dir", return_value=Path(directory)), \
                        patch.object(api, "_managed_capacity", None), \
                        patch.object(api, "host_memory_pressure", return_value="normal"), patch("builtins.print"):
                    with live.turn():
                        pass
                    expected = "deferred" if worker == "model-review" else "ran"
                    self.assertEqual(expected, api.managed_background_call(lambda: "ran", "deferred"))

    def test_realtime_probe_wait_has_a_deadline(self):
        from digital_twin.infrastructure.realtime_activity import RealtimeActivity
        with tempfile.TemporaryDirectory() as directory:
            activity = RealtimeActivity(Path(directory) / "live.lock", quiet_seconds=0)
            clock = Mock(side_effect=[10, 10, 10.25, 10.5])
            sleep = Mock()
            with activity.turn():
                self.assertFalse(activity.wait_until_idle(0.5, monotonic=clock, sleep=sleep))
            self.assertEqual([0.25, 0.25], [call.args[0] for call in sleep.call_args_list])
            self.assertTrue(activity.wait_until_idle(0.5))

    def test_compiled_batch_is_bounded_independently_of_native_writer_limits(self):
        from digital_twin.modules.reasoning.application.independent_reasoning_engine import IndependentReasoningJobRunner
        runner = IndependentReasoningJobRunner(Mock(), Mock(), Mock(), settings={
            '_ruleExecutionBackend': 'compiled-rulebox-v1', 'typedbNativeRuleTargetSymbolLimit': 1})
        self.assertEqual(8, runner.lane_batch_limit('REALTIME'))
        self.assertEqual(8, runner.native_target_symbol_limit())
        runner.settings['reasoningEngineCompiledBatchSize'] = 500
        self.assertEqual(16, runner.native_target_symbol_limit())
        runner.settings = {}
        self.assertEqual(2, runner.lane_batch_limit('REALTIME'))

    def test_long_research_does_not_occupy_central_slot_and_pressure_still_blocks_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            background = api.BackgroundCapacity(root / "background-capacity", pressure_reader=lambda: "normal", emit=Mock())
            with background.acquire() as admitted, patch.dict(os.environ, {"ORBIT_BACKGROUND_ADMISSION": "1", "ORBIT_BACKGROUND_WORKER": "ai-control"}), \
                    patch('digital_twin.infrastructure.settings.data_dir', return_value=root), \
                    patch.object(api, "_managed_capacity", None), patch.object(api, "host_memory_pressure", return_value="normal"):
                self.assertTrue(admitted)
                self.assertEqual(42, api.managed_background_call(lambda: 42, "deferred"))
                guard = api._managed_capacity
                self.assertEqual(root / "central-ai-capacity", guard.directory)
                guard.pressure_reader = lambda: "critical"
                guard.last_pressure_check = None
                callback = Mock()
                self.assertEqual("deferred", api.managed_background_call(callback, "deferred"))
                callback.assert_not_called()

    def test_central_heartbeat_survives_denied_admission_without_building_heavy_service(self):
        from types import SimpleNamespace
        from digital_twin.infrastructure.cli import ai_control_command
        store = Mock()
        store.worker_preflight.return_value = None
        with patch('digital_twin.infrastructure.service_factory.build_ai_control_runtime', return_value=store), \
                patch('digital_twin.infrastructure.service_factory.build_ai_control_service') as build, \
                patch('digital_twin.infrastructure.cli.runtime_settings', return_value={}), \
                patch.object(api, 'managed_background_call', side_effect=lambda call, fallback: fallback), patch('builtins.print'):
            self.assertEqual(0, ai_control_command(SimpleNamespace(ai_control_action='once')))
        build.assert_not_called()
        self.assertEqual(['checking', 'resource-deferred'], [call.kwargs['activity'] for call in store.record_runtime_pulse.call_args_list])
        # A transient heartbeat write cannot discard a successful owned turn.
        from pymysql.err import OperationalError
        store = Mock()
        store.worker_preflight.return_value = None
        store.record_runtime_pulse.side_effect = OperationalError(2013, 'private SQL')
        service = Mock()
        service.run_once.return_value = {'status': 'completed'}
        with patch('digital_twin.infrastructure.service_factory.build_ai_control_runtime', return_value=store), \
                patch('digital_twin.infrastructure.service_factory.build_ai_control_service', return_value=service), \
                patch('digital_twin.infrastructure.cli.runtime_settings', return_value={}), \
                patch.object(api, 'managed_background_call', side_effect=lambda call, fallback: call()), patch('builtins.print') as output:
            self.assertEqual(0, ai_control_command(SimpleNamespace(ai_control_action='once')))
        import json
        result = json.loads(output.call_args.args[0])
        self.assertEqual('completed', result['status'])
        self.assertEqual(2013, result['telemetryFailures'][0]['mysql']['code'])
        self.assertNotIn('private', repr(result))
        service.run_once.assert_called_once()
        store.record_runtime_pulse.assert_called_once()

    def test_pressure_defers_before_claim_and_resumes_after_stable_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = Mock(return_value=0)
            pressure = Mock(return_value="critical")
            guard = api.BackgroundCapacity(directory, pressure_reader=pressure, clock=clock, emit=Mock())
            with guard.acquire() as admitted:
                self.assertFalse(admitted)
            pressure.return_value = "normal"
            clock.return_value = 6
            with guard.acquire() as admitted:
                self.assertFalse(admitted)
            clock.return_value = 31
            with guard.acquire() as admitted:
                self.assertTrue(admitted)

    def test_workers_share_capacity_and_exception_releases_slot(self):
        with tempfile.TemporaryDirectory() as directory:
            first = api.BackgroundCapacity(directory, pressure_reader=lambda: "normal", emit=Mock())
            second = api.BackgroundCapacity(directory, pressure_reader=lambda: "unknown", emit=Mock())
            with self.assertRaisesRegex(RuntimeError, "turn failed"):
                with first.acquire() as admitted:
                    self.assertTrue(admitted)
                    with second.acquire() as other:
                        self.assertFalse(other)
                    raise RuntimeError("turn failed")
            with second.acquire() as admitted:
                self.assertTrue(admitted)
                self.assertEqual("unknown", second.pressure)

    def test_manual_commands_and_realtime_are_not_throttled(self):
        callback = Mock(return_value=42)
        with patch.dict(os.environ, {}, clear=True), patch.object(api, "BackgroundCapacity") as factory:
            self.assertEqual(42, api.managed_background_call(callback))
            factory.assert_not_called()
            self.assertFalse(api.managed_background_should_retire())
        self.assertFalse(api.REALTIME_WORKERS.intersection(api.BACKGROUND_WORKERS))

    def test_managed_deferral_never_claims_jobs(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"ORBIT_BACKGROUND_ADMISSION": "1"}):
            guard = api.BackgroundCapacity(directory, pressure_reader=lambda: "critical", emit=Mock())
            callback = Mock()
            with patch.object(api, "_managed_capacity", guard):
                self.assertEqual({"status": "deferred"}, api.managed_background_call(callback, {"status": "deferred"}))
            callback.assert_not_called()

    def test_linux_uses_available_memory_and_missing_read_remains_unknown(self):
        with patch.object(api.sys, "platform", "linux"), patch.object(Path, "read_text", return_value="MemTotal: 1000 kB\nMemAvailable: 40 kB\n"):
            self.assertEqual("critical", api.host_memory_pressure())
        with patch.object(api.sys, "platform", "linux"), patch.object(Path, "read_text", side_effect=OSError):
            self.assertEqual("unknown", api.host_memory_pressure())

    def test_manager_reserves_priority_and_admission_only_for_heavy_work(self):
        from digital_twin import service_manager as manager
        with patch.object(manager, "runtime_settings", return_value={"mysqlRuntimeManaged": "0", "reasoningEngineAutoRetireStaleCandidateEnabled": "0"}), \
             patch.object(manager, "web_worker_spec", return_value={}), \
             patch.object(manager, "active_reasoning_engine_version", return_value="v2"), \
             patch.object(manager, "candidate_reasoning_worker_enabled", return_value=False), \
             patch.object(manager, "configured_supervisor_available", return_value=True):
            specs = manager.worker_specs()
        self.assertEqual("0", specs["reasoning-engine-delivery"]["processNice"])
        self.assertEqual("0", specs["notifications"]["processNice"])
        self.assertNotIn("ORBIT_BACKGROUND_ADMISSION", specs["monitor"]["env"])
        self.assertEqual("1", specs["investment-research"]["env"]["ORBIT_BACKGROUND_ADMISSION"])
        self.assertEqual("512", specs["investment-research"]["env"]["ORBIT_WORKER_MAX_MEMORY_MB"])


class ReadyDeliveryPriorityTests(unittest.TestCase):
    def runner(self):
        from types import SimpleNamespace
        from digital_twin.modules.reasoning.application.independent_reasoning_engine import IndependentReasoningJobRunner
        class Queue:
            lane = "REALTIME"
            fail = False
            def next_lane(self, deployment_id):
                if self.fail:
                    raise TimeoutError("advisory probe unavailable")
                return self.lane
        engine = Mock()
        engine.descriptor.return_value = SimpleNamespace(deployment_id="active")
        return IndependentReasoningJobRunner(Queue(), engine, Mock(), deployment_role="delivery")

    def test_ready_delivery_gets_two_turns_then_background_cannot_starve(self):
        runner = self.runner()
        result = {"status": "completed", "processedCount": 1}
        self.assertEqual([True, True, False, True], [runner.defer_background_for_ready_delivery(result) for _ in range(4)])

    def test_missing_source_and_failed_probe_leave_background_repair_available(self):
        runner = self.runner()
        result = {"status": "completed", "processedCount": 1}
        runner.queue.lane = None
        self.assertFalse(runner.defer_background_for_ready_delivery(result))
        runner.queue.fail = True
        self.assertFalse(runner.defer_background_for_ready_delivery(result))
        self.assertEqual(0, runner._consecutive_background_deferrals)

    def test_failed_idle_and_candidate_turns_never_defer_background(self):
        runner = self.runner()
        for result in ({"status": "idle"}, {"status": "deferred"},
                       {"status": "completed", "processedCount": 1, "result": {"retryable": True}}):
            self.assertFalse(runner.defer_background_for_ready_delivery(result))
        runner.deployment_role = "candidate"
        self.assertFalse(runner.defer_background_for_ready_delivery({"status": "completed", "processedCount": 1}))
