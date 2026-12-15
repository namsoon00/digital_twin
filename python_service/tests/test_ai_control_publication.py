"""Cutover, grounded publication and receipt-backed delivery regressions."""
from datetime import datetime, timedelta, timezone
from copy import deepcopy
from itertools import permutations
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from digital_twin.modules.ai_orchestration.domain.planning import identity, stamp, validate_plan
from digital_twin.modules.ai_orchestration.domain.publication import publication_block, repeat_block, quote_from, QUOTE_SELECTION_VERSION
from digital_twin.modules.ai_orchestration.domain.observation_diagnostic import observation_diagnostic
from digital_twin.modules.ai_orchestration.domain.insight_quality import local_quality
from digital_twin.infrastructure.transactions.ai_control_publication import AIControlPublication, validate_narrative
from digital_twin.modules.notifications.domain.notifications import NotificationJob
from digital_twin.modules.notifications.domain.delivery_suppression import NotificationDeliverySuppressed
from digital_twin.modules.notifications.application.notification.rendering import NotificationRenderingService
from digital_twin.modules.notifications.application.notification.dispatch import NotificationDispatchService
from digital_twin.modules.notifications.application.ai_observation_diagnostic import render_ai_observation_diagnostic
from digital_twin.modules.notifications.domain.message_types import AI_OBSERVATION_DIAGNOSTIC
from test_ai_control import SUBJECT, PLAN


from ai_insight_fixtures import observation, persist_review


class CentralPublicationPolicyTests(unittest.TestCase):
    def test_subject_quote_is_shared_by_admission_rendering_diagnostics_and_receipts(self):
        from digital_twin.modules.notifications.application.ai_observation_message import render_ai_observation
        from digital_twin.modules.notifications.domain.observation_price_basis import price_basis_for_result
        result = observation()
        stock = result["input"]["facts"][0]
        stock["maxAgeMinutes"] = 15
        valuation = {**stock, "id": "valuation", "kind": "relative-valuation", "currentPrice": 999}
        proxy = {**stock, "id": "proxy", "kind": "market-proxy-observation", "currentPrice": 777}
        foreign = {**stock, "id": "other-stock", "symbol": "OTHER", "currentPrice": 555}
        result["quoteSelectionVersion"] = QUOTE_SELECTION_VERSION
        for facts in permutations([valuation, proxy, foreign, stock]):
            with self.subTest(order=[row["id"] for row in facts]):
                result["input"]["facts"] = list(facts)
                before = deepcopy(result)
                self.assertEqual(stock, quote_from(result["input"]))
                self.assertEqual("", publication_block(result))
                body = render_ai_observation(result)
                self.assertIn("현재가: 100원", body)
                for price in (999, 777, 555):
                    self.assertNotIn("현재가: " + str(price) + "원", body)
                self.assertEqual(stock["id"], price_basis_for_result(result, result["observedAt"])["evidenceId"])
                self.assertEqual(100, observation_diagnostic(result, "task", "검토 대기")["quote"]["currentPrice"])
                self.assertEqual(before, result)
        # Existing queued/partial deliveries keep their original body contract.
        result["input"]["facts"] = [valuation, stock]
        del result["quoteSelectionVersion"]
        self.assertIn("현재가: 999원", render_ai_observation(result))
        self.assertEqual(999, observation_diagnostic(result, "task", "검토 대기")["quote"]["currentPrice"])
        # Newly published drafts persist the version before the outbox is built.
        publication = AIControlPublication({}, Mock(), Mock(), lambda: [])
        publication.review_block = Mock(return_value="")
        with patch("digital_twin.infrastructure.transactions.ai_control_publication.quality_block", return_value=""):
            self.assertEqual("queued", publication.publish(Mock(), {**SUBJECT, "taskId": "task"}, result)["status"])
        job = publication.notifications.enqueue_with_connection.call_args.args[1]
        self.assertEqual(QUOTE_SELECTION_VERSION, job.context["aiControlObservation"]["quoteSelectionVersion"])
        self.assertIn("100원", job.text)
        self.assertNotIn("999원", job.text)

    def test_quote_selection_never_waives_missing_citation_price_or_time_checks(self):
        for mutation in ("uncited", "missing", "foreign", "missing-symbol", "stale", "old", "future",
                         "bad-clock", None, True, 0, -1, float("nan"), float("inf"), "invalid"):
            with self.subTest(mutation=mutation):
                result = observation()
                stock = result["input"]["facts"][0]
                decoy = {**stock, "id": "valuation", "kind": "relative-valuation"}
                result["input"]["facts"] = [decoy, stock]
                result["evidenceIds"].append("valuation")
                if mutation == "uncited":
                    result["evidenceIds"].remove(stock["id"])
                elif mutation == "missing":
                    result["input"]["facts"] = [decoy]
                elif mutation == "foreign":
                    stock["symbol"] = "OTHER"
                elif mutation == "missing-symbol":
                    del result["input"]["symbol"]
                elif mutation == "stale":
                    stock["freshnessStatus"] = "stale"
                elif mutation in ("old", "future"):
                    stock["sourceAsOf"] = (datetime.now(timezone.utc) + timedelta(days=-2 if mutation == "old" else 2)).isoformat()
                elif mutation == "bad-clock":
                    stock["sourceAsOf"] = "invalid"
                else:
                    stock["currentPrice"] = mutation
                self.assertTrue(publication_block(result))

    def test_silence_stays_internal_but_rejected_send_drafts_are_diagnostic(self):
        result = observation()
        self.assertEqual("", publication_block(result))
        self.assertEqual("", validate_narrative(result))
        for key, value in (("summary", "내일은 900원에 도달합니다."), ("hypothesis", "지금 매수하세요.")):
            self.assertTrue(validate_narrative({**result, key: value}))
        compared = {**result, "comparison": "지난 관찰의 102원보다 낮아졌습니다.",
                    "comparisonFacts": [{"id": "past-quote", "currentPrice": 102, "sourceAsOf": "2026-09-01T00:00:00Z"}]}
        self.assertTrue(validate_narrative(compared))
        result["notification"]["send"] = False
        self.assertTrue(publication_block(result))
        self.assertEqual({}, observation_diagnostic(result, "task", publication_block(result)))
        result["notification"]["send"] = True
        result["input"]["facts"][0]["sourceAsOf"] = "2000-01-01T00:00:00Z"
        self.assertTrue(publication_block(result))
        result["summary"] = '내일은 900원입니다. <b>확정</b>'
        result["quality"] = local_quality(result)
        diagnostic = observation_diagnostic(result, "task", publication_block(result))
        self.assertEqual(result["summary"], diagnostic["draft"]["summary"])
        rendered = render_ai_observation_diagnostic(diagnostic, debug_number="N-TEST")
        self.assertIn("검증 미통과 초안", rendered)
        self.assertIn("현재가: 100원", rendered)
        self.assertIn("900원입니다. &lt;b&gt;확정&lt;/b&gt;", rendered)
        self.assertIn("01/01 09:00 KST", rendered)
        self.assertIn("오차단", rendered)
        self.assertEqual({}, observation_diagnostic(result, "task", ""))
        for malformed_review in ("invalid JSON contract", {"sections": ["invalid section"]}):
            result["quality"]["review"] = malformed_review
            self.assertIn("900원", render_ai_observation_diagnostic(observation_diagnostic(result, "task", "검토 응답 형식 오류")))
        from digital_twin.modules.accounts.contracts import AccountConfig
        account = AccountConfig("test", "test", "toss", "", "", "", "", [])
        night = datetime(2026, 10, 1, 14, tzinfo=timezone.utc)
        self.assertTrue(account.quiet_hours_active(night, "aiObservation"))
        self.assertFalse(account.quiet_hours_active(night, AI_OBSERVATION_DIAGNOSTIC))

    def test_repeat_policy_uses_successful_subject_receipts_and_exact_boundaries(self):
        result = observation()
        now = datetime.now(timezone.utc)
        receipt = {"accountId": SUBJECT["accountId"], "symbol": "TEST", "inputFingerprint": "different",
                   "deliveredAt": (now - timedelta(minutes=179)).isoformat()}
        self.assertTrue(repeat_block(result, [receipt], SUBJECT["accountId"], "TEST", now))
        receipt["deliveredAt"] = (now - timedelta(minutes=180)).isoformat()
        self.assertFalse(repeat_block(result, [receipt], SUBJECT["accountId"], "TEST", now))
        receipt["inputFingerprint"] = result["inputFingerprint"]
        self.assertTrue(repeat_block(result, [receipt], SUBJECT["accountId"], "TEST", now))
        self.assertFalse(repeat_block(result, [receipt], "other-account", "TEST", now))
        today = [{**receipt, "inputFingerprint": str(i), "deliveredAt": now.replace(hour=0, minute=0, second=0).isoformat()} for i in range(8)]
        self.assertTrue(repeat_block(result, today, SUBJECT["accountId"], "OTHER", now))
        latest = {**receipt, "inputFingerprint": "last", "insightFingerprint": "opposite-state",
                  "deliveredAt": (now - timedelta(days=1)).isoformat()}
        older = {**latest, "inputFingerprint": "older", "insightFingerprint": result["quality"]["insightFingerprint"],
                 "deliveredAt": (now - timedelta(days=2)).isoformat()}
        # A return to an older state after a different delivered explanation is
        # eligible for review; only a repeat of the latest meaning is silent.
        self.assertFalse(repeat_block(result, [older, latest], SUBJECT["accountId"], "TEST", now))
        self.assertTrue(repeat_block(result, [older], SUBJECT["accountId"], "TEST", now))

    def test_legacy_manual_analysis_and_replayed_delivery_are_blocked(self):
        from digital_twin.modules.decisions.application.ai_inference_queue_service import NotificationAIRequestEnqueuer, AIInferenceQueueRunner
        settings = {"investmentNotificationRoute": "ai-control"}
        queue, prepare, reviewer = Mock(), Mock(), Mock()
        enqueuer = NotificationAIRequestEnqueuer(queue, prepare, settings)
        old = NotificationJob.create("old text", message_type="investmentInsight", context={"notificationReplayPreserveOriginal": True})
        self.assertEqual("retired", enqueuer.enqueue(old)["status"])
        self.assertEqual("retired", enqueuer.enqueue_subject_decision(old)["status"])
        prepare.assert_not_called()
        queue.enqueue.assert_not_called()
        runner = AIInferenceQueueRunner(queue, reviewer, settings=settings)
        self.assertEqual(0, runner.run_once())
        queue.claim.assert_not_called()
        publication = AIControlPublication(settings, Mock(), Mock(), lambda: [])
        with self.assertRaises(NotificationDeliverySuppressed), publication.delivery_guard(old, "old text"):
            self.fail("must not reach transport")
        with publication.delivery_guard(NotificationJob.create("handoff", message_type="workHandoff"), "handoff"):
            pass


@unittest.skipUnless(os.environ.get("MYSQL_DATABASE") == "orbit_alpha_test", "isolated MySQL required")
class CentralPublicationStorageTests(unittest.TestCase):
    def setUp(self):
        from digital_twin.infrastructure.settings import runtime_settings
        from digital_twin.modules.ai_orchestration.infrastructure.mysql_control import MySQLAIControlStore
        from digital_twin.modules.notifications.infrastructure.mysql_notification_jobs import MySQLNotificationJobStore
        self.settings = {**runtime_settings(), "aiControlDailyTaskBudget": 100, "aiControlEnabled": "true"}
        self.control, self.queue = MySQLAIControlStore(self.settings), MySQLNotificationJobStore(self.settings)
        self.publication = AIControlPublication(self.settings, self.control, self.queue, lambda: [SUBJECT])
        self.control.outbox_writer = self.publication.publish
        self.clean()

    def clean(self):
        with self.control.transaction() as connection:
            connection.execute("DELETE FROM ai_observation_diagnostic_events WHERE root_job_id IN (SELECT root_job_id FROM ai_observation_diagnostic_followups WHERE account_id=%s)", (SUBJECT["accountId"],))
            connection.execute("DELETE FROM ai_observation_diagnostic_followups WHERE account_id=%s", (SUBJECT["accountId"],))
            connection.execute("DELETE FROM notification_delivery_attempts WHERE job_id IN (SELECT job_id FROM notification_jobs WHERE account_id=%s)", (SUBJECT["accountId"],))
            connection.execute("DELETE FROM notification_jobs WHERE account_id=%s", (SUBJECT["accountId"],))
            connection.execute("DELETE FROM ai_control_tasks")
            connection.execute("DELETE FROM ai_control_budget")
            connection.execute("DELETE FROM ai_control_execution_state")
            connection.execute("DELETE FROM ai_control_call_metrics")

    def tearDown(self):
        self.clean()

    def publish(self, result=None, expected="queued"):
        self.control.seed(SUBJECT)
        task = self.control.claim()
        result = result or observation()
        persist_review(self.control, task, result)
        self.assertTrue(self.control.complete(task, result, []))
        self.assertEqual(expected, result["publication"]["status"], result.get("publication"))
        publication = result["publication"] if expected == "queued" else result["publication"]["diagnostic"]
        with self.queue.connect() as connection:
            row = connection.execute("SELECT text,payload_json FROM notification_jobs WHERE job_id=%s", (publication["jobId"],)).fetchone()
        return task, result, self.queue.job_from_row(row)

    def test_successful_send_is_only_baseline_and_cannot_be_replayed(self):
        from execution_lane_checks import check_market_publication
        check_market_publication(self)
        from digital_twin.modules.ai_orchestration.contracts import OBSERVATION_WORDING_VERSION
        draft = observation()
        draft['input']['facts'][0]['maxAgeMinutes'] = 15
        draft['wordingVersion'] = OBSERVATION_WORDING_VERSION
        draft['followUpConditions'][0]['description'] = '중기 약세가 이어진다고 볼 근거가 약해집니다.'
        draft['input']['facts'].insert(0, {**draft['input']['facts'][0],
            'id': 'relative-valuation', 'kind': 'relative-valuation', 'currentPrice': 999})
        from digital_twin.modules.reasoning.domain.observation_evidence import select_evidence
        facts, draft['input']['coverage'] = select_evidence(draft['input']['facts'])
        draft['input']['facts'] = sorted(facts, key=lambda row: row['kind'] == 'stock')
        task, result, job = self.publish(draft)
        self.assertEqual(QUOTE_SELECTION_VERSION, result['quoteSelectionVersion'])
        self.assertEqual({}, self.publication.memory(job.account_id, "TEST"))
        renderer = NotificationRenderingService(context_enricher=Mock(side_effect=AssertionError("must not enrich")))
        message = renderer.render(job)
        header, _, old_body = message.partition("\n\n")
        self.assertEqual("근거 방향: 방향 없음", header)
        self.assertIn("최근 관측 가격: 100원", message)
        self.assertNotIn("999원", message)
        self.assertIn("평가 손익률: -9.09%", message)
        self.assertIn('현재가가 20일 평균 가격 초과로 전환 → 중기 약세가 이어진다고 볼 근거가 약해집니다.', message)
        notifier = Mock(supports_delivery_checkpoints=False)
        notifier.send.return_value = SimpleNamespace(delivered=True, label="test", reason="", metadata={})
        dispatcher = NotificationDispatchService(self.queue, lambda _: notifier, delivery_guard=self.publication.delivery_guard)
        with patch("digital_twin.infrastructure.settings.runtime_settings", return_value=self.settings):
            with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(job, old_body):
                self.fail("a fresh send must include its signal header")
            resumed = deepcopy(job)
            resumed.context["transportDelivery"] = {"message": old_body, "checkpoint": {"messageIds": ["old-1"]}}
            self.assertEqual(old_body, renderer.render(resumed))
            with self.publication.delivery_guard(resumed, old_body):
                pass
            with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(resumed, old_body + "변경"):
                self.fail("legacy checkpoint recovery must still verify the exact body")
            dispatcher.deliver(job, {job.account_id: object()}, message)
            with self.assertRaises(NotificationDeliverySuppressed):
                dispatcher.deliver(job, {job.account_id: object()}, message)
        notifier.send.assert_called_once()

        baseline = self.publication.memory(job.account_id, "TEST")
        self.assertEqual(job.job_id, baseline["jobId"])
        self.assertEqual(100, baseline["facts"][0]["currentPrice"])
        self.assertEqual('quote-1', baseline['renderedPriceBasis']['evidenceId'])
        self.assertEqual('quote-1', baseline['deliveryPriceBasis']['evidenceId'])
        self.assertEqual({}, self.publication.memory("another", "TEST"))
        # Simulate a pre-contract receipt that kept only a compact price tuple.
        # The actual completed task remains the only source of missing fields.
        import json
        with self.queue.transaction() as connection:
            row = connection.execute("SELECT metadata_json FROM notification_delivery_attempts WHERE job_id=%s AND status='delivered'", (job.job_id,)).fetchone()
            metadata = json.loads(row['metadata_json'])
            legacy = metadata['aiControlObservation']; legacy.pop('insightVersion')
            legacy['facts'] = [{key: baseline['facts'][0][key] for key in ('id', 'currentPrice', 'sourceAsOf')}]
            connection.execute("UPDATE notification_delivery_attempts SET metadata_json=%s WHERE job_id=%s AND status='delivered'", (json.dumps(metadata), job.job_id))
        restored = self.publication.memory(job.account_id, 'TEST')
        self.assertEqual('KRW', restored['facts'][0]['currency'])
        self.assertEqual(98, restored['facts'][0]['ma5'])
        self.assertEqual(task['taskId'], restored['evidenceRestoration']['taskId'])
        self.assertNotIn('currency', self.publication.receipts(job.account_id, 'TEST')[0]['facts'][0])
        self.assertEqual([], self.publication.receipts(job.account_id, 'OTHER'))
        # Retention may remove the outbox job; the scoped index is derived from
        # original receipt metadata, including legacy updates, never from jobs.
        with self.queue.connect() as connection:
            indexed = connection.execute("SELECT receipt_message_type,receipt_account_id,receipt_ai_symbol "
                "FROM notification_delivery_attempts WHERE job_id=%s AND status='delivered'", (job.job_id,)).fetchone()
        self.assertEqual(('aiObservation', job.account_id, 'TEST'), tuple(indexed.values()))
        try:
            with self.queue.transaction() as connection:
                connection.execute('DELETE FROM notification_jobs WHERE job_id=%s', (job.job_id,))
            self.assertEqual(job.job_id, self.publication.memory(job.account_id, 'TEST')['jobId'])
            self.assertEqual(1, len(self.publication.receipts(job.account_id)))
        finally:
            self.queue.upsert_job(job)

    def test_economic_chain_is_frozen_archived_and_delivered_once_with_original_source_fields(self):
        from test_investment_meaning import authored_company
        from digital_twin.modules.ai_orchestration.domain.execution_input import freeze_review_input
        from digital_twin.modules.ai_orchestration.domain.insight_quality import accept_review
        from ai_insight_fixtures import review
        with self.control.transaction() as connection:
            self.control.insert(connection, {**SUBJECT, "capability": "market-observe", "taskId": "economic-meaning-market"})
        task = self.control.claim()
        def save(env):
            key = self.control.save_execution_input(task, env)
            call = self.control.begin_call("independent-observation", env["promptHash"], task["taskId"], key)
            self.control.finish_call(call)
            return key
        result, _ = authored_company(save, task_id=task["taskId"])
        verdict = review()
        verdict.update(judgmentChange={"supported": True, "reason": "원천 자료와 현금창출 판단을 대조했습니다."},
            analystAssessment={"supported": True, "substantive": True, "memoryIds": [], "reason": "현재 원문이 기업 판단에 더하는 의미를 확인했습니다."},
            investmentMeaning={"supported": True, "discriminating": True, "expectationsSupported": True,
                "followUpLinked": True, "reason": "경제적 연결과 경쟁 설명 및 실제 후속 과제를 확인했습니다."})
        review_id = save(freeze_review_input(result))
        result["quality"] = accept_review(result, verdict, review_id)
        self.assertEqual("accepted", result["quality"]["status"], result["quality"])
        self.assertTrue(self.control.complete(task, result, []))
        self.assertFalse(self.control.complete(task, result, []))
        self.assertEqual("queued", result["publication"]["status"], result["publication"])
        job = self.queue.get(result["publication"]["jobId"])
        notifier = Mock(supports_delivery_checkpoints=False)
        notifier.send.return_value = SimpleNamespace(delivered=True, label="test", reason="", metadata={})
        dispatcher = NotificationDispatchService(self.queue, lambda _: notifier, delivery_guard=self.publication.delivery_guard)
        with patch("digital_twin.infrastructure.settings.runtime_settings", return_value=self.settings):
            dispatcher.deliver(job, {job.account_id: object()}, job.text)
            with self.assertRaises(NotificationDeliverySuppressed): dispatcher.deliver(job, {job.account_id: object()}, job.text)
        notifier.send.assert_called_once()
        baseline = self.publication.memory(job.account_id, "TEST")
        self.assertEqual(result["investmentMeaning"], baseline["investmentMeaning"])
        report = next(f for f in baseline["facts"] if f["id"] == "report-2026-06-30")
        self.assertEqual(-30, report["reportedValues"]["capitalExpenditure"])
        with self.control.connect() as c:
            import json
            rows = c.execute("SELECT payload_json FROM ai_opinion_records WHERE task_id=%s", (task["taskId"],)).fetchall()
        self.assertTrue(any(json.loads(row["payload_json"]).get("investmentMeaning") == result["investmentMeaning"] for row in rows))
        self.assertEqual({}, self.publication.memory("other-account", "TEST"))

    def test_rejected_sections_survive_mysql_object_order_and_exact_delivery_guard(self):
        self.control.seed(SUBJECT)
        task = self.control.claim()
        result = observation()
        persist_review(self.control, task, result)
        result["quality"].update(status="rejected", errors=["인용된 시세 시각과 수급 시각이 다릅니다."])
        for section in ("summary", "comparison", "notificationReason"):
            result["quality"]["review"]["sections"][section] = {"supported": False, "reason": section + " clock mismatch"}
        self.assertTrue(self.control.complete(task, result, []))
        job_id = result["publication"]["diagnostic"]["jobId"]
        with self.queue.connect() as connection:
            connection.execute("UPDATE notification_jobs SET payload_json=JSON_SET(payload_json,'$.updatedAt',updated_at) WHERE job_id=%s", (job_id,))
            row = connection.execute("SELECT text,payload_json FROM notification_jobs WHERE job_id=%s", (job_id,)).fetchone()
        job = self.queue.job_from_row(row)
        message = NotificationRenderingService().render(job)
        with self.publication.delivery_guard(job, message):
            pass
        with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(job, message + "tampered"):
            self.fail("changed diagnostic body must stay blocked")

    def test_aged_quote_receipt_preserves_capture_and_send_clocks(self):
        from digital_twin.modules.reasoning.contracts import quote_clock_assessment
        result = observation()
        now = datetime.now(timezone.utc)
        result["input"]["capturedAt"] = (now - timedelta(minutes=10)).isoformat()
        result["input"]["facts"][0].update(sourceAsOf=(now - timedelta(minutes=19)).isoformat(), maxAgeMinutes=10)
        result["input"]["quoteAssessment"] = quote_clock_assessment(result["input"]["facts"], result["input"]["capturedAt"])
        task, result, job = self.publish(result)
        message = NotificationRenderingService().render(job)
        self.assertIn("과거 참고 가격: 100원", message)
        self.assertIn("과거 시점 참고 자료", message)
        notifier = Mock(supports_delivery_checkpoints=False)
        notifier.send.return_value = SimpleNamespace(delivered=True, label="test", reason="", metadata={})
        dispatcher = NotificationDispatchService(self.queue, lambda _: notifier, delivery_guard=self.publication.delivery_guard)
        with patch("digital_twin.infrastructure.settings.runtime_settings", return_value=self.settings):
            dispatcher.deliver(job, {job.account_id: object()}, message)
        baseline = self.publication.memory(job.account_id, "TEST")
        self.assertEqual("fresh", baseline["captureQuoteAssessment"]["quotes"][0]["status"])
        self.assertEqual("historical-reference", baseline["deliveryPriceBasis"]["purpose"])
        self.assertFalse(baseline["renderedPriceBasis"]["currentUseAllowed"])
        self.assertEqual("stale", baseline["deliveryQuoteAssessment"]["quotes"][0]["status"])
        self.assertEqual("fresh", baseline["facts"][0]["freshnessStatus"])
        self.assertEqual("fresh", result["input"]["quoteAssessment"]["quotes"][0]["status"])
        notifier.send.assert_called_once()

    def test_notification_worker_delivers_new_type_without_legacy_ai_review(self):
        from digital_twin.modules.notifications.application.notification.workflow import NotificationQueueRunner
        _, result, job = self.publish()
        account = SimpleNamespace(account_id=SUBJECT["accountId"], quiet_hours_active=lambda *_: False)
        notifier = Mock(supports_delivery_checkpoints=False)
        notifier.send.return_value = SimpleNamespace(delivered=True, label="test", reason="", metadata={})
        old_ai = Mock()
        runner = NotificationQueueRunner(self.queue, SimpleNamespace(load_all=lambda: [account]), lambda _: notifier,
            settings=self.settings, include_message_types=["aiObservation"], ai_request_enqueuer=old_ai,
            delivery_guard=self.publication.delivery_guard)
        with patch("digital_twin.infrastructure.settings.runtime_settings", return_value=self.settings):
            self.assertEqual(1, runner.run_once())
        with self.queue.connect() as connection:
            self.assertEqual("done", connection.execute("SELECT status FROM notification_jobs WHERE job_id=%s", (job.job_id,)).fetchone()["status"])
        old_ai.enqueue.assert_not_called()
        notifier.send.assert_called_once()
        baseline = self.publication.memory(job.account_id, "TEST")
        # A separate task produces an unsupported draft. Its operations delivery
        # cannot advance the real customer baseline, limits or follow-up memory.
        with self.control.transaction() as connection:
            self.control.insert(connection, {**SUBJECT, "taskId": "rejected-task", "capability": "observe", "availableAt": stamp()})
        rejected = observation()
        rejected["summary"] = "이 종목은 내일 900원에 도달합니다."
        rejected["repair"] = {"status": "rejected", "initialErrors": ["확인되지 않은 수치"]}
        task, rejected, diagnostic_job = self.publish(rejected, expected="recorded")
        self.assertEqual(AI_OBSERVATION_DIAGNOSTIC, diagnostic_job.message_type)
        account.quiet_hours_active = lambda _now, kind: kind not in {AI_OBSERVATION_DIAGNOSTIC}
        operations = Mock(supports_delivery_checkpoints=False)
        operations.send.return_value = SimpleNamespace(delivered=True, label="test operations", reason="", metadata={})
        operations_factory = Mock(return_value=operations)
        account_factory = Mock(side_effect=AssertionError("unverified draft reached an account transport"))
        renderer = NotificationRenderingService(template_renderer=Mock(side_effect=AssertionError("must preserve failed prose")))
        diagnostic_message = renderer.render(diagnostic_job)
        with self.assertRaises(RuntimeError):
            NotificationDispatchService(self.queue, account_factory).deliver(diagnostic_job, {job.account_id: account}, diagnostic_message)
        with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(diagnostic_job, diagnostic_message + "extra"):
            self.fail("tampered diagnostic")
        runner = NotificationQueueRunner(self.queue, SimpleNamespace(load_all=lambda: [account]), account_factory,
            operations_notifier_factory=operations_factory, settings=self.settings,
            include_message_types=[AI_OBSERVATION_DIAGNOSTIC], ai_request_enqueuer=old_ai,
            delivery_guard=self.publication.delivery_guard)
        self.assertEqual(1, runner.run_once())
        account_factory.assert_not_called()
        operations_factory.assert_called_once_with(None)
        operations.send.assert_called_once()
        self.assertIn(rejected["summary"], operations.send.call_args.args[0])
        self.assertIn("한 차례 수정 후에도", operations.send.call_args.args[0])
        self.assertEqual(baseline, self.publication.memory(job.account_id, "TEST"))
        self.assertEqual(1, len(self.publication.receipts(job.account_id)))
        old_ai.enqueue.assert_not_called()
        with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(diagnostic_job, diagnostic_message):
            self.fail("duplicate diagnostic")
        import json
        with self.queue.connect() as connection:
            receipt = connection.execute("SELECT channel,metadata_json FROM notification_delivery_attempts WHERE job_id=%s AND status='delivered'", (diagnostic_job.job_id,)).fetchone()
        self.assertEqual("operationsTelegram", receipt["channel"])
        metadata = json.loads(receipt["metadata_json"])
        self.assertNotIn("aiControlObservation", metadata)
        self.assertEqual(task["taskId"], metadata["aiObservationDiagnostic"]["taskId"])

    def test_previously_delivered_article_cannot_remove_frozen_counter_evidence(self):
        from ai_insight_fixtures import packet, plan, ref
        from digital_twin.modules.notifications.domain.sent_article_filter import collect_article_identity_keys_from_context
        from digital_twin.modules.reasoning.domain.observation_evidence import select_evidence
        evidence, raw = packet(), plan()
        fact = {"id": "disclosure-limitation", "kind": "research-evidence", "symbol": "TEST",
                "label": "공시 원문 확인 한계", "title": "Quarterly filing",
                "url": "https://example.com/official/filing", "source": "official",
                "sourceTrustState": "trusted", "investmentJudgmentEligible": False,
                "sourceAsOf": evidence["capturedAt"], "evidenceCategory": "research",
                "sourceEntityId": "filing", "sourceWorldId": evidence["worldId"],
                "sourceSnapshotId": evidence["sourceSnapshotId"]}
        evidence["facts"], evidence["coverage"] = select_evidence([*evidence["facts"], fact])
        raw["evidenceIds"].append(fact["id"])
        raw["claimEvidence"]["counterEvidence"].append(ref("investmentJudgmentEligible", fact_id=fact["id"]))
        result = {**validate_plan(raw, evidence), "input": evidence, "observedAt": stamp(),
                  "inputFingerprint": identity(evidence["facts"])}
        news = {"messageType": "newsDigest", "researchEvidence": [fact]}
        keys = collect_article_identity_keys_from_context(news)
        self.assertTrue(keys)
        try:
            with self.queue.transaction() as connection:
                self.queue.record_article_delivery_context_with_connection(connection, SUBJECT["accountId"],
                    "newsDigest", news, source_job_id="prior-digest", delivered_at=stamp(), identity_keys=keys)
            _, result, job = self.publish(result)
            self.assertEqual(result["input"], job.context["aiControlObservation"]["input"])
            message = NotificationRenderingService().render(job)
            notifier = Mock(supports_delivery_checkpoints=False)
            notifier.send.return_value = SimpleNamespace(delivered=True, label="synthetic", reason="", metadata={})
            with patch("digital_twin.infrastructure.settings.runtime_settings", return_value=self.settings):
                NotificationDispatchService(self.queue, lambda _: notifier,
                    delivery_guard=self.publication.delivery_guard).deliver(job, {job.account_id: object()}, message)
            notifier.send.assert_called_once()
            saved = next(row for row in self.publication.memory(job.account_id, "TEST")["facts"] if row["id"] == fact["id"])
            self.assertIs(False, saved["investmentJudgmentEligible"])
            # The receipt guard, rather than deleting a citation, rejects replay.
            with patch("digital_twin.infrastructure.settings.runtime_settings", return_value=self.settings):
                with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(job, message):
                    self.fail("duplicate observation reached transport")
        finally:
            with self.queue.transaction() as connection:
                connection.execute("DELETE FROM notification_article_delivery_ledger WHERE source_job_id=%s AND account_id=%s",
                                   ("prior-digest", SUBJECT["accountId"]))

    def test_tampered_subject_body_or_retired_subject_cannot_reach_transport(self):
        _, result, job = self.publish()
        message = NotificationRenderingService().render(job)
        with patch("digital_twin.infrastructure.settings.runtime_settings", return_value=self.settings):
            with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(job, message + "extra"):
                self.fail("tampered body")
            job.account_id = "another"
            with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(job, message):
                self.fail("wrong account")
            job.account_id = SUBJECT["accountId"]
            self.publication.subjects = lambda: []
            with self.assertRaises(NotificationDeliverySuppressed), self.publication.delivery_guard(job, message):
                self.fail("retired subject")

    def test_outbox_failure_rolls_back_task_and_notification_together(self):
        self.control.seed(SUBJECT)
        task = self.control.claim()
        def failing_writer(connection, task, result):
            self.publication.publish(connection, task, result)
            raise RuntimeError("transaction crash")
        self.control.outbox_writer = failing_writer
        for rejected in (False, True):
            with self.subTest(rejected=rejected), self.assertRaises(RuntimeError):
                result = observation()
                if rejected:
                    result["summary"] = "근거 없는 900원 전망입니다."
                persist_review(self.control, task, result)
                self.control.complete(task, result, [])
            with self.control.connect() as connection:
                self.assertEqual("processing", connection.execute("SELECT status FROM ai_control_tasks WHERE task_id=%s", (task["taskId"],)).fetchone()["status"])
                self.assertEqual(0, connection.execute("SELECT COUNT(*) AS n FROM notification_jobs WHERE account_id=%s", (SUBJECT["accountId"],)).fetchone()["n"])

    def test_completion_needs_only_its_owned_connection_and_preserves_recovery(self):
        import json
        self.control.seed(SUBJECT)
        with self.control.connect() as connection:
            connection.execute("UPDATE ai_control_tasks SET last_error='Empty' WHERE account_id=%s", (SUBJECT["accountId"],))
        task = self.control.claim()
        result = observation()
        persist_review(self.control, task, result)
        # A heartbeat may occupy the other pool slot waiting on this task's
        # lock. Publication must never borrow another connection under it.
        with patch.object(self.control, "connect", side_effect=AssertionError("nested connection")):
            self.assertTrue(self.control.complete(task, result, []))
        with self.control.connect() as connection:
            row = connection.execute("SELECT status,last_error,result_json FROM ai_control_tasks WHERE task_id=%s", (task["taskId"],)).fetchone()
            self.assertEqual("completed", row["status"])
            self.assertEqual("", row["last_error"])
            self.assertEqual("Empty", json.loads(row["result_json"])["recovery"]["previousError"])
            self.assertEqual(1, connection.execute("SELECT COUNT(*) AS n FROM notification_jobs WHERE account_id=%s", (SUBJECT["accountId"],)).fetchone()["n"])

    def test_completion_deadlock_retries_outbox_without_repeating_model_or_mutation(self):
        import pymysql
        self.control.seed(SUBJECT)
        task = self.control.claim()
        result = observation()
        persist_review(self.control, task, result)
        children = [{**SUBJECT, "taskId": "retry-child", "capability": "observe"},
                    {**SUBJECT, "taskId": "removed-child", "capability": "research"}]
        sizes, calls = [], []
        def agenda(connection, job, saved, pending):
            sizes.append(len(pending))
            pending.pop()
            return {"status": "recorded"}
        def writer(connection, job, saved):
            published = self.publication.publish(connection, job, saved)
            calls.append(published)
            if len(calls) == 1:
                raise pymysql.err.OperationalError(1213, "isolated deadlock rehearsal")
            return published
        self.control.agenda_writer, self.control.outbox_writer = agenda, writer
        with patch.object(self.control, "begin_call", side_effect=AssertionError("model repetition")):
            self.assertTrue(self.control.complete(task, result, children))
        self.assertEqual([2, 2], sizes)
        self.assertEqual(1, len(children))
        self.assertEqual(2, len(calls))
        with self.control.connect() as connection:
            self.assertEqual(1, connection.execute("SELECT COUNT(*) AS n FROM notification_jobs WHERE account_id=%s", (SUBJECT["accountId"],)).fetchone()["n"])
            self.assertEqual(1, connection.execute("SELECT COUNT(*) AS n FROM ai_control_tasks WHERE task_id='retry-child'").fetchone()["n"])

    def test_retirement_preserves_history_and_prevents_direct_enqueue_and_claim(self):
        from digital_twin.infrastructure.transactions.ai_publication import MySQLAIInferenceQueueStore
        old = NotificationJob.create("previous", account_id=SUBJECT["accountId"], message_type="investmentInsight")
        with self.queue.transaction() as connection:
            self.queue.upsert_job_with_connection(connection, old)
        self.assertEqual(1, self.publication.retire_legacy_work()["notifications"])
        self.assertEqual(0, self.publication.retire_legacy_work()["notifications"])
        delivered = NotificationJob.create("archived original", account_id=SUBJECT["accountId"], message_type="investmentInsight")
        delivered.status = "done"
        with self.queue.transaction() as connection:
            self.queue.upsert_job_with_connection(connection, delivered)
        self.assertFalse(self.queue.enqueue(delivered))
        with self.queue.connect() as connection:
            self.assertEqual("done", connection.execute("SELECT status FROM notification_jobs WHERE job_id=%s", (delivered.job_id,)).fetchone()["status"])
        next_job = NotificationJob.create("new legacy attempt", account_id=SUBJECT["accountId"], message_type="investmentInsight")
        self.assertFalse(self.queue.enqueue(next_job))
        self.assertEqual("suppressed", next_job.status)
        legacy = MySQLAIInferenceQueueStore(self.settings)
        self.assertEqual([], legacy.claim("manual"))
        self.assertEqual("retired", legacy.enqueue(next_job, None)["status"])
        self.assertFalse(legacy.complete(None, "manual", None, {}))

    def test_independent_typedb_survives_retirement_and_worker_delivers_without_ai(self):
        from datetime import datetime, timezone
        from test_typedb_independent_observation import independent_fixture
        from digital_twin.modules.notifications.application.notification.workflow import NotificationQueueRunner
        from digital_twin.modules.notifications.domain.typedb_publication import independent_typedb_publication
        source_now = datetime.now(timezone.utc)
        result, _, handoff, _ = independent_fixture(queue=self.queue, account_id=SUBJECT["accountId"],
                                                   source_clock=source_now.isoformat())
        self.assertEqual(1, result["typedbPublishedCount"], result)
        self.assertEqual([], handoff.events)
        self.assertEqual(0, self.publication.retire_legacy_work()["notifications"])
        with self.queue.connect() as connection:
            row = connection.execute("SELECT text,payload_json FROM notification_jobs WHERE account_id=%s AND message_type='investmentInsight'", (SUBJECT["accountId"],)).fetchone()
        job = self.queue.job_from_row(row)
        self.assertTrue(independent_typedb_publication(job.context, account_id=job.account_id))
        notifier = Mock(supports_delivery_checkpoints=False)
        notifier.send.return_value = SimpleNamespace(delivered=True, label="test", reason="", metadata={})
        account = SimpleNamespace(account_id=job.account_id, quiet_hours_active=lambda *_: False)
        old_ai = Mock()
        runner = NotificationQueueRunner(self.queue, SimpleNamespace(load_all=lambda: [account]), lambda _: notifier,
            settings=self.settings, include_message_types=["investmentInsight"], ai_request_enqueuer=old_ai,
            delivery_guard=self.publication.delivery_guard,
            now_provider=lambda: datetime.now(timezone.utc))
        self.assertEqual(1, runner.run_once(), runner.last_run_details)
        old_ai.enqueue.assert_not_called()
        notifier.send.assert_called_once()
        with self.queue.connect() as connection:
            self.assertEqual("done", connection.execute("SELECT status FROM notification_jobs WHERE job_id=%s", (job.job_id,)).fetchone()["status"])
            self.assertEqual(1, connection.execute("SELECT COUNT(*) AS n FROM notification_delivery_attempts WHERE job_id=%s AND status='delivered'", (job.job_id,)).fetchone()["n"])
        self.assertEqual([], self.publication.receipts(job.account_id), "TypeDB cannot advance independent AI memory")
