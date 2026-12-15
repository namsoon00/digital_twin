"""Graph outage isolation, immutable evidence, leased preparation and scoped wakeups."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import Mock, patch

from digital_twin.modules.reasoning.domain.observation_binding import VERSION as BINDING_VERSION
from digital_twin.modules.reasoning.domain.observation_checkpoint import CheckpointNotReady, freeze, reopen, scope, VERSION
from digital_twin.modules.reasoning.domain.observation_evidence import EvidenceContractError, EvidenceReadError, evidence_change_identity, select_evidence
from digital_twin.modules.reasoning.domain.observation_session import ObservationEvidenceSession
from digital_twin.modules.reasoning.application.observation_checkpoints import CheckpointEvidenceReader, ObservationCheckpointService
from test_ai_control import SUBJECT, PACKET
import test_ai_control

NOW = datetime(2026, 11, 1, 1, tzinfo=timezone.utc)
BINDING = {"version": BINDING_VERSION, "deploymentId": "live", "engineVersion": "v2",
    "graphStoreBinding": "graph-live", "sharedGraphStoreBinding": "graph-market", "controlVersion": 1}


def session():
    quote = {**PACKET["facts"][0], "symbol": SUBJECT["symbol"], "sourceAsOf": NOW.isoformat(), "maxAgeMinutes": 2}
    report = {**quote, "id": "report", "kind": "company-financial-state", "payload": "original-document " * 3000}
    facts, coverage = select_evidence([quote, report])
    packet = {**deepcopy(PACKET), "capturedAt": NOW.isoformat().replace("+00:00", "Z"),
        "reasoningBinding": deepcopy(BINDING), "facts": facts, "coverage": coverage}
    return ObservationEvidenceSession(packet, [quote, report])


class CheckpointContractTests(unittest.TestCase):
    def test_partial_checkpoint_serves_reports_and_opted_in_question_reads(self):
        from digital_twin.infrastructure.transactions.observation_checkpoint_publication import publish_checkpoint
        artifact = freeze(session())
        artifact["packet"]["macroCoverage"] = "public-macro-graph-not-ready"
        req = {**SUBJECT, "capability": "portfolio-report"}
        report_session = reopen(artifact, req, BINDING, NOW)
        self.assertEqual("report", report_session.report_index()[0]["factId"])
        question = {**SUBJECT, "capability": "observe", "allowQuestionCheckpoint": True}
        read = reopen(artifact, question, BINDING, NOW + timedelta(minutes=3))
        self.assertEqual("report", read.report_index()[0]["factId"])
        self.assertEqual("stale", read.packet()["quoteAssessment"]["quotes"][0]["status"])
        for strict in ({**question, "capability": "market-observe"}, {**question, "allowQuestionCheckpoint": False}):
            with self.subTest(strict=strict), self.assertRaises(CheckpointNotReady) as failure:
                reopen(artifact, strict, BINDING, NOW)
            self.assertEqual(["public-macro-graph-not-ready"], failure.exception.conditions)
        with self.assertRaises(EvidenceContractError):
            reopen(artifact, {**question, "accountId": "other"}, BINDING, NOW)
        with self.assertRaises(CheckpointNotReady):
            reopen(artifact, question, BINDING, NOW + timedelta(days=2))
        with self.assertRaises(CheckpointNotReady):
            reopen(artifact, req, BINDING, NOW + timedelta(days=2))
        with patch("digital_twin.infrastructure.transactions.observation_checkpoint_publication.active_observation_binding",
                   return_value=BINDING), patch(
                   "digital_twin.infrastructure.transactions.observation_checkpoint_publication.wake_checkpoint_waiters") as wake, patch(
                   "digital_twin.infrastructure.transactions.observation_checkpoint_publication.insert_domain_event_with_connection") as event:
            publish_checkpoint(Mock(), {"binding": BINDING}, artifact, "material", True)
        wake.assert_not_called()
        event.assert_not_called()

        store, reader = Mock(), Mock()
        store.claim.return_value = {"scopeId": scope(SUBJECT, BINDING), "request": SUBJECT, "binding": BINDING}
        store.read.return_value = (freeze(session()), {"status": "processing"})
        reader.capture_session.return_value = report_session
        producer = ObservationCheckpointService(store, reader, lambda: BINDING, lambda: [SUBJECT], clock=lambda: NOW)
        self.assertEqual("retained-complete-checkpoint", producer.run_once()["reason"])
        store.complete.assert_not_called()
        store.read.return_value[0]["packet"]["capturedAt"] = (NOW - timedelta(days=2)).isoformat()
        self.assertEqual("prepared", producer.run_once()["status"])
        store.complete.assert_called_once()

    def test_partial_checkpoint_requires_changed_question_work_and_a_selected_scope(self):
        from digital_twin.modules.ai_orchestration.domain import execution_lanes, question_assessment, scoped_retrieval
        from digital_twin.modules.ai_orchestration.domain.execution_resilience import AIExecutionDeferred
        from digital_twin.modules.ai_orchestration.domain.scoped_research import validate_plan
        from digital_twin.modules.ai_orchestration.domain.validation_diagnostic import PlanValidationError

        store = Mock()
        artifact = freeze(session())
        artifact["packet"]["macroCoverage"] = "public-macro-graph-not-ready"
        store.read.return_value = (artifact, {"status": "ready"})
        reader = CheckpointEvidenceReader(store, lambda: BINDING, lambda: NOW)
        case = {"kind": "brain-case", "capability": "research", "caseId": "original-question",
                "questionContract": {"target": "현금흐름", "period": "공시 분기", "answerCriterion": "현금흐름표 비교"}}
        known = question_assessment.prepare([case], session().question_work_inventory())[0]
        assessed = {**case, "questionAssessment": {"workKey": known["questionWorkKey"], "status": "partial",
                    "at": NOW.isoformat(), "evidenceIds": ["report"]}}
        for memory, admitted in ((assessed, False), (case, False), (case, True)):
            with self.subTest(unchanged=memory is assessed, admitted=admitted):
                service, ledger, author = test_ai_control.AIControlTests().runner(
                    evidence=reader.capture_session, read_planner=Mock(), brain_memory=lambda *args: [memory])
                service.settings["aiObservationLanePolicy"] = execution_lanes.VERSION
                ledger.last_processing_outcome.return_value = {}
                ledger.defer_execution.return_value = True
                author.side_effect = AIExecutionDeferred("2099-01-01T00:00:00Z", "quota")
                scope = {"version": scoped_retrieval.SCOPE_VERSION, "mode": "question-assessment",
                         "assessmentOnly": admitted, "questions": [
                            {"caseId": case["caseId"], "status": "waiting", "selectedFactIds": ["report"]}]}

                def retrieved(session, packet, history, research, *args, **kwargs):
                    return ({**packet, "analysisPurpose": "original-question",
                             "researchScope": scope, "retrieval": {"status": "ready"}}, history, research, [])

                with patch("digital_twin.modules.ai_orchestration.application.control.retrieve_working_evidence",
                           side_effect=retrieved) as retrieval, patch(
                           "digital_twin.modules.ai_orchestration.application.control.freeze_execution_input",
                           return_value={"stage": "author"}) as freeze_input:
                    result = service.run_once()
                if admitted:
                    self.assertEqual("recovery-wait", result["status"])
                    author.assert_called_once()
                    selected = freeze_input.call_args.args[0]
                    self.assertEqual(scope, selected["researchScope"])
                    with self.assertRaisesRegex(PlanValidationError, "partial-research-notification"):
                        validate_plan({"caseReviews": [{"caseId": case["caseId"], "action": "wait"}],
                                       "notification": {"send": True}}, selected)
                else:
                    self.assertEqual("unchanged-wait", result["status"], result)
                    self.assertEqual(0 if memory is assessed else 1, retrieval.call_count)
                    author.assert_not_called()
                    self.assertEqual(["observe"], [job["capability"] for job in ledger.complete.call_args.args[2]])

    def test_newer_known_evidence_requires_refresh_but_an_old_event_does_not(self):
        store = Mock()
        artifact = freeze(session())
        store.read.return_value = (artifact, {"status": "ready"})
        reader = CheckpointEvidenceReader(store, lambda: BINDING, lambda: NOW + timedelta(seconds=30))
        request = {**SUBJECT, "evidenceWake": {"sourceSnapshotId": "new-snapshot", "occurredAt": (NOW + timedelta(seconds=1)).isoformat()}}
        with self.assertRaises(CheckpointNotReady) as raised:
            reader.capture_session(request)
        self.assertEqual(["newer-verified-evidence-pending"], raised.exception.conditions)
        self.assertTrue(store.request.call_args.kwargs["force"])
        request["evidenceWake"]["occurredAt"] = (NOW - timedelta(seconds=1)).isoformat()
        self.assertEqual("snapshot-1", reader.capture_session(request).packet()["sourceSnapshotId"])
        # A commit during a native READ snapshot must not be hidden by its later
        # completion clock. Its exact source identity still has to be observed.
        artifact["captureStartedAt"] = (NOW - timedelta(seconds=30)).isoformat()
        with self.assertRaises(CheckpointNotReady):
            reader.capture_session(request)

    def test_wait_diagnostic_names_evidence_preparation_separately_from_model_state(self):
        from digital_twin.modules.ai_orchestration.domain.question_progress import task_wait
        row = {"status": "pending", "lastError": "evidence-contract:observation-checkpoint-not-ready",
            "result": {"processingOutcome": {"producer": {"status": "pending", "lastError": "TypeDBDriverException"}}}}
        value = task_wait(row, {}, NOW)
        self.assertEqual("verified-evidence", value["scope"])
        self.assertEqual("TypeDBDriverException", value["producer"]["lastError"])
        self.assertEqual({}, value["modelWait"])
        value = task_wait(row, {"lastFailureCategory": "quota", "blockedUntil": "2026-11-02T00:00:00Z"}, NOW)
        self.assertEqual("verified-evidence", value["scope"])
        self.assertTrue(value["modelWait"])

    def test_copy_preserves_omitted_sources_and_recomputes_quote_age(self):
        original = session()
        artifact = freeze(original)
        restored = reopen(artifact, {**SUBJECT, "capability": "market-observe"}, BINDING, NOW + timedelta(minutes=3))
        self.assertEqual(original.checkpoint_inventory(), restored.checkpoint_inventory())
        self.assertEqual(original.packet()["facts"], restored.packet()["facts"])
        self.assertEqual("stale", restored.packet()["quoteAssessment"]["quotes"][0]["status"])
        self.assertEqual(180, restored.packet()["evidenceCheckpoint"]["ageSeconds"])
        self.assertEqual(original.packet()["capturedAt"], artifact["packet"]["capturedAt"])
        self.assertNotEqual(evidence_change_identity(original.packet(), []), evidence_change_identity(restored.packet(), []))
        self.assertEqual(original.read("company", fact_id="report"), restored.read("company", fact_id="report"))
        self.assertEqual("report", restored.report_index()[0]["factId"])

    def test_cache_cannot_cross_subject_world_deployment_or_future_clock(self):
        artifact = freeze(session())
        for request, binding in (({**SUBJECT, "accountId": "other"}, BINDING),
                ({**SUBJECT, "worldId": "portfolio:other"}, BINDING),
                (SUBJECT, {**BINDING, "controlVersion": 2}),
                ({**SUBJECT, "marketWorldId": "market:other"}, BINDING)):
            with self.subTest(request=request), self.assertRaises(EvidenceContractError):
                reopen(artifact, request, binding, NOW)
        with self.assertRaises(CheckpointNotReady):
            reopen(artifact, SUBJECT, BINDING, NOW - timedelta(seconds=1))

    def test_document_research_can_continue_when_market_copy_is_too_old(self):
        artifact = freeze(session())
        with self.assertRaises(CheckpointNotReady):
            reopen(artifact, {**SUBJECT, "capability": "market-observe"}, BINDING, NOW + timedelta(hours=2))
        reopened = reopen(artifact, {**SUBJECT, "capability": "observe"}, BINDING, NOW + timedelta(hours=2))
        self.assertEqual("stale", reopened.packet()["quoteAssessment"]["quotes"][0]["status"])
        with self.assertRaises(CheckpointNotReady):
            reopen(artifact, SUBJECT, BINDING, NOW + timedelta(days=2))

    def test_missing_inventory_and_modified_selected_fact_are_rejected(self):
        artifact = freeze(session())
        artifact["inventory"] = artifact["inventory"][:1]
        with self.assertRaises(EvidenceContractError):
            reopen(artifact, SUBJECT, BINDING, NOW)
        artifact = freeze(session())
        artifact["packet"]["facts"][0]["currentPrice"] = 999
        with self.assertRaises(EvidenceContractError):
            reopen(artifact, SUBJECT, BINDING, NOW)

    def test_reader_does_not_touch_graph_and_wait_does_not_call_ai(self):
        store = Mock()
        store.read.return_value = (freeze(session()), {"status": "pending", "lastError": "TypeDBDriverException"})
        reader = CheckpointEvidenceReader(store, lambda: BINDING, lambda: NOW)
        self.assertEqual("snapshot-1", reader.capture_session(SUBJECT).packet()["sourceSnapshotId"])
        store.read.return_value = (None, {"status": "pending"})
        service, ledger, model = test_ai_control.AIControlTests().runner(evidence=reader.capture_session)
        ledger.defer_evidence.return_value = True
        self.assertEqual("awaiting-evidence", service.run_once()["status"])
        model.assert_not_called()
        ledger.fail.assert_not_called()
        ledger.complete.assert_not_called()

    def test_cached_graph_evidence_reaches_authored_judgment_during_refresh_failure(self):
        store = Mock()
        store.read.return_value = (freeze(session()), {"status": "pending", "lastError": "evidence-read:snapshot:TimeoutError"})
        reader = CheckpointEvidenceReader(store, lambda: BINDING, lambda: NOW)
        service, ledger, model = test_ai_control.AIControlTests().runner(evidence=reader.capture_session)
        self.assertEqual("completed", service.run_once()["status"])
        result = ledger.complete.call_args.args[1]
        self.assertEqual("verified-graph-copy", result["input"]["evidenceCheckpoint"]["mode"])
        self.assertEqual("snapshot-1", result["input"]["sourceSnapshotId"])
        self.assertTrue(model.called)

    def test_producer_failure_keeps_copy_and_rejects_stale_route_without_capture(self):
        store, reader = Mock(), Mock()
        job = {"scopeId": scope(SUBJECT, BINDING), "request": SUBJECT, "binding": BINDING, "leaseToken": "one"}
        store.claim.return_value = job
        reader.capture_session.side_effect = EvidenceReadError("snapshot", TimeoutError("private data"))
        service = ObservationCheckpointService(store, reader, lambda: BINDING, lambda: [SUBJECT], clock=lambda: NOW)
        self.assertEqual("deferred", service.run_once()["status"])
        store.complete.assert_not_called()
        self.assertNotIn("private", repr(store.fail.call_args))
        from pymysql.err import OperationalError
        from digital_twin.infrastructure.mysql_operational_connection import mysql_failure_diagnostic
        service.failure_diagnostic = mysql_failure_diagnostic
        error = OperationalError(2013, 'private SQL')
        error.orbit_mysql_statement = 'SELECT observation_evidence_checkpoints'
        error.orbit_mysql_elapsed_ms = 30000
        reader.capture_session.side_effect = error
        result = service.run_once()
        self.assertEqual('mysql-connection-lost', result['reason'])
        self.assertEqual(2013, result['failure']['mysql']['code'])
        self.assertNotIn('private', repr(result))
        store.complete.assert_not_called()
        service.binding_reader = lambda: {**BINDING, "controlVersion": 2}
        reader.reset_mock()
        self.assertEqual("retired", service.run_once()["status"])
        reader.capture_session.assert_not_called()

    def test_producer_never_accepts_incomplete_capture_or_calls_model(self):
        store, reader = Mock(), Mock()
        store.claim.return_value = {"scopeId": scope(SUBJECT, BINDING), "request": SUBJECT, "binding": BINDING}
        reader.capture_session.return_value = session()
        store.complete.return_value = True
        result = ObservationCheckpointService(store, reader, lambda: BINDING, lambda: [SUBJECT], clock=lambda: NOW).run_once()
        self.assertEqual("prepared", result["status"])
        artifact = store.complete.call_args.args[1]
        store.claim.assert_called_once_with(eligible_scopes=[scope(SUBJECT, BINDING)])
        self.assertEqual(VERSION, artifact["version"])
        self.assertEqual(2, len(artifact["inventory"]))

    def test_checkpoint_event_is_subject_scoped_without_inventing_inference(self):
        from digital_twin.modules.ai_orchestration.domain.evidence_wake import evidence_wake_targets
        payload = {**SUBJECT, "status": "ok", "checkpointVersion": VERSION, "sourceSnapshotId": "s1",
            "materialHash": "h1", "reasoningBinding": BINDING, "authority": "verified-facts-only"}
        self.assertEqual(1, len(evidence_wake_targets(payload, [SUBJECT])))
        self.assertEqual([], evidence_wake_targets({**payload, "authority": "investment-action"}, [SUBJECT]))
        self.assertEqual([], evidence_wake_targets({**payload, "accountId": "other"}, [SUBJECT]))

    def test_evidence_pool_cannot_occupy_model_pool(self):
        import tempfile
        from pathlib import Path
        from digital_twin.infrastructure import background_capacity as capacity
        with tempfile.TemporaryDirectory() as directory:
            occupied = capacity.BackgroundCapacity(Path(directory) / "background-capacity", pressure_reader=lambda: "normal", emit=Mock())
            with occupied.acquire() as admitted:
                self.assertTrue(admitted)
                with patch.dict(os.environ, {"ORBIT_BACKGROUND_ADMISSION": "1", "ORBIT_BACKGROUND_WORKER": "ai-evidence"}), \
                     patch.object(capacity, "_managed_capacity", None), \
                     patch("digital_twin.infrastructure.settings.data_dir", return_value=Path(directory)), \
                     patch.object(capacity, "host_memory_pressure", return_value="normal"):
                    self.assertEqual("prepared", capacity.managed_background_call(lambda: "prepared"))


@unittest.skipUnless(os.environ.get("MYSQL_DATABASE") == "orbit_alpha_test", "isolated MySQL required")
class CheckpointStorageTests(unittest.TestCase):
    def setUp(self):
        from digital_twin.infrastructure.settings import load_local_env
        from mysql_fixtures import mysql_test_settings
        from digital_twin.modules.reasoning.infrastructure.mysql_observation_checkpoints import MySQLObservationCheckpointStore
        from digital_twin.modules.ai_orchestration.infrastructure.mysql_control import MySQLAIControlStore
        load_local_env()
        self.settings = mysql_test_settings()
        self.store = MySQLObservationCheckpointStore(self.settings)
        self.control = MySQLAIControlStore(self.settings)
        self.addCleanup(self.clean)
        self.clean()
        self.key = scope(SUBJECT, BINDING)

    def clean(self):
        from digital_twin.modules.reasoning.domain.observation_checkpoint import READY_EVENT
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM observation_evidence_checkpoints")
            connection.execute("DELETE FROM ai_control_tasks WHERE account_id=%s", (SUBJECT["accountId"],))
            connection.execute("DELETE FROM domain_events WHERE name=%s AND "
                "JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.accountId'))=%s", (READY_EVENT, SUBJECT["accountId"]))

    def prepare(self):
        now = datetime.now(timezone.utc)
        self.store.request(self.key, SUBJECT, BINDING, now)
        job = self.store.claim()
        self.assertIsNotNone(job)
        artifact = freeze(session())
        artifact["packet"]["capturedAt"] = now.isoformat().replace("+00:00", "Z")
        self.assertTrue(self.store.complete(job, artifact))
        return job, artifact

    def test_current_checkpoint_scope_cannot_wait_behind_retired_deployment_leases(self):
        now = datetime.now(timezone.utc)
        retired_binding = {**BINDING, 'controlVersion': 0}
        old_key = scope(SUBJECT, retired_binding)
        self.store.request(old_key, SUBJECT, retired_binding, now - timedelta(hours=1))
        old_job = self.store.claim(eligible_scopes=[old_key])
        self.assertIsNotNone(old_job)
        self.store.request(self.key, SUBJECT, BINDING, now)
        self.assertIsNone(self.store.claim(eligible_scopes=[]))
        with self.store.transaction() as connection:
            connection.execute("UPDATE observation_evidence_checkpoints SET available_at='2000',lease_until='2000' WHERE scope_id=%s", (old_key,))
        current = self.store.claim(eligible_scopes=[self.key])
        self.assertEqual(self.key, current['scopeId'])
        self.assertEqual(BINDING, current['binding'])
        self.assertIsNone(self.store.claim(eligible_scopes=[self.key]))
        with self.store.connect() as connection:
            old = connection.execute('SELECT lease_token,status FROM observation_evidence_checkpoints WHERE scope_id=%s', (old_key,)).fetchone()
        self.assertEqual(old_job['leaseToken'], old['lease_token'])
        self.assertEqual('processing', old['status'])
        # Recovery still reaches an expired lease in the exact active scope.
        with self.store.transaction() as connection:
            connection.execute("UPDATE observation_evidence_checkpoints SET available_at='2000',lease_until='2000' WHERE scope_id=%s", (self.key,))
        recovered = self.store.claim(eligible_scopes=[self.key])
        self.assertEqual(self.key, recovered['scopeId'])
        self.assertNotEqual(current['leaseToken'], recovered['leaseToken'])
        # No active scopes still permits bounded retention, never a live lease.
        with self.store.transaction() as connection:
            connection.execute("UPDATE observation_evidence_checkpoints SET updated_at=%s,lease_until='2099' WHERE scope_id=%s",
                ((now - timedelta(days=8)).isoformat().replace('+00:00', 'Z'), old_key))
        self.assertIsNone(self.store.claim(eligible_scopes=[]))
        with self.store.connect() as connection:
            self.assertIsNotNone(connection.execute('SELECT scope_id FROM observation_evidence_checkpoints WHERE scope_id=%s', (old_key,)).fetchone())
        with self.store.transaction() as connection:
            connection.execute("UPDATE observation_evidence_checkpoints SET lease_until='2000' WHERE scope_id=%s", (old_key,))
        self.assertIsNone(self.store.claim(eligible_scopes=[]))
        with self.store.connect() as connection:
            self.assertIsNone(connection.execute('SELECT scope_id FROM observation_evidence_checkpoints WHERE scope_id=%s', (old_key,)).fetchone())
        # Server-side cancellation must leave the socket usable and the exact
        # active producer lease intact, rather than becoming an empty inventory.
        from pymysql.err import OperationalError
        with self.store.connect() as connection:
            deadline = connection.execute('SELECT @@session.max_execution_time AS milliseconds').fetchone()['milliseconds']
            self.assertGreater(deadline, 0)
            try:
                connection.execute('SET SESSION max_execution_time=10')
                # Use iterator work: a short SLEEP can finish before the native
                # timer granularity on macOS and does not prove cancellation.
                query = ('WITH d AS (' + ' UNION ALL '.join('SELECT ' + str(n) + ' AS n' for n in range(10))
                    + ') SELECT SUM(a.n+b.n+c.n+d.n+e.n+f.n) FROM d a '
                    'JOIN d b ON TRUE JOIN d c ON TRUE JOIN d d ON TRUE JOIN d e ON TRUE JOIN d f ON TRUE')
                with self.assertRaises(OperationalError) as raised:
                    connection.execute(query)
                self.assertEqual(3024, raised.exception.args[0])
                connection.execute('SET SESSION max_execution_time=%s', (deadline,))
                row = connection.execute('SELECT lease_token FROM observation_evidence_checkpoints WHERE scope_id=%s', (self.key,)).fetchone()
                self.assertEqual(recovered['leaseToken'], row['lease_token'])
            finally:
                connection.execute('SET SESSION max_execution_time=%s', (deadline,))

    def test_integrity_and_failed_refresh_preserve_original_artifact(self):
        job, artifact = self.prepare()
        with self.store.transaction() as connection:
            connection.execute("UPDATE observation_evidence_checkpoints SET status='pending',available_at='2000' WHERE scope_id=%s", (self.key,))
        second = self.store.claim()
        self.assertIsNone(self.store.claim())
        self.assertTrue(self.store.fail(second, "evidence-read:snapshot:TimeoutError"))
        self.assertFalse(self.store.complete(job, artifact))
        read, state = self.store.read(self.key)
        self.assertEqual(artifact, read)
        self.assertEqual("pending", state["status"])
        self.store.request(self.key, SUBJECT, BINDING, datetime.now(timezone.utc))
        self.assertIsNone(self.store.claim())
        with self.store.transaction() as connection:
            connection.execute("UPDATE observation_evidence_checkpoints SET artifact_hash='wrong' WHERE scope_id=%s", (self.key,))
        with self.assertRaises(EvidenceContractError):
            self.store.read(self.key)

    def test_publication_failure_rolls_back_copy_and_lease_loss_cannot_publish(self):
        self.store.request(self.key, SUBJECT, BINDING, datetime.now(timezone.utc))
        job = self.store.claim()
        self.store.publisher = Mock(side_effect=RuntimeError("transaction failed"))
        with self.assertRaises(RuntimeError):
            self.store.complete(job, freeze(session()))
        self.assertIsNone(self.store.read(self.key)[0])
        self.store.publisher = Mock()
        with self.store.transaction() as connection:
            connection.execute("UPDATE observation_evidence_checkpoints SET lease_token='another' WHERE scope_id=%s", (self.key,))
        self.assertFalse(self.store.complete(job, freeze(session())))
        self.store.publisher.assert_not_called()

    def test_resume_only_matching_checkpoint_wait_without_resetting_other_backoffs(self):
        from digital_twin.modules.ai_orchestration.infrastructure.mysql_evidence_wake import wake_checkpoint_waiters
        with self.control.transaction() as connection:
            for key, error in (("checkpoint", "evidence-contract:observation-checkpoint-not-ready"), ("budget", "ai-call-budget-exhausted")):
                self.control.insert(connection, {**SUBJECT, "taskId": key, "capability": "observe", "availableAt": "2099"})
                connection.execute("UPDATE ai_control_tasks SET last_error=%s WHERE task_id=%s", (error, key))
            self.assertEqual(1, wake_checkpoint_waiters(connection, PACKET))
            rows = connection.execute("SELECT task_id,available_at FROM ai_control_tasks WHERE account_id=%s", (SUBJECT["accountId"],)).fetchall()
        dates = {r["task_id"]: r["available_at"] for r in rows}
        self.assertNotEqual("2099", dates["checkpoint"])
        self.assertEqual("2099", dates["budget"])

    def test_committed_copy_wakes_ai_once_without_a_matched_rule(self):
        from digital_twin.infrastructure.transactions.observation_checkpoint_publication import publish_checkpoint
        from digital_twin.infrastructure.transactions.ai_observation_wake import AIObservationEvidenceWake
        from digital_twin.modules.reasoning.domain.observation_checkpoint import READY_EVENT
        waker = AIObservationEvidenceWake(self.settings)
        with self.control.transaction() as connection:
            connection.execute("DELETE FROM domain_events WHERE name=%s", (READY_EVENT,))
            connection.execute("DELETE FROM ai_control_evidence_wakes")
            self.control.insert(connection, {**SUBJECT, "taskId": "ready-wake", "capability": "observe", "availableAt": "2099"})
        self.store.publisher = publish_checkpoint
        with patch("digital_twin.infrastructure.transactions.observation_checkpoint_publication.active_observation_binding", return_value=BINDING):
            self.prepare()
            self.assertEqual(1, waker.run_once([SUBJECT])["tasksWoken"])
            with self.store.transaction() as connection:
                connection.execute("UPDATE observation_evidence_checkpoints SET status='pending',available_at='2000' WHERE scope_id=%s", (self.key,))
            job = self.store.claim()
            self.assertTrue(self.store.complete(job, freeze(session())))
        with self.store.connect() as connection:
            count = connection.execute("SELECT COUNT(*) AS count FROM domain_events WHERE name=%s", (READY_EVENT,)).fetchone()["count"]
            task = connection.execute("SELECT available_at FROM ai_control_tasks WHERE task_id='ready-wake'").fetchone()
        self.assertEqual(1, count)
        self.assertNotEqual("2099", task["available_at"])
        self.assertEqual(0, waker.run_once([SUBJECT])["tasksWoken"])

    def test_compiled_route_prepares_verified_collector_facts_without_a_rule_run(self):
        from digital_twin.infrastructure.composition.ai_orchestration import deployment_observation_reader
        from digital_twin.modules.reasoning.domain.reasoning_source_snapshot import build_reasoning_source_snapshot
        from digital_twin.modules.reasoning.domain.rule_execution_proof import COMPILED_BACKEND
        from digital_twin.modules.reasoning.infrastructure.transaction_writes import insert_verified_source_snapshot
        from test_reasoning_snapshot_replay import monitor_state

        state = monitor_state()
        state["accountId"] = "checkpoint-source-test"
        subject = {"accountId": state["accountId"], "worldId": "portfolio:local:checkpoint-source-test",
                   "symbol": "AAPL", "name": "Apple"}
        other = {**state["positions"]["AAPL"], "symbol": "OTHER", "name": "Other"}
        state["positions"]["OTHER"] = other
        source = build_reasoning_source_snapshot(state["accountId"], state)
        binding = {**BINDING, "ruleExecutionBackend": COMPILED_BACKEND, "compiledProgramFingerprint": "fixture"}
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM verified_reasoning_source_snapshots WHERE snapshot_id=%s", (source["snapshotId"],))
            insert_verified_source_snapshot(connection, source, state["generatedAt"])

        def delete_source():
            with self.store.transaction() as connection:
                connection.execute("DELETE FROM verified_reasoning_source_snapshots WHERE snapshot_id=%s", (source["snapshotId"],))

        self.addCleanup(delete_source)
        reader = deployment_observation_reader(self.settings, self.store.connect, lambda: binding)
        with patch("digital_twin.infrastructure.typedb_ontology.typedb_repository_from_settings") as native:
            service = ObservationCheckpointService(self.store, reader, lambda: binding, lambda: [subject])
            self.assertEqual("prepared", service.run_once()["status"])
            native.assert_not_called()
        artifact, _ = self.store.read(scope(subject, binding))
        packet = artifact["packet"]
        self.assertEqual(source["snapshotId"], packet["sourceSnapshotId"])
        self.assertEqual(binding, packet["reasoningBinding"])
        self.assertEqual(0, artifact["preparationMetrics"]["modelCalls"])
        quote = next(fact for fact in packet["facts"] if fact["kind"] == "stock")
        self.assertEqual(state["generatedAt"], quote["asOf"])
        self.assertEqual(100.0, quote["currentPrice"])
        self.assertTrue(all(fact.get("symbol") != "OTHER" for fact in artifact["inventory"]))
        with self.assertRaisesRegex(EvidenceContractError, "world mismatch"):
            reader.capture_session({**subject, "worldId": "portfolio:other:checkpoint-source-test"})
        with self.store.transaction() as connection:
            connection.execute("UPDATE verified_reasoning_source_snapshots SET fingerprint='tampered' "
                "WHERE snapshot_id=%s", (source["snapshotId"],))
        with self.assertRaisesRegex(EvidenceContractError, "proof mismatch"):
            reader.capture_session(subject)


if __name__ == "__main__":
    unittest.main()
