"""Delivery audit regressions: pure policy, fake Telegram and isolated MySQL."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from digital_twin.modules.notifications.application.notification.dispatch import NotificationDispatchService
from digital_twin.modules.notifications.domain.delivery_recovery import notification_failure_retry_at
from digital_twin.modules.notifications.domain.external_signal_alerts import ExternalSignalAlertMixin
from digital_twin.modules.notifications.domain.notifications import NotificationJob
from digital_twin.modules.notifications.domain.notification_rules import (
    apply_similarity_rule, apply_state_cooldown_rule, default_notification_rule,
    evaluate_notification_rule, notification_fingerprint,
)
from digital_twin.modules.notifications.infrastructure.notification.transport import TelegramNotifier, NotificationResult
from digital_twin.infrastructure.web.adapters import notification_configuration
from digital_twin.infrastructure.mysql_retention import (
    _delete_delivered_notification_rows_over_keep_count, _delete_terminal_notification_rows,
)
from stabilization_database import StabilizationDatabaseCase
from test_ai_insight_delivery_boundary import completed_insight_context, MemoryQueue
from digital_twin.modules.notifications.application.notification.workflow import NotificationQueueRunner


def receipt(message_id="1"):
    return NotificationResult(True, "fake", metadata={"messageIds": [message_id],
        "receiptVerified": True, "destinationVerified": True})


class DeliveryReliabilityTests(unittest.TestCase):
    def test_one_bot_circuit_does_not_block_another_bot_or_rotated_credential(self):
        from digital_twin.modules.notifications.infrastructure.notification import transport
        import json
        limited = TelegramNotifier('100:limited-fixture', '456')
        healthy = TelegramNotifier('200:healthy-fixture', '456')
        rotated = TelegramNotifier('100:rotated-fixture', '456')
        too_many = HTTPError('https://example.invalid', 429, 'limited', {'Retry-After': '120'},
                            BytesIO(b'{"error_code":429,"parameters":{"retry_after":120}}'))
        response = Mock()
        response.__enter__ = Mock(return_value=SimpleNamespace(read=lambda: json.dumps(
            {'ok': True, 'result': {'message_id': 1, 'chat': {'id': 456}}}).encode()))
        response.__exit__ = Mock(return_value=False)
        with patch.dict(transport.TELEGRAM_API_GUARD_STATE, {}, clear=True), \
                patch.object(transport, 'runtime_settings', return_value={}), \
                patch.object(transport.urllib.request, 'urlopen', side_effect=[too_many, response, response]) as send:
            self.assertFalse(limited.send('limited').delivered)
            self.assertIn('circuit open', limited.send('still limited').reason)
            self.assertTrue(healthy.send('customer message').metadata['receiptVerified'])
            self.assertTrue(rotated.send('rotated credential').metadata['receiptVerified'])
            self.assertEqual(3, send.call_count)
            self.assertNotIn('fixture', str(transport.TELEGRAM_API_GUARD_STATE))
            self.assertEqual(limited.guard_target('sendMessage'), TelegramNotifier(limited.bot_token, '789').guard_target('sendMessage'))
            self.assertNotEqual(limited.guard_target('sendMessage'), limited.guard_target('sendDocument'))

    def test_pool_exhaustion_backs_off_and_recovery_remains_bounded(self):
        from digital_twin.modules.notifications.domain.delivery_recovery import terminal_delivery_recovery_decision
        now = datetime(2026, 10, 11, tzinfo=timezone.utc)
        error = "MySQL pool wait exhausted: size=2, created=2"
        self.assertEqual("2026-10-11T00:01:00Z", notification_failure_retry_at(error, 3, now=now))
        job = {"messageType": "investmentInsight", "createdAt": now.isoformat(), "lastError": error, "attempts": 5}
        self.assertEqual("retry", terminal_delivery_recovery_decision(job, now=now)["action"])
        job["context"] = {"deliveryRecovery": {"count": 1}}
        self.assertEqual("retain-failed", terminal_delivery_recovery_decision(job, now=now)["action"])
        self.assertEqual("supersede", terminal_delivery_recovery_decision(job, now=now + timedelta(hours=4))["action"])

    def test_relation_push_requires_graph_transition_and_rejects_ticks_or_id_churn(self):
        from test_notification_ai_delivery import lifecycle_observation_context, context_observation_context
        from digital_twin.modules.notifications.domain.relation_change import relation_change_evidence
        from digital_twin.modules.notifications.domain.context_observation_notifications import context_observation_delivery_decision
        context = context_observation_context(material_sources=["news:changed"])
        context["reasoningDeliveryTrigger"] = {"status": "verified-material-transition", "material": True,
            "userObservable": True, "materialRevisionKeys": ["price:changed"]}
        self.assertEqual("suppress", context_observation_delivery_decision(context)["decision"])
        context = lifecycle_observation_context()
        self.assertEqual("send", context_observation_delivery_decision(context)["decision"])
        from digital_twin.modules.notifications.domain.notification_delivery_explanation import build_customer_delivery_explanation
        explanation = build_customer_delivery_explanation(message_type="investmentInsight", source_event_name="investment.inference_episode_completed", source_event_id="test", context=context)
        self.assertEqual("valid", explanation["validation"]["state"])
        self.assertEqual("relation-transition", explanation["primaryCause"]["category"])
        packet = relation_change_evidence(context)
        context["relationChangeEvidence"] = relation_change_evidence(context, packet["current"])
        self.assertFalse(context["relationChangeEvidence"]["eligible"])
        self.assertEqual("suppress", context_observation_delivery_decision(context)["decision"])
        transition = context["ontologyRelationContext"]["hypothesisLifecycle"]["transitions"][0]
        transition.update(transitionId="changed-id", currentState="strengthened", evidenceDelta={"addedEvidenceIds": ["generation:2"]})
        transition["evidenceDelta"] = {}
        self.assertFalse(relation_change_evidence(context)["eligible"])
        transition.update(currentState="maintained", materialChange=True)
        self.assertFalse(relation_change_evidence(context)["eligible"])
        transition.update(currentState="invalidated", inferenceGenerationId="other-generation")
        self.assertFalse(relation_change_evidence(context)["eligible"])

    def test_relation_explanation_freezes_hypotheses_rules_facts_and_trade_strength(self):
        from test_notification_ai_delivery import lifecycle_observation_context
        from digital_twin.modules.notifications.domain.relation_change import relation_change_evidence
        from digital_twin.modules.notifications.application.typedb_observation_message import typedb_observation_telegram_message, _signal_transition_rows
        context = lifecycle_observation_context()
        relation = context["ontologyRelationContext"]
        relation["hypothesisSet"] = {"hypotheses": [{"hypothesisId": "h1", "claim": "위험 관계 해소", "evidenceState": "invalidated",
            "supportingRuleIds": ["r1"], "supportingEvidenceIds": ["e1"], "counterEvidenceIds": ["e2"], "invalidationConditions": ["가격 재하락"]}]}
        relation["activeRules"] = [{"ruleId": "r1", "label": "가격 조건", "matched": True, "matchedConditions": [{"field": "currentPrice", "operator": ">", "expectedValue": 100, "observedValue": 132.38}]}]
        previous = relation_change_evidence(context)["current"]
        previous["facts"] = [{"id": "currentPrice", "label": "현재가", "value": 100}]
        previous["deliveredAt"] = "2026-09-30T00:00:00Z"
        previous["transitions"] = []
        packet = relation_change_evidence(context, previous)
        context["relationChangeEvidence"] = packet
        context["messageDeliveryLevel"] = "intermediate"
        body = typedb_observation_telegram_message(context)
        message = context['customerInvestmentDetailText']
        for value in ("가설", "규칙의 비교 기준과 실제 값", "가격 $100 초과 / 확인값 $132.38", "$100 → $132.38", "반대 근거", "확인 시점"):
            self.assertIn(value, message)
        self.assertNotIn('살펴볼 가설', body)
        relation["facts"]["currentPrice"] = 999
        self.assertEqual(132.38, next(row["value"] for row in packet["current"]["facts"] if row["id"] == "currentPrice"))
        self.assertEqual(["e2"], packet["current"]["hypotheses"][0]["counterEvidenceIds"])
        self.assertEqual("2026-09-30T00:00:00Z", packet["baselineDeliveredAt"])
        rows = _signal_transition_rows({"facts": {"confirmedSignalTransitions": [{"signalId": "trade-strength", "observedValue": -84.06}]}})
        self.assertIn("15.9", rows[0])
        self.assertNotIn("-84", rows[0])

    def test_verified_ai_and_profit_loss_cannot_undo_repeat_floor(self):
        rule = default_notification_rule("investmentInsight")
        job = NotificationJob.create("verified", account_id="fixture", message_type=rule.message_type,
                                     context=completed_insight_context())
        for age, sent, expected in ((1, "sent", False), (59, "sent", False), (60, "sent", True), (0, "", False)):
            with self.subTest(age=age, sent=sent):
                decision = apply_state_cooldown_rule(evaluate_notification_rule(job, rule), rule, 1,
                    job.context, sent, age, job)
                decision = apply_similarity_rule(decision, rule, 1, job.context, job)
                self.assertEqual(expected, decision.should_send)
        job.context = {"symbol": "FIXTURE", "ontologyInsight": {"changeState": "worsening"},
            "ontologyRelationContext": {"source": "typedbInferenceBox", "graphStoreUsed": True,
                "fallbackUsed": False, "decision": {"basis": "typedbInferenceBox", "actionGroup": "lossControl"},
                "decisionState": {"reviewLevel": "check", "dataState": "sufficient", "changeState": "worsening"}}}
        for age, allowed in ((1, False), (9, False), (10, True)):
            decision = apply_state_cooldown_rule(evaluate_notification_rule(job, rule), rule, 1,
                job.context, "sent", age, job)
            decision = apply_similarity_rule(decision, rule, 1, job.context, job)
            self.assertEqual(allowed, decision.should_send)
        queued = NotificationJob.create("verified", account_id="fixture", message_type=rule.message_type,
                                        context=completed_insight_context())
        queue = MemoryQueue(queued)
        queue.recheck_delivery_cadence = Mock(return_value={"allowed": False, "reason": "another job delivered after admission"})
        transport = Mock()
        account = SimpleNamespace(account_id="fixture", quiet_hours_active=lambda *args: False)
        runner = NotificationQueueRunner(queue, SimpleNamespace(load_all=lambda: [account]), lambda _: transport)
        runner.run_once()
        self.assertEqual("suppressed", queued.status)
        queue.recheck_delivery_cadence.assert_called_once()
        transport.send.assert_not_called()

    def test_distinct_account_changes_are_not_text_duplicates(self):
        rule = default_notification_rule("portfolioActivityObservation")
        def event(episode, symbol):
            return NotificationJob.create("quantity changed", account_id="fixture", message_type=rule.message_type,
                context={"title": "보유 수량 변화", "portfolioActivityEpisode": {"episodeId": episode, "symbols": [symbol]}})
        first, second, repeat = event("a", "AAA"), event("b", "BBB"), event("a", "AAA")
        self.assertNotEqual(notification_fingerprint(first, rule), notification_fingerprint(second, rule))
        self.assertEqual(notification_fingerprint(first, rule), notification_fingerprint(repeat, rule))

    def test_partial_chunks_resume_across_dispatcher_restart_with_frozen_body(self):
        class Queue:
            def update(self, job):
                self.saved = deepcopy(job.to_dict())
        queue = Queue()
        body = "a" * 2500 + "\n" + "b" * 2500
        job = NotificationJob.create(body, account_id="fixture", message_type="newsDigest")
        job.context["relationChangeEvidence"] = {"version": "relation-change-evidence-v1", "current": {"symbol": "FROZEN"}}
        first = TelegramNotifier("123:fake", "456")
        first.post_message = Mock(side_effect=[receipt("one"), NotificationResult(False, "fake", "HTTP 503")])
        with self.assertRaisesRegex(RuntimeError, "503"):
            NotificationDispatchService(queue, lambda _: first).deliver(job, {"fixture": object()}, body)
        restarted = NotificationJob.from_dict(queue.saved)
        self.assertEqual(["one"], restarted.context["transportDelivery"]["checkpoint"]["messageIds"])
        restarted.context["relationChangeEvidence"]["current"]["symbol"] = "CHANGED"
        second = TelegramNotifier("123:rotated", "456")
        second.post_message = Mock(return_value=receipt("two"))
        service = NotificationDispatchService(queue, lambda _: second)
        service.deliver(restarted, {"fixture": object()}, "render changed during retry")
        self.assertEqual(1, second.post_message.call_count)
        self.assertEqual("FROZEN", restarted.context["relationChangeEvidence"]["current"]["symbol"])
        self.assertTrue(second.post_message.call_args.args[0]["text"].startswith("(2/2)"))
        service.deliver(NotificationJob.from_dict(queue.saved), {"fixture": object()}, body)
        self.assertEqual(1, second.post_message.call_count, "completion persistence retry must not resend")

    def test_resume_rejects_changed_destination_or_artifact(self):
        checkpoint = {}
        notifier = TelegramNotifier("123:fake", "456")
        notifier.post_message = Mock(return_value=receipt())
        notifier.send_resumable("original", on_checkpoint=lambda value: checkpoint.update(value))
        for token, destination, text in (("123:fake", "789", "original"), ("123:fake", "456", "changed"), ("999:fake", "456", "original")):
            other = TelegramNotifier(token, destination)
            other.post_message = Mock()
            self.assertFalse(other.send_resumable(text, checkpoint=checkpoint).delivered)
            other.post_message.assert_not_called()
        self.assert_dedicated_research_route_preserves_audience()

    def assert_dedicated_research_route_preserves_audience(self):
        from digital_twin.modules.notifications.infrastructure.notification import transport
        settings = {"aiResearchTelegramBotToken": "999:research-fixture", "aiResearchTelegramChatId": "222",
                    "operationsTelegramChatId": "333", "telegramChatId": "444"}
        account = SimpleNamespace(telegram_chat_id="111")
        with patch.object(transport, "runtime_settings", return_value=settings):
            self.assertEqual("111", transport.notifier_for_ai_research("researchProgress", account).chat_id)
            self.assertEqual("222", transport.notifier_for_ai_research("aiObservationDiagnostic").chat_id)
            self.assertIsNone(transport.notifier_for_ai_research("investmentInsight", account))
            self.assertIsNone(transport.notifier_for_ai_research("workHandoff", account))
            with self.assertRaisesRegex(RuntimeError, "수신 대상"):
                transport.notifier_for_ai_research("researchProgress", SimpleNamespace(telegram_chat_id=""))
            settings["aiResearchTelegramMessageTypes"] = "researchProgress,aiObservation,aiReport"
            self.assertIsNone(transport.notifier_for_ai_research("aiObservation", account))
            self.assertIsNone(transport.notifier_for_ai_research("aiReport", account))
            settings["aiResearchTelegramBotToken"] = ""
            self.assertIsNone(transport.notifier_for_ai_research("researchProgress", account))
        default = SimpleNamespace(send=Mock(return_value=receipt()))
        operations = SimpleNamespace(send=Mock(return_value=receipt()))
        research = SimpleNamespace(send=Mock(return_value=receipt()))
        selected = Mock(side_effect=lambda kind, recipient: research if kind in
                        {"researchProgress", "aiObservation", "aiObservationDiagnostic"} else None)
        fallback = Mock(return_value=default)
        dispatcher = NotificationDispatchService(SimpleNamespace(), fallback,
            operations_notifier_factory=lambda _: operations, ai_research_notifier_factory=selected)
        for kind in ("researchProgress", "aiObservationDiagnostic"):
            job = NotificationJob.create("routing fixture", account_id="account", message_type=kind)
            dispatcher.deliver(job, {"account": account}, job.text)
            self.assertEqual("ai-research", job.context["deliveryRoute"])
            self.assertIs(selected.call_args.args[1], None if kind == "aiObservationDiagnostic" else account)
            self.assertEqual("operations" if kind == "aiObservationDiagnostic" else "account", job.context["deliveryAudience"])
        self.assertEqual(2, research.send.call_count)
        fallback.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "수신 계정"):
            dispatcher.deliver(NotificationJob.create("wrong scope", account_id="missing", message_type="researchProgress"), {"account": account}, "wrong scope")
        for kind in ("marketObservation", "workHandoff", "aiObservation"):
            job = NotificationJob.create("unchanged channel", account_id="account", message_type=kind)
            dispatcher.deliver(job, {"account": account}, job.text)
        self.assertEqual(2, default.send.call_count)
        operations.send.assert_called_once()
        failed = SimpleNamespace(send=Mock(return_value=NotificationResult(False, "research", "403")))
        dispatcher.ai_research_notifier_factory = lambda *_: failed
        with self.assertRaisesRegex(RuntimeError, "403"):
            dispatcher.deliver(NotificationJob.create("no fallback", account_id="account", message_type="researchProgress"), {"account": account}, "no fallback")
        self.assertEqual(2, default.send.call_count)

    def test_only_format_errors_fallback_and_retry_after_is_honored(self):
        notifier = TelegramNotifier("123:fake", "456")
        for code, description, count in ((400, "Bad Request: can't parse entities", 2), (503, "unavailable", 1), (429, "Too Many Requests", 1)):
            failure = notifier.api_failure({"error_code": code, "description": description}, "failed")
            notifier.post_message = Mock(side_effect=[failure, receipt()])
            notifier.send("<b>test</b>")
            self.assertEqual(count, notifier.post_message.call_count)
        failure = notifier.http_failure(HTTPError("https://example.invalid", 429, "limited", {},
            BytesIO(b'{"error_code":429,"parameters":{"retry_after":120}}')))
        now = datetime(2026, 10, 1, tzinfo=timezone.utc)
        self.assertEqual("2026-10-01T00:02:00Z", notification_failure_retry_at(failure.reason, 1,
            now=now, retry_after_seconds=failure.metadata["retryAfterSeconds"]))

    def test_external_incidents_are_per_provider_and_recovery_is_observed(self):
        monitor = ExternalSignalAlertMixin()
        monitor.criteria = lambda *args: list(args)
        def snapshot(statuses, stamp):
            return SimpleNamespace(account_id="fixture", account_label="fixture", generated_at=stamp,
                metadata={}, external_signals={"statuses": statuses})
        failed = {"source": "A", "ok": False, "message": "timeout"}
        first = snapshot([failed, {**failed, "source": "B"}], "t1")
        events = monitor.external_signal_events(first, {})
        repeated = snapshot([failed, failed], "t2")
        again = monitor.external_signal_events(repeated, {"metadata": first.metadata})
        self.assertEqual(events[0].metadata["connectionIncidentId"], again[0].metadata["connectionIncidentId"])
        self.assertIn("B", repeated.metadata["externalConnectionIncidents"], "missing provider is not recovery")
        rule = default_notification_rule("externalDataConnection")
        def fingerprint(event):
            return notification_fingerprint(NotificationJob.create("failure", account_id="fixture", message_type=rule.message_type, context=event.metadata), rule)
        self.assertEqual(fingerprint(events[0]), fingerprint(again[0]))
        self.assertNotEqual(fingerprint(events[0]), fingerprint(events[1]))
        recovered = snapshot([{"source": "A", "ok": True}], "t3")
        recovery = monitor.external_signal_events(recovered, {"metadata": repeated.metadata})
        self.assertEqual("recovered", recovery[0].metadata["connectionState"])
        self.assertNotEqual(fingerprint(events[0]), fingerprint(recovery[0]))
        relapse = snapshot([failed], "t4")
        new_incident = monitor.external_signal_events(relapse, {"metadata": recovered.metadata})
        self.assertNotEqual(fingerprint(events[0]), fingerprint(new_incident[0]))

    def test_schedule_describes_event_and_actual_quote_policy(self):
        with patch.object(notification_configuration, "runtime_settings", return_value={"marketObservationImmediateCadenceMinutes": "20"}), \
             patch.object(notification_configuration.stores, "monitor_store", return_value=SimpleNamespace(sent={})), \
             patch.object(notification_configuration.stores, "account_reader", return_value=SimpleNamespace(load=lambda: [])):
            rows = {item["messageType"]: item for item in notification_configuration.notification_schedules_payload()["schedules"]}
        self.assertEqual(20, rows["marketObservation"]["cadenceMinutes"])
        for kind in ("investmentInsight", "newsDigest", "portfolioActivityObservation", "portfolioHoldingsSnapshot", "investmentCalendarReminder"):
            self.assertEqual("event", rows[kind]["cadenceMode"])
            self.assertEqual("", rows[kind]["nextEligibleAt"])
            self.assertEqual(0, rows[kind]["cadenceMinutes"])


class DeliveryHistoryDatabaseTests(StabilizationDatabaseCase):
    def test_market_worker_does_not_dispatch_an_old_batch_claim(self):
        from digital_twin.modules.notifications.domain.message_types import MARKET_OBSERVATION
        store = self.notifications
        job = NotificationJob.create("old batch claim", account_id="quote-claim-fixture", message_type=MARKET_OBSERVATION)
        store.upsert_job(job)
        older = store.claim_pending(limit=1, include_message_types=(MARKET_OBSERVATION,))[0]
        with store.transaction() as connection:
            connection.execute("UPDATE notification_jobs SET processing_started_at=%s WHERE job_id=%s",
                               ("2000-01-01T00:00:00Z", job.job_id))
        newer = store.claim_pending(limit=1, include_message_types=(MARKET_OBSERVATION,))[0]
        notifier = Mock()
        runner = NotificationQueueRunner(store, SimpleNamespace(load_all=lambda: []), notifier,
                                         include_message_types=[MARKET_OBSERVATION])
        with patch.object(store, "claim_pending", return_value=[older]):
            self.assertEqual(1, runner.run_once(limit=1))
        notifier.assert_not_called()
        current = store.get(job.job_id)
        self.assertEqual("processing", current.status)
        self.assertEqual(newer.attempts, current.attempts)
        store.mark_suppressed(current, "fixture cleanup")

    def test_market_retry_recovers_only_verified_receipt_before_rendering(self):
        from digital_twin.modules.notifications.domain.message_types import MARKET_OBSERVATION
        store = self.notifications
        account_id = "quote-receipt-fixture"
        job = NotificationJob.create("input text", account_id=account_id, message_type=MARKET_OBSERVATION)
        store.upsert_job(job)
        claimed = next(row for row in store.claim_pending(include_message_types=(MARKET_OBSERVATION,)) if row.job_id == job.job_id)
        frozen = "exact frozen price notification"
        audit = {"accountId": account_id, "messageType": MARKET_OBSERVATION, "renderedMessage": frozen,
                 "messageSha256": sha256(frozen.encode()).hexdigest(), "receiptVerified": True}
        for channel, audience, ok, fields in (
            ("accountNotification", "account", False, audit),
            ("operationsTelegram", "operations", True, audit),
            ("accountNotification", "account", True, {**audit, "accountId": "other"}),
            ("accountNotification", "account", True, {**audit, "receiptVerified": False}),
            ("accountNotification", "account", True, {**audit, "renderedMessage": "corrupt"}),
        ):
            attempt = store.start_delivery_attempt(claimed, channel, audience)
            store.complete_delivery_attempt(claimed, attempt, ok, metadata=fields)
        self.assertIsNone(store.verified_market_delivery_receipt(claimed))
        attempt = store.start_delivery_attempt(claimed, "accountNotification", "account")
        store.complete_delivery_attempt(claimed, attempt, True, provider="fixture", metadata=audit)
        store.complete_delivery_attempt(claimed, attempt, False, reason="late failure writer")
        # Emulate the process exiting between receipt commit and marking the job done.
        with store.transaction() as connection:
            connection.execute("UPDATE notification_jobs SET processing_started_at=%s WHERE job_id=%s",
                               ("2000-01-01T00:00:00Z", job.job_id))
        notifier = Mock()
        runner = NotificationQueueRunner(store, SimpleNamespace(load_all=lambda: []), notifier,
                                         include_message_types=[MARKET_OBSERVATION])
        self.assertEqual(1, runner.run_once(limit=1))
        recovered = store.get(job.job_id)
        notifier.assert_not_called()
        self.assertEqual("done", recovered.status)
        self.assertEqual(frozen, recovered.text)
        self.assertEqual(attempt, recovered.context["deliveryAttemptId"])
        self.assertEqual(6, len(store.delivery_attempts_for_job(job.job_id)))

    def test_notification_timing_uses_success_receipts_and_preserves_first_observation(self):
        from digital_twin.modules.notifications.infrastructure.timing_receipts import NotificationTimingReceiptSource
        from digital_twin.modules.outcomes.infrastructure.mysql_notification_timing import MySQLNotificationTimingStore
        from digital_twin.modules.outcomes.domain.notification_timing import VERSION
        from test_rule_notification_intent import registered_context, packet_for
        source, timing = NotificationTimingReceiptSource(self.settings), MySQLNotificationTimingStore(self.settings)
        delivered_ids = []
        for delivered in [False, True]:
            context = registered_context()
            packet_for(context)
            job = NotificationJob.create("timing fixture", account_id="main", message_type="investmentInsight", context=context)
            self.notifications.upsert_job(job)
            transport = Mock()
            transport.send.return_value = receipt() if delivered else NotificationResult(False, "fixture", reason="fixture unavailable")
            dispatcher = NotificationDispatchService(self.notifications, lambda _: transport)
            if delivered:
                dispatcher.deliver(job, {"main": object()}, "frozen fixture message")
                delivered_ids.append(job.context["deliveryAttemptId"])
            else:
                with self.assertRaisesRegex(RuntimeError, "fixture unavailable"):
                    dispatcher.deliver(job, {"main": object()}, "frozen fixture message")
        receipts = source.after("main", ("", ""))
        self.assertEqual(delivered_ids, [row["receiptId"] for row in receipts])
        self.assertEqual(VERSION, receipts[0]["contract"]["version"])
        self.assertFalse(receipts[0]["contract"]["tradeTimingQualified"])
        self.assertEqual([], source.after("other-account", ("", "")))
        stamp = receipts[0]["deliveredAt"]
        timing.register(receipts[0], stamp)
        timing.register(receipts[0], stamp)
        self.assertEqual([], source.after("main", timing.cursor("main")))
        first = timing.pending("main", stamp)[0]
        stale = deepcopy(first)
        first.update(state="complete", entry={"price": 100}, outcomes={"60": {"state": "observed", "price": 101}})
        timing.save(first, stamp)
        stale.update(state="unmeasurable", entry={"price": 999})
        timing.save(stale, stamp)
        saved = timing.report_rows("main")
        self.assertEqual(1, len(saved))
        self.assertEqual(100, saved[0]["entry"]["price"])
        self.assertEqual([], timing.pending("main", stamp))

    def _stored_timing_fixture(self, symbol="TIMING"):
        from digital_twin.infrastructure.composition.outcomes import build_notification_timing_service
        from digital_twin.infrastructure.operational_store import market_time_series_store
        from digital_twin.modules.outcomes.domain.notification_timing import VERSION
        series = market_time_series_store(self.settings)
        service = build_notification_timing_service(self.settings, series)
        contract = {"version": VERSION, "accountId": "timing-fixture", "symbol": symbol,
                    "signalPrice": 100, "horizons": [60], "claims": [{"frozen": "unchanged"}]}
        row = {"receiptId": "timing-" + symbol, "jobId": "job-" + symbol,
               "deliveredAt": "2026-10-22T01:05:00Z", "contract": contract}
        service.store.register(row, row["deliveredAt"])
        return service, row

    def _insert_timing_quote(self, symbol, source, price, granularity="3m", bucket=None, quality="actual"):
        with self.notifications.transaction() as connection:
            connection.execute(
                "INSERT INTO market_time_series_observations "
                "(account_id,symbol,granularity,bucket_at,observed_at,source_as_of,current_price,data_quality,provider) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                ("timing-fixture", symbol, granularity, bucket or source, source, source, price, quality, "fixture"))

    def test_real_three_minute_storage_observes_receipt_and_horizon_with_source_clock(self):
        service, row = self._stored_timing_fixture()
        # The bucket begins BEFORE delivery; the actual quote arrived AFTER it.
        self._insert_timing_quote("TIMING", "2026-10-22T01:06:20Z", 102, bucket="2026-10-22T01:03:00Z")
        self._insert_timing_quote("TIMING", "2026-10-22T01:05:01Z", 999, granularity="1d")
        self._insert_timing_quote("TIMING", "2026-10-22T01:04:59Z", 888, granularity="1m")
        self._insert_timing_quote("TIMING", "2026-10-22T02:06:20Z", 103.02)
        service.observe("timing-fixture", "2026-10-22T01:06:00Z")
        self.assertNotIn("entry", service.store.report_rows("timing-fixture")[0])
        service.observe("timing-fixture", "2026-10-22T01:07:00Z")
        first = service.store.report_rows("timing-fixture")[0]
        self.assertEqual(102, first["entry"]["price"])
        self.assertEqual("2026-10-22T01:06:20+00:00", first["entry"]["sourceAsOf"])
        service.observe("timing-fixture", "2026-10-22T02:07:00Z")
        final = service.store.report_rows("timing-fixture")[0]
        self.assertEqual("complete", final["state"])
        self.assertEqual(first["entry"], final["entry"])
        self.assertEqual(row["contract"], final["contract"])
        self.assertEqual(1, final["outcomes"]["60"]["grossPriceChangePct"])
        self.assertIsNone(final["outcomes"]["60"]["netReturnPct"])
        self.assertFalse(final["tradeTimingQualified"])

    def test_historical_entry_repair_is_scoped_bounded_audited_and_idempotent(self):
        from digital_twin.modules.outcomes.domain.notification_timing import advance_timing
        service, row = self._stored_timing_fixture("RECOVER")
        service2, late = self._stored_timing_fixture("LATE")
        for item in (row, late):
            pending = next(r for r in service.store.pending("timing-fixture", "2026-10-22T01:11:00Z")
                           if r["receiptId"] == item["receiptId"])
            service.store.save(advance_timing(pending, {}, "2026-10-22T01:11:00Z"), "2026-10-22T01:11:00Z")
        self._insert_timing_quote("RECOVER", "2026-10-22T01:06:20Z", 102)
        self._insert_timing_quote("LATE", "2026-10-22T01:10:01Z", 999)
        ids = [row["receiptId"], late["receiptId"]]
        self.assertEqual(0, service.repair_missing_entries("other-account", ids, "2026-10-22T01:20:00Z")["repairedReceiptCount"])
        result = service.repair_missing_entries("timing-fixture", ids, "2026-10-22T01:20:00Z")
        self.assertEqual({"checkedReceiptCount": 2, "repairedReceiptCount": 1}, result)
        repaired = service.store.report_rows("timing-fixture", "RECOVER")[0]
        self.assertEqual("awaiting-outcomes", repaired["state"])
        self.assertNotIn("reason", repaired)
        self.assertEqual("post-delivery-quote-unavailable", repaired["entryRecovery"]["previousReason"])
        self.assertEqual(row["contract"], repaired["contract"])
        self.assertEqual(row["deliveredAt"], repaired["deliveredAt"])
        self.assertEqual("unmeasurable", service2.store.report_rows("timing-fixture", "LATE")[0]["state"])
        self.assertEqual(0, service.repair_missing_entries("timing-fixture", ids, "2026-10-22T01:21:00Z")["repairedReceiptCount"])
        self.assertEqual(repaired, service.store.report_rows("timing-fixture", "RECOVER")[0])

    def test_nested_delivery_locks_leave_pool_capacity_and_release_after_failure(self):
        from digital_twin.infrastructure.mysql_connection_pool import MySQLConnectionPool
        from digital_twin.infrastructure.mysql_operational_connection import MySQLConnectionProxy
        store = self.notifications
        pool = MySQLConnectionPool(store.raw_connection, size=2, acquire_timeout=0.05)
        job = NotificationJob.create("lock fixture", account_id="fixture", message_type="fixture-lock")
        key = "fixture-nested-delivery"
        def register(tx, job):
            tx.execute("INSERT IGNORE INTO notification_research_threads (thread_key,first_job_id,receipts_json,updated_at) VALUES (%s,%s,'{}',%s)", (key, job.job_id, job.created_at))
        with patch.object(store, "pooled_connection", side_effect=lambda autocommit=True: (pool.acquire(autocommit), pool.release)):
            with self.assertRaisesRegex(ValueError, "fixture interruption"):
                with store.delivery_subject_lock("fixture", "TEST") as acquired:
                    self.assertTrue(acquired)
                    with store._delivery_thread(job, "fixture-destination", key, register):
                        with store.transaction() as tx:
                            self.assertEqual(1, tx.execute("SELECT 1 AS ok").fetchone()["ok"])
                        with MySQLConnectionProxy(store.raw_connection()) as competitor:
                            self.assertEqual(0, competitor.execute("SELECT GET_LOCK(%s,0) AS acquired", ("research-send:" + key,)).fetchone()["acquired"])
                        raise ValueError("fixture interruption")
            with store.delivery_subject_lock("fixture", "TEST") as acquired:
                self.assertTrue(acquired)
                with store._delivery_thread(job, "fixture-destination", key, register):
                    pass
        while not pool.idle.empty():
            pool.discard(pool.idle.get_nowait())

    def test_article_duplicate_history_keeps_cached_and_legacy_keys_without_bulk_bodies(self):
        import json
        from digital_twin.modules.notifications.domain.sent_article_filter import collect_article_identity_keys_from_context
        cached = NotificationJob.create("cached", account_id="fixture", message_type="newsDigest",
            context={"articles": [{"kind": "news", "title": "Cached release", "url": "https://example.com/cached"}]})
        legacy = NotificationJob.create("legacy", account_id="fixture", message_type="newsDigest",
            context={"articles": [{"kind": "news", "title": "Legacy release", "url": "https://example.com/legacy"}]})
        for job in (cached, legacy):
            self.notifications.upsert_job(job)
        probe = NotificationJob.create("probe", account_id="fixture", message_type="newsDigest")
        with self.notifications.transaction() as connection:
            connection.execute("UPDATE notification_jobs SET payload_json=JSON_REMOVE(payload_json,'$.articleIdentitySummary') WHERE job_id=%s", (legacy.job_id,))
            with patch.object(connection, "execute", wraps=connection.execute) as execute:
                keys = self.notifications.sent_article_history_keys_with_connection(connection, probe)
                body_reads = [call for call in execute.call_args_list if call.args[0].startswith("SELECT payload_json FROM notification_jobs")]
        expected = collect_article_identity_keys_from_context(cached.context) | collect_article_identity_keys_from_context(legacy.context)
        self.assertEqual(expected, keys)
        self.assertEqual([(legacy.job_id,)], [call.args[1] for call in body_reads])

    def test_shared_context_storage_claim_and_reload_are_lossless(self):
        import json
        context = {"symbol": "TEST", "ontologyRelationContext": {"proof": "full frozen graph " * 10000}}
        context["metadata"] = deepcopy(context)
        job = NotificationJob.create("unchanged body", message_type="fixture-context-storage", context=context)
        self.notifications.upsert_job(job)
        with self.notifications.connect() as connection:
            stored = connection.execute("SELECT payload_json FROM notification_jobs WHERE job_id=%s", (job.job_id,)).fetchone()
        self.assertLess(len(stored["payload_json"]), len(json.dumps(job.to_dict())) * .6)
        claimed = self.notifications.claim_pending(limit=1, include_message_types=(job.message_type,))
        self.assertEqual([job.job_id], [row.job_id for row in claimed])
        self.assertEqual(context, claimed[0].context)
        self.notifications.mark_done(claimed[0])
        with self.notifications.connect() as connection:
            stored = connection.execute("SELECT text,payload_json FROM notification_jobs WHERE job_id=%s", (job.job_id,)).fetchone()
        restored = self.notifications.job_from_row(stored)
        self.assertEqual("done", restored.status)
        self.assertEqual(context, restored.context)
        self.assertEqual(job.text, restored.text)

    def assert_scoped_cadence_lookup_matches_exact_delivered_receipts(self):
        own_key = "opaque:cadence:identifier:with:colons"
        clocks = []
        for account, symbol, key, delivered in [
            ("fixture:account", "AAA", own_key, True),
            ("fixture:account", "AAA", own_key, False),
            ("other-account", "AAA", "other-key", True),
            ("fixture:account", "BBB", "different-subject", True),
        ]:
            job = NotificationJob.create("receipt fixture", account_id=account, message_type="investmentInsight",
                context={"symbol": symbol, "ontologyInsight": {"cadenceKey": key}})
            self.notifications.upsert_job(job)
            attempt = self.notifications.start_delivery_attempt(job, "test", "account")
            self.notifications.complete_delivery_attempt(job, attempt, delivered)
            if delivered and key == own_key:
                with self.notifications.connect() as c:
                    clocks.append(c.execute("SELECT completed_at FROM notification_delivery_attempts WHERE attempt_id=%s", (attempt,)).fetchone()["completed_at"])
        scoped = self.notifications.delivered_cadence_timestamps([own_key], account_symbols=[("fixture:account", "AAA")])
        self.assertEqual({own_key: max(clocks)}, scoped)
        self.assertEqual(self.notifications.delivered_cadence_timestamps([own_key]), scoped)
        self.assertEqual({}, self.notifications.delivered_cadence_timestamps([own_key], account_symbols=[("other-account", "AAA")]))
        # The inclusive delivery boundary, not creation/queue time, owns the
        # cooldown. A newer failed attempt must not extend it.
        with self.notifications.transaction() as connection:
            connection.execute("UPDATE notification_jobs SET created_at='2000-01-01T00:00:00Z' WHERE account_id=%s", ("fixture:account",))
        self.assertEqual(scoped, self.notifications.delivered_cadence_timestamps(
            [own_key], account_symbols=[("fixture:account", "AAA")], delivered_since=max(clocks)))
        after_delivery = (datetime.fromisoformat(max(clocks).replace('Z', '+00:00')) + timedelta(seconds=1)).isoformat()
        self.assertEqual({}, self.notifications.delivered_cadence_timestamps(
            [own_key], account_symbols=[("fixture:account", "AAA")], delivered_since=after_delivery))

    def test_receipt_clock_and_scoped_history_survive_other_subject_traffic(self):
        self.assert_scoped_cadence_lookup_matches_exact_delivered_receipts()
        store = self.notifications
        rule = default_notification_rule("monitorConnection")
        now = datetime.now(timezone.utc)
        def make(account="fixture", symbol="AAA", title="connection"):
            return NotificationJob.create(title, account_id=account, message_type=rule.message_type,
                context={"symbol": symbol, "title": title})
        old = make()
        old.created_at = (now - timedelta(hours=4)).isoformat().replace("+00:00", "Z")
        old.context["deliveryFingerprint"] = notification_fingerprint(old, rule)
        store.upsert_job(old)
        attempt = store.start_delivery_attempt(old, "test", "account")
        store.complete_delivery_attempt(old, attempt, True)
        store.mark_done(old)
        for i in range(30):
            noise = make("other" if i % 3 == 0 else "fixture", "BBB" if i % 3 == 1 else "AAA", "unrelated")
            noise.context["deliveryFingerprint"] = notification_fingerprint(noise, rule)
            store.upsert_job(noise)
        unconfirmed = make()
        unconfirmed.context["deliveryFingerprint"] = notification_fingerprint(unconfirmed, rule)
        store.mark_done(unconfirmed)
        current = make()
        with store.connect() as connection:
            count, _, last_sent = store.similar_history_with_connection(connection, current, rule, notification_fingerprint(current, rule))
        self.assertEqual(1, count)
        self.assertNotEqual(old.created_at, last_sent)
        self.assertGreaterEqual(datetime.fromisoformat(last_sent.replace("Z", "+00:00")), now)
        earlier = NotificationJob.create("verified", account_id="fixture", message_type="investmentInsight",
            context={"symbol": "AAA", "ontologyInsight": {"subject": "AAA"}, "deliveryCadenceTier": "material"})
        queued = NotificationJob.create("waiting", account_id="fixture", message_type="investmentInsight", context=deepcopy(earlier.context))
        store.upsert_job(earlier)
        attempt = store.start_delivery_attempt(earlier, "test", "account")
        store.complete_delivery_attempt(earlier, attempt, True)
        store.mark_done(earlier)
        self.assertFalse(store.recheck_delivery_cadence(queued)["allowed"])
        # Cleanup must not remove the successful baseline even when newer
        # messages have exhausted the count budget or enqueue time is old.
        expired = make("expired-fixture")
        expired.created_at = old.created_at
        store.mark_done(expired)
        with store.connect() as connection:
            _delete_delivered_notification_rows_over_keep_count(connection, 0, 100)
            _delete_terminal_notification_rows(connection, now.isoformat().replace("+00:00", "Z"), 100)
            remaining = {row["job_id"] for row in connection.execute(
                "SELECT job_id FROM notification_jobs WHERE job_id IN (%s, %s, %s)",
                (old.job_id, earlier.job_id, expired.job_id)).fetchall()}
        self.assertEqual({old.job_id, earlier.job_id}, remaining)
        self.assertFalse(store.recheck_delivery_cadence(queued)["allowed"])
        for row in store.jobs():
            if row.account_id in {"fixture", "other"}:
                store.mark_suppressed(row, "fixture cleanup")

    def test_relation_baseline_uses_success_receipt_and_rechecks_duplicate_under_lock(self):
        from test_notification_ai_delivery import lifecycle_observation_context
        from digital_twin.modules.notifications.domain.relation_change import relation_change_evidence
        from digital_twin.modules.notifications.domain.notification_rules import notification_subject_group_key
        store = self.notifications
        context = lifecycle_observation_context()
        context["accountId"] = "relation-fixture"
        context["investmentSubjectDecisionCase"]["accountId"] = "relation-fixture"
        first = NotificationJob.create("relation", account_id="relation-fixture", message_type="investmentInsight", context=deepcopy(context))
        first.context["relationChangeEvidence"] = relation_change_evidence(first.context)
        first.context["deliverySubjectGroupKey"] = notification_subject_group_key(first)
        store.upsert_job(first)
        transport = Mock()
        transport.send.return_value = receipt()
        NotificationDispatchService(store, lambda _: transport).deliver(first, {first.account_id: object()}, "captured relation")
        attempts = store.delivery_attempts_for_job(first.job_id)
        self.assertEqual("delivered", attempts[0]["status"])
        self.assertEqual("MSTR", attempts[0]["metadata"]["relationChangeSnapshot"]["symbol"])
        second = NotificationJob.create("same", account_id=first.account_id, message_type=first.message_type, context=deepcopy(context))
        world = attempts[0]['metadata']['relationChangeSnapshot']['worldId']
        self.assertEqual(first.job_id, store.rule_policy_receipt_baseline(first.account_id, 'MSTR', world)['receiptJobId'])
        self.assertEqual({}, store.rule_policy_receipt_baseline(first.account_id, 'MSTR', 'foreign-world'))
        self.assertEqual({}, store.rule_policy_receipt_baseline('other-account', 'MSTR', world))
        with store.connect() as connection:
            baseline = store.relation_delivery_snapshot_with_connection(connection, second)
            self.assertTrue(baseline["deliveredAt"])
            self.assertEqual({}, store.relation_delivery_snapshot_with_connection(connection, first), "exclude own completion retry")
            other = deepcopy(second)
            other.account_id = "other-account"
            self.assertEqual({}, store.relation_delivery_snapshot_with_connection(connection, other))
        self.assertEqual("unchanged_rulebox_relation", store.recheck_delivery_cadence(second)["suppressionReason"])
        self.assertFalse(second.context["ontologyRelationDiff"]["material"])
        self.assertEqual(first.job_id, second.context["ruleNotificationComparison"]["baselineJobId"])
        self.assertEqual("dispatch-receipt-lock", second.context["ruleNotificationComparison"]["stage"])
        failed = deepcopy(second)
        failed.job_id += "-failed"
        store.upsert_job(failed)
        attempt = store.start_delivery_attempt(failed, "test", "account")
        store.complete_delivery_attempt(failed, attempt, False, metadata={"accountId": first.account_id,
            "relationChangeSubjectKey": first.context["deliverySubjectGroupKey"], "relationChangeSnapshot": {"symbol": "WRONG"}})
        with store.connect() as connection:
            self.assertEqual("MSTR", store.relation_delivery_snapshot_with_connection(connection, second)["symbol"])
        store.mark_suppressed(first, "fixture cleanup")
        store.mark_suppressed(failed, "fixture cleanup")

    def test_due_retries_are_not_starved_by_new_pending_jobs(self):
        store = self.notifications
        kind = "fixture-retry-fairness"
        retry = NotificationJob.create("retry", message_type=kind)
        retry.attempts = 1
        store.mark_failed(retry, "HTTP 503")
        now = datetime.now(timezone.utc)
        with store.connect() as connection:
            connection.execute("UPDATE notification_jobs SET retry_at=%s WHERE job_id=%s",
                ((now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"), retry.job_id))
        for _ in range(5):
            store.upsert_job(NotificationJob.create("new", message_type=kind))
        claimed = store.claim_pending(limit=1, include_message_types=(kind,))
        self.assertEqual([retry.job_id], [row.job_id for row in claimed])

    def test_claim_byte_budget_preserves_large_messages_and_queue_progress(self):
        store = self.notifications
        kind = "fixture-byte-budget"
        jobs = [NotificationJob.create("body", message_type=kind, context={"proof": "x" * size})
                for size in (5000, 1000, 1000)]
        for index, job in enumerate(jobs):
            job.created_at = "2026-10-01T00:00:0" + str(index) + "Z"
            store.upsert_job(job)
        with patch("digital_twin.modules.notifications.infrastructure.mysql_notification_jobs.NOTIFICATION_CLAIM_PAYLOAD_BYTES", 4000):
            first = store.claim_pending(limit=10, include_message_types=(kind,))
            self.assertEqual([jobs[0].job_id], [job.job_id for job in first])
            self.assertEqual(jobs[0].context, first[0].context, "oversized evidence must not be truncated or dropped")
            store.mark_done(first[0])
            remaining = store.claim_pending(limit=10, include_message_types=(kind,))
            self.assertEqual([job.job_id for job in jobs[1:]], [job.job_id for job in remaining])
            for job in remaining:
                store.mark_done(job)

    def test_delivery_history_decodes_one_frozen_body_at_a_time(self):
        kind = "fixture-history-stream"
        for index in range(3):
            job = NotificationJob.create("history", message_type=kind,
                account_id="stream-test", context={"proof": str(index) * 50000})
            job.updated_at = job.created_at
            self.notifications.upsert_job(job)
        current = NotificationJob.create("current", message_type=kind, account_id="stream-test")
        with self.notifications.connect() as connection, patch.object(connection, "execute", wraps=connection.execute) as execute:
            rows = self.notifications.delivery_history_with_connection(connection, current, "2020-01-01T00:00:00Z")
            first = next(rows)
            self.assertEqual(50000, len(self.notifications.job_from_row(first).context["proof"]))
            body_reads = lambda: [call for call in execute.call_args_list
                                  if call.args[0].startswith("SELECT text,payload_json FROM notification_jobs WHERE job_id=")]
            self.assertEqual(1, len(body_reads()), "finding history must not load every frozen packet")
            self.assertTrue(execute.call_args_list[0].args[0].startswith("SELECT job_id,"))
            self.assertEqual(2, sum(1 for _ in rows))
            self.assertEqual(3, len(body_reads()))
