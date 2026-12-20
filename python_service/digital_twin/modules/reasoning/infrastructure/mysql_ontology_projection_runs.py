from datetime import datetime, timedelta, timezone
import hashlib
from typing import Dict, List, Mapping

from digital_twin.modules.reasoning.domain.ontology_execution_trace import reasoning_execution_trace_payload
from digital_twin.modules.reasoning.domain.ontology_current_state import CURRENT_STATE_TRANSITION_STAGES
from digital_twin.modules.reasoning.domain.ontology_projection_audit import OntologyProjectionRun, projection_run_from_payload
from digital_twin.modules.reasoning.domain.ontology_runtime_operations import summarize_projection_runtime_observations
from digital_twin.infrastructure.mysql_operational_connection import MySQLOperationalConnection
from digital_twin.infrastructure.mysql_operational_helpers import _json_loads
from digital_twin.infrastructure.operational_common import json_dumps
from digital_twin.infrastructure.settings import utc_now
from .mysql_compiled_projection_audit import MySQLCompiledProjectionAuditMixin


def _bounded_count(value: object) -> int:
    if isinstance(value, (dict, list, tuple, set)):
        return len(value)
    return 0


def compact_current_state_transition_detail(
    detail: Mapping[str, object] = None,
) -> Dict[str, object]:
    """Keep recovery diagnostics without duplicating the manifest patch."""

    payload = dict(detail or {})
    patch = payload.pop("targetScopedPatch", None)
    if not isinstance(patch, dict):
        return payload
    encoded = json_dumps(patch).encode("utf-8")
    payload["targetScopedPatchSummary"] = {
        "fingerprint": hashlib.sha256(encoded).hexdigest(),
        "payloadBytes": len(encoded),
        "status": str(patch.get("status") or ""),
        "mode": str(patch.get("mode") or ""),
        "eligible": bool(patch.get("eligible")),
        "semanticNoop": bool(patch.get("semanticNoop")),
        "fallbackReason": str(patch.get("fallbackReason") or "")[:180],
        "targetSymbols": [
            str(value or "").strip()
            for value in patch.get("targetSymbols") or []
            if str(value or "").strip()
        ][:50],
        "counts": {
            key: _bounded_count(patch.get(key))
            for key in (
                "changedScopeIds",
                "relationRebindRootScopeIds",
                "deferredRelationScopeIds",
                "reusedActiveRelationScopeIds",
                "factSlotPlan",
                "scopePlan",
            )
            if _bounded_count(patch.get(key))
        },
    }
    return payload


class MySQLOntologyProjectionRunStore(MySQLCompiledProjectionAuditMixin, MySQLOperationalConnection):
    """Durable MySQL audit for the source data behind an active ABox generation."""

    def projection_audit_stale_after_seconds(self) -> int:
        """Return the recovery boundary for an interrupted projection audit.

        A fixed thirty-minute cutoff can leave a stopped local worker blocking
        recovery long after its own TypeDB timeout has elapsed. By default the
        boundary follows that execution contract plus a small handoff buffer.
        An explicit runtime value overrides it for an operator-managed host.
        """
        settings = getattr(self, "runtime_settings", {}) or {}

        def seconds(key: str, fallback: int) -> int:
            try:
                value = int(float(str(settings.get(key) or "").strip()))
            except (TypeError, ValueError):
                value = fallback
            return max(0, min(24 * 60 * 60, value))

        configured = seconds("ontologyProjectionAuditStaleAfterSeconds", 0)
        if configured:
            return max(120, min(3600, configured))
        execution_timeout = seconds("ontologyReasoningExecutionTimeoutSeconds", 360) or 360
        execution_grace = seconds("ontologyReasoningExecutionTimeoutGraceSeconds", 10)
        return max(120, min(3600, execution_timeout + execution_grace + 60))

    def _recover_stale_runs(
        self,
        connection,
        stamp: str,
        world_id: str = "",
        execution_namespace_id: str = "",
        stale_after_seconds: int = 0,
    ) -> Dict[str, object]:
        stale_after = int(stale_after_seconds or self.projection_audit_stale_after_seconds())
        stale_after = max(120, min(3600, stale_after))
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_after)).isoformat().replace("+00:00", "Z")
        clauses = ["status = 'projecting'", "started_at < %s"]
        params: List[object] = [cutoff]
        clean_world_id = str(world_id or "").strip()
        if clean_world_id:
            clauses.append("world_id = %s")
            params.append(clean_world_id)
        clean_namespace_id = str(execution_namespace_id or "").strip()
        if clean_namespace_id:
            clauses.append("execution_namespace_id = %s")
            params.append(clean_namespace_id)
        cursor = connection.execute(
            """
            UPDATE ontology_projection_runs /* operation:projection-audit-stale-recovery */
            SET status = 'aborted-stale', completed_at = %s, updated_at = %s,
                result_payload_json = %s
            WHERE """ + " AND ".join(clauses),
            (
                stamp,
                stamp,
                json_dumps({
                    "status": "aborted-stale",
                    "reason": "Projection worker ended before activation was audited.",
                    "staleAfterSeconds": stale_after,
                }),
                *params,
            ),
        )
        try:
            aborted_count = max(0, int(getattr(cursor, "rowcount", 0) or 0))
        except (TypeError, ValueError):
            aborted_count = 0
        return {
            "status": "ok",
            "worldId": clean_world_id,
            "executionNamespaceId": clean_namespace_id,
            "staleAfterSeconds": stale_after,
            "cutoff": cutoff,
            "abortedCount": aborted_count,
        }

    def recover_stale_runs(
        self,
        world_id: str = "",
        stale_after_seconds: int = 0,
    ) -> Dict[str, object]:
        """Mark only elapsed in-progress audit rows as recoverable.

        This never mutates TypeDB. The recorder still requires an aligned
        active ABox/InferenceBox before it treats an interrupted run as
        recovered.
        """
        stamp = utc_now()
        with self.transaction() as connection:
            recovery = self._recover_stale_runs(
                connection,
                stamp,
                world_id=world_id,
                stale_after_seconds=stale_after_seconds,
            )
        self.last_stale_recovery = dict(recovery)
        return recovery

    def interrupted_projection_recovery_candidates(
        self,
        world_id: str = "",
        limit: int = 5,
    ) -> List[Dict[str, object]]:
        """Return only recent unfinished rows eligible for inline recovery.

        Rows older than the projection execution boundary are reclaimed by
        ``_recover_stale_runs`` when the next audit begins.  Returning every
        historical ``projecting`` row here would reopen TypeDB history on
        every healthy request, which is exactly the latency this index avoids.
        """

        stale_after = self.projection_audit_stale_after_seconds()
        cutoff = (
            datetime.now(timezone.utc) - timedelta(seconds=stale_after)
        ).isoformat().replace("+00:00", "Z")
        clauses = ["status = 'projecting'", "updated_at >= %s"]
        params: List[object] = [cutoff]
        clean_world_id = str(world_id or "").strip()
        if clean_world_id:
            clauses.append("world_id = %s")
            params.append(clean_world_id)
        bounded = max(1, min(20, int(limit or 5)))
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT run_id, world_id, account_id, abox_snapshot_id, "
                "material_fingerprint, started_at, updated_at "
                "FROM ontology_projection_runs WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at ASC, run_id ASC LIMIT %s",
                [*params, bounded],
            ).fetchall()
        return [dict(item or {}) for item in rows or []]

    def begin_current_state_transition(
        self,
        run: OntologyProjectionRun,
        base_manifest_id: str,
        target_manifest_id: str,
        patch_fingerprint: str,
        physical_state_mode: str,
        detail: Mapping[str, object] = None,
    ) -> Dict[str, object]:
        """Persist the source-bound checkpoint before TypeDB is mutated."""

        stamp = utc_now()
        payload = compact_current_state_transition_detail(detail)
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO ontology_current_state_transitions (
                    run_id, execution_namespace_id, world_id,
                    base_manifest_id, target_manifest_id, patch_fingerprint,
                    physical_state_mode, source_snapshot_fingerprint,
                    inference_generation_id, resume_stage, status, detail_json,
                    started_at, completed_at, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '', %s, %s, %s, %s, '', %s, %s)
                ON DUPLICATE KEY UPDATE
                    base_manifest_id = VALUES(base_manifest_id),
                    target_manifest_id = VALUES(target_manifest_id),
                    patch_fingerprint = VALUES(patch_fingerprint),
                    physical_state_mode = VALUES(physical_state_mode),
                    source_snapshot_fingerprint = VALUES(source_snapshot_fingerprint),
                    detail_json = VALUES(detail_json),
                    updated_at = VALUES(updated_at)
                """,
                (
                    run.run_id,
                    run.execution_namespace_id,
                    run.world_id,
                    str(base_manifest_id or ""),
                    str(target_manifest_id or ""),
                    str(patch_fingerprint or ""),
                    str(physical_state_mode or ""),
                    run.source_snapshot_fingerprint,
                    CURRENT_STATE_TRANSITION_STAGES[0],
                    "running",
                    json_dumps(payload),
                    stamp,
                    stamp,
                    stamp,
                ),
            )
        return {
            "status": "ok",
            "runId": run.run_id,
            "worldId": run.world_id,
            "resumeStage": CURRENT_STATE_TRANSITION_STAGES[0],
        }

    def advance_current_state_transition(
        self,
        run_id: str,
        stage: str,
        status: str = "running",
        inference_generation_id: str = "",
        detail: Mapping[str, object] = None,
    ) -> Dict[str, object]:
        """Advance a transition monotonically and publish its completed head."""

        clean_run_id = str(run_id or "").strip()
        clean_stage = str(stage or "").strip()
        if not clean_run_id or clean_stage not in CURRENT_STATE_TRANSITION_STAGES:
            return {
                "status": "invalid",
                "runId": clean_run_id,
                "resumeStage": clean_stage,
            }
        requested_index = CURRENT_STATE_TRANSITION_STAGES.index(clean_stage)
        clean_status = str(status or "running").strip() or "running"
        stamp = utc_now()
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM ontology_current_state_transitions "
                "WHERE run_id = %s FOR UPDATE",
                (clean_run_id,),
            ).fetchone()
            if not row:
                return {
                    "status": "not-found",
                    "runId": clean_run_id,
                    "resumeStage": clean_stage,
                }
            current_stage = str(row.get("resume_stage") or CURRENT_STATE_TRANSITION_STAGES[0])
            current_index = (
                CURRENT_STATE_TRANSITION_STAGES.index(current_stage)
                if current_stage in CURRENT_STATE_TRANSITION_STAGES
                else 0
            )
            if requested_index < current_index:
                return {
                    "status": "stale-stage",
                    "runId": clean_run_id,
                    "resumeStage": current_stage,
                }
            existing_detail = _json_loads(row.get("detail_json"), {})
            merged_detail = compact_current_state_transition_detail({
                **(existing_detail if isinstance(existing_detail, dict) else {}),
                **dict(detail or {}),
            })
            terminal = clean_stage == "completed" and clean_status == "completed"
            finished = terminal or clean_status in {
                "failed",
                "aborted",
                "superseded",
            }
            connection.execute(
                "UPDATE ontology_current_state_transitions SET "
                "resume_stage = %s, status = %s, inference_generation_id = %s, "
                "detail_json = %s, completed_at = %s, updated_at = %s "
                "WHERE run_id = %s",
                (
                    clean_stage,
                    clean_status,
                    str(inference_generation_id or row.get("inference_generation_id") or ""),
                    json_dumps(merged_detail),
                    stamp if finished else str(row.get("completed_at") or ""),
                    stamp,
                    clean_run_id,
                ),
            )
            if terminal:
                connection.execute(
                    """
                    INSERT INTO ontology_current_state_heads (
                        execution_namespace_id, world_id, revision,
                        logical_manifest_id, previous_manifest_id,
                        patch_fingerprint, physical_state_mode,
                        source_snapshot_fingerprint, inference_generation_id,
                        completed_run_id, status, detail_json, created_at, updated_at
                    ) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s, 'active', %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        revision = revision + 1,
                        previous_manifest_id = logical_manifest_id,
                        logical_manifest_id = VALUES(logical_manifest_id),
                        patch_fingerprint = VALUES(patch_fingerprint),
                        physical_state_mode = VALUES(physical_state_mode),
                        source_snapshot_fingerprint = VALUES(source_snapshot_fingerprint),
                        inference_generation_id = VALUES(inference_generation_id),
                        completed_run_id = VALUES(completed_run_id),
                        status = VALUES(status),
                        detail_json = VALUES(detail_json),
                        updated_at = VALUES(updated_at)
                    """,
                    (
                        str(row.get("execution_namespace_id") or ""),
                        str(row.get("world_id") or ""),
                        str(row.get("target_manifest_id") or ""),
                        str(row.get("base_manifest_id") or ""),
                        str(row.get("patch_fingerprint") or ""),
                        str(row.get("physical_state_mode") or ""),
                        str(row.get("source_snapshot_fingerprint") or ""),
                        str(inference_generation_id or row.get("inference_generation_id") or ""),
                        clean_run_id,
                        json_dumps(merged_detail),
                        stamp,
                        stamp,
                    ),
                )
        return {
            "status": "ok",
            "runId": clean_run_id,
            "resumeStage": clean_stage,
            "completed": terminal,
        }

    def current_state_recovery_candidates(
        self,
        world_id: str = "",
        limit: int = 10,
    ) -> List[Dict[str, object]]:
        clauses = ["status = 'running'"]
        params: List[object] = []
        if str(world_id or "").strip():
            clauses.append("world_id = %s")
            params.append(str(world_id).strip())
        bounded = max(1, min(50, int(limit or 10)))
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM ontology_current_state_transitions WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at ASC, run_id ASC LIMIT %s",
                [*params, bounded],
            ).fetchall()
        return [dict(item or {}) for item in rows or []]

    def recover_committed_current_state_transitions(
        self,
        world_id: str = "",
        limit: int = 10,
    ) -> Dict[str, object]:
        """Publish heads for committed projections interrupted before final checkpoint."""

        clauses = [
            "transition.status = 'running'",
            "projection.status = 'ok'",
            "projection.active_abox_snapshot_id = transition.target_manifest_id",
        ]
        params: List[object] = []
        clean_world_id = str(world_id or "").strip()
        if clean_world_id:
            clauses.append("transition.world_id = %s")
            params.append(clean_world_id)
        bounded = max(1, min(50, int(limit or 10)))
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT transition.run_id, transition.resume_stage, "
                "transition.inference_generation_id "
                "FROM ontology_current_state_transitions transition "
                "JOIN ontology_projection_runs projection "
                "ON projection.run_id = transition.run_id WHERE "
                + " AND ".join(clauses)
                + " ORDER BY transition.updated_at ASC, transition.run_id ASC LIMIT %s",
                [*params, bounded],
            ).fetchall()
        recovered = []
        failed = []
        for raw in rows or []:
            row = dict(raw or {})
            run_id = str(row.get("run_id") or "").strip()
            generation_id = str(row.get("inference_generation_id") or "").strip()
            stage = str(row.get("resume_stage") or "").strip()
            try:
                if stage != "synthesis-persisted":
                    checkpoint = self.advance_current_state_transition(
                        run_id,
                        "synthesis-persisted",
                        inference_generation_id=generation_id,
                        detail={"recoveredAfterCommit": True},
                    )
                    if str(checkpoint.get("status") or "") != "ok":
                        raise RuntimeError(str(checkpoint.get("status") or "checkpoint-failed"))
                completed = self.advance_current_state_transition(
                    run_id,
                    "completed",
                    status="completed",
                    inference_generation_id=generation_id,
                    detail={"recoveredAfterCommit": True},
                )
                if str(completed.get("status") or "") != "ok":
                    raise RuntimeError(str(completed.get("status") or "completion-failed"))
                recovered.append(run_id)
            except Exception as error:  # noqa: BLE001 - leave the durable row retryable.
                failed.append({"runId": run_id, "reason": str(error)[:180]})
        return {
            "status": "ok" if not failed else "partial",
            "worldId": clean_world_id,
            "candidateCount": len(rows or []),
            "recoveredRunIds": recovered,
            "failed": failed,
        }

    def begin(self, run: OntologyProjectionRun) -> OntologyProjectionRun:
        stamp = utc_now()
        with self.transaction() as connection:
            self.last_stale_recovery = self._recover_stale_runs(
                connection,
                stamp,
                world_id=str(run.world_id or ""),
                execution_namespace_id=str(run.execution_namespace_id or ""),
            )
            connection.execute(
                """
                INSERT INTO ontology_projection_runs /* operation:projection-audit-create */ (
                    run_id, portfolio_id, account_id, tenant_id, world_id,
                    world_type, market_world_id, source_snapshot_at,
                    source_snapshot_fingerprint, first_observed_at, last_observed_at,
                    started_at, completed_at, activated_at, status, graph_store,
                    execution_namespace_id, engine_deployment_id, graph_database,
                    release_fingerprint, validation_cohort_id,
                    projection_mode, material_fingerprint, abox_snapshot_id,
                    active_abox_snapshot_id, tbox_version, tbox_fingerprint,
                    rulebox_rules_hash, entity_count, relation_count,
                    inference_generation_id, inference_status, source_symbols_json,
                    context_payload_json, result_payload_json, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    portfolio_id = VALUES(portfolio_id),
                    account_id = VALUES(account_id),
                    tenant_id = VALUES(tenant_id),
                    world_id = VALUES(world_id),
                    world_type = VALUES(world_type),
                    market_world_id = VALUES(market_world_id),
                    source_snapshot_at = VALUES(source_snapshot_at),
                    source_snapshot_fingerprint = VALUES(source_snapshot_fingerprint),
                    last_observed_at = VALUES(last_observed_at),
                    started_at = VALUES(started_at),
                    status = VALUES(status),
                    graph_store = VALUES(graph_store),
                    execution_namespace_id = VALUES(execution_namespace_id),
                    engine_deployment_id = VALUES(engine_deployment_id),
                    graph_database = VALUES(graph_database),
                    release_fingerprint = VALUES(release_fingerprint),
                    validation_cohort_id = VALUES(validation_cohort_id),
                    projection_mode = VALUES(projection_mode),
                    material_fingerprint = VALUES(material_fingerprint),
                    abox_snapshot_id = VALUES(abox_snapshot_id),
                    tbox_version = VALUES(tbox_version),
                    tbox_fingerprint = VALUES(tbox_fingerprint),
                    rulebox_rules_hash = VALUES(rulebox_rules_hash),
                    entity_count = VALUES(entity_count),
                    relation_count = VALUES(relation_count),
                    source_symbols_json = VALUES(source_symbols_json),
                    context_payload_json = VALUES(context_payload_json),
                    updated_at = VALUES(updated_at)
                """,
                self.values(run, stamp),
            )
        return run

    def complete(self, run: OntologyProjectionRun) -> OntologyProjectionRun:
        stamp = utc_now()
        with self.transaction() as connection:
            self._complete_with_connection(connection, run, stamp)
        return run

    @staticmethod
    def _complete_with_connection(connection, run: OntologyProjectionRun, stamp: str) -> None:
        connection.execute(
            """
                UPDATE ontology_projection_runs
                SET last_observed_at = %s,
                    completed_at = %s,
                    activated_at = %s,
                    status = %s,
                    graph_store = %s,
                    execution_namespace_id = %s,
                    engine_deployment_id = %s,
                    graph_database = %s,
                    release_fingerprint = %s,
                    validation_cohort_id = %s,
                    projection_mode = %s,
                    tenant_id = %s,
                    world_id = %s,
                    world_type = %s,
                    market_world_id = %s,
                    material_fingerprint = %s,
                    abox_snapshot_id = %s,
                    active_abox_snapshot_id = %s,
                    tbox_version = %s,
                    tbox_fingerprint = %s,
                    rulebox_rules_hash = %s,
                    entity_count = %s,
                    relation_count = %s,
                    inference_generation_id = %s,
                    inference_status = %s,
                    source_symbols_json = %s,
                    context_payload_json = %s,
                    result_payload_json = %s,
                    updated_at = %s
                WHERE run_id = %s
            """,
            (
                run.last_observed_at,
                run.completed_at,
                run.activated_at,
                run.status,
                run.graph_store,
                run.execution_namespace_id,
                run.engine_deployment_id,
                run.graph_database,
                run.release_fingerprint,
                run.validation_cohort_id,
                run.projection_mode,
                run.tenant_id,
                run.world_id,
                run.world_type,
                run.market_world_id,
                run.material_fingerprint,
                run.abox_snapshot_id,
                run.active_abox_snapshot_id,
                run.tbox_version,
                run.tbox_fingerprint,
                run.rulebox_rules_hash,
                int(run.entity_count or 0),
                int(run.relation_count or 0),
                run.inference_generation_id,
                run.inference_status,
                json_dumps(run.source_symbols),
                json_dumps(run.context_payload),
                json_dumps(run.result_payload),
                stamp,
                run.run_id,
            ),
        )

    def complete_with_execution_trace(
        self,
        run: OntologyProjectionRun,
        result: Dict[str, object],
    ) -> OntologyProjectionRun:
        """Commit the run result and its normalized stage/rule trace together."""
        stamp = utc_now()
        trace = reasoning_execution_trace_payload(
            run,
            result,
            settings=getattr(self, "runtime_settings", {}) or {},
        )
        with self.transaction() as connection:
            self._complete_with_connection(connection, run, stamp)
            slot_count = self._upsert_rule_result_slots_with_connection(
                connection,
                run,
                result,
                trace,
                stamp,
            )
            trace["stages"].append({
                "version": trace["version"],
                "stageKey": "rule-result-slot-persistence",
                "stageOrder": len(trace["stages"]) + 1,
                "worldId": run.world_id,
                "accountId": run.account_id,
                "inferenceGenerationId": trace.get("inferenceGenerationId"),
                "lane": trace["lane"],
                "status": "completed" if slot_count else "not-persisted",
                "outputCount": slot_count,
                "detail": {
                    "catalogueRuleCount": len(result.get("_ruleResultSlotCatalogRuleIds") or []),
                    "targetSymbolCount": len(run.source_symbols or []),
                    "unresolvedMatchRuleIds": sorted({
                        str(item.get("ruleId") or "") for item in trace["ruleOutcomes"]
                        if item.get("status") == "matched-target-unresolved"
                    }),
                },
            })
            trace["summary"]["stageCount"] = len(trace["stages"])
            self._replace_execution_trace_with_connection(connection, trace, stamp)
        return run

    def record_rule_result_slots(
        self,
        *,
        world_id: str,
        account_id: str,
        symbols: List[str],
        catalog_rule_ids: List[str],
        rulebox_rules_hash: str,
        tbox_fingerprint: str,
        scope_plan_fingerprint: str,
        source_abox_snapshot_id: str,
        source_snapshot_fingerprint: str,
        execution: Mapping[str, object],
        inference: Mapping[str, object],
        execution_namespace_id: str,
        engine_deployment_id: str,
        graph_database: str,
        release_fingerprint: str,
        validation_cohort_id: str = "",
        prior_rule_states_by_symbol: Mapping[str, object] = None,
        revision_vectors_by_symbol: Mapping[str, object] = None,
        source_run_id: str = "",
        tbox_version: str = "",
    ) -> Dict[str, object]:
        """Persist a coherent result-slot generation outside Portfolio audit.

        SharedPremiseWorld has its own factual and inference generations, so
        tying its result slots to a private Portfolio projection row would
        create a false ownership dependency. This method writes the same
        full-catalog proof format directly while reusing the established slot
        reconciliation and one-transaction bulk upsert implementation.
        """

        target_symbols = sorted({
            str(symbol or "").upper().strip()
            for symbol in symbols or []
            if str(symbol or "").strip()
        })
        catalog = sorted({
            str(rule_id or "").strip()
            for rule_id in catalog_rule_ids or []
            if str(rule_id or "").strip()
        })
        execution_values = dict(execution or {})
        inference_values = dict(inference or {})
        scope_fingerprint = str(
            (
                scope_plan_fingerprint.get("fingerprint")
                if isinstance(scope_plan_fingerprint, Mapping)
                else scope_plan_fingerprint
            )
            or ""
        ).strip()
        generation_id = str(
            inference_values.get("inferenceGenerationId") or ""
        ).strip()
        source_abox_id = str(
            inference_values.get("sourceAboxSnapshotId")
            or source_abox_snapshot_id
            or ""
        ).strip()
        required_identity = [
            world_id,
            target_symbols,
            catalog,
            rulebox_rules_hash,
            tbox_fingerprint,
            scope_fingerprint,
            source_abox_id,
            generation_id,
            execution_namespace_id,
            engine_deployment_id,
            graph_database,
            release_fingerprint,
        ]
        if (
            any(not value for value in required_identity)
            or str(execution_values.get("status") or "").lower() != "ok"
            or not bool(inference_values.get("generationAligned"))
        ):
            return {
                "status": "skipped-incomplete-result-slot-generation",
                "saved": False,
                "worldId": str(world_id or ""),
                "symbolCount": len(target_symbols),
                "catalogRuleCount": len(catalog),
            }
        full_rule_count = int(
            execution_values.get("nativeRuleSelectionFullRuleCount") or 0
        )
        if full_rule_count != len(catalog):
            return {
                "status": "skipped-result-slot-catalog-mismatch",
                "saved": False,
                "worldId": str(world_id or ""),
                "reportedRuleCount": full_rule_count,
                "catalogRuleCount": len(catalog),
            }
        prior_states = (
            dict(prior_rule_states_by_symbol or {})
            if isinstance(prior_rule_states_by_symbol, Mapping)
            else {}
        )
        if bool(execution_values.get("nativeRuleSelectionApplied")) and not prior_states:
            return {
                "status": "skipped-missing-prior-result-slot-proof",
                "saved": False,
                "worldId": str(world_id or ""),
            }
        if len(target_symbols) > 1:
            reported_matches = {
                str(rule_id or "").strip()
                for key in ["typedbNativeRuleMatchedRuleIds", "matchedRuleIds"]
                for rule_id in (
                    execution_values.get(key)
                    or inference_values.get(key)
                    or []
                )
                if str(rule_id or "").strip()
            }
            precise_trace_rules = {
                str(trace.get("ruleId") or trace.get("sourceRuleId") or "").strip()
                for trace in inference_values.get("traces") or []
                if isinstance(trace, Mapping)
                and str(trace.get("symbol") or "").strip()
            }
            unresolved_matches = sorted(reported_matches - precise_trace_rules)
            if unresolved_matches:
                return {
                    "status": "skipped-unresolved-match-target",
                    "saved": False,
                    "worldId": str(world_id or ""),
                    "symbolCount": len(target_symbols),
                    "unresolvedRuleIds": unresolved_matches,
                }

        run_id = str(source_run_id or "").strip() or (
            "world-rule-slots:" + generation_id
        )
        run = projection_run_from_payload({
            "runId": run_id,
            "portfolioId": str(world_id or ""),
            "accountId": str(account_id or ""),
            "tenantId": "shared" if not str(account_id or "").strip() else "local",
            "worldId": str(world_id or ""),
            "worldType": "SharedPremiseWorld" if not str(account_id or "").strip() else "PortfolioWorld",
            "sourceSnapshotFingerprint": str(
                source_snapshot_fingerprint or source_abox_id
            ),
            "status": "ok",
            "graphStore": "typedb",
            "executionNamespaceId": str(execution_namespace_id or ""),
            "engineDeploymentId": str(engine_deployment_id or ""),
            "graphDatabase": str(graph_database or ""),
            "releaseFingerprint": str(release_fingerprint or ""),
            "validationCohortId": str(validation_cohort_id or ""),
            "projectionMode": "direct-world-rule-result-slots",
            "materialFingerprint": str(source_snapshot_fingerprint or source_abox_id),
            "aboxSnapshotId": source_abox_id,
            "activeAboxSnapshotId": source_abox_id,
            "tboxVersion": str(tbox_version or ""),
            "tboxFingerprint": str(tbox_fingerprint or ""),
            "ruleboxRulesHash": str(rulebox_rules_hash or ""),
            "inferenceGenerationId": generation_id,
            "inferenceStatus": str(inference_values.get("status") or "ok"),
            "sourceSymbols": target_symbols,
            "context": {
                "scopeTopology": {
                    "inferenceReuseScopePlanFingerprint": str(
                        scope_fingerprint
                    ),
                },
                "reasoningRequest": {
                    "revisionVectorsBySymbol": dict(
                        revision_vectors_by_symbol or {}
                    ),
                },
            },
        })
        rule_outcomes = []
        for trace in inference_values.get("traces") or []:
            if not isinstance(trace, Mapping):
                continue
            rule_id = str(
                trace.get("ruleId") or trace.get("sourceRuleId") or ""
            ).strip()
            if rule_id not in catalog:
                continue
            symbol = str(trace.get("symbol") or "").upper().strip()
            rule_outcomes.append({
                "ruleId": rule_id,
                "ruleVersion": str(trace.get("ruleVersion") or ""),
                "matched": True,
                "matchedTargetSymbols": [symbol] if symbol else [],
                "targetSymbols": target_symbols,
                "matchIdentityComplete": bool(symbol) or len(target_symbols) == 1,
            })
        result = {
            "status": "ok",
            "ruleboxExecution": execution_values,
            "inferenceBox": inference_values,
            "inferenceReuseProof": {
                "scopePlanFingerprint": scope_fingerprint,
            },
            "_ruleResultSlotCatalogRuleIds": catalog,
            "_priorRuleStatesBySymbol": prior_states,
        }
        trace = {
            "inferenceGenerationId": generation_id,
            "ruleOutcomes": rule_outcomes,
        }
        stamp = utc_now()
        with self.transaction() as connection:
            written_slot_count = self._upsert_rule_result_slots_with_connection(
                connection,
                run,
                result,
                trace,
                stamp,
            )
        expected_slot_count = len(target_symbols) * len(catalog)
        saved = written_slot_count == expected_slot_count
        return {
            "status": "ok" if saved else "skipped-incomplete-result-slot-write",
            "saved": saved,
            "worldId": str(world_id or ""),
            "inferenceGenerationId": generation_id,
            "sourceAboxSnapshotId": source_abox_id,
            "symbolCount": len(target_symbols),
            "catalogRuleCount": len(catalog),
            "slotCount": written_slot_count,
            "expectedSlotCount": expected_slot_count,
            "selectionApplied": bool(
                execution_values.get("nativeRuleSelectionApplied")
            ),
        }

    @staticmethod
    def _bulk_execute(connection, sql: str, rows: List[tuple]) -> None:
        if not rows:
            return
        executemany = getattr(connection, "executemany", None)
        if callable(executemany):
            executemany(sql, rows)
            return
        for row in rows:
            connection.execute(sql, row)

    def _replace_execution_trace_with_connection(
        self,
        connection,
        trace: Dict[str, object],
        stamp: str,
    ) -> None:
        run_id = str(trace.get("runId") or "").strip()
        if not run_id:
            return
        connection.execute(
            "DELETE FROM ontology_reasoning_run_stages WHERE run_id = %s",
            (run_id,),
        )
        connection.execute(
            "DELETE FROM ontology_reasoning_rule_runs WHERE run_id = %s",
            (run_id,),
        )
        stage_rows = [
            (
                run_id,
                str(item.get("stageKey") or ""),
                str(item.get("version") or ""),
                str(item.get("worldId") or ""),
                str(item.get("accountId") or ""),
                str(item.get("inferenceGenerationId") or trace.get("inferenceGenerationId") or ""),
                str(item.get("lane") or "CORE_REASONING"),
                int(item.get("stageOrder") or 0),
                str(item.get("status") or ""),
                str(item.get("startedAt") or ""),
                str(item.get("completedAt") or ""),
                int(item.get("durationMs") or 0),
                int(item.get("inputCount") or 0),
                int(item.get("outputCount") or 0),
                json_dumps(item.get("detail") or {}),
                stamp,
                stamp,
            )
            for item in trace.get("stages") or []
            if isinstance(item, dict) and str(item.get("stageKey") or "").strip()
        ]
        self._bulk_execute(
            connection,
            """
            INSERT INTO ontology_reasoning_run_stages (
                run_id, stage_key, trace_version, world_id, account_id,
                inference_generation_id, lane,
                stage_order, status, started_at, completed_at, duration_ms,
                input_count, output_count, detail_json, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            stage_rows,
        )
        rule_rows = [
            (
                run_id,
                str(item.get("ruleRunKey") or ""),
                str(item.get("version") or ""),
                str(item.get("worldId") or ""),
                str(item.get("accountId") or ""),
                str(item.get("inferenceGenerationId") or trace.get("inferenceGenerationId") or ""),
                str(item.get("lane") or "CORE_REASONING"),
                str(item.get("stageKey") or "native-rule-evaluation"),
                str(item.get("ruleId") or ""),
                str(item.get("ruleVersion") or ""),
                str(item.get("status") or ""),
                str(item.get("selectedReason") or ""),
                str(item.get("queryMode") or ""),
                int(item.get("queryCount") or 0),
                int(item.get("durationMs") or 0),
                int(item.get("queryDurationMs") or 0),
                json_dumps(item.get("targetSymbols") or []),
                1 if item.get("matched") else 0,
                1 if item.get("reused") else 0,
                str(item.get("costClass") or "fast"),
                str(item.get("failureReason") or "")[:1000],
                json_dumps(item.get("detail") or {}),
                stamp,
                stamp,
            )
            for item in trace.get("rules") or []
            if isinstance(item, dict)
            and str(item.get("ruleRunKey") or "").strip()
            and str(item.get("ruleId") or "").strip()
        ]
        self._bulk_execute(
            connection,
            """
            INSERT INTO ontology_reasoning_rule_runs (
                run_id, rule_run_key, trace_version, world_id, account_id,
                inference_generation_id, lane, stage_key, rule_id, rule_version,
                status, selected_reason,
                query_mode, query_count, duration_ms, query_duration_ms,
                target_symbols_json, matched, reused, cost_class,
                failure_reason, detail_json, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            rule_rows,
        )

    def _upsert_rule_result_slots_with_connection(
        self,
        connection,
        run: OntologyProjectionRun,
        result: Mapping[str, object],
        trace: Mapping[str, object],
        stamp: str,
    ) -> int:
        """Persist one coherent full-catalog proof for every target symbol.

        Incremental TypeDB execution may evaluate only changed rules. The
        resulting slot generation still has to be complete: unaffected states
        are inherited from one previously coherent generation, then every
        executed rule is replaced by the current TypeDB outcome. This table is
        an execution proof and never evaluates a rule itself.
        """
        inference = (
            dict(result.get("inferenceBox") or {})
            if isinstance(result.get("inferenceBox"), Mapping)
            else {}
        )
        execution = (
            dict(result.get("ruleboxExecution") or {})
            if isinstance(result.get("ruleboxExecution"), Mapping)
            else {}
        )
        slot_rulebox_rules_hash = str(
            result.get("_ruleResultSlotRulesHash")
            or run.rulebox_rules_hash
            or ""
        ).strip()
        generation_id = str(
            inference.get("inferenceGenerationId")
            or trace.get("inferenceGenerationId")
            or ""
        ).strip()
        if (
            str(result.get("status") or "").lower() != "ok"
            or str(execution.get("status") or "").lower() != "ok"
            or not bool(inference.get("generationAligned"))
            or not generation_id
            or not slot_rulebox_rules_hash
            or not str(run.tbox_fingerprint or "").strip()
        ):
            return 0
        catalog_rule_ids = sorted({
            str(rule_id or "").strip()
            for rule_id in result.get("_ruleResultSlotCatalogRuleIds") or []
            if str(rule_id or "").strip()
        })
        catalog_rule_count = len(catalog_rule_ids)
        reported_rule_count = max(
            0,
            int(execution.get("nativeRuleSelectionFullRuleCount") or 0),
        )
        if not catalog_rule_count or reported_rule_count != catalog_rule_count:
            return 0
        namespace_id = str(run.execution_namespace_id or "").strip()
        deployment_id = str(run.engine_deployment_id or "").strip()
        graph_database = str(run.graph_database or "").strip()
        release_fingerprint = str(run.release_fingerprint or "").strip()
        if not all([namespace_id, deployment_id, graph_database, release_fingerprint]):
            return 0
        proof = (
            dict(result.get("inferenceReuseProof") or {})
            if isinstance(result.get("inferenceReuseProof"), Mapping)
            else {}
        )
        context = dict(run.context_payload or {})
        topology = (
            dict(context.get("scopeTopology") or {})
            if isinstance(context.get("scopeTopology"), Mapping)
            else {}
        )
        request = (
            dict(context.get("reasoningRequest") or {})
            if isinstance(context.get("reasoningRequest"), Mapping)
            else {}
        )
        revision_vectors = (
            dict(request.get("revisionVectorsBySymbol") or {})
            if isinstance(request.get("revisionVectorsBySymbol"), Mapping)
            else {}
        )
        scope_fingerprint = str(
            proof.get("scopePlanFingerprint")
            or topology.get("inferenceReuseScopePlanFingerprint")
            or ""
        ).strip()
        source_abox_snapshot_id = str(
            inference.get("sourceAboxSnapshotId")
            or run.abox_snapshot_id
            or ""
        ).strip()
        if not source_abox_snapshot_id or not scope_fingerprint:
            return 0
        targets = sorted({
            str(symbol or "").upper().strip()
            for symbol in run.source_symbols or []
            if str(symbol or "").strip()
        })
        if not targets:
            return 0
        prior_states = (
            dict(result.get("_priorRuleStatesBySymbol") or {})
            if isinstance(result.get("_priorRuleStatesBySymbol"), Mapping)
            else {}
        )
        inherit_prior_generation = bool(prior_states)
        states_by_symbol: Dict[str, Dict[str, bool]] = {}
        missing_prior_rule_ids_by_symbol: Dict[str, set] = {}
        for symbol in targets:
            previous = prior_states.get(symbol)
            previous = dict(previous or {}) if isinstance(previous, Mapping) else {}
            if inherit_prior_generation and not set(previous).issubset(catalog_rule_ids):
                return 0
            missing_prior_rule_ids_by_symbol[symbol] = (
                set(catalog_rule_ids) - set(previous)
            )
            states_by_symbol[symbol] = {
                rule_id: (
                    str(previous.get(rule_id) or "").strip().lower() == "matched"
                    if inherit_prior_generation and rule_id in previous
                    else False
                )
                for rule_id in catalog_rule_ids
            }
        reported_executed_rule_ids = (
            execution.get("nativeRuleSelectionExecutedRuleIds")
            or execution.get("executedRuleIds")
            or []
        )
        full_evaluation = bool(
            not execution.get("nativeRuleSelectionApplied")
            and execution.get("nativeInferenceEvaluationComplete")
        )
        executed_rule_ids = {
            str(rule_id or "").strip()
            for rule_id in (
                reported_executed_rule_ids
                or (catalog_rule_ids if full_evaluation else [])
            )
            if str(rule_id or "").strip() in states_by_symbol[targets[0]]
        }
        if not executed_rule_ids:
            return 0
        if any(
            missing_rule_ids - executed_rule_ids
            for missing_rule_ids in missing_prior_rule_ids_by_symbol.values()
        ):
            # Never manufacture a not-matched slot for a rule absent from both
            # the predecessor proof and the current native TypeDB execution.
            return 0
        for states in states_by_symbol.values():
            for rule_id in executed_rule_ids:
                states[rule_id] = False
        rule_versions: Dict[str, str] = {}
        matched_rule_ids = set()
        precise_matches = set()
        unresolved_match_rule_ids = set()
        for item in trace.get("ruleOutcomes") or trace.get("rules") or []:
            if not isinstance(item, Mapping):
                continue
            rule_id = str(item.get("ruleId") or "").strip()
            if rule_id not in executed_rule_ids:
                continue
            rule_versions[rule_id] = str(item.get("ruleVersion") or "")
            if item.get("status") == "matched-target-unresolved":
                return 0
            if not bool(item.get("matched")):
                continue
            matched_rule_ids.add(rule_id)
            raw_precise = item.get("matchedTargetSymbols")
            identity_complete = item.get("matchIdentityComplete") is not False
            context_targets = item.get("contextTargetSymbols") or []
            if identity_complete and item.get("matchedContextSourceIds") and context_targets:
                # A shared account policy was natively evaluated for this
                # batch. Cache its applicability without claiming a stock
                # hypothesis; exact context identity stays in the trace.
                precise_matches.add(rule_id)
                for symbol in set(context_targets).intersection(targets):
                    states_by_symbol[symbol][rule_id] = True
                continue
            if (
                identity_complete
                and isinstance(raw_precise, (list, tuple, set))
                and raw_precise
            ):
                matched_targets = {
                    str(symbol or "").upper().strip()
                    for symbol in raw_precise
                    if str(symbol or "").strip()
                }
                precise_matches.add(rule_id)
            else:
                matched_targets = set(targets) if len(targets) == 1 else set()
                if not matched_targets:
                    unresolved_match_rule_ids.add(rule_id)
            for symbol in matched_targets.intersection(targets):
                states_by_symbol[symbol][rule_id] = True
        for key in ["typedbNativeRuleMatchedRuleIds", "matchedRuleIds"]:
            matched_rule_ids.update({
                str(rule_id or "").strip()
                for rule_id in execution.get(key) or inference.get(key) or result.get(key) or []
                if str(rule_id or "").strip() in executed_rule_ids
            })
        # A complete result-slot generation must prove each target outcome.
        # An aggregate rule-level match cannot provide that proof for a batch.
        unresolved_match_rule_ids.update(
            matched_rule_ids.difference(precise_matches)
        )
        unresolved_match_rule_ids.difference_update(precise_matches)
        if len(targets) > 1 and unresolved_match_rule_ids:
            return 0
        for rule_id in matched_rule_ids.difference(precise_matches):
            if any(states[rule_id] for states in states_by_symbol.values()):
                continue
            states_by_symbol[targets[0]][rule_id] = True
        common_input_fingerprint = hashlib.sha256("|".join([
            namespace_id,
            str(run.source_snapshot_fingerprint or ""),
            source_abox_snapshot_id,
            generation_id,
            scope_fingerprint,
            slot_rulebox_rules_hash,
            str(run.tbox_fingerprint or ""),
        ]).encode("utf-8")).hexdigest()
        slot_rows = []
        for symbol, states in sorted(states_by_symbol.items()):
            for rule_id, symbol_matched in sorted(states.items()):
                revision_vector = revision_vectors.get(symbol)
                revision_vector = (
                    dict(revision_vector or {})
                    if isinstance(revision_vector, Mapping)
                    else {}
                )
                slot_rows.append((
                    namespace_id,
                    deployment_id,
                    graph_database,
                    release_fingerprint,
                    str(run.validation_cohort_id or ""),
                    str(run.world_id or ""),
                    str(run.account_id or ""),
                    symbol,
                    rule_id,
                    rule_versions.get(rule_id, ""),
                    slot_rulebox_rules_hash,
                    str(run.tbox_fingerprint or ""),
                    scope_fingerprint,
                    "matched" if symbol_matched else "not-matched",
                    1 if symbol_matched else 0,
                    catalog_rule_count,
                    generation_id,
                    source_abox_snapshot_id,
                    str(run.run_id or ""),
                    common_input_fingerprint,
                    json_dumps(revision_vector),
                    stamp,
                    stamp,
                ))
        self._bulk_execute(
            connection,
            """
            INSERT INTO ontology_reasoning_rule_result_slots (
                execution_namespace_id, engine_deployment_id, graph_database,
                release_fingerprint, validation_cohort_id,
                world_id, account_id, symbol, rule_id, rule_version,
                rulebox_rules_hash, tbox_fingerprint, scope_plan_fingerprint,
                result_state, matched, catalog_rule_count,
                inference_generation_id, source_abox_snapshot_id, source_run_id,
                input_fingerprint, revision_vector_json, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                engine_deployment_id = VALUES(engine_deployment_id),
                graph_database = VALUES(graph_database),
                release_fingerprint = VALUES(release_fingerprint),
                validation_cohort_id = VALUES(validation_cohort_id),
                account_id = VALUES(account_id), rule_version = VALUES(rule_version),
                rulebox_rules_hash = VALUES(rulebox_rules_hash),
                tbox_fingerprint = VALUES(tbox_fingerprint),
                scope_plan_fingerprint = VALUES(scope_plan_fingerprint),
                result_state = VALUES(result_state), matched = VALUES(matched),
                catalog_rule_count = VALUES(catalog_rule_count),
                inference_generation_id = VALUES(inference_generation_id),
                source_abox_snapshot_id = VALUES(source_abox_snapshot_id),
                source_run_id = VALUES(source_run_id),
                input_fingerprint = VALUES(input_fingerprint),
                revision_vector_json = VALUES(revision_vector_json),
                updated_at = VALUES(updated_at)
            """,
            slot_rows,
        )
        return len(slot_rows)

    def active_rule_result_slot_context(
        self,
        world_id: str,
        account_id: str,
        symbols: List[str],
        rulebox_rules_hash: str,
        tbox_fingerprint: str,
        expected_rule_count: int,
        execution_namespace_id: str = "",
        engine_deployment_id: str = "",
        graph_database: str = "",
        release_fingerprint: str = "",
        catalog_rule_ids: List[str] = None,
    ) -> Dict[str, object]:
        """Return prior matches only from one coherent generation per target."""
        targets = sorted({
            str(symbol or "").upper().strip()
            for symbol in symbols or []
            if str(symbol or "").strip()
        })
        expected = max(0, int(expected_rule_count or 0))
        catalog = sorted({
            str(rule_id or "").strip()
            for rule_id in catalog_rule_ids or []
            if str(rule_id or "").strip()
        })
        if catalog and len(catalog) != expected:
            return {
                "reusable": False,
                "reason": "result-slot-catalog-request-mismatch",
                "expectedRuleCount": expected,
                "catalogRuleCount": len(catalog),
            }
        if (
            not str(world_id or "").strip()
            or not str(execution_namespace_id or "").strip()
            or not targets
            or not str(rulebox_rules_hash or "").strip()
            or not str(tbox_fingerprint or "").strip()
            or not expected
        ):
            return {"reusable": False, "reason": "incomplete-result-slot-request"}
        placeholders = ", ".join(["%s"] * len(targets))
        with self.connect() as connection:
            clauses = [
                "execution_namespace_id = %s", "world_id = %s", "account_id = %s",
                "rulebox_rules_hash = %s", "tbox_fingerprint = %s",
            ]
            params: List[object] = [
                str(execution_namespace_id or ""), str(world_id or ""),
                str(account_id or ""), str(rulebox_rules_hash or ""),
                str(tbox_fingerprint or ""),
            ]
            # The application release is provenance, not executable rule
            # identity. Queue/UI/collector-only releases may reuse slots when
            # the deployment, graph, TBox, RuleBox and native-engine namespace
            # remain compatible. Native evaluation changes must instead bump
            # the execution namespace version.
            for column, value in [
                ("engine_deployment_id", engine_deployment_id),
                ("graph_database", graph_database),
            ]:
                if str(value or "").strip():
                    clauses.append(column + " = %s")
                    params.append(str(value or "").strip())
            params.extend(targets)
            rows = connection.execute(
                "SELECT symbol, rule_id, matched, catalog_rule_count, inference_generation_id, "
                "source_abox_snapshot_id, source_run_id, scope_plan_fingerprint, "
                "input_fingerprint, execution_namespace_id, revision_vector_json "
                "FROM ontology_reasoning_rule_result_slots "
                "WHERE " + " AND ".join(clauses) + " AND symbol IN (" + placeholders + ")",
                tuple(params),
            ).fetchall()
        by_symbol = {symbol: {} for symbol in targets}
        provenance_by_symbol = {symbol: set() for symbol in targets}
        catalog_counts_by_symbol = {symbol: set() for symbol in targets}
        revision_vectors_by_symbol = {symbol: set() for symbol in targets}
        revision_vector_counts_by_symbol = {
            symbol: 0 for symbol in targets
        }
        for row in rows or []:
            symbol = str(row.get("symbol") or "").upper().strip()
            rule_id = str(row.get("rule_id") or "").strip()
            if symbol not in by_symbol or not rule_id:
                continue
            by_symbol[symbol][rule_id] = bool(row.get("matched"))
            catalog_counts_by_symbol[symbol].add(int(row.get("catalog_rule_count") or 0))
            provenance = tuple(
                str(row.get(key) or "").strip()
                for key in [
                    "inference_generation_id", "source_abox_snapshot_id", "source_run_id",
                    "scope_plan_fingerprint", "input_fingerprint", "execution_namespace_id",
                ]
            )
            provenance_by_symbol[symbol].add(provenance)
            revision_vector = _json_loads(
                row.get("revision_vector_json"), {}
            )
            revision_vector = (
                {
                    str(key or "").strip(): str(value or "").strip()
                    for key, value in revision_vector.items()
                    if str(key or "").strip() and str(value or "").strip()
                }
                if isinstance(revision_vector, Mapping)
                else {}
            )
            if revision_vector:
                revision_vectors_by_symbol[symbol].add(
                    json_dumps(revision_vector)
                )
                revision_vector_counts_by_symbol[symbol] += 1
        incomplete = [
            symbol for symbol, states in by_symbol.items()
            if len(states) != expected
            or catalog_counts_by_symbol[symbol] != {expected}
        ]
        if incomplete:
            # One batch may contain a fully warmed symbol and a newly tracked
            # symbol.  Existing per-rule outcomes are still a coherent proof;
            # execute every missing rule for the cold symbols and reconcile a
            # new full generation.  Without the explicit catalog identity we
            # retain the conservative legacy response.
            unexpected = {
                symbol: sorted(set(states) - set(catalog))
                for symbol, states in by_symbol.items()
                if set(states) - set(catalog)
            } if catalog else {}
            present_provenance_incoherent = [
                symbol
                for symbol, provenance in provenance_by_symbol.items()
                if by_symbol[symbol]
                and (len(provenance) != 1 or not all(next(iter(provenance), ())))
            ]
            present_revision_incoherent = [
                symbol
                for symbol, revisions in revision_vectors_by_symbol.items()
                if len(revisions) > 1
            ]
            if (
                catalog
                and not unexpected
                and not present_provenance_incoherent
                and not present_revision_incoherent
            ):
                missing_by_symbol = {
                    symbol: sorted(set(catalog) - set(states))
                    for symbol, states in by_symbol.items()
                    if set(catalog) - set(states)
                }
                missing_rule_ids = sorted({
                    rule_id
                    for values in missing_by_symbol.values()
                    for rule_id in values
                })
                matched_rule_ids = sorted({
                    rule_id
                    for states in by_symbol.values()
                    for rule_id, matched in states.items()
                    if matched
                })
                return {
                    "reusable": True,
                    "selectionReusable": True,
                    "fullGenerationReusable": False,
                    "coverageComplete": False,
                    "partialCatalogProof": True,
                    "proofSource": "typedb-rule-result-slots",
                    "reason": "result-slot-catalog-coverage-partial",
                    "expectedRuleCount": expected,
                    "coveredRuleCountBySymbol": {
                        symbol: len(states)
                        for symbol, states in by_symbol.items()
                    },
                    "incompleteSymbols": incomplete,
                    "missingRuleIdsBySymbol": missing_by_symbol,
                    "candidateRuleIds": missing_rule_ids,
                    "matchedRuleIds": matched_rule_ids,
                    "matchedRuleCount": len(matched_rule_ids),
                    "ruleStatesBySymbol": {
                        symbol: {
                            rule_id: "matched" if matched else "not-matched"
                            for rule_id, matched in sorted(states.items())
                        }
                        for symbol, states in sorted(by_symbol.items())
                    },
                    "revisionVectorsBySymbol": {
                        symbol: dict(_json_loads(next(iter(revisions)), {}) or {})
                        for symbol, revisions in sorted(revision_vectors_by_symbol.items())
                        if len(revisions) == 1
                    },
                    "revisionVectorCoverageCompleteBySymbol": {
                        symbol: bool(
                            by_symbol[symbol]
                            and revision_vector_counts_by_symbol.get(symbol) == len(by_symbol[symbol])
                            and len(revision_vectors_by_symbol.get(symbol) or set()) == 1
                        )
                        for symbol in targets
                    },
                    "reusedTargetSymbols": [
                        symbol for symbol in targets if by_symbol[symbol]
                    ],
                    "coldTargetSymbols": [
                        symbol for symbol in targets if not by_symbol[symbol]
                    ],
                    "executionNamespaceId": str(execution_namespace_id or ""),
                }
            return {
                "reusable": False,
                "proofSource": "typedb-rule-result-slots",
                "reason": "result-slot-catalog-coverage-incomplete",
                "expectedRuleCount": expected,
                "coveredRuleCountBySymbol": {
                    symbol: len(states) for symbol, states in by_symbol.items()
                },
                "incompleteSymbols": incomplete,
            }
        incoherent = [
            symbol
            for symbol, provenance in provenance_by_symbol.items()
            if len(provenance) != 1 or not all(next(iter(provenance), ()))
        ]
        if incoherent:
            return {
                "reusable": False,
                "proofSource": "typedb-rule-result-slots",
                "reason": "result-slot-generation-incoherent",
                "expectedRuleCount": expected,
                "incoherentSymbols": incoherent,
            }
        revision_incoherent = [
            symbol
            for symbol, revisions in revision_vectors_by_symbol.items()
            if len(revisions) > 1
        ]
        if revision_incoherent:
            return {
                "reusable": False,
                "proofSource": "typedb-rule-result-slots",
                "reason": "result-slot-revision-vector-incoherent",
                "expectedRuleCount": expected,
                "incoherentSymbols": revision_incoherent,
            }
        provenances = {
            symbol: next(iter(values))
            for symbol, values in provenance_by_symbol.items()
        }
        matched_rule_ids = sorted({
            rule_id
            for states in by_symbol.values()
            for rule_id, matched in states.items()
            if matched
        })
        full_generation_reusable = len(set(provenances.values())) == 1
        return {
            "reusable": True,
            "selectionReusable": True,
            "fullGenerationReusable": full_generation_reusable,
            "coverageComplete": True,
            "partialCatalogProof": False,
            "proofSource": "typedb-rule-result-slots",
            "matchedRuleIds": matched_rule_ids,
            "matchedRuleCount": len(matched_rule_ids),
            "expectedRuleCount": expected,
            "coveredRuleCountBySymbol": {
                symbol: len(states) for symbol, states in by_symbol.items()
            },
            "ruleStatesBySymbol": {
                symbol: {
                    rule_id: "matched" if matched else "not-matched"
                    for rule_id, matched in sorted(states.items())
                }
                for symbol, states in sorted(by_symbol.items())
            },
            "revisionVectorsBySymbol": {
                symbol: dict(
                    _json_loads(next(iter(revisions)), {}) or {}
                )
                for symbol, revisions in sorted(
                    revision_vectors_by_symbol.items()
                )
                if (
                    len(revisions) == 1
                    and revision_vector_counts_by_symbol.get(symbol) == expected
                )
            },
            "revisionVectorCoverageCompleteBySymbol": {
                symbol: bool(
                    revision_vector_counts_by_symbol.get(symbol) == expected
                    and len(revision_vectors_by_symbol.get(symbol) or set()) == 1
                )
                for symbol in targets
            },
            "reusedTargetSymbols": targets,
            "executionNamespaceId": str(execution_namespace_id or ""),
            "inferenceGenerationId": ",".join(sorted({item[0] for item in provenances.values()}))[:640],
            "proofRunId": ",".join(sorted({item[2] for item in provenances.values()}))[:640],
            "sourceAboxSnapshotId": ",".join(sorted({item[1] for item in provenances.values()}))[:640],
            "scopePlanFingerprint": ",".join(sorted({item[3] for item in provenances.values()}))[:640],
            "fallbackReason": "",
        }

    def rule_result_slot_summary(
        self,
        world_id: str = "",
        account_id: str = "",
        symbols: List[str] = None,
        limit: int = 5000,
        execution_namespace_id: str = "",
    ) -> Dict[str, object]:
        """Expose bounded current slot coverage for the ontology ledger UI."""
        clauses = []
        params: List[object] = []
        if str(world_id or "").strip():
            clauses.append("world_id = %s")
            params.append(str(world_id or "").strip())
        if str(account_id or "").strip():
            clauses.append("account_id = %s")
            params.append(str(account_id or "").strip())
        if str(execution_namespace_id or "").strip():
            clauses.append("execution_namespace_id = %s")
            params.append(str(execution_namespace_id or "").strip())
        targets = sorted({
            str(symbol or "").upper().strip()
            for symbol in symbols or []
            if str(symbol or "").strip()
        })
        if targets:
            clauses.append("symbol IN (" + ", ".join(["%s"] * len(targets)) + ")")
            params.extend(targets)
        sql = (
            "SELECT execution_namespace_id, engine_deployment_id, graph_database, "
            "release_fingerprint, world_id, account_id, symbol, rule_id, rule_version, "
            "rulebox_rules_hash, tbox_fingerprint, result_state, matched, "
            "catalog_rule_count, inference_generation_id, source_abox_snapshot_id, "
            "source_run_id, scope_plan_fingerprint, input_fingerprint, revision_vector_json, updated_at "
            "FROM ontology_reasoning_rule_result_slots"
        )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC, symbol ASC, rule_id ASC LIMIT %s"
        params.append(max(1, min(10000, int(limit or 5000))))
        with self.connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        by_symbol: Dict[str, Dict[str, object]] = {}
        for row in rows or []:
            symbol = str(row.get("symbol") or "").upper().strip()
            if not symbol:
                continue
            namespace_id = str(row.get("execution_namespace_id") or "")
            world = str(row.get("world_id") or "")
            account = str(row.get("account_id") or "")
            rules_hash = str(row.get("rulebox_rules_hash") or "")
            # SharedPremiseWorld and PortfolioWorld deliberately use different
            # executable catalogues. Combining them by namespace and symbol
            # turns two complete proofs (104 + 116) into one false 220/116
            # coverage failure on the operational surface.
            summary_key = "|".join([
                namespace_id,
                world,
                account,
                rules_hash,
                symbol,
            ])
            target = by_symbol.setdefault(summary_key, {
                "symbol": symbol,
                "worldId": world,
                "accountId": account,
                "worldType": "SharedPremiseWorld" if not account else "PortfolioWorld",
                "executionNamespaceId": namespace_id,
                "engineDeploymentId": str(row.get("engine_deployment_id") or ""),
                "graphDatabase": str(row.get("graph_database") or ""),
                "releaseFingerprint": str(row.get("release_fingerprint") or ""),
                "coveredRuleCount": 0,
                "catalogRuleCount": 0,
                "matchedRuleCount": 0,
                "matchedRuleIds": [],
                "ruleboxRulesHash": rules_hash,
                "tboxFingerprint": str(row.get("tbox_fingerprint") or ""),
                "latestUpdatedAt": str(row.get("updated_at") or ""),
                "provenance": set(),
            })
            target["coveredRuleCount"] = int(target["coveredRuleCount"] or 0) + 1
            target["catalogRuleCount"] = max(
                int(target["catalogRuleCount"] or 0),
                int(row.get("catalog_rule_count") or 0),
            )
            target["provenance"].add((
                str(row.get("inference_generation_id") or ""),
                str(row.get("source_run_id") or ""),
                str(row.get("source_abox_snapshot_id") or ""),
                str(row.get("scope_plan_fingerprint") or ""),
                str(row.get("input_fingerprint") or ""),
            ))
            if bool(row.get("matched")):
                target["matchedRuleCount"] = int(target["matchedRuleCount"] or 0) + 1
                target["matchedRuleIds"].append(str(row.get("rule_id") or ""))
        for target in by_symbol.values():
            coherent = len(target["provenance"]) == 1 and all(
                next(iter(target["provenance"]), ())
            )
            target["coverageComplete"] = bool(
                int(target.get("catalogRuleCount") or 0)
                and int(target.get("coveredRuleCount") or 0) == int(target.get("catalogRuleCount") or 0)
                and coherent
            )
            target["generationCoherent"] = coherent
            target.pop("provenance", None)
        return {
            "status": "ok",
            "slotCount": len(rows or []),
            "symbolCount": len(by_symbol),
            "completeSymbolCount": len([
                item for item in by_symbol.values() if item.get("coverageComplete")
            ]),
            "symbols": list(by_symbol.values()),
        }

    def latest(
        self,
        account_id: str = "",
        limit: int = 50,
        world_id: str = "",
        execution_namespace_id: str = "",
        engine_deployment_id: str = "",
        graph_database: str = "",
        release_fingerprint: str = "",
    ) -> List[Dict[str, object]]:
        clauses = []
        params: List[object] = []
        if account_id:
            clauses.append("account_id = %s")
            params.append(str(account_id or ""))
        if world_id:
            clauses.append("world_id = %s")
            params.append(str(world_id or ""))
        for column, value in [
            ("execution_namespace_id", execution_namespace_id),
            ("engine_deployment_id", engine_deployment_id),
            ("graph_database", graph_database),
            ("release_fingerprint", release_fingerprint),
        ]:
            if str(value or "").strip():
                clauses.append(column + " = %s")
                params.append(str(value or "").strip())
        sql = "SELECT * FROM ontology_projection_runs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC, run_id DESC LIMIT %s"
        params.append(max(1, min(500, int(limit or 50))))
        with self.connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [self.row_payload(row) for row in rows or []]

    def execution_trace(
        self,
        run_id: str = "",
        account_id: str = "",
        world_id: str = "",
        limit: int = 20,
    ) -> Dict[str, object]:
        """Read normalized execution history without querying TypeDB."""
        clauses = []
        params: List[object] = []
        if str(run_id or "").strip():
            clauses.append("run_id = %s")
            params.append(str(run_id).strip())
        if str(account_id or "").strip():
            clauses.append("account_id = %s")
            params.append(str(account_id).strip())
        if str(world_id or "").strip():
            clauses.append("world_id = %s")
            params.append(str(world_id).strip())
        bounded = max(1, min(100, int(limit or 20)))
        stage_sql = "SELECT * FROM ontology_reasoning_run_stages"
        if clauses:
            stage_sql += " WHERE " + " AND ".join(clauses)
        stage_sql += " ORDER BY updated_at DESC, run_id DESC, stage_order ASC LIMIT %s"
        stage_params = [*params, bounded * 40]
        with self.connect() as connection:
            stage_rows = connection.execute(stage_sql, stage_params).fetchall()
        run_ids = []
        for row in stage_rows or []:
            candidate = str(row.get("run_id") or "")
            if candidate and candidate not in run_ids:
                run_ids.append(candidate)
            if len(run_ids) >= bounded:
                break
        stage_rows = [row for row in stage_rows or [] if str(row.get("run_id") or "") in run_ids]
        rule_rows = []
        if run_ids:
            placeholders = ", ".join(["%s"] * len(run_ids))
            with self.connect() as connection:
                rule_rows = connection.execute(
                    "SELECT * FROM ontology_reasoning_rule_runs WHERE run_id IN ("
                    + placeholders
                    + ") ORDER BY updated_at DESC, duration_ms DESC, rule_id ASC",
                    run_ids,
                ).fetchall()
        grouped = {
            item: {
                "runId": item,
                "worldId": "",
                "accountId": "",
                "inferenceGenerationId": "",
                "lane": "",
                "updatedAt": "",
                "stages": [],
                "rules": [],
            }
            for item in run_ids
        }
        for row in stage_rows or []:
            item = self.stage_trace_row_payload(row)
            target = grouped.get(item["runId"])
            if not target:
                continue
            target.update({
                "worldId": item["worldId"],
                "accountId": item["accountId"],
                "inferenceGenerationId": item["inferenceGenerationId"],
                "lane": item["lane"],
                "updatedAt": max(str(target.get("updatedAt") or ""), item["updatedAt"]),
            })
            target["stages"].append(item)
        for row in rule_rows or []:
            item = self.rule_trace_row_payload(row)
            target = grouped.get(item["runId"])
            if target:
                target["rules"].append(item)
        runs = [grouped[item] for item in run_ids if item in grouped]
        return {
            "status": "ok",
            "runCount": len(runs),
            "runs": runs,
        }

    def execution_trace_for_inference_generation(
        self,
        inference_generation_id: str,
        account_id: str = "",
    ) -> Dict[str, object]:
        generation_id = str(inference_generation_id or "").strip()
        if not generation_id:
            return {
                "status": "unavailable",
                "reason": "Inference generation ID is missing.",
                "runCount": 0,
                "runs": [],
            }
        clauses = ["inference_generation_id = %s"]
        params: List[object] = [generation_id]
        if str(account_id or "").strip():
            clauses.append("account_id = %s")
            params.append(str(account_id).strip())
        with self.connect() as connection:
            cursor = connection.execute(
                "SELECT run_id FROM ontology_reasoning_run_stages WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC LIMIT 1",
                params,
            )
            if hasattr(cursor, "fetchone"):
                row = cursor.fetchone()
            else:
                rows = cursor.fetchall()
                row = rows[0] if rows else {}
        run_id = str((row or {}).get("run_id") or "") if isinstance(row, Mapping) else ""
        if not run_id:
            return {
                "status": "not-found",
                "reason": "No projection run was found for the inference generation.",
                "inferenceGenerationId": generation_id,
                "runCount": 0,
                "runs": [],
            }
        payload = self.execution_trace(run_id=run_id, limit=1)
        payload["inferenceGenerationId"] = generation_id
        return payload

    @staticmethod
    def stage_trace_row_payload(row: Dict[str, object]) -> Dict[str, object]:
        return {
            "runId": str(row.get("run_id") or ""),
            "stageKey": str(row.get("stage_key") or ""),
            "version": str(row.get("trace_version") or ""),
            "worldId": str(row.get("world_id") or ""),
            "accountId": str(row.get("account_id") or ""),
            "inferenceGenerationId": str(row.get("inference_generation_id") or ""),
            "lane": str(row.get("lane") or ""),
            "stageOrder": int(row.get("stage_order") or 0),
            "status": str(row.get("status") or ""),
            "startedAt": str(row.get("started_at") or ""),
            "completedAt": str(row.get("completed_at") or ""),
            "durationMs": int(row.get("duration_ms") or 0),
            "inputCount": int(row.get("input_count") or 0),
            "outputCount": int(row.get("output_count") or 0),
            "detail": _json_loads(row.get("detail_json"), {}),
            "updatedAt": str(row.get("updated_at") or ""),
        }

    @staticmethod
    def rule_trace_row_payload(row: Dict[str, object]) -> Dict[str, object]:
        return {
            "runId": str(row.get("run_id") or ""),
            "ruleRunKey": str(row.get("rule_run_key") or ""),
            "version": str(row.get("trace_version") or ""),
            "worldId": str(row.get("world_id") or ""),
            "accountId": str(row.get("account_id") or ""),
            "inferenceGenerationId": str(row.get("inference_generation_id") or ""),
            "lane": str(row.get("lane") or ""),
            "stageKey": str(row.get("stage_key") or ""),
            "ruleId": str(row.get("rule_id") or ""),
            "ruleVersion": str(row.get("rule_version") or ""),
            "status": str(row.get("status") or ""),
            "selectedReason": str(row.get("selected_reason") or ""),
            "queryMode": str(row.get("query_mode") or ""),
            "queryCount": int(row.get("query_count") or 0),
            "durationMs": int(row.get("duration_ms") or 0),
            "queryDurationMs": int(row.get("query_duration_ms") or 0),
            "targetSymbols": _json_loads(row.get("target_symbols_json"), []),
            "matched": bool(row.get("matched")),
            "reused": bool(row.get("reused")),
            "costClass": str(row.get("cost_class") or ""),
            "failureReason": str(row.get("failure_reason") or ""),
            "detail": _json_loads(row.get("detail_json"), {}),
            "updatedAt": str(row.get("updated_at") or ""),
        }

    def rule_runtime_summary(
        self,
        world_id: str = "",
        account_id: str = "",
        limit: int = 5000,
    ) -> Dict[str, object]:
        clauses = []
        params: List[object] = []
        if str(world_id or "").strip():
            clauses.append("world_id = %s")
            params.append(str(world_id).strip())
        if str(account_id or "").strip():
            clauses.append("account_id = %s")
            params.append(str(account_id).strip())
        sql = (
            "SELECT rule_id, status, matched, query_count, query_duration_ms, duration_ms, updated_at "
            "FROM ontology_reasoning_rule_runs"
        )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC LIMIT %s"
        params.append(max(1, min(10000, int(limit or 5000))))
        with self.connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        grouped: Dict[str, List[Dict[str, object]]] = {}
        audit_rows = []
        for row in rows or []:
            item = {
                "ruleId": str(row.get("rule_id") or ""),
                "status": str(row.get("status") or ""),
                "matched": bool(row.get("matched")),
                "queryCount": int(row.get("query_count") or 0),
                "queryDurationMs": int(row.get("query_duration_ms") or 0),
                "durationMs": int(row.get("duration_ms") or 0),
                "updatedAt": str(row.get("updated_at") or ""),
            }
            status = str(item.get("status") or "").lower()
            failed = any(token in status for token in ["error", "timeout", "failed", "blocked"])
            detailed = bool(
                item.get("matched")
                or int(item.get("queryCount") or 0) > 0
                or int(item.get("queryDurationMs") or 0) > 0
                or status in {"matched", "evaluated-no-match", "selected"}
                or failed
            )
            if not detailed:
                continue
            audit_rows.append(item)
            if item["ruleId"]:
                grouped.setdefault(item["ruleId"], []).append(item)
        summaries = []
        for rule_id, samples in grouped.items():
            durations = sorted(int(item.get("durationMs") or 0) for item in samples)
            p95_index = min(
                len(durations) - 1,
                max(0, ((95 * len(durations) + 99) // 100) - 1),
            )
            failed_samples = [
                item
                for item in samples
                if any(
                    token in str(item.get("status") or "").lower()
                    for token in ["error", "timeout", "failed", "blocked"]
                )
            ]
            summaries.append({
                "ruleId": rule_id,
                "sampleCount": len(samples),
                "queriedCount": len([item for item in samples if int(item.get("queryCount") or 0) > 0]),
                "matchedCount": len([item for item in samples if item.get("matched")]),
                "failureCount": len(failed_samples),
                "averageDurationMs": int(sum(durations) / len(durations)) if durations else 0,
                "p95DurationMs": durations[p95_index] if durations else 0,
                "maxDurationMs": durations[-1] if durations else 0,
                "lastStatus": str(samples[0].get("status") or ""),
                "lastUpdatedAt": str(samples[0].get("updatedAt") or ""),
            })
        summaries.sort(
            key=lambda item: (
                item["failureCount"],
                item["p95DurationMs"],
                item["sampleCount"],
                item["ruleId"],
            ),
            reverse=True,
        )
        return {
            "status": "ok",
            "sampleCount": len(audit_rows),
            "ruleCount": len(summaries),
            "rules": summaries,
        }

    def runtime_summary(self, account_id: str = "", limit: int = 80, world_id: str = "") -> Dict[str, object]:
        """Read bounded operational telemetry from the durable projection audit.

        The runtime sample is embedded in the same row that already proves
        source capture and ABox activation, avoiding a second write path or a
        duplicate operational history table.
        """

        query = {
            "account_id": account_id,
            "limit": max(5, min(500, int(limit or 80))),
        }
        if str(world_id or "").strip():
            query["world_id"] = str(world_id).strip()
        rows = self.latest(**query)
        observations = []
        for row in rows:
            result = row.get("result") if isinstance(row.get("result"), dict) else {}
            observation = result.get("runtimeObservation") if isinstance(result, dict) else {}
            if isinstance(observation, dict) and observation:
                observations.append(observation)
        summary = summarize_projection_runtime_observations(
            observations,
            getattr(self, "runtime_settings", {}) or {},
        )
        statuses = [str(row.get("status") or "") for row in rows]
        summary["auditHealth"] = {
            "staleAfterSeconds": self.projection_audit_stale_after_seconds(),
            "windowProjectingCount": sum(1 for status in statuses if status == "projecting"),
            "windowAbortedStaleCount": sum(1 for status in statuses if status == "aborted-stale"),
            "lastRecovery": dict(getattr(self, "last_stale_recovery", {}) or {}),
        }
        return summary

    def values(self, run: OntologyProjectionRun, stamp: str):
        return (
            run.run_id,
            run.portfolio_id,
            run.account_id,
            run.tenant_id,
            run.world_id,
            run.world_type,
            run.market_world_id,
            run.source_snapshot_at,
            run.source_snapshot_fingerprint,
            run.first_observed_at,
            run.last_observed_at,
            run.started_at,
            run.completed_at,
            run.activated_at,
            run.status,
            run.graph_store,
            run.execution_namespace_id,
            run.engine_deployment_id,
            run.graph_database,
            run.release_fingerprint,
            run.validation_cohort_id,
            run.projection_mode,
            run.material_fingerprint,
            run.abox_snapshot_id,
            run.active_abox_snapshot_id,
            run.tbox_version,
            run.tbox_fingerprint,
            run.rulebox_rules_hash,
            int(run.entity_count or 0),
            int(run.relation_count or 0),
            run.inference_generation_id,
            run.inference_status,
            json_dumps(run.source_symbols),
            json_dumps(run.context_payload),
            json_dumps(run.result_payload),
            stamp,
            stamp,
        )

    @staticmethod
    def row_payload(row: Dict[str, object]) -> Dict[str, object]:
        return {
            "runId": str(row.get("run_id") or ""),
            "portfolioId": str(row.get("portfolio_id") or ""),
            "accountId": str(row.get("account_id") or ""),
            "tenantId": str(row.get("tenant_id") or ""),
            "worldId": str(row.get("world_id") or ""),
            "worldType": str(row.get("world_type") or ""),
            "marketWorldId": str(row.get("market_world_id") or ""),
            "sourceSnapshotAt": str(row.get("source_snapshot_at") or ""),
            "sourceSnapshotFingerprint": str(row.get("source_snapshot_fingerprint") or ""),
            "firstObservedAt": str(row.get("first_observed_at") or ""),
            "lastObservedAt": str(row.get("last_observed_at") or ""),
            "startedAt": str(row.get("started_at") or ""),
            "completedAt": str(row.get("completed_at") or ""),
            "activatedAt": str(row.get("activated_at") or ""),
            "status": str(row.get("status") or ""),
            "graphStore": str(row.get("graph_store") or ""),
            "executionNamespaceId": str(row.get("execution_namespace_id") or ""),
            "engineDeploymentId": str(row.get("engine_deployment_id") or ""),
            "graphDatabase": str(row.get("graph_database") or ""),
            "releaseFingerprint": str(row.get("release_fingerprint") or ""),
            "validationCohortId": str(row.get("validation_cohort_id") or ""),
            "projectionMode": str(row.get("projection_mode") or ""),
            "materialFingerprint": str(row.get("material_fingerprint") or ""),
            "aboxSnapshotId": str(row.get("abox_snapshot_id") or ""),
            "activeAboxSnapshotId": str(row.get("active_abox_snapshot_id") or ""),
            "tboxVersion": str(row.get("tbox_version") or ""),
            "tboxFingerprint": str(row.get("tbox_fingerprint") or ""),
            "ruleboxRulesHash": str(row.get("rulebox_rules_hash") or ""),
            "entityCount": int(row.get("entity_count") or 0),
            "relationCount": int(row.get("relation_count") or 0),
            "inferenceGenerationId": str(row.get("inference_generation_id") or ""),
            "inferenceStatus": str(row.get("inference_status") or ""),
            "sourceSymbols": _json_loads(row.get("source_symbols_json"), []),
            "context": _json_loads(row.get("context_payload_json"), {}),
            "result": _json_loads(row.get("result_payload_json"), {}),
            "createdAt": str(row.get("created_at") or ""),
            "updatedAt": str(row.get("updated_at") or ""),
        }
