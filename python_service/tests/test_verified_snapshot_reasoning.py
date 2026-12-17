import copy
from copy import deepcopy
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from digital_twin.modules.market_data.application.kis_realtime_service import KISRealtimeWebSocketRunner
from digital_twin.modules.reasoning.application.ontology_reasoning_service import OntologyReasoningRunner, reasoning_request_provenance
from digital_twin.modules.reasoning.domain.event_types import MAX_REASONING_SOURCE_FACTS_PER_EVENT
from digital_twin.modules.reasoning.domain.events import ontology_reasoning_requested_event
from digital_twin.shared_kernel.events import DomainEvent
from digital_twin.modules.market_data.domain.event_types import MARKET_DATA_COLLECTED
from digital_twin.modules.news_intelligence.domain.integration_events import research_evidence_collected_event
from digital_twin.modules.news_intelligence.domain.financial_reporting import (
    FINANCIAL_REPORTING_VERSION,
    bind_financial_report_contract,
)
from digital_twin.modules.market_data.domain.crypto_market_signals import (
    CRYPTO_TRANSITION_BASELINE_METADATA_KEY,
    crypto_transition_baseline,
)
from digital_twin.modules.reasoning.domain.investment_alert_coverage import reasoning_delivery_trigger
from digital_twin.modules.reasoning.domain.ontology_reasoning_queue import (
    OBSERVATION_FOLLOWUP_PRIORITY_HINT,
    REALTIME_LATEST_STATE_SLOT,
    durable_mailbox_entries,
)
from digital_twin.modules.reasoning.domain.ontology_inference_materializer import grounded_inference_context
from digital_twin.modules.model_registry.domain.ontology_rulebox_contracts import (
    GraphInferenceRule,
    GraphRuleCondition,
    GraphRuleDerivation,
)
from digital_twin.modules.portfolio.domain.portfolio import AccountSnapshot, PortfolioSummary, Position
from digital_twin.modules.reasoning.domain.portfolio_ontology_builder import build_portfolio_ontology
from digital_twin.modules.reasoning.domain.reasoning_source_facts import (
    ReasoningSourceFact,
    compact_reasoning_source_fact_payload,
)
from digital_twin.modules.reasoning.domain.verified_snapshot_reasoning import (
    VERIFIED_MONITOR_SNAPSHOT_TRIGGER,
    verified_monitor_snapshot_reasoning_event,
)
from digital_twin.infrastructure.event_bus import EventBus


def snapshot(
    *,
    aapl_price=100.0,
    msft_price=200.0,
    external_signals=None,
    generated_at="2026-07-29T00:03:00Z",
):
    return AccountSnapshot(
        account_id="acct",
        account_label="Test",
        provider="toss",
        mode="live",
        status="ok",
        generated_at=generated_at,
        portfolio=PortfolioSummary(1000.0, 700.0, 300.0, [], [], 70.0),
        positions=[
            Position(
                symbol="AAPL",
                name="Apple",
                market="US",
                currency="USD",
                quantity=1.0,
                sellable_quantity=1.0,
                average_price=90.0,
                current_price=aapl_price,
                ma20=95.0,
                source="holding",
            ),
            Position(
                symbol="MSFT",
                name="Microsoft",
                market="US",
                currency="USD",
                quantity=1.0,
                sellable_quantity=1.0,
                average_price=190.0,
                current_price=msft_price,
                ma20=195.0,
                source="holding",
            ),
        ],
        external_signals=dict(external_signals or {}),
    )


class VerifiedSnapshotReasoningTests(unittest.TestCase):
    @staticmethod
    def company_overview(*, pe=20.0, pbr=4.0, eps=5.0, book_value=25.0):
        return {
            "provider": "Alpha Vantage",
            "name": "Apple",
            "fetchedAt": "2026-07-29T00:00:00Z",
            "peRatio": pe,
            "pbr": pbr,
            "trailingEPS": eps,
            "bookValue": book_value,
        }

    def test_first_snapshot_creates_a_replayable_latest_state_request(self):
        current = snapshot()

        event = verified_monitor_snapshot_reasoning_event(current)

        self.assertEqual(VERIFIED_MONITOR_SNAPSHOT_TRIGGER, event.payload["trigger"])
        self.assertEqual(current.generated_at, event.payload["sourceObservedAt"])
        self.assertEqual(current.generated_at, event.payload["verifiedSourceSnapshot"]["generatedAt"])
        self.assertEqual(["AAPL", "MSFT"], event.payload["symbols"])
        self.assertIn("MarketQuote", event.payload["factTypes"])
        self.assertTrue(event.payload["factRevisionsBySymbol"]["AAPL"])
        self._assert_monitor_source_fact_lineage(current, event)
        self._assert_source_fact_payload_is_bounded()
        self._assert_ungrounded_required_condition_is_never_judgement_evidence()
        self._assert_news_request_derives_bounded_document_fact()
        self._assert_reasoning_request_does_not_truncate_twenty_facts()

    def _assert_monitor_source_fact_lineage(self, current, event):
        market = next(
            item for item in event.payload["sourceFacts"]
            if item["factType"] == "MarketQuote"
            and item["subjectIds"] == ["AAPL"]
        )
        restored = ReasoningSourceFact.from_request_payload(market)
        self.assertEqual(100.0, restored.payload["position"]["current_price"])
        self.assertEqual(
            event.payload["verifiedSourceSnapshot"]["snapshotId"],
            restored.payload["snapshotId"],
        )
        self.assertEqual(
            {
                "MarketQuote", "TechnicalIndicator", "ExecutionFlow",
                "OrderBook", "PortfolioSnapshot", "DataQuality",
            },
            {
                item["factType"]
                for item in event.payload["sourceFacts"]
                if item["subjectIds"] == ["AAPL"]
            },
        )
        self.assertTrue(
            event.payload["verifiedSourceSnapshot"]["sourceFactCoverageComplete"]
        )

        graph = build_portfolio_ontology(
            current.positions,
            current.portfolio,
            runtime_context={
                "reasoningSourceFacts": event.payload["sourceFacts"],
                "asOf": current.generated_at,
            },
            include_tbox=False,
            include_presentation=False,
        )
        stock = next(item for item in graph.entities if item.entity_id == "stock:AAPL")
        rule = GraphInferenceRule(
            rule_id="test.price.threshold",
            label="price threshold",
            version="v1",
            source_kind="stock",
            conditions=[GraphRuleCondition(
                condition_id="price",
                kind="subject_property",
                description="price is at least 99",
                field="currentPrice",
                operator=">=",
                value=99,
            )],
            derivations=[],
            action_group="observe",
            action_level="observe",
            prompt_hint="",
        )
        grounded = grounded_inference_context(
            graph,
            rule,
            stock,
            {"matchedConditions": [{
                "conditionId": "price",
                "kind": "subject_property",
            }]},
        )
        self.assertIn(
            market["factId"],
            grounded["matchedConditions"][0]["evidenceIds"],
        )

    def _assert_source_fact_payload_is_bounded(self):
        compact = compact_reasoning_source_fact_payload({
            "title": "  Material   update ",
            "summary": "verified summary",
            "body": "full article text",
            "rawHtml": "<html>full document</html>",
            "apiKey": "must-not-leak",
            "headers": {"Authorization": "Bearer secret"},
            "facts": {"revenue": 1200},
        })
        self.assertEqual("Material update", compact["title"])
        self.assertNotIn("body", compact)
        self.assertNotIn("rawHtml", compact)
        self.assertNotIn("apiKey", compact)
        self.assertEqual({}, compact.get("headers", {}))

    def _assert_ungrounded_required_condition_is_never_judgement_evidence(self):
        current = snapshot()
        graph = build_portfolio_ontology(
            current.positions,
            current.portfolio,
            include_tbox=False,
            include_presentation=False,
        )
        stock = next(item for item in graph.entities if item.entity_id == "stock:AAPL")
        rule = GraphInferenceRule(
            rule_id="test.required-proof-completeness",
            label="required proof completeness",
            version="v1",
            source_kind="stock",
            conditions=[
                GraphRuleCondition(
                    condition_id="price",
                    kind="subject_property",
                    description="price exists",
                    field="currentPrice",
                    operator=">",
                    value=0,
                ),
                GraphRuleCondition(
                    condition_id="required-relation",
                    kind="relation",
                    description="required relation exists",
                    relation_type="HAS_UNAVAILABLE_TEST_EVIDENCE",
                    target_kind="test-evidence",
                ),
            ],
            derivations=[],
            action_group="observe",
            action_level="observe",
            prompt_hint="",
        )

        grounded = grounded_inference_context(
            graph,
            rule,
            stock,
            {
                "matchedConditions": [
                    {"conditionId": "price", "kind": "subject_property"},
                    {
                        "conditionId": "required-relation",
                        "kind": "relation",
                        "role": "required",
                        "matched": False,
                    },
                ],
            },
        )

        self.assertFalse(grounded["requiredConditionProofComplete"])
        self.assertEqual(
            ["required-relation"],
            grounded["ungroundedRequiredConditionIds"],
        )
        self.assertFalse(grounded["evidenceUsableForJudgement"])
        self.assertIn("판단 근거에서 제외", grounded["freshnessGateReason"])

    def _assert_news_request_derives_bounded_document_fact(self):
        collected = research_evidence_collected_event({
            "savedCount": 1,
            "symbols": ["AAPL"],
            "inferenceChangedSymbols": ["AAPL"],
            "factRevisionsBySymbol": {"AAPL": "evidence-set-r1"},
            "materialChangedItems": [{
                "evidenceId": "research:AAPL:wire:1",
                "symbol": "AAPL",
                "kind": "news",
                "source": "Reuters",
                "title": "Apple updates guidance",
                "summary": "Apple raised its verified revenue guidance.",
                "body": "full article must stay in the canonical store",
                "publishedAt": "2026-09-08T01:00:00Z",
                "payload": {
                    "rawHtml": "<html>not allowed</html>",
                    "evidenceGovernance": {
                        "investmentJudgmentEligible": True,
                    },
                    "promptEvidenceAdmission": {"decisionEligible": True},
                },
            }],
        })
        requested = ontology_reasoning_requested_event(
            collected,
            "research-evidence-update",
            ["AAPL"],
            fact_types=["ResearchEvidence", "NewsEvent"],
            fact_types_by_symbol={"AAPL": ["ResearchEvidence", "NewsEvent"]},
            fact_revisions_by_symbol={"AAPL": "evidence-set-r1"},
        )
        fact = requested.payload["sourceFacts"][0]
        self.assertEqual("NewsArticle", fact["factType"])
        self.assertEqual(
            "Apple raised its verified revenue guidance.",
            fact["payload"]["summary"],
        )
        self.assertNotIn("body", fact["payload"])
        self.assertNotIn("rawHtml", str(fact["payload"]))

    def _assert_reasoning_request_does_not_truncate_twenty_facts(self):
        source_event = DomainEvent(
            name="monitoring.snapshot_collected",
            aggregate_id="acct",
            event_id="event:many-facts",
            occurred_at="2026-09-08T01:00:00Z",
            payload={},
        )
        source_facts = [{
            "version": "reasoning-source-fact-v1",
            "factId": "source-fact:" + str(index),
            "factType": "MarketQuote",
            "aggregateId": "quote:" + str(index),
            "subjectIds": ["SYM" + str(index)],
            "revision": "r1",
            "sourceEventId": source_event.event_id,
            "sourceEventName": source_event.name,
            "observedAt": source_event.occurred_at,
            "ingestedAt": source_event.occurred_at,
            "validFrom": source_event.occurred_at,
            "validTo": "",
            "qualityState": "verified-source-boundary",
            "payload": {"currentPrice": index + 1},
        } for index in range(25)]
        requested = ontology_reasoning_requested_event(
            source_event,
            "many-facts",
            ["SYM" + str(index) for index in range(25)],
            source_facts=source_facts,
        )
        self.assertGreaterEqual(MAX_REASONING_SOURCE_FACTS_PER_EVENT, 25)
        self.assertEqual(25, len(requested.payload["sourceFacts"]))

    def test_one_quote_change_targets_only_that_symbol(self):
        previous = snapshot()
        current = snapshot(aapl_price=101.0)

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertEqual(["AAPL"], event.payload["symbols"])
        self.assertIn("current_price", event.payload["changedFieldsBySymbol"]["AAPL"])
        self.assertNotIn("portfolioContext", event.payload["changedFieldsBySymbol"]["AAPL"])

    def test_subthreshold_quote_refresh_does_not_create_another_typedb_turn(self):
        previous = snapshot()
        current = snapshot(aapl_price=100.2)

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertIsNone(event)

    @staticmethod
    def boundary_snapshot(price, minute, *, watchlist=False):
        state = snapshot(aapl_price=price, generated_at=f"2026-07-29T14:{minute:02d}:00Z")
        position = state.positions[0]
        position.source_as_of = position.source_fetched_at = position.updated_at = state.generated_at
        position.indicator_as_of = position.indicator_fetched_at = state.generated_at
        position.quote_status, position.data_quality = "ok", "actual"
        position.source_timestamp_state, position.freshness_status, position.market_session = "exchange", "fresh", "regular"
        position.ma5, position.ma20, position.ma60 = 90, 100, 110
        position.market_value = price
        position.profit_loss_rate = (price / position.average_price - 1) * 100
        if watchlist:
            position.source = "watchlist"
            state.watchlist.append(state.positions.pop(0))
        return state, position

    @staticmethod
    def boundary_plan(*conditions, scope="holding"):
        from digital_twin.modules.reasoning.domain.rule_boundary_monitoring import rule_boundary_plan
        rule = GraphInferenceRule(
            rule_id="fixture:boundary", label="Boundary", version="v1", source_kind="stock",
            derivations=[GraphRuleDerivation("HAS_INFERRED_RISK", "risk", "fixture", "Fixture", "Risk")],
            action_group="observe", action_level="watch", prompt_hint="",
            conditions=[GraphRuleCondition("source", "subject_property", "source", field="source", value=scope), *conditions],
        )
        return rule_boundary_plan([rule.to_dict()], [], "fixture-release")

    def test_subthreshold_rule_crossing_schedules_only_the_affected_symbol(self):
        plan = self.boundary_plan(GraphRuleCondition(
            "price", "subject_property", "price boundary", field="currentPrice", operator="<", value=100))
        before, _ = self.boundary_snapshot(100.05, 1)
        after, _ = self.boundary_snapshot(99.95, 2)
        event = verified_monitor_snapshot_reasoning_event(after, before.to_monitor_state(), rule_boundaries=plan)
        self.assertEqual(["AAPL"], event.payload["symbols"])
        self.assertEqual(["MarketQuote"], event.payload["factTypesBySymbol"]["AAPL"])
        self.assertEqual(["fixture:boundary"], event.payload["verifiedSourceSnapshot"]["ruleBoundaryCrossings"]["AAPL"])
        self.assertFalse(event.payload.get("observationFollowupSymbols"))
        again, _ = self.boundary_snapshot(99.92, 3)
        self.assertIsNone(verified_monitor_snapshot_reasoning_event(again, after.to_monitor_state(), rule_boundaries=plan))
        from digital_twin.modules.reasoning.domain.independent_reasoning import merge_reasoning_events
        from digital_twin.modules.reasoning.infrastructure.mysql_engine_runtime import MySQLReasoningEngineJobStore
        latest, _ = self.boundary_snapshot(98.95, 4)
        ordinary = verified_monitor_snapshot_reasoning_event(latest, after.to_monitor_state())
        merged = merge_reasoning_events([event, ordinary])
        self.assertEqual(ordinary.payload["verifiedSourceSnapshot"], merged.payload["verifiedSourceSnapshot"])
        self.assertEqual(["AAPL"], merged.payload["pendingRuleBoundarySymbols"])
        self.assertEqual(70, MySQLReasoningEngineJobStore.event_priority(merged))

    def test_wait_range_checks_all_average_bands_and_requires_fresh_sources(self):
        plan = self.boundary_plan(GraphRuleCondition(
            "wait", "relation", "averages", relation_type="HAS_TECHNICAL_INDICATOR", target_kind="key-level",
            target_property_filters={"levelType": ["ma5", "ma20", "ma60"], "minValue": -1, "maxValue": 1.5}),
            scope="watchlist")
        before, old = self.boundary_snapshot(99.04, 1, watchlist=True)
        after, new = self.boundary_snapshot(98.96, 2, watchlist=True)
        def crossing():
            return verified_monitor_snapshot_reasoning_event(after, before.to_monitor_state(), rule_boundaries=plan)
        self.assertEqual(["AAPL"], crossing().payload["symbols"])
        old.ma5 = new.ma5 = 98.5
        self.assertIsNone(crossing(), "still inside the 5-day band")
        old.ma5, new.ma5 = 90, 0
        self.assertIsNone(crossing(), "missing data cannot prove an exit")
        new.ma5, new.source_as_of = 90, old.source_as_of
        self.assertIsNone(crossing(), "an unchanged quote clock cannot prove a price transition")
        new.source_as_of, new.market_session = after.generated_at, "closed"
        event = crossing()
        self.assertNotIn("ruleBoundaryCrossings", event.payload["verifiedSourceSnapshot"] if event else {})

    def test_configured_account_threshold_and_denominator_are_checked(self):
        loss = GraphRuleCondition("loss", "subject_property", "loss", field="profitLossRate", operator="<=",
                                  value={"field": "strategyLossTolerancePct", "default": -999})
        before, old = self.boundary_snapshot(100.05, 1)
        after, new = self.boundary_snapshot(99.95, 2)
        from digital_twin.modules.portfolio.contracts import investment_strategy_profile
        limit = investment_strategy_profile()["lossTolerancePct"]
        old.profit_loss_rate, new.profit_loss_rate = limit + .01, limit - .01
        event = verified_monitor_snapshot_reasoning_event(after, before.to_monitor_state(),
                                                         rule_boundaries=self.boundary_plan(loss))
        self.assertEqual(["AAPL"], event.payload["symbols"])
        weight = GraphRuleCondition("weight", "subject_property", "weight", field="positionAccountWeight", operator=">", value=10)
        new.account_value_krw, old.account_value_krw = 100, 100
        new.source_as_of, new.current_price = old.source_as_of, old.current_price
        before.portfolio.total, after.portfolio.total = 1001, 999
        event = verified_monitor_snapshot_reasoning_event(after, before.to_monitor_state(),
                                                         rule_boundaries=self.boundary_plan(weight))
        self.assertIn("PortfolioSnapshot", event.payload["factTypesBySymbol"]["AAPL"])

    def test_governed_model_boundaries_follow_the_delivery_release_and_flow_clock(self):
        from digital_twin.modules.market_data.contracts import TEMPORAL_FEATURE_SET_VERSION
        from digital_twin.modules.model_registry.contracts import default_graph_inference_rules, ENTRY_WAIT_RULE_ID
        from digital_twin.modules.reasoning.application.projection_input.model_evidence import governed_statistical_rules_for_catalog
        from digital_twin.modules.reasoning.domain.rule_boundary_monitoring import rule_boundary_plan
        from digital_twin.modules.reasoning.infrastructure.mysql_engine_runtime import MySQLReasoningEngineJobStore
        from digital_twin.modules.reasoning.domain.independent_reasoning import shard_reasoning_event

        flow_id = "graph.flow.accumulation.entry.v1.current-flow.v3"
        rows = [rule.to_dict() for rule in default_graph_inference_rules()
                if rule.rule_id in {ENTRY_WAIT_RULE_ID, flow_id}]
        raw = governed_statistical_rules_for_catalog({"rules": rows}, TEMPORAL_FEATURE_SET_VERSION)
        plan = rule_boundary_plan(rows, raw, "fixture-release")
        self.assertIn(ENTRY_WAIT_RULE_ID, {boundary.rule_id for boundary in plan.boundaries if boundary.kind == "levels"})

        before, old = self.boundary_snapshot(103, 1, watchlist=True)
        after, new = self.boundary_snapshot(103, 2, watchlist=True)
        for state, position, strength in ((before, old, 114.9), (after, new, 115.1)):
            state.generated_at = state.generated_at.replace("14:", "01:")
            position.market, position.currency, position.symbol = "KR", "KRW", "000660"
            position.source_as_of = position.source_fetched_at = position.updated_at = state.generated_at
            position.indicator_as_of = position.indicator_fetched_at = state.generated_at
            position.trade_strength = strength
            position.market_signal_coverage = {"ccnl": {
                "observedFields": ["tradeStrength"], "status": "available", "freshnessStatus": "fresh",
                "sourceAsOf": state.generated_at, "fetchedAt": state.generated_at, "marketSession": "regular",
                "judgementEvidenceUsable": True, "tradeStrengthDecisionUsable": True,
            }}
        event = verified_monitor_snapshot_reasoning_event(after, before.to_monitor_state(), rule_boundaries=plan)
        self.assertEqual(["000660"], event.payload["symbols"])
        self.assertEqual(["ExecutionFlow"], event.payload["factTypesBySymbol"]["000660"])
        self.assertEqual([flow_id], event.payload["verifiedSourceSnapshot"]["ruleBoundaryCrossings"]["000660"])
        self.assertEqual(70, MySQLReasoningEngineJobStore.event_priority(event))
        after.positions[0].current_price += 4
        batch = verified_monitor_snapshot_reasoning_event(after, before.to_monitor_state(), rule_boundaries=plan)
        shards = {item.payload["symbols"][0]: item for item in shard_reasoning_event(batch, 1)}
        self.assertEqual(70, MySQLReasoningEngineJobStore.event_priority(shards["000660"]))
        self.assertEqual(60, MySQLReasoningEngineJobStore.event_priority(shards["MSFT"]))
        after.positions[0].current_price -= 4
        new.market_signal_coverage["ccnl"]["sourceAsOf"] = old.market_signal_coverage["ccnl"]["sourceAsOf"]
        self.assertIsNone(verified_monitor_snapshot_reasoning_event(after, before.to_monitor_state(), rule_boundaries=plan))
        new.market_signal_coverage["ccnl"]["sourceAsOf"] = after.generated_at
        disabled = [dict(row, enabled=False) if row["rule_id"] == flow_id else row for row in rows]
        self.assertIsNone(verified_monitor_snapshot_reasoning_event(
            after, before.to_monitor_state(), rule_boundaries=rule_boundary_plan(disabled, raw, "new-release")))

    def test_portfolio_cash_change_does_not_fan_out_immaterial_symbol_turns(self):
        previous = snapshot()
        current = snapshot(aapl_price=100.2, msft_price=200.2)
        current.portfolio.cash = 325.0

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertIsNone(event)

    def test_notified_market_observation_marks_only_the_changed_symbol_for_prompt_followup(self):
        previous = snapshot()
        current = snapshot(aapl_price=101.0)

        event = verified_monitor_snapshot_reasoning_event(
            current,
            previous.to_monitor_state(),
            observation_followup_symbols=["AAPL", "UNKNOWN"],
        )

        self.assertEqual(["AAPL"], event.payload["observationFollowupSymbols"])
        entries = durable_mailbox_entries(event)
        self.assertEqual(1, len(entries))
        self.assertTrue(entries[0]["observationFollowup"])
        self.assertGreaterEqual(entries[0]["priorityHint"], OBSERVATION_FOLLOWUP_PRIORITY_HINT)

        # A later unchanged collection must not inherit that cycle's pending
        # scheduling marker. The durable anchor still records unfinished work.
        from digital_twin.modules.market_data.domain.monitoring import RealtimeMonitor
        from digital_twin.modules.market_data.domain.market_observations import MARKET_OBSERVATION_CANDIDATES_KEY, market_observation_reasoning_symbols
        stable = snapshot()
        stable.metadata[MARKET_OBSERVATION_CANDIDATES_KEY] = [
            {"symbol": "AAPL", "marketObservation": {"currentPrice": 100.0}},
        ]
        stable.metadata["marketObservationBaselines"] = {
            "AAPL": {"price": 80.0, "outboxPrice": 80.0, "pendingReasoningPrice": 100.0, "pendingReasoningEventId": "already-queued"},
        }
        from digital_twin.modules.market_data.domain.market_observations import QUOTE_BASELINE_VERSION
        stable.metadata["marketObservationBaselines"]["AAPL"]["quoteBaselineVersion"] = QUOTE_BASELINE_VERSION
        prior_state = stable.to_monitor_state()
        stable.generated_at = "2026-07-29T00:04:00Z"
        for item in stable.positions:
            item.source_as_of = stable.generated_at
            item.source_timestamp_state = "provider"
            item.freshness_status = "fresh"
            item.data_quality = "actual"
        monitor = RealtimeMonitor({})
        candidates = monitor.market_observation_events(stable, prior_state)
        self.assertTrue(candidates)
        self.assertTrue(all(event.metadata["reasoningFollowupRequired"] is False for event in candidates))
        monitor.events_for_snapshot(stable, prior_state)
        self.assertNotIn(MARKET_OBSERVATION_CANDIDATES_KEY, stable.metadata)
        self.assertEqual("already-queued", stable.metadata["marketObservationBaselines"]["AAPL"]["pendingReasoningEventId"])
        self.assertIsNone(verified_monitor_snapshot_reasoning_event(
            stable, prior_state, observation_followup_symbols=market_observation_reasoning_symbols(stable.metadata),
        ))

    def test_research_cache_rotation_without_eligible_evidence_does_not_enqueue(self):
        previous = snapshot(external_signals={
            "researchEvidence": {
                "AAPL": [{
                    "evidenceId": "research:AAPL:yfinance:old",
                    "symbol": "AAPL",
                    "kind": "financial-fact",
                    "source": "yfinance",
                    "title": "yfinance 종합 데이터",
                    "observedAt": "2026-07-29T00:00:00Z",
                    "payload": {
                        "relationScope": "",
                        "sourceKind": "unofficial-yahoo-finance-wrapper",
                        "evidenceGovernance": {"investmentJudgmentEligible": False},
                    },
                }],
            },
        })
        current = snapshot(external_signals={
            "researchEvidence": {
                "AAPL": [{
                    "evidenceId": "research:AAPL:yfinance:new",
                    "symbol": "AAPL",
                    "kind": "financial-fact",
                    "source": "yfinance",
                    "title": "yfinance 종합 데이터",
                    "observedAt": "2026-07-29T00:05:00Z",
                    "payload": {
                        "relationScope": "",
                        "sourceKind": "unofficial-yahoo-finance-wrapper",
                        "evidenceGovernance": {"investmentJudgmentEligible": False},
                    },
                }],
            },
        })

        self.assertIsNone(
            verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())
        )

    def test_eligible_research_set_change_targets_only_its_symbol(self):
        previous = snapshot(external_signals={
            "freshness": {"status": "fresh", "dataState": "sufficient"},
        })
        current = snapshot(aapl_price=100.2, external_signals={
            "freshness": {"status": "stale", "dataState": "partial"},
            "researchEvidence": {
                "AAPL": [{
                    "evidenceId": "research:AAPL:direct:1",
                    "symbol": "AAPL",
                    "kind": "news",
                    "source": "Reuters",
                    "title": "Apple guidance changes",
                    "url": "https://example.test/aapl-guidance",
                    "polarity": "risk",
                    "observedAt": "2026-07-29T00:05:00Z",
                    "payload": {
                        "relationScope": "direct",
                        "articleReadStatus": "body",
                        "articleFacts": {"bodyQualityPassed": True},
                        "evidenceGovernance": {"investmentJudgmentEligible": True},
                    },
                }],
            },
        })

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertEqual(["AAPL"], event.payload["symbols"])
        self.assertEqual(["ResearchEvidence"], event.payload["factTypesBySymbol"]["AAPL"])
        self.assertIn("external.researchEvidence", event.payload["changedFieldsBySymbol"]["AAPL"])
        self.assertNotIn("current_price", event.payload["changedFieldsBySymbol"]["AAPL"])

    def test_ordinary_rate_refresh_waits_for_the_next_symbol_event(self):
        previous = snapshot(external_signals={
            "macro": {"series": {"DGS10": {"value": 4.0}}},
        })
        current = snapshot(external_signals={
            "macro": {"series": {"DGS10": {"value": 4.1}}},
        })

        self.assertIsNone(
            verified_monitor_snapshot_reasoning_event(
                current,
                previous.to_monitor_state(),
            )
        )

    def test_price_event_reads_new_macro_context_without_macro_fanout(self):
        previous = snapshot(external_signals={
            "macro": {"series": {"DGS10": {"value": 4.0}}},
        })
        current = snapshot(aapl_price=102.0, external_signals={
            "macro": {"series": {"DGS10": {"value": 4.1}}},
        })

        event = verified_monitor_snapshot_reasoning_event(
            current,
            previous.to_monitor_state(),
        )

        self.assertEqual(["AAPL"], event.payload["symbols"])
        self.assertEqual(["MarketQuote"], event.payload["factTypesBySymbol"]["AAPL"])
        self.assertNotIn("external.macro", event.payload["changedFieldsBySymbol"]["AAPL"])

    def test_supplemental_quote_cache_refresh_does_not_enqueue_a_duplicate_turn(self):
        previous = snapshot(external_signals={
            "yfinanceData": {"AAPL": {"marketCap": 1000, "trailingPE": 20}},
        })
        current = snapshot(external_signals={
            "yfinanceData": {"AAPL": {"marketCap": 1100, "trailingPE": 21}},
        })

        self.assertIsNone(
            verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())
        )

    def test_price_derived_valuation_refresh_does_not_enqueue_a_company_turn(self):
        previous = snapshot(external_signals={
            "companyOverviews": {"AAPL": self.company_overview(pe=20.0, pbr=4.0)},
        })
        current = snapshot(external_signals={
            "companyOverviews": {"AAPL": self.company_overview(pe=20.4, pbr=4.1)},
        })

        self.assertIsNone(
            verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())
        )

    def test_structural_valuation_input_refresh_enqueues_a_company_turn(self):
        previous = snapshot(external_signals={
            "companyOverviews": {"AAPL": self.company_overview(eps=5.0)},
        })
        current = snapshot(external_signals={
            "companyOverviews": {"AAPL": self.company_overview(eps=5.5)},
        })

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertEqual(
            ["external.companyKnowledge.valuation"],
            event.payload["changedFieldsBySymbol"]["AAPL"],
        )
        self.assertEqual(["ValuationObservation"], event.payload["factTypesBySymbol"]["AAPL"])

    def test_valuation_release_audit_refresh_does_not_admit_redundant_reasoning(self):
        from digital_twin.modules.reasoning.domain.verified_snapshot_reasoning import _changed_external_groups

        previous = {"driverDcfInputs": {"AAPL": {
            "waccPct": 10, "modelApprovalState": "pending",
            "modelRelease": {"audit": {"auditId": "driver-dcf-release-audit:old", "state": "pending"}},
            "financialEvidence": {"auditId": "financial-version:1"},
        }}}
        original = deepcopy(previous)
        current = deepcopy(previous)
        current["driverDcfInputs"]["AAPL"]["modelRelease"]["audit"]["auditId"] = "driver-dcf-release-audit:new"
        self.assertEqual([], _changed_external_groups(previous, current))
        self.assertEqual(original, previous)
        for path, value in ((["waccPct"], 11), (["modelApprovalState"], "approved"),
                            (["modelRelease", "audit", "state"], "approved"),
                            (["financialEvidence", "auditId"], "financial-version:2"),
                            (["modelRelease", "audit", "auditId"], "unknown-audit:1")):
            changed = deepcopy(current)
            target = changed["driverDcfInputs"]["AAPL"]
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            self.assertEqual(["driverDcfInputs"], _changed_external_groups(previous, changed), path)

    def test_company_knowledge_section_revision_routes_only_changed_fact_family(self):
        def financial_row(revenue, revision):
            return bind_financial_report_contract({
                "period": "2025-09-30",
                "periodEnd": "2025-09-30",
                "frequency": "annual",
                "provider": "SEC EDGAR",
                "financialReportingVersion": FINANCIAL_REPORTING_VERSION,
                "revenue": revenue,
                "metricProvenance": {"revenue": {
                    "provider": "SEC EDGAR",
                    "period": "2025-09-30",
                    "currency": "USD",
                    "scope": "consolidated",
                    "durationBasis": "annual",
                }},
            }, [{
                "datasetId": "sec.company_facts",
                "revisionId": revision,
                "subjectKey": "AAPL",
                "availability": "observed",
            }])

        base_company = {
            "AAPL": {
                "schemaVersion": "company-knowledge-v1",
                "symbol": "AAPL",
                "factRevision": "revision-a",
                "materialRevision": "material-a",
                "materialSectionRevisions": {
                    "profile": "profile-a",
                    "valuation": "valuation-a",
                    "financials": "financials-a",
                    "governance": "governance-a",
                    "ownership": "ownership-a",
                    "capital": "capital-a",
                    "coverage": "coverage-a",
                },
                "financials": {"annual": [financial_row(105.0, "financial-revision-a")]},
            },
        }
        changed_company = copy.deepcopy(base_company)
        changed_company["AAPL"]["factRevision"] = "revision-b"
        changed_company["AAPL"]["materialRevision"] = "material-b"
        changed_company["AAPL"]["materialSectionRevisions"]["financials"] = "financials-b"
        changed_company["AAPL"]["financials"]["annual"] = [
            financial_row(108.0, "financial-revision-b")
        ]

        event = verified_monitor_snapshot_reasoning_event(
            snapshot(external_signals={"companyKnowledge": changed_company}),
            snapshot(external_signals={"companyKnowledge": base_company}).to_monitor_state(),
        )

        self.assertEqual(["FinancialFact"], event.payload["factTypesBySymbol"]["AAPL"])
        self.assertEqual(
            ["external.companyKnowledge.financials"],
            event.payload["changedFieldsBySymbol"]["AAPL"],
        )
        self.assertEqual(
            ["fundamental"],
            event.payload["factChangeContract"]["scopeFamiliesBySymbol"]["AAPL"],
        )

    def test_official_listing_change_routes_as_company_profile_only(self):
        base_company = {
            "AAPL": {
                "schemaVersion": "company-knowledge-v1",
                "symbol": "AAPL",
                "materialRevision": "material-a",
                "materialSectionRevisions": {
                    "identity": "identity-a",
                    "profile": "profile-a",
                    "listing": "listing-a",
                    "relationships": "relationships-a",
                    "valuation": "valuation-a",
                    "financials": "financials-a",
                    "governance": "governance-a",
                    "ownership": "ownership-a",
                    "capital": "capital-a",
                    "coverage": "coverage-a",
                },
                "listing": {"market": "NASDAQ"},
            },
        }
        changed_company = copy.deepcopy(base_company)
        changed_company["AAPL"]["materialRevision"] = "material-b"
        changed_company["AAPL"]["materialSectionRevisions"]["listing"] = "listing-b"
        changed_company["AAPL"]["listing"]["shareClassName"] = "Common Stock"

        event = verified_monitor_snapshot_reasoning_event(
            snapshot(external_signals={"companyKnowledge": changed_company}),
            snapshot(external_signals={"companyKnowledge": base_company}).to_monitor_state(),
        )

        self.assertEqual(["CompanyProfile"], event.payload["factTypesBySymbol"]["AAPL"])
        self.assertEqual(
            ["external.companyKnowledge.listing"],
            event.payload["changedFieldsBySymbol"]["AAPL"],
        )
        self.assertEqual(
            ["profile"],
            event.payload["factChangeContract"]["scopeFamiliesBySymbol"]["AAPL"],
        )

    def test_official_corporate_action_change_routes_capital_and_evidence(self):
        previous = snapshot(external_signals={"corporateActions": {"AAPL": {}}})
        current = snapshot(external_signals={
            "corporateActions": {
                "AAPL": {
                    "issue-1": {
                        "eventId": "issue-1",
                        "eventType": "equity-issuance",
                        "eventLifecycleState": "upcoming",
                        "issuedShareCount": 1000,
                    },
                },
            },
        })

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertEqual(
            ["CapitalStructureChange", "ResearchEvidence"],
            event.payload["factTypesBySymbol"]["AAPL"],
        )
        self.assertEqual(
            ["external.corporateActions"],
            event.payload["changedFieldsBySymbol"]["AAPL"],
        )
        self.assertEqual(
            ["capital", "evidence"],
            event.payload["factChangeContract"]["scopeFamiliesBySymbol"]["AAPL"],
        )

    def test_price_change_reads_company_knowledge_without_company_change_event(self):
        company = {
            "AAPL": {
                "schemaVersion": "company-knowledge-v1",
                "symbol": "AAPL",
                "factRevision": "stable-revision",
                "financials": {"annual": [{"period": "2025-09-30", "revenueGrowthPct": 5.0}]},
                "coverage": {"financialPeriods": 1, "dataState": "partial"},
            },
        }
        previous = snapshot(external_signals={"companyKnowledge": company})
        current = snapshot(aapl_price=102.0, external_signals={"companyKnowledge": company})

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertEqual(["AAPL"], event.payload["symbols"])
        self.assertEqual(["MarketQuote"], event.payload["factTypesBySymbol"]["AAPL"])
        self.assertNotIn("external.companyKnowledge", event.payload["changedFieldsBySymbol"]["AAPL"])

    def test_crypto_transition_targets_direct_assets_and_sensitive_positions_only(self):
        previous = snapshot(external_signals={
            "cryptoFreshness": {"status": "fresh", "fetchedAt": "2026-07-29T00:00:00Z"},
            "cryptoMarkets": {
                "bitcoin": {"symbol": "BTC", "change24h": -1.0, "change7d": 0.0},
            },
        })
        current = snapshot(external_signals={
            "cryptoFreshness": {"status": "fresh", "fetchedAt": "2026-07-29T00:10:00Z"},
            "cryptoMarkets": {
                "bitcoin": {"symbol": "BTC", "change24h": -3.2, "change7d": 0.0},
            },
        })
        for item in (previous, current):
            item.positions.append(Position(
                symbol="MSTR",
                name="Strategy",
                market="US",
                currency="USD",
                quantity=1.0,
                current_price=100.0,
                source="holding",
            ))

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertEqual(["BTC", "MSTR"], event.payload["symbols"])
        self.assertNotIn("AAPL", event.payload["symbols"])
        self.assertNotIn("MSFT", event.payload["symbols"])
        self.assertEqual(["BTC", "MSTR"], event.payload["verifiedSourceSnapshot"]["cryptoTransitionTargetSymbols"])
        self.assertEqual("down", event.payload["verifiedSourceSnapshot"]["cryptoTransitions"][0]["direction"])
        contract = event.payload["factChangeContract"]
        self.assertEqual(
            [
                "kind:crypto-asset",
                "kind:crypto-exposure",
                "kind:crypto-market-signal",
                "kind:data-quality",
                "kind:liquidity-profile",
                "kind:market-event",
                "kind:price-bar",
                "kind:price-path",
                "kind:volume-profile",
                "relation:has-observation",
            ],
            contract["dependencyKeysBySymbol"]["BTC"],
        )
        self.assertEqual(
            [
                "kind:crypto-asset",
                "kind:crypto-exposure",
                "kind:crypto-market-signal",
                "kind:data-quality",
                "kind:liquidity-profile",
                "kind:market-event",
                "kind:price-bar",
                "kind:price-path",
                "kind:volume-profile",
                "relation:has-observation",
            ],
            contract["dependencyKeysBySymbol"]["MSTR"],
        )
        self.assertNotIn(
            "kind:stock:field:cryptomarkets",
            contract["dependencyKeys"],
        )
        crypto_assessments = [
            item for item in event.payload["materialityAssessments"]
            if item.get("trigger") == "crypto-market-transition"
        ]
        self.assertEqual(
            ["BTC", "MSTR"],
            sorted(item["subject"] for item in crypto_assessments),
        )
        self.assertTrue(all(item["passed"] for item in crypto_assessments))
        btc_trigger = reasoning_delivery_trigger([event.to_dict()], "BTC")
        self.assertTrue(btc_trigger["material"])
        self.assertTrue(btc_trigger["userObservable"])
        self.assertIn(
            "crypto-24h-down-threshold-crossed",
            btc_trigger["matchedConditions"],
        )
        self.assertEqual(
            "BTC:24h:down:watch",
            btc_trigger["facts"]["cryptoTransitions"][0]["signature"],
        )
        mstr_trigger = reasoning_delivery_trigger([event.to_dict()], "MSTR")
        self.assertIn("연결 자산", mstr_trigger["reasons"][0])
        event.payload["verifiedSourceSnapshot"] = {
            "snapshotId": "reasoning-source:btc",
            "generatedAt": current.generated_at,
        }
        context = reasoning_request_provenance([event], ["BTC"])
        self.assertEqual(
            "reasoning-request-context-v4-source-fact-crypto-transitions",
            context["version"],
        )
        self.assertEqual("down", context["cryptoTransitions"][0]["direction"])

    def test_missing_crypto_baseline_bootstraps_an_existing_threshold_move_once(self):
        previous = snapshot(external_signals={
            "cryptoFreshness": {"status": "fresh", "fetchedAt": "2026-07-29T00:00:00Z"},
            "cryptoMarkets": {"bitcoin": {"symbol": "BTC", "change24h": 6.2}},
        })
        current = snapshot(external_signals={
            "cryptoFreshness": {"status": "fresh", "fetchedAt": "2026-07-29T00:10:00Z"},
            "cryptoMarkets": {"bitcoin": {"symbol": "BTC", "change24h": 6.2}},
        })

        event = verified_monitor_snapshot_reasoning_event(current, previous.to_monitor_state())

        self.assertEqual(["BTC"], event.payload["symbols"])
        transition = event.payload["verifiedSourceSnapshot"]["cryptoTransitions"][0]
        self.assertEqual("threshold-crossed", transition["transition"])
        self.assertEqual("major", transition["severity"])

    def test_kis_tick_is_retained_as_source_data_without_starting_an_unreplayable_turn(self):
        events = EventBus()
        runner = KISRealtimeWebSocketRunner(
            client=SimpleNamespace(enabled=lambda: True, configured=lambda: True),
            symbol_selector=SimpleNamespace(symbols=lambda: ["005930"], reasoning_symbols=lambda: ["005930"]),
            quote_cache=SimpleNamespace(load=lambda *_args: {}),
            settings={"materialityGateEnabled": "0"},
            event_publisher=events,
        )
        runner.record_updates([{
            "symbol": "005930",
            "previous": {"symbol": "005930", "currentPrice": 70000.0},
            "payload": {"symbol": "005930", "currentPrice": 70100.0, "market": "KR", "dataQuality": "actual"},
        }])

        result = runner.flush_events(force=True)

        self.assertEqual("verified-monitor-snapshot-barrier", result["investmentReasoningScheduling"])
        self.assertEqual("next-verified-monitor-snapshot", result["reasoningDispatch"])
        self.assertEqual([MARKET_DATA_COLLECTED], [event.name for event in events.published])


if __name__ == "__main__":
    unittest.main()
