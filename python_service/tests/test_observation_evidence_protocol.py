"""Cross-boundary regressions for omitted facts, change detection and replay."""
import copy
import json
import unittest
from unittest.mock import Mock

from digital_twin.modules.reasoning.domain.observation_evidence import (
    select_evidence, validate_evidence_packet, evidence_change_identity,
)
from digital_twin.modules.ai_orchestration.domain.execution_input import freeze_execution_input, validate_execution_input
from digital_twin.modules.ai_orchestration.infrastructure.observation_reader import GraphObservationReader
from test_ai_control import PACKET, SUBJECT
import test_ai_control as control_helpers


class ObservationEvidenceProtocolTests(unittest.TestCase):
    def test_public_macro_uses_its_own_store_and_closes_both_snapshots(self):
        from contextlib import contextmanager
        from digital_twin.modules.reasoning.public import ObservationEvidenceReader, WorldRoutedObservationEvidenceSource
        from digital_twin.modules.reasoning.contracts import EvidenceContractError, EvidenceNotReady
        macro_world = "market:shared:global"
        active = []
        class Source:
            def __init__(self, world, rows):
                self.world, self.rows = world, rows
                self.status, self.world_type = "ok", "market" if world == macro_world else "portfolio"
            @contextmanager
            def capture(self):
                active.append(self.world)
                try: yield
                finally: active.remove(self.world)
            def metadata(self, world):
                assert world == self.world and world in active
                return {"status": self.status, "worldId": world, "worldType": self.world_type,
                        "aboxSnapshotId": world + "-snapshot" if self.status == "ok" else ""}
            def snapshot_id(self, world):
                assert world == self.world and len(active) == 2
                return world + "-snapshot"
            def candidates(self, world, symbol):
                assert world == self.world and len(active) == 2
                return copy.deepcopy(self.rows)
            def monthly_macro_candidates(self, world):
                return self.candidates(world, "")
        portfolio = Source(SUBJECT["worldId"], [{"id": "quote", "kind": "stock", "symbol": "TEST", "currentPrice": 100}])
        macro = Source(macro_world, [{"id": "monthly", "kind": "macro-print", "value": 118.7, "unit": "index"}])
        reader = ObservationEvidenceReader(WorldRoutedObservationEvidenceSource(portfolio, macro, macro_world),
                                           macro_world_id=macro_world)
        packet = reader.capture_session(SUBJECT).packet()
        self.assertEqual([], active)
        self.assertEqual({SUBJECT["worldId"], macro_world}, set(packet["sourceSnapshots"]))
        fact = next(row for row in packet["facts"] if row["kind"] == "macro-print")
        self.assertEqual(macro_world, fact["sourceWorldId"])
        self.assertEqual(macro_world + "-snapshot", fact["sourceSnapshotId"])
        macro.status = "empty"
        with self.assertRaises(EvidenceNotReady) as failure:
            reader.capture_session(SUBJECT)
        self.assertEqual(["metadata-not-ready", "snapshot-missing"], failure.exception.conditions)
        self.assertEqual([], active)
        partial = reader.capture_session({**SUBJECT, "preparePartialCheckpoint": True}).packet()
        self.assertEqual("public-macro-graph-not-ready", partial["macroCoverage"])
        self.assertEqual({SUBJECT["worldId"]}, set(partial["sourceSnapshots"]))
        self.assertEqual(["stock"], [row["kind"] for row in partial["facts"]])
        self.assertEqual([], active)
        macro.status, macro.world_type = "ok", "portfolio"
        with self.assertRaisesRegex(EvidenceContractError, "type mismatch"):
            reader.capture_session({**SUBJECT, "preparePartialCheckpoint": True})
        self.assertEqual([], active)
        macro.world_type = "market"
        macro.rows[0]["accountId"] = "unrelated-account"
        with self.assertRaisesRegex(EvidenceContractError, "account ownership"):
            reader.capture_session(SUBJECT)
        self.assertEqual([], active)

    def test_missing_graph_defers_without_model_completion_or_failure(self):
        from digital_twin.modules.reasoning.contracts import EvidenceNotReady
        service, store, planner = control_helpers.AIControlTests().runner()
        service.evidence.side_effect = EvidenceNotReady("public macro", {"status": "empty"})
        store.defer_evidence.return_value = True
        self.assertEqual("awaiting-evidence", service.run_once()["status"])
        store.defer_evidence.assert_called_once()
        planner.assert_not_called()
        store.complete.assert_not_called()
        store.fail.assert_not_called()
        store.defer_evidence.return_value = False
        self.assertEqual("lease-lost", service.run_once()["status"])

    def test_subject_inventory_delivers_financial_and_shared_evidence_without_rules(self):
        repository = Mock()
        repository.active_abox_metadata.return_value = {"status": "ok", "aboxSnapshotId": "snapshot-1", "accountId": SUBJECT["accountId"]}
        repository.active_abox_snapshot_id.return_value = "snapshot-1"
        values = [{"id": "q", "kind": "stock", "symbol": "TEST", "currentPrice": 100},
                  {"id": "eps", "kind": "earnings-scenario-observation", "symbol": "TEST", "payload": {"base": 10}},
                  {"id": "dcf", "kind": "valuation-input-bundle", "symbol": "TEST", "payload": {"sourceReferences": ["annual-report"]}},
                  {"id": "rate", "kind": "interest-rate", "rate": 4.0}]
        repository.read_rows.side_effect = [[{"id": x["id"], "kind": x["kind"], "label": x["id"], "json": json.dumps(x)} for x in values[:-1]],
                                            [{"id": "rate", "kind": "interest-rate", "label": "rate", "json": json.dumps(values[-1])}],
                                            [], [{"id": "q", "storageId": "active-q"}], [], []]
        repository.active_abox_members_clause.return_value = ""
        packet = GraphObservationReader(repository)(SUBJECT)
        validate_evidence_packet(packet)
        self.assertEqual(4, packet["includedFactCount"])
        self.assertEqual(2, packet["coverage"]["valuation"]["included"])
        self.assertEqual(1, packet["coverage"]["macro"]["included"])
        repository.active_abox_rule_context.assert_not_called()

    def test_coverage_accounts_for_whole_fact_exclusions_and_unknown_kinds(self):
        original = copy.deepcopy(PACKET["facts"])
        oversized = {**original[0], "id": "large", "kind": "valuation-input-bundle", "payload": "x" * 40000}
        unsupported = {**original[0], "id": "new", "kind": "future-kind", "newMetric": 1}
        facts, coverage = select_evidence(original + [oversized, unsupported])
        packet = {**PACKET, "facts": facts, "coverage": coverage}
        validate_evidence_packet(packet)
        self.assertEqual({"context-budget": 1}, coverage["valuation"]["exclusionReasons"])
        self.assertEqual("missing", coverage["company"]["status"])
        self.assertEqual("unsupported", coverage["unclassified"]["status"])
        before = evidence_change_identity(packet, [])
        unsupported["newMetric"] = 2
        _, coverage2 = select_evidence(original + [oversized, unsupported])
        self.assertNotEqual(before, evidence_change_identity({**packet, "coverage": coverage2}, []))
        broken = copy.deepcopy(packet); broken["coverage"]["quote"]["included"] = 0
        with self.assertRaises(ValueError):
            validate_evidence_packet(broken)
        old = {**oversized, "id": "a-old", "sourceAsOf": "2025-01-01", "payload": "x" * 18000}
        new = {**old, "id": "z-new", "sourceAsOf": "2026-01-01"}
        selected, _ = select_evidence(original + [old, new])
        self.assertIn("z-new", {fact["id"] for fact in selected})
        self.assertNotIn("a-old", {fact["id"] for fact in selected})

    def test_all_new_value_quality_and_nested_revision_fields_are_material(self):
        from digital_twin.modules.reasoning.domain.observation_evidence import material_fact
        collected = {"sourceSnapshotId": "reasoning-source:fixture", "kind": "macro-print",
                     "asOf": "capture-clock", "sourceAsOf": "data-clock", "value": 100}
        self.assertEqual(material_fact(collected), material_fact({**collected, "asOf": "next-capture-clock"}))
        self.assertNotEqual(material_fact(collected), material_fact({**collected, "sourceAsOf": "next-data-clock"}))
        packet = copy.deepcopy(PACKET)
        base = evidence_change_identity(packet, [])
        for key, value in (("bidAskImbalance", 0.5), ("investorFlowComplete", False), ("judgementEvidenceUsable", False),
                           ("newlyAddedMetric", 12), ("payload", {"sourceRevision": "new", "valuationDecisionEligible": False})):
            changed = copy.deepcopy(packet); changed["facts"][0][key] = value
            self.assertNotEqual(base, evidence_change_identity(changed, []), key)
        for key in ("projectionRunId", "updatedAt", "sourceSnapshotId"):
            changed = copy.deepcopy(packet); changed["facts"][0][key] = "later-poll"
            self.assertEqual(base, evidence_change_identity(changed, []), key)

    def test_frozen_execution_owns_actual_memories_and_detects_prompt_tampering(self):
        history, research = [{"summary": "prior", "previousFacts": [{"currentPrice": 90}]}], [{"runId": "research-v1"}]
        envelope = freeze_execution_input(PACKET, history, research)
        fingerprint = validate_execution_input(envelope)
        history[0]["summary"] = "later"; research[0]["runId"] = "later"
        self.assertEqual(fingerprint, validate_execution_input(envelope))
        envelope["researchResults"][0]["runId"] = "tampered"
        with self.assertRaises(ValueError):
            validate_execution_input(envelope)
        bad = {**PACKET, "protocolVersion": "unrecognized"}
        with self.assertRaises(ValueError):
            freeze_execution_input(bad, [], [])

    def test_failed_capture_or_lost_input_lease_cannot_invoke_model(self):
        helper = control_helpers.AIControlTests()
        service, store, planner = helper.runner()
        store.save_execution_input.return_value = ""
        self.assertEqual("lease-lost", service.run_once()["status"])
        planner.assert_not_called()
        store.complete.assert_not_called()


    def test_historical_budget_preserves_sources_and_cannot_hide_unbounded_context(self):
        from digital_twin.modules.reasoning.contracts import HISTORICAL_CONTEXT_BUDGET_POLICY, source_packet_bytes, EvidenceContractError
        legacy = copy.deepcopy(PACKET)
        legacy["sourceAudit"] = "s" * 55000
        legacy["lastDeliveredNotification"] = {"summary": "h" * 50000}
        with self.assertRaises(EvidenceContractError): validate_evidence_packet(legacy)
        current = {**legacy, "historicalContextPolicy": HISTORICAL_CONTEXT_BUDGET_POLICY}
        validate_evidence_packet(current)
        self.assertEqual(legacy["facts"], current["facts"])
        self.assertLess(source_packet_bytes(current), 96000)
        for patch in ({"lastDeliveredNotification": {"summary": "h" * 66000}},
                      {"sourceAudit": "s" * 97000}, {"historicalContextPolicy": "invented"}):
            with self.subTest(patch=list(patch)), self.assertRaises(EvidenceContractError):
                validate_evidence_packet({**current, **patch})
