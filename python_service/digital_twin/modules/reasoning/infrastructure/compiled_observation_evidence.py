"""Read immutable facts for an independent observation on a compiled deployment."""
from contextlib import contextmanager
import json

from ..domain.compiled_rulebox import fingerprint
from ..domain.observation_evidence import (
    EvidenceContractError, MACRO_KINDS, OBSERVATION_QUOTE_KINDS, PORTFOLIO_CONTEXT_KINDS,
)
from ..domain.rule_execution_proof import compiled_rule_execution_completed
from .collector_observation_evidence import collected_source_graph, collected_source_head


class CompiledObservationEvidenceSource:
    def __init__(self, connect, binding, request, settings):
        self.connect, self.binding, self.request = connect, binding, request
        self.settings = settings
        self.graph = None

    @contextmanager
    def capture(self):
        self.graph = self.load_graph()
        try:
            yield  # Portfolio facts stay fixed for the duration of the capture.
        finally:
            self.graph = None

    def load_graph(self):
        request, binding = self.request, self.binding
        with self.connect() as connection:
            head = collected_source_head(connection, request["accountId"])
            if head:
                # Use one stable portfolio source. Alternating between a
                # rule-enriched graph and the collector view on each tick
                # would turn differences in projection into AI work.
                return collected_source_graph(connection, head, request, self.settings)
            candidate = connection.execute(
                "SELECT /*+ MAX_EXECUTION_TIME(2500) */ run_id FROM ontology_projection_runs "
                "FORCE INDEX(idx_ontology_projection_runs_world_updated) "
                "WHERE world_id=%s AND account_id=%s AND engine_deployment_id=%s AND graph_database=%s "
                "AND graph_store='compiled-rulebox' AND status='ok' AND completed_at<>'' "
                "AND JSON_CONTAINS(source_symbols_json,%s) "
                "AND COALESCE(JSON_UNQUOTE(JSON_EXTRACT(result_payload_json,"
                "'$.compiledTraceInput.reasoningContext.validationOnly')),'false')='false' "
                "ORDER BY updated_at DESC,run_id DESC LIMIT 1",
                (request["worldId"], request["accountId"], binding["deploymentId"],
                 binding["graphStoreBinding"], json.dumps(request["symbol"])),
            ).fetchone()
            if not candidate:
                return None
            row = connection.execute(
                "SELECT account_id,world_id,engine_deployment_id,graph_database,graph_store,status,completed_at,"
                "material_fingerprint,abox_snapshot_id,inference_generation_id,source_snapshot_at,"
                "JSON_EXTRACT(context_payload_json,'$.compiledSourceGraph') AS source_graph,"
                "JSON_EXTRACT(result_payload_json,'$.compiledInferenceBox') AS inference_box,"
                "JSON_EXTRACT(result_payload_json,'$.compiledTraceInput.reasoningContext.validationOnly') AS validation_only "
                "FROM ontology_projection_runs WHERE run_id=%s", (candidate["run_id"],),
            ).fetchone() or {}
        return self.verify_graph(row)

    def verify_graph(self, row):
        request, binding = self.request, self.binding
        if (row.get("account_id") != request["accountId"] or row.get("world_id") != request["worldId"]
                or row.get("engine_deployment_id") != binding["deploymentId"]
                or row.get("graph_database") != binding["graphStoreBinding"]
                or row.get("graph_store") != "compiled-rulebox" or row.get("status") != "ok"
                or not row.get("completed_at") or row.get("validation_only") not in (None, "false")):
            raise EvidenceContractError("compiled observation source scope mismatch")
        graph = json.loads(row.get("source_graph") or "{}")
        inference = json.loads(row.get("inference_box") or "{}")
        source_hash = row["material_fingerprint"]
        manifest = graph.get("worldview") or {}
        if (not compiled_rule_execution_completed(inference)
                or inference["compiledRuleboxFingerprint"] != binding["compiledProgramFingerprint"]
                or inference["accountId"] != request["accountId"] or inference["worldId"] != request["worldId"]
                or request["symbol"] not in inference["targetSymbols"]
                or inference["inferenceGenerationId"] != row["inference_generation_id"]
                or inference["sourceAboxSnapshotId"] != row["abox_snapshot_id"]
                or inference["compiledExecutionProof"]["sourceFingerprint"] != source_hash
                or manifest.get("worldType") != "portfolio" or manifest.get("worldId") != request["worldId"]
                or manifest.get("accountId") != request["accountId"]
                or not row["source_snapshot_at"] or manifest.get("evidenceEvaluationAsOf") != row["source_snapshot_at"]
                or row["abox_snapshot_id"] != "compiled-abox:" + source_hash[:32]
                or fingerprint(graph) != source_hash):
            raise EvidenceContractError("compiled observation source proof mismatch")
        return graph, row["abox_snapshot_id"]

    def metadata(self, world_id):
        if world_id != self.request["worldId"]:
            raise EvidenceContractError("compiled observation source world mismatch")
        if self.graph is None:
            return {"status": "empty", "worldId": world_id, "accountId": self.request["accountId"]}
        _, snapshot_id = self.graph
        return {"status": "ok", "worldId": world_id, "accountId": self.request["accountId"],
                "aboxSnapshotId": snapshot_id}

    def snapshot_id(self, world_id):
        return self.metadata(world_id).get("aboxSnapshotId")

    def candidates(self, world_id, symbol):
        if world_id != self.request["worldId"] or symbol != self.request["symbol"]:
            raise EvidenceContractError("compiled observation source subject mismatch")
        graph, _ = self.graph
        rows = [{**entity["properties"], **{key: entity[key] for key in ("id", "kind", "label")}}
                for entity in graph["entities"] if entity["properties"].get("ontologyBox", "ABox") == "ABox"]
        quotes = {row["id"] for row in rows if row.get("symbol") == symbol and row["kind"] in OBSERVATION_QUOTE_KINDS}
        linked = {other for relation in graph["relations"]
                  if relation["properties"].get("ontologyBox", "ABox") == "ABox"
                  for anchor, other in ((relation["source"], relation["target"]), (relation["target"], relation["source"]))
                  if anchor in quotes}
        facts = [row for row in rows if (row.get("symbol") == symbol or row["kind"] in MACRO_KINDS
                 or (not row.get("symbol") and (row["kind"] in PORTFOLIO_CONTEXT_KINDS or row["id"] in linked)))]
        if len(facts) > 2000:
            raise EvidenceContractError("compiled observation inventory exceeds bounded read contract")
        return facts
