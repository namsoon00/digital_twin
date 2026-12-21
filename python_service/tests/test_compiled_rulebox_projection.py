"""Compiled completion proof, evidence persistence and delivery boundaries."""
from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

from digital_twin.infrastructure.compiled_rulebox_projection import FrozenRuleboxRepository, CompiledPortfolioProjectionRecorder
from digital_twin.modules.reasoning.infrastructure.static_seed.artifact import ontology_release_seed_artifact
from digital_twin.modules.model_registry.contracts import default_graph_inference_rules
from digital_twin.modules.reasoning.domain.ontology_contracts import PortfolioOntology, OntologyEntity
from digital_twin.modules.reasoning.domain.rule_execution_proof import compiled_rule_execution_completed, rule_notice_execution_proven
from digital_twin.modules.reasoning.application.independent_reasoning_engine import projection_inference_identity
from digital_twin.modules.reasoning.domain.ontology_inference_context import relation_contexts_from_snapshot
from digital_twin.modules.notifications.domain.relation_change import relation_change_snapshot
from test_ontology_projection_audit import source_snapshot


class MemoryAudit:
    def begin(self, run): self.run = run
    def complete_with_execution_trace(self, run, result): self.completed = run; self.result = deepcopy(result)


class CompiledProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.artifact = ontology_release_seed_artifact(default_graph_inference_rules())

    def recorder(self, store=None):
        repo = FrozenRuleboxRepository(self.artifact)
        recorder = CompiledPortfolioProjectionRecorder(repo, settings={}, projection_run_store=store or MemoryAudit(),
            frozen_rulebox_catalog=repo.rulebox_snapshot(), frozen_tbox_metadata=repo.active_tbox_metadata())
        facts=PortfolioOntology('test', entities=[OntologyEntity('stock:005930','삼성전자','stock',{
            'ontologyBox':'ABox','source':'holding','symbol':'005930','quantity':10,
            'currentPrice':70000,'averagePrice':80000,'profitLossRate':-12.5,
            'positionAccountWeight':0.8,'strategyMaxPositionWeightPct':45,
            'dataQuality':'actual','observedAt':'2026-07-20T00:01:00Z','sourceAsOf':'2026-07-20T00:01:00Z',
            'sourceFetchedAt':'2026-07-20T00:01:00Z','freshnessRequired':True,'maxAgeMinutes':10,
        })])
        recorder.build_graph_assembly=Mock(return_value=(facts,facts,{}))
        return recorder

    def test_source_and_result_are_durable_before_eligibility_without_native_flags(self):
        recorder=self.recorder(); snapshot=source_snapshot()
        graph = recorder.build_graph_assembly.return_value[1]
        for symbol in ("005930", "OTHER"):
            graph.entities.append(OntologyEntity("assessment:" + symbol, "relative", "model-hypothesis-assessment", {
                "symbol": symbol, "notSupportedContractIds": ["fixture"],
                "contractObservations": {"fixture": {"signalType": "cross-asset-residual-risk", "releaseId": "v1"}},
            }))
            graph.entities.append(OntologyEntity("relative:" + symbol, "relative", "relative-performance-observation", {
                "symbol": symbol, "proxySymbol": "BTC", "dataState": "partial", "proxyEvidenceUsable": False,
            }))
        result=recorder.record_snapshot(snapshot,['005930'])
        self.assertTrue(projection_inference_identity(result)['verified'])
        inference=result['inferenceBox']
        self.assertTrue(compiled_rule_execution_completed(inference))
        self.assertFalse(inference['nativeTypeDbReasoningCompleted'])
        self.assertFalse(inference['nativeTypeDbReasoningUsed'])
        self.assertEqual(inference,recorder.projection_run_store.completed.result_payload['compiledInferenceBox'])
        self.assertEqual(5,len(recorder.projection_run_store.run.context_payload['compiledSourceGraph']['entities']))
        self.assertEqual(["005930"], list(inference["modelEvidenceObservations"]))
        relative = inference["modelEvidenceObservations"]["005930"]["fixture"]
        self.assertEqual("not-supported", relative["status"])
        self.assertEqual([{"proxySymbol": "BTC", "dataState": "partial", "proxyEvidenceUsable": False}],
                         relative["relativeObservations"])
        self.assertGreater(inference['traceCount'],0)
        contexts=relation_contexts_from_snapshot(snapshot)
        self.assertIn('005930',contexts)
        self.assertEqual(relative, contexts["005930"]["modelEvidenceObservations"]["fixture"])
        packet=relation_change_snapshot({'ontologyRelationContext':contexts['005930']})
        self.assertTrue(packet['rules'])
        self.assertTrue(all(rule_notice_execution_proven(r) and not r['nativeProof'] for r in packet['rules']))

    def test_release_admission_batch_budget_preserves_live_default(self):
        target = ["005930", "000660"]
        for context, kwargs in (({}, {}), ({"validationOnly":True}, {}),
                ({"validationOnly":True,"validationPurpose":"compiled-release-admission"}, {"deadline_seconds":20})):
            with self.subTest(context=context), patch("digital_twin.infrastructure.compiled_rulebox_projection.CompiledRuleboxEvaluator") as factory:
                recorder = self.recorder()
                factory.return_value.evaluate.side_effect = RuntimeError("stop after budget selection")
                with self.assertRaisesRegex(RuntimeError, "stop after budget selection"):
                    recorder.record_snapshot(source_snapshot(), target, reasoning_context=context)
                factory.assert_called_once_with(recorder.repository.program, **kwargs)

    def test_failed_durable_commit_cannot_publish_a_complete_projection(self):
        store=MemoryAudit(); store.complete_with_execution_trace=Mock(side_effect=OSError('disk unavailable'))
        recorder=self.recorder(store); snapshot=source_snapshot(); before=deepcopy(snapshot.metadata)
        with self.assertRaises(OSError): recorder.record_snapshot(snapshot,['005930'])
        self.assertEqual(before,snapshot.metadata)

    def test_tampered_coverage_scope_program_or_generation_blocks_delivery(self):
        import json
        from digital_twin.modules.reasoning.contracts import EvidenceContractError
        from digital_twin.modules.reasoning.public import CompiledObservationEvidenceSource

        recorder = self.recorder()
        result = recorder.record_snapshot(source_snapshot(), ['005930'])
        run = recorder.projection_run_store.completed
        graph = run.context_payload['compiledSourceGraph']
        row = {"account_id": run.account_id, "world_id": run.world_id,
            "engine_deployment_id": run.engine_deployment_id, "graph_database": run.graph_database,
            "graph_store": run.graph_store, "status": run.status, "completed_at": run.completed_at,
            "material_fingerprint": run.material_fingerprint, "abox_snapshot_id": run.abox_snapshot_id,
            "inference_generation_id": run.inference_generation_id, "source_snapshot_at": run.source_snapshot_at,
            "source_graph": json.dumps(graph), "inference_box": json.dumps(result['inferenceBox'])}
        source = CompiledObservationEvidenceSource(None, {"deploymentId": run.engine_deployment_id,
            "graphStoreBinding": run.graph_database, "compiledProgramFingerprint": recorder.repository.program.fingerprint},
            {"accountId": run.account_id, "worldId": run.world_id, "symbol": "005930"}, {})
        self.assertEqual((graph, run.abox_snapshot_id), source.verify_graph(row))
        for field, value in (("source_graph", json.dumps({**graph, "entities": []})),
                             ("engine_deployment_id", "old"), ("validation_only", "true")):
            with self.subTest(field=field), self.assertRaises(EvidenceContractError):
                source.verify_graph({**row, field: value})
        for key,value in [('durable',False),('enabledRuleIds',[]),('accountId','another'),('worldId','another'),
                          ('generationId','old'),('sourceAboxSnapshotId','old'),('programFingerprint','old'),
                          ('enabledRuleIds',[{}]),('evaluatedRuleIds',[{}])]:
            bad=deepcopy(result);bad['inferenceBox']['compiledExecutionProof'][key]=value
            self.assertFalse(projection_inference_identity(bad)['verified'],key)
        bad=deepcopy(result);bad['inferenceBox']['compiledExecutionProof']['evaluatedRuleIds'].pop()
        self.assertFalse(projection_inference_identity(bad)['verified'])

    def test_account_worlds_and_generations_cannot_be_shared(self):
        a=self.recorder().record_snapshot(source_snapshot(),['005930'])['inferenceBox']
        b=self.recorder().record_snapshot(replace(source_snapshot(),account_id='other'),['005930'])['inferenceBox']
        self.assertNotEqual(a['worldId'],b['worldId'])
        self.assertNotEqual(a['inferenceGenerationId'],b['inferenceGenerationId'])

    def test_artifact_mutation_is_rejected(self):
        artifact=deepcopy(self.artifact);artifact['rules'][0]['label']='tampered'
        with self.assertRaises(ValueError): FrozenRuleboxRepository(artifact)

    def test_compiled_input_is_prepared_once_without_native_payload_caches(self):
        recorder = self.recorder()
        recorder.runtime_context = Mock(side_effect=AssertionError('duplicate source preparation'))
        result = recorder.prepare_runtime_context(source_snapshot(), ['005930'])
        self.assertEqual('inline-once', result['status'])
        self.assertFalse(recorder.runtime_context_cache_enabled())
        self.assertFalse(recorder.graph_assembly_cache_enabled())
        recorder.runtime_context.assert_not_called()

    def test_deferred_detail_uses_local_receipt_and_yields_to_live_work(self):
        from digital_twin.modules.reasoning.application.ontology_inference_detail_service import OntologyInferenceDetailRunner
        store = Mock()
        store.materialize_compiled_trace.return_value = {'status': 'completed', 'completedCount': 1}
        probe = Mock(return_value={'status': 'ok', 'effectivePendingCount': 0, 'activeLeaseCount': 0})
        native = Mock(side_effect=AssertionError('compiled detail cannot wait for TypeDB'))
        runner = OntologyInferenceDetailRunner(None, None, compiled_trace_store=store,
            storage_guard=native, reasoning_queue_probe=probe)
        self.assertTrue(runner.storage_guard_state()['ready'])
        self.assertEqual(1, runner.run_once()['completedCount'])
        store.materialize_compiled_trace.assert_called_once()
        for state in ({'status': 'ok', 'effectivePendingCount': 1}, {'status': 'error'}):
            probe.return_value = state
            self.assertEqual('deferred-reasoning-queue', runner.run_once()['status'])
        store.materialize_compiled_trace.assert_called_once()
        native.assert_not_called()
