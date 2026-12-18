"""Independent V2 reasoning execution without the monitoring runner."""

import inspect
import json
import threading
import time
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, Mapping

from .job_transitions import ClaimedJobTransitions
from digital_twin.modules.reasoning.domain.rule_execution_proof import rule_execution_completed
from digital_twin.modules.reasoning.domain.reasoning_batch import reasoning_batch_key, reasoning_batch_fits, SIBLING_EXECUTION_BATCH_VERSION

from digital_twin.modules.notifications.contracts import is_typedb_context_observation_notification, typedb_review_observation_contract
from digital_twin.shared_kernel.events import DomainEvent
from digital_twin.modules.reasoning.domain.independent_reasoning import IndependentReasoningRequest, IndependentReasoningResult, independent_reasoning_request, reasoning_event_scope, VERIFIED_PROJECTION_STATUSES
from digital_twin.modules.decisions.contracts import FactDelta, rule_evaluation_records_from_projection_results
from digital_twin.modules.market_data.contracts import market_observation_completion_scope
from digital_twin.modules.reasoning.domain.ontology_projection_input import compact_monitor_state_for_ontology, compact_monitor_history_state
from digital_twin.modules.reasoning.domain.world_partitioned_reasoning import attach_shared_premise_evidence
from digital_twin.modules.reasoning.domain.ontology_store_routing import ontology_store_route
from digital_twin.modules.reasoning.domain.reasoning_source_facts import reasoning_source_facts_runtime_eligibility


NO_CHANGE_PROJECTION_STATUSES = {
    "unchanged-scoped-manifest",
}

MAX_PERSISTED_RULE_EVALUATIONS = 160


class InputPreparationDeferred(RuntimeError):
    """The immutable source was read, but native execution lost its authority."""

    def __init__(self, reason, reason_code="typedb-graph-writer-owned"):
        super().__init__(reason)
        self.reason_code = reason_code


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def reasoning_job_runtime_eligibility(job: Mapping[str, object]) -> Dict[str, object]:
    source_event = dict(job.get("sourceEvent") or {})
    payload = dict(source_event.get("payload") or {})
    boundaries = [
        dict(value)
        for value in payload.get("verifiedSourceSnapshots") or []
        if isinstance(value, Mapping)
    ]
    if isinstance(payload.get("verifiedSourceSnapshot"), Mapping):
        boundaries.append(dict(payload.get("verifiedSourceSnapshot") or {}))
    incomplete = next(
        (
            boundary
            for boundary in boundaries
            if boundary.get("sourceFactCoverageComplete") is False
        ),
        None,
    )
    if incomplete is not None:
        return {
            "eligible": False,
            "status": "ineligible",
            "reasonCode": "source-fact-capture-incomplete",
            "reason": "Verified source facts are incomplete for this reasoning boundary.",
            "expectedSourceFactCount": int(
                incomplete.get("expectedSourceFactCount") or 0
            ),
            "capturedSourceFactCount": int(
                incomplete.get("capturedSourceFactCount") or 0
            ),
        }
    return reasoning_source_facts_runtime_eligibility(payload.get("sourceFacts") or [])


def _int_setting(settings: Mapping[str, object], key: str, fallback: int, minimum: int, maximum: int) -> int:
    try:
        value = int(float(str((settings or {}).get(key) or fallback)))
    except (TypeError, ValueError):
        value = fallback
    return max(minimum, min(maximum, value))


def projection_inference_identity(projection: object) -> Dict[str, object]:
    values = dict(projection or {}) if isinstance(projection, Mapping) else {}
    inference = values.get("inferenceBox") if isinstance(values.get("inferenceBox"), Mapping) else {}
    native_completed = bool(
        inference.get("nativeTypeDbReasoningCompleted")
        or inference.get("typedbNativeRuleEvaluationCompleted")
    )
    verified = bool(
        str(values.get("status") or "").lower() in VERIFIED_PROJECTION_STATUSES
        and rule_execution_completed(inference)
        and inference.get("generationAligned")
        and str(inference.get("sourceAboxSnapshotId") or "").strip()
    )
    return {
        "verified": verified,
        "status": str(values.get("status") or "missing"),
        "sourceAboxSnapshotId": str(inference.get("sourceAboxSnapshotId") or ""),
        "inferenceGenerationId": str(inference.get("inferenceGenerationId") or ""),
        "nativeTypeDbReasoningCompleted": native_completed,
        "ruleExecutionCompleted": rule_execution_completed(inference),
        "ruleExecutionBackend": inference.get("ruleExecutionBackend", "typedb-direct-typeql"),
        "compiledRuleboxFingerprint": inference.get("compiledRuleboxFingerprint", ""),
        "compiledExecutionProof": deepcopy(inference.get("compiledExecutionProof") or {}),
        "generationAligned": bool(inference.get("generationAligned")),
        "relationCount": int(inference.get("relationCount") or len(inference.get("relations") or [])),
        "traceCount": int(inference.get("traceCount") or len(inference.get("traces") or [])),
    }


def projection_retry_policy(projection: object) -> Dict[str, object]:
    """Normalize transient projection failures, including native-rule details."""

    values = dict(projection or {}) if isinstance(projection, Mapping) else {}
    failure = (
        dict(values.get("nativeRuleFailure") or {})
        if isinstance(values.get("nativeRuleFailure"), Mapping)
        else {}
    )
    status = str(values.get("status") or "").strip().lower()
    failure_status = str(failure.get("status") or "").strip().lower()
    retryable_statuses = {
        "target-scope-repair-required",
        "blocked-pending-abox-activation",
        "pending-abox-activation",
        "inference-failed-rolled-back",
        "inference-finalization-pending",
        "incomplete-native-coverage",
        "not-evaluated",
    }
    retryable = bool(
        values.get("retryable")
        or failure.get("retryable")
        or status in retryable_statuses
        or failure_status in retryable_statuses
        or status.startswith("deferred-")
        or failure_status.startswith("deferred-")
    )
    # Rolling back protects the last verified graph; it does not make an
    # unsupported immutable RuleBox executable on another identical attempt.
    permanent_failure = (
        failure_status == "unsupported-native-rule"
        or values.get("failureReasonCode") == "unsupported-native-rule"
    )
    if permanent_failure:
        retryable = False
    retry_after = int(
        values.get("recommendedRetryAfterSeconds")
        or failure.get("recommendedRetryAfterSeconds")
        or 0
    )
    reason = str(
        values.get("reason")
        or failure.get("reason")
        or ""
    )
    return {
        "retryable": retryable,
        "retryAfterSeconds": max(1, retry_after) if retryable else 0,
        "reason": reason,
        "reasonCode": str(
            (failure.get("reasonCode") if permanent_failure else "")
            or values.get("reasonCode")
            or values.get("failureReasonCode")
            or failure.get("reasonCode")
            or (status if retryable else "")
            or ""
        ),
        "failureStage": str(
            values.get("failureStage")
            or failure.get("stage")
            or ""
        ),
        "blockingRuleId": str(failure.get("ruleId") or ""),
    }


def waits_for_shared_world_projection(result: object) -> bool:
    """Return whether a deferred turn is waiting on SharedPremiseWorld only."""

    values = dict(result or {}) if isinstance(result, Mapping) else {}
    reason_codes = {
        str(values.get("reason_code") or values.get("reasonCode") or "").strip().lower()
    }
    failure_stages = set()
    for projection in dict(values.get("projection_results") or {}).values():
        if not isinstance(projection, Mapping):
            continue
        reason_codes.add(str(
            projection.get("failureReasonCode")
            or projection.get("reasonCode")
            or ""
        ).strip().lower())
        failure_stages.add(str(projection.get("failureStage") or "").strip().lower())
    reason_codes.discard("")
    failure_stages.discard("")
    return bool(
        failure_stages.intersection({"shared-premise-projection", "shared-world-projection"})
        or reason_codes.intersection({
            "shared-premise-projection-failed",
            "shared-premise-not-ready",
            "typedb-shared-world-projection-error",
        })
    )


def waits_for_target_scope_repair(result: object) -> bool:
    """Return whether one subject-local Manifest patch needs bounded repair."""

    values = dict(result or {}) if isinstance(result, Mapping) else {}
    statuses = {
        str(values.get("status") or "").strip().lower(),
        str(values.get("reason_code") or values.get("reasonCode") or "").strip().lower(),
    }
    for projection in dict(values.get("projection_results") or {}).values():
        if not isinstance(projection, Mapping):
            continue
        statuses.update({
            str(projection.get("status") or "").strip().lower(),
            str(
                projection.get("failureReasonCode")
                or projection.get("reasonCode")
                or ""
            ).strip().lower(),
        })
    statuses.discard("")
    return "target-scope-repair-required" in statuses


def waits_for_graph_writer(result: object) -> bool:
    """Return whether a deferred turn is ordinary single-writer back-pressure."""

    values = dict(result or {}) if isinstance(result, Mapping) else {}
    statuses = {
        str(values.get("status") or "").strip().lower(),
        str(values.get("reason_code") or values.get("reasonCode") or "").strip().lower(),
    }
    for projection in dict(values.get("projection_results") or {}).values():
        if not isinstance(projection, Mapping):
            continue
        statuses.update({
            str(projection.get("status") or "").strip().lower(),
            str(
                projection.get("failureReasonCode")
                or projection.get("reasonCode")
                or ""
            ).strip().lower(),
        })
    statuses.discard("")
    return bool(
        statuses.intersection({
            "deferred-projection-coordinator",
            "deferred-scoped-write-lease",
            "deferred-inference-write-lease",
            "deferred-write-lease",
            "deferred-premise-world-write-lease",
            "deferred-market-world-write-lease",
            "self-owned-coordinator-not-released",
            "typedb-graph-writer-owned",
        })
        or any(status.endswith("-write-lease") for status in statuses)
    )


def alert_event_payload(event: object) -> Dict[str, object]:
    source_metadata = deepcopy(getattr(event, "metadata", {}) or {})
    metadata = {
        key: source_metadata.get(key)
        for key in [
            "decisionEpisodeId",
            "decisionKey",
            "inferenceGenerationId",
            "sourceAboxSnapshotId",
            "reasoningEngineDeploymentId",
            "reasoningEngineVersion",
            "selectedRuleId",
            "matchedRuleIds",
            "relationCount",
            "traceCount",
            "reviewLevel",
            "dataState",
            "validationState",
            "investmentReasoningCaseId",
            "v2DecisionSynthesis",
            "contextObservationDecision",
            "notificationDecisionMode",
            "requiresAiJudgement",
        ]
        if source_metadata.get(key) not in (None, "", [], {})
    }
    return {
        "accountId": str(getattr(event, "account_id", "") or ""),
        "accountLabel": str(getattr(event, "account_label", "") or ""),
        "severity": str(getattr(event, "severity", "") or ""),
        "rule": str(getattr(event, "rule", "") or ""),
        "key": str(getattr(event, "key", "") or ""),
        "title": str(getattr(event, "title", "") or ""),
        "lines": list(getattr(event, "lines", []) or []),
        "symbol": str(getattr(event, "symbol", "") or ""),
        "criteria": list(getattr(event, "criteria", []) or []),
        "metadata": metadata,
        "generatedAt": str(getattr(event, "generated_at", "") or ""),
    }


def compact_projection_result(projection: object) -> Dict[str, object]:
    values = dict(projection or {}) if isinstance(projection, Mapping) else {}
    identity = projection_inference_identity(values)
    retry = projection_retry_policy(values)
    stages = (
        values.get("runtimeStages")
        if isinstance(values.get("runtimeStages"), Mapping)
        else values.get("stages")
        if isinstance(values.get("stages"), Mapping)
        else {}
    )
    slo = values.get("slo") if isinstance(values.get("slo"), Mapping) else {}
    audit = values.get("projectionAudit") if isinstance(values.get("projectionAudit"), Mapping) else {}
    source_audit = values.get("sourceAuditDiagnostic") if isinstance(values.get("sourceAuditDiagnostic"), Mapping) else {}
    storage_failure = values.get("storageDiagnostic") if isinstance(values.get("storageDiagnostic"), Mapping) else {}
    shared = (
        values.get("sharedInstrumentInference")
        if isinstance(values.get("sharedInstrumentInference"), Mapping)
        else {}
    )
    shared_execution = (
        values.get("sharedInferenceExecution")
        if isinstance(values.get("sharedInferenceExecution"), Mapping)
        else {}
    )
    partitioned_reasoning = (
        values.get("worldPartitionedReasoning")
        if isinstance(values.get("worldPartitionedReasoning"), Mapping)
        else {}
    )
    performance = (
        values.get("performanceAssessment")
        if isinstance(values.get("performanceAssessment"), Mapping)
        else {}
    )
    rulebox_execution = (
        values.get("ruleboxExecution")
        if isinstance(values.get("ruleboxExecution"), Mapping)
        else {}
    )
    direct_model_signal_bridge_execution = (
        values.get("modelSignalBridgeExecution")
        if isinstance(values.get("modelSignalBridgeExecution"), Mapping)
        else {}
    )
    nested_model_signal_bridge_execution = (
        rulebox_execution.get("modelSignalBridgeExecution")
        if isinstance(
            rulebox_execution.get("modelSignalBridgeExecution"), Mapping
        )
        else {}
    )
    model_signal_bridge_execution = (
        direct_model_signal_bridge_execution
        or nested_model_signal_bridge_execution
    )
    shared_model_signal_bridge_execution = (
        shared_execution.get("modelSignalBridgeExecution")
        if isinstance(shared_execution.get("modelSignalBridgeExecution"), Mapping)
        else {}
    )
    reasoning_execution = (
        values.get("reasoningExecution")
        if isinstance(values.get("reasoningExecution"), Mapping)
        else {}
    )
    candidate_reconciliation_failure = (
        values.get("candidateSemanticReconciliationFailure")
        if isinstance(values.get("candidateSemanticReconciliationFailure"), Mapping)
        else {}
    )
    target_manifest_patch = (
        values.get("targetScopedManifestPatch")
        if isinstance(values.get("targetScopedManifestPatch"), Mapping)
        else {}
    )
    repair_input_fallback = (
        target_manifest_patch.get("repairInputFallback")
        if isinstance(target_manifest_patch.get("repairInputFallback"), Mapping)
        else {}
    )
    inference_box = (
        values.get("inferenceBox")
        if isinstance(values.get("inferenceBox"), Mapping)
        else {}
    )
    account_id = str(values.get("accountId") or inference_box.get("accountId") or "")
    graph_input = (
        values.get("graphInput")
        if isinstance(values.get("graphInput"), Mapping)
        else {}
    )
    rule_evaluations = rule_evaluation_records_from_projection_results({
        account_id or "projection": values,
    })
    stored_rule_evaluations = rule_evaluations[
        :MAX_PERSISTED_RULE_EVALUATIONS
    ]
    return {
        "configured": bool(values.get("configured")),
        "saved": bool(values.get("saved")),
        "status": str(values.get("status") or ""),
        "reason": str(values.get("reason") or "")[:500],
        "graphStore": str(values.get("graphStore") or ""),
        "worldId": str(values.get("worldId") or (values.get("ontologyWorld") or {}).get("worldId") or ""),
        "accountId": account_id,
        "entityCount": int(values.get("entityCount") or 0),
        "relationCount": int(values.get("relationCount") or 0),
        "sourceAboxSnapshotId": identity["sourceAboxSnapshotId"],
        "inferenceGenerationId": identity["inferenceGenerationId"],
        "evidenceEvaluationAsOf": str(rulebox_execution.get("evidenceEvaluationAsOf") or ""),
        "nativeTypeDbReasoningCompleted": identity["nativeTypeDbReasoningCompleted"],
        "ruleExecutionCompleted": identity["ruleExecutionCompleted"],
        "ruleExecutionBackend": identity["ruleExecutionBackend"],
        "compiledRuleboxFingerprint": identity["compiledRuleboxFingerprint"],
        "compiledExecutionProof": identity["compiledExecutionProof"],
        "generationAligned": identity["generationAligned"],
        "inferenceRelationCount": identity["relationCount"],
        "inferenceTraceCount": identity["traceCount"],
        "temporalFeatureInput": dict(
            graph_input.get("temporalFeatureInput") or {}
        ),
        **({"temporalFeatureMigrationInput": dict(graph_input["temporalFeatureMigrationInput"])}
           if graph_input.get("temporalFeatureMigrationInput") else {}),
        # Source-event equality is not proof of equal assembled facts. Retain
        # both the incoming and persisted semantic manifests for comparison.
        **{
            name: {
                key: deepcopy(scope[key])
                for key in ("contractVersion", "complete", "fingerprint", "scopeCount", "scopeManifest", "targetSymbols")
                if key in scope
            }
            for name in ("comparisonScope", "persistedComparisonScope")
            for scope in [values.get(name) if isinstance(values.get(name), Mapping) else {}]
        },
        "retryable": retry["retryable"],
        "retryAfterSeconds": retry["retryAfterSeconds"],
        "failureReasonCode": retry["reasonCode"],
        "failureStage": retry["failureStage"],
        **({"sourceAuditDiagnostic": {
            key: deepcopy(value)
            for key, value in source_audit.items()
            if key in {"category", "reasonCode", "retryable", "mysql", "rawErrorRetained"}
        }} if source_audit else {}),
        **({"storageDiagnostic": {
            key: deepcopy(value)
            for key, value in storage_failure.items()
            if key in {"category", "reasonCode", "retryable", "mysql", "rawErrorRetained"}
        }} if storage_failure else {}),
        "blockingRuleId": retry["blockingRuleId"],
        # Keep only bounded proofs, never the full InferenceBox graph. These
        # records feed hypothesis coverage repair and later outcome audits.
        "ruleEvaluations": [
            item.to_dict() for item in stored_rule_evaluations
        ],
        "ruleEvaluationCount": len(rule_evaluations),
        "ruleEvaluationStoredCount": len(stored_rule_evaluations),
        "ruleEvaluationCoverageComplete": (
            len(stored_rule_evaluations) == len(rule_evaluations)
        ),
        "candidateSemanticReconciliationFailure": {
            str(key): value
            for key, value in candidate_reconciliation_failure.items()
            if key in {
                "status", "reason", "scopeId", "relationType", "source", "target",
                "endpointRole", "endpointId", "endpointStorageId",
                "knownEndpointScopeIds", "knownEndpointGenerationIds",
                "expectedGenerationId", "actualGenerationId",
            }
        },
        "targetScopedManifestPatch": {
            "status": str(target_manifest_patch.get("status") or ""),
            "fallbackReason": str(target_manifest_patch.get("fallbackReason") or ""),
            "missingEndpointScopeIds": [
                str(value or "")
                for value in target_manifest_patch.get("missingEndpointScopeIds") or []
                if str(value or "")
            ][:50],
            "patchPlanViolations": [
                dict(value) if isinstance(value, Mapping) else str(value or "")
                for value in target_manifest_patch.get("patchPlanViolations") or []
            ][:50],
            "repairInputFallback": {
                key: repair_input_fallback.get(key)
                for key in [
                    "attempted", "mode", "computationTargetSymbols",
                    "firstStatus", "finalStatus", "applied", "runtimeMs",
                ]
                if key in repair_input_fallback
            },
        },
        "reasoningExecution": {
            key: reasoning_execution.get(key)
            for key in [
                "mode", "sharedPremiseCriticalPath", "typedbProjectionCount",
                "factSliceProjection", "sharedResultReuseEligible", "storeRoute",
            ]
            if key in reasoning_execution
        },
        "stages": {
            str(key): int(value)
            for key, value in stages.items()
            if isinstance(value, (int, float))
        },
        "slo": {
            "state": str(slo.get("state") or ""),
            "violations": [
                {
                    "code": str(item.get("code") or ""),
                    "severity": str(item.get("severity") or ""),
                }
                for item in slo.get("violations") or []
                if isinstance(item, Mapping)
            ][:20],
        },
        "projectionAudit": {
            "status": str(audit.get("status") or ""),
            "runId": str(audit.get("runId") or ""),
            "activeAboxSnapshotId": str(audit.get("activeAboxSnapshotId") or ""),
        },
        "performanceAssessment": {
            "version": str(performance.get("version") or ""),
            "status": str(performance.get("status") or ""),
            "withinBudget": bool(performance.get("withinBudget", True)),
            "bottleneckStage": str(performance.get("bottleneckStage") or ""),
            "bottleneckRatio": float(performance.get("bottleneckRatio") or 0),
            "violations": [
                {
                    "stage": str(item.get("stage") or ""),
                    "durationMs": int(item.get("durationMs") or 0),
                    "budgetMs": int(item.get("budgetMs") or 0),
                    "ratio": float(item.get("ratio") or 0),
                }
                for item in performance.get("violations") or []
                if isinstance(item, Mapping)
            ][:12],
        },
        "sharedInstrumentInference": {
            "contractVersion": str(shared.get("contractVersion") or ""),
            "executionMode": str(shared.get("executionMode") or ""),
            "decisionAuthority": str(shared.get("decisionAuthority") or ""),
            "sharedSymbolCount": int(shared.get("sharedSymbolCount") or 0),
            "symbols": {
                str(symbol): {
                    key: value.get(key)
                    for key in [
                        "overlayId", "overlayStatus", "sharedSnapshotIds",
                        "sharedSemanticFingerprints", "sharedSourceAsOf",
                        "sharedMarketRuleIds", "accountRuleIds", "reuseEligible",
                    ]
                    if key in value
                }
                for symbol, value in dict(shared.get("symbols") or {}).items()
                if isinstance(value, Mapping)
            },
        },
        "sharedInferenceExecution": {
            **{
                key: shared_execution.get(key)
                for key in [
                    "status", "reuseProofStatus", "reuseEligible",
                    "decisionPathAffected", "worldId", "sourceAboxSnapshotId",
                    "inferenceGenerationId", "generationVector",
                    "ruleSelection", "resultSlotWrite", "runtimeStages",
                    "activationLifecycle", "requestedSymbols",
                    "evaluatedSymbols", "notEvaluatedSymbols",
                    "targetCoverageComplete", "existingInferenceReuseMode",
                    "performanceAssessment",
                ]
                if key in shared_execution
            },
            "modelSignalBridgeExecution": {
                key: shared_model_signal_bridge_execution.get(key)
                for key in [
                    "status",
                    "logicalModelSignalPolicyCount",
                    "batchedSimplePolicyCount",
                    "constrainedPolicyCount",
                    "modelSignalBridgeReadCount",
                    "eliminatedModelSignalPolicyQueryCount",
                    "indexedEvidenceReadCount",
                    "ignoredContractIds",
                    "sourceRowCount",
                    "dispatchedMatchCount",
                    "matchedContractIds",
                    "matchedSymbols",
                    "subjectCount",
                ]
                if key in shared_model_signal_bridge_execution
            },
        },
        "modelSignalBridgeExecution": {
            key: model_signal_bridge_execution.get(key)
            for key in [
                "logicalModelSignalPolicyCount",
                "batchedSimplePolicyCount",
                "constrainedPolicyCount",
                "modelSignalBridgeReadCount",
                "eliminatedModelSignalPolicyQueryCount",
                "indexedEvidenceReadCount",
                "ignoredContractIds",
                "sourceRowCount",
                "dispatchedMatchCount",
                "matchedContractIds",
                "matchedSymbols",
            ]
            if key in model_signal_bridge_execution
        },
        "worldPartitionedReasoning": {
            key: partitioned_reasoning.get(key)
            for key in [
                "status", "ready", "reason", "retryable",
                "recommendedRetryAfterSeconds", "worldId",
                "projectionStatus", "executionStatus", "inferenceStatus",
                "generationVector", "activationLifecycle", "runtimeStages",
                "performanceAssessment",
            ]
            if key in partitioned_reasoning
        },
    }


class IndependentReasoningInputAssembler:
    """Build point-in-time snapshots from the durable monitor source."""

    def __init__(
        self,
        account_repository,
        snapshot_source,
        monitor_store,
        settings=None,
        instrument_subscription_index=None,
        instrument_subscription_state_source=None,
        include_previous_by_account=True,
    ):
        self.account_repository = account_repository
        self.snapshot_source = snapshot_source
        self.monitor_store = monitor_store
        self.settings = dict(settings or {})
        self.instrument_subscription_index = instrument_subscription_index
        self.instrument_subscription_state_source = instrument_subscription_state_source or monitor_store
        self.include_previous_by_account = include_previous_by_account

    def temporal_history_limit(self) -> int:
        return _int_setting(self.settings, "temporalWindowHistoryLimit", 96, 6, 500)

    def selected_accounts(self, request: IndependentReasoningRequest):
        requested = set(request.account_ids)
        accounts = list(self.account_repository.load() or [])
        selected = [
            account for account in accounts
            if not requested or str(getattr(account, "account_id", "") or "") in requested
        ]
        if requested or not request.symbols:
            return selected
        indexed_accounts = []
        lookup = getattr(self.instrument_subscription_index, "account_ids_for_symbols", None)
        if callable(lookup):
            try:
                indexed_accounts = list(lookup(request.symbols) or [])
            except Exception:
                indexed_accounts = []
        if not indexed_accounts:
            repair = getattr(self.instrument_subscription_index, "ensure_subscription_index", None)
            if callable(repair):
                try:
                    repair(
                        accounts,
                        getattr(self.instrument_subscription_state_source, "previous", {}) or {},
                    )
                    indexed_accounts = list(lookup(request.symbols) or []) if callable(lookup) else []
                except Exception:
                    indexed_accounts = []
        if indexed_accounts:
            indexed = set(str(value or "") for value in indexed_accounts)
            return [
                account for account in selected
                if str(getattr(account, "account_id", "") or "") in indexed
            ]
        target_symbols = set(request.symbols)
        previous = getattr(self.monitor_store, "previous", {}) or {}
        scoped = []
        for account in selected:
            account_id = str(getattr(account, "account_id", "") or "")
            state = previous.get(account_id) if isinstance(previous, dict) else {}
            state = state if isinstance(state, dict) else {}
            symbols = {
                str(symbol or "").upper().strip()
                for collection_name in ["positions", "watchlist"]
                for symbol in (
                    (state.get(collection_name) or {}).keys()
                    if isinstance(state.get(collection_name), dict)
                    else [
                        item.get("symbol")
                        for item in state.get(collection_name) or []
                        if isinstance(item, dict)
                    ]
                )
                if str(symbol or "").strip()
            }
            symbols.update(
                str(symbol or "").upper().strip()
                for symbol in getattr(account, "watchlist_symbols", []) or []
                if str(symbol or "").strip()
            )
            if symbols.intersection(target_symbols):
                scoped.append(account)
        return scoped

    def preflight(self, request: IndependentReasoningRequest, accounts) -> Dict[str, object]:
        if request.account_ids:
            selected = {
                str(getattr(account, "account_id", "") or "")
                for account in accounts or []
            }
            missing = sorted(set(request.account_ids) - selected)
            if missing:
                return {
                    "ready": False,
                    "permanent": True,
                    "status": "rejected-source-account",
                    "reason": "The requested account is not registered.",
                    "missingAccountIds": missing,
                }
        return dict(self.snapshot_source.preflight(accounts, dict(request.context)) or {})

    def previous_state(self, account_id: str, snapshot) -> Dict[str, object]:
        metadata = snapshot.metadata if isinstance(getattr(snapshot, "metadata", None), dict) else {}
        persisted = metadata.get("previousMonitorState")
        if isinstance(persisted, dict) and persisted:
            return deepcopy(persisted)
        previous = getattr(self.monitor_store, "previous", {}) or {}
        value = previous.get(str(account_id or "")) if isinstance(previous, dict) else {}
        return deepcopy(value) if isinstance(value, dict) else {}

    def history(self, account_id: str):
        prepared_reader = getattr(self.monitor_store, "load_temporal_history", None)
        if callable(prepared_reader):
            return list(prepared_reader(account_id, limit=self.temporal_history_limit()) or [])
        reader = getattr(self.monitor_store, "load_history", None)
        if not callable(reader):
            return []
        values = list(reader(account_id, limit=self.temporal_history_limit()) or [])
        return [
            compact_monitor_history_state(value, settings=self.settings)
            for value in values
            if isinstance(value, dict) and value
        ][-self.temporal_history_limit():]

    def assemble(self, request: IndependentReasoningRequest) -> Dict[str, object]:
        timings = {}

        def measured(name, callback):
            started = time.perf_counter()
            try:
                return callback()
            finally:
                timings[name] = timings.get(name, 0) + round((time.perf_counter() - started) * 1000)

        accounts = measured("inputAccountSelectionMs", lambda: self.selected_accounts(request))
        if not accounts:
            return {
                "status": "rejected",
                "accounts": [],
                "preflight": {
                    "ready": False,
                    "permanent": True,
                    "status": "no-affected-account",
                    "reason": "No account holds or watches the requested symbol scope.",
                },
                "snapshots": [],
                "inputTimingsMs": timings,
            }
        preflight = measured("inputPreflightMs", lambda: self.preflight(request, accounts))
        if not preflight.get("ready"):
            return {"status": "deferred", "accounts": accounts, "preflight": preflight, "snapshots": [], "inputTimingsMs": timings}
        snapshots = []
        previous_by_account = {}
        for account in accounts:
            account_id = str(getattr(account, "account_id", "") or "")
            owned_reader = getattr(self.snapshot_source, "read_owned_snapshot", None)
            owned = callable(owned_reader)
            source_timings = {}
            snapshot = measured("inputSnapshotReadMs", lambda: (
                owned_reader(account, reasoning_context=dict(request.context), timings=source_timings)
                if owned else self.snapshot_source(account, reasoning_context=dict(request.context))
            ))
            for name, elapsed in source_timings.items():
                timings[name] = timings.get(name, 0) + elapsed
            metadata = measured("inputMetadataCopyMs", lambda: (
                dict(snapshot.metadata or {}) if owned else deepcopy(snapshot.metadata or {})
            ))
            # The graph candidate builder consumes the frozen metadata, not a
            # second full previous-state tree. Keep the legacy port by default.
            needs_previous = self.include_previous_by_account or not isinstance(metadata.get("previousMonitorState"), dict)
            previous = measured("inputPreviousStateMs", lambda: (
                self.previous_state(account_id, snapshot) if needs_previous else {}
            ))
            if previous and not isinstance(metadata.get("previousMonitorState"), dict):
                metadata["previousMonitorState"] = compact_monitor_state_for_ontology(
                    previous,
                    settings=self.settings,
                )
            if not isinstance(metadata.get("monitorStateHistory"), list):
                metadata["monitorStateHistory"] = measured("inputTemporalHistoryMs", lambda: self.history(account_id))
            metadata["independentReasoningRequest"] = {
                "requestId": request.request_id,
                "scopeId": request.scope_id,
                "inputFingerprint": request.input_fingerprint,
                "deploymentId": request.deployment_id,
                "sourceObservedAt": request.source_observed_at,
            }
            snapshot.metadata = metadata
            snapshots.append(snapshot)
            if self.include_previous_by_account:
                previous_by_account[account_id] = previous
        return {
            "status": "ready",
            "accounts": accounts,
            "preflight": preflight,
            "snapshots": snapshots,
            "previousByAccount": previous_by_account,
            "inputTimingsMs": timings,
        }


class ScopedTypeDBInferenceExecutor:
    """Project only the requested scope and read the resulting InferenceBox."""

    def __init__(
        self,
        projection_recorder,
        shared_inference_service=None,
        post_inference_observer=None,
        settings: Mapping[str, object] = None,
        sleep=time.sleep,
    ):
        self.projection_recorder = projection_recorder
        self.shared_inference_service = shared_inference_service
        self.post_inference_observer = post_inference_observer
        self.settings = dict(settings or {})
        self.sleep = sleep
        self.last_shared_publication = {"status": "not-configured"}
        self.last_shared_publication_ms = 0

    def prepare_inputs(self, request, snapshots, progress_callback=None):
        """Warm revision-checked source contexts while no native writer is held."""
        prepare = getattr(self.projection_recorder, "prepare_runtime_context", None)
        if not callable(prepare) or request.context.get("validationOnly") is True:
            return
        for snapshot in snapshots:
            def progress(stage, **details):
                if callable(progress_callback):
                    progress_callback("input_context." + stage, {
                        "accountId": snapshot.account_id, **details,
                    })
            prepare(snapshot, target_symbols=list(request.symbols) or None,
                    progress_callback=progress)

    def observe_projection_result(self, snapshot, result: Mapping[str, object]) -> Dict[str, object]:
        """Run audit feedback only after the exact V2 projection is attached."""

        payload = dict(result or {})
        metadata = dict(getattr(snapshot, "metadata", {}) or {})
        ontology = dict(metadata.get("ontology") or {})
        ontology["projection"] = payload
        metadata["ontology"] = ontology
        snapshot.metadata = metadata
        observer = self.post_inference_observer
        if observer is None:
            return {"status": "not-configured"}
        callback = getattr(observer, "observe_snapshot", None)
        if not callable(callback):
            callback = observer if callable(observer) else None
        if not callable(callback):
            return {"status": "invalid-observer"}
        try:
            return dict(callback(snapshot) or {})
        except Exception as error:  # noqa: BLE001 - feedback audit cannot invalidate a verified generation.
            return {"status": "error", "reason": str(error)[:180]}

    def shared_premise_inline_retry_count(self) -> int:
        # A production worker gets one cheap retry for a coordinator hand-off.
        # Unit-level callers that do not provide runtime settings stay
        # deterministic and do not sleep.
        fallback = 1 if self.settings else 0
        return _int_setting(
            self.settings,
            "reasoningEngineSharedPremiseInlineRetryCount",
            fallback,
            0,
            2,
        )

    def shared_premise_inline_retry_max_seconds(self) -> int:
        return _int_setting(
            self.settings,
            "reasoningEngineSharedPremiseInlineRetryMaxSeconds",
            2,
            0,
            5,
        )

    @staticmethod
    def shared_premise_retryable(payload: Mapping[str, object]) -> bool:
        values = dict(payload or {})
        if not bool(values.get("retryable")):
            return False
        status = str(values.get("status") or "").strip().lower()
        reason_code = str(values.get("reasonCode") or "").strip().lower()
        failure_stage = str(values.get("failureStage") or "").strip().lower()
        return bool(
            status in {
                "shared-premise-projection-failed",
                "shared-premise-inference-incomplete",
                "shared-premise-preparation-error",
            }
            or reason_code in {
                "deferred-projection-coordinator",
                "deferred-inference-write-lease",
                "shared-premise-projection-failed",
            }
            or failure_stage in {
                "shared-premise-projection",
                "shared-premise-inference",
            }
        )

    def prepare_shared_premises(
        self,
        premise_builder,
        snapshot,
        request: IndependentReasoningRequest,
        reasoning_context: Mapping[str, object],
        progress,
    ) -> Dict[str, object]:
        attempts = []
        retry_count = self.shared_premise_inline_retry_count()
        for attempt in range(retry_count + 1):
            try:
                result = dict(
                    premise_builder(
                        snapshot,
                        target_symbols=list(request.symbols),
                        reasoning_context=dict(reasoning_context or {}),
                        progress_callback=progress,
                    ) or {}
                )
            except Exception as error:  # noqa: BLE001 - preserve the last usable generation.
                result = {
                    "status": "shared-premise-preparation-error",
                    "ready": False,
                    "retryable": True,
                    "failureStage": "shared-premise-projection",
                    "reason": str(error)[:240],
                }
            attempts.append({
                "attempt": attempt + 1,
                "status": str(result.get("status") or "unknown"),
                "ready": bool(result.get("ready")),
                "reasonCode": str(result.get("reasonCode") or ""),
            })
            if bool(result.get("ready")) or not self.shared_premise_retryable(result):
                result["preparationAttempts"] = attempts
                return result
            if attempt >= retry_count:
                break
            requested_wait = int(result.get("recommendedRetryAfterSeconds") or 1)
            delay = min(requested_wait, self.shared_premise_inline_retry_max_seconds())
            progress(
                "shared_premise.retry",
                {
                    "attempt": attempt + 2,
                    "previousStatus": str(result.get("status") or ""),
                    "delaySeconds": delay,
                },
            )
            if delay > 0:
                self.sleep(delay)
        result["preparationAttempts"] = attempts
        return result

    def execute(self, request: IndependentReasoningRequest, snapshots, progress_callback=None):
        results = {}
        publication_receipts = []
        publication_elapsed_ms = 0
        direct_shared_premise_count = 0
        for snapshot in snapshots or []:
            account_id = str(getattr(snapshot, "account_id", "") or "")

            def progress(stage: str, payload: Dict[str, object] = None) -> None:
                if callable(progress_callback):
                    progress_callback(stage, {"accountId": account_id, **dict(payload or {})})

            reasoning_context = dict(request.context)
            reuse_proof = {"status": "not-configured", "reuseEligible": False}
            reusable_projection = {"status": "not-configured", "reuseEligible": False}
            premise_proof = {}
            partitioned_reader = getattr(
                self.projection_recorder,
                "world_partitioned_reasoning_enabled",
                None,
            )
            current_state_reader = getattr(
                self.projection_recorder,
                "incremental_current_state_reasoning_enabled",
                None,
            )
            current_state_mode = bool(
                callable(current_state_reader) and current_state_reader()
            )
            partitioned_mode = bool(
                callable(partitioned_reader) and partitioned_reader()
            )
            if current_state_mode:
                reasoning_context["reasoningExecutionMode"] = (
                    "incremental-current-state-one-pass-v1"
                )
                try:
                    shard_count = int(float(
                        self.settings.get("ontologyStoreLogicalShardCount") or 1
                    ))
                except (TypeError, ValueError):
                    shard_count = 1
                reasoning_context["ontologyStoreRoute"] = ontology_store_route(
                    request.symbols,
                    account_id=account_id,
                    shard_count=shard_count,
                ).to_dict()
            if partitioned_mode:
                premise_builder = getattr(
                    self.projection_recorder,
                    "prepare_shared_premises",
                    None,
                )
                premise_proof = self.prepare_shared_premises(
                    premise_builder,
                    snapshot,
                    request,
                    reasoning_context,
                    progress,
                ) if callable(premise_builder) else {
                        "status": "shared-premise-builder-unavailable",
                        "ready": False,
                        "retryable": False,
                    }
                if not bool(premise_proof.get("ready")):
                    evaluated_symbols = list(
                        premise_proof.get("evaluatedSymbols") or []
                    )
                    not_evaluated_symbols = list(
                        premise_proof.get("notEvaluatedSymbols")
                        or sorted(set(request.symbols) - set(evaluated_symbols))
                    )
                    result = {
                        "saved": False,
                        "status": str(
                            premise_proof.get("status")
                            or "shared-premise-not-ready"
                        ),
                        "reason": str(
                            premise_proof.get("reason")
                            or "SharedPremiseWorld must complete before account inference."
                        )[:240],
                        "reasonCode": str(
                            premise_proof.get("reasonCode")
                            or premise_proof.get("status")
                            or "shared-premise-not-ready"
                        )[:96],
                        "failureStage": str(
                            premise_proof.get("failureStage")
                            or "shared-premise-projection"
                        )[:96],
                        "retryable": bool(premise_proof.get("retryable", True)),
                        "recommendedRetryAfterSeconds": int(
                            premise_proof.get("recommendedRetryAfterSeconds") or 10
                        ),
                        "preservedActiveGeneration": True,
                        "worldPartitionedReasoning": premise_proof,
                        "sharedInferenceExecution": {
                            "status": "shared-premise-not-ready",
                            "requestedSymbols": list(request.symbols),
                            "evaluatedSymbols": evaluated_symbols,
                            "notEvaluatedSymbols": not_evaluated_symbols,
                            "targetCoverageComplete": False,
                        },
                    }
                    snapshot.metadata.setdefault("ontology", {})["projection"] = result
                    results[account_id] = result
                    progress(
                        "ontology_projection.shared_premise_blocked",
                        {"status": result["status"]},
                    )
                    continue
                reasoning_context["sharedPremiseProof"] = premise_proof
                reuse_proof = {
                    "status": "ready-direct-shared-premise-world",
                    "reuseEligible": True,
                    "symbols": dict(premise_proof.get("symbols") or {}),
                    "targetSymbols": list(request.symbols),
                    "marketRuleCatalogIds": list(premise_proof.get("sharedRuleIds") or []),
                    "matchedMarketRuleIds": sorted({
                        str(trace.get("ruleId") or "")
                        for trace in premise_proof.get("traces") or []
                        if isinstance(trace, dict) and str(trace.get("ruleId") or "")
                    }),
                }
            elif self.shared_inference_service is not None:
                reuse_reader = getattr(
                    self.shared_inference_service,
                    "reusable_portfolio_projection",
                    None,
                )
                if callable(reuse_reader):
                    try:
                        reusable_projection = dict(
                            reuse_reader(
                                reasoning_context,
                                request.symbols,
                                snapshot,
                            ) or {}
                        )
                    except Exception as error:
                        reusable_projection = {
                            "status": "error",
                            "reuseEligible": False,
                            "reason": str(error)[:180],
                        }
                if bool(reusable_projection.get("reuseEligible")):
                    result = dict(reusable_projection.get("projection") or {})
                    result["sharedInferenceExecution"] = {
                        "reuseProofStatus": "ready",
                        "reuseEligible": True,
                        "portfolioProjectionReused": True,
                        "publicationStatus": "not-required-existing-head",
                        "publishedSharedSymbolCount": 0,
                    }
                    result["hypothesisLifecycle"] = self.observe_projection_result(
                        snapshot,
                        result,
                    )
                    results[account_id] = result
                    progress(
                        "ontology_projection.reused_exact_inference",
                        {
                            "status": "ready",
                            "targetSymbolCount": len(request.symbols),
                        },
                    )
                    continue
                try:
                    reuse_proof = dict(
                        self.shared_inference_service.execution_reuse_proof(
                            reasoning_context,
                            request.symbols,
                            snapshot=snapshot,
                        ) or {}
                    )
                except Exception as error:
                    reuse_proof = {
                        "status": "error",
                        "reuseEligible": False,
                        "reason": str(error)[:180],
                    }
            if bool(reuse_proof.get("reuseEligible")) and not partitioned_mode:
                reasoning_context["sharedInferenceReuseProof"] = reuse_proof

            recorder = self.projection_recorder.record_snapshot
            parameters = inspect.signature(recorder).parameters
            kwargs = {
                "target_symbols": list(request.symbols),
                "reasoning_context": reasoning_context,
            }
            if "progress_callback" in parameters:
                kwargs["progress_callback"] = progress
            try:
                result = dict(recorder(snapshot, **kwargs) or {})
            except Exception as error:  # noqa: BLE001 - the worker applies bounded retry policy.
                result = {
                    "saved": False,
                    "status": "error",
                    "reason": str(error)[:240],
                    "retryable": True,
                    "recommendedRetryAfterSeconds": 15,
                }
                snapshot.metadata.setdefault("ontology", {})["projection"] = result
            if partitioned_mode and bool(premise_proof.get("ready")):
                result = attach_shared_premise_evidence(result, premise_proof)
                direct_shared_premise_count += 1
            elif bool(reuse_proof.get("reuseEligible")) and self.shared_inference_service is not None:
                evidence_composer = getattr(
                    self.shared_inference_service,
                    "attach_shared_market_evidence",
                    None,
                )
                if callable(evidence_composer):
                    result = dict(evidence_composer(result, reuse_proof) or result)
            result["hypothesisLifecycle"] = self.observe_projection_result(snapshot, result)
            if current_state_mode:
                compiled_execution = result.get("graphStore") == "compiled-rulebox"
                result["reasoningExecution"] = {
                    "mode": "compiled-rulebox-one-pass-v1" if compiled_execution else "incremental-current-state-one-pass-v1",
                    "sharedPremiseCriticalPath": False,
                    "typedbProjectionCount": 0 if compiled_execution else 1,
                    **({"compiledProjectionCount": 1} if compiled_execution else {}),
                    "factSliceProjection": True,
                    "sharedResultReuseEligible": bool(
                        reuse_proof.get("reuseEligible")
                    ),
                    "storeRoute": dict(
                        reasoning_context.get("ontologyStoreRoute") or {}
                    ),
                }
            results[account_id] = result
            if partitioned_mode:
                premise_selection = (
                    dict(premise_proof.get("ruleSelectionProof") or {})
                    if isinstance(premise_proof.get("ruleSelectionProof"), Mapping)
                    else {}
                )
                premise_slot_write = (
                    dict(premise_proof.get("resultSlotWrite") or {})
                    if isinstance(premise_proof.get("resultSlotWrite"), Mapping)
                    else {}
                )
                result["sharedInferenceExecution"] = {
                    "status": "direct-shared-premise-world",
                    "reuseProofStatus": str(reuse_proof.get("status") or ""),
                    "reuseEligible": bool(reuse_proof.get("reuseEligible")),
                    "publicationStatus": "not-required",
                    "portfolioProjectionReused": False,
                    "decisionPathAffected": True,
                    "worldId": str(premise_proof.get("worldId") or ""),
                    "sourceAboxSnapshotId": str(
                        premise_proof.get("sourceAboxSnapshotId") or ""
                    ),
                    "inferenceGenerationId": str(
                        premise_proof.get("inferenceGenerationId") or ""
                    ),
                    "requestedSymbols": list(
                        premise_proof.get("requestedSymbols")
                        or request.symbols
                    ),
                    "evaluatedSymbols": list(
                        premise_proof.get("evaluatedSymbols")
                        or (premise_proof.get("symbols") or {}).keys()
                    ),
                    "notEvaluatedSymbols": list(
                        premise_proof.get("notEvaluatedSymbols") or []
                    ),
                    "targetCoverageComplete": bool(
                        premise_proof.get("targetCoverageComplete", True)
                    ),
                    "generationVector": dict(
                        premise_proof.get("generationVector") or {}
                    ),
                    "ruleSelection": {
                        key: premise_selection.get(key)
                        for key in [
                            "reusable", "proofSource", "reason",
                            "selectionRequested", "selectionApplied",
                            "candidateRuleCount", "executedRuleCount",
                            "deferredRuleCount", "fullRuleCount",
                            "plannedRuleCount", "directChangeCandidateRuleCount",
                            "plannedEvaluationMode", "actualEvaluationMode",
                            "generationReused", "reuseMode",
                            "coverageComplete", "partialCatalogProof",
                            "incompleteSymbols", "coldTargetSymbols",
                        ]
                        if key in premise_selection
                    },
                    "resultSlotWrite": {
                        key: premise_slot_write.get(key)
                        for key in [
                            "status", "saved", "symbolCount",
                            "catalogRuleCount", "slotCount", "reason", "reused",
                        ]
                        if key in premise_slot_write
                    },
                    "runtimeStages": {
                        str(key): int(value)
                        for key, value in dict(
                            premise_proof.get("runtimeStages") or {}
                        ).items()
                        if isinstance(value, (int, float))
                    },
                    "performanceAssessment": dict(
                        premise_proof.get("performanceAssessment") or {}
                    ),
                    "dynamicInferencePreflight": {
                        key: (
                            list(value)
                            if isinstance(value, (list, tuple, set))
                            else value
                        )
                        for key, value in dict(
                            premise_proof.get("dynamicInferencePreflight") or {}
                        ).items()
                        if key in {
                            "version", "status", "route",
                            "sharedWorkRequired", "sharedReuseEligible",
                            "candidateRuleCount", "sharedRuleCount",
                            "exactRevisionMatch", "priorResultSlotsReusable",
                            "reasonCodes", "reuseFallbackReason", "evaluationPlan",
                        }
                    },
                    "modelSignalBridgeExecution": dict(
                        premise_proof.get("modelSignalBridgeExecution") or {}
                    ),
                    "activationLifecycle": dict(
                        premise_proof.get("activationLifecycle") or {}
                    ),
                    "existingInferenceReuseMode": str(
                        premise_proof.get("existingInferenceReuseMode") or ""
                    ),
                }
            elif self.shared_inference_service is not None:
                try:
                    account_publication_started = time.perf_counter()
                    publication = dict(
                        self.shared_inference_service.publish_verified_results(
                            {account_id: result},
                            request.symbols,
                            snapshots=[snapshot],
                            observed_at=request.source_observed_at,
                        ) or {}
                    )
                except Exception as error:
                    publication = {"status": "error", "reason": str(error)[:180]}
                finally:
                    publication_elapsed_ms += int(
                        (time.perf_counter() - account_publication_started) * 1000
                    )
                result["sharedInferenceExecution"] = {
                    "status": (
                        "one-pass-result-published"
                        if current_state_mode
                        else "shared-head-result-published"
                    ),
                    "reuseProofStatus": str(reuse_proof.get("status") or ""),
                    "reuseEligible": bool(reuse_proof.get("reuseEligible")),
                    "publicationStatus": str(publication.get("status") or ""),
                    "publishedSharedSymbolCount": int(
                        publication.get("sharedSymbolCount") or 0
                    ),
                    "portfolioProjectionReused": False,
                }
                if current_state_mode:
                    shared_summary = result.get("sharedInstrumentInference")
                    if isinstance(shared_summary, dict):
                        shared_summary["executionMode"] = (
                            "one-pass-portfolio-world-result-cache"
                        )
                        shared_summary["decisionAuthority"] = (
                            "typedb-portfolio-world-native-inference"
                        )
                publication_receipts.append(publication)
        self.last_shared_publication_ms = publication_elapsed_ms
        if direct_shared_premise_count:
            self.last_shared_publication = {
                "status": "direct-shared-premise-world",
                "publicationCount": 0,
                "directAccountCount": direct_shared_premise_count,
                "decisionPathAffected": True,
            }
        elif publication_receipts:
            self.last_shared_publication = {
                "status": (
                    "error"
                    if any(str(item.get("status") or "").lower() == "error" for item in publication_receipts)
                    else "ready"
                ),
                "publicationCount": len(publication_receipts),
                "snapshotCount": sum(int(item.get("snapshotCount") or 0) for item in publication_receipts),
                "overlayCount": sum(int(item.get("overlayCount") or 0) for item in publication_receipts),
                "headUpdateCount": sum(int(item.get("headUpdateCount") or 0) for item in publication_receipts),
                "sharedSymbolCount": len({
                    symbol
                    for item in publication_receipts
                    for symbol in list(item.get("changedHeadSymbols") or [])
                    + list((item.get("consistencyBySymbol") or {}).keys())
                }),
                "changedHeadSymbols": sorted({
                    str(symbol or "").upper().strip()
                    for item in publication_receipts
                    for symbol in item.get("changedHeadSymbols") or []
                    if str(symbol or "").strip()
                }),
                "decisionPathAffected": False,
            }
        elif any(
            bool((value.get("sharedInferenceExecution") or {}).get("portfolioProjectionReused"))
            for value in results.values()
            if isinstance(value, Mapping)
        ):
            self.last_shared_publication = {
                "status": "reused-existing-head",
                "publicationCount": 0,
                "headUpdateCount": 0,
                "decisionPathAffected": False,
            }
        else:
            self.last_shared_publication = {"status": "not-configured"}
        return results


class V2ReasoningEngine:
    """Concrete independent engine implementation for the V2 deployment."""

    def __init__(
        self,
        descriptor,
        input_assembler: IndependentReasoningInputAssembler,
        inference_executor: ScopedTypeDBInferenceExecutor,
        candidate_builder,
        cycle_recorder=None,
        delivery_authorized_provider=None,
        settings=None,
        release_identity=None,
        reasoning_orchestrator=None,
        shared_inference_service=None,
        ai_insight_handoff_service=None,
        insight_dispatch_service=None,
    ):
        self._descriptor = descriptor
        self.input_assembler = input_assembler
        self.inference_executor = inference_executor
        self.candidate_builder = candidate_builder
        self.cycle_recorder = cycle_recorder
        self.delivery_authorized_provider = delivery_authorized_provider or (lambda: False)
        self.settings = dict(settings or {})
        self._release_identity = dict(release_identity or {})
        self.reasoning_orchestrator = reasoning_orchestrator
        self.shared_inference_service = shared_inference_service
        self.ai_insight_handoff_service = ai_insight_handoff_service
        self.insight_dispatch_service = (
            insight_dispatch_service or ai_insight_handoff_service
        )
        self.last_result = None
        self.results_by_request_id = {}

    def descriptor(self):
        return self._descriptor

    def release_manifest(self) -> Dict[str, object]:
        values = self._descriptor.to_dict()
        return {
            "engineId": values.get("engineId"),
            "engineVersion": values.get("engineVersion"),
            "deploymentId": values.get("deploymentId"),
            "graphStoreBinding": values.get("graphStoreBinding"),
            "timeSeriesBackendId": values.get("timeSeriesBackendId"),
            "releaseBundle": values.get("releaseBundle"),
            "releaseIdentity": dict(self._release_identity),
        }

    def release_identity(self) -> Dict[str, object]:
        return dict(self._release_identity)

    def consume(
        self,
        source_events: Iterable[Mapping[str, object]],
        progress_callback=None,
        input_assembly_scope=None,
    ) -> Dict[str, object]:
        request = independent_reasoning_request(
            self._descriptor.deployment_id,
            source_events,
            self.release_manifest(),
        )
        return self.execute(
            request, progress_callback=progress_callback,
            input_assembly_scope=input_assembly_scope,
        ).to_dict()

    def execute(
        self,
        request: IndependentReasoningRequest,
        force: bool = False,
        progress_callback=None,
        input_assembly_scope=None,
    ) -> IndependentReasoningResult:
        started_at = utc_now_iso()
        started = time.perf_counter()
        stages = {}

        def progress(stage: str, payload: Mapping[str, object] = None) -> None:
            if callable(progress_callback):
                progress_callback(stage, {
                    "requestId": request.request_id,
                    "symbolCount": len(request.symbols),
                    **dict(payload or {}),
                })

        progress("input_assembly.start")
        reasoning_case = (
            self.reasoning_orchestrator.start(request, self._release_identity)
            if self.reasoning_orchestrator is not None
            else None
        )
        input_started = time.perf_counter()
        input_scope = {}
        try:
            source_scope = input_assembly_scope() if callable(input_assembly_scope) else nullcontext()
            with source_scope as input_scope:
                assembled = self.input_assembler.assemble(request)
                prepare = getattr(self.inference_executor, "prepare_inputs", None)
                if assembled.get("status") == "ready" and callable(prepare):
                    preparation_started = time.perf_counter()
                    prepare(request, list(assembled.get("snapshots") or []), progress_callback=progress)
                    stages["inputContextPreparationMs"] = int(
                        (time.perf_counter() - preparation_started) * 1000
                    )
                if isinstance(input_scope, dict):
                    input_scope["nativeInputReady"] = assembled.get("status") == "ready"
        except InputPreparationDeferred as error:
            assembled = {"status": "deferred", "snapshots": [], "preflight": {
                "ready": False, "permanent": False, "status": error.reason_code,
                "retryAfterSeconds": 5, "reason": str(error),
            }}
        # Retained-input waiting is real end-to-end latency, but not repeated
        # source assembly or TypeDB computation. Keep it visible separately.
        stages["preparedInputWriterWaitMs"] = int(
            (input_scope or {}).get("writerWaitMs") or 0
        )
        stages["inputAssemblyMs"] = max(0, int(
            (time.perf_counter() - input_started) * 1000
        ) - stages["preparedInputWriterWaitMs"] - stages.get("inputContextPreparationMs", 0))
        stages.update(assembled.get("inputTimingsMs") or {})
        progress(
            "input_assembly.completed",
            {"durationMs": stages["inputAssemblyMs"], "status": assembled.get("status"),
             **(assembled.get("inputTimingsMs") or {})},
        )
        preflight = dict(assembled.get("preflight") or {})
        if assembled.get("status") != "ready":
            preflight_status = str(preflight.get("status") or "input-not-ready")
            permanent = bool(preflight.get("permanent"))
            result_status = (
                "excluded"
                if permanent and preflight_status == "no-affected-account"
                else "rejected"
                if permanent
                else "deferred"
            )
            if reasoning_case is not None:
                reasoning_case = self.reasoning_orchestrator.defer(
                    reasoning_case.case_id,
                    str(preflight.get("reason") or "Point-in-time input is not ready."),
                    retryable=not permanent,
                )
            result = IndependentReasoningResult(
                request_id=request.request_id,
                deployment_id=request.deployment_id,
                status=result_status,
                started_at=started_at,
                completed_at=utc_now_iso(),
                duration_ms=int((time.perf_counter() - started) * 1000),
                account_ids=request.account_ids,
                symbols=request.symbols,
                retryable=not permanent,
                retry_after_seconds=int(preflight.get("retryAfterSeconds") or 15),
                reason=str(preflight.get("reason") or "Point-in-time input is not ready."),
                reason_code=preflight_status,
                stage_durations_ms=stages,
                reasoning_case_id=reasoning_case.case_id if reasoning_case else "",
                reasoning_case_stage=reasoning_case.stage if reasoning_case else "",
                reasoning_lane=reasoning_case.fact_delta.lane if reasoning_case else "",
                release_fingerprint=str(self._release_identity.get("releaseFingerprint") or ""),
                validation_cohort_id=str(self._release_identity.get("validationCohortId") or ""),
            )
            return self.remember(result)

        snapshots = list(assembled.get("snapshots") or [])
        if reasoning_case is not None:
            reasoning_case = self.reasoning_orchestrator.input_ready(reasoning_case.case_id)
        projection_started = time.perf_counter()
        progress("projection_and_inference.start", {"accountCount": len(snapshots)})
        inference_execute = self.inference_executor.execute
        inference_parameters = inspect.signature(inference_execute).parameters
        inference_kwargs = (
            {"progress_callback": progress}
            if "progress_callback" in inference_parameters
            else {}
        )
        projection_results = inference_execute(request, snapshots, **inference_kwargs)
        projection_total_ms = int((time.perf_counter() - projection_started) * 1000)
        progress(
            "projection_and_inference.completed",
            {"durationMs": projection_total_ms, "accountCount": len(projection_results)},
        )
        # The scoped executor publishes after each successful leader account
        # so following accounts in the same batch can reuse the exact market
        # head. Publishing the whole batch again here previously doubled the
        # MySQL work and advanced equivalent shared heads unnecessarily.
        shared_publication = dict(
            getattr(self.inference_executor, "last_shared_publication", {})
            or {"status": "not-configured"}
        )
        stages["sharedInferencePublicationMs"] = int(
            getattr(self.inference_executor, "last_shared_publication_ms", 0) or 0
        )
        stages["projectionAndInferenceMs"] = max(
            0,
            projection_total_ms - stages["sharedInferencePublicationMs"],
        )
        identities = {
            account_id: projection_inference_identity(value)
            for account_id, value in projection_results.items()
        }
        verified_accounts = [account_id for account_id, value in identities.items() if value["verified"]]
        unchanged_accounts = [
            account_id
            for account_id, value in identities.items()
            if str(value.get("status") or "").lower() in NO_CHANGE_PROJECTION_STATUSES
        ]
        failed_accounts = [
            account_id
            for account_id, value in identities.items()
            if not value["verified"] and account_id not in unchanged_accounts
        ]
        unchanged_only = bool(identities) and len(unchanged_accounts) == len(identities)
        compact_projections = {
            account_id: compact_projection_result(value)
            for account_id, value in projection_results.items()
        }
        coverage_reports = [
            dict((value or {}).get("sharedInferenceExecution") or {})
            for value in projection_results.values()
            if isinstance(value, Mapping)
            and isinstance((value or {}).get("sharedInferenceExecution"), Mapping)
        ]
        coverage_reported = any(
            "evaluatedSymbols" in report for report in coverage_reports
        )
        evaluated_symbols = tuple(sorted({
            str(symbol or "").upper().strip()
            for report in coverage_reports
            for symbol in report.get("evaluatedSymbols") or []
            if str(symbol or "").strip()
        })) if coverage_reported else (
            tuple(request.symbols) if verified_accounts else ()
        )
        not_evaluated_symbols = tuple(sorted(
            set(request.symbols) - set(evaluated_symbols)
        ))
        if reasoning_case is not None and verified_accounts:
            reasoning_case = self.reasoning_orchestrator.inference_completed(
                reasoning_case.case_id,
                identities,
                compact_projections,
                stages["projectionAndInferenceMs"],
            )
        candidate_started = time.perf_counter()
        progress("candidate_build.start")
        candidates = (
            {
                "detected": [],
                "judgmentReady": [],
                "deliveryReady": [],
                "hypothesisCandidates": [],
                "syntheses": [],
            }
            if unchanged_only
            else self.candidate_builder.build(
                request,
                snapshots,
                assembled.get("previousByAccount") or {},
                projection_results,
                force=force,
            )
        )
        stages["candidateBuildMs"] = int((time.perf_counter() - candidate_started) * 1000)
        detected_events = list(candidates.get("detected") or [])
        judgment_ready_events = list(
            candidates.get("judgmentReady")
            or candidates.get("ready")
            or []
        )
        delivery_ready_events = list(
            candidates.get("deliveryReady")
            or judgment_ready_events
        )
        ready_events = judgment_ready_events
        progress(
            "candidate_build.completed",
            {
                "durationMs": stages["candidateBuildMs"],
                "detectedCount": len(detected_events),
                "judgmentReadyCount": len(judgment_ready_events),
                "deliveryCadenceReadyCount": len(delivery_ready_events),
                "hypothesisCandidateCount": len(candidates.get("hypothesisCandidates") or []),
            },
        )
        decision_syntheses = list(candidates.get("syntheses") or [])
        hypothesis_candidates = list(
            candidates.get("hypothesisCandidates") or detected_events
        )
        notification_contract_outcomes = []
        if reasoning_case is not None and verified_accounts:
            reasoning_case = self.reasoning_orchestrator.hypotheses_ready(
                reasoning_case.case_id,
                hypothesis_candidates,
            )
            reasoning_case = self.reasoning_orchestrator.decisions_synthesized(
                reasoning_case.case_id,
                decision_syntheses,
            )
            if candidates.get("notificationContractFailures"):
                notification_contract_outcomes = self.reasoning_orchestrator.record_notification_contract_failures(
                    reasoning_case.case_id, candidates["notificationContractFailures"],
                )
            events_by_symbol = {}
            for event in detected_events:
                symbol = str(getattr(event, "symbol", "") or "").strip().upper()
                if symbol:
                    events_by_symbol.setdefault(symbol, []).append(event)
            ready_observation_symbols = {
                str(getattr(event, "symbol", "") or "").strip().upper()
                for event in ready_events
                if str(getattr(event, "symbol", "") or "").strip()
                and is_typedb_context_observation_notification(
                    getattr(event, "metadata", {}) or {}
                )
            }
            context_observation_symbols = sorted(
                symbol
                for symbol, events in events_by_symbol.items()
                if symbol in ready_observation_symbols
                and events
                and all(
                    is_typedb_context_observation_notification(
                        getattr(event, "metadata", {}) or {}
                    )
                    for event in events
                )
            )
            if context_observation_symbols:
                reasoning_case = self.reasoning_orchestrator.context_observation_validated(
                    reasoning_case.case_id,
                    "TypeDB가 참고용 시장 상태 변화를 검증했으며 투자 행동 판단은 생성하지 않았습니다.",
                    context_observation_symbols,
                )
            ready_review_symbols = {
                str(getattr(event, "symbol", "") or "").strip().upper()
                for event in ready_events
                if str(getattr(event, "symbol", "") or "").strip()
                and typedb_review_observation_contract(
                    getattr(event, "metadata", {}) or {}
                )
            }
            review_observation_symbols = sorted(
                symbol
                for symbol, events in events_by_symbol.items()
                if symbol in ready_review_symbols
                and events
                and all(
                    typedb_review_observation_contract(
                        getattr(event, "metadata", {}) or {}
                    )
                    for event in events
                )
            )
            if review_observation_symbols:
                reasoning_case = self.reasoning_orchestrator.review_observation_validated(
                    reasoning_case.case_id,
                    "TypeDB가 위험·제약 관계를 검증했지만 매매 행동 생성 권한은 부여하지 않았습니다.",
                    review_observation_symbols,
                )
            self.reasoning_orchestrator.attach_case_context(
                reasoning_case.case_id,
                [*detected_events, *ready_events],
            )
        validation_only = bool(request.context.get("validationOnly"))
        delivery_authorized = bool(self.delivery_authorized_provider()) and not validation_only
        delivery_events = []
        ai_handoff_status = "shadow-delivery-blocked"
        insight_dispatch_status = "shadow-delivery-blocked"
        if validation_only:
            ai_handoff_status = "validation-delivery-blocked"
            insight_dispatch_status = "validation-delivery-blocked"
        insight_dispatch_routes = {}
        insight_dispatch_outcomes = ()
        if delivery_authorized and self.insight_dispatch_service is not None:
            for event in ready_events:
                projection = projection_results.get(event.account_id) or {}
                event.metadata = {**(event.metadata or {}), "notificationAnalysisSources": {
                    "accountId": event.account_id, "symbol": str(event.symbol or "").upper(),
                    "worldId": projection.get("worldId") or (projection.get("ontologyWorld") or {}).get("worldId") or "",
                    "sourceEventIds": list(request.source_event_ids), "requestId": request.request_id,
                    "analyzedAt": utc_now_iso()}}
            delivery_started = time.perf_counter()
            dispatch = getattr(self.insight_dispatch_service, "dispatch", None)
            handoff = (
                dispatch(ready_events)
                if callable(dispatch)
                else self.insight_dispatch_service.enqueue(ready_events)
            )
            handoff = dict(handoff or {})
            delivery_events = list(handoff.get("queuedEvents") or [])
            insight_dispatch_status = str(handoff.get("status") or "web-only")
            insight_dispatch_routes = dict(handoff.get("routeCounts") or {})
            persisted_dispatch_outcomes = [
                *(handoff.get("outcomes") or []),
                *(handoff.get("typedbCompanionOutcomes") or []),
            ]
            insight_dispatch_outcomes = tuple({key: row[key] for key in (
                "status", "route", "symbol", "subjectCaseId", "requestId", "reason", "reasonCode", "semanticReasonCode", "semanticReason",
                "existing", "refreshRequired", "companionOfRoute", "queued", "notificationJobId",
            ) if key in row} for row in persisted_dispatch_outcomes)
            typedb_published_count = int(handoff.get("typedbPublishedCount") or 0)
            ai_queued_count = int(
                handoff.get("aiQueuedCount")
                if handoff.get("aiQueuedCount") is not None
                else handoff.get("queuedCount") or 0
            )
            if typedb_published_count and ai_queued_count:
                ai_handoff_status = "typedb-and-ai-queue-enqueued"
            elif typedb_published_count:
                ai_handoff_status = "typedb-publication-enqueued"
            elif ai_queued_count:
                ai_handoff_status = "ai-insight-queue-enqueued"
            elif ready_events:
                ai_handoff_status = "ai-insight-web-only"
            else:
                ai_handoff_status = "no-decision-candidate"
            stages["aiInsightHandoffMs"] = int(
                (time.perf_counter() - delivery_started) * 1000
            )
            stages["insightDispatchMs"] = stages["aiInsightHandoffMs"]
        elif delivery_authorized and self.cycle_recorder is not None:
            delivery_started = time.perf_counter()
            cycle = self.cycle_recorder.record_cycle(
                [str(getattr(snapshot, "account_id", "") or "") for snapshot in snapshots],
                snapshots,
                ready_events,
                dry_run=False,
                source_snapshot_replay=True,
            )
            delivery_events = list(getattr(cycle, "delivered_events", None) or ready_events)
            if int(getattr(cycle, "queued", 0) or 0):
                ai_handoff_status = "notification-queue-enqueued"
                insight_dispatch_status = "legacy-notification-queued"
            elif ready_events:
                ai_handoff_status = "notification-admission-suppressed"
                insight_dispatch_status = "legacy-notification-suppressed"
            else:
                ai_handoff_status = "no-delivery-candidate"
                insight_dispatch_status = "no-decision-candidate"
            stages["deliveryHandoffMs"] = int((time.perf_counter() - delivery_started) * 1000)
        elif delivery_authorized:
            ai_handoff_status = "delivery-recorder-unavailable"
            insight_dispatch_status = "delivery-recorder-unavailable"

        if notification_contract_outcomes:
            insight_dispatch_outcomes = (*insight_dispatch_outcomes, *notification_contract_outcomes)
            insight_dispatch_routes["INVALID"] = insight_dispatch_routes.get("INVALID", 0) + len(notification_contract_outcomes)
            if delivery_authorized and not delivery_events:
                insight_dispatch_status = "invalid-notification-contract"

        retry_policies = {
            account_id: projection_retry_policy(projection_results.get(account_id))
            for account_id in failed_accounts
        }
        retryable = any(bool(policy.get("retryable")) for policy in retry_policies.values())
        retry_after = max([
            int(policy.get("retryAfterSeconds") or 0)
            for policy in retry_policies.values()
        ] or [0])
        reason_code = str(next(
            (
                retry_policies.get(account_id, {}).get("reasonCode")
                for account_id in failed_accounts
                if retry_policies.get(account_id, {}).get("reasonCode")
            ),
            "",
        ))
        status = (
            "excluded"
            if unchanged_only
            else "ok"
            if verified_accounts and not failed_accounts
            else "deferred"
            if retryable
            else "partial"
            if verified_accounts
            else "blocked"
        )
        if status == "excluded" and unchanged_only:
            reason = "The verified source is already represented by the active scoped Manifest."
            reason_code = "unchanged-scoped-manifest"
        elif status == "ok":
            reason = "Independent V2 TypeDB inference completed."
            if notification_contract_outcomes:
                reason = "TypeDB inference completed, but notification contract validation failed."
                reason_code = "notification-contract-invalid"
        elif status == "partial":
            reason = "Independent V2 completed only part of the requested account scope."
        else:
            reason = str(next(
                (
                    retry_policies.get(account_id, {}).get("reason")
                    or (projection_results.get(account_id) or {}).get("reason")
                    for account_id in failed_accounts
                    if retry_policies.get(account_id, {}).get("reason")
                    or (projection_results.get(account_id) or {}).get("reason")
                ),
                "Independent V2 TypeDB inference is not ready.",
            ))
        if reasoning_case is not None:
            if unchanged_only:
                reasoning_case = self.reasoning_orchestrator.complete_without_ai(
                    reasoning_case.case_id,
                    "현재 검증 스냅샷이 활성 그래프와 동일해 새 판단이나 알림을 만들지 않았습니다.",
                    source="typedb-unchanged-scope",
                )
            elif not verified_accounts:
                reasoning_case = self.reasoning_orchestrator.defer(
                    reasoning_case.case_id,
                    reason,
                    retryable=retryable,
                )
            elif (
                not delivery_authorized
                or not ready_events
                or ai_handoff_status not in {
                    "notification-queue-enqueued",
                    "ai-insight-queue-enqueued",
                    "typedb-publication-enqueued",
                    "typedb-and-ai-queue-enqueued",
                }
            ):
                if not delivery_authorized:
                    completion_reason = "현재 v2 배포는 알림 발송 권한이 없어 TypeDB 판단까지만 완료했습니다."
                    completion_source = "typedb-shadow"
                elif not ready_events and notification_contract_outcomes:
                    completion_reason = "TypeDB 관리 판단은 생성됐지만 알림 계약 연결에 오류가 있어 운영 확인 대상으로 남겼습니다."
                    completion_source = "typedb-notification-contract-invalid"
                elif not ready_events:
                    completion_reason = "새롭거나 중요한 판단 변화가 없어 AI 판단 요청을 생성하지 않았습니다."
                    completion_source = "typedb-no-material-change"
                elif ai_handoff_status == "ai-insight-web-only":
                    completion_reason = "현재 후보는 행동 권한이나 직전 판단 대비 새 가치가 부족해 AI 요청과 푸시 없이 웹 이력으로 완료했습니다."
                    completion_source = "typedb-ai-insight-web-only"
                elif ai_handoff_status == "notification-admission-suppressed":
                    completion_reason = "알림 발송 정책이 현재 후보를 억제해 새 푸시를 만들지 않았습니다."
                    completion_source = "typedb-notification-admission-suppressed"
                else:
                    completion_reason = "반복·쿨다운·발송 정책을 통과한 새 알림이 없어 AI 판단 요청을 생성하지 않았습니다."
                    completion_source = "typedb-delivery-suppressed"
                reasoning_case = self.reasoning_orchestrator.complete_without_ai(
                    reasoning_case.case_id,
                    completion_reason,
                    source=completion_source,
                )
            else:
                completion_reason = (
                    "TypeDB 관찰 발행과 AI 판단 전달을 각각의 독립 처리 경계로 넘겼습니다."
                    if ai_handoff_status == "typedb-and-ai-queue-enqueued"
                    else "TypeDB 관찰을 AI 없이 독립 알림 발행 경계로 넘겼습니다."
                    if ai_handoff_status == "typedb-publication-enqueued"
                    else "종목별 TypeDB 판단 케이스가 독립 AI 인사이트 처리 경계로 전달됐습니다."
                )
                reasoning_case = self.reasoning_orchestrator.batch_handoff_completed(
                    reasoning_case.case_id,
                    completion_reason,
                )
        source_ids = tuple(
            value["sourceAboxSnapshotId"] for value in identities.values()
            if value["sourceAboxSnapshotId"]
        )
        generation_ids = tuple(
            value["inferenceGenerationId"] for value in identities.values()
            if value["inferenceGenerationId"]
        )
        result = IndependentReasoningResult(
            request_id=request.request_id,
            deployment_id=request.deployment_id,
            status=status,
            started_at=started_at,
            completed_at=utc_now_iso(),
            duration_ms=int((time.perf_counter() - started) * 1000),
            account_ids=tuple(str(getattr(snapshot, "account_id", "") or "") for snapshot in snapshots),
            symbols=request.symbols,
            evaluated_symbols=evaluated_symbols,
            not_evaluated_symbols=not_evaluated_symbols,
            source_abox_snapshot_ids=source_ids,
            inference_generation_ids=generation_ids,
            projection_results=compact_projections,
            candidate_events=tuple(alert_event_payload(event) for event in detected_events),
            decision_syntheses=tuple(
                item.to_dict() if hasattr(item, "to_dict") else dict(item or {})
                for item in decision_syntheses
            ),
            delivery_events=tuple(alert_event_payload(event) for event in delivery_events),
            delivery_authorized=delivery_authorized,
            ai_handoff_status=ai_handoff_status,
            insight_dispatch_outcomes=insight_dispatch_outcomes,
            insight_dispatch_status=insight_dispatch_status,
            insight_dispatch_routes=insight_dispatch_routes,
            trace_complete=bool(identities) and all(
                value["verified"] and value["sourceAboxSnapshotId"] and value["inferenceGenerationId"]
                for value in identities.values()
            ),
            retryable=retryable,
            retry_after_seconds=max(1, retry_after) if retryable else 0,
            reason=reason,
            reason_code=reason_code,
            stage_durations_ms=stages,
            reasoning_case_id=reasoning_case.case_id if reasoning_case else "",
            reasoning_case_stage=reasoning_case.stage if reasoning_case else "",
            reasoning_lane=reasoning_case.fact_delta.lane if reasoning_case else "",
            release_fingerprint=str(self._release_identity.get("releaseFingerprint") or ""),
            validation_cohort_id=str(self._release_identity.get("validationCohortId") or ""),
            shared_inference=shared_publication,
        )
        return self.remember(result)

    def remember(self, result: IndependentReasoningResult) -> IndependentReasoningResult:
        self.last_result = result
        self.results_by_request_id[result.request_id] = result.to_dict()
        while len(self.results_by_request_id) > 100:
            self.results_by_request_id.pop(next(iter(self.results_by_request_id)))
        return result

    def health(self) -> Dict[str, object]:
        result = self.last_result.to_dict() if self.last_result else {}
        return {
            "status": "ready" if not result or (result.get("status") in {"ok", "partial", "excluded"}
                and not (result.get("insight_dispatch_routes") or {}).get("INVALID")) else "degraded",
            "engineVersion": "v2",
            "independentExecution": True,
            "directSourceEvents": True,
            "monitorRunnerUsed": False,
            "lastResult": result,
        }

    def explain(self, decision_id: str) -> Dict[str, object]:
        return dict(self.results_by_request_id.get(str(decision_id or "")) or {})


class IndependentReasoningJobRunner:
    """Lease direct V2 requests and execute them independently of V1."""

    def __init__(
        self,
        queue,
        engine: V2ReasoningEngine,
        registry,
        settings=None,
        worker_id: str = "",
        event_reader=None,
        execution_guard=None,
        route_reconciler=None,
        deployment_role: str = "configured",
        graph_writer_guard=None,
        background_graph_tasks=None,
        market_observation_completion_recorder=None,
        market_observation_completion_reconciler=None,
        comparison_reconciler=None,
        realtime_activity=None,
        source_refresher=None,
    ):
        import os
        import socket
        import uuid

        self.queue = queue
        self.engine = engine
        self.registry = registry
        self.settings = dict(settings or {})
        self.event_reader = event_reader
        self.execution_guard = execution_guard
        self.route_reconciler = route_reconciler
        self.deployment_role = str(deployment_role or "configured").strip().lower()
        self.graph_writer_guard = graph_writer_guard
        self._input_preparation_released_writer = False
        self.market_observation_completion_recorder = market_observation_completion_recorder
        self.market_observation_completion_reconciler = market_observation_completion_reconciler
        self.comparison_reconciler = comparison_reconciler
        self.realtime_activity = realtime_activity
        self.source_refresher = source_refresher
        self.last_source_refresh = {"status": "not-configured"}
        self._consecutive_source_refresh_deferrals = 0
        self.background_graph_tasks = [
            {
                **dict(task or {}),
                "name": str(dict(task or {}).get("name") or "background-graph-task"),
                "intervalSeconds": max(
                    1,
                    int(dict(task or {}).get("intervalSeconds") or 10),
                ),
            }
            for task in background_graph_tasks or []
            if callable(getattr(dict(task or {}).get("runner"), "run_once", None))
        ]
        self.route_reconciliation = None
        self.route_reconciled_at = 0.0
        self.worker_id = worker_id or (socket.gethostname() + ":" + str(os.getpid()) + ":v2-" + uuid.uuid4().hex[:8])
        self.job_transitions = ClaimedJobTransitions(self.queue, self.worker_id)
        self._shutdown_requested = threading.Event()
        self._shutdown_result: Dict[str, object] = {}
        self._progress_lock = threading.Lock()
        self._current_progress: Dict[str, object] = {}
        self._last_case_expiry_at = 0.0
        self._last_case_expiry: Dict[str, object] = {"status": "not-run", "expiredCount": 0}
        self._last_worker_heartbeat_at = 0.0
        self._worker_heartbeat_lock = threading.Lock()
        self._last_failure_recovery_at = 0.0
        self._last_failure_recovery: Dict[str, object] = {
            "status": "not-run",
            "replayedCount": 0,
        }
        self._background_graph_next_at = {
            task["name"]: 0.0 for task in self.background_graph_tasks
        }
        self._background_graph_cursor = 0
        self._last_background_graph_turn: Dict[str, object] = {"status": "not-run"}
        self._last_market_anchor_reconciliation_at = 0.0
        self._last_market_anchor_reconciliation: Dict[str, object] = {
            "status": "not-run",
            "completedCount": 0,
        }
        self._last_comparison_reconciliation_at = 0.0
        self._last_comparison_reconciliation: Dict[str, object] = {
            "status": "not-run",
            "recordedCount": 0,
        }
        self._queue_preparation_at = 0.0
        self._queue_preparation: Dict[str, object] = {}
        self._consecutive_delivery_turns = 0
        self._consecutive_background_deferrals = 0

    def enabled(self) -> bool:
        return str(self.settings.get("reasoningEngineV2IndependentEnabled") or "1").strip().lower() not in {"0", "false", "no", "off", "disabled"}

    def ensure_candidate_validation_window(self, deployment_id: str) -> Dict[str, object]:
        """Start candidate evidence collection after release and ABox warmup.

        The first successful job in a new graph database builds its full ABox
        manifest and is provisioning work, not steady-state latency evidence.
        Waiting for a later operator command to set this boundary discarded
        successful runs performed between warmup and that command, forcing a
        second validation replay of the same immutable source events.
        """
        if self.deployment_role != "candidate":
            return {"status": "not-candidate"}
        row = dict(self.registry.get(deployment_id) or {})
        health = dict(row.get("health") or {})
        existing = str(health.get("validationStartedAt") or "").strip()
        if existing:
            current_status = str(row.get("status") or "").strip().lower()
            if current_status in {"provisioning", "replaying"}:
                transition = getattr(self.registry, "transition", None)
                if not callable(transition):
                    raise RuntimeError(
                        "Candidate registry cannot recover the provisioning-to-shadow transition."
                    )
                transition(deployment_id, "shadow")
                current_status = "shadow"
            return {
                "status": "already-started",
                "validationStartedAt": existing,
                "deploymentStatus": current_status,
            }
        release = dict(health.get("runtimeOntologyRelease") or {})
        if str(release.get("status") or "").lower() != "ready" or not bool(
            release.get("warmed")
        ):
            return {"status": "release-not-ready"}
        queue = self.queue_summary(deployment_id, include_history=True)
        bootstrap_runs = int(queue.get("successfulRunCount") or 0)
        if bootstrap_runs < 1:
            return {
                "status": "abox-bootstrap-pending",
                "successfulBootstrapRunCount": bootstrap_runs,
            }
        current_status = str(row.get("status") or "").strip().lower()
        if current_status in {"provisioning", "replaying"}:
            transition = getattr(self.registry, "transition", None)
            if not callable(transition):
                raise RuntimeError(
                    "Candidate registry cannot complete the provisioning-to-shadow transition."
                )
            transition(deployment_id, "shadow")
        started_at = utc_now_iso()
        health["validationStartedAt"] = started_at
        health["validationStartSource"] = "candidate-worker-abox-bootstrap-complete"
        self.registry.update_health(deployment_id, health)
        return {
            "status": "started",
            "validationStartedAt": started_at,
            "deploymentStatus": (
                "shadow"
                if current_status in {"provisioning", "replaying"}
                else current_status
            ),
        }

    @staticmethod
    def market_observation_completion_scope(jobs) -> Dict[str, object]:
        event_ids = set()
        account_ids = set()
        symbols = set()
        for job in jobs or []:
            event = dict(job.get("sourceEvent") or {})
            if bool(dict(event.get("payload") or {}).get("candidateValidationReplay")):
                continue
            scope = market_observation_completion_scope(event)
            event_ids.update(scope["eventIds"])
            account_ids.update(scope["accountIds"])
            symbols.update(scope["symbols"])
        return {
            "eventIds": sorted(event_ids),
            "accountIds": sorted(account_ids),
            "symbols": sorted(symbols),
        }

    def record_market_observation_completions(self, jobs) -> Dict[str, object]:
        scope = self.market_observation_completion_scope(jobs)
        if not scope["eventIds"]:
            return {"status": "not-required", "completedCount": 0, **scope}
        if not callable(self.market_observation_completion_recorder):
            return {"status": "not-configured", "completedCount": 0, **scope}
        try:
            result = dict(self.market_observation_completion_recorder(
                scope["eventIds"],
                account_ids=scope["accountIds"],
                symbols=scope["symbols"],
            ) or {})
            return {**scope, **result}
        except Exception as error:  # Anchor repair must not invalidate verified inference.
            return {
                "status": "error",
                "completedCount": 0,
                "reason": str(error)[:180],
                **scope,
            }

    def reconcile_market_observation_completions(self) -> Dict[str, object]:
        interval = _int_setting(
            self.settings,
            "marketObservationReasoningAnchorReconcileSeconds",
            60,
            10,
            3600,
        )
        now_monotonic = time.monotonic()
        if (
            self._last_market_anchor_reconciliation_at
            and now_monotonic - self._last_market_anchor_reconciliation_at < interval
        ):
            return dict(self._last_market_anchor_reconciliation)
        self._last_market_anchor_reconciliation_at = now_monotonic
        if not callable(self.market_observation_completion_reconciler):
            self._last_market_anchor_reconciliation = {
                "status": "not-configured",
                "completedCount": 0,
            }
            return dict(self._last_market_anchor_reconciliation)
        try:
            self._last_market_anchor_reconciliation = dict(
                self.market_observation_completion_reconciler() or {}
            )
        except Exception as error:  # Repair is best effort and isolated from inference.
            self._last_market_anchor_reconciliation = {
                "status": "error",
                "completedCount": 0,
                "reason": str(error)[:180],
            }
        return dict(self._last_market_anchor_reconciliation)

    def reconcile_engine_comparisons(
        self,
        source_event_ids=None,
        force: bool = False,
    ) -> Dict[str, object]:
        selected = sorted({
            str(value or "").strip()
            for value in source_event_ids or []
            if str(value or "").strip()
        })
        interval = _int_setting(
            self.settings,
            "reasoningEngineV2ComparisonReconcileSeconds",
            30,
            5,
            3600,
        )
        now_monotonic = time.monotonic()
        if (
            not force
            and not selected
            and self._last_comparison_reconciliation_at
            and now_monotonic - self._last_comparison_reconciliation_at < interval
        ):
            return dict(self._last_comparison_reconciliation)
        self._last_comparison_reconciliation_at = now_monotonic
        if not callable(self.comparison_reconciler):
            self._last_comparison_reconciliation = {
                "status": "not-configured",
                "recordedCount": 0,
            }
            return dict(self._last_comparison_reconciliation)
        try:
            self._last_comparison_reconciliation = dict(
                self.comparison_reconciler(
                    source_event_ids=selected or None,
                    limit=max(20, len(selected)),
                )
                or {}
            )
        except Exception as error:  # Comparison must never invalidate completed inference.
            self._last_comparison_reconciliation = {
                "status": "error",
                "recordedCount": 0,
                "reason": str(error)[:220],
            }
        return dict(self._last_comparison_reconciliation)

    def refresh_market_source(self, lane_hint: str) -> bool:
        """Prioritize ready realtime work while reserving a turn for new quotes."""
        if lane_hint == "REALTIME" and self._consecutive_source_refresh_deferrals < 2:
            self._consecutive_source_refresh_deferrals += 1
            self.last_source_refresh = {"status": "deferred-ready-realtime"}
            return False
        deferred_turns = self._consecutive_source_refresh_deferrals
        self._consecutive_source_refresh_deferrals = 0
        try:
            self.last_source_refresh = self.source_refresher()
        except Exception as error:
            # Durable quotes remain available for retry, and current claims
            # can progress even when preparing the next snapshot fails.
            self.last_source_refresh = {"status": "retry", "reason": str(error)[:240]}
        status = self.last_source_refresh.get("status")
        if status in {"committed", "retry"}:
            import logging
            logging.getLogger(__name__).warning(
                "market-source-refresh %s",
                {**self.last_source_refresh, "deferredRealtimeTurns": deferred_turns},
            )
        return status != "not-due"

    def run_once(self) -> Dict[str, object]:
        preparation = self.prepare_queue_turn()
        if preparation.get("status") != "ready":
            if getattr(self, "_queued_candidate_wait_started", None) is not None:
                self.release_graph_writer_ownership()
            self._queued_candidate_wait_started = None
            return preparation
        ownership = self.acquire_graph_writer_ownership()
        if not bool(ownership.get("acquired")):
            if ownership.get("status") in {"held-by-other-process", "delivery-waiting", "granted-turn-reserved"}:
                self.reserve_waiting_candidate_turn()
            return {
                **self.graph_writer_deferred_result(ownership),
                "queuePreparation": preparation,
            }
        try:
            self._queued_candidate_wait_started = None
            self._input_preparation_released_writer = False
            result = self._run_once(preparation)
            if callable(self.source_refresher):
                result["marketSourceRefresh"] = dict(self.last_source_refresh)
            if not self._input_preparation_released_writer:
                self.record_graph_writer_result(result)
            return result
        finally:
            self.release_graph_writer_ownership()
            self.publish_released_writer_state()

    def reserve_waiting_candidate_turn(self):
        """Ready work must eventually reach its short claim/preparation turn."""
        if self.deployment_role != "candidate":
            return
        reserve = getattr(self.graph_writer_guard, "reserve_next_turn", None)
        probe = getattr(type(self.queue), "next_lane", None)
        if not callable(reserve) or not callable(probe):
            return
        try:
            ready_lane = probe(self.queue, self.engine.descriptor().deployment_id)
        except Exception:
            ready_lane = None
        if not ready_lane:
            self.release_graph_writer_ownership()
            self._queued_candidate_wait_started = None
            return
        now = time.monotonic()
        started = getattr(self, "_queued_candidate_wait_started", None)
        if started is None:
            self._queued_candidate_wait_started = now
        elif now - started >= 10:
            reserve()

    def run_watch_turn(self) -> Dict[str, object]:
        """Run one live reasoning turn under a short-lived graph writer lock.

        A watch process is intentionally long-lived, but TypeDB writes are not.
        Queue repair and comparison use MySQL, so they run before acquiring
        the physical TypeDB writer. Background projection takes a separate
        lease after inference settles; it never extends an inference lease.
        """

        result = self.run_once()
        if result.get("reasonCode") == "typedb-graph-writer-owned":
            self._last_background_graph_turn = {
                key: value for key, value in result.items() if key != "queuePreparation"
            }
        if (
            result.get("status") not in {"disabled", "inactive-control-binding"}
            and result.get("reasonCode") != "typedb-graph-writer-owned"
            and not result.get("graphWriterBackoff")
            and self.background_graph_tasks
            and not self.defer_background_for_ready_delivery(result)
        ):
            ownership = self.acquire_graph_writer_ownership()
            if ownership.get("acquired"):
                try:
                    self.run_background_graph_turn()
                finally:
                    self.release_graph_writer_ownership()
                    self.publish_released_writer_state()
            else:
                self._last_background_graph_turn = self.graph_writer_deferred_result(ownership)
        return result

    def defer_background_for_ready_delivery(self, result) -> bool:
        """Give ready delivery two turns, then retain background progress.

        next_lane uses the normal source/availability filters without claiming
        work. A source-blocked queue therefore still receives world repair
        immediately. This changes scheduling only, never graph authority.
        """
        probe = getattr(type(self.queue), "next_lane", None)
        eligible = (
            self.deployment_role in {"delivery", "active"}
            and result.get("status") == "completed" and result.get("processedCount")
            and not result.get("retryAfterSeconds")
            and not dict(result.get("result") or {}).get("retryable")
        )
        if eligible and self._consecutive_background_deferrals < 2 and callable(probe):
            try:
                lane = probe(self.queue, self.engine.descriptor().deployment_id)
            except Exception:
                lane = None
            if lane:
                self._consecutive_background_deferrals += 1
                self._last_background_graph_turn = {
                    "status": "deferred-ready-delivery", "nextLane": str(lane),
                    "consecutiveDeferrals": self._consecutive_background_deferrals,
                }
                return True
        self._consecutive_background_deferrals = 0
        return False

    def publish_released_writer_state(self) -> None:
        if getattr(self, "_last_published_graph_writer_acquired", False):
            self.publish_worker_heartbeat(
                self.engine.descriptor().deployment_id,
                force=True,
            )

    def prepare_queue_turn(self) -> Dict[str, object]:
        """Maintain durable ingress even while another process owns TypeDB.

        No claims or TypeDB writes are allowed here. Bound repeat maintenance
        during writer contention to the existing heartbeat cadence.
        """
        if not self.enabled():
            return {"status": "disabled", "processedCount": 0}
        descriptor = self.engine.descriptor()
        control_binding = self.control_binding_status(descriptor.deployment_id)
        if not control_binding.get("selected"):
            return {
                "status": "inactive-control-binding",
                "processedCount": 0,
                "deploymentId": descriptor.deployment_id,
                "workerRole": self.deployment_role,
                "controlBinding": control_binding,
            }
        self.publish_worker_heartbeat(descriptor.deployment_id)
        now = time.monotonic()
        interval = _int_setting(self.settings, "reasoningEngineV2HeartbeatSeconds", 15, 5, 30)
        if (
            self._queue_preparation.get("deploymentId") == descriptor.deployment_id
            and now - self._queue_preparation_at < interval
        ):
            return dict(self._queue_preparation)
        preparation = {
            "status": "ready",
            "deploymentId": descriptor.deployment_id,
            "candidateValidationWindow": self.ensure_candidate_validation_window(descriptor.deployment_id),
            "marketObservationAnchorReconciliation": self.reconcile_market_observation_completions(),
            "reasoningCaseExpiry": self.expire_stale_reasoning_cases(),
            "routeReconciliation": self.reconcile_ingress_route(),
            "engineComparisonReconciliation": self.reconcile_engine_comparisons(),
            "leaseRecovery": self.recover_dead_local_leases(descriptor.deployment_id),
            "repairedIngressCount": self.repair_ingress(descriptor.deployment_id),
            "failureRecovery": self.recover_transient_failures(descriptor.deployment_id),
            "staleObservationCleanup": self.supersede_stale_observations(descriptor.deployment_id),
            "backlogCompaction": self.compact_backlog(descriptor.deployment_id),
        }
        self._queue_preparation = preparation
        self._queue_preparation_at = time.monotonic()
        return dict(preparation)

    def _run_once(self, preparation=None) -> Dict[str, object]:
        preparation = dict(preparation or self.prepare_queue_turn())
        if preparation.get("status") != "ready":
            return preparation
        descriptor = self.engine.descriptor()
        # Control pointers may change while queue maintenance or writer
        # acquisition runs. Recheck before claiming any executable work.
        control_binding = self.control_binding_status(descriptor.deployment_id)
        if not control_binding.get("selected"):
            return {
                "status": "inactive-control-binding",
                "processedCount": 0,
                "deploymentId": descriptor.deployment_id,
                "workerRole": self.deployment_role,
                "controlBinding": control_binding,
            }
        validation_window = preparation["candidateValidationWindow"]
        market_anchor_reconciliation = preparation["marketObservationAnchorReconciliation"]
        case_expiry = preparation["reasoningCaseExpiry"]
        route_reconciliation = preparation["routeReconciliation"]
        comparison_reconciliation = preparation["engineComparisonReconciliation"]
        lease_recovery = preparation["leaseRecovery"]
        repaired = preparation["repairedIngressCount"]
        stale_observations = preparation["staleObservationCleanup"]
        backlog_compaction = preparation["backlogCompaction"]
        guard = self.execution_readiness()
        if not bool(guard.get("ready", True)):
            health = dict((self.registry.get(descriptor.deployment_id) or {}).get("health") or {})
            health.update({
                "status": "deferred",
                "independentExecution": True,
                "directSourceEvents": True,
                "monitorRunnerUsed": False,
                "lastRunAt": utc_now_iso(),
                "executionGuard": guard,
                "queue": self.queue_summary(descriptor.deployment_id),
            })
            self.registry.update_health(descriptor.deployment_id, health)
            return {
                "status": "deferred",
                "processedCount": 0,
                "retryable": True,
                "retryAfterSeconds": int(guard.get("retryAfterSeconds") or 30),
                "reason": str(
                    guard.get("reason")
                    or "The V2 TypeDB execution boundary is temporarily unavailable."
                )[:300],
                "executionGuard": guard,
                "repairedIngressCount": repaired,
                "leaseRecovery": lease_recovery,
                "backlogCompaction": backlog_compaction,
                "staleObservationCleanup": stale_observations,
                "queue": health["queue"],
                "routeReconciliation": route_reconciliation,
                "reasoningCaseExpiry": case_expiry,
                "marketObservationAnchorReconciliation": market_anchor_reconciliation,
                "candidateValidationWindow": validation_window,
                "engineComparisonReconciliation": comparison_reconciliation,
            }
        lane_provider = getattr(self.queue, "next_lane", None)
        lane_hint = str(lane_provider(descriptor.deployment_id) or "") if callable(lane_provider) else ""
        if callable(self.source_refresher) and self.refresh_market_source(lane_hint):
            # The refresh can commit new work or race a release cutover.
            control_binding = self.control_binding_status(descriptor.deployment_id)
            if not control_binding.get("selected"):
                return {
                    "status": "inactive-control-binding",
                    "processedCount": 0,
                    "deploymentId": descriptor.deployment_id,
                    "workerRole": self.deployment_role,
                    "controlBinding": control_binding,
                }
            if callable(lane_provider):
                lane_hint = str(lane_provider(descriptor.deployment_id) or "")
        claim_limit = (
            self.lane_batch_limit(lane_hint)
            if lane_hint
            else _int_setting(self.settings, "reasoningEngineV2BatchSize", 6, 1, 20)
        )
        if str(validation_window.get("status") or "") == "abox-bootstrap-pending":
            # A new graph database needs one full ABox bootstrap. Keep that
            # provisioning-only execution isolated from steady-state latency
            # evidence and avoid leasing additional validation jobs before the
            # boundary is persisted.
            claim_limit = 1
        claim_kwargs = {
            "limit": claim_limit,
            "lease_seconds": _int_setting(
                self.settings,
                "reasoningEngineV2LeaseSeconds",
                600,
                60,
                3600,
            ),
        }
        if lane_hint and "reasoning_lane" in inspect.signature(self.queue.claim).parameters:
            claim_kwargs["reasoning_lane"] = lane_hint
        jobs = self.queue.claim(
            descriptor.deployment_id,
            self.worker_id,
            **claim_kwargs,
        )
        self.job_transitions.remember(jobs)
        if not jobs:
            return {
                "status": "idle",
                "processedCount": 0,
                "repairedIngressCount": repaired,
                "leaseRecovery": lease_recovery,
                "backlogCompaction": backlog_compaction,
                "staleObservationCleanup": stale_observations,
                "queue": self.queue_summary(descriptor.deployment_id),
                "routeReconciliation": route_reconciliation,
                "reasoningCaseExpiry": case_expiry,
                "marketObservationAnchorReconciliation": market_anchor_reconciliation,
                "candidateValidationWindow": validation_window,
                "engineComparisonReconciliation": comparison_reconciliation,
            }
        runtime_excluded_jobs = []
        runtime_eligible_jobs = []
        exclude = self.job_transitions.method("exclude")
        for job in jobs:
            eligibility = reasoning_job_runtime_eligibility(job)
            if bool(eligibility.get("eligible", True)):
                runtime_eligible_jobs.append(job)
                continue
            runtime_excluded_jobs.append(job)
            if callable(exclude):
                exclude(
                    job["jobId"],
                    {
                        "status": "excluded",
                        "retryable": False,
                        "runtimeSourceEligibility": eligibility,
                    },
                    str(eligibility.get("reason") or "The source fact is no longer current."),
                    str(eligibility.get("reasonCode") or "source-fact-no-longer-current"),
                )
            else:
                self.job_transitions.method("supersede")(
                    job["jobId"],
                    str(
                        eligibility.get("reason")
                        or "The source fact is no longer current."
                    ),
                )
        jobs = runtime_eligible_jobs
        runtime_excluded_job_ids = [job["jobId"] for job in runtime_excluded_jobs]
        if not jobs:
            health = dict((self.registry.get(descriptor.deployment_id) or {}).get("health") or {})
            health.update({
                "status": "ready",
                "lastRunAt": utc_now_iso(),
                "runtimeExcludedJobIds": runtime_excluded_job_ids,
                "queue": self.queue_summary(descriptor.deployment_id),
            })
            health.pop("lastError", None)
            self.registry.update_health(descriptor.deployment_id, health)
            return {
                "status": "excluded",
                "processedCount": len(runtime_excluded_jobs),
                "runtimeExcludedJobCount": len(runtime_excluded_jobs),
                "runtimeExcludedJobIds": runtime_excluded_job_ids,
                "repairedIngressCount": repaired,
                "leaseRecovery": lease_recovery,
                "backlogCompaction": backlog_compaction,
                "staleObservationCleanup": stale_observations,
                "queue": health["queue"],
                "routeReconciliation": route_reconciliation,
                "reasoningCaseExpiry": case_expiry,
                "marketObservationAnchorReconciliation": market_anchor_reconciliation,
            }
        jobs, resharded = self.reshard_oversized_jobs(jobs)
        if not jobs:
            return {
                "status": "resharded" if resharded else "deferred",
                "processedCount": 0,
                "reshardedJobCount": len(resharded),
                "reshardedJobs": resharded,
                "repairedIngressCount": repaired,
                "leaseRecovery": lease_recovery,
                "backlogCompaction": backlog_compaction,
                "staleObservationCleanup": stale_observations,
                "queue": self.queue_summary(descriptor.deployment_id),
                "reasoningCaseExpiry": case_expiry,
            }
        batch_key = self.batch_compatibility_key(jobs[0])
        reasoning_lane = self.reasoning_lane(jobs[0])
        compatible_jobs = [job for job in jobs if self.batch_compatibility_key(job) == batch_key]
        lane_limit = self.lane_batch_limit(reasoning_lane)
        selected_jobs, capacity_deferred_jobs = self.select_native_bounded_jobs(
            compatible_jobs[:lane_limit]
        )
        deferred_jobs = [job for job in jobs if job not in selected_jobs]
        for job in deferred_jobs:
            capacity_deferred = job in capacity_deferred_jobs
            self.job_transitions.method("defer")(
                job["jobId"],
                (
                    "The current V2 micro-batch reached the native TypeDB target-symbol limit."
                    if capacity_deferred
                    else "A different point-in-time boundary owns the current V2 batch."
                ),
                1,
            )
        job_ids = [job["jobId"] for job in selected_jobs]
        try:
            release_provider = getattr(self.engine, "release_identity", None)
            release_identity = dict(release_provider() or {}) if callable(release_provider) else {}
            self.job_transitions.bind_release(job_ids, release_identity, reasoning_lane)
            events = [
                DomainEvent.from_dict(dict(job.get("sourceEvent") or {}))
                for job in selected_jobs
            ]
            stop_heartbeat = threading.Event()
            lease_lost = threading.Event()
            heartbeat = threading.Thread(
                target=self.heartbeat_loop,
                args=(
                    job_ids,
                    stop_heartbeat,
                    lease_lost,
                    descriptor.deployment_id,
                ),
                name="v2-reasoning-heartbeat-" + self.worker_id[-12:],
                daemon=True,
            )
            heartbeat.start()
            try:
                consume = self.engine.consume
                parameters = inspect.signature(consume).parameters
                preparation_kwargs = (
                    {"input_assembly_scope": lambda: self.unlocked_input_assembly(job_ids, lease_lost)}
                    if "input_assembly_scope" in parameters else {}
                )
                activity = self.realtime_activity() if callable(self.realtime_activity) else nullcontext()
                with activity:
                    if "progress_callback" in parameters:
                        result = consume(events, progress_callback=self.record_progress, **preparation_kwargs)
                    else:
                        result = consume(events, **preparation_kwargs)
            finally:
                stop_heartbeat.set()
                heartbeat.join(timeout=max(1, self.heartbeat_seconds() + 1))
            if lease_lost.is_set():
                raise RuntimeError("The V2 reasoning lease was lost during TypeDB execution.")
            result["batch_job_count"] = len(selected_jobs)
            result["batch_job_ids"] = job_ids
            result["execution_batch"] = {
                "contractVersion": SIBLING_EXECUTION_BATCH_VERSION,
                "sharedSourcePreparation": len(selected_jobs) > 1 and batch_key[0] == SIBLING_EXECUTION_BATCH_VERSION,
                "sourceJobCount": len(selected_jobs),
                "targetSymbolCount": len({symbol for job in selected_jobs for symbol in self.job_symbols(job)}),
            }
            result["reasoning_lane"] = reasoning_lane
            result["release_identity"] = release_identity
            result["native_target_symbol_limit"] = self.native_target_symbol_limit()
            result["capacity_deferred_job_count"] = len(capacity_deferred_jobs)
            result["runtime_excluded_job_count"] = len(runtime_excluded_job_ids)
            result["runtime_excluded_job_ids"] = runtime_excluded_job_ids
            status = str(result.get("status") or "")
            completion_jobs = list(selected_jobs)
            coverage_excluded_jobs = []
            if (
                status not in {"blocked", "deferred", "rejected", "excluded"}
                and "evaluated_symbols" in result
            ):
                evaluated_symbols = {
                    str(symbol or "").upper().strip()
                    for symbol in result.get("evaluated_symbols") or []
                    if str(symbol or "").strip()
                }
                completion_jobs = []
                for job in selected_jobs:
                    requested_symbols = set(self.job_symbols(job))
                    if requested_symbols and not requested_symbols.issubset(evaluated_symbols):
                        coverage_excluded_jobs.append(job)
                    else:
                        completion_jobs.append(job)
            completion_job_ids = [job["jobId"] for job in completion_jobs]
            coverage_excluded_job_ids = [
                job["jobId"] for job in coverage_excluded_jobs
            ]
            result["completed_job_count"] = len(completion_job_ids)
            result["coverage_excluded_job_count"] = len(
                coverage_excluded_job_ids
            )
            result["coverage_excluded_job_ids"] = coverage_excluded_job_ids
            if status == "excluded":
                exclude = self.job_transitions.method("exclude")
                for job_id in job_ids:
                    if callable(exclude):
                        exclude(
                            job_id,
                            result,
                            str(result.get("reason") or "The source event has no applicable reasoning scope."),
                            str(result.get("reason_code") or result.get("reasonCode") or "reasoning-scope-not-applicable"),
                        )
                    else:
                        self.job_transitions.method("supersede")(
                            job_id,
                            str(
                                result.get("reason")
                                or "The source event has no applicable reasoning scope."
                            ),
                        )
                outcome = "excluded"
            elif status == "deferred" and result.get("retryable"):
                projection_waits = []
                target_scope_repair_waits = []
                writer_back_pressure = waits_for_graph_writer(result)
                wait_for_projection = (
                    waits_for_shared_world_projection(result)
                    and not writer_back_pressure
                    and callable(self.job_transitions.method("await_world_projection"))
                )
                target_scope_repair_wait = (
                    waits_for_target_scope_repair(result)
                    and not writer_back_pressure
                    and not wait_for_projection
                    and callable(
                        self.job_transitions.method("await_target_scope_repair")
                    )
                )
                for job_id in job_ids:
                    if wait_for_projection:
                        projection_waits.append(
                            self.job_transitions.method("await_world_projection")(
                                job_id,
                                result,
                                str(
                                    result.get("reason")
                                    or "SharedPremiseWorld projection is not ready."
                                ),
                                int(
                                    result.get("retry_after_seconds")
                                    or result.get("retryAfterSeconds")
                                    or 30
                                ),
                                max_attempts=_int_setting(
                                    self.settings,
                                    "reasoningEngineV2WorldProjectionMaxAttempts",
                                    5,
                                    1,
                                    20,
                                ),
                            )
                        )
                    elif target_scope_repair_wait:
                        target_scope_repair_waits.append(
                            self.job_transitions.method("await_target_scope_repair")(
                                job_id,
                                result,
                                str(
                                    result.get("reason")
                                    or "The target-scoped Manifest patch needs repair."
                                ),
                                int(
                                    result.get("retry_after_seconds")
                                    or result.get("retryAfterSeconds")
                                    or 60
                                ),
                                max_attempts=_int_setting(
                                    self.settings,
                                    "reasoningEngineV2TargetScopeRepairMaxAttempts",
                                    2,
                                    1,
                                    5,
                                ),
                            )
                        )
                    else:
                        self.job_transitions.method("defer")(
                            job_id,
                            str(result.get("reason") or "V2 input is not ready."),
                            int(
                                result.get("retry_after_seconds")
                                or result.get("retryAfterSeconds")
                                or 15
                            ),
                        )
                terminal_projection_wait = bool(projection_waits) and all(
                    wait.get("terminal") for wait in projection_waits
                )
                terminal_target_scope_repair = bool(target_scope_repair_waits) and all(
                    wait.get("terminal") for wait in target_scope_repair_waits
                )
                result["target_scope_repair_waits"] = target_scope_repair_waits
                outcome = (
                    "failed"
                    if terminal_projection_wait or terminal_target_scope_repair
                    else "awaiting-world-projection"
                    if wait_for_projection
                    else "awaiting-target-scope-repair"
                    if target_scope_repair_wait
                    else "awaiting-graph-writer"
                    if writer_back_pressure
                    else "deferred"
                )
            elif status == "rejected" and callable(
                self.job_transitions.method("supersede")
            ):
                for job_id in job_ids:
                    self.job_transitions.method("supersede")(
                        job_id,
                        str(
                            result.get("reason")
                            or "The immutable reasoning source was rejected."
                        ),
                    )
                outcome = "superseded"
            elif status == "blocked":
                failure_reason = str(
                    result.get("reason") or "V2 TypeDB inference failed without a retryable recovery path."
                )
                failure_code = str(
                    result.get("reason_code") or result.get("reasonCode") or "reasoning-execution-blocked"
                )
                fail = self.job_transitions.method("fail")
                for job_id in job_ids:
                    if callable(fail):
                        fail(job_id, result, failure_reason, failure_code)
                    else:
                        self.job_transitions.method("retry")(
                            job_id, failure_reason, max_attempts=1
                        )
                outcome = "failed"
            else:
                for job in coverage_excluded_jobs:
                    missing = sorted(
                        set(self.job_symbols(job))
                        - set(result.get("evaluated_symbols") or [])
                    )
                    reason = (
                        "The immutable source snapshot did not cover the requested "
                        "reasoning symbols: " + ", ".join(missing)
                    )[:300]
                    exclude = self.job_transitions.method("exclude")
                    if callable(exclude):
                        exclude(
                            job["jobId"],
                            {
                                **result,
                                "status": "excluded",
                                "retryable": False,
                                "reason_code": "source-snapshot-symbol-not-covered",
                                "not_evaluated_symbols": missing,
                            },
                            reason,
                            "source-snapshot-symbol-not-covered",
                        )
                    else:
                        supersede = self.job_transitions.method("supersede")
                        if callable(supersede):
                            supersede(job["jobId"], reason)
                        else:
                            self.job_transitions.method("defer")(
                                job["jobId"], reason, 5
                            )
                atomic_completions = []
                for job_id in completion_job_ids:
                    parameters = inspect.signature(self.queue.complete).parameters
                    if "worker_id" in parameters:
                        completion = self.job_transitions.method("complete")(
                            job_id,
                            result,
                            worker_id=self.worker_id,
                        )
                    else:
                        completion = self.job_transitions.method("complete")(
                            job_id, result
                        )
                    if isinstance(completion, Mapping):
                        atomic_completions.append(dict(completion))
                if completion_job_ids and len(atomic_completions) == len(completion_job_ids) and all(
                    item.get("anchorCompletionAtomic") for item in atomic_completions
                ):
                    receipts = [
                        dict(receipt)
                        for item in atomic_completions
                        for receipt in item.get("receipts") or []
                        if isinstance(receipt, Mapping)
                    ]
                    result["market_observation_anchor_completion"] = {
                        "contractVersion": "market-observation-reasoning-receipt-v1",
                        "anchorCompletionAtomic": True,
                        "status": "completed" if receipts else "not-required",
                        "completedCount": len(receipts),
                        "receiptCount": len(receipts),
                        "eventIds": sorted({str(item.get("sourceEventId") or "") for item in receipts if item.get("sourceEventId")}),
                        "accountIds": sorted({str(item.get("accountId") or "") for item in receipts if item.get("accountId")}),
                        "symbols": sorted({str(item.get("symbol") or "") for item in receipts if item.get("symbol")}),
                        "reasoningJobCount": len(atomic_completions),
                        "receipts": receipts,
                    }
                else:
                    result["market_observation_anchor_completion"] = (
                        self.record_market_observation_completions(completion_jobs)
                    )
                outcome = "completed" if completion_job_ids else "excluded"
                if completion_job_ids:
                    comparison_reconciliation = self.reconcile_engine_comparisons(
                        [
                            str(job.get("sourceEventId") or "")
                            for job in completion_jobs
                            if str(job.get("sourceEventId") or "")
                        ],
                        force=True,
                    )
            health = dict((self.registry.get(descriptor.deployment_id) or {}).get("health") or {})
            health.update(self.engine.health())
            health.update({
                "lastJobId": job_ids[-1],
                "lastJobIds": job_ids,
                "lastRunAt": utc_now_iso(),
                "queue": self.queue_summary(descriptor.deployment_id),
            })
            if outcome in {
                "awaiting-world-projection",
                "awaiting-target-scope-repair",
                "awaiting-graph-writer",
            }:
                health["status"] = "deferred"
                health["dependencyStatus"] = outcome
                health["dependencyReasonCode"] = str(
                    result.get("reason_code") or result.get("reasonCode") or ""
                )
                health.pop("lastError", None)
            elif outcome == "failed":
                health["status"] = (
                    "degraded" if waits_for_target_scope_repair(result) else "blocked"
                )
                if waits_for_target_scope_repair(result):
                    health["dependencyStatus"] = "target-scope-repair-exhausted"
                    health["dependencyReasonCode"] = "target-scope-repair-exhausted"
                health["lastError"] = str(result.get("reason") or "SharedPremiseWorld projection failed.")[:300]
            elif outcome == "excluded":
                health["status"] = "ready"
            if str(health.get("status") or "") == "ready":
                health.pop("lastError", None)
                health.pop("executionGuard", None)
                health.pop("dependencyStatus", None)
                health.pop("dependencyReasonCode", None)
            health["routeReconciliation"] = route_reconciliation
            health["engineComparisonReconciliation"] = comparison_reconciliation
            self.registry.update_health(descriptor.deployment_id, health)
            return {
                "status": outcome,
                "processedCount": len(selected_jobs),
                "reshardedJobCount": len(resharded),
                "repairedIngressCount": repaired,
                "leaseRecovery": lease_recovery,
                "backlogCompaction": backlog_compaction,
                "jobId": job_ids[-1],
                "jobIds": job_ids,
                "result": result,
                "queue": health["queue"],
                "routeReconciliation": route_reconciliation,
                "reasoningCaseExpiry": case_expiry,
                "marketObservationAnchorReconciliation": market_anchor_reconciliation,
                "engineComparisonReconciliation": comparison_reconciliation,
            }
        except Exception as error:  # noqa: BLE001 - durable retry owns recovery.
            retries = [
                self.job_transitions.retry(
                    job_id,
                    str(error),
                    max_attempts=_int_setting(
                        self.settings, "reasoningEngineV2MaxAttempts", 3, 1, 8
                    ),
                )
                for job_id in job_ids
            ]
            terminal = bool(retries) and all(retry.get("terminal") for retry in retries)
            ownership_lost = bool(retries) and all(
                retry.get("status") == "lease-lost" for retry in retries
            )
            health = dict((self.registry.get(descriptor.deployment_id) or {}).get("health") or {})
            health.update({
                "status": "blocked" if terminal else "degraded",
                "independentExecution": True,
                "directSourceEvents": True,
                "monitorRunnerUsed": False,
                "lastJobId": job_ids[-1],
                "lastJobIds": job_ids,
                "lastError": str(error)[:300],
                "lastRunAt": utc_now_iso(),
                "queue": self.queue_summary(descriptor.deployment_id),
            })
            self.registry.update_health(descriptor.deployment_id, health)
            return {
                "status": (
                    "lease-lost"
                    if ownership_lost
                    else "failed" if terminal else "retry"
                ),
                "processedCount": len(selected_jobs),
                "reshardedJobCount": len(resharded),
                "repairedIngressCount": repaired,
                "leaseRecovery": lease_recovery,
                "backlogCompaction": backlog_compaction,
                "jobId": job_ids[-1],
                "jobIds": job_ids,
                "reason": str(error)[:300],
                "retries": retries,
                "routeReconciliation": route_reconciliation,
                "reasoningCaseExpiry": case_expiry,
            }

    def expire_stale_reasoning_cases(self) -> Dict[str, object]:
        interval = _int_setting(
            self.settings,
            "investmentReasoningCaseExpiryIntervalSeconds",
            60,
            10,
            3600,
        )
        now_monotonic = time.monotonic()
        if self._last_case_expiry_at and now_monotonic - self._last_case_expiry_at < interval:
            return dict(self._last_case_expiry)
        self._last_case_expiry_at = now_monotonic
        orchestrator = getattr(self.engine, "reasoning_orchestrator", None)
        expire = getattr(orchestrator, "expire_stale_cases", None)
        if not callable(expire):
            self._last_case_expiry = {"status": "not-configured", "expiredCount": 0}
            return dict(self._last_case_expiry)
        stale_minutes = _int_setting(
            self.settings,
            "investmentReasoningCaseStaleMinutes",
            180,
            15,
            7 * 24 * 60,
        )
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=stale_minutes)
        try:
            self._last_case_expiry = dict(expire(
                cutoff.isoformat().replace("+00:00", "Z"),
                limit=_int_setting(
                    self.settings,
                    "investmentReasoningCaseExpiryBatchSize",
                    100,
                    1,
                    500,
                ),
            ) or {})
        except Exception as error:  # Lifecycle repair must not stop live inference.
            self._last_case_expiry = {
                "status": "error",
                "expiredCount": 0,
                "reason": str(error)[:240],
            }
        return dict(self._last_case_expiry)

    def reconcile_ingress_route(self) -> Dict[str, object]:
        interval = _int_setting(
            self.settings,
            "reasoningEngineIngressReconcileSeconds",
            60,
            5,
            3600,
        )
        now = time.monotonic()
        if self.route_reconciliation is not None and now - self.route_reconciled_at < interval:
            return dict(self.route_reconciliation)
        if not callable(self.route_reconciler):
            self.route_reconciliation = {"status": "not-configured"}
            return dict(self.route_reconciliation)
        try:
            self.route_reconciliation = dict(self.route_reconciler() or {"status": "unchanged"})
            self.route_reconciled_at = now
        except Exception as error:  # The active V2 queue remains independently recoverable.
            return {"status": "error", "reason": str(error)[:240]}
        return dict(self.route_reconciliation)

    def execution_readiness(self) -> Dict[str, object]:
        if not callable(self.execution_guard):
            return {"ready": True, "status": "not-configured"}
        try:
            result = self.execution_guard()
        except Exception as error:  # noqa: BLE001 - TypeDB writes fail closed when the guard is unavailable.
            return {
                "ready": False,
                "status": "unavailable",
                "reason": "V2 TypeDB execution guard failed: " + str(error)[:220],
                "retryAfterSeconds": 30,
            }
        values = dict(result or {}) if isinstance(result, Mapping) else {}
        values.setdefault("ready", False)
        values.setdefault("status", "unavailable")
        if not values.get("ready"):
            values.setdefault("retryAfterSeconds", 30)
        return values

    @staticmethod
    def batch_compatibility_key(job: Mapping[str, object]):
        return reasoning_batch_key(
            dict(job.get("sourceEvent") or {}),
            IndependentReasoningJobRunner.reasoning_lane(job),
        )

    @staticmethod
    def reasoning_lane(job: Mapping[str, object]) -> str:
        event = DomainEvent.from_dict(dict(job.get("sourceEvent") or {}))
        deployment_id = str(job.get("deploymentId") or "reasoning-v2")
        request = independent_reasoning_request(deployment_id, [event])
        return FactDelta.from_request(request).lane

    def lane_batch_limit(self, lane: str) -> int:
        if self.settings.get("_ruleExecutionBackend") == "compiled-rulebox-v1":
            return _int_setting(self.settings, "reasoningEngineCompiledBatchSize", 8, 1, 16)
        key, fallback = {
            "REALTIME": ("reasoningEngineV2RealtimeBatchSize", 2),
            "CONTEXT": ("reasoningEngineV2ContextBatchSize", 3),
            "RECONCILIATION": ("reasoningEngineV2ReconciliationBatchSize", 6),
        }.get(str(lane or "CONTEXT"), ("reasoningEngineV2ContextBatchSize", 3))
        return _int_setting(self.settings, key, fallback, 1, 20)

    def native_target_symbol_limit(self) -> int:
        if self.settings.get("_ruleExecutionBackend") == "compiled-rulebox-v1":
            return self.lane_batch_limit("REALTIME")
        return _int_setting(
            self.settings,
            "typedbNativeRuleTargetSymbolLimit",
            4,
            1,
            200,
        )

    @staticmethod
    def job_symbols(job: Mapping[str, object]):
        event = DomainEvent.from_dict(dict(job.get("sourceEvent") or {}))
        return tuple(reasoning_event_scope(event).get("symbols") or [])

    def select_native_bounded_jobs(self, jobs):
        """Fit compatible jobs into one complete native subject generation.

        The projection adapter enforces the same target-symbol limit. Keeping
        the queue selection within that boundary prevents a six-job
        reconciliation batch from completing even though TypeDB evaluated
        only its first four unique symbols.
        """
        selected = []
        deferred = []
        selected_symbols = set()
        selected_events = []
        limit = self.native_target_symbol_limit()
        for job in jobs or []:
            symbols = set(self.job_symbols(job))
            if len(symbols) > limit:
                deferred.append(job)
                continue
            combined = selected_symbols | symbols
            source = dict(job.get("sourceEvent") or {})
            if selected and (len(combined) > limit or not reasoning_batch_fits([*selected_events, source], limit)):
                deferred.append(job)
                continue
            selected.append(job)
            selected_events.append(source)
            selected_symbols = combined
        return selected, deferred

    def reshard_oversized_jobs(self, jobs):
        """Never let TypeDB see a job wider than its native subject bound."""

        bounded = []
        resharded = []
        limit = self.native_target_symbol_limit()
        callback = self.job_transitions.method("reshard_claimed_job")
        for job in jobs or []:
            symbols = self.job_symbols(job)
            if len(symbols) <= limit:
                bounded.append(job)
                continue
            if not callable(callback):
                self.job_transitions.method("defer")(
                    job["jobId"],
                    "Oversized V2 source event requires durable symbol sharding before execution.",
                    5,
                )
                continue
            event = DomainEvent.from_dict(dict(job.get("sourceEvent") or {}))
            outcome = dict(callback(
                job["jobId"],
                event,
                limit,
                worker_id=self.worker_id,
            ) or {})
            if str(outcome.get("status") or "") == "unchanged":
                bounded.append(job)
                continue
            resharded.append({
                "jobId": str(job.get("jobId") or ""),
                "sourceSymbolCount": len(symbols),
                "nativeTargetSymbolLimit": limit,
                **outcome,
            })
        return bounded, resharded

    def heartbeat_seconds(self) -> int:
        return _int_setting(self.settings, "reasoningEngineV2HeartbeatSeconds", 15, 2, 120)

    def record_progress(self, stage: str, payload: Mapping[str, object] = None) -> None:
        stage_name = str(stage or "unknown")[:96]
        now = utc_now_iso()
        details = {
            str(key)[:64]: value
            for key, value in list(dict(payload or {}).items())[:16]
            if isinstance(value, (str, int, float, bool)) or value is None
        }
        with self._progress_lock:
            previous_stage = str(self._current_progress.get("stage") or "")
            started_at = (
                str(self._current_progress.get("startedAt") or now)
                if previous_stage == stage_name
                else now
            )
            self._current_progress = {
                "stage": stage_name,
                "startedAt": started_at,
                "updatedAt": now,
                "details": details,
            }
        if previous_stage != stage_name:
            print(
                "V2 reasoning progress "
                + json.dumps(self._current_progress, ensure_ascii=True, separators=(",", ":")),
                flush=True,
            )

    def current_progress(self) -> Dict[str, object]:
        with self._progress_lock:
            return dict(self._current_progress)

    def heartbeat_loop(self, job_ids, stop_event, lease_lost, deployment_id="") -> None:
        callback = getattr(self.queue, "heartbeat", None)
        lease_seconds = _int_setting(
            self.settings,
            "reasoningEngineV2LeaseSeconds",
            600,
            60,
            3600,
        )
        parameters = inspect.signature(callback).parameters if callable(callback) else {}
        while not stop_event.wait(self.heartbeat_seconds()):
            self.publish_worker_heartbeat(deployment_id)
            if not callable(callback):
                continue
            try:
                kwargs = {}
                if "progress" in parameters:
                    kwargs["progress"] = self.current_progress()
                if "claimed_tokens" in parameters:
                    kwargs["claimed_tokens"] = dict(self.job_transitions.tokens)
                alive = callback(job_ids, self.worker_id, lease_seconds, **kwargs)
            except Exception:
                continue
            if not alive:
                lease_lost.set()
                return

    def queue_summary(self, deployment_id: str, *, include_history: bool = False) -> Dict[str, object]:
        runtime_summary = getattr(type(self.queue), "runtime_summary", None)
        if not include_history and callable(runtime_summary):
            try:
                return runtime_summary(self.queue, deployment_id)
            except Exception as error:
                # Diagnostic failure cannot retry an already-settled job or
                # fabricate an empty/healthy queue. Promotion never uses this
                # bounded operational read; its full release cohort is intact.
                return {"deploymentId": deployment_id, "status": "unavailable",
                        "historyIncluded": False, "reason": str(error)[:180]}
        release_provider = getattr(self.engine, "release_identity", None)
        release = dict(release_provider() or {}) if callable(release_provider) else {}
        parameters = inspect.signature(self.queue.summary).parameters
        if "release_fingerprint" in parameters:
            return self.queue.summary(
                deployment_id,
                release_fingerprint=str(release.get("releaseFingerprint") or ""),
                validation_cohort_id=str(release.get("validationCohortId") or ""),
            )
        return self.queue.summary(deployment_id)

    def recover_dead_local_leases(self, deployment_id: str) -> Dict[str, object]:
        callback = getattr(self.queue, "recover_dead_local_leases", None)
        if not callable(callback):
            return {"status": "unsupported", "recoveredCount": 0}
        try:
            result = callback(
                deployment_id,
                current_worker_id=self.worker_id,
            )
        except Exception as error:  # noqa: BLE001 - normal lease expiry remains available.
            return {
                "status": "error",
                "recoveredCount": 0,
                "reason": str(error)[:180],
            }
        return dict(result or {"status": "unchanged", "recoveredCount": 0})

    def shutdown(self) -> Dict[str, object]:
        """Release only claims owned by this exact process identity."""

        self._shutdown_requested.set()
        if self._shutdown_result:
            return dict(self._shutdown_result)
        callback = getattr(self.queue, "release_worker_leases", None)
        if not callable(callback):
            self._shutdown_result = {"status": "unsupported", "releasedCount": 0}
            return dict(self._shutdown_result)
        try:
            deployment_id = str(self.engine.descriptor().deployment_id or "")
            result = callback(
                deployment_id,
                self.worker_id,
                "The managed V2 worker stopped; retrying immediately on its replacement.",
            )
            self._shutdown_result = dict(result or {"status": "unchanged", "releasedCount": 0})
        except Exception as error:  # noqa: BLE001 - durable expiry remains the crash fallback.
            self._shutdown_result = {
                "status": "error",
                "releasedCount": 0,
                "reason": str(error)[:180],
            }
        return dict(self._shutdown_result)

    def compact_backlog(self, deployment_id: str) -> Dict[str, object]:
        callback = getattr(self.queue, "compact_supersedable_backlog", None)
        if not callable(callback):
            return {"status": "unsupported", "compactedCount": 0}
        try:
            return dict(callback(deployment_id) or {"status": "unchanged"})
        except Exception as error:  # The durable queue remains claimable without compaction.
            return {
                "status": "error",
                "compactedCount": 0,
                "reason": str(error)[:180],
            }

    def supersede_stale_observations(self, deployment_id: str) -> Dict[str, object]:
        callback = getattr(self.queue, "supersede_stale_observation_jobs", None)
        if not callable(callback):
            return {"status": "unsupported", "supersededCount": 0}
        try:
            return dict(callback(
                deployment_id,
                maximum_age_seconds=_int_setting(
                    self.settings,
                    "reasoningEngineV2StaleObservationMaxAgeSeconds",
                    900,
                    60,
                    24 * 60 * 60,
                ),
            ) or {"status": "unchanged", "supersededCount": 0})
        except Exception as error:  # noqa: BLE001 - normal queue processing remains available.
            return {
                "status": "error",
                "supersededCount": 0,
                "reason": str(error)[:180],
            }

    def control_binding_status(self, deployment_id: str) -> Dict[str, object]:
        """Fail closed when a long-lived worker no longer owns its control role."""

        if self.deployment_role in {"", "configured"}:
            return {
                "selected": True,
                "workerRole": "configured",
                "expectedDeploymentId": str(deployment_id or ""),
            }
        try:
            control = self.registry.control()
        except Exception as error:  # noqa: BLE001 - do not consume an uncertain deployment.
            return {
                "selected": False,
                "workerRole": self.deployment_role,
                "expectedDeploymentId": "",
                "reason": str(error)[:180],
            }
        expected = {
            "delivery": str(control.delivery_deployment_id or control.active_deployment_id or ""),
            "active": str(control.active_deployment_id or ""),
            "candidate": str(control.candidate_deployment_id or ""),
        }.get(self.deployment_role, "")
        return {
            "selected": bool(expected and expected == str(deployment_id or "")),
            "workerRole": self.deployment_role,
            "expectedDeploymentId": expected,
            "deploymentId": str(deployment_id or ""),
        }

    def publish_worker_heartbeat(self, deployment_id: str, force: bool = False) -> bool:
        """Persist bounded consumer liveness without writing on every poll."""

        with self._worker_heartbeat_lock:
            now = time.monotonic()
            if (
                not force
                and self._last_worker_heartbeat_at
                and now - self._last_worker_heartbeat_at < 30
            ):
                return True
            role = self.deployment_role if self.deployment_role not in {"", "configured"} else "configured"
            try:
                health = dict((self.registry.get(deployment_id) or {}).get("health") or {})
                heartbeats = dict(health.get("workerHeartbeats") or {})
                heartbeats[role] = {
                    "workerId": self.worker_id,
                    "workerRole": role,
                    "deploymentId": str(deployment_id or ""),
                    "updatedAt": utc_now_iso(),
                }
                health["workerHeartbeats"] = heartbeats
                graph_writer = self.graph_writer_status()
                health["graphWriter"] = graph_writer
                self.registry.update_health(deployment_id, health)
            except Exception:  # noqa: BLE001 - queue leases remain the execution authority.
                return False
            self._last_worker_heartbeat_at = now
            self._last_published_graph_writer_acquired = bool(
                graph_writer.get("acquired")
            )
            return True

    def worker_liveness_loop(self, deployment_id: str, stop_event) -> None:
        """Keep worker liveness current during long inference and maintenance turns."""

        interval = _int_setting(
            self.settings,
            "reasoningEngineWorkerHeartbeatSeconds",
            20,
            5,
            30,
        )
        self.publish_worker_heartbeat(deployment_id)
        while not stop_event.wait(interval):
            self.publish_worker_heartbeat(deployment_id)

    @contextmanager
    def unlocked_input_assembly(self, job_ids, lease_lost):
        """Source snapshots and read-only MySQL contexts run outside the writer.

        Retain one assembled batch on this execution's stack while delivery has
        the writer. Claims keep their heartbeat; no graph read or publication
        begins until ownership, the exact attempt and control are checked again.
        """
        timing = {"writerWaitMs": 0}
        if self.graph_writer_guard is None:
            yield timing
            return
        self._input_preparation_released_writer = True
        role = str(getattr(self.graph_writer_guard, "role", self.deployment_role))
        # Avoid losing a granted turn for a short source read. Infrastructure
        # bounds the reservation independently of the read, without holding a
        # physical writer. Longer reads retain the original yielding behavior.
        prepare = getattr(self.graph_writer_guard, "yield_for_input_preparation", None)
        finish = getattr(self.graph_writer_guard, "finish_input_preparation", None)
        released = prepare(grace_seconds=_int_setting(
            self.settings, "reasoningEngineV2InputPreparationGraceSeconds", 30, 0, 30,
        )) if callable(prepare) else self.release_graph_writer_ownership(
            keep_priority=role in {"delivery", "active"})
        if not released.get("released"):
            raise InputPreparationDeferred("Could not release the graph writer for source preparation.")
        self.publish_released_writer_state()
        try:
            yield timing
        finally:
            if callable(finish):
                finish()
        if timing.get("nativeInputReady") is False:
            return
        wait_started = time.monotonic()
        try:
            self.resume_prepared_input(job_ids, lease_lost)
        finally:
            timing["writerWaitMs"] = int((time.monotonic() - wait_started) * 1000)
        self._input_preparation_released_writer = False
        self.confirm_input_assembly_claims(job_ids, lease_lost)
        self.confirm_prepared_input_control()
        if not self.execution_readiness().get("ready", True):
            raise InputPreparationDeferred("Native execution is not ready after source preparation.", "execution-not-ready")

    def prepared_input_wait_seconds(self):
        # Bound resident memory to one leased batch and one normal lease
        # interval. A crash or timeout retries the original durable source;
        # neither path substitutes a newer snapshot or changes its clock.
        return _int_setting(self.settings, "reasoningEngineV2LeaseSeconds", 600, 60, 3600)

    def resume_prepared_input(self, job_ids, lease_lost):
        started = time.monotonic()
        deadline = started + self.prepared_input_wait_seconds()
        next_authority_check = started
        while True:
            if self._shutdown_requested.is_set():
                raise InputPreparationDeferred("Worker stopped while retaining prepared input.", "reasoning-worker-stopped")
            if lease_lost.is_set():
                raise InputPreparationDeferred("Reasoning claim was lost during source preparation.", "reasoning-claim-lost")
            ownership = self.acquire_graph_writer_ownership()
            if ownership.get("acquired"):
                break
            if ownership.get("status") not in {
                "held-by-other-process", "delivery-waiting",
                "granted-turn-reserved", "server-cooling-down",
            }:
                raise InputPreparationDeferred("Could not verify graph writer ownership after source preparation.")
            now = time.monotonic()
            if now >= deadline:
                raise InputPreparationDeferred("Prepared input writer wait exceeded the bounded lease interval.")
            reserve = getattr(self.graph_writer_guard, "reserve_next_turn", None)
            if now - started >= 10 and callable(reserve):
                # Source reads have finished. Yield to the current delivery
                # turn, but do not let its next burst starve this leased batch.
                reserve()
            self.record_progress("input_assembly.writer_wait", {
                "preparedInputRetained": True,
                "writerWaitMs": int((now - started) * 1000),
                "writerStatus": str(ownership.get("status") or ""),
            })
            if now >= next_authority_check:
                self.confirm_input_assembly_claims(job_ids, lease_lost)
                self.confirm_prepared_input_control()
                next_authority_check = now + self.heartbeat_seconds()
            # No physical writer is held while waiting. A bounded next-turn
            # reservation is released by the outer finally on loss/shutdown.
            lease_lost.wait(min(1.0, max(0, deadline - now)))

    def confirm_prepared_input_control(self):
        deployment = self.engine.descriptor().deployment_id
        if not self.control_binding_status(deployment).get("selected"):
            raise InputPreparationDeferred("Deployment changed during source preparation.", "inactive-control-binding")

    def confirm_input_assembly_claims(self, job_ids, lease_lost):
        """Recheck the durable attempt before entering TypeDB, between heartbeats."""
        callback = getattr(self.queue, "heartbeat", None)
        if not callable(callback):
            return
        parameters = inspect.signature(callback).parameters
        kwargs = {}
        if "progress" in parameters:
            kwargs["progress"] = self.current_progress()
        if "claimed_tokens" in parameters:
            kwargs["claimed_tokens"] = dict(self.job_transitions.tokens)
        try:
            alive = callback(job_ids, self.worker_id, _int_setting(
                self.settings, "reasoningEngineV2LeaseSeconds", 600, 60, 3600,
            ), **kwargs)
        except Exception as error:
            raise InputPreparationDeferred("Could not verify reasoning claim after source preparation.", "reasoning-claim-unverified") from error
        if not alive:
            lease_lost.set()
            raise InputPreparationDeferred("Reasoning claim was lost during source preparation.", "reasoning-claim-lost")

    def acquire_graph_writer_ownership(self) -> Dict[str, object]:
        guard = self.graph_writer_guard
        acquire = getattr(guard, "acquire", None)
        if not callable(acquire):
            return {
                "acquired": True,
                "status": "not-configured",
                "mode": "compatibility",
            }
        try:
            return dict(acquire() or {})
        except Exception as error:  # noqa: BLE001 - fail closed before claiming a graph job.
            return {
                "acquired": False,
                "status": "error",
                "reason": str(error)[:240],
            }

    def record_graph_writer_result(self, result):
        record = getattr(self.graph_writer_guard, "record_result", None)
        backoff = dict(record(result) or {}) if callable(record) else {}
        if backoff.get("retryAfterSeconds"):
            result["retryAfterSeconds"] = backoff["retryAfterSeconds"]
            result["graphWriterBackoff"] = backoff
        return backoff

    def release_graph_writer_ownership(self, keep_priority: bool = False) -> Dict[str, object]:
        release = getattr(self.graph_writer_guard, "release", None)
        if not callable(release):
            return {"status": "not-configured", "released": False}
        try:
            kwargs = {"keep_priority": keep_priority} if "keep_priority" in inspect.signature(release).parameters else {}
            return dict(release(**kwargs) or {})
        except Exception as error:  # noqa: BLE001 - process exit remains the final local lock release.
            return {"status": "error", "released": False, "reason": str(error)[:240]}

    def graph_writer_status(self) -> Dict[str, object]:
        reader = getattr(self.graph_writer_guard, "status", None)
        status = dict(reader() or {}) if callable(reader) else {
            "acquired": True,
            "status": "not-configured",
            "mode": "compatibility",
        }
        status["singleWriter"] = bool(self.graph_writer_guard)
        status["backgroundTaskCount"] = len(self.background_graph_tasks)
        status["lastBackgroundTurn"] = dict(self._last_background_graph_turn)
        return status

    def graph_writer_deferred_result(self, ownership: Mapping[str, object]) -> Dict[str, object]:
        return {
            "status": "deferred",
            "processedCount": 0,
            "retryable": True,
            "retryAfterSeconds": int(ownership.get("retryAfterSeconds") or 5),
            "reasonCode": "typedb-graph-writer-owned",
            "reason": str(
                ownership.get("reason")
                or "Another process owns the TypeDB graph writer boundary."
            )[:300],
            "graphWriter": dict(ownership or {}),
        }

    def run_background_graph_turn(self) -> Dict[str, object]:
        tasks = self.background_graph_tasks
        if not tasks:
            return {"status": "not-configured"}
        now = time.monotonic()
        for offset in range(len(tasks)):
            index = (self._background_graph_cursor + offset) % len(tasks)
            task = tasks[index]
            name = str(task.get("name") or "background-graph-task")
            if now < float(self._background_graph_next_at.get(name) or 0.0):
                continue
            runner = task.get("runner")
            started = time.monotonic()
            try:
                parameters = inspect.signature(runner.run_once).parameters
                raw_result = (
                    runner.run_once(limit=1)
                    if "limit" in parameters
                    else runner.run_once()
                )
                result = dict(raw_result or {})
            except Exception as error:  # noqa: BLE001 - a background lane cannot stop live reasoning.
                result = {"status": "error", "reason": str(error)[:240]}
            interval = max(1, int(task.get("intervalSeconds") or 10))
            try:
                retry_after = max(0, int(float(result.get("retryAfterSeconds") or 0)))
            except (TypeError, ValueError):
                retry_after = 0
            self._background_graph_next_at[name] = time.monotonic() + min(
                interval,
                retry_after or interval,
            )
            self._background_graph_cursor = (index + 1) % len(tasks)
            self._last_background_graph_turn = {
                "status": str(result.get("status") or "unknown"),
                "task": name,
                "durationMs": int((time.monotonic() - started) * 1000),
                "completedCount": int(result.get("completedCount") or 0),
                "retryCount": int(result.get("retryCount") or 0),
                "reason": str(result.get("reason") or "")[:180],
            }
            return dict(self._last_background_graph_turn)
        return {"status": "not-due"}

    def repair_ingress(self, deployment_id: str) -> int:
        reader = getattr(self.event_reader, "unmaterialized_reasoning_engine_events", None)
        ingress = getattr(self.queue, "ingress_event", None)
        if not callable(reader) or not callable(ingress):
            return 0
        hours = _int_setting(
            self.settings,
            "reasoningEngineV2IngressRepairLookbackHours",
            6,
            1,
            168,
        )
        limit = _int_setting(
            self.settings,
            "reasoningEngineV2IngressRepairBatchSize",
            20,
            1,
            200,
        )
        cutoff = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() - (hours * 60 * 60),
            tz=timezone.utc,
        ).isoformat().replace("+00:00", "Z")
        # A newly registered release starts from a current-state ABox
        # bootstrap. Replaying every source event in the generic lookback
        # window only creates a synthetic startup backlog and cannot improve
        # that point-in-time state. The repair lane therefore owns events
        # created after this deployment exists; historical validation belongs
        # to the explicit replay pipeline.
        try:
            deployment = dict(self.registry.get(deployment_id) or {})
        except Exception:  # noqa: BLE001 - retain the bounded generic repair path.
            deployment = {}
        deployment_created_at = str(
            deployment.get("createdAt")
            or deployment.get("created_at")
            or ""
        ).strip()
        if deployment_created_at:
            cutoff = max(cutoff, deployment_created_at)
        events = reader(deployment_id, after_occurred_at=cutoff, limit=limit)
        return sum(1 for event in events or [] if ingress(event).get("saved"))

    def recover_transient_failures(self, deployment_id: str) -> Dict[str, object]:
        """Replay only known transient failures at a bounded cadence."""

        enabled = str(
            self.settings.get("reasoningEngineAutomaticFailureRecoveryEnabled") or "1"
        ).strip().lower() not in {"0", "false", "no", "off", "disabled"}
        if not enabled or self.deployment_role == "candidate":
            return {"status": "disabled", "replayedCount": 0}
        replay = getattr(self.queue, "replay_unresolved_failures", None)
        if not callable(replay):
            return {"status": "unsupported", "replayedCount": 0}
        interval = _int_setting(
            self.settings,
            "reasoningEngineAutomaticFailureRecoveryIntervalSeconds",
            600,
            60,
            24 * 60 * 60,
        )
        now = time.monotonic()
        if self._last_failure_recovery_at and now - self._last_failure_recovery_at < interval:
            return dict(self._last_failure_recovery)
        self._last_failure_recovery_at = now
        try:
            self._last_failure_recovery = dict(replay(
                deployment_id,
                limit=_int_setting(
                    self.settings,
                    "reasoningEngineAutomaticFailureRecoveryBatchSize",
                    3,
                    1,
                    10,
                ),
                maximum_recovery_attempts=_int_setting(
                    self.settings,
                    "reasoningEngineAutomaticFailureRecoveryMaxAttempts",
                    1,
                    0,
                    2,
                ),
            ) or {})
        except Exception as error:  # noqa: BLE001 - live reasoning continues without repair.
            self._last_failure_recovery = {
                "status": "error",
                "replayedCount": 0,
                "reason": str(error)[:180],
            }
        return dict(self._last_failure_recovery)

    def watch_delay_seconds(self, result: Mapping[str, object], interval: int) -> int:
        """Drain ready delivery work in bounded bursts, outside the writer lock.

        The queue's next-lane probe applies the same availability/source-boundary
        filter as normal claims. It grants no lease or execution authority.
        Every third successful turn retains the existing polling window for
        competing writers, including a continuously queued candidate.
        """
        if (
            self.deployment_role not in {"delivery", "active"}
            or result.get("status") != "completed"
            or not result.get("processedCount")
            or result.get("retryAfterSeconds")
            or result.get("graphWriterBackoff")
            or dict(result.get("result") or {}).get("retryable")
        ):
            self._consecutive_delivery_turns = 0
            return interval
        self._consecutive_delivery_turns += 1
        if self._consecutive_delivery_turns < 3:
            next_lane = getattr(self.queue, "next_lane", None)
            try:
                if callable(next_lane) and next_lane(self.engine.descriptor().deployment_id):
                    return 0
            except Exception:  # A failed advisory probe retains normal polling.
                pass
        self._consecutive_delivery_turns = 0
        return interval

    def watch(self, should_retire=None) -> None:
        interval = _int_setting(self.settings, "reasoningEngineV2IntervalSeconds", 5, 1, 300)
        descriptor = self.engine.descriptor()
        liveness_stop = threading.Event()
        liveness_thread = threading.Thread(
            target=self.worker_liveness_loop,
            args=(descriptor.deployment_id, liveness_stop),
            daemon=True,
            name="reasoning-worker-liveness-" + str(self.deployment_role or "configured"),
        )
        liveness_thread.start()
        try:
            while True:
                result = self.run_watch_turn()
                # The turn has settled durable claims and released its graph
                # writer guard. Never retire midway through a publication.
                if callable(should_retire) and should_retire():
                    return
                if result.get("status") == "inactive-control-binding":
                    return
                delay = self.watch_delay_seconds(result, interval)
                if delay:
                    time.sleep(delay)
        finally:
            liveness_stop.set()
            liveness_thread.join(timeout=2)
