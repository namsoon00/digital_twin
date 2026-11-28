"""Fence observation reads to one active, delivery-aligned deployment."""
import json

from .observation_evidence import EvidenceContractError
from .rule_execution_proof import COMPILED_BACKEND

VERSION = "active-observation-binding-v2-world-routes"


def observation_binding(row):
    if (not row or not row.get("active_deployment_id") or not row.get("graph_store_binding")
            or row.get("active_deployment_id") != row.get("delivery_deployment_id")
            or row.get("deployment_status") != "active" or not row.get("engine_version")
            or type(row.get("version")) is not int or not row.get("shared_graph_store_binding")):
        raise EvidenceContractError("active observation graph binding unavailable")
    binding = {"version": VERSION, "deploymentId": row["active_deployment_id"], "engineVersion": row["engine_version"],
            "graphStoreBinding": row["graph_store_binding"], "controlVersion": row["version"],
            "sharedGraphStoreBinding": row["shared_graph_store_binding"]}
    bundle = json.loads(row.get("release_bundle_json") or "{}")
    versions = bundle.get("source_contract_versions") or bundle.get("sourceContractVersions") or []
    if COMPILED_BACKEND in versions:
        receipt = json.loads(row.get("compiled_release") or "{}")
        validation = receipt.get("validation") or {}
        program = receipt.get("programFingerprint")
        if (receipt.get("version") != COMPILED_BACKEND or not program
                or validation.get("programFingerprint") != program or validation.get("status") != "passed"
                or validation.get("completeRuleCoverage") is not True or validation.get("deliveryCount") != 0):
            raise EvidenceContractError("active compiled observation release unverified")
        binding.update(ruleExecutionBackend=COMPILED_BACKEND, compiledProgramFingerprint=program)
    return binding
