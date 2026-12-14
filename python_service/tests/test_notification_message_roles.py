"""The final transport distinguishes current quotes from causal rule changes."""

from copy import deepcopy
import json
import unittest

from test_smart_price_observations import cycle, snapshot, SETTINGS
from test_rulebox_decision_brief import fixture
from digital_twin.modules.market_data.domain.monitoring import RealtimeMonitor
from digital_twin.modules.notifications.application.notification.intake import NotificationIngressService
from digital_twin.modules.notifications.application.notification.rendering import NotificationRenderingService
from digital_twin.modules.notifications.application.typedb_observation_message import typedb_observation_telegram_message
from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary


def price_event(role="holding", **changes):
    state = {}
    for minute, price in ((0, 100), (1, 100), (2, 99.5), (3, 96)):
        state, events = cycle(state, minute, price, role, **changes)
    return events[0]


def price_job(event):
    return NotificationIngressService().job_from_alert(event)


class NotificationMessageRoleTests(unittest.TestCase):
    def test_excluded_support_does_not_read_as_a_current_candidate(self):
        from digital_twin.modules.notifications.domain.rule_notice_checks import _role

        row = {"ruleId": "flow", "action": "BUY", "decisionEffect": "support"}
        brief = {"unavailableCandidates": [{**row, "exclusionReasons": ["outside-allowed-actions"]}]}
        self.assertEqual("신규 매수 후보에는 미반영", _role("flow", brief, [], 0))
        brief["candidates"] = [row]
        self.assertEqual("신규 매수 검토 근거", _role("flow", brief, [], 0))

    def test_frozen_decision_delta_survives_final_heading_without_changing_evidence(self):
        from digital_twin.modules.notifications.application.notification.presentation import notification_heading
        from digital_twin.modules.notifications.domain.investment_notice_change import investment_notice_change

        def snapshot(side, actions, final):
            identity = dict(accountId="account", symbol="TEST", worldId="world", inferenceGenerationId=side,
                            sourceAboxSnapshotId="snapshot-" + side)
            return {**identity, "proofIdentityVerified": True, "source": "watchlist",
                    "observedAt": "2026-01-0" + side + "T09:00:00Z", "facts": [{"id": "quantity", "value": 0}],
                    "decisionBrief": {**identity, "authority": "typedb-materialized-decision-effects",
                                      "candidateActions": actions, "finalActionSelected": final != "NO_ACTION", "action": final}}

        event = {"purpose": "hypothesis-evidence", "eligible": True}
        for old, new, final, expected in [
                ([], ["BUY"], "NO_ACTION", "신규 매수 후보 추가"),
                (["BUY", "HOLD"], ["BUY"], "NO_ACTION", "신규 매수 후보 유지"),
                (["BUY"], [], "NO_ACTION", "신규 매수 후보 제외"),
                (["HOLD"], [], "NO_ACTION", "관심종목 근거 변화"),
                (["BUY"], ["BUY"], "BUY", "신규 매수 판단 변경")]:
            packet = {"current": snapshot("2", new, final), "previous": snapshot("1", old, "NO_ACTION"),
                      "baselineAvailable": True, "customerEvents": [event]}
            original = deepcopy(packet)
            change = investment_notice_change(packet)
            self.assertEqual(change["title"], expected)
            context = {"notificationKind": "relation-change", "notificationDecisionMode": "typedb-review-observation",
                       "symbol": "TEST", "relationChangeEvidence": packet, "ruleboxNotificationSummary": {"decisionChange": change},
                       "customerInvestmentDocument": {"role": "typedb-observation", "layout": "compact-rulebox-v1"}}
            self.assertIn(expected, notification_heading("investmentInsight", context))
            self.assertEqual(packet, original)

        packet["current"] = snapshot("2", ["TRIM"], "NO_ACTION")
        packet["current"]["facts"][0]["value"] = 5
        packet["previous"] = snapshot("1", ["HOLD"], "HOLD")
        self.assertEqual(investment_notice_change(packet)["title"], "매매 판단 보류")
        for key, value in (("baselineAvailable", False), ("previous", {}),
                           ("previous", {**packet["previous"], "accountId": "other"}),
                           ("previous", {**packet["previous"], "observedAt": "2026-01-03T09:00:00Z"})):
            change = investment_notice_change({**packet, key: value})
            self.assertEqual(change["title"], "일부 축소 후보 확인")
            self.assertIsNone(change["previousCandidates"])
        for exclusion in ({"policyState": "released"}, {"outcome": True}, {"contextState": True}, {"eligible": False}):
            self.assertIsNone(investment_notice_change({**packet, "customerEvents": [{**event, **exclusion}]}))
        del packet["current"]["decisionBrief"]["candidateActions"]
        self.assertIsNone(investment_notice_change(packet))

    def test_removed_hold_is_not_a_position_change_for_an_unheld_watchlist_subject(self):
        from digital_twin.modules.notifications.domain.rule_event_presentation import event_impact

        scope = dict(accountId="test", worldId="world", symbol="TEST", inferenceGenerationId="generation",
                     sourceAboxSnapshotId="snapshot")
        impact = {"status": "changed", "previous": {"candidateActions": ["BUY", "HOLD"]},
                  "current": {"candidateActions": ["BUY"], "finalActionSelected": False, "qualificationPending": True}}
        event = {**scope, "decisionImpact": impact}
        def render(quantity, compact, **overrides):
            snapshot = {**scope, "proofIdentityVerified": True, "facts": [
                {"id": "quantity", "value": quantity}, {"id": "source", "value": "watchlist"}], **overrides}
            return event_impact(event, current=snapshot, changes_only=compact)

        for compact in (False, True):
            text = render(0, compact)
            self.assertIn("현재 보유하지 않은 관심종목", text)
            self.assertIn("신규 매수 후보로 계속 검토", text)
            self.assertNotIn("보유 유지", text)
            for quantity in (None, 0.5):
                self.assertIn("보유 유지", render(quantity, compact))
            self.assertNotIn("현재 보유하지 않은", render(0, compact, accountId="other"))
        self.assertEqual(["BUY", "HOLD"], impact["previous"]["candidateActions"])
        impact["previous"]["candidateActions"] = ["HOLD"]
        impact["current"]["candidateActions"] = []
        self.assertIn("신규 매수를 결정하지 않았습니다", render(0, True))
        self.assertNotIn("현재 보유하지 않은", render(0, True, symbol="other"))

    def test_named_counter_reason_distinguishes_added_and_removed_evidence(self):
        from digital_twin.modules.notifications.domain.rule_notice_checks import _named_counter_reason

        trend = "graph.watchlist.trend_transition.support.v1"
        rate = "graph.macro.rate.rise.confirmed_risk.v1"
        current = {"decisionBrief": {"candidates": [{"ruleId": trend, "action": "BUY", "decisionEffect": "support"}]}}
        def change(owner, other, kind):
            return {"changeKind": kind, "sourceRuleIds": [owner], "evidenceChanges": [
                {"kind": kind, "evidence": [{"evidence": {"ruleId": other}}]}]}

        added = [change(trend, rate, "counter-added"), change(rate, trend, "counter-added")]
        self.assertIn("금리가 주가 하락의 원인으로 확인된 것은 아닙니다", _named_counter_reason(added, current))
        self.assertEqual("", _named_counter_reason(added, {}))
        removed = [change(rate, trend, "counter-removed")]
        self.assertIn("반대되던 ‘주가 상승세’ 신호", _named_counter_reason(removed, {}))

    def test_current_data_survives_producer_queue_and_final_template_without_live_reads(self):
        coverage = {
            "investor": {"observedFields": ["foreignNetVolume", "institutionNetVolume", "individualNetVolume"],
                         "sourceAsOf": "2026-10-15T01:02:00Z", "measurementType": "intraday-estimate"},
            "ccnl": {"observedFields": ["tradeStrength", "buyVolume", "sellVolume", "volume", "tradingValue"],
                     "sourceAsOf": "2026-10-15T01:03:00Z", "sourceTimestampState": "provider-execution"},
            "orderbook": {"observedFields": ["orderbookBidVolume", "orderbookAskVolume"], "sourceAsOf": "2026-10-15T01:01:00Z"},
            "volume": {"values": {"volumeRatio": 1.2}, "sourceAsOf": "2026-10-15T01:03:00Z",
                       "sourceTimestampState": "provider-execution", "measurementScope": "session-cumulative",
                       "ratioBasis": "previous-session-total", "marketSession": "regular", "provider": "fixture",
                       "numeratorVolume": 1100, "denominatorVolume": 1100 / 1.2},
        }
        event = price_event(average_price=90, change_rate=-4, price_change_usable=True, ma5=100, ma20=110, ma60=120,
            foreign_net_volume=-500, institution_net_volume=100, individual_net_volume=0, trade_strength=120,
            buy_volume=600, sell_volume=500, volume=1100, trading_value=105600, volume_ratio=1.2,
            orderbook_bid_volume=400, orderbook_ask_volume=600, market_signal_coverage=coverage)
        frozen = deepcopy(event.metadata)
        job = price_job(event)
        from digital_twin.modules.notifications.infrastructure.mysql_notification_jobs import MySQLNotificationJobStore
        stored = {"text": job.text, "payload_json": json.dumps(MySQLNotificationJobStore.compact_job_payload(job))}
        job = MySQLNotificationJobStore.job_from_row(stored)
        job.context["notificationDetailLevel"] = "concise"
        renderer = NotificationRenderingService(template_renderer=lambda _: "old short template",
            context_enricher=lambda j: j.context.update(currentPrice=99999, tradeStrength=999))
        text = renderer.render(job)
        for value in ("시세 변화", "전일 대비 -4%", "외국인: 순매도 500주", "기관: 순매수 100주",
                      "개인: 순매수·매도 차이 0주", "체결강도 120", "매수 대기 400주", "매도 대기 600주",
                      "누적 거래량 1,100주", "누적 거래대금 105,600원", "시간 보정 추정", "20일 평균 가격",
                      "평균 매입가 90원", "10:02 KST", "10:01 KST", "이번 가격 변동분"):
            self.assertIn(value, text)
        self.assertNotIn("99999", text)
        self.assertNotIn("old short template", text)
        self.assertNotIn("평소 변동 비교", text)
        self.assertEqual(frozen, event.metadata)
        self.assertEqual(frozen["priceCurrentSnapshot"], job.context["priceCurrentSnapshot"])
        self.assertEqual("price-change", job.context["notificationPresentation"]["kind"])
        self.assertEqual(text, job.context["telegramMessage"])
        self.assertNotIn("계산 근거:", text)
        self.assertIn("계산 근거:", job.context["priceCurrentDetailText"])
        from digital_twin.infrastructure.web.adapters.notification_presentation import notification_job_public_payload
        payload = notification_job_public_payload(job, stale_minutes=2,
            include_customer_document=True, include_detail_document=True)
        self.assertIn("계산 근거:", payload["fullText"])
        self.assertIn("외국인: 순매도 500주", payload["fullText"])

    def test_missing_defaults_unsupported_markets_and_stale_flow_keep_distinct_clocks(self):
        event = price_event("watchlist", market="US", currency="USD")
        text = NotificationRenderingService().render(price_job(event))
        for value in ("전일 대비 미확인", "이 시장의 자료 미지원", "체결강도 미제공", "평균 가격 자료 미확인", "보유 없음"):
            self.assertIn(value, text)
        self.assertNotIn("평가 수익률 0%", text)
        self.assertNotIn("평균 가격보다 같음", text)
        missing_holding = NotificationRenderingService().render(price_job(price_event(quantity=0)))
        self.assertIn("보유 수량·매입가 미확인", missing_holding)
        self.assertNotIn("관심 종목", missing_holding)
        stale = price_event(foreign_net_volume=500, market_signal_coverage={"investor": {
            "observedFields": ["foreignNetVolume"], "sourceAsOf": "2026-10-14T05:30:00Z", "freshnessStatus": "stale",
            "measurementType": "daily-final", "rawResponse": {"secret": "never-copy"}}})
        text = NotificationRenderingService().render(price_job(stale))
        self.assertIn("과거 값 참고", text)
        self.assertIn("10/14 14:30 KST", text)
        self.assertNotIn("never-copy", str(stale.metadata["priceCurrentSnapshot"]))

    def test_scope_mismatch_original_replay_and_partial_delivery_preserve_original(self):
        job = price_job(price_event(trade_strength=123))
        renderer = NotificationRenderingService()
        text = renderer.render(job)
        for preserve in ({"notificationReplayPreserveOriginal": True}, {"transportDelivery": {"message": text}}):
            original = deepcopy(job)
            original.context.update(preserve)
            original.context["priceCurrentSnapshot"]["accountId"] = "other"
            self.assertEqual(text, renderer.render(original))
        from digital_twin.modules.notifications.domain.price_current_snapshot import price_current_content
        for field in ("accountId", "symbol", "observedAt"):
            wrong = deepcopy(job.context)
            wrong["priceCurrentSnapshot"][field] = "other"
            self.assertIsNone(price_current_content(wrong, job.account_id, job.context["symbol"]))
        for field in ("symbol", "currency", "source_as_of"):
            wrong = deepcopy(job.context)
            wrong["marketObservation"]["quoteWitness"][field] = "other"
            self.assertIsNone(price_current_content(wrong, job.account_id, job.context["symbol"]))

    def test_legacy_cumulative_path_also_captures_current_data_without_changing_trigger(self):
        from digital_twin.modules.market_data.domain.market_observations import apply_market_observation_outbox_baselines

        monitor = RealtimeMonitor(settings={**SETTINGS, "marketObservationSmartEnabled": "0"})
        predecessor = snapshot(1, 61.41, market="US", currency="USD")
        quiet = snapshot(0, 64.4, market="US", currency="USD")
        accepted = monitor.market_observation_events(predecessor, quiet.to_monitor_state())
        self.assertEqual(1, len(accepted))
        old = apply_market_observation_outbox_baselines(predecessor.to_monitor_state(), accepted)
        latest = snapshot(2, 67.83, market="US", currency="USD", change_rate=5.3260869565, price_change_usable=True)
        events = monitor.market_observation_events(latest, old)
        self.assertEqual(1, len(events))
        event = events[0]
        self.assertFalse(event.metadata["deliveryDeferred"])
        self.assertAlmostEqual(10.4543, event.metadata["marketObservation"]["changePct"])
        self.assertEqual(predecessor.generated_at, event.metadata["marketObservation"]["baselineObservedAt"])
        job = price_job(event)
        text = NotificationRenderingService().render(job)
        content = job.context["notificationContent"]
        self.assertEqual("가격 $67.83 · 전일 대비 +5.33%", content["summary"])
        self.assertIn("직전 알림 등록 기준가 (10/15 10:01 KST) 61.41 USD → 67.83 USD (+10.45%)", text)
        self.assertEqual(1, text.count("+5.33%"))

    def test_quote_without_change_does_not_inherit_the_older_return(self):
        from digital_twin.modules.market_data.domain.market_source_refresh import market_position_from_cache

        prior = snapshot(0, 100, change_rate=10, previous_close=90, price_change_usable=True).positions[0]
        chosen = market_position_from_cache(prior, {"currentPrice": 92, "sourceAsOf": snapshot(1, 92).generated_at})
        self.assertIsNone(chosen.change_rate)
        self.assertFalse(chosen.price_change_usable)
        self.assertEqual(0, chosen.previous_close)
        zero = market_position_from_cache(prior, {"currentPrice": 90, "sourceAsOf": snapshot(1, 90).generated_at,
                                                  "changeRate": 0, "priceChangeUsable": True})
        self.assertEqual(0, zero.change_rate)
        self.assertTrue(zero.price_change_usable)

    def test_price_renderer_rejects_daily_return_using_another_previous_close(self):
        event = price_event(change_rate=5, price_change_usable=True, previous_close=90)
        job = price_job(event)
        self.assertIn("전일 대비 미확인", NotificationRenderingService().render(job))
        self.assertNotIn("전일 대비 +5%", job.context["telegramMessage"])
        self.assertIn("전일 대비 미확인", job.context["priceCurrentDetailText"])

    def test_kis_rate_belongs_to_selected_quote_stage(self):
        from digital_twin.infrastructure.kis_market_signals import KISMarketSignalProvider

        provider = object.__new__(KISMarketSignalProvider)
        prior = snapshot(0, 100, freshness_status="stale").positions[0]
        as_of = snapshot(1, 101).generated_at
        signal = {"currentPrice": 101, "changeRate": 8, "marketSignalCoverage": {
            "price": {"sourceAsOf": as_of, "fields": ["currentPrice", "changeRate"],
                      "values": {"currentPrice": 101, "changeRate": 1}},
            "ccnl": {"values": {"currentPrice": 108, "changeRate": 8}}}}
        selected = provider.merge_position(prior, signal)
        self.assertEqual(101, selected.current_price)
        self.assertEqual(1, selected.change_rate)

    def test_new_frozen_daily_rate_cannot_be_replaced_in_transit(self):
        from digital_twin.infrastructure.web.adapters.notification_presentation import notification_job_public_payload

        job = price_job(price_event(change_rate=-4, price_change_usable=True, previous_close=100))
        for fact in job.context["priceCurrentSnapshot"]["facts"]:
            if fact["id"] == "priceChangeRate":
                fact["value"] = 12
        telegram = NotificationRenderingService().render(job)
        web = notification_job_public_payload(job, stale_minutes=2, include_customer_document=True,
                                              include_detail_document=True)["fullText"]
        for text in (telegram, web):
            self.assertIn("전일 대비 미확인", text)
            self.assertNotIn("+12%", text)

    def test_stale_cumulative_candidate_cannot_pass_newer_quiet_quote(self):
        from digital_twin.modules.market_data.domain.market_observations import market_observation_delivery_admission

        monitor = RealtimeMonitor(settings={**SETTINGS, "marketObservationSmartEnabled": "0"})
        old = snapshot(0, 100)
        candidate = monitor.market_observation_events(snapshot(1, 96), old.to_monitor_state())[0]
        self.assertTrue(market_observation_delivery_admission(candidate, old.to_monitor_state())["accepted"])
        self.assertFalse(market_observation_delivery_admission(candidate, snapshot(2, 100).to_monitor_state())["accepted"])
        candidate.metadata["marketObservation"].pop("baselineQuoteWitness")
        self.assertFalse(market_observation_delivery_admission(candidate, old.to_monitor_state())["accepted"])

    def test_smart_admission_rejects_corrupted_scoped_movement(self):
        from digital_twin.modules.market_data.domain.market_observations import market_observation_delivery_admission

        old = snapshot(0, 100).to_monitor_state()
        _, events = cycle(old, 3, 96)
        event = events[0]
        self.assertTrue(market_observation_delivery_admission(event, old)["accepted"])
        event.metadata["priceMovement"]["anchorPrice"] = 110
        self.assertFalse(market_observation_delivery_admission(event, old)["accepted"])

    def test_legacy_frozen_price_message_remains_readable(self):
        job = price_job(price_event(change_rate=-4, price_change_usable=True))
        packet = job.context["priceCurrentSnapshot"]
        packet["version"] = "price-current-snapshot-v1"
        packet.pop("dailyQuoteEvidence")
        self.assertIn("전일 대비 -4%", NotificationRenderingService().render(job))

    def test_no_cumulative_comparison_across_session_or_missing_clock(self):
        monitor = RealtimeMonitor(settings={**SETTINGS, "marketObservationSmartEnabled": "0"})
        old = snapshot(0, 100)
        for changed in (snapshot(1, 80, market_session="after-hours"),
                        snapshot(1, 80, market_session="post_close"),
                        snapshot(1, 80, market_session="closed_exception"),
                        snapshot(1, 80, market_session="unknown-session"),
                        snapshot(1, 200, source_as_of="2026-10-15"),
                        snapshot(60 * 24 + 1, 200)):
            self.assertFalse(monitor.market_observation_events(changed, old.to_monitor_state()))

    def test_cumulative_alert_does_not_cross_price_adjustment_changes(self):
        monitor = RealtimeMonitor(settings={**SETTINGS, "marketObservationSmartEnabled": "0"})
        old = snapshot(0, 100, price_history_adjustment="unadjusted")
        latest = snapshot(1, 52, price_history_adjustment="provider-adjusted")
        self.assertFalse(monitor.market_observation_events(latest, old.to_monitor_state()))

    def test_share_change_restarts_the_displayed_intraday_range(self):
        from digital_twin.modules.market_data.domain.price_observation_context import advance_price_context
        from digital_twin.modules.market_data.domain.price_observation_windows import advance_paths

        before, _ = cycle({}, 0, 100)
        after = snapshot(3, 50)
        after.external_signals["corporateActions"] = {"TEST": [{"eventType": "spin-off", "officialSource": True,
                                                                  "effectiveAt": snapshot(2, 100).generated_at}]}
        current = after.to_monitor_state()
        _, facts = advance_price_context(current, before, advance_paths(current, before))
        self.assertEqual(50, facts["TEST"]["daily"]["high"])

    def test_both_price_paths_rebase_at_confirmed_share_change(self):
        from datetime import datetime, timedelta

        monitor = RealtimeMonitor(settings={**SETTINGS, "marketObservationRawDeliveryMode": "legacy"})
        old = snapshot(0, 100)
        latest = snapshot(3, 50)
        latest.external_signals["corporateActions"] = {"TEST": {"action": {
            "eventType": "reverse-split", "effectiveAt": old.generated_at.replace("01:00:00", "01:01:00"),
            "sourceAsOf": old.generated_at, "officialSource": True}}}
        self.assertFalse(monitor.market_observation_events(latest, old.to_monitor_state()))
        latest.external_signals["corporateActions"]["TEST"]["action"]["effectiveAt"] = (
            datetime.fromisoformat(latest.generated_at.replace("Z", "+00:00")) + timedelta(days=2)
        ).isoformat()
        self.assertTrue(monitor.market_observation_events(latest, old.to_monitor_state()))

    def test_relation_uses_only_selected_rule_values_and_preserves_full_market_detail(self):
        context = fixture()
        packet = context["relationChangeEvidence"]
        packet["customerEvents"] = [{"sourceRuleIds": ["rule:linked"], "purpose": "hypothesis-evidence", "changeKind": "support-added"}]
        rule = next(r for r in packet["current"]["rules"] if r["id"] == "rule:linked")
        rule["conditions"] = [{"conditionId": "strength", "field": "tradeStrength", "observedValue": 120,
                               "resolvedThreshold": {"value": 110}, "operator": ">=", "matchedByTypeDB": True}]
        next(r for r in packet["previous"]["rules"] if r["id"] == "rule:linked")["conditions"] = [
            {**rule["conditions"][0], "observedValue": 100}]
        frozen = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        sections = {key: rows for key, _, rows in summary["sections"]}
        self.assertIn("체결강도 120 · 기준 110 이상 · 충족 (이전 알림 100)", " ".join(sections["decision-impact"]))
        self.assertNotIn("-15%", " ".join(sections["decision-impact"]))
        self.assertIn("지지 근거 추가", " ".join(sections["changed-rules"]))
        self.assertEqual(frozen, packet)
        text = typedb_observation_telegram_message(context)
        self.assertNotIn("외국인: 순매도", text)
        self.assertIn("외국인: 순매도", context["customerInvestmentDetailText"])

    def test_multiple_trigger_rules_keep_separate_thresholds_for_the_same_measurement(self):
        packet = fixture()["relationChangeEvidence"]
        packet["customerEvents"] = [{"sourceRuleIds": ["a", "b"], "purpose": "hypothesis-evidence", "changeKind": "support-added"}]
        rules = [{"id": rid, "label": label, "conditions": [{"conditionId": "strength", "field": "tradeStrength",
                  "observedValue": 120, "resolvedThreshold": {"value": threshold}, "operator": ">=", "matchedByTypeDB": True}]}
                 for rid, label, threshold in (("a", "체결 회복 조건", 100), ("b", "체결 확대 조건", 115))]
        packet["current"]["rules"] = rules
        packet["previous"]["rules"] = [{**r, "conditions": [{**r["conditions"][0], "observedValue": 95}]} for r in rules]
        summary = compact_rulebox_summary(packet)
        text = "\n".join(row for _, _, rows in summary["sections"] for row in rows)
        self.assertIn("체결 회복 조건 · 체결강도 120 · 기준 100 이상 · 충족 (이전 알림 95)", text)
        self.assertIn("체결 확대 조건 · 체결강도 120 · 기준 115 이상 · 충족 (이전 알림 95)", text)
        # A lifecycle may still reference both rules while only one changed.
        packet["customerEvents"][0]["ruleComparisons"] = [{"ruleId": "b"}]
        summary = compact_rulebox_summary(packet)
        sections = {key: rows for key, _, rows in summary["sections"]}
        self.assertNotIn("체결 회복 조건", " ".join(sections["decision-impact"]))
        self.assertNotIn("체결 회복 조건", " ".join(sections["changed-rules"]))
        self.assertIn("체결 확대 조건", " ".join(sections["changed-rules"]))
        # Removed links retain their original name from the previous receipt.
        packet["current"]["rules"] = [rules[0]]
        packet["customerEvents"][0]["changeKind"] = "support-removed"
        summary = compact_rulebox_summary(packet)
        self.assertIn("체결 확대 조건 · 지지 근거 제외", str(summary["focusContract"]["changedRules"]))


if __name__ == "__main__":
    unittest.main()
