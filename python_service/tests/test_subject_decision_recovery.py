import unittest
from types import SimpleNamespace

from digital_twin.modules.reasoning.application.investment_reasoning.orchestrator import InvestmentReasoningOrchestrator
from digital_twin.modules.decisions.domain.investment_reasoning.subject_case import (
    ABSTAIN,
    OBSERVATION,
    REVIEW_ONLY,
    SUBJECT_ABSTAINED,
    SUBJECT_OBSERVATION,
    SUBJECT_READY,
    SUBJECT_REVIEW_ONLY,
    SUPPRESSED,
)
from digital_twin.modules.decisions.domain.investment_reasoning import (
    CASE_DECISION_SYNTHESIZED, PUBLISH_TYPEDB, InferenceDispatchDecision,
)
from test_investment_insight_dispatch_service import subject_case


class Repository:
    def __init__(self, item=None):
        self.item = item

    def save(self, value):
        self.item = value
        return value

    def get(self, case_id):
        if self.item is not None and self.item.case_id == case_id:
            return self.item
        return None


class Candidate:
    fingerprint = "candidate:fingerprint"
    disposition_code = "NO_MATERIAL_PREDICTIVE_RULE_MATCH"
    rule_coverage_state = "no-material-match"


class StaleCase:
    def __init__(self):
        self.subject_case_id = "subject:stale"
        self.stage = SUBJECT_READY
        self.publication = None
        self.abstention = None
        self.candidate_set = Candidate()
        self.ai_judgment = None
        self.final_decision = None
        self.notification_job_id = ""
        self.delivery_state = "not-requested"
        self.inference_dispatch_decision = None

    def mark(self, stage, reason="", details=None):
        del reason, details
        self.stage = stage

    def mark_delivery(self, state, reason=""):
        del reason
        self.delivery_state = state

    def record_inference_dispatch(self, decision):
        self.inference_dispatch_decision = decision


class SubjectStore:
    def __init__(self, stale_case):
        self.stale_case = stale_case
        self.saved = []

    def stale_ready(self, max_age_minutes=30, limit=100):
        del max_age_minutes, limit
        return [self.stale_case]

    def get(self, subject_case_id):
        return self.stale_case if subject_case_id == self.stale_case.subject_case_id else None

    def save(self, subject_case):
        self.saved.append(subject_case)
        return subject_case

    def get_with_connection(self, connection, subject_case_id):
        self.read_connection = connection
        return self.get(subject_case_id)

    def save_with_connection(self, connection, subject_case):
        self.write_connection = connection
        self.saved.append(subject_case)


class SubjectDecisionRecoveryTests(unittest.TestCase):
    def test_stale_recovery_preserves_an_existing_publication_route(self):
        for state in ("not-requested", "queued", "delivered"):
            with self.subTest(state=state):
                subject = subject_case(
                    "subject:stale-publish", action_authority="originate",
                    eligible=("hypothesis:stale",), outcome=SUBJECT_READY,
                )
                subject.publication = None
                dispatch = InferenceDispatchDecision.create(subject, PUBLISH_TYPEDB, "material", "Notify")
                subject.record_inference_dispatch(dispatch)
                admitted = state != "not-requested"
                if admitted:
                    subject.notification_job_id = "notification:existing"
                    subject.mark_delivery(state, "Existing delivery")
                store = SubjectStore(subject)
                orchestrator = InvestmentReasoningOrchestrator(Repository(), subject_case_repository=store)

                self.assertEqual((subject,), orchestrator.recover_stale_subject_cases())
                self.assertEqual(dispatch, subject.inference_dispatch_decision)
                self.assertEqual(state if admitted else "archived", subject.delivery_state)
                self.assertEqual("notification:existing" if admitted else "", subject.notification_job_id)
                self.assertEqual(OBSERVATION if admitted else SUPPRESSED, subject.publication.outcome_kind)
                self.assertEqual((), orchestrator.recover_stale_subject_cases())

    def assert_subject_delivery_keeps_actual_outbox_reason_separate_from_hypothesis_readiness(self):
        subject = StaleCase()
        store = SubjectStore(subject)
        orchestrator = InvestmentReasoningOrchestrator(Repository(), subject_case_repository=store)
        context = {
            "investmentSubjectDecisionCaseId": subject.subject_case_id,
            "v2DecisionSynthesis": {"disposition_code": "HYPOTHESIS_QUALIFICATION_PENDING"},
            "decisionReconciliation": {"notificationDecision": "send", "reasonCode": "verified-investment-insight-condition",
                                       "deliveryPolicy": {"pushValueClass": "verified-investment-insight-condition"}},
        }
        for code in ("unchanged_investment_insight", "ai_failure_web_history", "duplicate_notification_key"):
            result = orchestrator.decision_delivery_reconciled(context, {
                "queued": False, "notificationJobId": "attempted-job", "reason": code, "reasonCode": code,
            })
            self.assertEqual(code, result.delivery_reason_code)
            self.assertFalse(result.delivery_eligible)
            self.assertEqual("", result.notification_job_id)
            self.assertEqual("web-history", result.delivery_value_class)
        result = orchestrator.decision_delivery_reconciled(context, {
            "queued": True, "notificationJobId": "queued-job", "reasonCode": "verified-investment-insight-condition",
        })
        self.assertTrue(result.delivery_eligible)
        self.assertEqual("queued-job", result.notification_job_id)
        self.assertEqual("verified-investment-insight-condition", result.delivery_reason_code)
        transaction = object()
        result = orchestrator.decision_delivery_reconciled(
            context,
            {"queued": False, "reasonCode": "transactional-suppression"},
            connection=transaction,
        )
        self.assertIs(transaction, store.read_connection)
        self.assertIs(transaction, store.write_connection)
        self.assertEqual("transactional-suppression", result.delivery_reason_code)
        subject.stage = SUBJECT_REVIEW_ONLY
        subject.publication = SimpleNamespace(outcome_kind=REVIEW_ONLY)
        context["deliverySuppressionReason"] = "account_delivery_disabled"
        orchestrator.notification_suppressed(context, "account delivery disabled")
        self.assertEqual("suppressed", subject.delivery_state)
        self.assertFalse(subject.delivery_eligible)
        self.assertEqual("account_delivery_disabled", subject.delivery_reason_code)
        self.assertEqual(REVIEW_ONLY, subject.publication.outcome_kind)
        self.assertEqual(SUBJECT_REVIEW_ONLY, subject.stage)

    def test_batch_context_suppression_resolves_and_closes_the_scoped_subject(self):
        self.assert_subject_delivery_keeps_actual_outbox_reason_separate_from_hypothesis_readiness()
        subject = StaleCase()
        subject.subject_case_id = "subject:scoped"
        subject.batch_case_id = "case:batch"
        subject.account_id = "default"
        subject.symbol = "000660"
        subject.final_decision = object()

        class ScopedSubjectStore(SubjectStore):
            def for_batch(self, batch_case_id):
                return [subject] if batch_case_id == subject.batch_case_id else []

        store = ScopedSubjectStore(subject)
        orchestrator = InvestmentReasoningOrchestrator(
            Repository(),
            subject_case_repository=store,
        )

        orchestrator.notification_suppressed({
            "investmentReasoningCaseId": "case:batch",
            "accountId": "default",
            "rawSymbol": "000660",
            "notificationJobId": "notification:1",
        }, "unchanged graph")

        self.assertEqual("suppressed", subject.delivery_state)
        self.assertEqual("notification:1", subject.notification_job_id)

    def test_stale_ready_candidate_becomes_explicit_abstention(self):
        self._assert_stale_undispatched_candidate_is_archived_as_observation()
        self._assert_batch_handoff_closes_unselected_subjects_immediately()
        stale_case = StaleCase()
        stale_case.inference_dispatch_decision = SimpleNamespace(route="HANDOFF_AI")
        store = SubjectStore(stale_case)
        orchestrator = InvestmentReasoningOrchestrator(
            Repository(),
            subject_case_repository=store,
        )

        recovered = orchestrator.recover_stale_subject_cases(30, 10)

        self.assertEqual(1, len(recovered))
        self.assertEqual(SUBJECT_ABSTAINED, stale_case.stage)
        self.assertEqual("stale-ready-ai-handoff-missed", stale_case.abstention.reason_code)
        self.assertEqual(ABSTAIN, stale_case.publication.outcome_kind)
        self.assertEqual([stale_case], store.saved)

        orchestrator.notification_published({
            "investmentSubjectDecisionCaseId": stale_case.subject_case_id,
        })
        self.assertEqual(SUBJECT_ABSTAINED, stale_case.stage)
        self.assertEqual("delivered", stale_case.delivery_state)

        reconciled_case = StaleCase()
        reconciled_case.stage = "VALIDATED"
        reconciled_case.delivery_state = "awaiting-ai"

        class ReconciliationStore(SubjectStore):
            def stale_ready(self, max_age_minutes=30, limit=100):
                return []

            def stale_delivery_reconciliations(self, max_age_minutes=5, limit=100):
                return [{
                    "subjectCase": reconciled_case,
                    "context": {
                        "investmentSubjectDecisionCaseId": reconciled_case.subject_case_id,
                        "decisionReconciliation": {
                            "notificationDecision": "suppress",
                            "reasonCode": "initial_graph_baseline",
                        },
                    },
                    "deliveryOutcome": {
                        "queued": False,
                        "status": "web-only",
                        "reasonCode": "initial_graph_baseline",
                    },
                }]

        reconciliation_store = ReconciliationStore(reconciled_case)
        reconciliation_orchestrator = InvestmentReasoningOrchestrator(
            Repository(),
            subject_case_repository=reconciliation_store,
        )
        repaired = reconciliation_orchestrator.recover_stale_subject_cases(30, 10)
        self.assertEqual((reconciled_case,), repaired)
        self.assertEqual("suppressed", reconciled_case.delivery_state)
        self.assertEqual("initial_graph_baseline", reconciled_case.delivery_reason_code)

    def _assert_stale_undispatched_candidate_is_archived_as_observation(self):
        stale_case = StaleCase()
        store = SubjectStore(stale_case)
        orchestrator = InvestmentReasoningOrchestrator(
            Repository(),
            subject_case_repository=store,
        )

        recovered = orchestrator.recover_stale_subject_cases(30, 10)

        self.assertEqual(1, len(recovered))
        self.assertEqual(SUBJECT_OBSERVATION, stale_case.stage)
        self.assertEqual(OBSERVATION, stale_case.publication.outcome_kind)
        self.assertEqual("ARCHIVE", stale_case.inference_dispatch_decision.route)
        self.assertEqual("archived", stale_case.delivery_state)
        self.assertIsNone(stale_case.abstention)

    def _assert_batch_handoff_closes_unselected_subjects_immediately(self):
        subject = StaleCase()
        subject.batch_case_id = "case:batch-handoff"

        class BatchStore(SubjectStore):
            def for_batch(self, batch_case_id):
                return [subject] if batch_case_id == subject.batch_case_id else []

        class BatchCase:
            case_id = "case:batch-handoff"
            stage = CASE_DECISION_SYNTHESIZED
            subject_case_ids = (subject.subject_case_id,)

            def transition(self, stage, _reason, _details=None):
                self.stage = stage

        store = BatchStore(subject)
        orchestrator = InvestmentReasoningOrchestrator(
            Repository(BatchCase()),
            subject_case_repository=store,
        )

        reasoning_case = orchestrator.batch_handoff_completed(
            "case:batch-handoff",
            "selected subjects handed off",
        )

        self.assertEqual(SUBJECT_OBSERVATION, subject.stage)
        self.assertEqual(OBSERVATION, subject.publication.outcome_kind)
        self.assertEqual("archived", subject.delivery_state)
        self.assertEqual("COMPLETED", reasoning_case.stage)

        observation = StaleCase()
        observation.subject_case_id = "subject:mstr"
        observation.batch_case_id = "case:mixed"
        observation.symbol = "MSTR"
        actionable = StaleCase()
        actionable.subject_case_id = "subject:nvda"
        actionable.batch_case_id = "case:mixed"
        actionable.symbol = "NVDA"

        class MixedSubjectStore:
            def __init__(self, values):
                self.values = values

            def get(self, subject_case_id):
                return next((item for item in self.values if item.subject_case_id == subject_case_id), None)

            def for_batch(self, batch_case_id):
                return [item for item in self.values if item.batch_case_id == batch_case_id]

            def save(self, subject_case):
                return subject_case

        reasoning_case = SimpleNamespace(
            case_id="case:mixed",
            stage=CASE_DECISION_SYNTHESIZED,
            inference_result=SimpleNamespace(trace_complete=True),
            decision_syntheses=(
                SimpleNamespace(
                    symbol="MSTR",
                    graph_candidate_action="NO_ACTION",
                    eligible_hypothesis_ids=(),
                ),
                SimpleNamespace(
                    symbol="NVDA",
                    graph_candidate_action="HOLD",
                    eligible_hypothesis_ids=("hypothesis:nvda",),
                ),
            ),
        )
        orchestrator = InvestmentReasoningOrchestrator(
            Repository(reasoning_case),
            subject_case_repository=MixedSubjectStore([observation, actionable]),
        )

        orchestrator.context_observation_validated(
            reasoning_case.case_id,
            subject_symbols=["MSTR"],
        )

        self.assertEqual(SUBJECT_OBSERVATION, observation.stage)
        self.assertEqual(OBSERVATION, observation.publication.outcome_kind)
        self.assertEqual(SUBJECT_READY, actionable.stage)
        self.assertIsNone(actionable.publication)

        qualification_pending = StaleCase()
        qualification_pending.subject_case_id = "subject:nvda:qualification"
        qualification_pending.batch_case_id = "case:qualification"
        qualification_pending.symbol = "NVDA"
        qualification_case = SimpleNamespace(
            case_id="case:qualification",
            stage=CASE_DECISION_SYNTHESIZED,
            inference_result=SimpleNamespace(trace_complete=True),
            decision_syntheses=(SimpleNamespace(
                symbol="NVDA",
                action_authority="originate",
                disposition_code="HYPOTHESIS_QUALIFICATION_PENDING",
                eligible_hypothesis_ids=("hypothesis:nvda",),
                execution_eligible_hypothesis_ids=(),
            ),),
        )
        qualification_orchestrator = InvestmentReasoningOrchestrator(
            Repository(qualification_case),
            subject_case_repository=MixedSubjectStore([qualification_pending]),
        )

        qualification_orchestrator.review_observation_validated(
            qualification_case.case_id,
            subject_symbols=["NVDA"],
        )

        self.assertEqual(SUBJECT_REVIEW_ONLY, qualification_pending.stage)
        self.assertEqual(
            REVIEW_ONLY,
            qualification_pending.publication.outcome_kind,
        )


if __name__ == "__main__":
    unittest.main()
