"""Exact measurements, native combination authority and concise delivery."""

from copy import deepcopy
from dataclasses import replace
import unittest

from digital_twin.modules.model_registry.domain.ontology_rulebox_catalog import (
    default_graph_inference_rules, governed_graph_inference_rules,
)
from digital_twin.modules.model_registry.domain.ontology_rulebox_governance import rulebox_semantic_violations
from digital_twin.modules.model_registry.domain.statistical_signals.graph_scoring import score_graph_hypothesis_contracts
from digital_twin.modules.model_registry.domain.statistical_signals.measurements import measurement_packet, verified_measurement_packet
from digital_twin.modules.reasoning.domain.ontology_contracts import OntologyEntity, OntologyRelation, PortfolioOntology
from digital_twin.modules.reasoning.domain.portfolio_ontology_statistical_concepts import add_position_statistical_signal_concepts
from digital_twin.modules.decisions.domain.investment_reasoning.evidence_composition import native_evidence_composition
from digital_twin.modules.notifications.domain.composed_rule_presentation import exact_measurements, composition_explanation
from digital_twin.modules.reasoning.infrastructure.typeql import typedb_native_match_query
from test_statistical_signals import feature_snapshot
from functools import lru_cache


RATE = "graph.macro.rate.fall.confirmed_support.v1"
RELATIVE = "graph.market_proxy.relative_resilience.support.v1"
AT = "2026-08-10T07:00:00Z"
IDENTITY = dict(accountId="account-1", symbol="NVDA", worldId="world:test",
                inferenceGenerationId="generation:1", sourceAboxSnapshotId="abox:1")


def scored_nodes():
    graph = PortfolioOntology("world:test")
    graph.entities.append(OntologyEntity("stock:NVDA", "Nvidia", "stock",
        dict(symbol="NVDA", source="holding", priceChangeRate=.5, ma20Distance=-1, sourceAsOf=AT)))
    for kind, rel, props in [
        ("factor-sensitivity", "HAS_FACTOR_SENSITIVITY", dict(factor="rate", sensitivityLevel="high")),
        ("interest-rate", "HAS_RATE_SENSITIVITY", dict(rateSeriesId="DGS10", delta5dBp=-21, sourceAsOf="2026-08-07")),
        ("relative-performance-observation", "HAS_RELATIVE_PERFORMANCE",
         dict(dataState="sufficient", proxySymbol="IEF", comparisonWindow="session-change",
              proxyChangeRate=-2.5, stockChangeRate=.5, relativeReturnPct=3, sourceAsOf=AT, proxySourceAsOf=AT)),
    ]:
        entity = OntologyEntity(kind + ":NVDA", kind, kind, props)
        graph.entities.append(entity)
        graph.relations.append(OntologyRelation("stock:NVDA", entity.entity_id, rel))
    rules = [r for r in governed_graph_inference_rules() if r.rule_id in {RATE, RELATIVE}]
    snapshots = score_graph_hypothesis_contracts(graph, feature_snapshot(), rules)
    bundle = next(s.to_dict() for s in snapshots if s.signals)
    projected = PortfolioOntology("world:test")
    add_position_statistical_signal_concepts(projected, "stock:NVDA", "NVDA",
                                             {"statisticalSignalSnapshot": bundle})
    return bundle, [e.properties for e in projected.entities if e.kind == "statistical-model-hypothesis-evidence"]


def relation(nodes):
    return {"matchedRules": [], "graphStoreInference": {"traces": [
        {"ruleId": n["hypothesisContractId"], "matched": True, "matchedConditions": [
            {"conditionId": "signal", "matchedByTypeDB": True, "judgementEvidenceUsable": True,
             "freshnessStatus": "fresh", "matchedTargetProperties": deepcopy(n)}]}
        for n in nodes]}}


def verify(packet):
    return verified_measurement_packet(packet, rule_id=packet["hypothesisContractId"],
        symbol="NVDA", release_id=packet["modelReleaseId"],
        feature_snapshot_id=packet["sourceFeatureSnapshotId"], cutoff=AT)


def observation_packet():
    _, nodes = scored_nodes()
    composition = native_evidence_composition(IDENTITY, relation(nodes))
    response = {"ruleId": "rule:policy", "label": "손실 구간의 추가매수를 중단"}
    judgment = {**IDENTITY, "authority": "typedb-materialized-synthesis", "evidenceComposition": composition,
                "managementDecision": {"responses": [response]}}
    current = {**IDENTITY, "market": "US", "proofIdentityVerified": True,
        "decisionBrief": {"judgment": judgment},
        "rules": [{"id": rid, "label": label, "nativeProof": False, "compiledProof": True,
                   "ruleExecutionBackend": "compiled-rulebox-v1", "evidenceUsableForJudgement": True}
                  for rid, label in ((RATE, "금리 하락과 상대 강세"), (RELATIVE, "교차자산 상대 강세"))],
        "facts": [{"id": k, "value": v} for k, v in dict(currentPrice=100, priceChangeRate=.5,
                   profitLossRate=-40, quantity=5, currency="USD").items()]}
    event = {"eventId": "event:relative", "purpose": "hypothesis-evidence", "changeKind": "support-added",
        "sourceRuleIds": [RATE, RELATIVE], "ruleComparisons": [{"ruleId": RELATIVE}],
        "hypothesis": {"id": "hypothesis:relative", "label": "상대 강세 가능성", "qualification": {"status": "shadow"}},
        "nextCheck": {"condition": "외부 충격이 줄거나 독립적으로 강하게 움직이는지"},
        "deliveryValue": {"allowed": True, "observationOnly": True, "executionAuthorized": False,
                          "addedEligibleActions": [], "removedEligibleActions": []}}
    return {"current": current, "customerEvents": [event], "policyLifecycle": {"decisionImpact": {
        "status": "maintained", "changedResponses": [], "remainingResponses": [response], "releasedRuleIds": []}}}


@lru_cache(maxsize=1)
def migration_artifacts():
    from digital_twin.modules.reasoning.infrastructure.static_seed.artifact import ontology_release_seed_artifact
    from digital_twin.modules.reasoning.infrastructure.static_seed.composition import composition_release_artifact
    from digital_twin.modules.market_data.contracts import payload_fingerprint
    old = ontology_release_seed_artifact([r for r in default_graph_inference_rules() if not r.rule_id.startswith("graph.composition.")])
    new = composition_release_artifact(old, "baseline")
    return [{"valid": True, "artifact": a, "artifactFingerprint": payload_fingerprint(a),
             "ruleboxFingerprint": a["ruleboxFingerprint"]} for a in (old, new)]


def migration_jobs():
    from test_management_upgrade_review import fixtures, comparison
    left, right, _ = fixtures()
    right["result"]["decision_syntheses"][0].pop("management_decision")
    rid = "graph.composition.opposing_market.v1"
    right["result"]["decision_syntheses"][0]["rulebox_judgment"]["sourceRuleIds"].append(rid)
    right["result"]["projection_results"]["acct"]["ruleboxExecution"]["typedbNativeRuleMatchedRuleIds"].append(rid)
    return left, right, comparison(left, right)


class RuleEvidenceCompositionTests(unittest.TestCase):
    def test_market_opinion_composition_requires_distinct_exact_compiled_measurements(self):
        rule = next(r for r in default_graph_inference_rules() if r.rule_id == "graph.composition.opinion_buy_cross_asset.v1")
        conditions = []
        for i, condition in enumerate(rule.conditions):
            proof = {"conditionId":condition.condition_id, "matchedByRuleEngine":True,
                "ruleEngineBackend":"compiled-rulebox-v1", "judgementEvidenceUsable":True, "freshnessStatus":"fresh",
                "observedAt":AT, "maxAgeMinutes":10}
            if condition.relation_type == "HAS_MODEL_SIGNAL":
                filters = condition.target_property_filters
                rid, release = filters["hypothesisContractId"][0], filters["releaseId"][0]
                measured = [{"conditionId":"numeric", "evidenceId":"stock:NVDA#source-"+str(i),
                    "field":"priceChangeRate", "observedValue":2, "expectedValue":1, "operator":">",
                    "provenance":{"sourceAsOf":AT, "judgementEvidenceUsable":True}}]
                proof["matchedTargetProperties"] = {"hypothesisContractId":rid, "releaseId":release,
                    "sourceFeatureSnapshotId":"feature:1", "knowledgeCutoffAt":AT, "signalType":filters["signalType"][0],
                    "sourceMeasurements":measurement_packet(rid,"NVDA",release,"feature:1",AT,measured)}
            conditions.append(proof)
        trace = {"ruleId":rule.rule_id,"matched":True,"matchedConditions":conditions}
        rel = {"matchedRules":[{"ruleId":rule.rule_id,"compositionResponse":rule.derivations[0].composition_response}],
               "graphStoreInference":{"traces":[trace]}}
        row, = native_evidence_composition(IDENTITY,rel)["compositions"]
        self.assertEqual(1,len(row["opinionProofs"]))
        # Partitioned market predicates must be tied to the exact shared proof.
        market_trace = {"ruleId":"shared.premise."+rule.rule_id,"traceId":"shared:1","matched":True,"matchedConditions":conditions[:2]}
        trace["matchedConditions"] = [conditions[2], {"conditionId":"shared-market-premise:"+rule.rule_id,
            "matchedByRuleEngine":True,"ruleEngineBackend":"compiled-rulebox-v1","judgementEvidenceUsable":True,
            "freshnessStatus":"fresh","premiseLineage":{"originalRuleId":rule.rule_id,"status":"available","premiseProofId":"shared:1"}}]
        rel["graphStoreInference"]["traces"].append(market_trace)
        self.assertEqual(1,len(native_evidence_composition(IDENTITY,rel)["compositions"]))
        trace["matchedConditions"][1]["premiseLineage"]["premiseProofId"]="other"
        self.assertEqual([],native_evidence_composition(IDENTITY,rel)["compositions"])
        trace["matchedConditions"]=conditions
        conditions[1]["matchedTargetProperties"]["sourceMeasurements"]={}
        self.assertEqual([],native_evidence_composition(IDENTITY,rel)["compositions"])

    def test_baseline_paper_candidate_uses_exact_fresh_evidence_without_selecting_an_opinion(self):
        from digital_twin.modules.decisions.domain.investment_reasoning.rulebox_opinion import (
            baseline_paper_candidates, market_opinion, scoped_baseline_paper_candidates,
        )
        rule = "graph.watchlist.temporal.recovery_entry.v1"
        composition = {**IDENTITY, "compositions": [], "evidenceGroups": [{"ruleId": rule,
            "sourceMeasurements": {"measurementFingerprint": "frozen"}, "validUntil": "2026-08-10T07:10:00Z"}]}
        group = {"action": "BUY", "supportingRuleIds": [rule], "hypothesisIds": ["hypothesis:a"], "executionEligible": False}
        plan = {"pendingCandidates": [group]}
        relation = {"subject": {"market":"US"}, "actionEnvelope": {"allowedActions": ["BUY"]}}
        self.assertEqual({}, market_opinion(IDENTITY, relation, composition, plan))
        candidates = baseline_paper_candidates(IDENTITY, relation, composition, plan)
        candidate, = candidates
        self.assertEqual("candidate-baseline", candidate["state"])
        self.assertFalse(candidate["executionQualified"])
        judgment = {**IDENTITY, "evidenceComposition": composition, "responsePlan": plan, "baselinePaperCandidates": candidates}
        self.assertEqual(candidates, scoped_baseline_paper_candidates(judgment))
        self.assertEqual([], scoped_baseline_paper_candidates({**judgment,"accountId":"other"}))
        self.assertEqual([], baseline_paper_candidates(IDENTITY,{**relation,"actionEnvelope":{"allowedActions":["BUY"],"blockedActions":["BUY"]}},composition,plan))
        composition["evidenceGroups"][0].pop("validUntil")
        self.assertEqual([], baseline_paper_candidates(IDENTITY,relation,composition,plan))

    def test_rulebox_market_opinion_requires_both_proofs_and_respects_restrictions(self):
        from digital_twin.modules.decisions.domain.investment_reasoning.rulebox_opinion import market_opinion, scoped_market_opinion
        from digital_twin.modules.notifications.domain.rule_opinion_event import opinion_events
        from digital_twin.modules.notifications.domain.investment_notice_signal import apply_investment_notice_signal
        from digital_twin.modules.reasoning.domain.compiled_rulebox import compile_rulebox, CompiledRuleboxEvaluator

        rule = next(r for r in default_graph_inference_rules() if r.rule_id == "graph.composition.opinion_buy_cross_asset.v1")
        response = rule.derivations[0].composition_response
        first, second = rule.conditions[:2]
        primary = first.target_property_filters["hypothesisContractId"][0]
        secondary = second.target_property_filters["hypothesisContractId"][0]
        stock = OntologyEntity("stock:NVDA", "NVDA", "stock", {"symbol":"NVDA", "source":"watchlist"})
        graph = PortfolioOntology("world:test", entities=[stock])
        for i, c in enumerate((first, second)):
            props = {k: (v[0] if isinstance(v, list) else v) for k, v in c.target_property_filters.items()}
            node = OntologyEntity("model:" + str(i), "model", "statistical-model-hypothesis-evidence", props)
            graph.entities.append(node)
            graph.relations.append(OntologyRelation(stock.entity_id, node.entity_id, "HAS_MODEL_SIGNAL"))
        engine = CompiledRuleboxEvaluator(compile_rulebox([rule]))
        self.assertEqual(1, len(engine.evaluate(graph, materialize=False)["matches"]))
        self.assertFalse(engine.evaluate(PortfolioOntology("world:test", entities=graph.entities[:-1], relations=graph.relations[:-1]), materialize=False)["matches"])
        model = {**response, "ruleId": rule.rule_id, "opinionProofs": [{"primaryRuleId": primary, "confirmationRuleId": secondary, "validUntil":"2026-08-10T07:10:00Z"}]}
        composition = {**IDENTITY, "compositions": [model]}
        group = {"action":"BUY", "hypothesisIds":["hypothesis:a"], "supportingRuleIds":[primary], "executionEligible":False}
        plan = {"pendingCandidates":[group]}
        rel = {"subject":{"market":"US"}, "actionEnvelope":{"allowedActions":["BUY"]}}
        opinion = market_opinion(IDENTITY, rel, composition, plan, [group])
        self.assertEqual("BUY", opinion["action"])
        self.assertTrue(opinion["paperEligible"])
        self.assertFalse(opinion["executionQualified"])
        self.assertFalse(opinion["orderAuthorized"])
        self.assertEqual({}, market_opinion(IDENTITY, rel, {"compositions":[]}, plan))
        for changed in ({**rel, "actionEnvelope":{"allowedActions":["BUY"], "blockedActions":["BUY"]}},
                        {**rel, "actionEnvelope":{"allowedActions":["BUY"], "judgementBlocked":True}}):
            self.assertIsNone(market_opinion(IDENTITY, changed, composition, plan)["action"])
        self.assertEqual("conflict", market_opinion(IDENTITY, rel, {"compositions":[model, {"code":"OPPOSING_MARKET_EVIDENCE", "ruleId":"risk"}]}, plan)["state"])
        proof_rules = [{"id": rid, "nativeProof":True, "matched":True, "conditions":[{"conditionId":"condition"}]} for rid in (rule.rule_id, primary, secondary)]
        judgment = {**IDENTITY, "marketOpinion": opinion, "evidenceComposition": composition}
        brief = {**IDENTITY, "authority":"typedb-materialized-decision-effects", "candidateActions":["BUY"], "action":"NO_ACTION", "finalActionSelected":False, "judgment":judgment}
        current = {**IDENTITY, "proofIdentityVerified":True, "rules":proof_rules, "decisionBrief":brief}
        event, = opinion_events(current, {})
        self.assertEqual(set([rule.rule_id, primary]), set(event["sourceRuleIds"]))
        self.assertEqual([], opinion_events(current, {**current, "receiptJobId":"receipt", "deliveredAt":AT}))
        self.assertEqual({}, scoped_market_opinion({**judgment, "worldId":"other"}))
        context = {"symbol":"NVDA", "relationChangeEvidence":{"current":current,"customerEvents":[event]}}
        rendered = apply_investment_notice_signal("기존 메시지", "investmentInsight", context, "account-1")
        self.assertIn("룰박스 투자 의견 · 신규 매수 검토", rendered)
        self.assertEqual(rendered, apply_investment_notice_signal(rendered, "investmentInsight", context, "account-1"))

    def test_native_grounding_uses_source_clock_across_a_queue_expiry_boundary(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from digital_twin.modules.market_data.domain import data_freshness
        from digital_twin.modules.reasoning.domain.ontology_inference_materializer import grounded_inference_context

        rule = next(r for r in default_graph_inference_rules()
                    if r.rule_id == "graph.instrument_profile.bitcoin_sensitive.crypto_linkage.v1")
        stock = OntologyEntity("stock:MSTR", "Strategy", "stock",
                               {"source": "holding", "freshnessRequired": False})
        archetype = OntologyEntity("archetype:MSTR", "Bitcoin proxy", "investment-archetype",
                                   {"instrumentArchetype": "BitcoinProxy", "freshnessRequired": False})
        crypto = OntologyEntity("crypto:MSTR", "BTC exposure", "crypto-exposure",
                                {"cryptoSymbol": "BTC", "sourceAsOf": "2026-10-20T12:00:00Z",
                                 "maxAgeMinutes": 25})
        graph = PortfolioOntology("fixture", entities=[stock, archetype, crypto], relations=[
            OntologyRelation(stock.entity_id, archetype.entity_id, "HAS_ARCHETYPE",
                             properties={"_relationId": "relation:archetype"}),
            OntologyRelation(stock.entity_id, crypto.entity_id, "HAS_CRYPTO_EXPOSURE",
                             properties={"_relationId": "relation:crypto"}),
        ])
        graph.worldview["evidenceEvaluationAsOf"] = "2026-10-20T12:10:00Z"
        native_proof = {"matchedConditions": [
            {"conditionId": c.condition_id, "matchedByTypeDB": True} for c in rule.conditions]}
        results = []
        for execution_minute in (24, 26):
            with patch.object(data_freshness, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 10, 20, 12, execution_minute, tzinfo=timezone.utc)
                results.append(grounded_inference_context(graph, rule, stock, native_proof))
                clock.now.assert_not_called()
        self.assertEqual(results[0], results[1])
        self.assertTrue(results[0]["evidenceUsableForJudgement"], results[0])
        measurement = next(c for c in results[0]["matchedConditions"] if c["conditionId"] == "btc-exposure")
        self.assertEqual(10, measurement["freshnessAgeMinutes"])
        self.assertEqual(graph.worldview["evidenceEvaluationAsOf"], measurement["freshnessEvaluatedAt"])
        graph.worldview["evidenceEvaluationAsOf"] = "2026-10-20T12:30:00Z"
        later = grounded_inference_context(graph, rule, stock, native_proof)
        self.assertFalse(later["evidenceUsableForJudgement"])
        self.assertEqual("stale", next(c for c in later["matchedConditions"]
                                      if c["conditionId"] == "btc-exposure")["freshnessStatus"])

    def test_frozen_clock_rejects_future_evidence_and_never_upgrades_explicit_stale_evidence(self):
        from digital_twin.modules.reasoning.domain.ontology_inference_materializer import observation_metadata
        properties = {"sourceAsOf": "2026-10-20T12:00:00Z", "maxAgeMinutes": 25}
        stale = observation_metadata({**properties, "freshnessStatus": "stale"}, 1, "2026-10-20T12:10:00Z")
        self.assertFalse(stale["judgementEvidenceUsable"])
        future = observation_metadata({**properties, "freshnessStatus": "fresh",
                                       "judgementEvidenceUsable": True}, 1, "2026-10-20T11:59:00Z")
        self.assertFalse(future["judgementEvidenceUsable"])
        self.assertIn("분석 기준 시각 이후", future["freshnessGateReason"])
        with self.assertRaises(ValueError):
            observation_metadata(properties, 1, "invalid-clock")

    def test_additive_release_preserves_every_original_rule_and_static_entity(self):
        records = migration_artifacts()
        old, new = (r["artifact"] for r in records)
        self.assertEqual(old["rules"], new["rules"][:len(old["rules"])])
        self.assertEqual(old["tboxMetadata"], new["tboxMetadata"])
        self.assertEqual(old["tboxFingerprint"], new["tboxFingerprint"])
        nodes = {r["id"]: r for r in new["graph"]["entities"]}
        self.assertTrue(all(nodes[r["id"]] == r for r in old["graph"]["entities"]))
        from digital_twin.modules.reasoning.domain.composition_upgrade_review import declared_composition_additions
        self.assertEqual(3, len(declared_composition_additions(old, new, new["compositionUpgradeContract"])))

    def test_review_explains_context_references_but_preserves_raw_comparison(self):
        from digital_twin.modules.reasoning.domain.composition_upgrade_review import review_composition_upgrade, composition_upgrade_review_valid
        from test_management_upgrade_review import summary
        left, right, comparison = migration_jobs()
        original = deepcopy(comparison)
        review = review_composition_upgrade(left, right, comparison, *migration_artifacts())
        self.assertEqual("explained-context-composition", review["status"], review)
        self.assertEqual(original, comparison)
        comparison["compositionUpgradeReview"] = review
        self.assertTrue(composition_upgrade_review_valid(comparison))
        self.assertEqual(1, summary(comparison)["reviewedCompositionSampleCount"])
        self.assertEqual(0, summary(comparison)["unreviewedReasoningParityGapCount"])
        comparison["shadowDeliveryCount"] = 1
        self.assertFalse(composition_upgrade_review_valid(comparison))

    def test_review_cannot_waive_changed_actions_missing_native_match_or_changed_source(self):
        from digital_twin.modules.reasoning.domain.composition_upgrade_review import review_composition_upgrade
        from test_management_upgrade_review import comparison
        for change in ("action", "source", "native"):
            left, right, _ = migration_jobs()
            if change == "action":
                right["result"]["decision_syntheses"][0]["graph_candidate_action"] = "ADD"
            elif change == "source":
                right["sourceSnapshotId"] = "other-source"
            else:
                right["result"]["projection_results"]["acct"]["ruleboxExecution"]["typedbNativeRuleMatchedRuleIds"] = []
            review = review_composition_upgrade(left, right, comparison(left, right), *migration_artifacts())
            self.assertEqual("not-explained", review["status"], (change, review))

    def test_review_rejects_undocumented_rule_and_existing_static_graph_mutation(self):
        from digital_twin.modules.reasoning.domain.composition_upgrade_review import declared_composition_additions
        old, new = [deepcopy(r["artifact"]) for r in migration_artifacts()]
        for change in ("predicate", "tbox", "action"):
            altered = deepcopy(new)
            if change == "predicate":
                altered["rules"][0]["conditions"][0]["value"] = "watchlist"
            elif change == "tbox":
                altered["graph"]["entities"][0]["label"] += " changed"
            else:
                altered["rules"][-1]["derivations"][0]["candidate_action"] = "BUY"
            with self.assertRaises(ValueError):
                declared_composition_additions(old, altered, altered["compositionUpgradeContract"])

    def test_exact_scorer_measurements_survive_abox_without_family_union_attribution(self):
        _, nodes = scored_nodes()
        self.assertEqual({RATE, RELATIVE}, {n["hypothesisContractId"] for n in nodes})
        packets = {n["hypothesisContractId"]: verify(n["sourceMeasurements"]) for n in nodes}
        self.assertTrue(all(packets.values()))
        rate = {r["field"]: r for r in packets[RATE]["measurements"]}
        self.assertEqual((-21, -15), (rate["delta5dBp"]["observedValue"], rate["delta5dBp"]["expectedValue"]))
        self.assertEqual("2026-08-07", rate["delta5dBp"]["provenance"]["sourceAsOf"])
        relative = packets[RELATIVE]["measurements"]
        self.assertNotIn("delta5dBp", [r["field"] for r in relative])
        self.assertTrue(all("HAS_RELATIVE_PERFORMANCE" in r["evidenceId"] for r in relative))
        row = next(r for r in relative if r["field"] == "relativeReturnPct")
        self.assertEqual(("IEF", "session-change", 3, 2), (
            row["context"]["proxySymbol"], row["context"]["comparisonWindow"],
            row["observedValue"], row["expectedValue"]))

    def test_relative_model_removal_requires_a_fresh_failed_predicate_for_the_same_proxy(self):
        from digital_twin.modules.model_registry.domain.hypothesis_change_basis import compare_change_basis
        from digital_twin.modules.notifications.domain.relation_change_presentation import model_input_change_rows
        from digital_twin.modules.notifications.domain.rule_dispatch_validity import rule_dispatch_validity, rule_event_proof, timestamp

        _, nodes = scored_nodes()
        old = next(n for n in nodes if n["hypothesisContractId"] == RELATIVE)
        comparison = {"proxySymbol": "IEF", "comparisonWindow": "session-change",
                      "sourceAsOf": "2026-08-10T07:02:00Z", "proxySourceAsOf": "2026-08-10T07:01:00Z",
                      "dataState": "sufficient", "judgementEvidenceUsable": True, "timestampsAligned": True,
                      "stockEvidenceUsable": True, "proxyEvidenceUsable": True,
                      "relativeReturnPct": 1, "proxyChangeRate": -2}
        new = {"status": "not-supported", "releaseId": old["releaseId"], "relativeObservations": [comparison],
               "failedConditionIds": ["relative-resilience-observation"]}
        authority = {"rules": [{"id": RATE, "nativeProof": True, "conditions": [
            {"conditionId": "existing", "freshnessRequired": False}]}]}
        event = {"eligible": True, "sourceRuleIds": [RATE],
                 "evidenceChanges": [{"kind": "support-removed", "evidence": [
                     {"evidence": {"ruleId": RELATIVE, "relationType": "HAS_MODEL_SIGNAL"}}]}]}
        self.assertEqual("rule_dispatch_model_removal_unverified", rule_event_proof(event, authority)["reasonCode"])
        for replacement in ({}, {"proxyEvidenceUsable": False}, {"proxySymbol": "TLT"},
                            {"proxySourceAsOf": "2026-08-10T06:59:00Z"}, {"relativeReturnPct": 2.1},
                            {"sourceAsOf": AT, "proxySourceAsOf": AT}):
            changed = {**comparison, **replacement}
            basis = compare_change_basis({"models": {RELATIVE: old}},
                {"models": {RELATIVE: {**new, "relativeObservations": [changed]}}},
                {RELATIVE}, removed=True, removed_models={RELATIVE})
            verified = not replacement
            self.assertEqual("market-change" if verified else "data-unavailable", basis["category"], replacement)
            event["ruleComparisons"] = basis["ruleComparisons"]
            self.assertEqual(verified, rule_event_proof(event, authority)["allowed"], replacement)
            values = model_input_change_rows(basis["ruleComparisons"][0])
            if verified:
                self.assertEqual(["IEF 대비 등락률 차이 +3%p → +1%p / 기준 +2%p 이상"], values)
                packet = {"current": authority, "customerEvents": [event]}
                self.assertTrue(rule_dispatch_validity(packet, now=timestamp("2026-08-10T07:03:00Z"))["allowed"])
                self.assertFalse(rule_dispatch_validity(packet, now=timestamp("2026-08-10T07:11:30Z"))["allowed"])
            else:
                self.assertEqual([], values)

    def test_forged_scope_future_partial_and_corrupt_receipts_are_not_current_evidence(self):
        _, nodes = scored_nodes()
        packet = nodes[0]["sourceMeasurements"]
        for key, value in (("symbol", "OTHER"), ("complete", False), ("knowledgeCutoffAt", "2026-08-11T07:00:00Z"),
                           ("measurementFingerprint", "tampered")):
            bad = {**deepcopy(packet), key: value}
            with self.subTest(key=key):
                self.assertFalse(verify(bad))
        future_rows = deepcopy(packet["measurements"])
        future_rows[0]["provenance"]["sourceAsOf"] = "2026-08-11"
        bad = measurement_packet(packet["hypothesisContractId"], "NVDA", packet["modelReleaseId"],
                                 packet["sourceFeatureSnapshotId"], AT, future_rows)
        self.assertFalse(verify(bad))
        self.assertFalse(verified_measurement_packet(packet, rule_id="other-rule", symbol="NVDA",
            release_id=packet["modelReleaseId"], feature_snapshot_id=packet["sourceFeatureSnapshotId"], cutoff=AT))

    def test_shared_observation_and_duplicate_order_do_not_create_independent_confirmation(self):
        _, nodes = scored_nodes()
        rel = relation(nodes)
        result = native_evidence_composition(IDENTITY, rel)
        self.assertEqual(2, len(result["evidenceGroups"]))
        self.assertTrue(result["relationships"][0]["sharedObservation"])
        self.assertFalse(result["relationships"][0]["independenceEstablished"])
        rel["graphStoreInference"]["traces"] = list(reversed(rel["graphStoreInference"]["traces"])) * 3
        self.assertEqual(result, native_evidence_composition(IDENTITY, rel))
        self.assertIsNone(result["selectedMarketAction"])

    def test_opposite_directions_in_different_windows_remain_distinct(self):
        _, nodes = scored_nodes()
        for n, horizon, polarity in zip(nodes, ("3D", "20D"), ("support", "risk")):
            rows = deepcopy(n["sourceMeasurements"]["measurements"])
            for r in rows:
                r["context"] = {"windowKey": horizon}
            n["sourceMeasurements"] = measurement_packet(n["hypothesisContractId"], "NVDA",
                n["releaseId"], n["sourceFeatureSnapshotId"], AT, rows)
            n["polarity"] = polarity
        result = native_evidence_composition(IDENTITY, relation(nodes))
        self.assertTrue(result["relationships"][0]["differentHorizons"])
        self.assertTrue(result["relationships"][0]["opposingDirections"])
        text = composition_explanation({**IDENTITY, "evidenceComposition": result})
        self.assertIn("서로 다른 기간", text)

    def test_native_compositions_are_nonpredictive_and_all_required_predicates_compile(self):
        import json
        from unittest.mock import patch
        from digital_twin.infrastructure import typedb_ontology as api
        from digital_twin.infrastructure.graph_store_rulebox import rulebox_graph_from_rules, build_rulebox_rules_from_rows
        from digital_twin.infrastructure.graph_store_inferencebox import inferencebox_entity_payload, inferencebox_relation_payload
        from digital_twin.modules.reasoning.domain.ontology_inference_materializer import materialize_rule_inference
        with patch.object(api, "runtime_settings", return_value={}):
            repository = api.TypeDBOntologyGraphRepository("fixture.invalid", retry_count=0)
        rules = default_graph_inference_rules()
        self.assertEqual([], rulebox_semantic_violations(rules))
        combined = [r for r in rules if r.rule_id.startswith("graph.composition.")]
        self.assertEqual(3, len([r for r in combined if not r.derivations[0].composition_response.get("opinionAction")]))
        self.assertEqual(8, len([r for r in combined if r.derivations[0].composition_response.get("opinionAction")]))
        for r in combined:
            self.assertFalse(r.resolved_claim_contract.is_predictive)
            query = typedb_native_match_query(r.to_dict(), ["NVDA"], scoped_manifest_only=True, world_id="world:test")
            self.assertIn("match ", query["query"])
            self.assertIn("ontology-hypothesis-contract-id", query["query"])
            self.assertTrue(all(not d.candidate_action and not d.allowed_actions for d in r.derivations))
            graph = rulebox_graph_from_rules([r], include_tbox=False)
            rows = {}
            for entity in graph.entities:
                rows.setdefault(entity.kind, []).append(repository.entity_row_from_typeql({
                    "id": entity.entity_id, "kind": entity.kind, "ruleId": r.rule_id,
                    "json": json.dumps(entity.properties),
                }, "RuleBox"))
            restored = build_rulebox_rules_from_rows(rows["rule"], rows["rule-condition"], rows["relation-template"])[0]
            response = r.derivations[0].composition_response
            self.assertEqual(response, rows["relation-template"][0]["derivationCompositionResponse"])
            self.assertEqual(response, restored.derivations[0].composition_response)
            stock = OntologyEntity("stock:NVDA", "Nvidia", "stock", {"symbol": "NVDA"})
            output = PortfolioOntology("world:test", entities=[stock])
            materialize_rule_inference(output, restored, stock, {
                "matchedConditions": [{"conditionId": c.condition_id} for c in restored.conditions]})
            materialized = next(edge.properties["compositionResponse"] for edge in output.relations
                                if edge.properties.get("compositionResponse"))
            self.assertEqual(response, materialized)
            for project in (inferencebox_entity_payload, inferencebox_relation_payload):
                self.assertEqual(response, project({"propertiesJson": json.dumps({"compositionResponse": materialized})})["compositionResponse"])
                self.assertNotIn("compositionResponse", project({}))
        bad = replace(combined[0], derivations=[replace(combined[0].derivations[0], allowed_actions=["ADD"])])
        self.assertTrue(any("composition cannot" in x for x in rulebox_semantic_violations([bad])))

    def test_combination_requires_every_native_condition_and_independent_policy_match(self):
        _, nodes = scored_nodes()
        rule = next(r for r in default_graph_inference_rules() if r.rule_id == "graph.composition.position_limit_support.v1")
        response = rule.derivations[0].composition_response
        trace = {"ruleId": rule.rule_id, "matched": True, "matchedConditions": [
            {"conditionId": c.condition_id, "matchedByTypeDB": True,
             "matchedTargetProperties": nodes[0] if c.condition_id == "market-support" else {}}
            for c in rule.conditions]}
        rel = relation(nodes)
        rel["graphStoreInference"]["traces"].append(trace)
        rel["matchedRules"].append({"rule_id": rule.rule_id, "compositionResponse": response})
        self.assertFalse(native_evidence_composition(IDENTITY, rel)["compositions"])
        rel["matchedRules"].append({"rule_id": response["policyRuleId"], "managementResponse": {"code": "RESTORE_POSITION_LIMIT"}})
        self.assertEqual(1, len(native_evidence_composition(IDENTITY, rel)["compositions"]))
        trace["matchedConditions"][0]["matchedByTypeDB"] = False
        self.assertFalse(native_evidence_composition(IDENTITY, rel)["compositions"])

    def test_readable_numbers_include_benchmark_period_threshold_and_exact_previous_value(self):
        _, nodes = scored_nodes()
        current = {**IDENTITY, "evidenceComposition": native_evidence_composition(IDENTITY, relation(nodes))}
        lines = exact_measurements(current, {}, [{"sourceRuleIds": [RELATIVE]}], "USD")
        self.assertTrue(any("IEF" in text and "+3%p" in text and "+2%p" in text for text in lines), lines)
        self.assertEqual(1, sum("비교 자산 대비 등락률 차이" in text for text in lines))
        self.assertTrue(any("미국 10년 국채 금리" in text and "-0.21%p" in text and "-0.15%p" in text for text in lines), lines)
        self.assertNotIn("우호적", " ".join(lines))
        before = deepcopy(current)
        for group in before["evidenceComposition"]["evidenceGroups"]:
            for row in group["sourceMeasurements"]["measurements"]:
                if row["field"] == "delta5dBp":
                    row["observedValue"] = -18
            p = group["sourceMeasurements"]
            group["sourceMeasurements"] = measurement_packet(p["hypothesisContractId"], p["symbol"],
                p["modelReleaseId"], p["sourceFeatureSnapshotId"], p["knowledgeCutoffAt"], p["measurements"])
        changed = exact_measurements(current, before, [{"sourceRuleIds": [RATE]}], "USD")
        self.assertIn("-0.18%p → -0.21%p", changed[0])

    def test_crypto_evidence_shows_the_recorded_window_and_threshold(self):
        packet = observation_packet()
        current = packet["current"]["decisionBrief"]["judgment"]
        group = next(r for r in current["evidenceComposition"]["evidenceGroups"] if r["ruleId"] == RELATIVE)
        base = group["sourceMeasurements"]
        row = {"conditionId": "crypto-7d-downside", "evidenceId": "stock:NVDA|HAS_CRYPTO_EXPOSURE|crypto-exposure:NVDA:BTC",
               "field": "change7d", "targetKind": "crypto-exposure", "operator": "<=", "observedValue": -8.62,
               "expectedValue": -8, "role": "any", "provenance": {"sourceAsOf": AT}, "context": {"cryptoSymbol": "BTC"}}
        group["sourceMeasurements"] = measurement_packet(RELATIVE, "NVDA", base["modelReleaseId"],
            base["sourceFeatureSnapshotId"], AT, [row])
        self.assertEqual(["BTC · 가상자산 7일 등락률 -8.62% / 기준 -8% 이하 (이전 비교값 없음)"],
                         exact_measurements(current, {}, packet["customerEvents"], "USD", cause_only=True))
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        sections = {key: rows for key, _, rows in compact_rulebox_summary(packet)["sections"]}
        self.assertIn("BTC 7일 가격 8.62% 하락 · 기준 8% 이상 하락 · 충족", sections["decision-impact"])
        from digital_twin.modules.notifications.domain.composed_rule_presentation import number_comparison
        for value, text in ((-50000, "순매도 50,000주 · 기준 순매도 · 충족"),
                            (0, "순매수·순매도 차이 0주 · 기준 순매도 · 미충족")):
            self.assertEqual("외국인·기관 합산 " + text, number_comparison(
                "smartMoneyNetVolume", value, "KRW", target=0, operator="<"))

    def test_mixed_evidence_reason_separates_confirmed_addition_and_removed_link(self):
        from digital_twin.modules.notifications.domain.rule_notice_checks import _alert_reason

        risk = "graph.temporal.failed_recovery.risk.v1"
        removed = "graph.crypto.exposure.volatility_risk.v1"
        current = {**IDENTITY, "proofIdentityVerified": True}
        events = [{"purpose": "hypothesis-evidence", "changeKind": "mixed-evidence", "ruleComparisons": [
            {"ruleId": rid, "comparison": "verified"} for rid in (risk, removed)]}]
        groups = [{"ruleId": rid, "trigger": True, "title": title, "state": state, "showsCrossing": False, "observationReason": ""}
                  for rid, title, state in ((risk, "반등 뒤 주가 재하락 점검", "반대 근거 추가"),
                                            (removed, "가상자산 연동 위험", "반대 근거 제외"))]
        reason, _ = _alert_reason(events, current, groups, rate_and_stock=False, relative_counter="")
        self.assertIn("새 반대 근거: 반등 뒤 주가 재하락 점검", reason)
        self.assertIn("이번 판단에서 제외된 반대 근거: 가상자산 연동 위험", reason)
        self.assertIn("시장 상황이 좋아졌다고 판단할 수 없습니다", reason)
        events[0]["ruleComparisons"][1]["comparison"] = "unverified"
        reason, _ = _alert_reason(events, current, groups, rate_and_stock=False, relative_counter="")
        self.assertNotIn("제외된 반대 근거: 가상자산 연동 위험", reason)

    def test_mixed_evidence_notice_leads_with_both_new_risk_conditions(self):
        from digital_twin.modules.notifications.application.notification.final_rule_evidence import ensure_final_rule_evidence
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        removed = "graph.temporal.failed_recovery.risk.v1"
        current["decisionBrief"].update(IDENTITY, authority="typedb-materialized-decision-effects",
                                        candidateActions=["TRIM"], finalActionSelected=False, action="NO_ACTION")
        event.update(eligible=True, changeKind="mixed-evidence", ruleComparisons=[
            {"ruleId": rid, "comparison": "verified"} for rid in (RATE, RELATIVE, removed)], evidenceChanges=[
            {"kind": "counter-added", "evidence": [{"change": "added", "evidence": {"ruleId": rid}} for rid in (RATE, RELATIVE)]},
            {"kind": "counter-removed", "evidence": [{"change": "removed", "evidence": {"ruleId": removed, "label": "이전 주가 위험"}}]},
        ])
        judgment = current["decisionBrief"]["judgment"]
        row = {"conditionId": "risk", "evidenceId": "stock:NVDA#risk", "operator": "<=", "role": "any"}
        crypto = {**row, "field": "change7d", "targetKind": "crypto-exposure", "observedValue": -9.25, "expectedValue": -8,
                  "provenance": {"sourceAsOf": AT}, "context": {"cryptoSymbol": "BTC"}}
        price = {**row, "field": "ma20Distance", "targetKind": "stock", "observedValue": -23.46, "expectedValue": -5,
                 "provenance": {"sourceAsOf": "2026-08-10T06:00:00Z"}}
        for group in judgment["evidenceComposition"]["evidenceGroups"]:
            rid = group["ruleId"]
            group["sourceMeasurements"] = measurement_packet(rid, "NVDA", "model", "feature", AT,
                                                               [crypto if rid == RELATIVE else price])
        original = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        self.assertIn("BTC 7일 가격 9.25% 하락", summary["checkTitle"])
        self.assertIn("20일 평균보다 23.46% 아래", summary["checkTitle"])
        self.assertNotIn("확인하세요", summary["checkTitle"])
        sections = dict((key, rows) for key, _, rows in summary["sections"])
        self.assertIn("위험 근거 2개", sections["notification-purpose"][0])
        self.assertEqual({"BTC 7일 가격 9.25% 하락 · 기준 8% 이상 하락 · 충족 · 08/10 16:00 KST",
                          "20일 평균보다 23.46% 아래 · 기준 5% 이상 아래 · 충족 · 08/10 15:00 KST"},
                         set(sections["decision-impact"]))
        rendered = ensure_final_rule_evidence("현재 판단", {"relationChangeEvidence": packet}, IDENTITY["accountId"])
        self.assertIn("반등 뒤 주가 재하락 점검:", rendered)
        self.assertIn("실제 비교값과 기준을 확인할 수 없습니다", rendered)
        self.assertEqual(original, packet)
        event["ruleComparisons"][0]["comparison"] = "unverified"
        self.assertNotIn("observedChangeTitle", compact_rulebox_summary(packet))

    def test_recovery_evidence_preserves_the_prior_decline_threshold(self):
        from digital_twin.modules.notifications.application.notification.final_rule_evidence import ensure_final_rule_evidence
        from digital_twin.modules.notifications.domain.composed_rule_presentation import selected_measurements
        from digital_twin.modules.notifications.domain.rule_observation_digest import compact_market_values

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        rid = "graph.watchlist.trend_transition.support.v1"
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", candidateActions=[],
                     finalActionSelected=False, action="NO_ACTION")
        current["rules"] = [{**current["rules"][0], "id": rid, "matched": True,
                             "label": "저점 이후 주가 회복"}]
        event.update(eligible=True, sourceRuleIds=[rid],
                     ruleComparisons=[{"ruleId": rid, "comparison": "verified"}])
        row = dict(conditionId="support-transition", evidenceId="stock:NVDA|HAS_TEMPORAL_WINDOW|temporal-window:NVDA:3D",
                   role="required", targetKind="temporal-window", context={"windowKey": "3D"},
                   provenance={"sourceAsOf": AT, "judgementEvidenceUsable": True})
        measurements = [{**row, "field": field, "observedValue": value, "expectedValue": target, "operator": op}
                        for field, value, target, op in (("recentPriceChangePct", 2.11, 0, ">"),
                            ("reboundFromTroughPct", 2.11, 2, ">="), ("troughReturnPct", -2.18, -2, "<="))]
        composition = brief["judgment"]["evidenceComposition"]
        composition["evidenceGroups"] = [{"ruleId": rid, "sourceMeasurements":
            measurement_packet(rid, "NVDA", "model", "feature", AT, measurements)}]
        original = deepcopy(packet)
        selections = selected_measurements(brief["judgment"], {}, [event], "USD", limit=None, cause_only=True)
        values, _ = compact_market_values(selections, "USD")
        self.assertIn("3일 구간 시작 가격 대비 저점 2.18% 하락 · 기준 2% 이상 하락 · 충족", values)
        final = ensure_final_rule_evidence("현재 판단", {"relationChangeEvidence": packet}, IDENTITY["accountId"])
        self.assertIn("구간 시작 가격 대비 저점 등락 -2.18% / 기준 -2% 이하", final)
        self.assertIn("구간 저점 대비 +2.11% / 기준 +2% 이상", final)
        self.assertEqual(original, packet)

    def test_counter_removal_keeps_the_verified_risk_owner_and_observed_failed_threshold(self):
        from digital_twin.modules.notifications.domain.rule_notice_checks import continuing_risk_rows
        from digital_twin.modules.notifications.domain.rule_notice_check_title import rule_notice_check_title

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        risk, removed = RELATIVE, "graph.watchlist.pullback.entry.v1"
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", candidateActions=[],
                     finalActionSelected=False, action="NO_ACTION", unavailableCandidates=[dict(
                         ruleId=risk, ruleKind="predictive-hypothesis", evidenceRole="risk", relationType="HAS_INFERRED_RISK",
                         decisionEffect="constrain", action="TRIM", exclusionReasons=["outside-allowed-actions"])])
        risk_rule = next(r for r in current["rules"] if r["id"] == risk)
        risk_rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": risk})
        row = dict(conditionId="threshold", evidenceId="stock:NVDA#witness", role="required", targetKind="stock",
                   provenance={"sourceAsOf": AT, "judgementEvidenceUsable": True})
        risk_packet = measurement_packet(risk, "NVDA", "model", "feature", AT,
            [{**row, "field": "smartMoneyNetVolume", "observedValue": -1000, "expectedValue": 0, "operator": "<"}])
        failed_packet = measurement_packet(removed, "NVDA", "model", "feature", AT,
            [{**row, "field": "ma20Distance", "observedValue": -1.3, "expectedValue": -1, "operator": ">="}])
        judgment = brief["judgment"]
        judgment["evidenceComposition"]["evidenceGroups"] = [{"ruleId": risk, "sourceMeasurements": risk_packet}]
        event.update(eligible=True, changeKind="counter-removed", sourceRuleIds=[risk],
                     evidenceChanges=[{"kind": "counter-removed", "evidence": [
                         {"change": "removed", "evidence": {"ruleId": removed}}]}], ruleComparisons=[
                         {"ruleId": risk, "comparison": "verified"}, {"ruleId": removed, "comparison": "verified", "current": {
                             "status": "not-supported", "failedConditionIds": ["threshold"], "releaseId": "model",
                             "sourceFeatureSnapshotId": "feature", "observedAt": AT, "unmatchedMeasurements": failed_packet}}])
        self.assertEqual(["외국인·기관 합산 순매도 1,000주 · 기준 순매도 · 충족"],
                         continuing_risk_rows(current, [event], judgment, "USD"))
        current["marketSignalCoverage"] = {"investor": {"isEstimate": True, "sourceAsOf": AT}}
        self.assertEqual("투자자 수급은 장중 추정치입니다.", continuing_risk_rows(current, [event], judgment, "USD")[-1])
        self.assertEqual("20일 평균보다 1.3% 아래 · 기존 기준 미충족", rule_notice_check_title({"sections": []}, packet))
        event["ruleComparisons"][0]["comparison"] = "unverified"
        self.assertEqual([], continuing_risk_rows(current, [event], judgment, "USD"))
        event["ruleComparisons"][1]["comparison"] = "unverified"
        self.assertNotIn("기존 기준 미충족", rule_notice_check_title({"sections": []}, packet))

    def test_stock_flow_witness_without_its_own_clock_discloses_the_limit(self):
        from digital_twin.modules.notifications.application.notification.final_rule_evidence import ensure_final_rule_evidence
        from digital_twin.modules.notifications.domain.composed_rule_presentation import selected_measurements
        from digital_twin.modules.notifications.domain.rule_observation_digest import compact_market_values

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        event.update(sourceRuleIds=[RELATIVE], ruleComparisons=[{"ruleId": RELATIVE, "comparison": "verified"}])
        current["decisionBrief"].update(IDENTITY, authority="typedb-materialized-decision-effects",
                                        candidateActions=[], finalActionSelected=False, action="NO_ACTION")
        judgment = current["decisionBrief"]["judgment"]
        row = dict(conditionId="flow", evidenceId="stock:NVDA#witness", targetKind="stock", role="required",
                   field="smartMoneyNetVolume", observedValue=4000, expectedValue=0, operator=">",
                   provenance={"clockStatus": "field-clock-not-preserved"})
        group = next(g for g in judgment["evidenceComposition"]["evidenceGroups"] if g["ruleId"] == RELATIVE)
        group["sourceMeasurements"] = measurement_packet(RELATIVE, "NVDA", "model", "feature", AT, [row])
        selections = selected_measurements(judgment, {}, [event], "USD", cause_only=True)
        self.assertIn("개별 자료 시각 미기록", selections[0]["text"])
        self.assertEqual(["외국인·기관 합산 순매수 4,000주 · 기준 순매수 · 충족 · 개별 자료 시각 미기록"],
                         compact_market_values(selections, "USD")[0])
        final = ensure_final_rule_evidence("현재 판단", {"relationChangeEvidence": packet}, IDENTITY["accountId"])
        self.assertIn("외국인·기관 합산 순매수 4,000주 · 기준 순매수 · 개별 자료 시각 미기록", final)
        row["provenance"] = {"sourceAsOf": AT}
        group["sourceMeasurements"] = measurement_packet(RELATIVE, "NVDA", "model", "feature", AT, [row])
        self.assertNotIn("개별 자료 시각 미기록", ensure_final_rule_evidence("현재 판단",
                         {"relationChangeEvidence": packet}, IDENTITY["accountId"]))

    def test_legacy_or_wrong_subject_proof_cannot_fill_missing_measurements(self):
        _, nodes = scored_nodes()
        for n in nodes:
            n.pop("sourceMeasurements", None)
        result = native_evidence_composition(IDENTITY, relation(nodes))
        self.assertEqual([], result["evidenceGroups"])
        self.assertEqual(sorted([RATE, RELATIVE]), result["unavailableRuleIds"])
        self.assertEqual([], exact_measurements({**IDENTITY, "evidenceComposition": result}, {}, [], "USD"))
        _, nodes = scored_nodes()
        result = native_evidence_composition({**IDENTITY, "symbol": "OTHER"}, relation(nodes))
        self.assertEqual([], result["evidenceGroups"])

    def test_policy_and_hypothesis_next_checks_stay_separate(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        _, nodes = scored_nodes()
        composition = native_evidence_composition(IDENTITY, relation(nodes))
        self.assertFalse(composition["compositions"])
        responses = [
            {"ruleId": "graph.position.concentration.guard.v1", "label": "계좌 비중을 설정 상한 이내로 조정",
             "objective": {"field": "positionAccountWeight", "operator": "<="},
             "observedValue": 78.37, "targetValue": 45},
            {"ruleId": "graph.instrument_profile.averaging_down_policy.v1", "label": "손실 구간의 추가매수를 중단",
             "objective": {"field": "profitLossRate", "operator": ">="},
             "observedValue": -5.82, "targetValue": 0},
        ]
        judgment = {**IDENTITY, "authority": "typedb-materialized-synthesis",
                    "evidenceComposition": composition, "managementDecision": {"responses": responses}}
        current = {**IDENTITY, "market": "US", "decisionBrief": {"judgment": judgment}}
        event = {"purpose": "hypothesis-evidence", "sourceRuleIds": [RATE],
                 "nextCheck": {"condition": "금리 변화가 유지되는지 확인"}}
        for events in ([], [event]):
            summary = compact_rulebox_summary({"current": current, "customerEvents": events})
            sections = {key: "\n".join(rows) for key, _, rows in summary["sections"]}
            if not events:
                self.assertIn("45% 이하", sections["next-check-contract"])
                self.assertIn("0%", sections["next-check-contract"])
                self.assertIn("각각 확인", sections["next-check-contract"])
            if events:
                self.assertIn("미국 10년 국채 금리", sections["decision-impact"])
                # The rate rule itself requires relative resilience at +1%p.
                # Keep that input, but exclude the other rule's +2%p threshold.
                self.assertIn("IEF", sections["decision-impact"])
                self.assertIn("기준 +1%p 이상", sections["decision-impact"])
                self.assertNotIn("+2%p 이상", sections["decision-impact"])
            else:
                self.assertNotIn("미국 10년 국채 금리", sections["decision-impact"])
                self.assertNotIn("IEF", sections["decision-impact"])
            if events:
                self.assertIn("금리 변화", sections["next-check-contract"])
                self.assertNotIn("45%", sections["next-check-contract"])
                self.assertNotIn("0%", sections["next-check-contract"])
                self.assertNotIn("계좌 관리:", sections["decision-impact"])
            from digital_twin.modules.read_models.contracts import (
                CustomerInvestmentDocument, CustomerInvestmentSection, normalized_customer_investment_document,
            )
            from digital_twin.modules.notifications.application.customer_investment_message import render_customer_investment_document
            document = normalized_customer_investment_document(CustomerInvestmentDocument(
                role="typedb-observation", headline="관계 변화", lead=summary["lead"], layout="compact-rulebox-v1",
                sections=tuple(CustomerInvestmentSection(key, title, tuple(rows))
                               for key, title, rows in summary["sections"]),
            ))
            rendered = render_customer_investment_document(document)
            numeric_rows = next(s.rows for s in document.sections if s.key == "decision-impact")
            self.assertEqual(2 if events else 1, len(numeric_rows))
            self.assertEqual(bool(events), any("IEF" in line for line in numeric_rows))

    def test_observation_digest_selects_changed_witnesses_without_repeating_management(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        from digital_twin.modules.read_models.contracts import (CustomerInvestmentDocument, CustomerInvestmentSection,
            normalized_customer_investment_document, customer_investment_document_quality)
        from digital_twin.modules.notifications.application.customer_investment_message import render_customer_investment_document
        packet = observation_packet()
        original = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        self.assertEqual("rule-observation-digest-v2", summary.get("observationDigestVersion"))
        document = normalized_customer_investment_document(CustomerInvestmentDocument(
            role="typedb-observation", headline="🔗 관계 변화 · 테스트", lead=summary["lead"], layout="compact-rulebox-v1",
            sections=tuple(CustomerInvestmentSection(key, title, tuple(rows)) for key, title, rows in summary["sections"])))
        text = render_customer_investment_document(document)
        for expected in ("IEF 대비 상대 강세", "종목 +0.5% · IEF -2.5%", "IEF보다 수익률이 3%p 높았습니다.",
                         "기준 +2%p 이상 · 충족", "IEF와의 등락률 차이 +2%p 이상", "$100"):
            self.assertIn(expected, text)
        for unrelated in ("추가매수를 중단", "-40%", "금리 하락", "외부 충격이", "이전 비교값 없음"):
            self.assertNotIn(unrelated, text)
        self.assertEqual(1, text.count("판단에 쓰인 조건 추가"))
        self.assertLess(text.index("지금은 흐름을 더 지켜볼 단계입니다"), text.index("달라진 규칙"))
        self.assertLess(text.index("알림 이유"), text.index("달라진 규칙"))
        self.assertIn("\n\n<b>규칙에 사용된 수치</b>\n• ", text)
        self.assertIn("\n\n<b>관련 가능한 설명</b>\n• ", text)
        self.assertIn("\n\n<b>다음 확인</b>\n• 다음 시세에서도 ", text)
        self.assertEqual([RELATIVE], [r["ruleId"] for r in summary["focusContract"]["changedRules"]])
        self.assertEqual("passed", customer_investment_document_quality(document)["status"])
        self.assertEqual(original, packet)
        # Native and compiled proof have the same presentation, without relabeling either proof.
        for rule in packet["current"]["rules"]:
            rule.update(nativeProof=True, compiledProof=False)
        self.assertEqual(summary["sections"], compact_rulebox_summary(packet)["sections"])

    def test_observation_digest_leads_with_the_scoped_response_plan(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        packet = observation_packet()
        current = packet["current"]
        quantity = next(row for row in current["facts"] if row["id"] == "quantity")
        judgment = current["decisionBrief"]["judgment"]
        pending = {"action": "HOLD", "supportingRuleIds": [RELATIVE], "executionEligible": False}
        plan = judgment["responsePlan"] = {
            **IDENTITY, "authority": "typedb-materialized-synthesis", "version": "native-response-plan-v2",
            "pendingCandidates": [pending],
            "activeRestrictions": [{"action": "ADD", "ruleId": RELATIVE}, {"action": "SELL", "ruleId": RATE}],
        }
        quantity["value"] = 0
        self.assertEqual("지금은 흐름을 더 지켜볼 단계입니다. 신규 매수를 검토할 조건은 아직 확인되지 않았습니다.",
                         compact_rulebox_summary(packet)["lead"])
        pending["action"] = "BUY"
        self.assertEqual("신규 매수 판단은 보류합니다. 근거를 더 확인할 단계입니다.", compact_rulebox_summary(packet)["lead"])
        plan["reviewCandidates"] = [{"action": "BUY", "executionEligible": True, "supportingRuleIds": [RELATIVE]}]
        self.assertEqual("신규 매수는 계속 검토 중입니다.", compact_rulebox_summary(packet)["lead"])
        quantity["value"] = 5
        lead = compact_rulebox_summary(packet)["lead"]
        self.assertIn("추가매수 제한", lead)
        self.assertNotIn("전량 매도", lead)
        plan["worldId"] = "another-world"
        self.assertEqual("지금은 흐름을 더 지켜볼 단계입니다.", compact_rulebox_summary(packet)["lead"])

    def test_pending_buy_alert_leads_with_the_verified_shortfall(self):
        from digital_twin.modules.notifications.application.customer_investment_message import render_customer_investment_document
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        from digital_twin.modules.read_models.contracts import (CustomerInvestmentDocument, CustomerInvestmentSection,
            normalized_customer_investment_document, customer_investment_document_quality)

        packet = observation_packet()
        current = packet["current"]
        next(row for row in current["facts"] if row["id"] == "quantity")["value"] = 0
        next(rule for rule in current["rules"] if rule["id"] == RELATIVE)["matched"] = True
        brief = current["decisionBrief"]
        candidate = {"ruleId": RELATIVE, "action": "BUY", "executionEligible": False,
                     "hypotheses": [{"id": "hypothesis:relative", "executionEligible": False,
                                     "qualification": "observed", "outcomeCount": 8}]}
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", candidates=[candidate])
        brief["judgment"]["responsePlan"] = {
            **IDENTITY, "authority": "typedb-materialized-synthesis", "version": "native-response-plan-v2",
            "pendingCandidates": [{"action": "BUY", "supportingRuleIds": [RELATIVE], "executionEligible": False}],
        }
        qualification = {"status": "observed", "primaryHorizonMinutes": 60,
                         "decisiveOutcomeCount": 8, "directionalHitRate": 0.5,
                         "policy": {"activeFloor": 12, "activeMinHitRate": 0.60}}
        current["hypotheses"] = [{"id": "hypothesis:relative", "qualification": qualification}]
        expected = "매수 검토 후보이며, 매수를 결정한 것은 아닙니다. 검증 사례가 아직 부족합니다. 과거 검증 결과도 필요한 적중 기준에 못 미쳤습니다."
        summary = compact_rulebox_summary(packet)
        self.assertEqual(expected, summary["lead"])
        document = normalized_customer_investment_document(CustomerInvestmentDocument(
            role="typedb-observation", headline="🔗 관계 변화 · 테스트", lead=summary["lead"], layout="compact-rulebox-v1",
            sections=tuple(CustomerInvestmentSection(key, title, tuple(rows)) for key, title, rows in summary["sections"]),
        ))
        text = render_customer_investment_document(document)
        self.assertLess(text.index(expected), text.index("달라진 규칙"))
        self.assertNotIn("50%", text)
        detail, = summary["qualificationDetails"]
        for expected_detail in ("신호 60분 뒤 결과", "8건 · 방향 적중률 50%", "최소 12건", "적중률 기준 60%", "확률을 뜻하지 않습니다"):
            self.assertIn(expected_detail, detail)
        self.assertEqual("passed", customer_investment_document_quality(document)["status"])

        # Events rendered through the full summary use the same lead.
        removal = deepcopy(packet)
        removal["customerEvents"][0]["changeKind"] = "counter-removed"
        self.assertEqual(expected, compact_rulebox_summary(removal)["lead"])

        # A passing hit rate must never be quoted as the reason for waiting.
        qualification["directionalHitRate"] = 0.75
        sample_only = compact_rulebox_summary(packet)
        self.assertEqual("매수 검토 후보이며, 매수를 결정한 것은 아닙니다. 검증 사례가 아직 부족합니다.", sample_only["lead"])
        qualification["directionalHitRate"] = 0.5
        qualification["policy"]["activeMinHitRate"] = 0.7
        self.assertIn("기준 70%", compact_rulebox_summary(packet)["qualificationDetails"][0])

        # An unrelated or inconsistent snapshot cannot supply a numeric reason.
        inconsistent = deepcopy(packet)
        inconsistent["current"]["decisionBrief"]["candidates"][0]["hypotheses"][0]["outcomeCount"] = 7
        wrong_scope = deepcopy(packet)
        wrong_scope["current"]["decisionBrief"]["worldId"] = "other"
        for example in (inconsistent, wrong_scope):
            self.assertNotIn("적중 기준", compact_rulebox_summary(example)["lead"])
        brief["judgment"]["responsePlan"]["activeRestrictions"] = [{"action": "BUY", "ruleId": RELATIVE}]
        self.assertEqual("현재 신규 매수가 제한돼 있습니다.", compact_rulebox_summary(packet)["lead"])

        # A saved price deferral and a pending BUY can coexist. The BUY and
        # HOLD candidates in this receipt refer to the very same hypothesis.
        plan = brief["judgment"]["responsePlan"]
        plan["activeRestrictions"] = []
        plan["comparisonRequired"] = brief["judgment"]["comparisonRequired"] = True
        brief["candidates"].append({**candidate, "action": "HOLD"})
        brief["candidateActions"] = ["BUY", "HOLD"]
        brief["checks"] = [{"ruleId": RATE, "decisionEffect": "defer"}]
        next(rule for rule in current["rules"] if rule["id"] == RATE)["matched"] = True
        next(row for row in current["facts"] if row["id"] == "currentPrice")["value"] = 181.22
        current["facts"].append({"id": "ma60", "value": 180.6512})
        packet["customerEvents"][0].update(changeKind="reactivated", previousState="invalidated",
            currentState="observed", sourceRuleIds=[RATE, RELATIVE], ruleComparisons=[])
        qualification.update(decisiveOutcomeCount=7, directionalHitRate=0.428571)
        qualification["policy"]["activeMinHitRate"] = 0.60
        candidate["hypotheses"][0]["outcomeCount"] = 7
        for group in brief["judgment"]["evidenceComposition"]["evidenceGroups"]:
            rid = group["ruleId"]
            if rid == RATE:
                rows = [{"conditionId": "average-band", "evidenceId": "stock:NVDA#ma60", "field": "ma60Distance",
                         "observedValue": 0.31, "operator": op, "expectedValue": target,
                         "provenance": {"sourceAsOf": AT}} for op, target in ((">=", -1), ("<=", 1.5))]
            else:
                rows = [{"conditionId": "recovery", "evidenceId": "stock:NVDA#recovery", "field": "recentPriceChangePct",
                         "observedValue": 15.75, "operator": ">", "expectedValue": 0,
                         "provenance": {"sourceAsOf": AT}, "context": {"windowKey": "20D"}}]
            group["sourceMeasurements"] = measurement_packet(rid, "NVDA", "model", "feature", AT, rows)
        summary = compact_rulebox_summary(packet)
        self.assertIn("매수 대기 범위($178.84~$183.36)", summary["lead"])
        self.assertIn("검증 사례가 아직 부족합니다", summary["lead"])
        self.assertIn("적중 기준에 못 미쳤습니다", summary["lead"])
        sections = {key: rows for key, _, rows in summary["sections"]}
        self.assertEqual(1, sum("7건 · 방향 적중률 42.86%" in row for row in summary["qualificationDetails"]))
        self.assertNotIn("42.86%", str(sections))
        self.assertNotIn("보유 유지 근거는 성과 검증", " ".join(sections["decision-basis"]))
        self.assertIn("관찰 조건이 다시 확인", " ".join(sections["notification-purpose"]))
        self.assertIn("근거가 해제된 뒤", " ".join(sections["decision-basis"]))
        self.assertEqual(2, len(sections["next-check-contract"]))
        checks = " ".join(sections["next-check-contract"])
        self.assertIn("위쪽 경계(현재 $183.36)", checks)
        self.assertIn("아래쪽 경계(현재 $178.84)", checks)
        self.assertIn("20일 구간 후반의 주가 상승", checks)

    def test_grouped_rule_alert_uses_exact_rule_revision_for_performance(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        from digital_twin.modules.read_models.contracts import (
            CustomerInvestmentDocument, CustomerInvestmentSection,
            normalized_customer_investment_document, customer_investment_document_quality,
        )

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        event.update(changeKind="reactivated", previousState="invalidated", currentState="observed",
                     decisionImpact={"status": "unchanged"})
        event["hypothesis"]["expectedOutcome"] = "과도한 가격 이탈이 기준 경로로 수렴"
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects",
                     checks=[{"ruleId": RATE, "decisionEffect": "defer"}])
        brief["judgment"]["responsePlan"] = {
            **IDENTITY, "authority": "typedb-materialized-synthesis", "version": "native-response-plan-v2",
            "pendingCandidates": [{"action": "BUY", "supportingRuleIds": [RELATIVE], "executionEligible": False}],
        }
        next(row for row in current["facts"] if row["id"] == "quantity")["value"] = 0
        next(row for row in current["facts"] if row["id"] == "currentPrice")["value"] = 181.22
        current["facts"].append({"id": "ma60", "value": 180.6512})
        for rule in current["rules"]:
            rule["matched"] = True
            rule["claimContract"] = {"claimType": "market-hypothesis", "ruleId": rule["id"],
                                     "claimContractId": "claim:" + rule["id"], "ruleFingerprint": "v1"}
        for group in brief["judgment"]["evidenceComposition"]["evidenceGroups"]:
            rid = group["ruleId"]
            if rid == RATE:
                measurements = [{"conditionId": "band", "evidenceId": "stock:NVDA#ma60", "field": "ma60Distance",
                                 "observedValue": .31, "operator": op, "expectedValue": value,
                                 "provenance": {"sourceAsOf": AT}} for op, value in ((">=", -1), ("<=", 1.5))]
                group["sourceMeasurements"] = measurement_packet(rid, "NVDA", "model", "feature", AT, measurements)
        claim = next(r["claimContract"] for r in current["rules"] if r["id"] == RELATIVE)
        current["hypotheses"] = [{"id": "hypothesis:relative", "ruleIds": [RELATIVE, RATE],
                                  "claimContract": deepcopy(claim),
                                  "qualification": {"decisiveOutcomeCount": 7, "directionalHitRate": .428571,
                                                    "policy": {"activeFloor": 12, "activeMinHitRate": .6}}}]

        summary = compact_rulebox_summary(packet)
        self.assertNotIn("적중률", summary["lead"])
        self.assertIn("매수 판단에 쓸 수 있는지는 아직 확인되지 않았습니다", summary["lead"])
        self.assertNotIn("0건", summary["lead"])
        change, context = summary["ruleChecks"]
        self.assertEqual((RELATIVE, True), (change["ruleId"], change["trigger"]))
        self.assertEqual((RATE, False), (context["ruleId"], context["trigger"]))
        self.assertEqual("추가 확인 조건", context["role"])
        self.assertIn("$183.36", context["checks"][0])
        self.assertTrue(all("미국 10년" not in value for value in change["values"]))
        self.assertIn("42.86%", change["performance"])
        self.assertNotIn("42.86%", context["performance"])
        document = normalized_customer_investment_document(CustomerInvestmentDocument(
            role="typedb-observation", headline="🔗 관계 변화 · 테스트", lead=summary["lead"], layout="compact-rulebox-v1",
            sections=tuple(CustomerInvestmentSection(key, title, tuple(rows)) for key, title, rows in summary["sections"]),
        ))
        self.assertEqual("passed", customer_investment_document_quality(document)["status"])
        self.assertNotIn("적중률", str(summary["sections"]))
        sections = {key: rows for key, _, rows in summary["sections"]}
        self.assertIn("‘가격 회복 가능성’ 신호가 다시 확인", sections["notification-purpose"][0])
        self.assertIn("어떤 수치가 기준을 다시 넘었는지 알 수 없습니다", sections["notification-purpose"][0])
        self.assertIn("새로 정한 매매 대응은 없습니다", sections["notification-purpose"][0])
        self.assertIn("next-check-contract", sections)
        self.assertFalse(any("다음 확인" in row for key in ("rule-check-1", "rule-check-2") for row in sections[key]))
        incomplete = normalized_customer_investment_document(CustomerInvestmentDocument(
            role="typedb-observation", headline=document.headline, lead=document.lead, layout=document.layout,
            sections=tuple(s for s in document.sections if s.key != "notification-purpose"),
        ))
        self.assertIn("missing-observation-notification-purpose", customer_investment_document_quality(incomplete)["issues"])
        current["hypotheses"][0]["claimContract"]["ruleFingerprint"] = "old"
        self.assertIn("개별 성과 기록이 없습니다", compact_rulebox_summary(packet)["ruleChecks"][0]["performance"])
        event["worldId"] = "other"
        self.assertNotIn("ruleChecks", compact_rulebox_summary(packet))

        # A price deferral and an unqualified recovery candidate are two parts of one answer.
        from digital_twin.modules.notifications.domain.rule_notice_checks import BUY_WAIT_RULE, RECOVERY_RULE

        ids = {RATE: BUY_WAIT_RULE, RELATIVE: RECOVERY_RULE}
        event.pop("worldId")
        event.update(sourceRuleIds=[RECOVERY_RULE, BUY_WAIT_RULE], ruleComparisons=[])
        brief["checks"][0]["ruleId"] = BUY_WAIT_RULE
        brief["candidates"] = [{"ruleId": RECOVERY_RULE, "action": "BUY", "decisionEffect": "support",
                                "executionEligible": False}]
        brief["judgment"]["responsePlan"]["pendingCandidates"][0]["supportingRuleIds"] = [RECOVERY_RULE]
        for rule in current["rules"]:
            rid = ids[rule["id"]]
            rule.update(id=rid, claimContract={**rule["claimContract"], "ruleId": rid})
        for group in brief["judgment"]["evidenceComposition"]["evidenceGroups"]:
            rid = ids[group["ruleId"]]
            group["ruleId"] = rid
            group["sourceMeasurements"] = measurement_packet(
                rid, "NVDA", "model", "feature", AT, group["sourceMeasurements"]["measurements"])
        summary = compact_rulebox_summary(packet)
        self.assertIn("저점 이후 회복 조건은 충족", summary["lead"])
        self.assertIn("매수 대기 범위 안", summary["lead"])
        self.assertIn("매수 판단에 쓸 수 있는지는 아직 확인되지 않았습니다", summary["lead"])
        check, = summary["ruleDecisionStory"]["nextChecks"]
        self.assertIn("범위를 벗어나는지", check)
        self.assertIn("회복세가 이어지는지", check)

        event.update(changeKind="support-added", eligible=True, ruleComparisons=[
            {"ruleId": RECOVERY_RULE, "comparison": "verified"}])
        brief.update(candidateActions=["BUY"], finalActionSelected=False, action="NO_ACTION")
        recovery = next(g for g in brief["judgment"]["evidenceComposition"]["evidenceGroups"] if g["ruleId"] == RECOVERY_RULE)
        rows = [{"conditionId": field, "evidenceId": "stock:NVDA#witness", "field": field,
                 "observedValue": 2.09, "operator": op, "expectedValue": floor,
                 "provenance": {"sourceAsOf": AT}} for field, op, floor in (
                     ("reboundFromTroughPct", ">=", 2), ("recentPriceChangePct", ">", 0))]
        recovery["sourceMeasurements"] = measurement_packet(RECOVERY_RULE, "NVDA", "model", "feature", AT, rows)
        summary = compact_rulebox_summary(packet)
        title = "저점 대비 반등 기준 충족 · 현재가는 매수 대기 범위 안"
        self.assertEqual(title, summary["checkTitle"])
        self.assertIn("신규 매수 검토 근거가 추가됐습니다", summary["ruleDecisionStory"]["evidenceReason"])
        self.assertIn("매수 대기 범위 안입니다", summary["ruleDecisionStory"]["evidenceReason"])
        self.assertEqual("NO_ACTION", summary["decisionChange"]["finalAction"])
        event["ruleComparisons"][0]["comparison"] = "unverified"
        self.assertNotEqual(title, compact_rulebox_summary(packet)["checkTitle"])
        event["ruleComparisons"][0]["comparison"] = "verified"
        rows[0]["observedValue"] = 1.99
        recovery["sourceMeasurements"] = measurement_packet(RECOVERY_RULE, "NVDA", "model", "feature", AT, rows)
        self.assertNotEqual(title, compact_rulebox_summary(packet)["checkTitle"])

        # Reverified market support can coexist with a price deferral and no BUY candidate.
        rows[0]["observedValue"] = 2.09
        recovery["sourceMeasurements"] = measurement_packet(RECOVERY_RULE, "NVDA", "model", "feature", AT, rows)
        brief["unavailableCandidates"] = [{**brief["candidates"].pop(), "exclusionReasons": ["outside-allowed-actions"]}]
        brief["candidateActions"] = []
        event.update(changeKind="reactivated", sourceRuleIds=[RECOVERY_RULE])
        summary = compact_rulebox_summary(packet)
        self.assertEqual(title, summary["checkTitle"])
        story = summary["ruleDecisionStory"]
        self.assertIn("매수 대기 범위 안입니다", story["evidenceReason"])
        self.assertNotIn("신규 매수 검토 근거가 추가", story["evidenceReason"])
        self.assertEqual([], summary["decisionChange"]["currentCandidates"])
        self.assertEqual("NO_ACTION", summary["decisionChange"]["finalAction"])
        event["ruleComparisons"][0]["comparison"] = "unverified"
        self.assertNotEqual(title, compact_rulebox_summary(packet)["checkTitle"])

    def test_verified_crossing_headline_reports_result_and_keeps_next_check(self):
        from digital_twin.modules.notifications.application.notification.final_rule_evidence import ensure_final_rule_evidence
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects")
        rule = next(r for r in current["rules"] if r["id"] == RELATIVE)
        rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": RELATIVE})
        before = "2026-08-10T06:30:00Z"
        row = {"conditionId": "orderbook", "evidenceId": "stock:NVDA#orderbook", "field": "bidAskImbalance",
               "operator": ">=", "expectedValue": 8, "observedValue": 10.96,
               "provenance": {"sourceAsOf": AT, "freshnessStatus": "fresh"}}
        now = measurement_packet(RELATIVE, "NVDA", "model", "feature", AT, [row])
        prior = measurement_packet(RELATIVE, "NVDA", "model", "prior", before,
                                   [{**row, "observedValue": -6.81, "provenance": {"sourceAsOf": before, "freshnessStatus": "fresh"}}])
        group = next(g for g in brief["judgment"]["evidenceComposition"]["evidenceGroups"] if g["ruleId"] == RELATIVE)
        group["sourceMeasurements"] = now
        comparison = {"ruleId": RELATIVE, "comparison": "verified", "current": {
            "contractMatched": True, "releaseId": "model", "sourceFeatureSnapshotId": "feature", "observedAt": AT,
            "sourceMeasurements": now}, "previous": {"status": "not-supported", "releaseId": "model",
            "sourceFeatureSnapshotId": "prior", "observedAt": before, "failedConditionIds": ["orderbook"],
            "unmatchedMeasurements": prior}}
        event.update(changeKind="reactivated", previousState="invalidated", currentState="observed",
                     sourceRuleIds=[RELATIVE], ruleComparisons=[comparison], decisionImpact={"status": "unchanged"})
        summary = compact_rulebox_summary(packet)
        self.assertEqual("매수·매도 대기 물량 차이 +10.96% · 기준 충족", summary["checkTitle"])
        self.assertTrue(any("+8% 이상인지 확인" in row for row in summary["ruleDecisionStory"]["nextChecks"]))
        rendered = ensure_final_rule_evidence("이번 +10.96%, 직전 -6.81%", {"relationChangeEvidence": packet}, IDENTITY["accountId"])
        self.assertIn("+10.96% / 기준 +8% 이상", rendered)
        self.assertNotIn("이전 비교값 없음", rendered)
        comparison["previous"]["unknownConditionIds"] = ["orderbook"]
        summary = compact_rulebox_summary(packet)
        self.assertEqual(summary["ruleChecks"][0]["title"] + " · 조건 재확인", summary["checkTitle"])
        self.assertIn("어떤 수치가 기준을 다시 넘었는지 알 수 없습니다", summary["ruleDecisionStory"]["reason"])
        comparison["comparison"] = "unverified"
        self.assertNotIn("조건 재확인", compact_rulebox_summary(packet)["checkTitle"])

    def test_rate_alert_leads_with_two_confirmed_values_from_one_rule(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        current["facts"].append({"id": "name", "value": "엔비디아"})
        current["decisionBrief"].update(IDENTITY, authority="typedb-materialized-decision-effects")
        for rule in current["rules"]:
            rule["matched"] = True
            rule["claimContract"] = {"claimType": "market-hypothesis"}
        event.update(changeKind="reactivated", previousState="invalidated", ruleComparisons=[],
                     decisionImpact={"status": "unchanged"})
        event["hypothesis"]["expectedOutcome"] = "거시·연관자산 충격이 종목 위험으로 전이"
        groups = {g["ruleId"]: g for g in current["decisionBrief"]["judgment"]["evidenceComposition"]["evidenceGroups"]}
        rate = {"conditionId": "rate", "evidenceId": "stock:NVDA|HAS_RATE_SENSITIVITY|interest-rate:DGS2",
                "targetKind": "interest-rate", "field": "delta5dBp", "operator": ">=", "expectedValue": 15,
                "observedValue": 21, "context": {"rateSeriesId": "DGS2", "observationDate": "2026-08-07"},
                "provenance": {"sourceAsOf": "2026-08-07", "freshnessStatus": "unknown"}}
        price = {"conditionId": "reaction", "evidenceId": "stock:NVDA#priceChangeRate", "targetKind": "stock",
                 "field": "priceChangeRate", "operator": "<=", "expectedValue": -1, "observedValue": -2.92,
                 "provenance": {"sourceAsOf": AT, "freshnessStatus": "fresh", "judgementEvidenceUsable": True}}

        def measure(rule_id, rows):
            groups[rule_id]["sourceMeasurements"] = measurement_packet(rule_id, "NVDA", "model", "feature", AT, rows)

        measure(RATE, [rate, price])
        summary = compact_rulebox_summary(packet)
        self.assertTrue(summary["lead"].startswith(
            "미국 2년 국채 금리는 5회 전 기록보다 0.21%p 올랐고, 엔비디아 주가는 전일 대비 2.92% 내렸습니다."))
        reason = summary["ruleDecisionStory"]["reason"]
        self.assertIn("각각 현재 기준을 충족", reason)
        self.assertIn("어떤 수치가 기준을 다시 넘었는지 알 수 없습니다", reason)
        self.assertNotIn("외부 시장의 위험 전달 가능성", reason)
        self.assertIn("2026-08-07 자료", str(summary["ruleChecks"]))
        companion = next(g for g in summary["ruleChecks"] if g["ruleId"] == RELATIVE)
        self.assertIn(companion["values"][0], summary["ruleDecisionStory"]["evidenceReason"])
        self.assertIn("원인을 특정할 수 없습니다", reason)

        # A price witness from another rule and a stale stock quote cannot supply this sentence.
        measure(RELATIVE, [price])
        measure(RATE, [rate])
        self.assertNotIn("0.21%p 올랐고", compact_rulebox_summary(packet)["lead"])
        measure(RATE, [rate, {**price, "provenance": {"sourceAsOf": AT, "freshnessStatus": "stale"}}])
        self.assertNotIn("0.21%p 올랐고", compact_rulebox_summary(packet)["lead"])

    def test_confirmed_price_and_flow_contrast_leads_with_both_facts(self):
        from digital_twin.modules.notifications.application.notification.final_rule_evidence import ensure_final_rule_evidence
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects")
        current["marketSignalCoverage"] = {"investor": {"isEstimate": True, "sourceAsOf": AT}}
        rule = next(r for r in current["rules"] if r["id"] == RELATIVE)
        rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": RELATIVE})
        event.update(changeKind="counter-added", sourceRuleIds=[RELATIVE], decisionImpact={"status": "unchanged"})
        provenance = {"sourceAsOf": AT, "freshnessStatus": "fresh"}
        price = {"conditionId": "price", "evidenceId": "stock:NVDA#price", "field": "priceChangeRate",
                 "operator": ">", "expectedValue": 1, "observedValue": 2.6, "provenance": provenance}
        flow = {"conditionId": "flow", "evidenceId": "stock:NVDA#flow", "field": "smartMoneyNetVolume",
                "operator": "<", "expectedValue": 0, "observedValue": -148000, "provenance": provenance}
        group = next(g for g in brief["judgment"]["evidenceComposition"]["evidenceGroups"] if g["ruleId"] == RELATIVE)
        group["sourceMeasurements"] = measurement_packet(RELATIVE, "NVDA", "model", "feature", AT, [price, flow])
        summary = compact_rulebox_summary(packet)
        self.assertEqual("주가 +2.6% · 외국인·기관 합산 순매도 148,000주 (장중 추정)", summary["checkTitle"])
        self.assertIn("장중 추정됐습니다", summary["ruleDecisionStory"]["evidenceReason"])
        supplemented = ensure_final_rule_evidence("현재 판단", {"relationChangeEvidence": packet}, IDENTITY["accountId"])
        self.assertIn("외국인·기관 합산 순매도 148,000주 · 기준 순매도", supplemented)
        self.assertNotIn("순매수 -148,000주", supplemented)
        group["sourceMeasurements"] = measurement_packet(RELATIVE, "NVDA", "model", "feature", AT, [
            {**price, "expectedValue": 3}, flow])
        self.assertNotIn("주가 +2.6% · 외국인·기관 합산 순매도", compact_rulebox_summary(packet)["checkTitle"])

    def test_rule_alert_separates_failed_conditions_from_current_confirmations(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        group = next(g for g in current["decisionBrief"]["judgment"]["evidenceComposition"]["evidenceGroups"]
                     if g["ruleId"] == RELATIVE)
        rows = [{"conditionId": "level-retest", "evidenceId": "stock:NVDA#ma5", "field": "ma5Distance",
                 "observedValue": 1.34, "operator": op, "expectedValue": boundary,
                 "provenance": {"sourceAsOf": AT}} for op, boundary in ((">=", -1), ("<=", 1.5))]
        source = measurement_packet(RELATIVE, "NVDA", "model", "feature", AT, rows)
        group["sourceMeasurements"] = source
        first = compact_rulebox_summary(packet)
        purposes = dict((key, values) for key, _, values in first["sections"])
        self.assertIn("관찰 기준으로 정한 가격 범위", purposes["notification-purpose"][0])
        self.assertEqual(["가설을 뒷받침한 조건", "현재가는 5일 평균보다 1.34% 위",
                          "기준 범위 5일 평균 기준 1% 아래~1.5% 위 · 범위 안"], purposes["decision-impact"])

        waiting = deepcopy(packet)
        saved = waiting["current"]
        saved["facts"] += [{"id": "ma5", "value": 100 / 1.0134}]
        next(item for item in saved["facts"] if item["id"] == "quantity")["value"] = 0
        for rule in saved["rules"]:
            rule["matched"] = True
        saved["decisionBrief"].update(IDENTITY, authority="typedb-materialized-decision-effects",
            checks=[{"ruleId": RELATIVE, "decisionEffect": "defer"}], unavailableCandidates=[{
                "ruleId": RATE, "action": "BUY", "decisionEffect": "support", "exclusionReasons": ["outside-allowed-actions"],
                "hypotheses": [{"id": "hypothesis:buy", "executionEligible": False, "qualification": "observed", "outcomeCount": 4}]}])
        saved["hypotheses"] = [{"id": "hypothesis:buy", "qualification": {
            "status": "observed", "decisiveOutcomeCount": 4, "directionalHitRate": 0, "policy": {"activeFloor": 12}}}]
        waiting["customerEvents"][0]["decisionImpact"] = {"status": "changed",
            "previous": {"candidateActions": ["BUY"]}, "current": {"candidateActions": []}}
        wait_summary = compact_rulebox_summary(waiting)
        self.assertEqual("지금은 신규 매수를 보류합니다.", wait_summary["lead"])
        sections = {key: rows for key, _, rows in wait_summary["sections"]}
        self.assertIn("대기 범위 약", sections["decision-impact"][1])
        self.assertIn("검증 사례가 아직 부족합니다", " ".join(sections["decision-basis"]))
        self.assertIn("4건 · 방향 적중률 0%", wait_summary["qualificationDetails"][0])
        self.assertIn("최소 12건", wait_summary["qualificationDetails"][0])
        self.assertIn("위쪽 경계(현재 $100.16)", sections["next-check-contract"][0])
        self.assertIn("아래쪽 경계(현재 $97.69)", sections["next-check-contract"][0])
        observed = deepcopy(waiting)
        observed["customerEvents"][0].update(
            sourceRuleIds=[RATE], ruleComparisons=[{"ruleId": RATE}],
            decisionImpact={"status": "unchanged"})
        result = compact_rulebox_summary(observed)
        evidence = {key: rows for key, _, rows in result["sections"]}["decision-impact"]
        split = evidence.index("현재 판단에 함께 쓰인 다른 규칙")
        self.assertIn("금리", " ".join(evidence[:split]))
        self.assertIn("대기 범위 약", evidence[split + 1])
        self.assertIn("1% 아래~1.5% 위", evidence[split + 1])
        self.assertNotIn("대기 범위", " ".join(evidence[:split]))
        observed["current"]["decisionBrief"]["worldId"] = "unrelated"
        self.assertNotIn("현재 판단에 함께 쓰인 다른 규칙", str(compact_rulebox_summary(observed)["sections"]))
        saved["decisionBrief"]["worldId"] = "unrelated"
        self.assertFalse(compact_rulebox_summary(waiting)["qualificationDetails"])

        event.update(changeKind="support-removed", evidenceChanges=[
            {"kind": "support-removed", "evidence": [{"evidence": {"ruleId": RELATIVE}}]}])
        event["ruleComparisons"] = [{"ruleId": RELATIVE, "comparison": "verified", "previous": {
            "contractMatched": True, "releaseId": "model", "sourceFeatureSnapshotId": "feature", "sourceMeasurements": source},
            "current": {"status": "not-supported", "failedConditionIds": ["level-retest"]}},
            {"ruleId": RATE, "comparison": "verified", "current": {"contractMatched": True}}]
        current["decisionBrief"]["judgment"]["evidenceComposition"]["evidenceGroups"].remove(group)
        saved = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        sections = {key: rows for key, _, rows in summary["sections"]}
        self.assertIn("5일 평균", sections["notification-purpose"][0])
        self.assertIn("이번에 기준을 충족하지 않았습니다.", sections["notification-purpose"][0])
        self.assertNotIn("금리", " ".join(sections["decision-impact"]))
        self.assertNotIn("+1.34%", " ".join(sections["decision-impact"]))
        self.assertEqual([RELATIVE], [r["ruleId"] for r in summary["focusContract"]["changedRules"]])
        self.assertEqual(saved, packet)

        # The same notice can report an action's supporting premise and a
        # different rule that argues against it. The counter cannot create SELL.
        varied = observation_packet()
        current = varied["current"]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects",
            candidates=[{"ruleId": RATE, "action": "BUY", "decisionEffect": "support",
                         "hypotheses": [{"id": "hypothesis:buy"}]}])
        for rule in current["rules"]:
            rule["matched"] = True
            if rule["id"] == RELATIVE:
                rule["claimContract"] = {"statement": "가격 상승 중 외국인·기관 합산 순매도 추정 이후 가격 반응을 검증하는 가설"}
        varied["customerEvents"][0].update(
            changeKind="counter-added", sourceRuleIds=[RATE],
            hypothesis={"id": "hypothesis:buy", "qualification": {"status": "observed"}},
            decisionImpact={"status": "changed", "previous": {"candidateActions": []},
                            "current": {"candidateActions": ["BUY"]}})
        result = compact_rulebox_summary(varied)
        sections = {key: rows for key, _, rows in result["sections"]}
        self.assertIn("신규 매수에 신중할 근거", sections["decision-impact"])
        self.assertIn("신규 매수 검토를 뒷받침한 근거", sections["decision-impact"])
        self.assertNotIn("전량 매도 검토", str(sections["decision-impact"]))
        self.assertIn("합산 수급이 순매도로 추정되는지", str(sections["changed-rules"]))

        varied["customerEvents"][0].update(changeKind="support-added", sourceRuleIds=[RELATIVE])
        brief["candidates"] = [{"ruleId": RELATIVE, "action": "SELL", "decisionEffect": "support"}]
        result = compact_rulebox_summary(varied)
        sections = {key: rows for key, _, rows in result["sections"]}
        self.assertIn("전량 매도 검토를 뒷받침한 근거", sections["decision-impact"])
        brief["worldId"] = "other-world"
        self.assertNotIn("전량 매도 검토를 뒷받침한 근거", str(compact_rulebox_summary(varied)["sections"]))

    def test_observation_digest_preserves_previous_scope_and_separate_multi_rule_boundaries(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        packet = observation_packet()
        old = packet["previous"] = deepcopy(packet["current"])
        groups = old["decisionBrief"]["judgment"]["evidenceComposition"]["evidenceGroups"]
        for group in groups:
            p = group["sourceMeasurements"]
            for row in p["measurements"]:
                if row["field"] == "relativeReturnPct":
                    row["observedValue"] = 2.5
                    row["context"].update(stockChangeRate=0, relativeReturnPct=2.5)
            group["sourceMeasurements"] = measurement_packet(p["hypothesisContractId"], p["symbol"],
                p["modelReleaseId"], p["sourceFeatureSnapshotId"], AT, p["measurements"])
        self.assertIn("이전 차이 +2.5%p", str(compact_rulebox_summary(packet)["sections"]))
        valid_before = deepcopy(old)
        for incompatible in ("later-receipt", "other-currency", "other-model"):
            packet["previous"] = deepcopy(valid_before)
            for group in packet["previous"]["decisionBrief"]["judgment"]["evidenceComposition"]["evidenceGroups"]:
                p = group["sourceMeasurements"]
                if incompatible == "other-currency":
                    for row in p["measurements"]: row["context"]["currency"] = "KRW"
                group["sourceMeasurements"] = measurement_packet(p["hypothesisContractId"], p["symbol"],
                    "other-model" if incompatible == "other-model" else p["modelReleaseId"], p["sourceFeatureSnapshotId"],
                    "2026-08-11T07:00:00Z" if incompatible == "later-receipt" else AT, p["measurements"])
            self.assertNotIn("이전 차이 +2.5%p", str(compact_rulebox_summary(packet)["sections"]), incompatible)
        packet["previous"] = old
        old_judgment = old["decisionBrief"]["judgment"]
        old_judgment["accountId"] = old_judgment["evidenceComposition"]["accountId"] = "another-account"
        self.assertNotIn("이전 차이 +2.5%p", str(compact_rulebox_summary(packet)["sections"]))
        packet["customerEvents"][0]["ruleComparisons"].append({"ruleId": RATE})
        summary = compact_rulebox_summary(packet)
        sections = {key: "\n".join(rows) for key, _, rows in summary["sections"]}
        for expected in ("+1%p 이상", "+2%p 이상", "-0.15%p 이하", "2026-08-07 자료"):
            self.assertIn(expected, sections["decision-impact"])
        for expected in ("+1%p 이상", "+2%p 이상", "-0.15%p 이하"):
            self.assertIn(expected, sections["next-check-contract"])
        next_rows = next(rows for key, _, rows in summary["sections"] if key == "next-check-contract")
        self.assertEqual(4, len(next_rows))
        self.assertIn("같은 자료", sections["decision-basis"])
        relationship = packet["current"]["decisionBrief"]["judgment"]["evidenceComposition"]["relationships"][0]
        relationship["opposingDirections"] = True
        self.assertIn("서로 반대되는 근거", compact_rulebox_summary(packet)["lead"])

    def test_notice_direction_is_scoped_to_the_changed_evidence_and_not_selected_action(self):
        from digital_twin.modules.notifications.domain.investment_notice_signal import (
            apply_investment_notice_signal, relation_signal_presentation,
        )

        packet = observation_packet()
        current = packet["current"]
        active, risk = current["rules"]
        for rule in current["rules"]:
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rule["id"]})
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", candidateActions=[],
                     finalActionSelected=False, action="NO_ACTION",
                     checks=[{"ruleId": active["id"], "ruleKind": "predictive-hypothesis",
                              "relationType": "HAS_INFERRED_SUPPORT", "evidenceRole": "support",
                              "decisionEffect": "defer"}],
                     candidates=[{"ruleId": risk["id"], "ruleKind": "predictive-hypothesis",
                                  "action": "TRIM", "evidenceRole": "risk", "decisionEffect": "constrain"}])
        event = packet["customerEvents"][0]
        event.update(sourceRuleIds=[active["id"]], eligible=True, changeKind="reactivated")
        context = {"relationChangeEvidence": packet, "symbol": "NVDA"}
        before = deepcopy(packet)
        def header(body="기존 메시지"):
            return apply_investment_notice_signal(body, "investmentInsight", context, "account-1")
        text = header()
        self.assertEqual(["근거 방향: 매수에 우호적", "매매 검토 후보: 없음 · 최종 판단: 매수·매도 결정 없음"], text.splitlines()[:2])
        self.assertEqual(text, header(text))
        self.assertEqual(before, packet)
        context["ruleboxNotificationSummary"] = {"checkTitle": "기준 충족"}
        title = "<b>🔗 예시 종목 · 기준 충족</b>"
        combined = header(title + "\n\n" + text)
        self.assertEqual(text.splitlines()[:2], combined.splitlines()[:2])
        self.assertEqual(1, combined.count(title))
        self.assertEqual(combined, header(combined))

        # A confirmed entry-opportunity check can support buying even when
        # execution is deferred and no trade candidate is published.
        brief["checks"][0]["relationType"] = "HAS_INFERRED_ENTRY_OPPORTUNITY"
        self.assertEqual(text.splitlines()[:2], header().splitlines()[:2])
        brief["checks"][0]["ruleKind"] = "execution-feasibility"
        self.assertEqual("근거 방향: 방향 없음", header().splitlines()[0])
        brief["checks"][0]["ruleKind"] = "predictive-hypothesis"
        brief["checks"][0]["relationType"] = "HAS_INFERRED_SUPPORT"

        from digital_twin.modules.model_registry.domain.rule_claim_contract import ENTRY_WAIT_RULE_ID, ENTRY_WAIT_USE
        ordinary_id, ordinary_claim = active["id"], active["claimContract"]
        active.update(id=ENTRY_WAIT_RULE_ID, claimContract={"claimType": "market-hypothesis",
                                                           "ruleId": ENTRY_WAIT_RULE_ID,
                                                           "ruleUse": ENTRY_WAIT_USE})
        brief["checks"][0]["ruleId"] = ENTRY_WAIT_RULE_ID
        event["sourceRuleIds"] = [ENTRY_WAIT_RULE_ID]
        self.assertEqual("근거 방향: 방향 없음", header().splitlines()[0])
        active.update(id=ordinary_id, claimContract=ordinary_claim)
        brief["checks"][0]["ruleId"] = ordinary_id
        event["sourceRuleIds"] = [ordinary_id]

        addition = {"kind": "counter-added", "evidence": [
            {"change": "added", "evidence": {"ruleId": risk["id"]}},
        ]}
        event.update(changeKind="counter-added", evidenceChanges=[addition])
        brief["candidateActions"] = ["TRIM"]
        risk_text = header()
        self.assertEqual("근거 방향: 하락 위험 신호", risk_text.splitlines()[0])
        legacy_text = risk_text.replace("근거 방향: 하락 위험 신호", "근거 방향: 매도·축소 쪽 위험 근거", 1)
        self.assertEqual(risk_text, header(legacy_text))
        self.assertEqual(risk_text, header(risk_text))
        self.assertIn("매매 검토 후보: 일부 축소 · 최종 판단: 매수·매도 결정 없음", header())
        brief.update(finalActionSelected=True, action="HOLD")
        self.assertIn("최종 판단: 보유", header())
        other = {"kind": "support-added", "evidence": [
            {"change": "added", "evidence": {"ruleId": active["id"]}},
        ]}
        event.update(changeKind="mixed-evidence", evidenceChanges=[addition, other])
        self.assertIn("혼재", header().splitlines()[0])
        event.update(changeKind="support-removed")
        self.assertEqual("근거 방향: 방향 없음", header().splitlines()[0])
        self.assertIn("검토 후보: 일부 축소", header())
        event.update(changeKind="reactivated", evidenceChanges=[])
        active["referenceOnly"] = True
        self.assertEqual("근거 방향: 방향 없음", header().splitlines()[0])
        self.assertEqual(("neutral", ""), relation_signal_presentation(packet, "other-account", "NVDA"))
        event["worldId"] = "other-world"
        self.assertEqual(("neutral", ""), relation_signal_presentation(packet, "account-1", "NVDA"))
        self.assertEqual("기존 메시지", apply_investment_notice_signal("기존 메시지", "marketObservation", context, "account-1"))

    def test_removed_rule_uses_frozen_label_only_for_a_verified_scoped_comparison(self):
        from digital_twin.modules.notifications.domain.relation_notice_focus import changed_rule_rows

        packet = observation_packet()
        packet["current"]["facts"].append({"id": "name", "value": "Nvidia"})
        removed = "graph.test.removed.v1"
        change = {"change": "removed", "evidence": {
            "ruleId": removed, "label": "Nvidia · 이동평균 이상과 순매수 확인 · 모델 신호",
        }}
        event = packet["customerEvents"][0]
        event.update(changeKind="support-removed",
                     evidenceChanges=[{"kind": "support-removed", "evidence": [change]}],
                     ruleComparisons=[{"ruleId": removed, "comparison": "verified"}])
        before = deepcopy(packet)
        row, = changed_rule_rows(packet)
        self.assertEqual(removed, row["ruleId"])
        self.assertEqual("이동평균 이상과 순매수 확인", row["label"])
        self.assertEqual("지지 근거 제외", row["state"])
        self.assertEqual(before, packet)
        for mutation in ("wrong-scope", "unverified", "conflicting-label"):
            candidate = deepcopy(packet)
            altered = candidate["customerEvents"][0]
            if mutation == "wrong-scope":
                altered["accountId"] = "another-account"
            elif mutation == "unverified":
                altered["ruleComparisons"][0]["comparison"] = "unverified"
            else:
                altered["evidenceChanges"][0]["evidence"].append({
                    **change, "evidence": {**change["evidence"], "label": "다른 규칙 이름"},
                })
            self.assertEqual("연결된 조건", changed_rule_rows(candidate)[0]["label"], mutation)

    def test_removed_candidate_headline_does_not_use_a_continuing_rule_check(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        current.update(observedAt=AT, source="watchlist")
        next(row for row in current["facts"] if row["id"] == "quantity")["value"] = 0
        recovery = "graph.watchlist.temporal.recovery_entry.v1"
        for rule in current["rules"]:
            if rule["id"] == RELATIVE:
                rule.update(id=recovery, label="저점 이후 회복")
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis"})
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", candidateActions=["HOLD"],
                     finalActionSelected=False, action="NO_ACTION", checks=[{"ruleId": RATE, "decisionEffect": "defer"}])
        prior = deepcopy(current)
        prior["observedAt"] = "2026-08-10T06:40:00Z"
        prior["decisionBrief"]["candidateActions"] = ["BUY", "HOLD"]
        packet.update(previous=prior, baselineAvailable=True)
        event.update(eligible=True, changeKind="support-removed", sourceRuleIds=[RATE], ruleComparisons=[
            {"ruleId": recovery, "comparison": "verified"}], evidenceChanges=[{"kind": "support-removed", "evidence": [
                {"change": "removed", "evidence": {"ruleId": recovery, "label": "저점 이후 회복"}}]}])
        frozen = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        self.assertEqual("신규 매수 후보 제외", summary["checkTitle"])
        self.assertIn("‘저점 이후 주가 회복’ 근거가 이번 판단에서 빠졌습니다.", summary["ruleDecisionStory"]["reason"])
        self.assertIn("미국 10년", str(summary["ruleDecisionStory"]["nextChecks"]))
        self.assertIn("비교 수치가 확인되지 않았습니다", str(summary["sections"]))
        self.assertNotIn("금리", summary["checkTitle"])
        self.assertEqual(frozen, packet)
        self.assertIn("이 신호가 실제로 약해졌는지는 확인되지 않았습니다", summary["ruleDecisionStory"]["reason"])
        # A continuing rule must not replace the explanation when only the evidence changed.
        current["decisionBrief"]["candidateActions"] = []
        prior["decisionBrief"]["candidateActions"] = []
        summary = compact_rulebox_summary(packet)
        self.assertIn("근거가 이번 판단에서 빠짐", summary["checkTitle"])
        self.assertNotIn("확인하세요", summary["checkTitle"])
        event["ruleComparisons"][0]["comparison"] = "unverified"
        self.assertNotIn("근거가 이번 판단에서 빠짐", compact_rulebox_summary(packet)["checkTitle"])

    def test_entry_wait_and_removed_support_do_not_share_the_current_comparison(self):
        from digital_twin.modules.notifications.application.notification.final_rule_evidence import ensure_final_rule_evidence
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        rid = "graph.watchlist.pullback.entry.v1"
        current.update(observedAt=AT, source="watchlist")
        next(r for r in current["facts"] if r["id"] == "quantity")["value"] = 0
        current["facts"].append({"id": "ma5", "value": 100 / 1.0134})
        for rule in current["rules"]:
            if rule["id"] == RELATIVE:
                rule.update(id=rid, label="이동평균 주변 가격 범위 확인")
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis"})
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", candidateActions=["HOLD"],
                     finalActionSelected=False, action="NO_ACTION", checks=[{"ruleId": rid, "decisionEffect": "defer"}])
        groups = brief["judgment"]["evidenceComposition"]["evidenceGroups"]
        group = next(g for g in groups if g["ruleId"] == RELATIVE)
        rows = [{"conditionId": "level-retest", "evidenceId": "stock:NVDA#ma5", "field": "ma5Distance",
                 "observedValue": 1.34, "operator": op, "expectedValue": boundary,
                 "provenance": {"sourceAsOf": AT}} for op, boundary in ((">=", -1), ("<=", 1.5))]
        group.update(ruleId=rid, sourceMeasurements=measurement_packet(rid, "NVDA", "model", "feature", AT, rows))
        event.update(eligible=True, changeKind="support-removed", sourceRuleIds=[RATE], ruleComparisons=[
            {"ruleId": rid, "comparison": "verified", "current": {"contractMatched": True}}],
            evidenceChanges=[{"kind": "support-removed", "evidence": [{"change": "removed", "evidence": {
                "ruleId": rid, "label": "이동평균 주변 가격 범위 확인"}}]}])
        packet["customerEvents"].append({**IDENTITY, "eventId": "entry-wait", "purpose": "entry-wait",
            "changeKind": "entry-wait-applied", "sourceRuleIds": [rid], "entryWaitState": {
                **IDENTITY, "state": "applied", "level": "ma5", "price": 100, "currency": "USD", "sourceAsOf": AT,
                "bands": {"ma5": {"days": 5, "average": 100 / 1.0134, "distance": 1.34,
                                    "low": -1, "high": 1.5, "position": "inside"}}}})
        frozen = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        self.assertIn("5일 평균 매수 대기 범위 안", summary["checkTitle"])
        self.assertNotIn("확인하세요", summary["checkTitle"])
        self.assertIn("이동평균 기준으로는 매수 대기", summary["lead"])
        group, = summary["ruleChecks"]
        self.assertEqual("이동평균 부근의 주가 회복 가능성", group["title"])
        self.assertEqual([], group["values"], "current waiting data cannot prove removal of a different evidence role")
        self.assertEqual("지지 근거 제외", group["state"])
        sections = {key: rows for key, _, rows in summary["sections"]}
        self.assertIn("범위 안", str(sections["entry-wait-change"]))
        self.assertIn("비교 수치가 확인되지 않았습니다", str(sections["rule-check-1"]))
        self.assertNotIn("1.34%", str(sections["rule-check-1"]))
        from digital_twin.modules.notifications.domain.relation_notice_focus import changed_rule_rows
        changes = changed_rule_rows(packet)
        self.assertEqual(["이동평균 부근의 주가 회복 가능성", "이동평균 근처 매수 대기"],
                         [r["displayName"] for r in changes])
        self.assertEqual(["지지 근거 제외", "매수 대기 적용"], [r["state"] for r in changes])
        ctx = {"symbol": "NVDA", "relationChangeEvidence": packet}
        final = ensure_final_rule_evidence("본문", ctx, IDENTITY["accountId"])
        self.assertIn("이동평균 부근의 주가 회복 가능성", final)
        self.assertIn("이 규칙의 실제 비교값과 기준을 확인할 수 없습니다", final)
        self.assertIn("이동평균 근처 매수 대기", final)
        self.assertEqual("partial", ctx["finalRuleEvidenceQuality"]["status"])
        self.assertEqual(frozen, packet)

    def test_grouped_observation_explains_qualification_when_no_candidate_is_published(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", action="NO_ACTION",
                     candidateActions=[], candidates=[], unavailableCandidates=[], finalActionSelected=False,
                     dispositionCode="HYPOTHESIS_QUALIFICATION_PENDING",
                     executionDisposition="hypothesis-qualification-required",
                     checks=[{"ruleId": RELATIVE, "decisionEffect": "defer"}])
        event.update(changeKind="reactivated", previousState="invalidated", currentState="observed",
                     decisionImpact={"status": "unchanged"})
        for rule in current["rules"]:
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rule["id"],
                        "claimContractId": "claim:" + rule["id"], "ruleFingerprint": "v1"})
        rule = next(r for r in current["rules"] if r["id"] == RELATIVE)
        current["hypotheses"] = [{"id": "hypothesis:relative", "claimContract": deepcopy(rule["claimContract"]),
                                  "qualification": {"status": "shadow", "decisiveOutcomeCount": 1,
                                                    "directionalHitRate": 1, "policy": {"activeFloor": 12}}}]
        frozen = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        sections = {key: rows for key, _, rows in summary["sections"]}
        self.assertIn("성과 검증 기준을 아직 충족하지 않아 매매 후보로 선정하지 않았습니다", sections["decision-basis"][0])
        self.assertIn("성과 판정 사례 1건 / 최소 12건 필요", sections["decision-basis"][1])
        self.assertIn("rule-check-1", sections)
        self.assertEqual(packet, frozen)
        qualification = current["hypotheses"][0]["qualification"]
        qualification.update(decisiveOutcomeCount=12, directionalHitRate=.5)
        qualification["policy"]["activeMinHitRate"] = .6
        rows = next(rows for key, _, rows in compact_rulebox_summary(packet)["sections"] if key == "decision-basis")
        self.assertIn("과거 방향 적중률 50% / 기준 60% 미달", rows[1])
        current["hypotheses"][0]["claimContract"]["ruleFingerprint"] = "different"
        rows = next(rows for key, _, rows in compact_rulebox_summary(packet)["sections"] if key == "decision-basis")
        self.assertEqual(2, len(rows))
        self.assertIn("개별 성과 검증 기록은 확인되지 않았습니다", rows[1])
        self.assertNotIn("50%", rows[1])
        brief["dispositionCode"] = "NO_MATERIAL_PREDICTIVE_RULE_MATCH"
        self.assertNotIn("성과 검증 기준을 아직 충족하지 않아 매매 후보로 선정하지 않았습니다",
                         str(compact_rulebox_summary(packet)["sections"]))

    def test_pending_visible_candidate_explains_each_linked_rules_own_performance(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        current["source"] = "watchlist"
        next(f for f in current["facts"] if f["id"] == "quantity")["value"] = 0
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", action="NO_ACTION",
                     candidateActions=["BUY"], finalActionSelected=False, qualificationPending=True,
                     dispositionCode="HYPOTHESIS_QUALIFICATION_PENDING", executionDisposition="hypothesis-qualification-required")
        event.update(eligible=True, changeKind="reactivated", sourceRuleIds=[RELATIVE], previousState="invalidated",
                     ruleComparisons=[{"ruleId": RELATIVE, "comparison": "verified"}])
        hypotheses = []
        for rule in current["rules"]:
            rid = rule["id"]
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rid,
                        "claimContractId": "claim:" + rid, "ruleFingerprint": "v1"})
            hypotheses.append({"id": "hypothesis:" + rid, "claimContract": deepcopy(rule["claimContract"]),
                "qualification": {"status": "shadow" if rid == RELATIVE else "observed",
                                  "decisiveOutcomeCount": 0 if rid == RELATIVE else 16,
                                  "directionalHitRate": 0 if rid == RELATIVE else .375,
                                  "policy": {"activeFloor": 12, "activeMinHitRate": .6}}})
        current["hypotheses"] = hypotheses
        group = {"action": "BUY", "executionEligible": False, "supportingRuleIds": [RELATIVE, RATE],
                 "hypothesisIds": [h["id"] for h in hypotheses]}
        judgment = brief["judgment"]
        judgment["candidateGroups"] = [group]
        judgment["responsePlan"] = {**IDENTITY, "version": "native-response-plan-v2", "authority": "typedb-materialized-synthesis",
                                    "pendingCandidates": [{**group, "pendingReason": "execution-qualification-pending"}]}
        frozen = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        rows = next(rows for key, _, rows in summary["sections"] if key == "decision-basis")
        self.assertIn("신규 매수 검토 근거의 성과 판정 사례 0건 / 최소 12건 필요", str(rows))
        self.assertIn("성과 판정 사례 16건 · 과거 방향 적중률 37.5% / 기준 60% 미달", str(rows))
        self.assertEqual("현재도 적용 중", next(g["state"] for g in summary["ruleChecks"] if g["ruleId"] == RATE))
        self.assertNotIn("매매 후보로 선정하지 않았습니다", str(rows))
        self.assertEqual(frozen, packet)
        group["hypothesisIds"] = ["hypothesis:" + RELATIVE]
        self.assertNotIn("성과 판정 사례 16건", str(compact_rulebox_summary(packet)["sections"]))
        judgment["responsePlan"]["worldId"] = "other"
        self.assertNotIn("성과 판정 사례 0건", str(compact_rulebox_summary(packet)["sections"]))

    def test_removed_premise_notice_explains_remaining_pending_candidate(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        current.update(observedAt=AT, source="watchlist")
        next(f for f in current["facts"] if f["id"] == "quantity")["value"] = 0
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", action="NO_ACTION",
                     candidateActions=["BUY"], finalActionSelected=False,
                     dispositionCode="HYPOTHESIS_QUALIFICATION_PENDING", executionDisposition="hypothesis-qualification-required")
        rule = next(r for r in current["rules"] if r["id"] == RELATIVE)
        rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": RELATIVE,
                    "claimContractId": "claim:relative", "ruleFingerprint": "v1"})
        current["hypotheses"] = [{"id": "hypothesis:relative", "claimContract": deepcopy(rule["claimContract"]),
            "qualification": {"status": "shadow", "decisiveOutcomeCount": 2, "directionalHitRate": 0,
                              "policy": {"activeFloor": 12, "activeMinHitRate": .6}}}]
        group = {"action": "BUY", "executionEligible": False, "supportingRuleIds": [RELATIVE],
                 "hypothesisIds": ["hypothesis:relative"]}
        judgment = brief["judgment"]
        judgment["candidateGroups"] = [group]
        judgment["responsePlan"] = {**IDENTITY, "version": "native-response-plan-v2", "authority": "typedb-materialized-synthesis",
                                    "pendingCandidates": [{**group, "pendingReason": "execution-qualification-pending"}]}
        # The removed premise is no longer in either rule inventory.
        removed = "rule:removed"
        event.update(eligible=True, changeKind="support-removed", sourceRuleIds=[RELATIVE],
                     ruleComparisons=[{"ruleId": removed, "comparison": "verified"}],
                     evidenceChanges=[{"kind": "support-removed", "evidence": [
                         {"change": "removed", "evidence": {"ruleId": removed, "label": "이전 수급 조건"}}]}])
        frozen = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        self.assertFalse(summary.get("ruleChecks"))
        rows = next(rows for key, _, rows in summary["sections"] if key == "decision-basis")
        self.assertIn("신규 매수 검토 이유", str(rows))
        self.assertIn("성과 판정 사례 2건 / 최소 12건 필요", str(rows))
        self.assertIn("과거 방향 적중률 0% / 기준 60% 미달", str(rows))
        self.assertEqual(frozen, packet)
        rule["evidenceUsableForJudgement"] = False
        self.assertNotIn("신규 매수 검토 이유", str(compact_rulebox_summary(packet)["sections"]))

    def test_confirmed_counter_observation_explains_quarantined_evidence(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", action="NO_ACTION",
                     candidateActions=[], candidates=[], finalActionSelected=False,
                     dispositionCode="HYPOTHESIS_RESEARCH_ONLY", executionDisposition="hypothesis-research-only",
                     unavailableCandidates=[{"ruleId": RELATIVE, "action": "BUY", "decisionEffect": "support",
                                             "exclusionReasons": ["no-eligible-linked-hypothesis"]}])
        event.update(changeKind="counter-added", sourceRuleIds=[RATE],
                     evidenceChanges=[{"kind": "counter-added", "evidence": [
                         {"change": "added", "evidence": {"ruleId": RELATIVE}}]}],
                     ruleComparisons=[{"ruleId": RELATIVE, "comparison": "verified"}],
                     decisionImpact={"status": "unchanged"})
        for rule in current["rules"]:
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rule["id"],
                        "claimContractId": "claim:" + rule["id"], "ruleFingerprint": "v1"})
        rule = next(r for r in current["rules"] if r["id"] == RELATIVE)
        current["hypotheses"] = [{"id": "hypothesis:relative", "claimContract": deepcopy(rule["claimContract"]),
                                  "qualification": {"status": "quarantined", "decisiveOutcomeCount": 5,
                                                    "directionalHitRate": 0, "policy": {"activeFloor": 12,
                                                                                      "activeMinHitRate": .6}}}]
        frozen = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        rows = next(rows for key, _, rows in summary["sections"] if key == "decision-basis")
        self.assertIn("성과 재검증 중이며 매매 후보에서 제외됐습니다", rows[0])
        self.assertIn("성과 판정 사례 5건 / 최소 12건 필요", rows[0])
        self.assertIn("과거 방향 적중률 0% / 기준 60% 미달", rows[0])
        self.assertNotIn("확인하세요", summary["checkTitle"])
        self.assertEqual(packet, frozen)
        current["hypotheses"][0]["claimContract"]["ruleFingerprint"] = "different"
        self.assertNotIn("성과 재검증 중이며 매매 후보에서 제외됐습니다", str(compact_rulebox_summary(packet)["sections"]))
        current["hypotheses"][0]["claimContract"] = deepcopy(rule["claimContract"])
        brief["unavailableCandidates"][0]["exclusionReasons"] = ["outside-allowed-actions"]
        self.assertNotIn("성과 재검증 중이며 매매 후보에서 제외됐습니다", str(compact_rulebox_summary(packet)["sections"]))
        # A research-only candidate can have a known, insufficient record.
        # Its exact performance remains important even without a review candidate.
        brief["unavailableCandidates"][0]["hypotheses"] = [{"qualification": "observed", "executionEligible": False}]
        current["hypotheses"][0]["qualification"].update(status="observed", decisiveOutcomeCount=4)
        summary = compact_rulebox_summary(packet)
        rows = next(rows for key, _, rows in summary["sections"] if key == "decision-basis")
        self.assertIn("성과 판정 사례 4건 / 최소 12건 필요", str(rows))
        self.assertIn("과거 방향 적중률 0% / 기준 60% 미달", str(rows))
        # A linked shadow hypothesis is not necessarily proof of this exact rule's performance.
        brief["unavailableCandidates"][0]["hypotheses"] = [{"qualification": "shadow", "executionEligible": False}]
        current["hypotheses"][0]["claimContract"]["ruleFingerprint"] = "different"
        rows = next(rows for key, _, rows in compact_rulebox_summary(packet)["sections"] if key == "decision-basis")
        self.assertIn("개별 성과 검증 기록은 확인되지 않았습니다", rows[0])
        self.assertNotIn("성과 판정 사례 4건", str(rows))

    def test_removed_counter_explains_continuing_unqualified_candidate_basis(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", action="NO_ACTION",
                     candidateActions=[], finalActionSelected=False,
                     dispositionCode="HYPOTHESIS_QUALIFICATION_PENDING",
                     executionDisposition="hypothesis-qualification-required",
                     checks=[{"ruleId": RELATIVE, "decisionEffect": "defer"}])
        event.update(changeKind="counter-removed", sourceRuleIds=[RELATIVE],
                     evidenceChanges=[{"kind": "counter-removed", "evidence": [
                         {"change": "removed", "evidence": {"ruleId": RATE}}]}],
                     ruleComparisons=[{"ruleId": RATE, "comparison": "verified"}])
        for rule in current["rules"]:
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rule["id"],
                        "claimContractId": "claim:" + rule["id"], "ruleFingerprint": "v1"})
        rule = next(r for r in current["rules"] if r["id"] == RELATIVE)
        current["hypotheses"] = [{"id": "hypothesis:relative", "claimContract": deepcopy(rule["claimContract"]),
                                  "qualification": {"status": "shadow", "decisiveOutcomeCount": 0,
                                                    "directionalHitRate": 0, "policy": {"activeFloor": 12}}}]
        candidate = {"action": "HOLD", "executionEligible": False, "supportingRuleIds": [RELATIVE],
                     "hypothesisIds": ["hypothesis:relative"]}
        brief["judgment"]["candidateGroups"] = [candidate]
        frozen = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        rows = next(rows for key, _, rows in summary["sections"] if key == "decision-basis")
        self.assertIn("보유 유지 검토 근거의 성과 판정 사례 0건 / 최소 12건 필요", str(rows))
        self.assertNotIn("과거 방향 적중률 0%", str(rows))
        self.assertEqual("현재도 적용 중", next(g["state"] for g in summary["ruleChecks"] if g["ruleId"] == RELATIVE))
        self.assertEqual(packet, frozen)
        for modification in ({"hypothesisIds": ["unrelated"]}, {"executionEligible": True}, {"supportingRuleIds": [RATE]}):
            with self.subTest(modification=modification):
                brief["judgment"]["candidateGroups"] = [{**candidate, **modification}]
                self.assertNotIn("성과 판정 사례 0건", str(compact_rulebox_summary(packet)["sections"]))
        brief["judgment"]["candidateGroups"] = [candidate]
        current["hypotheses"][0]["claimContract"]["ruleFingerprint"] = "different"
        self.assertNotIn("성과 판정 사례 0건", str(compact_rulebox_summary(packet)["sections"]))

    def test_investment_perspective_preserves_decision_and_reads_continuing_relative_support(self):
        from digital_twin.modules.notifications.domain.investment_notice_perspective import investment_perspective
        from digital_twin.modules.notifications.domain.investment_notice_signal import relation_signal_presentation

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", action="NO_ACTION",
                     candidateActions=[], finalActionSelected=False,
                     checks=[{"ruleId": RELATIVE, "ruleKind": "predictive-hypothesis", "evidenceRole": "support",
                              "relationType": "HAS_INFERRED_SUPPORT", "decisionEffect": "defer"}])
        for rule in current["rules"]:
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rule["id"]})
        event.update(eligible=True, changeKind="counter-removed", sourceRuleIds=[RELATIVE],
                     evidenceChanges=[{"kind": "counter-removed", "evidence": [
                         {"change": "removed", "evidence": {"ruleId": RATE}}]}],
                     ruleComparisons=[{"ruleId": RATE, "comparison": "verified"}])
        group = next(g for g in brief["judgment"]["evidenceComposition"]["evidenceGroups"] if g["ruleId"] == RELATIVE)

        def measurement(at, stock, proxy, aligned=True):
            return measurement_packet(RELATIVE, "NVDA", "model", "feature", at, [{
                "conditionId": "relative", "evidenceId": "stock:NVDA#relative", "field": "relativeReturnPct",
                "observedValue": stock - proxy, "operator": ">=", "expectedValue": 2,
                "context": {"comparisonWindow": "session-change", "proxySymbol": "BTC", "stockChangeRate": stock,
                            "proxyChangeRate": proxy, "timestampsAligned": aligned}, "provenance": {"sourceAsOf": at}}])

        group["sourceMeasurements"] = measurement(AT, -.68, -3.02)
        previous = deepcopy(current)
        earlier = "2026-08-09T07:00:00Z"
        next(g for g in previous["decisionBrief"]["judgment"]["evidenceComposition"]["evidenceGroups"]
             if g["ruleId"] == RELATIVE)["sourceMeasurements"] = measurement(earlier, .2, -2.63)
        packet.update(previous=previous, baselineAvailable=True)
        summary = {"lead": "매매 판단 보류", "ruleChecks": [
            {"ruleId": RATE, "trigger": True, "state": "반대 근거 제외"},
            {"ruleId": RELATIVE, "trigger": False, "state": "현재도 적용 중"}],
            "visibleRuleIds": [RATE, RELATIVE], "sections": [
                ("notification-purpose", "알림 이유", ["반대 근거 제외"]),
                ("rule-check-1", "제외된 위험", ["제외 비교 수치 미확인"]),
                ("rule-check-2", "상대 강세", ["2.34%p / 기준 2%p 이상"]),
                ("decision-basis", "현재 판단", ["성과 판정 0건"]),
                ("next-check-contract", "다음 확인", ["비교 자산 대비 차이 확인"])]}
        frozen = deepcopy(packet)
        projected = investment_perspective(summary, packet)
        self.assertIn("BTC보다 2.34%p 덜 하락", projected["lead"])
        self.assertIn("종목 자체도 0.68% 하락", projected["lead"])
        self.assertIn("2.83%p에서 2.34%p로 줄었습니다", projected["lead"])
        self.assertEqual("decision-basis", projected["sections"][1][0])
        self.assertEqual(["매매 판단 보류", "성과 판정 0건"], projected["sections"][1][2])
        self.assertIn("긍정 근거", next(s[1] for s in projected["sections"] if s[0] == "rule-check-2"))
        self.assertEqual("제외된 위험", next(s[1] for s in projected["sections"] if s[0] == "rule-check-1"))
        self.assertEqual("neutral", relation_signal_presentation(packet, "account-1", "NVDA")[0])
        self.assertEqual(frozen, packet)
        from digital_twin.modules.notifications.domain.investment_notice_change import GENERIC_EVIDENCE_LEAD, NO_ACTION_SUFFIX
        unchanged = {**summary, "lead": GENERIC_EVIDENCE_LEAD + NO_ACTION_SUFFIX,
                     "decisionChange": {"currentCandidates": [], "previousCandidates": [],
                                        "finalAction": "NO_ACTION", "previousAction": "NO_ACTION"}}
        compact = investment_perspective(unchanged, packet)
        self.assertEqual(["성과 판정 0건"], next(s[2] for s in compact["sections"] if s[0] == "decision-basis"))
        self.assertIn("2.83%p에서 2.34%p로 줄었습니다", compact["lead"])
        previous["worldId"] = "other"
        self.assertNotIn("2.83%p", investment_perspective(summary, packet)["lead"])
        group["sourceMeasurements"] = measurement(AT, -.68, -3.02, aligned=False)
        self.assertIs(summary, investment_perspective(summary, packet))
        group["sourceMeasurements"] = measurement(AT, -.68, -3.02)
        brief["checks"][0]["ruleKind"] = "policy-constraint"
        self.assertIs(summary, investment_perspective(summary, packet))

        # A continuing, proven opposing rule belongs in the overview, not in
        # the alert's direction header, which is still about the new change.
        brief["checks"][0]["ruleKind"] = "predictive-hypothesis"
        brief["unavailableCandidates"] = [{"ruleId": RATE, "ruleKind": "predictive-hypothesis",
                                           "action": "TRIM", "decisionEffect": "constrain", "evidenceRole": "risk"}]
        risk_group = next(g for g in brief["judgment"]["evidenceComposition"]["evidenceGroups"] if g["ruleId"] == RATE)
        risk_group["sourceMeasurements"] = measurement_packet(RATE, "NVDA", "model", "feature", AT, [{
            "conditionId": "flow", "evidenceId": "stock:NVDA#flow", "field": "smartMoneyNetVolume",
            "observedValue": -1000, "operator": "<", "expectedValue": 0, "provenance": {"sourceAsOf": AT}}])
        current["marketSignalCoverage"] = {"investor": {"isEstimate": True, "sourceAsOf": AT}}
        summary["ruleChecks"][0].update(trigger=False, state="현재도 적용 중")
        event.update(changeKind="counter-added", sourceRuleIds=[RATE], evidenceChanges=[{
            "kind": "counter-added", "evidence": [{"change": "added", "evidence": {"ruleId": RELATIVE}}]}])
        summary["ruleChecks"][1].update(trigger=True, state="반대 근거 추가")
        combined = investment_perspective(summary, packet)
        self.assertIn("긍정 근거", combined["lead"])
        self.assertIn("외국인·기관 합산 순매도 1,000주 (장중 추정)", combined["lead"])
        self.assertIn("주의 근거", combined["lead"])
        self.assertEqual("buy-favorable", relation_signal_presentation(packet, "account-1", "NVDA")[0])

    def test_unheld_recovery_observation_shows_performance_without_promoting_hold(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        from digital_twin.modules.notifications.domain.investment_notice_perspective import investment_perspective
        from digital_twin.modules.notifications.domain.investment_notice_signal import relation_signal_presentation

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        rid = "graph.price.reclaim.thesis_support.v1"
        current.update(source="watchlist", observedAt=AT)
        next(f for f in current["facts"] if f["id"] == "quantity")["value"] = 0
        rule = next(r for r in current["rules"] if r["id"] == RELATIVE)
        rule.update(id=rid, matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rid,
                                                       "claimContractId": "claim:reclaim", "ruleFingerprint": "v1"})
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", action="NO_ACTION",
                     candidateActions=["HOLD"], finalActionSelected=False, qualificationPending=True,
                     dispositionCode="HYPOTHESIS_QUALIFICATION_PENDING", executionDisposition="hypothesis-qualification-required",
                     candidates=[{"ruleId": rid, "action": "HOLD", "decisionEffect": "support", "evidenceRole": "support",
                                  "ruleKind": "predictive-hypothesis", "relationType": "HAS_INFERRED_SUPPORT"}])
        hypothesis = {"id": "hypothesis:reclaim", "claimContract": deepcopy(rule["claimContract"]),
                      "qualification": {"status": "observed", "decisiveOutcomeCount": 10, "directionalHitRate": .3,
                                        "policy": {"activeFloor": 12, "activeMinHitRate": .6}}}
        current["hypotheses"] = [hypothesis]
        brief["judgment"]["candidateGroups"] = [{"action": "HOLD", "executionEligible": False,
                                                "supportingRuleIds": [rid], "hypothesisIds": [hypothesis["id"]]}]
        group = next(g for g in brief["judgment"]["evidenceComposition"]["evidenceGroups"] if g["ruleId"] == RELATIVE)
        group.update(ruleId=rid, sourceMeasurements=measurement_packet(rid, "NVDA", "model", "feature", AT, [{
            "conditionId": "reclaim", "evidenceId": "stock:NVDA#ma5", "field": "ma5Distance",
            "observedValue": 2.44, "operator": ">=", "expectedValue": 0, "provenance": {"sourceAsOf": AT}}]))
        event.update(eligible=True, changeKind="reactivated", sourceRuleIds=[rid], previousState="invalidated",
                     currentState="observed", ruleComparisons=[{"ruleId": rid, "comparison": "verified"}])
        frozen = deepcopy(packet)
        summary = investment_perspective(compact_rulebox_summary(packet), packet)
        self.assertIn("현재 가격 회복을 살펴볼 근거", summary["lead"])
        self.assertIn("2.44% 위", summary["lead"])
        rows = next(rows for key, _, rows in summary["sections"] if key == "decision-basis")
        self.assertIn("관심종목 관찰 근거이며 신규 매수 후보는 아닙니다", str(rows))
        self.assertIn("성과 판정 사례 10건 / 최소 12건 필요", str(rows))
        self.assertIn("과거 방향 적중률 30% / 기준 60% 미달", str(rows))
        self.assertEqual(("neutral", "매매 검토 후보: 없음 · 최종 판단: 매수·매도 결정 없음"),
                         relation_signal_presentation(packet, "account-1", "NVDA"))
        self.assertEqual(frozen, packet)
        hypothesis["claimContract"]["ruleFingerprint"] = "other-version"
        self.assertNotIn("성과 판정 사례 10건", str(compact_rulebox_summary(packet)["sections"]))
        next(f for f in current["facts"] if f["id"] == "quantity")["value"] = 1
        self.assertNotIn("관심종목 관찰 근거이며 신규 매수 후보는 아닙니다", str(compact_rulebox_summary(packet)["sections"]))

    def test_relative_counter_reason_shows_scoped_comparison_without_changing_rule_roles(self):
        from digital_twin.modules.notifications.domain.rule_notice_checks import grouped_rule_notice

        packet = observation_packet()
        current = packet["current"]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects")
        for rule in current["rules"]:
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rule["id"],
                        "expectedDirection": "risk" if rule["id"] == RATE else "support"})
        event = packet["customerEvents"][0]
        event.update(changeKind="counter-added", sourceRuleIds=[RELATIVE], evidenceChanges=[
            {"kind": "counter-added", "evidence": [{"change": "added", "evidence": {"ruleId": RATE}}]},
        ], ruleComparisons=[{"ruleId": RATE, "comparison": "verified"}], decisionImpact={"status": "unchanged"})
        groups = brief["judgment"]["evidenceComposition"]["evidenceGroups"]
        group = next(g for g in groups if g["ruleId"] == RATE)
        row = {"conditionId": "relative-weakness", "evidenceId": "stock:NVDA#relative", "field": "relativeReturnPct",
               "operator": "<=", "expectedValue": -2, "observedValue": -2.14, "provenance": {"sourceAsOf": AT},
               "context": {"comparisonWindow": "session-change", "proxySymbol": "LQD", "stockChangeRate": -2.4, "proxyChangeRate": -.26}}
        group["sourceMeasurements"] = measurement_packet(RATE, "NVDA", "model", "feature", AT, [row])
        options = {"lead": "매수나 매도를 결정하지 않았습니다."}
        before = deepcopy(packet)
        result = grouped_rule_notice({"sections": []}, packet, brief["judgment"], "USD", **options)
        reason = result["ruleDecisionStory"]["reason"]
        self.assertEqual("LQD보다 2.14%p 더 하락 · 기준 충족", result["observedChangeTitle"])
        self.assertIn("LQD보다 2.14%p 더 하락했습니다. 기준을 충족해 새 주의 근거가 됐습니다.", reason)
        self.assertIn("기준 -2%p 이하 · 충족", result["ruleChecks"][0]["values"][0])
        self.assertNotIn("IEF보다", reason)
        self.assertNotIn("reference-comparison", {key for key, _, _ in result["sections"]})
        context, = [row for key, title, rows in result["sections"] if key.startswith("rule-check-") and "현재도 적용 중" in title
                    for row in rows if "IEF보다" in row]
        self.assertIn("IEF보다 수익률이 3%p 높았습니다.", context)
        self.assertIn("새로 정한 매매 대응은 없습니다.", reason)
        self.assertEqual([RATE], [g["ruleId"] for g in result["ruleChecks"] if g["trigger"]])
        self.assertEqual(options["lead"], result["lead"])
        self.assertEqual(before, packet)
        # A relative resilience signal can counter a risk, not only the reverse.
        cause = next(r for r in current["rules"] if r["id"] == RATE)
        owner = next(r for r in current["rules"] if r["id"] == RELATIVE)
        cause["claimContract"]["expectedDirection"] = "support"
        owner["claimContract"]["expectedDirection"] = "risk"
        positive = {**row, "operator": ">=", "expectedValue": 2, "observedValue": 2.14,
                    "context": {**row["context"], "stockChangeRate": -.26, "proxyChangeRate": -2.4}}
        group["sourceMeasurements"] = measurement_packet(RATE, "NVDA", "model", "feature", AT, [positive])
        result = grouped_rule_notice({"sections": []}, packet, brief["judgment"], "USD", **options)
        self.assertIn("LQD보다 2.14%p 덜 하락했습니다. 기준을 충족해 기존 하락 위험 판단의 반대 근거가 됐습니다.",
                      result["ruleDecisionStory"]["reason"])
        self.assertNotIn("새 주의 근거", result["ruleDecisionStory"]["reason"])
        cause["claimContract"].pop("expectedDirection")
        result = grouped_rule_notice({"sections": []}, packet, brief["judgment"], "USD", **options)
        self.assertIn("기존 판단과 비교할 근거가 추가됐습니다", result["ruleDecisionStory"]["reason"])
        cause["claimContract"]["expectedDirection"] = "risk"
        owner["claimContract"]["expectedDirection"] = "support"
        group["sourceMeasurements"] = measurement_packet(RATE, "NVDA", "model", "feature", AT, [row])
        next(r for r in current["rules"] if r["id"] == RELATIVE)["evidenceUsableForJudgement"] = False
        result = grouped_rule_notice({"sections": []}, packet, brief["judgment"], "USD", **options)
        self.assertIn("LQD보다", result["ruleDecisionStory"]["reason"])
        self.assertNotIn("IEF보다", str(result["sections"]))
        event["ruleComparisons"][0]["comparison"] = "unverified"
        result = grouped_rule_notice({"sections": []}, packet, brief["judgment"], "USD", **options)
        self.assertNotIn("LQD보다", result["ruleDecisionStory"]["reason"])
        self.assertNotIn("IEF보다", result["ruleDecisionStory"]["reason"])

    def test_risk_counter_and_readable_rule_comparisons_keep_their_own_roles(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        from digital_twin.modules.notifications.domain.investment_notice_signal import relation_signal_presentation
        from digital_twin.modules.notifications.application.notification.final_rule_evidence import ensure_final_rule_evidence

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        brief = current["decisionBrief"]
        brief.update(IDENTITY, authority="typedb-materialized-decision-effects", action="NO_ACTION",
                     candidateActions=[], finalActionSelected=False, checks=[], candidates=[])
        for rule in current["rules"]:
            rule.update(matched=True, claimContract={"claimType": "market-hypothesis", "ruleId": rule["id"],
                "expectedDirection": "support" if rule["id"] == RELATIVE else "risk"})
        event.update(eligible=True, changeKind="counter-added", sourceRuleIds=[RATE, RELATIVE],
                     evidenceChanges=[{"kind": "counter-added", "evidence": [
                         {"change": "added", "evidence": {"ruleId": RELATIVE}}]}],
                     ruleComparisons=[{"ruleId": RELATIVE, "comparison": "verified"}])
        direction, _ = relation_signal_presentation(packet, IDENTITY["accountId"], "NVDA")
        self.assertEqual("risk-counter", direction)
        summary = compact_rulebox_summary(packet)
        sections = [{"key": key, "title": title, "rows": rows} for key, title, rows in summary["sections"]]
        body = "\n\n".join("\n".join([section["title"], *["• " + row for row in section["rows"]]])
                           for section in sections)
        context = {"relationChangeEvidence": packet, "symbol": "NVDA", "ruleboxNotificationSummary": summary,
                   "customerInvestmentDocument": {"sections": sections}}
        final = ensure_final_rule_evidence(body, context, IDENTITY["accountId"])
        self.assertEqual(body, final)
        self.assertEqual(0, context["finalRuleEvidenceQuality"]["supplemented"])
        own = next(s for s in sections if s["key"] == "rule-check-" + str(summary["visibleRuleIds"].index(RELATIVE) + 1))
        incomplete = body.replace("• " + own["rows"][0], "• 자료 누락", 1)
        self.assertIn("규칙별 판단 근거", ensure_final_rule_evidence(incomplete, context, IDENTITY["accountId"]))
        event["ruleComparisons"][0]["comparison"] = "unverified"
        self.assertEqual("neutral", relation_signal_presentation(packet, IDENTITY["accountId"], "NVDA")[0])

    def test_legacy_crypto_counter_is_rejected_even_when_owner_is_another_rule(self):
        from digital_twin.modules.notifications.domain.rule_dispatch_validity import rule_dispatch_validity, timestamp

        packet = observation_packet()
        current, event = packet["current"], packet["customerEvents"][0]
        cause = next(rule for rule in current["rules"] if rule["id"] == RELATIVE)
        cause.update(matched=True, conditions=[{"conditionId": "relative",
            "sourceMeasurements": {"measurements": [
                {"targetKind": "relative-performance-observation", "context": {"proxySymbol": "BTC",
                    "comparisonWindow": "session-change"}}]}}])
        event.update(eligible=True, changeKind="counter-added", sourceRuleIds=[RATE],
                     evidenceChanges=[{"kind": "counter-added", "evidence": [
                         {"change": "added", "evidence": {"ruleId": RELATIVE}}]}])
        result = rule_dispatch_validity(packet, now=timestamp(AT))
        self.assertFalse(result["allowed"])
        self.assertIn("rule_dispatch_return_window_mismatch", {row.get("reasonCode") for row in result["checks"]})
        cause["conditions"][0]["sourceMeasurements"]["measurements"][0]["context"]["proxySymbol"] = "IEF"
        result = rule_dispatch_validity(packet, now=timestamp(AT))
        self.assertNotIn("rule_dispatch_return_window_mismatch", {row.get("reasonCode") for row in result["checks"]})

    def test_counter_evidence_leads_with_account_limits_and_groups_shared_measurements(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        packet = observation_packet()
        current = packet["current"]
        judgment = current["decisionBrief"]["judgment"]
        policy = {**judgment["managementDecision"]["responses"][0], "code": "RESTORE_POSITION_LIMIT",
                  "authority": "account-policy", "observedValue": 100, "targetValue": 45,
                  "objective": {"field": "positionAccountWeight", "operator": "<="}}
        policy_rule = {**current["rules"][0], "id": policy["ruleId"], "matched": True}
        current["rules"].append(policy_rule)
        judgment["responsePlan"] = {
            **IDENTITY, "authority": "typedb-materialized-synthesis", "version": "native-response-plan-v2",
            "policyResponses": [policy], "activeRestrictions": [{"action": "ADD", "ruleId": policy["ruleId"]}],
        }
        groups = judgment["evidenceComposition"]["evidenceGroups"]
        shared = next(g["sourceMeasurements"] for g in groups if g["ruleId"] == RELATIVE)
        row = deepcopy(next(row for row in shared["measurements"] if row["field"] == "relativeReturnPct"))
        row["expectedValue"] = 1
        next(g for g in groups if g["ruleId"] == RATE)["sourceMeasurements"] = measurement_packet(
            RATE, "NVDA", shared["modelReleaseId"], shared["sourceFeatureSnapshotId"], AT, [row])
        event = packet["customerEvents"][0]
        event.update(changeKind="counter-added", decisionImpact={"status": "unchanged"})
        event["ruleComparisons"].append({"ruleId": RATE})
        event["deliveryValue"].update(deliveredPredecessor=True, reasonCode="delivered-premise-correction",
                                      observationOnly=False)

        original = deepcopy(packet)
        summary = compact_rulebox_summary(packet)
        sections = {key: rows for key, _, rows in summary["sections"]}
        self.assertIn("계좌에 설정한 비중 기준상 추가매수는 검토하지 않습니다.", summary["lead"])
        self.assertIn("계좌 비중은 100%입니다. 설정한 관리 목표는 45% 이하입니다.", summary["lead"])
        self.assertEqual(["매도 시점과 수량은 아직 정해지지 않았습니다."], sections["decision-basis"])
        lines = [line for line in sections["decision-impact"] if "%p 높았습니다" in line]
        self.assertEqual(1, len(lines))
        self.assertIn("+1%p 이상", lines[0])
        self.assertIn("+2%p 이상", lines[0])
        self.assertEqual({RATE, RELATIVE}, {r["ruleId"] for r in summary["focusContract"]["changedRules"]})
        self.assertEqual(original, packet)

        policy_rule["evidenceUsableForJudgement"] = False
        self.assertNotIn("45%", compact_rulebox_summary(packet)["lead"])
        judgment["responsePlan"]["worldId"] = "another-world"
        self.assertNotIn("규칙에 사용된 수치", [title for _, title, _ in compact_rulebox_summary(packet)["sections"]])
        judgment["responsePlan"]["worldId"] = IDENTITY["worldId"]
        event["decisionImpact"] = {"status": "changed", "previous": {"candidateActions": ["TRIM"]},
                                   "current": {"candidateActions": []}}
        self.assertIn("일부 축소 후보가 이번 검토 대상에서 빠졌습니다.", str(compact_rulebox_summary(packet)["sections"]))

    def test_observation_digest_cannot_hide_action_changes_or_upgrade_incomplete_proof(self):
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        original = observation_packet()
        for change in ("scope", "composition-scope", "proof", "stale", "missing-rule", "measurement", "unknown-state",
                       "quarantined", "action", "candidate-removed", "policy", "outcome", "removed", "mixed", "uncovered-rule"):
            packet = deepcopy(original)
            current, event = packet["current"], packet["customerEvents"][0]
            judgment = current["decisionBrief"]["judgment"]
            rule = next(r for r in current["rules"] if r["id"] == RELATIVE)
            if change == "scope": judgment["accountId"] = "other"
            elif change == "composition-scope": judgment["evidenceComposition"]["symbol"] = "OTHER"
            elif change == "proof": rule["compiledProof"] = False
            elif change == "stale": rule["evidenceUsableForJudgement"] = False
            elif change == "missing-rule": current["rules"].remove(rule)
            elif change == "measurement":
                for g in judgment["evidenceComposition"]["evidenceGroups"]:
                    if g["ruleId"] == RELATIVE: g["sourceMeasurements"]["measurementFingerprint"] = "corrupt"
            elif change in {"unknown-state", "quarantined"}: event["hypothesis"]["qualification"]["status"] = change
            elif change == "action": event["deliveryValue"]["addedEligibleActions"] = ["TRIM"]
            elif change == "candidate-removed":
                event["decisionImpact"] = {"status": "changed", "previous": {"candidateActions": ["BUY"]},
                                           "current": {"candidateActions": []}}
            elif change == "policy": packet["policyLifecycle"]["decisionImpact"]["changedResponses"] = [{"label": "추가매수 제한"}]
            elif change == "outcome":
                event.update(changeKind="outcome-confirmed", outcome={"payload": {"horizonMinutes": 60}})
            elif change == "removed": event["changeKind"] = "support-removed"
            elif change == "mixed": packet["customerEvents"].append({"purpose": "management-policy", "sourceRuleIds": ["rule:policy"]})
            elif change == "uncovered-rule": event["ruleComparisons"].append({"ruleId": "rule:unrecorded"})
            with self.subTest(change=change):
                self.assertNotIn("observationDigestVersion", compact_rulebox_summary(packet))
