"""Verified observations are independent of execution eligibility."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

from digital_twin.modules.notifications.domain.rule_notice_delivery_value import delivery_value
from digital_twin.modules.notifications.domain.rule_delivery_comparison import rule_delivery_comparison
from digital_twin.modules.notifications.domain.relation_change import relation_change_evidence
from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
from digital_twin.modules.notifications.domain.notifications import NotificationJob
from digital_twin.modules.notifications.infrastructure.mysql_notification_jobs import MySQLNotificationJobStore
from test_typedb_independent_observation import readable_fixture, independent_fixture
from test_rulebox_decision_brief import fixture as policy_fixture
from test_investment_insight_dispatch_service import frozen_notification_claim


def subject(actions=()):
    value = dict(accountId='a', symbol='TEST', worldId='world:a', inferenceGenerationId='g', sourceAboxSnapshotId='abox')
    value['decisionBrief'] = {'judgment': {**value, 'authority': 'typedb-materialized-synthesis',
        'candidateGroups': [{'action': a, 'executionEligible': True, 'supportingRuleIds': ['rule']} for a in actions]}}
    return value


def event(kind='support-added'):
    return {'purpose': 'hypothesis-evidence', 'sourceRuleIds': ['rule'], 'changeKind': kind,
            'parentJobId': 'original', 'intent': {'claimContractId': 'claim', 'claimFingerprint': 'fingerprint'}}


class RuleNoticeDeliveryValueTests(TestCase):
    def test_internal_reactivation_of_the_same_delivered_claim_stays_in_history(self):
        packet = rule_delivery_comparison(readable_fixture(), {})['relationChangeEvidence']
        current = packet['current']
        saved = {**packet['customerEvents'][0], 'changeKind': 'support-added', 'active': True}
        repeat = {**saved, 'changeKind': 'reactivated', 'previousState': 'invalidated',
                  'evidenceChanges': [], 'decisionImpact': {'status': 'unchanged'}}
        for rule in current['rules']:
            if rule['id'] in saved['sourceRuleIds']:
                rule.update(matched=True, evidenceUsableForJudgement=True,
                            claimContract={'ruleFingerprint': 'frozen:' + rule['id']})
        prior = deepcopy(current)
        prior.update(receiptJobId='original', deliveredAt='2026-11-22T04:00:00Z', customerEvents=[saved])
        result = delivery_value(repeat, current, prior)
        self.assertFalse(result['allowed'])
        self.assertEqual('same-reported-rule-after-reactivation', result['reasonCode'])

        # A user who was told the signal stopped needs to receive its return.
        for before in ({}, {**prior, 'worldId': 'other'}, {**prior, 'deliveredAt': ''},
                       {**prior, 'customerEvents': [{**saved, 'changeKind': 'invalidated', 'active': False}]}):
            self.assertTrue(delivery_value(repeat, current, before)['allowed'])
        self.assertTrue(delivery_value({**repeat, 'decisionImpact': {'status': 'changed'}}, current, prior)['allowed'])
        self.assertTrue(delivery_value({**repeat, 'evidenceChanges': [{'kind': 'support-added'}]}, current, prior)['allowed'])
        next(r for r in prior['rules'] if r['id'] in saved['sourceRuleIds'])['claimContract']['ruleFingerprint'] = 'different-release'
        self.assertTrue(delivery_value(repeat, current, prior)['allowed'])

    def test_removed_signal_is_not_described_as_a_market_reversal(self):
        from digital_twin.modules.notifications.domain.relation_notice_focus import evidence_removal_reason
        event = {'changeKind': 'counter-removed', 'evidenceChanges': [{'kind': 'counter-removed', 'evidence': [
            {'change': 'removed', 'evidence': {'ruleId': 'graph.flow.price_up_smart_money_outflow.divergence.v1.current-flow.v3'}}]}]}
        reason = evidence_removal_reason([event], {'proofIdentityVerified': True})
        self.assertIn('외국인·기관 순매도 추정 신호’가 이번 판단에서 빠졌습니다', reason)
        self.assertIn('순매수 전환이나 수급 개선을 확인한 것은 아닙니다', reason)
        self.assertFalse(evidence_removal_reason([{**event, 'symbol': 'OTHER'}],
                         {'proofIdentityVerified': True, 'symbol': 'TEST'}))

    def test_internal_expiry_of_a_still_reported_rule_does_not_create_a_new_alert(self):
        context = readable_fixture()
        relation = context["ontologyRelationContext"]
        relation["graphStoreInference"]["traces"][0]["claimContract"] = deepcopy(
            relation["hypothesisSet"]["hypotheses"][0]["claimContract"]
        )
        original = rule_delivery_comparison(context, {})["relationChangeEvidence"]
        receipt = deepcopy(original["current"])
        receipt.update(receiptJobId="original", deliveredAt="2026-11-22T04:00:00Z")
        rule = next(r for r in receipt["rules"] if r["id"] == "rule:linked")
        rule["evidenceUsableForJudgement"] = True
        transition = relation["hypothesisLifecycle"]["transitions"][0]
        transition.update(previousState="expired", transitionId="internal-reactivation")
        for stage in ("publication", "admission", "dispatch-receipt-lock"):
            result = rule_delivery_comparison(context, receipt, stage=stage)["relationChangeEvidence"]
            self.assertFalse(result["eligible"], stage)
            self.assertEqual("same-reported-rule-after-expiry",
                             result["historyOnlyEvents"][0]["deliveryValue"]["reasonCode"])

        for changed in ({"matched": False}, {"referenceOnly": True}, {"nativeProof": False},
                        {"claimContract": {}}, {"id": "another-rule"}):
            with self.subTest(changed=changed):
                prior = {**receipt, "rules": [{**rule, **changed}]}
                self.assertTrue(rule_delivery_comparison(context, prior)["relationChangeEvidence"]["eligible"])
        transition["previousState"] = "invalidated"
        self.assertTrue(rule_delivery_comparison(context, receipt)["relationChangeEvidence"]["eligible"])

    def test_successful_observation_receipt_consumes_meaning_not_polling_clock(self):
        from digital_twin.modules.notifications.domain.relation_follow_up import delivery_snapshot
        context = readable_fixture()
        packet = rule_delivery_comparison(context, {})['relationChangeEvidence']
        receipt = delivery_snapshot(packet, 'delivered-observation', packet['current']['accountId'])
        receipt.update(receiptJobId='delivered-observation', deliveredAt='2026-11-14T01:00:00Z')
        transition = context['ontologyRelationContext']['hypothesisLifecycle']['transitions'][0]
        transition.update(transitionId='another-poll', occurredAt='2026-11-14T01:05:00Z')
        for stage in ['publication', 'admission', 'dispatch-receipt-lock']:
            repeated = rule_delivery_comparison(context, receipt, stage=stage)['relationChangeEvidence']
            self.assertFalse(repeated['eligible'], stage)
            self.assertFalse(repeated['customerEvents'])

    def test_verified_observations_can_deliver_without_promoting_execution_qualification(self):
        for qualification in ['shadow', 'observed', 'limited-active', 'quarantined', 'unknown', 'active']:
            context = readable_fixture()
            context['ontologyRelationContext']['hypothesisSet']['hypotheses'][0]['qualification']['status'] = qualification
            frozen = deepcopy(context)
            for stage in ['publication', 'admission', 'dispatch-receipt-lock']:
                packet = rule_delivery_comparison(context, {}, stage=stage)['relationChangeEvidence']
                self.assertEqual(qualification not in {'quarantined', 'unknown'}, packet['eligible'], (qualification, stage))
                if packet['eligible']:
                    value = packet['customerEvents'][0]['deliveryValue']
                    self.assertTrue(value['observationOnly'])
                    self.assertFalse(value['executionAuthorized'])
                    self.assertEqual('verified-observation-change', value['reasonCode'])
                else:
                    self.assertTrue(packet['historyOnlyEvents'])
            self.assertEqual(frozen, context, 'policy cannot consume a receipt or rewrite qualification')
        result, queue, handoff, case = independent_fixture(qualified=False)
        self.assertEqual(1, result['typedbPublishedCount'])
        self.assertEqual(0, result['aiQueuedCount'])
        self.assertTrue(queue.jobs)
        self.assertFalse(handoff.events)
        self.assertEqual('PUBLISH_TYPEDB', case.inference_dispatch_decision.route)
        self.assertFalse(case.synthesis.execution_eligible_hypothesis_ids)

    def test_observation_requires_exact_proof_scope_and_does_not_bypass_receipt_novelty(self):
        packet = rule_delivery_comparison(readable_fixture(), {})['relationChangeEvidence']
        original = packet['customerEvents'][0]
        for key in ['accountId', 'symbol', 'worldId', 'inferenceGenerationId', 'sourceAboxSnapshotId']:
            changed = {**original, key: 'wrong'}
            self.assertFalse(delivery_value(changed, packet['current'], {})['allowed'])
        for change in [{'eligible': False}, {'reasonCode': 'same-customer-meaning'}, {'intent': {}},
                       {'changeKind': 'counter-added'}, {'evidenceUse': {'qualification': 'quarantined'}}]:
            self.assertFalse(delivery_value({**original, **change}, packet['current'], {})['allowed'])
        self.assertFalse(delivery_value(original, {**packet['current'], 'proofIdentityVerified': False}, {})['allowed'])
        self.assertFalse(delivery_value(original, {**packet['current'], 'rules': []}, {})['allowed'])

    def test_same_pending_entry_with_new_support_stays_in_history(self):
        from digital_twin.modules.notifications.domain.investment_notice_signal import relation_signal_presentation
        from digital_twin.modules.notifications.domain.relation_notice_focus import SCOPE

        packet = rule_delivery_comparison(readable_fixture(), {})['relationChangeEvidence']
        current, notice = packet['current'], packet['customerEvents'][0]
        rid = notice['sourceRuleIds'][0]
        scope = {k: current[k] for k in SCOPE}
        subject_scope = {**scope, 'inferenceGenerationId': 'another-generation', 'sourceAboxSnapshotId': 'another-abox'}

        def brief(identity, rule_id):
            group = {'action': 'BUY', 'supportingRuleIds': [rule_id], 'executionEligible': False}
            plan = {**identity, 'version': 'native-response-plan-v2', 'authority': 'typedb-materialized-synthesis',
                    'pendingCandidates': [{**group, 'pendingReason': 'execution-qualification-pending'}]}
            return {**identity, 'authority': 'typedb-materialized-decision-effects', 'candidateActions': ['BUY'],
                    'action': 'NO_ACTION', 'finalActionSelected': False, 'judgment': {**identity,
                        'authority': 'typedb-materialized-synthesis', 'candidateGroups': [group], 'responsePlan': plan},
                    'candidates': [{'ruleId': rule_id, 'action': 'BUY', 'evidenceRole': 'support',
                                    'decisionEffect': 'support', 'executionEligible': False}]}

        current['facts'] = [r for r in current['facts'] if r['id'] != 'quantity'] + [{'id': 'quantity', 'value': 0}]
        current['decisionBrief'] = brief(scope, rid)
        receipt = {**deepcopy(current), **subject_scope, 'receiptJobId': 'previous', 'deliveredAt': '2026-11-14T01:00:00Z',
                   'decisionBrief': brief(subject_scope, 'earlier-support-rule')}
        notice.update(decisionImpact={'status': 'unchanged'}, changeKind='reactivated')
        original_receipt = deepcopy(receipt)
        value = delivery_value(notice, current, receipt)
        self.assertFalse(value['allowed'])
        self.assertEqual('unchanged-pending-watchlist-entry', value['reasonCode'])
        self.assertEqual(original_receipt, receipt)
        self.assertIn('최종 판단: 신규 매수 보류', relation_signal_presentation(packet, scope['accountId'], scope['symbol'])[1])

        self.assertTrue(delivery_value(notice, current, {**receipt, 'deliveredAt': ''})['allowed'])
        self.assertTrue(delivery_value(notice, current, {**receipt, 'worldId': 'another-world'})['allowed'])
        earlier = {**notice, 'changeKind': 'invalidated'}
        self.assertTrue(delivery_value(notice, current, {**receipt, 'customerEvents': [earlier]})['allowed'])
        next_notice = {**notice, 'decisionImpact': {'status': 'changed'}}
        self.assertTrue(delivery_value(next_notice, current, receipt)['allowed'])
        for risk in ('risk', 'context'):
            current['decisionBrief']['candidates'][0]['evidenceRole'] = risk
            self.assertTrue(delivery_value(notice, current, receipt)['allowed'])
        current['decisionBrief']['candidates'][0]['evidenceRole'] = 'support'
        current['decisionBrief']['judgment']['candidateGroups'][0]['executionEligible'] = True
        self.assertEqual('eligible-response-changed', delivery_value(notice, current, receipt)['reasonCode'])

    def test_only_native_new_eligible_actions_authorize_a_positive_hypothesis_notice(self):
        old, new = subject(), subject(['TRIM'])
        self.assertTrue(delivery_value(event(), new, old)['allowed'])
        self.assertTrue(delivery_value(event(), new, new)['allowed'], 'an unsent draft cannot consume first delivery')
        receipt = {**new, 'receiptJobId': 'original', 'deliveredAt': '2026-10-23T01:00:00Z'}
        self.assertFalse(delivery_value(event(), new, receipt)['allowed'])
        other_rule = deepcopy(receipt)
        other_rule['decisionBrief']['judgment']['candidateGroups'][0]['supportingRuleIds'] = ['other-rule']
        self.assertFalse(delivery_value(event(), new, other_rule)['allowed'], 'a new supporting rule alone is not a new action')
        for mutation in ['pending', 'blocked', 'scope', 'authority', 'unrelated']:
            changed = deepcopy(new); judgment = changed['decisionBrief']['judgment']
            if mutation == 'pending': judgment['candidateGroups'][0]['executionEligible'] = False
            elif mutation == 'blocked': judgment['blockedActions'] = ['TRIM']
            elif mutation == 'scope': judgment['symbol'] = 'OTHER'
            elif mutation == 'authority': judgment['authority'] = 'invented'
            else: judgment['candidateGroups'][0]['supportingRuleIds'] = ['unrelated']
            self.assertFalse(delivery_value(event(), changed, old)['allowed'], mutation)

    def test_withdrawal_and_counter_evidence_require_a_scoped_successful_receipt(self):
        current, previous = subject(), subject(['TRIM'])
        self.assertFalse(delivery_value(event(), current, previous)['allowed'])
        previous.update(receiptJobId='original', deliveredAt='2026-10-23T01:00:00Z')
        previous['customerEvents'] = [event()]
        self.assertTrue(delivery_value(event(), current, previous)['allowed'])
        for kind in ['invalidated', 'counter-added', 'support-removed', 'mixed-evidence']:
            notice = event(kind); notice['evidenceChanges'] = [{'kind': 'counter-added'}]
            self.assertTrue(delivery_value(notice, current, previous)['allowed'])
            for key in ['accountId', 'symbol', 'worldId', 'deliveredAt']:
                wrong = {**previous, key: ''}
                self.assertFalse(delivery_value(notice, current, wrong)['allowed'], (kind, key))
        self.assertFalse(delivery_value(event('invalidated'), current, {})['allowed'])

    def test_prior_root_must_belong_to_the_same_claim(self):
        current, previous = subject(), subject()
        previous.update(receiptJobId='latest', deliveredAt='2026-10-23T01:00:00Z', notificationIntentContinuity={
            'intent': {'rootJobId': 'original', 'purpose': 'hypothesis-evidence', 'intent': event()['intent']}})
        self.assertTrue(delivery_value(event('invalidated'), current, previous)['allowed'])
        previous['notificationIntentContinuity']['intent']['intent'] = {'claimContractId': 'other'}
        self.assertFalse(delivery_value(event('invalidated'), current, previous)['allowed'])
        previous['receiptJobId'] = 'original'
        self.assertFalse(delivery_value(event('invalidated'), current, previous)['allowed'])

    def test_policy_strategy_context_and_outcome_keep_their_own_delivery_contracts(self):
        for extra in [{'purpose': 'management-policy'}, {'purpose': 'execution-constraint'},
                      {'purpose': 'context-evidence'}, {'strategyPhases': ['entry']},
                      {'strategyPhases': ['invalidation']}, {'outcome': {'outcomeId': 'result'}}]:
            self.assertTrue(delivery_value({**event(), **extra}, subject(), {})['allowed'])
        context = policy_fixture()
        context['ontologyRelationContext']['matchedRules'][0]['claimContract'] = frozen_notification_claim('rule:policy', 'risk-invariant')
        result = rule_delivery_comparison(context, {})['relationChangeEvidence']
        self.assertTrue(result['eligible'])
        self.assertTrue(result['customerEvents'])
        self.assertTrue(any(e['purpose'] == 'management-policy' for e in result['customerEvents']))

    def test_receipt_locked_transport_rejects_already_queued_observation(self):
        context = readable_fixture()
        context['ontologyRelationContext']['hypothesisSet']['hypotheses'][0]['qualification']['status'] = 'quarantined'
        job = NotificationJob.create('queued before the policy change', message_type='investmentInsight', context=context)
        store = object.__new__(MySQLNotificationJobStore)
        store.connect = Mock(); store.connect.return_value.__enter__ = Mock(return_value=Mock())
        store.connect.return_value.__exit__ = Mock(return_value=False)
        store.relation_delivery_snapshot_with_connection = Mock(return_value={})
        store.rule_for_connection = Mock()
        result = store.recheck_delivery_cadence(job)
        self.assertFalse(result['allowed'])
        self.assertEqual('hypothesis_evidence_history_only', result['suppressionReason'])
        store.rule_for_connection.assert_not_called()
        self.assertTrue(job.context['relationChangeEvidence']['historyOnlyEvents'])

    def test_pretransport_check_does_not_request_new_data_for_a_value_exclusion(self):
        from digital_twin.modules.notifications.application.notification_service import NotificationQueueRunner
        context = readable_fixture()
        context['ontologyRelationContext']['hypothesisSet']['hypotheses'][0]['qualification']['status'] = 'quarantined'
        job = NotificationJob.create('queued', message_type='investmentInsight', context=context)
        runner = NotificationQueueRunner(Mock(), Mock(), Mock())
        runner.request_fresh_data_recheck = Mock()
        self.assertFalse(runner.apply_dispatch_freshness_gate(job, 'dispatch'))
        self.assertEqual('hypothesis_evidence_history_only', job.context['deliverySuppressionReason'])
        runner.request_fresh_data_recheck.assert_not_called()

    def test_summary_prioritizes_evidence_removal_and_shows_only_changed_decision_impact(self):
        packet = relation_change_evidence(readable_fixture())
        current = packet['current']; judgment = {k: current[k] for k in
            ('accountId', 'symbol', 'worldId', 'inferenceGenerationId', 'sourceAboxSnapshotId')}
        response = {'ruleId': 'policy', 'label': '손실 구간의 추가매수를 중단', 'observedValue': -6.37,
                    'targetValue': 0, 'objective': {'field': 'profitLossRate', 'operator': '>='}}
        composition = {**judgment, 'version': 'native-evidence-composition-v1',
                       'authority': 'typedb-materialized-synthesis',
                       'compositions': [{'code': 'LOSS_POLICY_WITH_SUPPORT', 'policyRuleId': 'policy',
                                         'label': '추가매수 제한은 유지됩니다.'},
                                        {'code': 'OPPOSING_MARKET_EVIDENCE',
                                         'label': '회복·상승 조건과 약화·하락 조건이 함께 확인됐습니다.'}],
                       'relationships': [{'opposingDirections': True, 'differentHorizons': True}]}
        judgment.update(authority='typedb-materialized-synthesis', managementDecision={'responses': [response]},
                        evidenceComposition=composition)
        current['decisionBrief']['judgment'] = judgment
        packet['policyLifecycle'] = {'decisionImpact': {'status': 'maintained', 'remainingResponses': [response]}}
        change = {**event('counter-removed'), 'hypothesis': {'qualification': {'status': 'shadow'}}}
        change['decisionImpact'] = {'status': 'unchanged'}
        packet['customerEvents'] = [change]
        result = compact_rulebox_summary(packet)
        sections = {key: ' '.join(rows) for key, _, rows in result['sections']}
        self.assertIn('판단을 보류', result['lead'])
        self.assertIn('이전 판단에서 주의하던 조건 일부가 이번 비교에서 빠졌습니다', sections['notification-purpose'])
        self.assertIn('시장 상황이 좋아졌는지는 새 자료에서 확인해야 합니다', sections['notification-purpose'])
        self.assertIn('새로 정해진 매매 대응은 없습니다', sections['decision-basis'])
        for repeated in ('검증 중인 관찰', '추가매수를 중단', '추가매수 제한은 유지', '회복·상승 조건과 약화·하락'):
            self.assertNotIn(repeated, ' '.join(sections.values()))
        self.assertNotIn('0%', sections['next-check-contract'])
        self.assertNotIn('해제 기준', sections['decision-impact'])
        self.assertNotIn('계좌 관리:', sections['decision-impact'])

        change['decisionImpact'] = {'status': 'changed',
            'previous': {'blockedActions': ['ADD'], 'candidateActions': ['BUY', 'HOLD']},
            'current': {'blockedActions': ['ADD'], 'candidateActions': ['BUY']}}
        result = compact_rulebox_summary(packet)
        basis = next(rows[0] for key, _, rows in result['sections'] if key == 'decision-basis')
        self.assertIn('보유 유지 후보가 이번 검토 대상에서 빠졌습니다.', basis)
        self.assertNotIn('신규 매수', basis)
        self.assertNotIn('추가매수', basis)
