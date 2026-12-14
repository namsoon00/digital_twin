import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from digital_twin.modules.decisions.application.investment_insight_dispatch_service import InvestmentInsightDispatchService
from digital_twin.modules.notifications.application.notification.rendering import NotificationRenderingService
from digital_twin.modules.notifications.application.notification_ai_gate_message import execution_telegram_message
from digital_twin.modules.decisions.domain.investment_reasoning import (
    ARCHIVE,
    HANDOFF_AI,
    INVALID,
    PUBLISH_TYPEDB,
    CandidateSetSnapshot,
    DecisionPublication,
    DecisionSynthesis,
    InferenceDispatchDecision,
    SubjectDecisionCase,
    inference_dispatch_decision,
)
from digital_twin.modules.decisions.domain.investment_reasoning.remediation import reasoning_remediation_plan
from digital_twin.modules.notifications.domain.message_types import INVESTMENT_INSIGHT
from digital_twin.modules.notifications.domain.context_observation_notifications import typedb_context_observation_contract
from digital_twin.modules.notifications.domain.notification_ai_delivery import final_ai_delivery_decision
from digital_twin.modules.notifications.domain.notifications import NotificationJob
from digital_twin.modules.decisions.domain.notification_ai_gate_contracts import NotificationAIValidatedResponse
from digital_twin.modules.portfolio.domain.portfolio import AlertEvent


def subject_case(case_id, *, action_authority="observe", eligible=(), outcome="OBSERVATION"):
    synthesis = DecisionSynthesis(
        synthesis_id="synthesis:" + case_id,
        account_id="main",
        symbol="MSTR",
        source_abox_snapshot_id="abox:mstr:1",
        inference_generation_id="generation:mstr:1",
        action_authority=action_authority,
        eligible_hypothesis_ids=tuple(eligible),
        execution_eligible_hypothesis_ids=tuple(eligible),
        allowed_actions=("HOLD", "TRIM") if eligible else (),
        disposition_code="ACTIONABLE_DECISION" if eligible else "CONTEXT_OBSERVATION",
    )
    candidate = CandidateSetSnapshot(
        candidate_set_id="candidate:" + case_id,
        fingerprint=(case_id[-1:] or "a") * 64,
        account_id="main",
        symbol="MSTR",
        source_abox_snapshot_id="abox:mstr:1",
        inference_generation_id="generation:mstr:1",
        synthesis_id=synthesis.synthesis_id,
        eligible_hypothesis_ids=tuple(eligible),
        execution_eligible_hypothesis_ids=tuple(eligible),
        allowed_actions=synthesis.allowed_actions,
        disposition_code=synthesis.disposition_code,
    )
    return SubjectDecisionCase(
        subject_case_id=case_id,
        batch_case_id="batch:mstr:1",
        request_id="request:mstr:1",
        deployment_id="deployment:test",
        release_fingerprint="release:test",
        account_id="main",
        symbol="MSTR",
        source_abox_snapshot_id="abox:mstr:1",
        inference_generation_id="generation:mstr:1",
        synthesis=synthesis,
        candidate_set=candidate,
        stage=outcome,
        publication=DecisionPublication(
            publication_id="publication:" + case_id,
            subject_case_id=case_id,
            outcome_kind=outcome,
            fingerprint=candidate.fingerprint,
        ),
    )


def frozen_notification_claim(rule_id="rule:linked", claim_type="market-hypothesis"):
    from digital_twin.modules.model_registry.domain.rule_claim_contract import (
        RuleClaimContract, CLAIM_VALIDATION_MODES, CLAIM_DECISION_AUTHORITIES, predictive_outcome_contract,
    )
    from digital_twin.modules.outcomes.contracts import HypothesisOutcomeContract
    return RuleClaimContract(claim_contract_id="claim:" + rule_id, rule_id=rule_id, claim_type=claim_type,
        statement="연결된 근거로 확인할 가설", theory_family="price-path", thesis_family="failed-recovery",
        prediction_target="instrument-return", expected_outcome="반등이 이어지지 않을 가능성",
        falsification_contract="회복 가격대와 거래가 유지되는지 확인", expected_direction="risk",
        validation_mode=CLAIM_VALIDATION_MODES[claim_type], decision_authority=CLAIM_DECISION_AUTHORITIES[claim_type],
        outcome_contract=predictive_outcome_contract("failed-recovery", "risk", rule_id)
        if claim_type == "market-hypothesis" else HypothesisOutcomeContract()).to_dict()


def context_observation(case):
    rule = {
        "ruleId": "graph.benchmark.beta.context.v1",
        "label": "벤치마크 민감도 변화",
        "matched": True,
        "matchedConditions": [{
            "conditionId": "benchmark-beta",
            "field": "beta",
            "operator": ">=",
            "expectedValue": 1.2,
            "observedValue": 1.34,
        }],
        "knowledgeBasis": {
            "owner": "ontology-semantic",
            "ruleKind": "context-observation",
            "decisionEligibility": "reference-only",
            "requiresHypothesis": False,
        },
    }
    return {
        "accountId": case.account_id,
        "investmentSubjectDecisionCaseId": case.subject_case_id,
        "investmentSubjectDecisionCase": case.to_dict(),
        "decisionPublication": case.publication.to_dict(),
        "reasoningDeliveryTrigger": {
            "material": True,
            "userObservable": True,
            "changedFields": ["priceChangeRate"],
            "facts": {"priceChangeRate": 2.35},
        },
        "ontologyInsight": {
            "semanticComponents": {
                "materialSourceEventKeys": ["market-observation:MSTR:beta:changed"],
            },
        },
        "ontologyRelationContext": {
            "worldId": "world:fixture",
            "source": "typedbInferenceBox",
            "graphStore": "typedb",
            "graphStoreUsed": True,
            "fallbackUsed": False,
            "sourceAboxSnapshotId": case.source_abox_snapshot_id,
            "inferenceGenerationId": case.inference_generation_id,
            "subject": {"symbol": "MSTR", "market": "US"},
            "facts": {
                "symbol": "MSTR",
                "currentPrice": 132.38,
                "volume": 178072,
                "volumeRatio": 0.004,
            },
            "hypothesisLifecycle": {"transitions": [{
                "transitionId": "transition:mstr:observed", "lifecycleKey": "mstr:beta",
                "currentState": "observed", "previousState": "", "materialChange": True,
                "inferenceGenerationId": case.inference_generation_id,
                "occurredAt": "2026-10-01T00:00:00Z",
                "reason": "새 가설 관계가 성립했습니다.",
                "hypothesisIds": ["hypothesis:fixture"], "sourceRuleIds": [rule["ruleId"]],
            }]},
            "hypothesisSet": {"hypotheses": [{"hypothesisId": "hypothesis:fixture",
                "expectedOutcome": "반등이 이어지지 않을 가능성", "supportingRuleIds": [rule["ruleId"]],
                "claimContract": frozen_notification_claim(rule["ruleId"], "causal-context")}]},
            "activeRules": [rule],
            "matchedRules": [rule],
            "decision": {
                "selectedRuleId": rule["ruleId"],
                "basis": "typedbInferenceBox",
            },
            "graphStoreInference": {
                "graphStore": "typedb",
                "sourceAboxSnapshotId": case.source_abox_snapshot_id,
                "inferenceGenerationId": case.inference_generation_id,
                "relations": [rule],
                "traces": [{"id": "trace:mstr:beta", **rule}],
            },
        },
    }


def alert(case, context, suffix):
    return AlertEvent(
        account_id="main",
        account_label="기본",
        severity="WATCH",
        rule=INVESTMENT_INSIGHT,
        key="alert:" + suffix,
        title="MSTR TypeDB result",
        lines=["TypeDB 관계 변화"],
        symbol="MSTR",
        metadata=dict(context),
    )


class FakeOrchestrator:
    def __init__(self, cases):
        self.cases = {case.subject_case_id: case for case in cases}
        self.reconciled = []

    def required_subject(self, subject_case_id):
        return self.cases[subject_case_id]

    @staticmethod
    def compact_subject_context(case):
        from digital_twin.modules.reasoning.application.investment_reasoning.orchestrator import InvestmentReasoningOrchestrator
        return InvestmentReasoningOrchestrator.compact_subject_context(case)

    def record_inference_dispatch(self, subject_case_id, decision, delivery_state=""):
        case = self.required_subject(subject_case_id)
        case.record_inference_dispatch(decision)
        if delivery_state:
            case.mark_delivery(delivery_state, decision.reason)
        return case

    def decision_delivery_reconciled(self, context, outcome):
        case_id = str(context.get("investmentSubjectDecisionCaseId") or "")
        case = self.required_subject(case_id)
        case.mark_delivery(
            "queued" if outcome.get("queued") else "suppressed",
            outcome.get("reason"),
        )
        self.reconciled.append(dict(outcome))
        return case

    def record_ai_handoff_outcome(self, subject_case_id, outcome):
        from digital_twin.modules.reasoning.application.investment_reasoning.orchestrator import InvestmentReasoningOrchestrator
        return InvestmentReasoningOrchestrator.record_ai_handoff_outcome(self, subject_case_id, outcome)

    def _persist_subject(self, subject, **kwargs):
        self.cases[subject.subject_case_id] = subject


class DetachedRecordOrchestrator(FakeOrchestrator):
    """Model repositories that persist and reload instead of mutating the caller object."""

    def record_inference_dispatch(self, subject_case_id, decision, delivery_state=""):
        case = deepcopy(self.required_subject(subject_case_id))
        case.record_inference_dispatch(decision)
        if delivery_state:
            case.mark_delivery(delivery_state, decision.reason)
        self.cases[subject_case_id] = case
        return case


class FakeIngress:
    @staticmethod
    def job_from_alert(event, source_event=None, account_context=None):
        return NotificationJob.create(
            event.title,
            account_id=event.account_id,
            account_label=event.account_label,
            message_type=event.rule,
            source_event_id=str(getattr(source_event, "event_id", "") or ""),
            source_event_name=str(getattr(source_event, "name", "") or ""),
            context=dict(event.metadata or {}),
        )


class FakeNotificationQueue:
    def __init__(self):
        self.jobs = {}

    def enqueue(self, job):
        if job.job_id in self.jobs:
            return False
        self.jobs[job.job_id] = job
        return True

    def get(self, job_id):
        return self.jobs.get(job_id)


class FakeAIHandoff:
    def __init__(self):
        self.events = []

    def enqueue(self, events):
        self.events = list(events)
        return {
            "status": "queued",
            "queuedCount": len(self.events),
            "queuedEvents": list(self.events),
            "outcomes": [
                {"status": "awaiting-ai-insight", "queued": True}
                for _event in self.events
            ],
        }


class InvestmentInsightDispatchServiceTests(unittest.TestCase):
    def test_retry_reuses_persisted_route_after_enqueue_failure_and_deduplicates(self):
        case = subject_case("subject:publish-retry")
        queue = FakeNotificationQueue()
        orchestrator = DetachedRecordOrchestrator([case])
        service = InvestmentInsightDispatchService(FakeIngress(), queue, None, orchestrator)
        context = context_observation(case)
        with patch.object(queue, "enqueue", side_effect=RuntimeError("queue unavailable")):
            with self.assertRaisesRegex(RuntimeError, "queue unavailable"):
                service.dispatch([alert(case, context, "retry")])

        persisted = orchestrator.required_subject(case.subject_case_id).inference_dispatch_decision
        self.assertEqual(PUBLISH_TYPEDB, persisted.route)
        changed_route = InferenceDispatchDecision.create(case, ARCHIVE, "changed-baseline", "Web only")
        with patch(
            "digital_twin.modules.decisions.application.investment_insight_dispatch_service.inference_dispatch_decision",
            return_value=changed_route,
        ) as choose:
            admitted = service.dispatch([alert(case, context, "retry")])
            repeated = service.dispatch([alert(case, context, "retry")])
        choose.assert_not_called()
        self.assertEqual("typedb-notification-queued", admitted["outcomes"][0]["status"])
        self.assertEqual("typedb-notification-already-recorded", repeated["outcomes"][0]["status"])
        self.assertEqual(1, len(queue.jobs))
        job = next(iter(queue.jobs.values()))
        self.assertEqual(persisted.to_dict(), job.context["inferenceDispatchDecision"])

    def test_retry_does_not_promote_a_recorded_archive_to_publication(self):
        case = subject_case("subject:archive-retry")
        archived = InferenceDispatchDecision.create(case, ARCHIVE, "web-history", "Web only")
        case.record_inference_dispatch(archived)
        queue = FakeNotificationQueue()
        service = InvestmentInsightDispatchService(FakeIngress(), queue, None, FakeOrchestrator([case]))
        context = context_observation(case)
        self.assertEqual(PUBLISH_TYPEDB, inference_dispatch_decision(context, case).route)

        result = service.dispatch([alert(case, context, "archive-retry")])

        self.assertEqual(ARCHIVE, result["outcomes"][0]["route"])
        self.assertEqual({}, queue.jobs)
        self.assertEqual(archived, case.inference_dispatch_decision)

    def assert_event_envelope_is_bound_before_observation_admission(self):
        for conflict in (None, "event-account", "event-symbol", "metadata-account", "metadata-symbol",
                         "missing-account", "missing-symbol"):
            with self.subTest(envelope_identity=conflict):
                case = subject_case("subject:envelope")
                context = context_observation(case)
                context.pop("accountId")
                event = alert(case, context, "envelope")
                if conflict == "event-account":
                    event.account_id = "another-account"
                elif conflict == "event-symbol":
                    event.symbol = "NVDA"
                elif conflict == "metadata-account":
                    event.metadata["accountId"] = "another-account"
                elif conflict == "metadata-symbol":
                    event.metadata["symbol"] = "NVDA"
                elif conflict == "missing-account":
                    event.account_id = ""
                elif conflict == "missing-symbol":
                    event.symbol = ""
                queue = FakeNotificationQueue()
                handoff = FakeAIHandoff()
                service = InvestmentInsightDispatchService(
                    FakeIngress(), queue, handoff, FakeOrchestrator([case]),
                    legacy_ai_handoff_enabled=False,
                )
                result = service.dispatch([event])
                if conflict is None:
                    self.assertEqual(1, result["typedbPublishedCount"])
                    job = next(iter(queue.jobs.values()))
                    self.assertEqual(case.account_id, job.context["accountId"])
                    self.assertEqual(case.symbol, job.context["symbol"])
                    self.assertTrue(typedb_context_observation_contract(job.context))
                else:
                    self.assertEqual(0, result["queuedCount"])
                    self.assertFalse(queue.jobs)
                    self.assertEqual(1, result["routeCounts"][INVALID])
                    self.assertEqual("event-subject-identity-mismatch", result["outcomes"][0]["reasonCode"])
                    self.assertFalse(case.inference_dispatch_decision)
                self.assertFalse(handoff.events)

    def assert_queue_receipt_distinguishes_admission_from_dispatch_intent(self):
        class SuppressingQueue(FakeNotificationQueue):
            def enqueue(self, job):
                job.status = "suppressed"
                job.last_error = "룰박스 관계의 새 의미 변화가 없어 웹 이력에만 저장합니다."
                job.context["deliverySuppressionReason"] = "unchanged_rulebox_relation"
                self.jobs[job.job_id] = job
                return False

        observation = subject_case("subject:suppressed-observation")
        semantic_context = context_observation(observation)
        semantic = inference_dispatch_decision(semantic_context, observation)
        orchestrator = FakeOrchestrator([observation])
        ai = FakeAIHandoff()
        result = InvestmentInsightDispatchService(FakeIngress(), SuppressingQueue(), ai, orchestrator).dispatch([
            alert(observation, semantic_context, "suppressed-observation"),
        ])
        outcome = result["outcomes"][0]
        self.assertFalse(outcome["queued"])
        self.assertEqual("unchanged_rulebox_relation", outcome["reasonCode"])
        self.assertEqual(semantic.reason_code, outcome["semanticReasonCode"])
        self.assertNotEqual(outcome["reasonCode"], outcome["semanticReasonCode"])
        self.assertIn("새 의미 변화가 없어", outcome["reason"])
        self.assertEqual(semantic.reason, outcome["semanticReason"])
        self.assertEqual("suppressed", observation.delivery_state)
        self.assertFalse(ai.events)

        for status, state in [
            ("awaiting-ai-insight", "awaiting-ai"), ("coalesced-material", "coalesced-ai"),
            ("coalesced-active", "coalesced-ai"), ("coalesced-cost-control", "coalesced-ai"),
            ("web-only-no-decision-value", "archived"),
            ("handoff-error", "failed"),
        ]:
            with self.subTest(status=status):
                case = subject_case("subject:review", outcome="REVIEW_ONLY")
                case.mark_delivery("handoff-ai")
                orchestrator = FakeOrchestrator([case])
                receipt = {"status": status, "requestId": "request:existing", "unsafeContext": {"raw": "omit"}}
                orchestrator.record_ai_handoff_outcome(case.subject_case_id, receipt)
                self.assertEqual(state, case.delivery_state)
                self.assertEqual("REVIEW_ONLY", case.stage)
                self.assertEqual("REVIEW_ONLY", case.publication.outcome_kind)
                self.assertEqual(status, case.delivery_reason_code)
                self.assertNotIn("unsafeContext", case.ai_handoff_outcome)
                self.assertFalse(case.delivery_eligible)
                self.assertEqual("request:existing" if state == "awaiting-ai" else "", case.ai_request_id)
                roundtrip = SubjectDecisionCase.from_dict(case.to_dict())
                self.assertEqual(case.ai_handoff_outcome, roundtrip.ai_handoff_outcome)
                version = case.version
                orchestrator.record_ai_handoff_outcome(case.subject_case_id, receipt)
                self.assertEqual(version, case.version)

    def assert_late_queue_receipt_does_not_regress_delivery(self):
        case = subject_case("subject:fast", outcome="REVIEW_ONLY")
        case.mark_delivery("delivered", "sent")
        orchestrator = FakeOrchestrator([case])
        orchestrator.record_ai_handoff_outcome(case.subject_case_id, {"status": "awaiting-ai-insight"})
        self.assertEqual("delivered", case.delivery_state)
        self.assertEqual("sent", case.delivery_reason)

    def assert_dispatch_failure_is_recorded_and_remains_retryable(self):
        for handoff in [None, Mock(enqueue=Mock(side_effect=RuntimeError("unavailable"))),
                        Mock(enqueue=Mock(return_value={"outcomes": []}))]:
            case = subject_case("subject:failure", action_authority="originate",
                                eligible=("hypothesis:1",), outcome="READY")
            orchestrator = FakeOrchestrator([case])
            service = InvestmentInsightDispatchService(FakeIngress(), FakeNotificationQueue(), handoff, orchestrator)
            with self.assertRaises((RuntimeError, ValueError)):
                service.dispatch([alert(case, {"investmentSubjectDecisionCaseId": case.subject_case_id,
                                              "requiresAiJudgement": True}, "failure")])
            self.assertEqual("failed", case.delivery_state)
            self.assertEqual("handoff-error", case.ai_handoff_outcome["status"])
            self.assertEqual("READY", case.stage)

    def test_domain_dispatch_routes_are_explicit_and_fail_closed(self):
        remediation = reasoning_remediation_plan(
            disposition_code="HYPOTHESIS_QUALIFICATION_PENDING",
            qualification_reasons=["independent-observation-required"],
        )
        self.assertEqual("hypothesis-observation", remediation["reasonClass"])
        self.assertEqual("observe-authored-outcome-contract", remediation["automaticAction"])
        self.assertTrue(remediation["automatic"])
        observation = subject_case("subject:observation")
        material_context = context_observation(observation)
        self.assertEqual(
            PUBLISH_TYPEDB,
            inference_dispatch_decision(material_context, observation).route,
        )
        first_dispatch = inference_dispatch_decision(
            material_context,
            observation,
            source_event_id="event:first",
        )
        retried_dispatch = inference_dispatch_decision(
            material_context,
            observation,
            source_event_id="event:retry",
        )
        self.assertEqual(first_dispatch.decision_id, retried_dispatch.decision_id)

        material_context["ontologyInsight"] = {"semanticComponents": {}}
        material_context["reasoningDeliveryTrigger"] = {}
        material_context["ontologyRelationContext"]["hypothesisLifecycle"] = {}
        self.assertEqual(
            ARCHIVE,
            inference_dispatch_decision(material_context, observation).route,
        )

        actionable = subject_case(
            "subject:actionable",
            action_authority="originate",
            eligible=("hypothesis:mstr:trend",),
            outcome="READY",
        )
        self.assertEqual(
            HANDOFF_AI,
            inference_dispatch_decision({"requiresAiJudgement": True}, actionable).route,
        )

        actionable.candidate_set = CandidateSetSnapshot.from_dict({
            **actionable.candidate_set.to_dict(),
            "validationErrors": ["generation-mismatch"],
        })
        self.assertEqual(
            INVALID,
            inference_dispatch_decision({"requiresAiJudgement": True}, actionable).route,
        )

    def test_dispatch_keeps_typedb_publication_and_ai_handoff_independent(self):
        self.assert_queue_receipt_distinguishes_admission_from_dispatch_intent()
        self.assert_late_queue_receipt_does_not_regress_delivery()
        self.assert_dispatch_failure_is_recorded_and_remains_retryable()
        self.assert_event_envelope_is_bound_before_observation_admission()
        observation = subject_case("subject:observation")
        actionable = subject_case(
            "subject:actionable",
            action_authority="originate",
            eligible=("hypothesis:mstr:trend",),
            outcome="READY",
        )
        orchestrator = FakeOrchestrator([observation, actionable])
        notification_queue = FakeNotificationQueue()
        ai_handoff = FakeAIHandoff()
        service = InvestmentInsightDispatchService(
            FakeIngress(),
            notification_queue,
            ai_handoff,
            orchestrator,
        )
        actionable_context = {
            "investmentSubjectDecisionCaseId": actionable.subject_case_id,
            "investmentSubjectDecisionCase": actionable.to_dict(),
            "requiresAiJudgement": True,
        }

        result = service.dispatch([
            alert(observation, context_observation(observation), "typedb"),
            alert(actionable, actionable_context, "ai"),
        ])

        self.assertEqual("typedb-and-ai-queued", result["status"])
        self.assertEqual(1, result["typedbPublishedCount"])
        self.assertEqual(1, result["aiQueuedCount"])
        self.assertEqual(1, len(notification_queue.jobs))
        self.assertEqual(1, len(ai_handoff.events))
        self.assertEqual("alert:ai", ai_handoff.events[0].key)
        typedb_job = next(iter(notification_queue.jobs.values()))
        self.assertEqual("typedb", typedb_job.context["notificationDecisionOwner"])
        self.assertEqual(
            PUBLISH_TYPEDB,
            typedb_job.context["inferenceDispatchDecision"]["route"],
        )
        self.assertEqual(
            PUBLISH_TYPEDB,
            typedb_job.context["investmentSubjectDecisionCase"][
                "inferenceDispatchDecision"
            ]["route"],
        )
        self.assertNotIn("notificationAiValidatedResponse", typedb_job.context)
        typedb_job.context["displayTarget"] = "스트래티지 / MSTR"
        typedb_job.context.pop("messageDeliveryLevel", None)
        typedb_job.context["messageDeliveryProfile"] = {
            "level": "absoluteBeginner",
            "label": "왕초보",
        }
        typedb_message = execution_telegram_message(
            typedb_job.context,
            NotificationAIValidatedResponse(action="NO_ACTION"),
        )
        self.assertIn("🔗 스트래티지 · 달라진 신호", typedb_message)
        self.assertIn("가격·거래 흐름·뉴스 연결 분석 결과", typedb_message)
        self.assertIn("기존 근거가 유지됐는지를 구분", typedb_message)
        self.assertIn("무엇이 달라졌나요", typedb_message)
        self.assertIn("새로 확인된 수치는 주가 등락률 +2.4%입니다.", typedb_message)
        self.assertIn("왜 중요한가요", typedb_message)
        self.assertIn("시장과 같이 움직이는 정도(베타)는 1.34이며, 확인 기준은 1.2 이상입니다.", typedb_message)
        self.assertIn("다음 알림", typedb_message)
        self.assertIn("현재가 $132.38", typedb_message)
        self.assertIn("평균 대비 &lt;0.01배", typedb_message)
        self.assertNotIn("AI 투자", typedb_message)
        self.assertNotIn("TypeDB", typedb_message)
        self.assertNotIn("추론", typedb_message)
        self.assertEqual(
            "typedb-observation",
            typedb_job.context["customerInvestmentDocument"]["role"],
        )
        self.assertEqual(
            "absoluteBeginner",
            typedb_job.context["customerInvestmentDocument"]["languageLevel"],
        )
        self.assertEqual(
            "passed",
            typedb_job.context["customerInvestmentDocumentQuality"]["status"],
        )
        self.assertEqual(PUBLISH_TYPEDB, observation.inference_dispatch_decision.route)
        self.assertEqual(HANDOFF_AI, actionable.inference_dispatch_decision.route)

        policy_context = context_observation(observation)
        policy_context["displayTarget"] = "스트래티지 / MSTR"
        policy_context["notificationDecisionOwner"] = "typedb"
        policy_rule = {
            "ruleId": "graph.notification.profit_policy_threshold.v1",
            "label": "스트래티지 · 계정 수익 보호선 도달 -> 수익 보호 알림 후보",
            "matched": True,
            "matchedConditions": [{
                "field": "profitLossRate",
                "operator": ">=",
                "observedValue": 47.8,
                "ruleConditionShape": {
                    "field": "profitLossRate",
                    "operator": ">=",
                    "value": {"field": "strategyProfitProtectionPct", "default": 12},
                },
            }],
        }
        policy_context["ontologyRelationContext"]["activeRules"].append(policy_rule)
        policy_context["ontologyRelationContext"]["facts"].update({
            "profitLossRate": 47.8,
            "strategyProfitProtectionPct": 25,
        })
        policy_context["inferenceDispatchDecision"] = {
            "route": PUBLISH_TYPEDB,
            "details": {
                "semanticDeliveryDecision": {
                    "notificationIntentRuleIds": [policy_rule["ruleId"]],
                },
            },
        }
        policy_context["reasoningDeliveryTrigger"] = {
            "material": True,
            "userObservable": True,
            "facts": {
                "confirmedSignalTransitions": [{
                    "signalId": "price",
                    "observedValue": 0.8033,
                    "toState": "positive",
                }],
            },
            "matchedConditions": ["price-move"],
            "reasons": ["price-move"],
        }
        policy_context["relationLifecycleTransition"] = {
            "transitions": [{
                "currentState": "strengthened",
                "materialChange": True,
                "record": {"snapshot": {"sourceRuleIds": [policy_rule["ruleId"]]}},
            }],
        }
        policy_message = execution_telegram_message(
            policy_context,
            NotificationAIValidatedResponse(action="NO_ACTION"),
        )
        self.assertIn("가격이 직전 확인 기준보다 +0.8% 변해", policy_message)
        self.assertIn("수익 보호 알림 쪽 근거가 강해졌습니다", policy_message)
        self.assertIn("가격이 직전 확인 기준보다 +0.8% 변해", policy_message)
        self.assertIn("수익률은 +47.8%이며, 확인 기준은 +25.0% 이상", policy_message)
        self.assertNotIn("price-move", policy_message)

        historical_job = NotificationJob.create(
            "<b>TypeDB 추론</b>\n• price-move",
            account_id="main",
            message_type=INVESTMENT_INSIGHT,
            context=policy_context,
        )
        NotificationRenderingService.apply_investment_presentation_contract(historical_job)
        canonical_document = dict(
            historical_job.context["customerInvestmentDocument"]
        )
        historical_job.context.pop("notificationNarrativeBrief", None)
        historical_job.context.pop("notificationNarrativePublication", None)
        historical_job.context["notificationAiValidatedResponse"] = (
            NotificationAIValidatedResponse(
                action="SELL",
                investment_view="오래된 내부 응답을 다시 렌더링한 문장입니다.",
                current_action_plan="오래된 내부 응답을 따릅니다.",
            ).to_dict()
        )
        historical_job.text = "<b>TypeDB 추론</b>\n• price-move"
        historical_job.context["telegramMessage"] = historical_job.text
        persisted_message = NotificationRenderingService.render_persisted_customer_text(
            historical_job
        )
        self.assertIn("가격이 직전 확인 기준보다 +0.8% 변해", persisted_message)
        self.assertIn("수익률은 +47.8%이며, 확인 기준은 +25.0% 이상", persisted_message)
        self.assertNotIn("price-move", persisted_message)
        self.assertNotIn("오래된 내부 응답", persisted_message)
        self.assertEqual(
            canonical_document,
            historical_job.context["customerInvestmentDocument"],
        )
        self.assertEqual("<b>TypeDB 추론</b>\n• price-move", historical_job.text)

        crypto_context = context_observation(observation)
        crypto_context["displayTarget"] = "이더리움 / ETH"
        crypto_context["notificationDecisionOwner"] = "typedb"
        crypto_context["inferenceDispatchDecision"] = {"route": PUBLISH_TYPEDB}
        crypto_context["ontologyRelationContext"]["subject"] = {
            "symbol": "ETH",
            "market": "CRYPTO",
        }
        crypto_context["ontologyRelationContext"]["facts"].update({
            "symbol": "ETH",
            "market": "CRYPTO",
            "currentPrice": 2496.8,
        })
        crypto_context["reasoningDeliveryTrigger"] = {
            "material": True,
            "userObservable": True,
            "facts": {
                "cryptoTransitions": [{
                    "symbol": "ETH",
                    "horizon": "7d",
                    "direction": "up",
                    "changePct": 4.0,
                    "thresholdPct": 4.0,
                    "transition": "threshold-crossed",
                }],
            },
        }
        crypto_message = execution_telegram_message(
            crypto_context,
            NotificationAIValidatedResponse(action="NO_ACTION"),
        )
        self.assertIn(
            "이더리움 7일 변동률이 +4.0%로 상승 알림 기준 +4.0%에 도달해 처음 기준에 진입했습니다.",
            crypto_message,
        )
        self.assertIn("7일 변동 +4.0% · 알림 기준 +4.0%", crypto_message)
        self.assertNotIn("crypto-7d-up-threshold-crossed", crypto_message)
        self.assertNotIn("수익률 0.0%", crypto_message)
        self.assertNotIn("가격 흐름:", crypto_message)

        repeated = service.dispatch([
            alert(observation, context_observation(observation), "typedb-retry"),
        ])
        self.assertEqual("typedb-queued", repeated["status"])
        self.assertEqual(1, len(notification_queue.jobs))
        self.assertEqual(
            "typedb-notification-already-recorded",
            repeated["outcomes"][0]["status"],
        )
        self.assert_material_ai_handoff_also_publishes_one_typedb_stage_observation()

    def assert_material_ai_handoff_also_publishes_one_typedb_stage_observation(self):
        actionable = subject_case(
            "subject:actionable-stage",
            action_authority="originate",
            eligible=("hypothesis:mstr:trend",),
            outcome="READY",
        )
        stage_context = context_observation(actionable)
        # Live producers carry the account on AlertEvent, not in its metadata.
        stage_context.pop("accountId")
        predictive_basis = {
            "owner": "market-hypothesis",
            "ruleKind": "predictive",
            "decisionEligibility": "action-candidate",
            "requiresHypothesis": True,
        }
        relation_context = stage_context["ontologyRelationContext"]
        for group in ("activeRules", "matchedRules"):
            relation_context[group][0]["knowledgeBasis"] = predictive_basis
        for group in ("relations", "traces"):
            relation_context["graphStoreInference"][group][0]["knowledgeBasis"] = predictive_basis
        selected_rule_id = stage_context["ontologyRelationContext"]["decision"]["selectedRuleId"]
        actionable.synthesis = DecisionSynthesis.from_dict({
            **actionable.synthesis.to_dict(),
            "selected_rule_id": selected_rule_id,
        })
        stage_context.update({
            "investmentSubjectDecisionCase": actionable.to_dict(),
            "requiresAiJudgement": True,
        })
        orchestrator = FakeOrchestrator([actionable])
        notification_queue = FakeNotificationQueue()
        ai_handoff = FakeAIHandoff()
        service = InvestmentInsightDispatchService(
            FakeIngress(),
            notification_queue,
            ai_handoff,
            orchestrator,
        )

        result = service.dispatch([alert(actionable, stage_context, "stage")])

        self.assertEqual("typedb-and-ai-queued", result["status"])
        self.assertEqual(1, result["typedbPublishedCount"])
        self.assertEqual(1, result["aiQueuedCount"])
        self.assertEqual(1, len(notification_queue.jobs))
        self.assertEqual(1, len(ai_handoff.events))
        self.assertEqual(HANDOFF_AI, actionable.inference_dispatch_decision.route)
        companion = result["typedbCompanionOutcomes"][0]
        self.assertTrue(companion["queued"])
        self.assertEqual(HANDOFF_AI, companion["companionOfRoute"])
        typedb_job = next(iter(notification_queue.jobs.values()))
        self.assertEqual(
            "stage-observation",
            typedb_context_observation_contract(typedb_job.context)["decisionEligibility"],
        )
        stage_contract = typedb_context_observation_contract(typedb_job.context)
        self.assertNotIn("selectedRuleId", stage_contract)
        self.assertEqual(
            ["graph.benchmark.beta.context.v1"],
            stage_contract["relationIds"],
        )
        self.assertEqual(64, len(stage_contract["relationSetFingerprint"]))
        self.assertNotIn(
            "selectedRuleId",
            typedb_job.context["typedbAiHandoffObservation"],
        )
        mismatched_relation_set = deepcopy(typedb_job.context)
        mismatched_relation_set["typedbAiHandoffObservation"]["relationIds"] = [
            "graph.unrelated.rule.v1"
        ]
        self.assertEqual({}, typedb_context_observation_contract(mismatched_relation_set))
        self.assertEqual(
            PUBLISH_TYPEDB,
            typedb_job.context["inferenceDispatchDecision"]["route"],
        )
        self.assertEqual("send", final_ai_delivery_decision(typedb_job.context)["decision"])
        self.assertFalse(
            typedb_job.context["notificationWriterProvenance"]["aiAuthored"]
        )
        typedb_job.context["displayTarget"] = "스트래티지 / MSTR"
        typedb_message = execution_telegram_message(
            typedb_job.context,
            NotificationAIValidatedResponse(action="NO_ACTION"),
        )
        self.assertIn("🔗 스트래티지 · 달라진 신호", typedb_message)
        self.assertIn("무엇이 달라졌나요", typedb_message)
        self.assertIn("확인된 관계", typedb_message)
        self.assertNotIn("대표 관계", typedb_message)
        self.assertIn(
            "AI 관찰은 별도로 진행됩니다.",
            typedb_message,
        )
        self.assertNotIn("AI 투자 인사이트", typedb_message)

        compact_subject = typedb_job.context["investmentSubjectDecisionCase"]
        self.assertNotIn("candidateSet", compact_subject)
        self.assertEqual(
            ["hypothesis:mstr:trend"],
            compact_subject["eligibleHypothesisIds"],
        )

        repeated = service.dispatch([alert(actionable, stage_context, "stage-retry")])
        self.assertEqual(1, len(notification_queue.jobs))
        self.assertEqual(
            "typedb-notification-already-recorded",
            repeated["typedbCompanionOutcomes"][0]["status"],
        )

        no_selection = subject_case(
            "subject:research-stage",
            action_authority="originate",
            eligible=("hypothesis:mstr:research",),
            outcome="REVIEW_ONLY",
        )
        missing_relation_selection = context_observation(no_selection)
        missing_relation_selection["ontologyRelationContext"]["decision"] = {
            "basis": "typedbInferenceBox",
        }
        for group in ("activeRules", "matchedRules"):
            missing_relation_selection["ontologyRelationContext"][group][0]["knowledgeBasis"] = predictive_basis
        for group in ("relations", "traces"):
            missing_relation_selection["ontologyRelationContext"]["graphStoreInference"][group][0]["knowledgeBasis"] = predictive_basis
        no_selection.synthesis = DecisionSynthesis.from_dict({
            **no_selection.synthesis.to_dict(),
            "selected_rule_id": "",
        })
        no_selection_service = InvestmentInsightDispatchService(
            FakeIngress(),
            FakeNotificationQueue(),
            FakeAIHandoff(),
            FakeOrchestrator([no_selection]),
        )
        delivered = no_selection_service.dispatch([
            alert(no_selection, missing_relation_selection, "stage-no-selection")
        ])
        self.assertEqual("typedb-and-ai-queued", delivered["status"])
        self.assertTrue(delivered["typedbCompanionOutcomes"][0]["queued"])
        self.assert_ai_handoff_companion_does_not_depend_on_repository_object_mutation()

    def assert_ai_handoff_companion_does_not_depend_on_repository_object_mutation(self):
        actionable = subject_case(
            "subject:detached-stage",
            action_authority="originate",
            eligible=("hypothesis:mstr:trend",),
            outcome="READY",
        )
        context = context_observation(actionable)
        predictive_basis = {
            "owner": "market-hypothesis",
            "ruleKind": "predictive",
            "decisionEligibility": "action-candidate",
            "requiresHypothesis": True,
        }
        relation_context = context["ontologyRelationContext"]
        for group in ("activeRules", "matchedRules"):
            relation_context[group][0]["knowledgeBasis"] = predictive_basis
        for group in ("relations", "traces"):
            relation_context["graphStoreInference"][group][0]["knowledgeBasis"] = predictive_basis
        actionable.synthesis = DecisionSynthesis.from_dict({
            **actionable.synthesis.to_dict(),
            "selected_rule_id": relation_context["decision"]["selectedRuleId"],
        })
        context.update({
            "investmentSubjectDecisionCase": actionable.to_dict(),
            "requiresAiJudgement": True,
        })
        orchestrator = DetachedRecordOrchestrator([actionable])
        notification_queue = FakeNotificationQueue()
        service = InvestmentInsightDispatchService(
            FakeIngress(),
            notification_queue,
            FakeAIHandoff(),
            orchestrator,
        )

        result = service.dispatch([alert(actionable, context, "detached-stage")])

        self.assertEqual("typedb-and-ai-queued", result["status"])
        self.assertIsNone(actionable.inference_dispatch_decision)
        self.assertEqual(
            HANDOFF_AI,
            orchestrator.required_subject(actionable.subject_case_id).inference_dispatch_decision.route,
        )
        self.assertTrue(result["typedbCompanionOutcomes"][0]["queued"])


if __name__ == "__main__":
    unittest.main()
