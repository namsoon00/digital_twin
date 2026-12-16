"""Independent delivery and readable, source-clocked graph observations."""

from copy import deepcopy
from contextlib import nullcontext
from dataclasses import replace
import unittest
from unittest.mock import Mock

from test_investment_insight_dispatch_service import (
    subject_case, context_observation, alert, FakeOrchestrator, FakeIngress,
    FakeNotificationQueue, FakeAIHandoff, frozen_notification_claim,
)
from digital_twin.modules.decisions.application.investment_insight_dispatch_service import InvestmentInsightDispatchService
from digital_twin.modules.decisions.domain.investment_reasoning import PUBLISH_TYPEDB, ARCHIVE
from digital_twin.modules.notifications.domain.typedb_publication import independent_typedb_publication
from digital_twin.modules.notifications.domain.context_observation_notifications import typedb_context_observation_contract, context_observation_delivery_decision
from digital_twin.modules.notifications.domain.relation_change import relation_change_evidence
from digital_twin.modules.notifications.application.typedb_observation_message import typedb_observation_telegram_message
from digital_twin.modules.read_models.contracts import customer_investment_document_from_dict, customer_investment_document_quality
from digital_twin.infrastructure.transactions.ai_control_publication import AIControlPublication
from digital_twin.modules.notifications.domain.delivery_suppression import NotificationDeliverySuppressed
from digital_twin.modules.notifications.domain.notification_delivery_explanation import (
    build_customer_delivery_explanation, validate_customer_delivery_explanation,
)
from digital_twin.modules.notifications.application.notification_service import NotificationQueueRunner


def independent_fixture(queue=None, material=True, account_id="main", data_change=False, reassessment=False, source_clock=None, qualified=True, source_evaluation_recorder=None, retry=False, delivered_data_evidence=True):
    case = subject_case("subject:independent", action_authority="originate", eligible=("hypothesis:fixture",), outcome="READY")
    case.account_id = account_id
    case.synthesis = replace(case.synthesis, account_id=account_id)
    case.candidate_set = replace(case.candidate_set, account_id=account_id)
    if not qualified:
        case.synthesis = replace(case.synthesis, execution_eligible_hypothesis_ids=(), disposition_code="HYPOTHESIS_QUALIFICATION_PENDING")
        case.candidate_set = replace(case.candidate_set, execution_eligible_hypothesis_ids=(), disposition_code="HYPOTHESIS_QUALIFICATION_PENDING")
    context = context_observation(case)
    relation = context["ontologyRelationContext"]
    context["accountId"] = account_id
    relation["worldId"] = "world:fixture"
    basis = {"owner": "market-hypothesis", "ruleKind": "predictive", "decisionEligibility": "action-candidate", "requiresHypothesis": True}
    for row in [*relation["activeRules"], *relation["matchedRules"], *relation["graphStoreInference"]["relations"], *relation["graphStoreInference"]["traces"]]:
        row["knowledgeBasis"] = dict(basis)
        row.update(candidateAction="TRIM", decision_effect="constrain", relation_type="HAS_INFERRED_RISK")
        if source_clock:
            for condition in row.get("matchedConditions") or []:
                condition.update(observedAt=source_clock, freshnessRequired=True, maxAgeMinutes=10,
                                 freshnessStatus="fresh", judgementEvidenceUsable=True)
    rule_id = relation['activeRules'][0]['ruleId']
    relation['hypothesisSet']['hypotheses'][0]['claimContract'] = frozen_notification_claim(rule_id)
    if not qualified:
        relation['hypothesisSet']['hypotheses'][0]['qualification'] = {'status': 'shadow'}
    relation['actionEnvelope'] = {'inferenceEligibilityAssessments': [{
        'ruleId': rule_id, 'status': 'eligible', 'evidenceUsableForJudgement': True, 'freshnessStatus': 'fresh'}]}
    if not material:
        relation["hypothesisLifecycle"] = {}
    if data_change:
        restored = data_change == "restored"
        relation["observationProfiles"] = {"flow": {
            "judgementEvidenceUsable": restored, "freshnessStatus": "fresh" if restored else "stale",
            "sourceAsOf": "2026-10-01T00:00:00Z", "freshnessAgeMinutes": 1 if restored else 20,
            "maxAgeMinutes": 5, "marketSessionStatus": "open", "observationSource": "Fixture feed"}}
        relation["hypothesisLifecycle"]["transitions"][0].update(
            currentState="maintained", previousState="maintained", materialChange=False,
            occurredAt="2026-10-01T00:01:00Z" if restored else "2026-10-01T00:20:00Z",
            record={"snapshot": {"policy": {"requiredFreshnessDomains": ["flow"]}}},
            dataAvailabilityChange={"kind": "data-restored" if restored else "data-unavailable",
                                    "previousState": "unavailable" if restored else "usable",
                                    "currentState": "usable" if restored else "unavailable",
                                    "summary": "판단에 필요한 자료를 다시 확인해야 합니다.", "reasons": ["체결 자료의 유효기간이 지났습니다."]})
    if reassessment:
        relation["hypothesisLifecycle"]["transitions"][0].update(
            currentState="invalidated", materialChange=False,
            changeBasis={"category": "reassessment", "reason": "동일 시세의 분석 입력을 재평가했습니다.", "ruleComparisons": []})
    context["requiresAiJudgement"] = True
    queue = queue if queue is not None else FakeNotificationQueue()
    handoff = FakeAIHandoff()
    orchestrator = FakeOrchestrator([case])
    prior = delivered_baseline(context, unavailable=data_change == "restored") if data_change and delivered_data_evidence else {}
    service = InvestmentInsightDispatchService(FakeIngress(), queue, handoff, orchestrator, legacy_ai_handoff_enabled=False,
                                             source_evaluation_recorder=source_evaluation_recorder,
                                             notification_receipt_reader=(lambda *_: prior) if data_change else None)
    event = alert(case, context, "independent")
    event.account_id = account_id
    result = service.dispatch([deepcopy(event)])
    if retry:
        result = service.dispatch([event])
    return result, queue, handoff, case


def readable_fixture():
    case = subject_case("subject:readable")
    context = context_observation(case)
    context["displayTarget"] = "예시종목 / MSTR"
    relation = context["ontologyRelationContext"]
    context["accountId"] = "main"
    relation["worldId"] = "world:fixture"
    relation["subject"]["market"] = "KR"
    facts = relation["facts"]
    facts.update({"currency": "KRW", "market": "KR", "currentPrice": 11000, "priceChangeRate": 2.5,
                  "ma20Distance": -1.25, "volume": 10000, "tradingValue": 110000000,
                  "volumeRatio": .8, "timeAdjustedVolumeRatio": 1.5, "tradeStrength": 120,
                  "buyVolume": 6000, "sellVolume": 4000,
                  "orderbookBidVolume": 500, "orderbookAskVolume": 600,
                  "foreignNetVolume": -500, "institutionNetVolume": 0, "individualNetVolume": 0,
                  "foreignBuyVolume": 0, "foreignSellVolume": 0,
                  "quantity": 3, "positionWeight": 2.5, "profitLossRate": 10,
                  "quoteSource": "Fixture /api/private", "investorFlowIsEstimate": True,
                  "marketSignalCoverage": {
                      "price": {"observedFields": ["currentPrice", "changeRate"], "sourceAsOf": "2026-10-02T01:10:00Z"},
                      "investor": {"observedFields": ["foreignNetVolume", "institutionNetVolume"], "status": "available",
                                   "measurementType": "intraday-estimate", "sourceAsOf": "2026-10-02T01:00:00Z",
                                   "participantStatus": {"foreign": "available", "institution": "available", "individual": "not-yet-published"}},
                      "ccnl": {"observedFields": ["volume", "tradingValue", "tradeStrength", "buyVolume", "sellVolume"], "sourceAsOf": "2026-10-02T01:09:00Z"},
                      "orderbook": {"observedFields": ["orderbookBidVolume", "orderbookAskVolume"], "sourceAsOf": "2026-10-02T01:09:00Z"},
                  }})
    rule = {"ruleId": "rule:linked", "label": "반등 유지 여부", "matched": True}
    relation["activeRules"] = [{"ruleId": "policy:" + str(i), "label": "계좌 정책 " + str(i), "referenceOnly": True} for i in range(3)] + [rule]
    relation["matchedRules"] = []
    relation["graphStoreInference"]["traces"] = [{**rule, "matchedConditions": [{
        "conditionId": "validated-model-signal", "matchedByTypeDB": True,
        "observedValue": {"contractMatched": True},
        "matchedTargetProperties": {"contractMatched": True, "modelEvidenceIds": ["stock:MSTR#ma20Distance", "stock:MSTR#priceChangeRate"]},
    }]}]
    relation["hypothesisSet"] = {"hypotheses": [{
        "hypothesisId": "h1", "claim": "long machine statement", "expectedOutcome": "반등이 이어지지 않을 가능성",
        "supportingRuleIds": ["rule:linked"], "evidenceState": "supported",
        "qualification": {"status": "shadow", "decisiveOutcomeCount": 1, "directionalHitRate": 1.0},
        "falsificationContract": "회복 가격대와 거래가 유지되는지 확인",
        "claimContract": {**frozen_notification_claim(), "outcomeContract": {"outcomeHorizonMinutes": [60, 1440], "criteria": [{
            "role": "result", "metric": "instrumentReturnPct", "operator": "<=", "threshold": -.5, "horizonMinutes": 0,
        }]}},
    }]}
    relation["hypothesisLifecycle"]["transitions"][0].update(hypothesisIds=["h1"], sourceRuleIds=["rule:linked"])
    previous = relation_change_evidence(context)["current"]
    next(item for item in previous["facts"] if item["id"] == "currentPrice")["value"] = 10000
    previous["transitions"] = []
    context["relationChangeEvidence"] = relation_change_evidence(context, previous)
    return context


def delivered_baseline(context, unavailable=False):
    from digital_twin.modules.notifications.domain.relation_follow_up import VERSION
    prior = relation_change_evidence(context, require_recovery_receipt=False)["current"]
    transition = prior["transitions"][0]
    key = transition["lifecycleKey"]
    prior.update(deliveredAt="2026-09-30T23:40:00Z", receiptJobId="previous-receipt", transitions=[],
                 followUpVersion=VERSION, hypothesisContinuity={key: {
                     "rootJobId": "original-relation", "lastJobId": "previous-receipt", "lastState": "maintained",
                     "unavailabilityNotified": unavailable,
                     "sourceJudgedAt": "2026-09-30T23:35:00Z",
                     "usedSourceDependencies": [{"ruleId": rid, "domain": "flow"} for rid in transition["sourceRuleIds"]],
                     "hypotheses": [{"id": "h1", "expectedOutcome": "반등이 유지되지 못하고 이전 위험 경로로 복귀", "ruleIds": []}],
                 }})
    return prior


class IndependentTypeDBTests(unittest.TestCase):
    def test_retry_reuses_the_independent_observation_proof_and_job(self):
        result, queue, handoff, case = independent_fixture(retry=True)

        self.assertEqual("typedb-notification-already-recorded", result["outcomes"][0]["status"])
        self.assertEqual("alert:independent:typedb-stage", result["outcomes"][0]["eventKey"])
        self.assertEqual(1, len(queue.jobs))
        self.assertEqual([], handoff.events)
        job = next(iter(queue.jobs.values()))
        self.assertTrue(independent_typedb_publication(job.context, account_id=job.account_id))
        self.assertEqual(case.inference_dispatch_decision.to_dict(), job.context["inferenceDispatchDecision"])

    def test_same_source_reassessment_is_archived_without_customer_delivery(self):
        result, queue, handoff, _ = independent_fixture(reassessment=True)
        self.assertEqual(0, result["typedbPublishedCount"])
        self.assertEqual([], handoff.events)
        self.assertEqual({}, queue.jobs)

    def test_data_issue_publishes_as_data_status_without_false_hypothesis_change(self):
        result, queue, handoff, case = independent_fixture(data_change=True)
        self.assertEqual(1, result["typedbPublishedCount"])
        self.assertEqual([], handoff.events)
        job = next(iter(queue.jobs.values()))
        self.assertTrue(independent_typedb_publication(job.context))
        # The production receipt/cadence check freezes this before rendering.
        job.context["relationChangeEvidence"] = relation_change_evidence(job.context, delivered_baseline(job.context))
        runner = NotificationQueueRunner(Mock(), Mock(), Mock())
        self.assertTrue(runner.apply_customer_delivery_explanation_gate(job))
        explanation = job.context["customerDeliveryExplanation"]
        self.assertEqual("valid", explanation["validation"]["state"])
        self.assertEqual("typedb-hypothesis-data-availability", explanation["primaryCause"]["basis"])
        self.assertFalse(job.context.get("investmentNotificationTransition"))
        runner.queue.mark_suppressed.assert_not_called()
        text = typedb_observation_telegram_message(job.context)
        self.assertIn("체결·매수·매도 흐름 자료 지연", text)
        self.assertIn("허용 경과 시간 5분", text)
        self.assertIn("자료가 기록된 뒤 20분이 지났습니다.", text)
        self.assertNotIn("현재 전체 데이터", text)
        self.assertNotIn("근거가 이전 분석보다", text)
        self.assertIn("자료 기준", text)

    def test_data_issue_without_delivered_judgement_is_archived_without_queuing(self):
        result, queue, handoff, _ = independent_fixture(data_change=True, delivered_data_evidence=False)
        self.assertEqual(0, result["typedbPublishedCount"])
        self.assertEqual({}, queue.jobs)
        self.assertEqual([], handoff.events)

    def test_data_restoration_requires_a_delivered_unavailability_baseline(self):
        result, queue, handoff, _ = independent_fixture(data_change="restored")
        self.assertEqual(1, result["typedbPublishedCount"])
        self.assertEqual([], handoff.events)
        queued = next(iter(queue.jobs.values())).context
        # Source-proof admission must reach the durable receipt check; a
        # missing successful receipt still suppresses actual delivery.
        queued["ruleNotificationReceiptBaseline"] = {}
        queued["relationChangeEvidence"] = relation_change_evidence(queued, {})
        self.assertEqual("suppress", context_observation_delivery_decision(queued)["decision"])
        prior = delivered_baseline(queued, unavailable=True)
        queued["ruleNotificationReceiptBaseline"] = prior
        queued["relationChangeEvidence"] = relation_change_evidence(queued, prior)
        self.assertEqual("send", context_observation_delivery_decision(queued)["decision"])
        job = next(iter(queue.jobs.values()))
        runner = NotificationQueueRunner(Mock(), Mock(), Mock())
        self.assertTrue(runner.apply_customer_delivery_explanation_gate(job))
        self.assertEqual("valid", job.context["customerDeliveryExplanation"]["validation"]["state"])
        self.assertEqual("usable", job.context["customerDeliveryExplanation"]["primaryCause"]["currentValue"])
        runner.queue.mark_suppressed.assert_not_called()
        self.assertFalse(relation_change_evidence(queued)["eligible"])
        self.assertTrue(relation_change_evidence(queued, prior)["eligible"])
        next(iter(prior["hypothesisContinuity"].values()))["unavailabilityNotified"] = False
        self.assertFalse(relation_change_evidence(queued, prior)["eligible"])

    def test_data_status_explanation_rejects_missing_or_mismatched_proof(self):
        _, queue, _, _ = independent_fixture(data_change="restored")
        context = next(iter(queue.jobs.values())).context
        prior = delivered_baseline(context, unavailable=True)
        key = next(iter(prior["hypothesisContinuity"]))
        context["relationChangeEvidence"] = relation_change_evidence(context, prior)
        explanation = build_customer_delivery_explanation(
            message_type="investmentInsight", source_event_name="investment.inference_episode_completed", context=context,
        )
        self.assertEqual("valid", explanation["validation"]["state"])
        for field, value in (("previousValue", "usable"), ("currentValue", "unavailable"),
                             ("observedAt", "2099-01-01T00:00:00Z"),
                             ("sourceReferences", ["unrelated-transition"]), ("code", "invented")):
            with self.subTest(field=field):
                forged = deepcopy(explanation)
                forged["primaryCause"][field] = value
                validation = validate_customer_delivery_explanation(
                    forged, message_type="investmentInsight", source_event_name="investment.inference_episode_completed", context=context,
                )
                self.assertIn("readiness-transition-evidence-mismatch", validation["errors"])
        for invalidation in ("missing-receipt", "already-usable", "already-delivered", "wrong-generation", "no-graph", "no-publication"):
            with self.subTest(invalidation=invalidation):
                changed = deepcopy(context)
                previous = changed["relationChangeEvidence"]["previous"]
                if invalidation == "missing-receipt":
                    changed["relationChangeEvidence"] = {}
                elif invalidation == "already-usable":
                    previous["hypothesisContinuity"][key]["unavailabilityNotified"] = False
                elif invalidation == "already-delivered":
                    previous["transitions"] = deepcopy(changed["relationChangeEvidence"]["transitions"])
                elif invalidation == "wrong-generation":
                    changed["ontologyRelationContext"]["inferenceGenerationId"] = "other"
                elif invalidation == "no-graph":
                    changed["ontologyRelationContext"]["graphStoreUsed"] = False
                else:
                    changed["typedbObservationPublication"] = {}
                    changed["decisionPublication"] = {}
                # An unrelated material decision must not rescue false proof.
                changed["investmentNotificationTransition"] = {"changed": True, "material": True}
                validation = validate_customer_delivery_explanation(
                    explanation, message_type="investmentInsight", source_event_name="investment.inference_episode_completed", context=changed,
                )
                self.assertIn("readiness-transition-evidence-mismatch", validation["errors"])

    def test_cause_uses_changed_measurement_from_its_own_rule(self):
        context = readable_fixture()
        relation = context["ontologyRelationContext"]
        transition = relation["hypothesisLifecycle"]["transitions"][0]
        transition["sourceRuleIds"] = ["rule:linked"]
        relation["graphStoreInference"]["traces"][0]["matchedConditions"].append({
            "conditionId": "price-recovered", "field": "ma20Distance", "operator": ">", "expectedValue": 0,
            "observedValue": .8, "matchedByTypeDB": True,
        })
        relation["facts"]["ma20Distance"] = .8
        previous = context["relationChangeEvidence"]["previous"]
        context["relationChangeEvidence"] = relation_change_evidence(context, previous)
        text = typedb_observation_telegram_message(context)
        self.assertIn("판단에 쓰인 수치", text)
        self.assertIn("20일 평균보다 0.8% 위 · 기준 위 · 충족", text)
        self.assertNotIn('-1.25% →', text, 'an ambient prior value is not a preserved condition comparison')
        self.assertIn("이전 알림 -1.25% → 이번 +0.8%", context['customerInvestmentDetailText'])

    def test_material_graph_observation_never_calls_retired_ai_and_passes_transport_guard(self):
        result, queue, handoff, case = independent_fixture()
        self.assertEqual(1, result["typedbPublishedCount"])
        self.assertEqual(0, result["aiQueuedCount"])
        self.assertEqual([], handoff.events)
        self.assertEqual(PUBLISH_TYPEDB, case.inference_dispatch_decision.route)
        job = next(iter(queue.jobs.values()))
        self.assertTrue(independent_typedb_publication(job.context, account_id=job.account_id))
        self.assertFalse(typedb_context_observation_contract(job.context)["aiHandoffPending"])
        notifications = Mock()
        notifications.delivery_subject_lock.side_effect = lambda *_: nullcontext(True)
        publication = AIControlPublication({"investmentNotificationRoute": "ai-control"}, Mock(), notifications, lambda: [])
        with publication.delivery_guard(job, "saved observation"):
            pass
        for key, field in (("investmentSubjectDecisionCase", "sourceAboxSnapshotId"),
                           ("inferenceDispatchDecision", "inferenceGenerationId"),
                           ("inferenceDispatchDecision", "accountId"), ("inferenceDispatchDecision", "symbol")):
            altered = deepcopy(job)
            altered.context[key][field] = "other"
            self.assertFalse(independent_typedb_publication(altered.context))
            with self.assertRaises(NotificationDeliverySuppressed), publication.delivery_guard(altered, "saved observation"):
                self.fail("mismatched proof reached transport")
        altered = deepcopy(job)
        altered.context["ontologyRelationContext"]["graphStoreInference"]["inferenceGenerationId"] = "other"
        self.assertFalse(independent_typedb_publication(altered.context))
        self.assertFalse(independent_typedb_publication(job.context, account_id="other"))
        self.assertFalse(independent_typedb_publication({"notificationDecisionOwner": "typedb", "notificationWriterProvenance": job.context["notificationWriterProvenance"]}))

    def test_unchanged_graph_remains_auditable_without_an_ai_request(self):
        result, queue, handoff, case = independent_fixture(material=False)
        self.assertEqual(0, result["typedbPublishedCount"])
        self.assertEqual({}, queue.jobs)
        self.assertEqual([], handoff.events)
        self.assertEqual(ARCHIVE, case.inference_dispatch_decision.route)
        self.assertEqual("archived", case.delivery_state)

    def test_render_keeps_linked_proof_current_data_and_distinct_clocks(self):
        context = readable_fixture()
        typedb_observation_telegram_message(context)
        text = context['customerInvestmentDetailText']
        for value in ("살펴볼 가설", "반등이 이어지지 않을 가능성", "11,000원", "+2.5%", "10,000원 → 11,000원", "외국인: 순매도 500주",
                      "기관: 순매수·매도 차이 0주", "개인: 아직 집계 전", "장중 누적 추정", "10/02 10:00 KST", "10/02 10:10 KST",
                      "체결강도 120", "매수 체결 6,000주", "매수 대기 500주", "매도 대기 600주", "110,000,000원", "보유 종목 평가액 내 비중 2.5%",
                      "살펴보는 가설입니다", "규칙의 입력 수치", "아직 검증 중", "확인한 결과 1건", "60분 · 1일", "0.5% 이상 하락",
                      "20일 평균 가격보다 1.25% 낮음"):
            self.assertIn(value, text)
        for value in ("long machine statement", "조건값 미보존", "매수 0주", "매도 0주", "100%", "0분 뒤", "/api/private", "계좌 정책 0 —"):
            self.assertNotIn(value, text)
        self.assertEqual("passed", context["customerInvestmentDocumentQuality"]["status"])
        context["ontologyRelationContext"]["facts"]["currentPrice"] = 999
        self.assertIn("11,000원", typedb_observation_telegram_message(context))
        doc = customer_investment_document_from_dict(context["customerInvestmentDetailDocument"])
        broken = replace(doc, lead="강화 · 강화", sections=tuple(row for row in doc.sections if row.key != "investor-flow"))
        issues = customer_investment_document_quality(broken)["issues"]
        self.assertIn("missing-observation-investor-flow", issues)
        self.assertIn("unexplained-observation-change", issues)
        # Admission may have cached a document before the receipt comparison is
        # refreshed. The send path must bind it to the final frozen packet.
        from digital_twin.modules.notifications.application.notification.rendering import NotificationRenderingService
        from digital_twin.modules.notifications.domain.notifications import NotificationJob
        job = NotificationJob.create(
            "fallback", account_id=context["accountId"], message_type="investmentInsight", context=context,
        )
        from digital_twin.modules.notifications.domain.notification_templates import NotificationTemplate, render_notification
        renderer = NotificationRenderingService(template_renderer=lambda job: render_notification(NotificationTemplate.default("investmentInsight"), job.context))
        first = renderer.render(job)
        self.assertIn("판단에 쓰인 수치", first, "the transport template must not rewrite the normalized document")
        self.assertNotIn("살펴볼 가설", first)
        previous_price = next(row for row in job.context["relationChangeEvidence"]["previous"]["facts"] if row["id"] == "currentPrice")
        previous_price["value"] = 10500
        renderer.render(job)
        self.assertIn("10,500원 → 11,000원", job.context['customerInvestmentDetailText'])
        job.context["transportDelivery"] = {"message": first, "relationChangeEvidence": deepcopy(context["relationChangeEvidence"])}
        self.assertEqual(first, renderer.render(job), "partial delivery must keep its exact original body")

    def test_multi_hypothesis_changes_keep_their_own_meaning_conditions_and_qualification(self):
        from digital_twin.modules.notifications.domain.relation_observation_language import hypothesis_words
        context = readable_fixture()
        relation = context["ontologyRelationContext"]
        first = relation["hypothesisSet"]["hypotheses"][0]
        first.update(expectedOutcome="사용자가 작성한 별도의 회복 설명", falsificationContract="별도로 작성한 조건", evidenceState="blocked")
        # Unrecognized release wording is preserved, not replaced from an ID.
        self.assertEqual("사용자가 작성한 별도의 회복 설명", hypothesis_words(first)[1])
        first.update(expectedOutcome="과도한 가격 이탈이 기준 경로로 수렴",
                     falsificationContract="회복 가격대를 재이탈하거나 하락 속도가 재가속")
        second = {**deepcopy(first), "hypothesisId": "h2", "supportingRuleIds": ["rule:other"],
                  "expectedOutcome": "거시·연관자산 충격이 종목 위험으로 전이",
                  "falsificationContract": "충격이 완화되거나 종목이 독립적인 상대 강도를 확인",
                  "evidenceState": "supported", "qualification": {"status": "observed", "decisiveOutcomeCount": 5}}
        relation["hypothesisSet"]["hypotheses"].append(second)
        second["claimContract"].update(ruleId="rule:other", claimContractId="claim:rule:other")
        raw = relation["hypothesisLifecycle"]["transitions"][0]
        raw.update(currentState="invalidated", previousState="maintained")
        raw["record"] = {"snapshot": {"hypothesisIds": ["h2"], "sourceRuleIds": ["rule:other"]}}
        proof = deepcopy(relation['graphStoreInference']['traces'][0])
        proof.update(ruleId='rule:other', matched=False)
        relation['graphStoreInference']['traces'].append(proof)
        context["relationChangeEvidence"] = relation_change_evidence(context)
        packet = deepcopy(context["relationChangeEvidence"])
        self.assertEqual(["h2"], packet["transitions"][0]["hypothesisIds"])
        text = typedb_observation_telegram_message(context)
        doc = context["customerInvestmentDetailDocument"]
        self.assertIn("외부 시장의 위험 전달 가능성", doc["lead"])
        self.assertNotIn("가격 회복", doc["lead"], "do not assign another hypothesis's change to this one")
        self.assertIn("더 이상 성립하지", doc["lead"])
        self.assertNotIn("위험이 해소", text)
        sections = {s["key"]: s for s in doc["sections"]}
        self.assertIn("외부 시장", sections["hypotheses"]["title"], "the changed hypothesis is shown first")
        second_text = " ".join(sections["hypotheses"]["rows"])
        self.assertNotIn("hypotheses-2", sections, "unchanged hypotheses stay in full evidence, not the change narrative")
        self.assertEqual(2, len(packet["current"]["hypotheses"]))
        self.assertIn("외부 충격이 줄거나", second_text)
        self.assertIn("결과 5건", second_text)
        self.assertNotIn("현재 판단 근거로 사용 보류", second_text)
        self.assertEqual(packet, context["relationChangeEvidence"], "presentation cannot rewrite native evidence")
        from digital_twin.modules.notifications.application.notification.rendering import NotificationRenderingService
        from digital_twin.modules.notifications.domain.notifications import NotificationJob
        from digital_twin.modules.notifications.domain.notification_templates import NotificationTemplate, render_notification
        context["relationChangeEvidence"]["current"]["hypotheses"][1]["state"] = "blocked"
        context["relationChangeEvidence"]["current"]["hypotheses"][1]["qualification"] = dict(first["qualification"])
        context["relationChangeEvidence"]["transitions"].append({**deepcopy(packet["transitions"][0]), "hypothesisIds": ["h1"]})
        job = NotificationJob.create("preview", message_type="investmentInsight", context=context)
        rendered = NotificationRenderingService(template_renderer=lambda j: render_notification(NotificationTemplate.default("investmentInsight"), j.context)).render(job)
        detail = job.context['customerInvestmentDetailText']
        self.assertEqual(2, detail.count("현재 판단 근거로 사용 보류"))
        self.assertEqual(2, detail.count("검증 상태: 아직 검증 중"), "equal statuses still belong to separate hypotheses")
        self.assertNotIn('살펴볼 가설', rendered)

    def test_complete_flow_shows_reported_buy_sell_and_zero_but_never_estimates_amount(self):
        from digital_twin.modules.notifications.domain.observation_market_snapshot import investor_rows
        context = readable_fixture()
        relation = context["ontologyRelationContext"]
        facts = relation["facts"]
        source = facts["marketSignalCoverage"]["investor"]
        source["participantStatus"]["individual"] = "available"
        source["observedFields"] += ["foreignBuyVolume", "foreignSellVolume", "individualNetVolume", "institutionNetAmount"]
        facts.update(foreignBuyVolume=200, foreignSellVolume=700, institutionNetAmount=0)
        source["amountUnit"] = "KRW"
        rows = investor_rows(relation_change_evidence(context)["current"])
        self.assertIn("외국인: 순매도 500주 · 매수 200주 · 매도 700주", rows)
        self.assertTrue(any("개인: 순매수·매도 차이 0주" in row for row in rows))
        self.assertFalse(any("5,500,000" in row for row in rows))
        self.assertTrue(any("순매수 금액 0원" in row for row in rows))
        source["observedFields"] = []
        self.assertTrue(all("500주" not in row for row in investor_rows(relation_change_evidence(context)["current"])))
        facts["marketSignalCoverage"]["price"].pop("sourceAsOf")
        relation["sourceSnapshot"] = {"generatedAt": "2026-10-02T02:00:00Z"}
        snapshot = relation_change_evidence(context)["current"]
        self.assertEqual("", snapshot["observedAt"], "capture time cannot masquerade as the quote's source clock")
        self.assertEqual("2026-10-02T02:00:00Z", snapshot["capturedAt"])

    def test_small_measurements_and_unsupported_markets_do_not_look_like_zero_flow(self):
        from digital_twin.modules.notifications.domain.observation_market_snapshot import market_snapshot_sections, decimal
        self.assertEqual("0.004", decimal(.004))
        self.assertEqual("-0.004", decimal(-.004))
        snapshot = {"market": "CRYPTO", "facts": [{"id": "quantity", "value": .005}, {"id": "currentPrice", "value": 100}]}
        sections = {key: rows for key, _, rows in market_snapshot_sections(snapshot)}
        self.assertEqual(["보유 0.005개"], sections["holding"])
        self.assertIn("미지원", sections["investor-flow"][0])
        snapshot["marketSignalCoverage"] = {"investor": {"status": "unsupported", "observedFields": []}}
        sections = {key: rows for key, _, rows in market_snapshot_sections(snapshot)}
        self.assertIn("미지원", sections["investor-flow"][0])
        snapshot["marketSignalCoverage"]["investor"] = {"participantStatus": {party: "unsupported" for party in ("foreign", "institution", "individual")}}
        self.assertEqual(1, len(dict((key, rows) for key, _, rows in market_snapshot_sections(snapshot))["investor-flow"]))
        context = readable_fixture()
        for row in context["relationChangeEvidence"]["current"]["facts"]:
            if row["id"] == "volumeRatio":
                row["value"] = .004
        from digital_twin.modules.notifications.domain.notification_templates import NotificationTemplate, render_notification
        context["telegramMessage"] = typedb_observation_telegram_message(context)
        rendered = render_notification(NotificationTemplate.default("investmentInsight"), context)
        self.assertIn("거래량 비율 0.004배", context['customerInvestmentDetailText'])
        self.assertNotIn("거래량 비율 0배", context['customerInvestmentDetailText'])


if __name__ == "__main__":
    unittest.main()
