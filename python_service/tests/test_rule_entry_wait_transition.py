import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

from stabilization_database import StabilizationDatabaseCase
from digital_twin.modules.decisions.contracts import decision_synthesis_from_relation_context
from digital_twin.modules.model_registry.domain.ontology_rulebox_catalog import (
    default_graph_inference_rules, governed_graph_inference_rules,
)
from digital_twin.modules.model_registry.domain.statistical_signals.graph_scoring import evaluate_market_hypothesis_contract
from digital_twin.modules.model_registry.domain.statistical_signals.measurements import measurement_packet
from digital_twin.modules.notifications.application.notification.rendering import NotificationRenderingService
from digital_twin.modules.notifications.domain.context_observation_notifications import (
    context_observation_delivery_decision, typedb_context_observation_contract,
)
from digital_twin.modules.notifications.domain.notification_ai_delivery import verified_typedb_direct_delivery_authorization
from digital_twin.modules.notifications.domain.notifications import NotificationJob
from digital_twin.modules.notifications.domain.relation_change import relation_change_summary
from digital_twin.modules.notifications.domain.relation_follow_up import delivery_snapshot
from digital_twin.modules.notifications.domain.rule_delivery_comparison import rule_delivery_comparison
from digital_twin.modules.notifications.domain.rule_dispatch_validity import rule_dispatch_validity
from digital_twin.modules.notifications.domain.rule_entry_wait_event import RULE_ID
from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
from digital_twin.modules.reasoning.application.investment_reasoning.decision_synthesis import V2GraphDecisionCandidateBuilder
from digital_twin.modules.reasoning.domain.compiled_rulebox import CompiledRuleboxEvaluator, compile_rulebox
from digital_twin.modules.reasoning.domain.entry_wait_evidence import attach_entry_wait_evidence
from digital_twin.modules.reasoning.domain.ontology_contracts import OntologyEntity, OntologyRelation, PortfolioOntology


FIRST = "2026-12-01T15:00:00Z"
NEXT = "2026-12-01T15:02:00Z"


def captured_state(price, at, *, capture_at=None, levels=("ma5", "ma20", "ma60"),
                   source="watchlist", clock_state="provider", averages=None):
    from digital_twin.infrastructure.compiled_rulebox_projection import inference_snapshot

    graph = PortfolioOntology("portfolio:test")
    averages = {**dict.fromkeys(levels, 100), **(averages or {})}
    subject = OntologyEntity("stock:PLTR", "Palantir", "stock", {
        "symbol": "PLTR", "source": source, "market": "US", "currency": "USD",
        "currentPrice": price, "sourceAsOf": at, "sourceTimestampState": clock_state, "marketSessionStatus": "open",
        "freshnessStatus": "fresh", "judgementEvidenceUsable": True, "maxAgeMinutes": 10,
        **averages,
    })
    graph.entities.extend([subject, OntologyEntity("role:watch", "watch", "position-role")])
    graph.relations.append(OntologyRelation(subject.entity_id, "role:watch", "HAS_POSITION_ROLE"))
    for name in levels:
        target = "key-level:PLTR:" + name
        graph.entities.append(OntologyEntity(target, name, "key-level", {"levelType": name,
            "value": round((price / averages[name] - 1) * 100, 2), "sourceAsOf": at, "freshnessStatus": "fresh",
            "judgementEvidenceUsable": True}))
        graph.relations.append(OntologyRelation(subject.entity_id, target, "HAS_TECHNICAL_INDICATOR"))
    raw = next(rule for rule in governed_graph_inference_rules() if rule.rule_id == RULE_ID)
    compiled = next(rule for rule in default_graph_inference_rules() if rule.rule_id == RULE_ID)
    scored = evaluate_market_hypothesis_contract(graph, subject, raw)
    predicate = next(c for c in compiled.conditions if c.relation_type == "HAS_MODEL_SIGNAL")
    release = predicate.target_property_filters["releaseId"]
    matched = scored["status"] == "matched"
    if matched:
        graph.entities.append(OntologyEntity("model:wait", "model", "statistical-model-hypothesis-evidence",
                                             dict(predicate.target_property_filters)))
        graph.relations.append(OntologyRelation(subject.entity_id, "model:wait", "HAS_MODEL_SIGNAL"))
    evaluated = CompiledRuleboxEvaluator(compile_rulebox([compiled.to_dict()])).evaluate(graph, symbols=["PLTR"], materialize=False)
    proof = inference_snapshot(evaluated, snapshot_id="abox:" + at, source_fingerprint="fingerprint:" + at,
                               account_id="acct", world_id="world", symbols=["PLTR"], as_of=capture_at or at, rules_hash="rules")
    proof["compiledExecutionProof"]["durable"] = True
    packet_name = "sourceMeasurements" if matched else "unmatchedMeasurements"
    model = {"releaseId": release, "observedAt": at, "sourceFeatureSnapshotId": "feature:" + at,
             "status": "supported" if matched else "not-supported", "contractMatched": matched,
             "freshnessCompatible": True, "failedConditionIds": scored["failedConditionIds"],
             "unknownConditionIds": scored["unknownConditionIds"], packet_name: measurement_packet(
                 RULE_ID, "PLTR", release, "feature:" + at, capture_at or at, scored[packet_name])}
    proof["modelEvidenceObservations"] = {"PLTR": {RULE_ID: model}}
    attach_entry_wait_evidence(proof, evaluated["entryWaitEvaluations"], capture_at or at)
    wait = (proof.get("entryWaitEvaluations") or {}).get("PLTR") or {}
    scope = {"symbol": "PLTR", "accountId": "acct", "worldId": "world",
             **{k: proof[k] for k in ("inferenceGenerationId", "sourceAboxSnapshotId")}}
    relation = {**scope, "source": "graphStoreInferenceBox", "graphStoreUsed": True, "fallbackUsed": False,
                "graphStoreInference": proof, "decision": {"basis": "graphStoreInferenceBox"},
                "facts": {"market": "US", "source": source, "sourceAsOf": at, "currentPrice": price},
                "subject": {"symbol": "PLTR", "market": "US"}, "entryWaitEvaluation": wait}
    return {"accountId": "acct", "symbol": "PLTR", "ontologyRelationContext": relation,
            "investmentSubjectDecisionCase": scope, "typedbObservationPublication": {"outcomeKind": "OBSERVATION"}}


def packet(context, prior=None):
    return rule_delivery_comparison(context, prior, stage="dispatch")["relationChangeEvidence"]


def received(first):
    return {**delivery_snapshot(first, "first-receipt", "acct"), "receiptJobId": "first-receipt", "deliveredAt": FIRST}


class RuleEntryWaitTransitionTests(unittest.TestCase):
    def test_boundary_rounding_explains_saved_ratio_without_changing_the_verdict(self):
        # The raw price is just below the nominal lower price, while the
        # authored decision uses the rounded percentage and includes -1%.
        context = captured_state(137.825, FIRST, averages={"ma5": 128.324, "ma20": 139.22275, "ma60": 183.73})
        stored = packet(context)
        frozen = deepcopy(stored)
        event, = stored["customerEvents"]
        state = event["entryWaitState"]
        self.assertEqual("applied", state["state"])
        self.assertEqual(-1, state["bands"]["ma20"]["distance"])
        self.assertLess(state["price"], state["bands"]["ma20"]["average"] * .99)
        job = NotificationJob.create("", account_id="acct", message_type="investmentInsight", context={
            **context, "displayTarget": "Palantir", "relationChangeEvidence": stored,
        })
        body = NotificationRenderingService().render(job)
        self.assertIn("20일 평균 기준 매수 대기 조건 충족", body.splitlines()[0])
        self.assertIn("현재가 $137.825", body)
        self.assertIn("판정값 -1%", body)
        self.assertIn("소수 둘째 자리까지 반올림", body)
        self.assertIn("환산 가격 범위는 참고값입니다", body)
        self.assertIn("판정 비율 기준 범위 안", body)
        self.assertNotIn("대기 범위 안에 있어 이동평균 기준으로는", body)
        self.assertEqual("verified", job.context["finalRuleEvidenceQuality"]["status"])
        self.assertEqual(frozen, stored)

        # The next release still explains what happened at that boundary.
        prior = received(stored)
        released = packet(captured_state(136, NEXT, averages={"ma5": 128.324, "ma20": 139.22275, "ma60": 183.73}), prior)
        summary = compact_rulebox_summary(released)
        self.assertIn("5·20·60일 평균 매수 대기 조건 해제", summary["checkTitle"])
        self.assertIn("이전 판정:", str(summary["sections"]))
        self.assertIn("판정 비율이 대기 기준을 충족했습니다", str(summary["sections"]))
        self.assertIn("$137.825", str(summary["sections"]))

    def test_final_text_contract_is_independent_of_template_and_preserves_checkpoints(self):
        source = packet(captured_state(101, FIRST))
        service = NotificationRenderingService(template_renderer=lambda _: "새 양식 본문")
        job = NotificationJob.create("새 양식 본문", account_id="acct", message_type="futureRuleNotice",
                                     context={"symbol": "PLTR", "relationChangeEvidence": source})
        text = service.render(job)
        for phrase in ("이동평균 근처 매수 대기", "모든 범위를 벗어나면 이 대기 조건이 풀립니다", "현재가 $101",
                       "20일 평균 기준", "범위 안", "고평가·저평가를 판단하지 않습니다"):
            self.assertIn(phrase, text)
        self.assertEqual(1, job.context["finalRuleEvidenceQuality"]["supplemented"])
        job.context["transportDelivery"] = {"message": text}
        self.assertEqual(text, service.render(job))
        del job.context["transportDelivery"]
        job.context["relationChangeEvidence"]["current"]["worldId"] = "another"
        self.assertNotIn("$101", service.render(job))
        self.assertEqual("unverified", job.context["finalRuleEvidenceQuality"]["status"])
        del job.context["relationChangeEvidence"]
        job.context["ruleEvidenceRequired"] = True
        self.assertIn("실제 비교값이 전달되지 않아", service.render(job))
        self.assertEqual("source-missing", job.context["finalRuleEvidenceQuality"]["reason"])

    def test_every_trigger_keeps_its_own_threshold_even_when_the_value_is_shared(self):
        from digital_twin.modules.notifications.application.notification.final_rule_evidence import ensure_final_rule_evidence
        stored = packet(captured_state(101, FIRST))
        current = stored["current"]
        current["rules"] = [{"id": str(i), "label": "검토 기준 " + str(i), "conditions": [
            {"field": "tradeStrength", "operator": ">=", "observedValue": 120,
             "resolvedThreshold": {"value": 90 + i}}]} for i in range(5)]
        stored["customerEvents"] = [{"eventId": r["id"], "sourceRuleIds": [r["id"]], "changeKind": "observed"}
                                    for r in current["rules"]]
        stored["customerEvents"].append({"eventId": "missing", "sourceRuleIds": ["missing"]})
        context = {"relationChangeEvidence": stored}
        body = ensure_final_rule_evidence("본문", context, "acct")
        for i in range(5):
            self.assertIn("검토 기준 " + str(i), body)
            self.assertIn(str(90 + i) + " 이상 / 확인값 120", body)
        self.assertIn("실제 비교값과 기준을 확인할 수 없습니다", body)
        self.assertEqual("partial", context["finalRuleEvidenceQuality"]["status"])
        self.assertEqual(body, ensure_final_rule_evidence(body, context, "acct"))

    def test_channel_gets_checked_bytes_even_if_caller_overwrites_the_rendered_message(self):
        from digital_twin.modules.notifications.application.notification.dispatch import NotificationDispatchService
        from unittest.mock import Mock
        source = packet(captured_state(101, FIRST))
        job = NotificationJob.create("원래 양식", account_id="acct", message_type="futureRuleNotice",
                                     context={"symbol": "PLTR", "relationChangeEvidence": source})
        NotificationRenderingService().render(job)
        notifier, queue = Mock(), Mock()
        notifier.send.return_value = SimpleNamespace(delivered=True, metadata={})
        service = NotificationDispatchService(queue, lambda _: notifier)
        service.deliver(job, {"acct": object()}, "변경된 양식")
        actual = notifier.send.call_args.args[0]
        receipt = queue.complete_delivery_attempt.call_args.kwargs["metadata"]
        self.assertIn("20일 평균 기준", actual)
        self.assertEqual(actual, receipt["renderedMessage"])
        self.assertEqual(receipt["messageSha256"], receipt["finalRuleEvidenceQuality"]["textSha256"])

    def test_wait_rule_does_not_erase_a_separate_candidate_or_invent_a_final_action(self):
        stored = packet(captured_state(101, FIRST))
        current = stored["current"]
        current["facts"] = [r for r in current["facts"] if r["id"] != "quantity"] + [{"id": "quantity", "value": 0}]
        brief = {k: current[k] for k in ("accountId", "worldId", "symbol", "sourceAboxSnapshotId", "inferenceGenerationId")}
        current["decisionBrief"] = {**brief, "authority": "typedb-materialized-decision-effects",
                                    "candidateActions": ["BUY", "HOLD"], "finalActionSelected": False, "action": "NO_ACTION"}
        text = str(compact_rulebox_summary(stored)["sections"])
        self.assertIn("종합 판단의 검토 후보: 신규 매수.", text)
        self.assertIn("이번에 매수나 매도를 결정하지 않았습니다.", text)
        before = deepcopy(current)
        before.update(receiptJobId="prior", deliveredAt=FIRST)
        before["sourceAboxSnapshotId"] = before["decisionBrief"]["sourceAboxSnapshotId"] = "prior-abox"
        stored["previous"] = before
        prior_state = {**deepcopy(stored["customerEvents"][0]["entryWaitState"]), "sourceAboxSnapshotId": "prior-abox"}
        stored["customerEvents"][0]["previousEntryWaitState"] = prior_state
        self.assertIn("직전과 같은 검토 후보: 신규 매수.", str(compact_rulebox_summary(stored)["sections"]))
        prior_state["sourceAboxSnapshotId"] = "different-abox"
        self.assertNotIn("직전과 같은 검토 후보", str(compact_rulebox_summary(stored)["sections"]))
        current["decisionBrief"]["worldId"] = "other"
        text = str(compact_rulebox_summary(stored)["sections"])
        self.assertNotIn("종합 판단의 검토 후보", text)
        self.assertNotIn("이번에 매수나 매도를 결정하지 않았습니다.", text)

    def test_wait_release_explains_verified_qualification_hold_separately(self):
        prior = received(packet(captured_state(101, FIRST)))
        context = captured_state(103, NEXT)
        stored = packet(context, prior)
        current = stored["current"]
        scope = {k: current[k] for k in ("accountId", "worldId", "symbol", "sourceAboxSnapshotId", "inferenceGenerationId")}
        synthesis = {**scope, "authority": "typedb-materialized-synthesis"}
        plan = {**synthesis, "version": "native-response-plan-v2", "pendingCandidates": [{
            "action": "BUY", "executionEligible": False, "pendingReason": "execution-qualification-pending",
            "supportingRuleIds": ["graph.watchlist.temporal.recovery_entry.v1"],
        }]}
        current["facts"] = [r for r in current["facts"] if r["id"] != "quantity"] + [{"id": "quantity", "value": 0}]
        brief = {**scope, "authority": "typedb-materialized-decision-effects", "candidateActions": ["BUY", "HOLD"],
                 "qualificationPending": True, "finalActionSelected": False, "action": "NO_ACTION",
                 "judgment": {**synthesis, "responsePlan": plan}}
        current["decisionBrief"] = brief

        def render():
            job = NotificationJob.create("", account_id="acct", message_type="investmentInsight", context={
                **context, "displayTarget": "Palantir", "relationChangeEvidence": stored,
            })
            return NotificationRenderingService().render(job)

        body = render()
        self.assertIn("5·20·60일 평균 매수 대기 조건 해제", body.splitlines()[0])
        self.assertIn("근거 방향: 방향 없음", body)
        self.assertIn("매매 검토 후보: 신규 매수 · 최종 판단: 신규 매수 보류", body)
        self.assertIn("이동평균 조건과 별개로 최종 판단은 신규 매수 보류입니다.", body)
        self.assertIn("성과 검증 기준을 아직 충족하지 못했습니다.", body)
        self.assertIn("20일 평균 기준 $99 ~ $101.5 · 범위 상단 위", body)

        plan["sourceAboxSnapshotId"] = "different-abox"
        body = render()
        self.assertNotIn("성과 검증 기준을 아직 충족하지 못했습니다.", body)
        self.assertIn("이번에 매수나 매도를 결정하지 않았습니다.", body)

    def test_wait_notice_reports_removed_buy_from_a_scoped_non_wait_receipt(self):
        stored = packet(captured_state(101, NEXT))
        current = stored["current"]
        identity = {k: current[k] for k in ("accountId", "worldId", "symbol", "sourceAboxSnapshotId", "inferenceGenerationId")}
        current["decisionBrief"] = {**identity, "authority": "typedb-materialized-decision-effects",
                                    "candidateActions": [], "finalActionSelected": False, "action": "NO_ACTION"}
        prior = deepcopy(current)
        prior.update(receiptJobId="prior", deliveredAt=FIRST, sourceAboxSnapshotId="prior-abox")
        prior["decisionBrief"].update(sourceAboxSnapshotId="prior-abox", candidateActions=["BUY"])
        stored["previous"] = prior
        self.assertFalse(stored["customerEvents"][0].get("previousEntryWaitState"))
        summary = compact_rulebox_summary(stored)
        text = str(summary["sections"])
        self.assertIn("직전 알림의 신규 매수 후보는 이번 검토 목록에 없습니다.", text)
        self.assertIn("종합 매매 결정은 내리지 않았습니다", text)
        self.assertIn("이전 대기 상태를 비교할 기록은 없습니다", text)
        self.assertIn("시스템이 새 시세로", text)
        self.assertNotIn("확인하세요", text)
        for changes in ({"deliveredAt": ""}, {"deliveredAt": "2026-12-30T00:00:00Z"}, {"symbol": "OTHER"}):
            stored["previous"] = {**prior, **changes}
            self.assertNotIn("직전 알림의 신규 매수 후보", str(compact_rulebox_summary(stored)["sections"]))

    def test_wait_and_release_work_through_receipt_comparison_and_rendering(self):
        first_context = captured_state(101, FIRST)
        self.assertEqual("NO_ACTION", typedb_context_observation_contract(first_context)["action"])
        self.assertEqual("send", context_observation_delivery_decision(first_context)["decision"])
        first = packet(first_context)
        self.assertEqual("entry-wait-applied", first["customerEvents"][0]["changeKind"])
        initial = compact_rulebox_summary(first)
        self.assertEqual("20일 평균 매수 대기 범위 안", initial["checkTitle"])
        self.assertNotIn("안에 들어", initial["lead"])
        self.assertIn("비교할 기록은 없습니다", str(initial["sections"]))
        first_receipt = received(first)
        self.assertFalse(packet(captured_state(101, NEXT), first_receipt)["eligible"])
        self.assertFalse(packet(captured_state(103, FIRST), first_receipt)["eligible"])
        released = captured_state(103, NEXT, clock_state="provider-execution", averages={"ma20": 105})
        self.assertFalse(packet(released)["eligible"])
        delivery = context_observation_delivery_decision({**released, "ruleNotificationReceiptBaseline": first_receipt})
        self.assertEqual("send", delivery["decision"])
        stored = packet(released, first_receipt)
        self.assertEqual("entry-wait-released", stored["customerEvents"][0]["changeKind"])
        self.assertFalse(stored["current"]["hypotheses"])
        synopsis = str(compact_rulebox_summary(stored)["sections"])
        prior_application = "이전 대기 적용 시세 (12/02 00:00 KST) $101 → 현재가 $103"
        self.assertIn(prior_application, synopsis)
        self.assertIn("이 대기 규칙의 이전 비교 시세 (12/02 00:00 KST)에서는", synopsis)
        self.assertIn("범위 상단 위", synopsis)
        self.assertIn("$101 → 현재가 $103", str(relation_change_summary(stored)["sections"]))
        job = NotificationJob.create("", account_id="acct", message_type="investmentInsight", context={
            **released, "displayTarget": "Palantir", "relationChangeEvidence": stored,
        })
        NotificationRenderingService.apply_investment_presentation_contract(job)
        body = job.context["readableMessage"]
        self.assertIn("Palantir · 5·20·60일 평균 매수 대기 조건 해제", body.splitlines()[0])
        self.assertIn("주가가 여러 이동평균 대기 범위 중 하나에 들어 있으면 매수를 미룹니다", body)
        self.assertIn("평균 대비 -1% ~ +1.5%", body)
        self.assertIn("고평가·저평가를 판단하지 않습니다", body)
        self.assertIn(prior_application, body)
        self.assertIn("가장 가까운 경계는 20일 평균 기준 약 $103.95", body)
        for expected in ("5일 평균 기준 $99 ~ $101.5 · 범위 상단 위",
                         "20일 평균 기준 $103.95 ~ $106.57 · 범위 하단 아래",
                         "60일 평균 기준 $99 ~ $101.5 · 범위 상단 위"):
            self.assertIn(expected, body)
        self.assertEqual("passed", job.context["customerInvestmentDocumentQuality"]["status"])
        final = NotificationRenderingService().render(job)
        self.assertIn("Palantir · 5·20·60일 평균 매수 대기 조건 해제", final.splitlines()[0])
        self.assertEqual(1, final.count("근거 방향: 방향 없음"))
        self.assertNotIn("매매 검토 후보:", final, "no scoped decision was saved for this fixture")
        self.assertIn(prior_application, final)
        self.assertTrue(rule_dispatch_validity(stored, now=datetime.fromisoformat("2026-12-01T15:04:00+00:00"))["allowed"])
        self.assertFalse(rule_dispatch_validity(stored, now=datetime.fromisoformat("2026-12-01T15:13:00+00:00"))["allowed"])
        same_subject = received(stored)
        self.assertFalse(packet(released, same_subject)["eligible"])
        reapplied = packet(captured_state(101, "2026-12-03T15:00:00Z"), same_subject)
        reapplied_summary = compact_rulebox_summary(reapplied)
        self.assertEqual("20일 평균 매수 대기 범위 재진입", reapplied_summary["checkTitle"])
        self.assertIn("이전 대기 해제 시세 (12/02 00:02 KST) $103 → 현재가 $101", str(reapplied_summary["sections"]))
        self.assertIn("이 대기 규칙의 이전 비교 시세 (12/02 00:02 KST)에서는", str(reapplied_summary["sections"]))
        mixed_receipt = {**first_receipt, "symbol": "TSLA"}
        self.assertFalse(packet(released, mixed_receipt)["eligible"])

        intervening = deepcopy(first_receipt)
        intervening.update(receiptJobId="later-relation-receipt", deliveredAt="2026-12-01T15:01:00Z")
        intervening["entryWaitEvaluation"]["price"] = 100
        later = packet(released, intervening)
        sections = str(compact_rulebox_summary(later)["sections"])
        self.assertIn(prior_application, sections)
        self.assertNotIn("$100 → 현재가 $103", sections)

    def test_candidate_and_final_admission_are_bound_to_the_wait_and_receipt(self):
        first = captured_state(101, FIRST)
        baseline = {}
        queue = SimpleNamespace(entry_wait_receipt_baseline=lambda *_: baseline)
        builder = V2GraphDecisionCandidateBuilder({}, SimpleNamespace(sent={}), delivery_history_store=queue)
        snapshot = SimpleNamespace(account_id="acct", account_label="시험", positions=[], watchlist=[],
                                   generated_at=FIRST, metadata={})

        def candidate(context):
            relation = context["ontologyRelationContext"]
            return builder._base_event(snapshot, relation, decision_synthesis_from_relation_context("acct", relation))

        self.assertEqual("WATCH", candidate(first).severity)
        baseline = received(packet(first))
        self.assertIsNone(candidate(captured_state(101, NEXT)))
        release = captured_state(103, NEXT)
        competing = {**release, "v2DecisionSynthesis": {"eligibleHypothesisIds": ["another-hypothesis"],
                                                        "graphCandidateAction": "BUY"}}
        self.assertNotEqual("typedb-entry-wait-observation",
                            typedb_context_observation_contract(competing).get("messageClass"))
        event = candidate(release)
        self.assertIsNotNone(event)
        self.assertFalse(event.metadata["requiresAiJudgement"])
        release.update({"ruleNotificationReceiptBaseline": baseline,
                        "preDecisionDeliveryCadence": {"eligible": False}})
        section = release["investmentSubjectDecisionCase"]
        section.update(subjectCaseId="case", candidateFingerprint="candidate")
        release.update({
            "notificationDecisionOwner": "typedb",
            "notificationAiBypass": {"status": "typedb-direct"},
            "inferenceDispatchDecision": {"route": "PUBLISH_TYPEDB",
                **{k: section[k] for k in ("subjectCaseId", "candidateFingerprint", "inferenceGenerationId")}},
            "relationChangeEvidence": packet(release, baseline),
            "contextObservationDeliveryDecision": context_observation_delivery_decision(release),
        })
        self.assertEqual("correction", verified_typedb_direct_delivery_authorization(release)["cadenceTier"])
        release["inferenceDispatchDecision"]["candidateFingerprint"] = "another-candidate"
        self.assertFalse(verified_typedb_direct_delivery_authorization(release))

    def test_missing_market_or_account_proof_cannot_release(self):
        baseline = received(packet(captured_state(101, FIRST)))
        for suspect in (captured_state(103, NEXT, levels=("ma5", "ma60")),
                        captured_state(103, NEXT, source="holding"),
                        captured_state(103, NEXT, clock_state="fetched"),
                        captured_state(103, "2026-12-01T22:00:00Z"),
                        captured_state(103, NEXT, capture_at="2026-12-01T15:13:00Z")):
            self.assertFalse(packet(suspect, baseline)["eligible"])
        tampered = deepcopy(packet(captured_state(103, NEXT), baseline))
        tampered["customerEvents"][0]["entryWaitState"]["price"] = 104
        self.assertFalse(rule_dispatch_validity(tampered, now=datetime.fromisoformat("2026-12-01T15:04:00+00:00"))["allowed"])

    def test_portfolio_projection_exposes_wait_without_a_hypothesis(self):
        from dataclasses import replace
        from unittest.mock import Mock
        from digital_twin.infrastructure.compiled_rulebox_projection import (
            CompiledPortfolioProjectionRecorder, FrozenRuleboxRepository,
        )
        from digital_twin.modules.decisions.application.investment_insight_dispatch_service import InvestmentInsightDispatchService
        from digital_twin.modules.portfolio.domain.portfolio import AccountSnapshot, PortfolioSummary, Position
        from digital_twin.modules.reasoning.application.independent_reasoning_engine import V2ReasoningEngine
        from digital_twin.modules.reasoning.application.investment_reasoning.orchestrator import InvestmentReasoningOrchestrator
        from digital_twin.modules.reasoning.application.statistical_signals.service import StatisticalSignalPipelineService
        from digital_twin.modules.reasoning.domain.independent_reasoning import independent_reasoning_request
        from digital_twin.modules.reasoning.domain.ontology_inference_context import relation_contexts_from_snapshot
        from digital_twin.modules.reasoning.infrastructure.static_seed.artifact import ontology_release_seed_artifact
        from test_compiled_rulebox_projection import MemoryAudit
        from test_independent_reasoning_engine import descriptor, source_event
        from test_investment_insight_dispatch_service import FakeIngress, FakeNotificationQueue

        rules = [rule for rule in default_graph_inference_rules() if rule.rule_id == RULE_ID]
        signal_condition = next(c for c in rules[0].conditions if c.relation_type == "HAS_MODEL_SIGNAL")
        signals = StatisticalSignalPipelineService(
            feature_snapshot_store=SimpleNamespace(upsert=lambda _: True),
            signal_store=SimpleNamespace(save=lambda _: {"status": "changed"}),
            model_release_ids=(signal_condition.target_property_filters["releaseId"],),
        )
        def temporal_windows(*_, as_of):
            cutoff = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
            observations = []
            for index, historical_price in enumerate([77, 81, 85, 89, 94, 99], start=1):
                observed = (cutoff - timedelta(days=6 - index, minutes=5)).isoformat()
                observations.append({"bucketAt": observed, "sourceAsOf": observed, "currentPrice": historical_price,
                                     "dataQuality": "actual", "ma20Distance": 8.0, "ma60Distance": 8.0})
            return {"PLTR": {"20D": observations}}

        repository = FrozenRuleboxRepository(ontology_release_seed_artifact(rules))
        recorder = CompiledPortfolioProjectionRecorder(
            repository, settings={}, projection_run_store=MemoryAudit(),
            statistical_signal_service=signals,
            market_time_series_store=SimpleNamespace(load_temporal_windows=temporal_windows),
            frozen_rulebox_catalog=repository.rulebox_snapshot(), frozen_tbox_metadata=repository.active_tbox_metadata(),
        )

        def project(price, at):
            position = Position("PLTR", "Palantir", market="US", currency="USD", source="watchlist",
                current_price=price, ma5=100, ma20=100, ma60=100, source_as_of=at, updated_at=at,
                source_fetched_at=at, source_timestamp_state="provider", quote_source="Fixture",
                data_quality="actual", freshness_status="fresh", indicator_as_of=at,
                indicator_fetched_at=at, market_session="regular", real_time=True)
            snapshot = AccountSnapshot("acct", "시험", "fixture", "live", "ok", at,
                                      PortfolioSummary(0, 0, 0, [], [], 0), watchlist=[position])
            result = recorder.record_snapshot(snapshot, ["PLTR"])
            proof = result["inferenceBox"]
            wait = (proof.get("entryWaitEvaluations") or {}).get("PLTR") or {}
            model = ((proof.get("modelEvidenceObservations") or {}).get("PLTR") or {}).get(RULE_ID) or {}
            self.assertIn("state", wait, {k: model.get(k) for k in ("status", "score", "strengthBand",
                "eligibilityStatus", "freshnessCompatible", "failedConditionIds", "unknownConditionIds")})
            self.assertEqual(proof, recorder.projection_run_store.completed.result_payload["compiledInferenceBox"])
            relation = relation_contexts_from_snapshot(snapshot)["PLTR"]
            return snapshot, result, {"accountId": "acct", "symbol": "PLTR", "ontologyRelationContext": relation,
                    "investmentSubjectDecisionCase": {"symbol": "PLTR",
                        **{k: proof[k] for k in ("accountId", "worldId", "sourceAboxSnapshotId", "inferenceGenerationId")}},
                    "typedbObservationPublication": {"outcomeKind": "OBSERVATION"}}

        _, _, first = project(101, FIRST)
        applied = packet(first)
        self.assertEqual("entry-wait-applied", applied["customerEvents"][0]["changeKind"])
        snapshot, projection, next_context = project(103, NEXT)
        baseline = received(applied)
        released = packet(next_context, baseline)
        self.assertEqual("entry-wait-released", released["customerEvents"][0]["changeKind"])
        self.assertFalse(released["current"]["hypotheses"])

        cases = {}
        def save(case):
            cases[case.case_id] = case
            return case
        repository = SimpleNamespace(save=save, get=cases.get, get_by_request=lambda _: None)
        queue, ai = FakeNotificationQueue(), Mock()
        queue.entry_wait_receipt_baseline = lambda *_: baseline
        orchestrator = InvestmentReasoningOrchestrator(repository)
        dispatcher = InvestmentInsightDispatchService(FakeIngress(), queue, ai, orchestrator,
            notification_receipt_reader=lambda *_: baseline, legacy_ai_handoff_enabled=False)
        engine = V2ReasoningEngine(
            replace(descriptor(), deployment_id="entry-wait:test", status="active", graph_store_binding="compiled-rulebox"),
            SimpleNamespace(assemble=lambda _: {"status": "ready", "preflight": {"ready": True}, "snapshots": [snapshot]}),
            SimpleNamespace(execute=lambda _request, _snapshots: {"acct": projection}),
            V2GraphDecisionCandidateBuilder({}, SimpleNamespace(sent={}), delivery_history_store=queue),
            delivery_authorized_provider=lambda: True, reasoning_orchestrator=orchestrator,
            insight_dispatch_service=dispatcher,
        )
        request = independent_reasoning_request("entry-wait:test", [source_event("PLTR", ["acct"])])
        engine.execute(request)
        self.assertEqual(1, len(queue.jobs))
        job = next(iter(queue.jobs.values()))
        self.assertEqual("PUBLISH_TYPEDB", job.context["inferenceDispatchDecision"]["route"])
        self.assertEqual("OBSERVATION", job.context["investmentSubjectDecisionCase"]["publication"]["outcomeKind"])
        ai.assert_not_called()


class RuleEntryWaitReceiptTests(StabilizationDatabaseCase):
    def test_latest_delivered_receipt_is_scoped_and_rechecked_under_the_delivery_gate(self):
        first = packet(captured_state(101, FIRST))

        def record(account="acct", symbol="PLTR", world="world", delivered=True):
            job = NotificationJob.create("", account_id=account, message_type="investmentInsight", context={"symbol": symbol})
            snapshot = {**delivery_snapshot(first, job.job_id, account), "symbol": symbol, "worldId": world}
            audit = {"accountId": account, "messageType": "investmentInsight",
                     "notificationSubject": {"accountId": account, "symbol": symbol}, "relationChangeSnapshot": snapshot}
            attempt = self.notifications.start_delivery_attempt(job, "telegram", "account", audit)
            self.notifications.complete_delivery_attempt(job, attempt, delivered, metadata=audit)
            return job

        first_job = record()
        record(account="other")
        record(symbol="TSLA")
        record(world="other-world")
        record(delivered=False)
        baseline = self.notifications.entry_wait_receipt_baseline("acct", "PLTR", "world")
        self.assertEqual(first_job.job_id, baseline["receiptJobId"])
        candidate = NotificationJob.create("", account_id="acct", message_type="investmentInsight",
                                          context=captured_state(103, NEXT))
        decision = self.notifications.recheck_delivery_cadence(candidate)
        self.assertTrue(decision["allowed"])
        self.assertEqual("correction", decision["tier"])
        self.assertEqual("entry-wait-released", candidate.context["relationChangeEvidence"]["customerEvents"][0]["changeKind"])
