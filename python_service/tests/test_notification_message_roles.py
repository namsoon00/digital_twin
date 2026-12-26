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

        packet = {"current": snapshot("2", [], "NO_ACTION"), "previous": snapshot("1", ["BUY"], "NO_ACTION"),
                  "baselineAvailable": True, "customerEvents": [{**event, "changeKind": "reactivated",
                      "ruleComparisons": [{"ruleId": "recovery", "comparison": "verified"}]}]}
        current = packet["current"]
        current["rules"] = [{"id": "recovery", "matched": True, "evidenceUsableForJudgement": True,
                             "nativeProof": True}]
        current["decisionBrief"]["unavailableCandidates"] = [{"action": "BUY", "ruleId": "recovery",
            "decisionEffect": "support", "exclusionReasons": ["outside-allowed-actions"],
            "eligibility": {"status": "eligible", "freshnessStatus": "fresh", "evidenceUsableForJudgement": True}}]
        original = deepcopy(packet)
        change = investment_notice_change(packet)
        self.assertIn("시장 조건은 충족했지만", change["lead"])
        self.assertIn("검토 범위에는 신규 매수가 포함되지 않아 이전 후보에서 제외됐습니다", change["lead"])
        self.assertEqual([], change["currentCandidates"])
        self.assertEqual("NO_ACTION", change["finalAction"])
        self.assertEqual(packet, original)
        for invalid in ("unverified", "stale", "blocked"):
            altered = deepcopy(packet)
            if invalid == "unverified":
                altered["customerEvents"][0]["ruleComparisons"][0]["comparison"] = "unverified"
            elif invalid == "stale":
                altered["current"]["decisionBrief"]["unavailableCandidates"][0]["eligibility"]["freshnessStatus"] = "stale"
            else:
                altered["current"]["decisionBrief"]["unavailableCandidates"][0]["exclusionReasons"].append("blocked-action")
            self.assertNotIn("시장 조건은 충족했지만", investment_notice_change(altered)["lead"])

        packet["current"] = snapshot("2", ["TRIM"], "NO_ACTION")
        packet["current"]["facts"][0]["value"] = 5
        packet["previous"] = snapshot("1", ["HOLD"], "HOLD")
        self.assertEqual(investment_notice_change(packet)["title"], "매매 판단 보류")
        from digital_twin.modules.notifications.domain.rule_notice_check_title import rule_notice_check_title
        switched = {**packet, "current": snapshot("2", ["HOLD"], "NO_ACTION"),
                    "previous": snapshot("1", ["TRIM"], "NO_ACTION")}
        for side in ("current", "previous"):
            switched[side]["facts"][0]["value"] = 5
        change = investment_notice_change(switched)
        self.assertEqual("일부 축소 → 보유 유지 검토 후보 변경", change["title"])
        self.assertTrue(change["materialChange"])
        display = {"decisionChange": change, "sections": [("next-check-contract", "다음 확인", ["주가가 더 하락하는지 확인합니다."])]}
        self.assertEqual(change["title"], rule_notice_check_title(display, switched))
        display["observedChangeTitle"] = "주가 하락 기준 충족"
        self.assertEqual("주가 하락 기준 충족", rule_notice_check_title(display, switched))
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

    def test_internal_hold_is_not_a_position_change_for_an_unheld_watchlist_subject(self):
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
        impact["previous"]["candidateActions"] = []
        impact["current"]["candidateActions"] = ["HOLD"]
        self.assertNotIn("보유 유지", render(0, True))
        self.assertIn("보유 유지", render(2, True))

    def test_unmeasured_watchlist_removal_leads_with_what_changed_not_a_trade(self):
        from digital_twin.modules.notifications.domain.notifications import NotificationJob
        from digital_twin.modules.notifications.domain.relation_notice_focus import SCOPE

        context = fixture()
        packet = context["relationChangeEvidence"]
        current = packet["current"]
        scope = {k: current[k] for k in SCOPE}
        rule_id = "graph.watchlist.temporal.recovery_entry.v1"
        facts = {row["id"]: row for row in current["facts"]}
        for name, value in (("source", "watchlist"), ("quantity", 0)):
            if name in facts:
                facts[name]["value"] = value
            else:
                current["facts"].append({"id": name, "value": value})
        current["decisionBrief"].update(candidateActions=["HOLD"], finalActionSelected=False, action="NO_ACTION")
        packet["baselineAvailable"] = False
        packet["customerEvents"] = [{**scope, "eventId": "removed-support", "purpose": "hypothesis-evidence",
            "eligible": True, "changeKind": "support-removed", "sourceRuleIds": ["rule:linked"],
            "ruleComparisons": [{"ruleId": rule_id, "comparison": "verified"}],
            "evidenceChanges": [{"kind": "support-removed", "evidence": [
                {"change": "removed", "evidence": {"ruleId": rule_id, "label": "기간 회복/매집 → 진입 관찰 추론"}}]}],
            "decisionImpact": {"status": "changed", "previous": {"candidateActions": []},
                               "current": {"candidateActions": ["HOLD"], "finalActionSelected": False}},
            "nextCheck": {"condition": "회복했던 가격대 아래로 다시 내려가는지"}}]
        original = deepcopy(packet)
        job = NotificationJob.create("", message_type="investmentInsight", account_id=scope["accountId"], context=context)
        text = NotificationRenderingService().render(job)
        self.assertIn("저점 이후 주가 회복 근거가 빠졌습니다", text.splitlines()[0])
        for expected in ("매매 검토 후보: 없음", "최종 판단: 매수·매도 결정 없음", "신호가 실제로 약해졌는지는 확인되지 않았습니다",
                         "실제 비교값과 기준을 확인할 수 없습니다", "저점 이후 주가 회복:", "규칙 결과: 이번 판단에서 빠짐"):
            self.assertIn(expected, text)
        for hidden in ("매집", "새 검토 대상은 보유 유지", "서로 반대되는 근거"):
            self.assertNotIn(hidden, text)
        self.assertEqual("partial", job.context["finalRuleEvidenceQuality"]["status"])
        self.assertEqual(original, job.context["relationChangeEvidence"])
        for condition in ("buy-candidate", "buy-restriction", "unverified-comparison", "held-stock", "saved-measurement"):
            altered = deepcopy(original)
            brief = altered["current"]["decisionBrief"]
            if condition == "buy-candidate":
                brief["candidateActions"] = ["BUY"]
            elif condition == "buy-restriction":
                brief["blockedActions"] = ["BUY"]
            elif condition == "unverified-comparison":
                altered["customerEvents"][0]["ruleComparisons"][0]["comparison"] = "unverified"
            elif condition == "saved-measurement":
                altered["current"]["rules"].append({"id": rule_id, "conditions": [
                    {"conditionId": "mean", "field": "ma20Distance", "operator": ">=", "observedValue": 1.5,
                     "resolvedThreshold": {"value": 0}, "matchedByTypeDB": True}]})
            else:
                next(f for f in altered["current"]["facts"] if f["id"] == "quantity")["value"] = 3
            self.assertNotEqual("저점 이후 주가 회복 근거가 빠졌습니다", compact_rulebox_summary(altered)["checkTitle"], condition)

    def test_heading_checks_the_verified_threshold_of_the_changed_rule(self):
        from digital_twin.modules.notifications.domain.rule_notice_check_title import rule_notice_check_title

        scope = dict(accountId="acct", symbol="TEST", worldId="world", inferenceGenerationId="gen",
                     sourceAboxSnapshotId="abox")
        condition = dict(field="tradeStrength", operator=">=", observedValue=120,
                         resolvedThreshold={"value": 115}, matchedByTypeDB=True)
        packet = {"current": {**scope, "proofIdentityVerified": True, "rules": [
            {"id": "unchanged", "nativeProof": True, "conditions": [{**condition, "resolvedThreshold": {"value": 90}}]},
            {"id": "changed", "nativeProof": True, "conditions": [condition]},
        ]}, "customerEvents": [{**scope, "sourceRuleIds": ["changed"], "changeKind": "observed"}]}
        summary = {"sections": [("next-check-contract", "다음 확인", ["새 자료에서 기준을 다시 확인합니다."])]}
        self.assertEqual("체결강도가 115 이상인지 확인하세요", rule_notice_check_title(summary, packet))
        packet["customerEvents"][0]["accountId"] = "other"
        self.assertNotIn("115", rule_notice_check_title(summary, packet))

    def test_confirmed_addition_headings_describe_observations_not_future_checks(self):
        from digital_twin.modules.notifications.domain.rule_notice_check_title import rule_notice_check_title

        scope = dict(accountId="acct", symbol="TEST", worldId="world", inferenceGenerationId="gen",
                     sourceAboxSnapshotId="abox")
        rule = {"id": "rule", "nativeProof": True, "matched": True, "evidenceUsableForJudgement": True}
        event = {**scope, "sourceRuleIds": ["rule"], "ruleComparisons": [{"ruleId": "rule", "comparison": "verified"}]}
        group = {"ruleId": "rule", "trigger": True, "title": "가격 흐름", "values": ["20일 구간 후반 주가 0.32% 상승 · 기준 상승 · 충족"],
                 "checks": ["다음 시세에서도 20일 구간 후반 주가가 상승하는지 확인합니다."]}
        packet = {"current": {**scope, "proofIdentityVerified": True, "rules": [rule]}, "customerEvents": [event]}
        summary = {"sections": [], "ruleChecks": [group]}
        for kind, state, label in (("support-added", "지지 근거 추가", "새 지지 근거 확인"),
                                   ("observed", "처음 확인", "새 조건 확인"),
                                   ("counter-added", "반대 근거 추가", "반대 근거 확인")):
            event["changeKind"], group["state"] = kind, state
            self.assertEqual(label + " · " + group["values"][0], rule_notice_check_title(summary, packet))
        event["changeKind"], group["state"] = "support-added", "지지 근거 추가"
        changed = {**summary, "decisionChange": {"materialChange": True, "title": "신규 매수 후보 변경"}}
        self.assertEqual("신규 매수 후보 변경", rule_notice_check_title(changed, packet))
        event["ruleComparisons"][0]["comparison"] = "unverified"
        self.assertNotIn("새 지지 근거 확인", rule_notice_check_title(summary, packet))

        # Two independently proven rules in a reactivation describe a fact
        # already observed, not a future check of one arbitrary threshold.
        event["changeKind"] = "reactivated"
        event["sourceRuleIds"].append("second")
        event["ruleComparisons"] = [{"ruleId": rid, "comparison": "verified"} for rid in ("rule", "second")]
        packet["current"]["rules"].append({**rule, "id": "second"})
        group["state"] = "조건 충족"
        summary["ruleChecks"].append({**group, "ruleId": "second", "title": "가격 회복"})
        self.assertEqual("투자 근거 2개 재확인", rule_notice_check_title(summary, packet))
        event["ruleComparisons"][1]["comparison"] = "unverified"
        self.assertNotEqual("투자 근거 2개 재확인", rule_notice_check_title(summary, packet))

        event["sourceRuleIds"] = ["rule"]
        event["ruleComparisons"] = [{"ruleId": "rule", "comparison": "verified"}]
        group.update(observedTitle="체결강도 120 · 기준 충족", showsCrossing=True)
        packet["customerEvents"].append({**scope, "changeKind": "support-removed", "sourceRuleIds": ["second"],
            "ruleComparisons": [{"ruleId": "second", "comparison": "verified"}]})
        summary["ruleChecks"][1].update(state="지지 근거 제외", values=[])
        self.assertEqual("체결강도 120 · 기준 충족", rule_notice_check_title(summary, packet))
        event["ruleComparisons"][0]["comparison"] = "unverified"
        self.assertNotEqual("체결강도 120 · 기준 충족", rule_notice_check_title(summary, packet))

    def test_named_counter_reason_distinguishes_added_and_removed_evidence(self):
        from digital_twin.modules.notifications.domain.rule_notice_checks import _named_counter_reason

        trend = "graph.watchlist.trend_transition.support.v1"
        rate = "graph.macro.rate.rise.confirmed_risk.v1"
        current = {"decisionBrief": {"candidates": [{"ruleId": trend, "action": "BUY", "decisionEffect": "support"}]}}
        def change(owner, other, kind):
            return {"changeKind": kind, "sourceRuleIds": [owner], "evidenceChanges": [
                {"kind": kind, "evidence": [{"evidence": {"ruleId": other}}]}]}

        added = [change(trend, rate, "counter-added"), change(rate, trend, "counter-added")]
        self.assertIn("‘금리 상승과 주가 하락’이 함께 확인돼", _named_counter_reason(added, current))
        self.assertEqual("", _named_counter_reason(added, {}))
        removed = [change(rate, trend, "counter-removed")]
        self.assertIn("‘주가 상승세’ 신호가 이번 판단에서 빠졌습니다", _named_counter_reason(removed, {}))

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

    def test_quote_does_not_retimestamp_older_flows_or_merge_unverified_totals(self):
        from digital_twin.modules.notifications.domain.observation_market_snapshot import market_snapshot_sections
        snapshot = {"market": "KR", "observedAt": "2026-12-24T00:15:47Z",
                    "facts": [{"id": "volume", "value": 300}, {"id": "tradingValue", "value": 100000},
                              {"id": "foreignNetVolume", "value": -800}],
                    "marketSignalCoverage": {
                        "investor": {"sourceAsOf": "2026-12-23T14:30:00+09:00", "measurementType": "intraday-estimate"},
                        "ccnl": {"sourceAsOf": "2026-12-24T00:15:47Z"}}}

        def render():
            return " ".join(line for _, _, lines in market_snapshot_sections(snapshot) for line in lines)

        before = render()
        self.assertIn("시세 날짜보다 앞선 수급 자료", before)
        self.assertIn("순매도 800주", before)
        self.assertIn("두 값의 집계 시각이 같은지는 확인되지 않았습니다", before)
        snapshot["marketSignalCoverage"]["investor"]["sourceAsOf"] = "2026-12-23T23:59:00Z"
        snapshot["marketSignalCoverage"]["ccnl"]["observedFields"] = ["volume", "tradingValue"]
        after = render()
        self.assertNotIn("앞선 수급 자료", after)
        self.assertNotIn("두 값의 집계 시각", after)
        self.assertIn("거래 기준 12/24 09:15 KST", after)
        snapshot["facts"].append({"id": "volumeRatioNumerator", "value": 298})
        self.assertIn("두 값의 집계 시각", render())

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
        self.assertIn("직전 시세 알림에 기록한 가격 (10/15 10:01 KST) 61.41 USD → 67.83 USD (+10.45%)", text)
        self.assertEqual(1, text.count("+5.33%"))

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
        self.assertIn("판단에 쓰인 조건 추가", " ".join(sections["changed-rules"]))
        self.assertEqual(frozen, packet)
        text = typedb_observation_telegram_message(context)
        self.assertIn(summary["checkTitle"], text.splitlines()[0])
        self.assertTrue(summary["checkTitle"].endswith("확인하세요"))
        self.assertIn(summary["checkTitle"], context["customerInvestmentDetailDocument"]["headline"])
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
        self.assertIn("체결 확대 조건 · 이번 판단에서 빠짐", str(summary["focusContract"]["changedRules"]))


if __name__ == "__main__":
    unittest.main()
