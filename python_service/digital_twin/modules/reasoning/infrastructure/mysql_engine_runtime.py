from .job_ownership import lock_job_claim
from digital_twin.modules.reasoning.domain.reasoning_batch import reasoning_batch_key, reasoning_batch_fits
from .job_receipts import publish_job_receipts
from .claim_scheduling import claim_turn, claim_order, finish_claim_turn, source_predecessor_filter
import os
import socket
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Dict, Iterable, List, Mapping, Optional
from digital_twin.modules.reasoning.domain.reasoning_engine_versions import EngineControlState, ReasoningEngineDescriptor, candidate_consumes_source_events, engine_status, engine_transition_allowed
from digital_twin.modules.reasoning.domain.reasoning_shadow import reasoning_comparison_summary
from digital_twin.modules.reasoning.domain.reasoning_comparison_identity import COMPARISON_INPUT_CONTRACT_VERSION
from digital_twin.modules.reasoning.domain.independent_reasoning import independent_reasoning_request, merge_reasoning_events, reasoning_event_scope, reasoning_queue_slot_key, shard_reasoning_event
from digital_twin.shared_kernel.events import DomainEvent
from digital_twin.modules.decisions.contracts import FactDelta
from digital_twin.modules.market_data.contracts import COMPLETION_MODE_VERIFIED_LATER_BOUNDARY, MARKET_OBSERVATION_REASONING_RECEIPT_VERSION, MarketObservationReasoningReceipt, completion_mode, market_observation_completion_scope
from digital_twin.modules.reasoning.domain.ontology_reasoning_queue import event_work_class, work_class_for_fact_types
from digital_twin.modules.market_data.contracts import canonical_json, payload_fingerprint
from digital_twin.infrastructure.mysql_operational_connection import MySQLOperationalConnection, run_mysql_deadlock_retry

from digital_twin.infrastructure.storage_values import utc_now
from digital_twin.infrastructure.storage_values import iso_utc
from digital_twin.infrastructure.storage_values import json_value

def reasoning_queue_deadlock_retry(operation: str):
    """Retry only one short, idempotent queue-store operation.

    The inference itself is deliberately outside this boundary. InnoDB rolls
    back a deadlocked transaction, so rerunning the store method opens a fresh
    transaction without repeating TypeDB projection or AI work.
    """

    def decorate(callback):
        @wraps(callback)
        def wrapped(self, *args, **kwargs):
            result, receipt = run_mysql_deadlock_retry(
                getattr(self, "runtime_settings", {}) or {},
                operation,
                lambda: callback(self, *args, **kwargs),
            )
            self.last_transaction_retry = receipt.to_dict()
            return result

        return wrapped

    return decorate


def reasoning_failure_recovery_allowed(
    reason_code: object,
    result: Mapping[str, object],
) -> bool:
    """Allow bounded replay only for failures whose cause can recover in place."""

    normalized_reason = "".join(
        character
        for character in str(reason_code or "").strip().lower()
        if character.isalnum()
    )
    if normalized_reason in {
        "typedbreaderror",
        "typedbconnectionerror",
        "typedbconnectionlost",
        "typedbtransactionerror",
        "typedbrequesterror",
        "typedbtimeout",
        "reasoningworkerinterrupted",
        "reasoningexecutionfailed",
    }:
        return True
    recoverable_statuses = {
        "target-scope-repair-required",
        "blocked-pending-abox-activation",
        "pending-abox-activation",
        # These failures are deterministic for one broken physical ABox, but
        # become recoverable after a verified graph rotation or scoped repair.
        # Replay remains bounded by ``maximum_recovery_attempts``.
        "candidate-scope-row-count-mismatch",
        "active-scope-semantic-reuse-incomplete",
        "active-rebind-endpoint-invalid",
        "candidate-relation-endpoint-missing",
        "candidate-relation-generation-mismatch",
    }
    projection_statuses = {
        str(item.get("status") or "").strip().lower()
        for item in dict((result or {}).get("projection_results") or {}).values()
        if isinstance(item, Mapping)
    }
    if normalized_reason == "targetscoperepairexhausted":
        return "target-scope-repair-required" in projection_statuses
    if normalized_reason != "reasoningexecutionblocked":
        return False
    return bool(projection_statuses.intersection(recoverable_statuses))


REASONING_HEALTH_LIFECYCLE_KEYS = (
    "graphStoreProvisioning",
    "validationStartedAt",
)


def merge_reasoning_deployment_health(
    existing: Mapping[str, object],
    incoming: Mapping[str, object],
) -> Dict[str, object]:
    """Preserve write-once control-plane fields across worker health writes."""

    merged = dict(incoming or {})
    current = dict(existing or {})
    for key in REASONING_HEALTH_LIFECYCLE_KEYS:
        if key in current and current.get(key) not in (None, "", {}):
            merged[key] = current[key]
    return merged


def reasoning_worker_process_owner(worker_id: object):
    """Return the host and PID encoded in a managed reasoning worker ID."""

    parts = str(worker_id or "").split(":", 2)
    if len(parts) < 3 or not parts[0].strip():
        return "", 0
    try:
        process_id = int(parts[1])
    except (TypeError, ValueError):
        return "", 0
    return parts[0].strip(), process_id if process_id > 0 else 0


def local_process_is_alive(process_id: int) -> bool:
    """Check a local PID without sending a signal that changes the process."""

    try:
        os.kill(int(process_id), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        # An ambiguous OS response must not steal a possibly live lease.
        return True
    return True


class MySQLReasoningEngineRegistryStore(MySQLOperationalConnection):
    def upsert(self, descriptor: ReasoningEngineDescriptor) -> None:
        stamp = iso_utc()
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO reasoning_engine_deployments (
                    deployment_id, engine_family, engine_version,
                    deployment_status, graph_store_binding,
                    time_series_backend_id, release_bundle_json,
                    capabilities_json, last_health_json, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '{}', %s, %s)
                ON DUPLICATE KEY UPDATE
                    graph_store_binding = VALUES(graph_store_binding),
                    time_series_backend_id = VALUES(time_series_backend_id),
                    release_bundle_json = VALUES(release_bundle_json),
                    capabilities_json = VALUES(capabilities_json),
                    updated_at = VALUES(updated_at)
                """,
                (
                    descriptor.deployment_id,
                    descriptor.engine_family,
                    descriptor.engine_version,
                    engine_status(descriptor.status),
                    descriptor.graph_store_binding,
                    descriptor.time_series_backend_id,
                    canonical_json(descriptor.release_bundle.to_dict()),
                    canonical_json(descriptor.capabilities),
                    stamp,
                    stamp,
                ),
            )

    def list(self) -> List[Dict[str, object]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM reasoning_engine_deployments ORDER BY created_at, deployment_id"
            ).fetchall()
        return [self.row_payload(row) for row in rows or []]

    def get(self, deployment_id: str) -> Dict[str, object]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM reasoning_engine_deployments WHERE deployment_id = %s",
                (str(deployment_id or ""),),
            ).fetchone()
        return self.row_payload(row) if row else {}

    def save_release_artifact(
        self,
        deployment_id: str,
        artifact: Mapping[str, object],
    ) -> Dict[str, object]:
        """Persist one immutable, fully reconstructable ontology release."""

        clean_deployment_id = str(deployment_id or "").strip()
        payload = dict(artifact or {})
        if not clean_deployment_id or not payload:
            raise ValueError("A deployment id and release artifact are required")
        artifact_fingerprint = payload_fingerprint(payload)
        artifact_version = str(payload.get("version") or "ontology-release-seed-artifact-v2")
        rulebox_fingerprint = str(payload.get("ruleboxFingerprint") or "").strip()
        tbox_fingerprint = str(payload.get("tboxFingerprint") or "").strip()
        release_bundle = dict(payload.get("releaseBundle") or {})
        if not rulebox_fingerprint or not tbox_fingerprint or not release_bundle:
            raise ValueError("Release artifact fingerprints are required")
        stamp = iso_utc()
        with self.transaction() as connection:
            deployment = connection.execute(
                "SELECT release_bundle_json FROM reasoning_engine_deployments "
                "WHERE deployment_id = %s FOR UPDATE",
                (clean_deployment_id,),
            ).fetchone() or {}
            if not deployment:
                raise ValueError(
                    "Unknown reasoning engine deployment: " + clean_deployment_id
                )
            registered_bundle = json_value(deployment.get("release_bundle_json"), {})
            if canonical_json(registered_bundle) != canonical_json(release_bundle):
                raise RuntimeError(
                    "The reasoning release artifact bundle does not match deployment "
                    + clean_deployment_id
                )
            existing = connection.execute(
                "SELECT artifact_fingerprint FROM reasoning_engine_release_artifacts "
                "WHERE deployment_id = %s FOR UPDATE",
                (clean_deployment_id,),
            ).fetchone() or {}
            existing_fingerprint = str(existing.get("artifact_fingerprint") or "")
            if existing_fingerprint and existing_fingerprint != artifact_fingerprint:
                raise RuntimeError(
                    "The immutable reasoning release artifact changed for "
                    + clean_deployment_id
                )
            connection.execute(
                """
                INSERT INTO reasoning_engine_release_artifacts (
                    deployment_id, artifact_version, artifact_fingerprint,
                    rulebox_fingerprint, tbox_fingerprint, artifact_json,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE updated_at = VALUES(updated_at)
                """,
                (
                    clean_deployment_id,
                    artifact_version,
                    artifact_fingerprint,
                    rulebox_fingerprint,
                    tbox_fingerprint,
                    canonical_json(payload),
                    stamp,
                    stamp,
                ),
            )
        return {
            "status": "saved" if not existing_fingerprint else "unchanged",
            "deploymentId": clean_deployment_id,
            "artifactFingerprint": artifact_fingerprint,
            "ruleboxFingerprint": rulebox_fingerprint,
            "tboxFingerprint": tbox_fingerprint,
        }

    def release_artifact(self, deployment_id: str) -> Dict[str, object]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM reasoning_engine_release_artifacts WHERE deployment_id = %s",
                (str(deployment_id or "").strip(),),
            ).fetchone() or {}
        artifact = json_value(row.get("artifact_json"), {})
        if not artifact:
            return {}
        stored_fingerprint = str(row.get("artifact_fingerprint") or "")
        computed_fingerprint = payload_fingerprint(artifact)
        valid = bool(stored_fingerprint and stored_fingerprint == computed_fingerprint)
        return {
            "status": "ready" if valid else "corrupt",
            "valid": valid,
            "deploymentId": str(row.get("deployment_id") or ""),
            "artifactVersion": str(row.get("artifact_version") or ""),
            "artifactFingerprint": stored_fingerprint,
            "computedArtifactFingerprint": computed_fingerprint,
            "ruleboxFingerprint": str(row.get("rulebox_fingerprint") or ""),
            "tboxFingerprint": str(row.get("tbox_fingerprint") or ""),
            "artifact": artifact if valid else {},
            "createdAt": str(row.get("created_at") or ""),
            "updatedAt": str(row.get("updated_at") or ""),
        }

    def transition(self, deployment_id: str, target_status: str) -> Dict[str, object]:
        target = engine_status(target_status)
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT deployment_status FROM reasoning_engine_deployments WHERE deployment_id = %s FOR UPDATE",
                (str(deployment_id or ""),),
            ).fetchone()
            if not row:
                raise ValueError("Unknown reasoning engine deployment: " + str(deployment_id or ""))
            current = engine_status(row.get("deployment_status"))
            if not engine_transition_allowed(current, target):
                raise ValueError("Invalid reasoning engine transition: " + current + " -> " + target)
            connection.execute(
                "UPDATE reasoning_engine_deployments SET deployment_status = %s, updated_at = %s WHERE deployment_id = %s",
                (target, iso_utc(), str(deployment_id or "")),
            )
        return self.get(deployment_id)

    def control(self) -> EngineControlState:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM reasoning_engine_control WHERE control_id = 'global'"
            ).fetchone() or {}
        return EngineControlState(
            active_deployment_id=str(row.get("active_deployment_id") or ""),
            delivery_deployment_id=str(row.get("delivery_deployment_id") or ""),
            candidate_deployment_id=str(row.get("candidate_deployment_id") or ""),
            version=int(row.get("version") or 0),
        )

    def set_control(
        self,
        active_deployment_id: str,
        delivery_deployment_id: str,
        candidate_deployment_id: str = "",
        expected_version: Optional[int] = None,
    ) -> EngineControlState:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT version FROM reasoning_engine_control WHERE control_id = 'global' FOR UPDATE"
            ).fetchone() or {"version": 0}
            version = int(row.get("version") or 0)
            if expected_version is not None and version != int(expected_version):
                raise RuntimeError("Reasoning engine control changed concurrently")
            known = {
                str(item.get("deployment_id") or "")
                for item in connection.execute(
                    "SELECT deployment_id FROM reasoning_engine_deployments"
                ).fetchall()
            }
            requested = [active_deployment_id, delivery_deployment_id, candidate_deployment_id]
            unknown = [value for value in requested if value and value not in known]
            if unknown:
                raise ValueError("Unknown reasoning engine deployment: " + ", ".join(unknown))
            connection.execute(
                """
                UPDATE reasoning_engine_control
                SET active_deployment_id = %s, delivery_deployment_id = %s,
                    candidate_deployment_id = %s, version = %s, updated_at = %s
                WHERE control_id = 'global'
                """,
                (
                    active_deployment_id,
                    delivery_deployment_id,
                    candidate_deployment_id,
                    version + 1,
                    iso_utc(),
                ),
            )
        return self.control()

    def switch_evolution_release(self, previous, target, receipt, *, expected_version, rollback=False):
        """Switch ownership, statuses and the adoption receipt in one transaction."""
        stamp = iso_utc()
        with self.transaction() as connection:
            control = connection.execute(
                "SELECT * FROM reasoning_engine_control WHERE control_id = 'global' FOR UPDATE"
            ).fetchone() or {}
            if (int(control.get("version") or 0) != expected_version
                    or control.get("active_deployment_id") != previous
                    or control.get("delivery_deployment_id") != previous
                    or control.get("candidate_deployment_id") != target):
                raise RuntimeError("Evolution release ownership changed concurrently")
            rows = connection.execute(
                "SELECT deployment_id, deployment_status, last_health_json FROM reasoning_engine_deployments "
                "WHERE deployment_id IN (%s, %s) ORDER BY deployment_id FOR UPDATE", (previous, target)
            ).fetchall()
            deployments = {row["deployment_id"]: row for row in rows}
            if len(deployments) != 2 or deployments[target]["deployment_status"] != "candidate":
                raise RuntimeError("Evolution target is not a verified candidate")
            receipt_owner = previous if rollback else target
            health = json_value(deployments[receipt_owner].get("last_health_json"), {})
            health["ontologyEvolution"] = {**health.get("ontologyEvolution", {}), **receipt}
            connection.execute(
                "UPDATE reasoning_engine_deployments SET last_health_json = %s WHERE deployment_id = %s",
                (canonical_json(health), receipt_owner),
            )
            connection.execute(
                "UPDATE reasoning_engine_deployments SET deployment_status = 'candidate', updated_at = %s WHERE deployment_id = %s",
                (stamp, previous),
            )
            connection.execute(
                "UPDATE reasoning_engine_deployments SET deployment_status = 'active', updated_at = %s WHERE deployment_id = %s",
                (stamp, target),
            )
            connection.execute(
                "UPDATE reasoning_engine_control SET active_deployment_id = %s, delivery_deployment_id = %s, "
                "candidate_deployment_id = %s, version = %s, updated_at = %s WHERE control_id = 'global'",
                (target, target, previous, expected_version + 1, stamp),
            )
        return EngineControlState(active_deployment_id=target, delivery_deployment_id=target,
                                  candidate_deployment_id=previous, version=expected_version + 1)

    def switch_compiled_release(self, previous, target, receipt, *, expected_version):
        """Select a complete compiled artifact and retire the old runtime atomically."""
        from digital_twin.modules.reasoning.domain.compiled_rulebox import COMPILED_RULEBOX_VERSION, fingerprint
        validation = receipt.get("validation") or {}
        if (receipt.get("version") != COMPILED_RULEBOX_VERSION or validation.get("status") != "passed"
                or validation.get("completeRuleCoverage") is not True or validation.get("deliveryCount") != 0
                or validation.get("programFingerprint") != receipt.get("programFingerprint")):
            raise ValueError("A complete zero-delivery compiled release validation is required")
        stamp = iso_utc()
        with self.transaction() as connection:
            control = connection.execute("SELECT * FROM reasoning_engine_control WHERE control_id = 'global' FOR UPDATE").fetchone() or {}
            if (int(control.get("version") or 0) != expected_version or control.get("active_deployment_id") != previous
                    or control.get("delivery_deployment_id") != previous or control.get("candidate_deployment_id") != target):
                raise RuntimeError("Compiled release ownership changed concurrently")
            row = connection.execute("SELECT deployment_status, last_health_json FROM reasoning_engine_deployments WHERE deployment_id = %s FOR UPDATE", (target,)).fetchone() or {}
            if row.get("deployment_status") not in {"provisioning", "shadow", "candidate"}:
                raise RuntimeError("Compiled release target is not an unpublished candidate")
            artifact = connection.execute("SELECT rulebox_fingerprint, artifact_fingerprint, artifact_json FROM reasoning_engine_release_artifacts WHERE deployment_id = %s", (target,)).fetchone() or {}
            payload = json_value(artifact.get("artifact_json"), {})
            program_fingerprint = fingerprint({"version": COMPILED_RULEBOX_VERSION,
                "rules": payload.get("rules") or [], "tboxFingerprint": payload.get("tboxFingerprint", "")})
            if (not payload or artifact.get("artifact_fingerprint") != payload_fingerprint(payload)
                    or artifact.get("rulebox_fingerprint") != receipt.get("sourceRuleboxFingerprint")
                    or program_fingerprint != receipt.get("programFingerprint")
                    or COMPILED_RULEBOX_VERSION not in (payload.get("releaseBundle") or {}).get("source_contract_versions", [])):
                raise RuntimeError("Compiled release artifact differs from the validation")
            health = {**json_value(row.get("last_health_json"), {}), "status": "ready", "compiledRuleboxRelease": receipt}
            connection.execute("UPDATE reasoning_engine_deployments SET deployment_status = 'active', last_health_json = %s, updated_at = %s WHERE deployment_id = %s", (canonical_json(health), stamp, target))
            connection.execute("UPDATE reasoning_engine_deployments SET deployment_status = 'retired', updated_at = %s WHERE deployment_id = %s", (stamp, previous))
            connection.execute("UPDATE reasoning_engine_control SET active_deployment_id = %s, delivery_deployment_id = %s, candidate_deployment_id = '', version = %s, updated_at = %s WHERE control_id = 'global'", (target, target, expected_version + 1, stamp))
        return EngineControlState(active_deployment_id=target, delivery_deployment_id=target, candidate_deployment_id="", version=expected_version + 1)

    def abandon_compiled_candidate(self, baseline, target, failure):
        """Release only our candidate slot; never change another session's owner."""
        stamp = iso_utc()
        with self.transaction() as connection:
            control = connection.execute("SELECT * FROM reasoning_engine_control WHERE control_id = 'global' FOR UPDATE").fetchone() or {}
            if target in {control.get("active_deployment_id"), control.get("delivery_deployment_id")}:
                return False
            if (control.get("active_deployment_id") != baseline
                    or control.get("candidate_deployment_id") != target):
                return False
            row = connection.execute("SELECT last_health_json FROM reasoning_engine_deployments WHERE deployment_id = %s FOR UPDATE", (target,)).fetchone() or {}
            health = {**json_value(row.get("last_health_json"), {}), "status":"blocked", "compiledRuleboxRelease":failure}
            connection.execute("UPDATE reasoning_engine_deployments SET deployment_status = 'retired', last_health_json = %s, updated_at = %s WHERE deployment_id = %s", (canonical_json(health), stamp, target))
            connection.execute("UPDATE reasoning_engine_control SET candidate_deployment_id = '', version = version + 1, updated_at = %s WHERE control_id = 'global'", (stamp,))
        return True

    def update_health(self, deployment_id: str, health: Mapping[str, object]) -> None:
        clean_deployment_id = str(deployment_id or "")
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT last_health_json FROM reasoning_engine_deployments "
                "WHERE deployment_id = %s FOR UPDATE",
                (clean_deployment_id,),
            ).fetchone() or {}
            merged_health = merge_reasoning_deployment_health(
                json_value(row.get("last_health_json"), {}),
                health,
            )
            connection.execute(
                "UPDATE reasoning_engine_deployments SET last_health_json = %s, updated_at = %s WHERE deployment_id = %s",
                (canonical_json(merged_health), iso_utc(), clean_deployment_id),
            )

    def patch_health(self, deployment_id: str, health: Mapping[str, object]) -> None:
        """Atomically merge a bounded diagnostic patch into worker health."""

        clean_deployment_id = str(deployment_id or "").strip()
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT last_health_json FROM reasoning_engine_deployments "
                "WHERE deployment_id = %s FOR UPDATE",
                (clean_deployment_id,),
            ).fetchone() or {}
            if not row:
                raise ValueError(
                    "Unknown reasoning engine deployment: " + clean_deployment_id
                )
            merged_health = json_value(row.get("last_health_json"), {})
            merged_health.update(dict(health or {}))
            connection.execute(
                "UPDATE reasoning_engine_deployments SET last_health_json = %s, "
                "updated_at = %s WHERE deployment_id = %s",
                (canonical_json(merged_health), iso_utc(), clean_deployment_id),
            )

    def update_capabilities(
        self,
        deployment_id: str,
        capabilities: Mapping[str, object],
    ) -> None:
        """Persist control-derived capabilities without rewriting a release bundle."""

        with self.connect() as connection:
            result = connection.execute(
                "UPDATE reasoning_engine_deployments SET capabilities_json = %s, updated_at = %s "
                "WHERE deployment_id = %s",
                (
                    canonical_json(dict(capabilities or {})),
                    iso_utc(),
                    str(deployment_id or ""),
                ),
            )
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            raise ValueError(
                "Unknown reasoning engine deployment: " + str(deployment_id or "")
            )

    @reasoning_queue_deadlock_retry("reasoning-engine-deployment-retirement")
    def retire_unselected(self, engine_version: str, keep_deployment_ids: Iterable[str]) -> Dict[str, object]:
        """Retire obsolete logical deployments and terminalize their work."""

        keep = sorted({str(value or "").strip() for value in keep_deployment_ids or [] if str(value or "").strip()})
        version = str(engine_version or "").strip().lower()
        if not version:
            return {"retiredDeploymentIds": [], "supersededJobCount": 0, "supersededShadowJobCount": 0}
        stamp = iso_utc()
        with self.transaction() as connection:
            params = [version]
            keep_clause = ""
            if keep:
                keep_clause = " AND deployment_id NOT IN (" + ",".join(["%s"] * len(keep)) + ")"
                params.extend(keep)
            rows = connection.execute(
                "SELECT deployment_id FROM reasoning_engine_deployments "
                "WHERE engine_version = %s AND deployment_status <> 'retired'" + keep_clause + " FOR UPDATE",
                tuple(params),
            ).fetchall()
            retired = [str(row.get("deployment_id") or "") for row in rows or [] if str(row.get("deployment_id") or "")]
            if not retired:
                return {"retiredDeploymentIds": [], "supersededJobCount": 0, "supersededShadowJobCount": 0}
            placeholders = ",".join(["%s"] * len(retired))
            connection.execute(
                "UPDATE reasoning_engine_deployments SET deployment_status = 'retired', updated_at = %s "
                "WHERE deployment_id IN (" + placeholders + ")",
                (stamp, *retired),
            )
            jobs = connection.execute(
                "UPDATE reasoning_engine_jobs SET job_status = 'superseded', completed_at = %s, "
                "lease_owner = '', lease_expires_at = '', heartbeat_at = '', "
                "last_error = %s, updated_at = %s WHERE deployment_id IN (" + placeholders + ") "
                "AND job_status IN ('queued', 'retry', 'processing', 'awaiting_source')",
                (stamp, "The reasoning deployment was retired after control-plane promotion.", stamp, *retired),
            )
            shadow = connection.execute(
                "UPDATE reasoning_engine_shadow_jobs SET job_status = 'failed', completed_at = %s, "
                "lease_owner = '', lease_expires_at = '', last_error = %s, updated_at = %s "
                "WHERE candidate_deployment_id IN (" + placeholders + ") "
                "AND job_status IN ('queued', 'retry', 'processing')",
                (stamp, "The shadow deployment was retired after control-plane promotion.", stamp, *retired),
            )
        return {
            "retiredDeploymentIds": retired,
            "supersededJobCount": int(getattr(jobs, "rowcount", 0) or 0),
            "supersededShadowJobCount": int(getattr(shadow, "rowcount", 0) or 0),
        }

    @staticmethod
    def row_payload(row: Mapping[str, object]) -> Dict[str, object]:
        values = dict(row or {})
        return {
            "deploymentId": str(values.get("deployment_id") or ""),
            "engineFamily": str(values.get("engine_family") or ""),
            "engineVersion": str(values.get("engine_version") or ""),
            "status": engine_status(values.get("deployment_status")),
            "graphStoreBinding": str(values.get("graph_store_binding") or ""),
            "timeSeriesBackendId": str(values.get("time_series_backend_id") or ""),
            "releaseBundle": json_value(values.get("release_bundle_json"), {}),
            "capabilities": json_value(values.get("capabilities_json"), {}),
            "health": json_value(values.get("last_health_json"), {}),
            "createdAt": str(values.get("created_at") or ""),
            "updatedAt": str(values.get("updated_at") or ""),
        }


class MySQLReasoningShadowJobStore(MySQLOperationalConnection):
    """Durable latest-state handoff from the delivery engine to V2."""

    def enqueue(
        self,
        baseline_deployment_id: str,
        candidate_deployment_id: str,
        source_event_id: str,
        scope_key: str,
        dedupe_key: str,
        payload: Mapping[str, object],
    ) -> Dict[str, object]:
        stamp = iso_utc()
        job_id = "reasoning-shadow:" + uuid.uuid4().hex
        clean_scope = str(scope_key or "global")[:191]
        clean_candidate = str(candidate_deployment_id or "")[:191]
        clean_release_id = str(dict(payload or {}).get("candidateReleaseId") or "")[:191]
        clean_runtime_revision = str(
            dict(payload or {}).get("candidateRuntimeRevision") or ""
        )[:64]
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT IGNORE INTO reasoning_engine_shadow_jobs (
                    job_id, dedupe_key, scope_key, baseline_deployment_id,
                    candidate_deployment_id, candidate_release_id,
                    candidate_runtime_revision, source_event_id, payload_json,
                    job_status, available_at, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s, %s, %s)
                """,
                (
                    job_id,
                    str(dedupe_key or "")[:191],
                    clean_scope,
                    str(baseline_deployment_id or "")[:191],
                    clean_candidate,
                    clean_release_id,
                    clean_runtime_revision,
                    str(source_event_id or "")[:191],
                    canonical_json(dict(payload or {})),
                    stamp,
                    stamp,
                    stamp,
                ),
            )
            saved = bool(int(getattr(cursor, "rowcount", 0) or 0))
            if saved:
                connection.execute(
                    """
                    UPDATE reasoning_engine_shadow_jobs
                    SET job_status = 'superseded', completed_at = %s,
                        lease_owner = '', lease_expires_at = '', updated_at = %s,
                        last_error = 'A newer immutable shadow input owns this scope.'
                    WHERE candidate_deployment_id = %s AND scope_key = %s
                      AND job_id <> %s AND job_status IN ('queued', 'retry')
                    """,
                    (stamp, stamp, clean_candidate, clean_scope, job_id),
                )
        return {"saved": saved, "jobId": job_id if saved else "", "status": "queued" if saved else "duplicate"}

    def claim(
        self,
        candidate_deployment_id: str,
        worker_id: str,
        lease_seconds: int = 3600,
        candidate_release_id: str = "",
        candidate_runtime_revision: str = "",
    ) -> Dict[str, object]:
        stamp = iso_utc()
        lease_until = iso_utc(utc_now() + timedelta(seconds=max(60, int(lease_seconds or 3600))))
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE reasoning_engine_shadow_jobs
                SET job_status = 'retry', lease_owner = '', lease_expires_at = '',
                    available_at = %s,
                    last_error = 'The previous shadow worker lease expired; retrying safely.',
                    updated_at = %s
                WHERE candidate_deployment_id = %s AND job_status = 'processing'
                  AND lease_expires_at <> '' AND lease_expires_at < %s
                """,
                (stamp, stamp, str(candidate_deployment_id or ""), stamp),
            )
            filters = ""
            params = [str(candidate_deployment_id or "")]
            if str(candidate_release_id or ""):
                filters += " AND candidate_release_id = %s"
                params.append(str(candidate_release_id or ""))
            if str(candidate_runtime_revision or ""):
                filters += " AND candidate_runtime_revision = %s"
                params.append(str(candidate_runtime_revision or ""))
            row = connection.execute(
                """
                SELECT * FROM reasoning_engine_shadow_jobs
                WHERE candidate_deployment_id = %s
                """ + filters + """
                  AND job_status IN ('queued', 'retry')
                  AND (available_at = '' OR available_at <= %s)
                  AND (lease_expires_at = '' OR lease_expires_at < %s)
                ORDER BY created_at, job_id
                LIMIT 1 FOR UPDATE SKIP LOCKED
                """,
                (*params, stamp, stamp),
            ).fetchone()
            if not row:
                return {}
            job_id = str(row.get("job_id") or "")
            connection.execute(
                """
                UPDATE reasoning_engine_shadow_jobs
                SET job_status = 'processing', lease_owner = %s,
                    lease_expires_at = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (str(worker_id or "reasoning-shadow"), lease_until, stamp, job_id),
            )
        return self.row_payload(row)

    def complete(self, job_id: str) -> None:
        stamp = iso_utc()
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE reasoning_engine_shadow_jobs
                SET job_status = 'completed', lease_owner = '', lease_expires_at = '',
                    last_error = '', completed_at = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (stamp, stamp, str(job_id or "")),
            )

    def defer(self, job_id: str, reason: str, retry_after_seconds: int = 30) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE reasoning_engine_shadow_jobs
                SET job_status = 'queued', lease_owner = '', lease_expires_at = '',
                    available_at = %s, last_error = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (
                    iso_utc(utc_now() + timedelta(seconds=max(1, int(retry_after_seconds or 30)))),
                    str(reason or "")[:500],
                    iso_utc(),
                    str(job_id or ""),
                ),
            )

    def discard(self, job_id: str, reason: str) -> None:
        stamp = iso_utc()
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE reasoning_engine_shadow_jobs
                SET job_status = 'failed', lease_owner = '', lease_expires_at = '',
                    available_at = '', last_error = %s, completed_at = %s,
                    updated_at = %s
                WHERE job_id = %s
                """,
                (str(reason or "")[:500], stamp, stamp, str(job_id or "")),
            )

    def retry(self, job_id: str, error: str, max_attempts: int = 5) -> Dict[str, object]:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT attempts FROM reasoning_engine_shadow_jobs WHERE job_id = %s FOR UPDATE",
                (str(job_id or ""),),
            ).fetchone() or {"attempts": 0}
            attempts = int(row.get("attempts") or 0) + 1
            terminal = attempts >= max(1, int(max_attempts or 5))
            delay = min(1800, 15 * (2 ** min(6, attempts - 1)))
            connection.execute(
                """
                UPDATE reasoning_engine_shadow_jobs
                SET job_status = %s, attempts = %s, lease_owner = '',
                    lease_expires_at = '', available_at = %s, last_error = %s,
                    completed_at = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (
                    "failed" if terminal else "retry",
                    attempts,
                    "" if terminal else iso_utc(utc_now() + timedelta(seconds=delay)),
                    str(error or "")[:500],
                    iso_utc() if terminal else "",
                    iso_utc(),
                    str(job_id or ""),
                ),
            )
        return {"jobId": str(job_id or ""), "attemptCount": attempts, "terminal": terminal}

    def summary(
        self,
        candidate_deployment_id: str = "",
        candidate_release_id: str = "",
        candidate_runtime_revision: str = "",
    ) -> Dict[str, object]:
        filters = []
        params = []
        if str(candidate_deployment_id or ""):
            filters.append("candidate_deployment_id = %s")
            params.append(str(candidate_deployment_id or ""))
        if str(candidate_release_id or ""):
            filters.append("candidate_release_id = %s")
            params.append(str(candidate_release_id or ""))
        if str(candidate_runtime_revision or ""):
            filters.append("candidate_runtime_revision = %s")
            params.append(str(candidate_runtime_revision or ""))
        where_sql = " WHERE " + " AND ".join(filters) if filters else ""
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT candidate_deployment_id, candidate_release_id,
                       candidate_runtime_revision, job_status, COUNT(*) AS row_count,
                       MIN(created_at) AS oldest, MAX(updated_at) AS latest
                FROM reasoning_engine_shadow_jobs
                """ + where_sql + """
                GROUP BY candidate_deployment_id, candidate_release_id,
                         candidate_runtime_revision, job_status
                """,
                tuple(params),
            ).fetchall()
        deployments: Dict[str, Dict[str, object]] = {}
        for row in rows or []:
            deployment_id = str(row.get("candidate_deployment_id") or "")
            release_id = str(row.get("candidate_release_id") or "")
            runtime_revision = str(row.get("candidate_runtime_revision") or "")
            deployment_key = "|".join([deployment_id, release_id, runtime_revision])
            status = str(row.get("job_status") or "")
            item = deployments.setdefault(deployment_key, {
                "candidateDeploymentId": deployment_id,
                "candidateReleaseId": release_id,
                "candidateRuntimeRevision": runtime_revision,
                "counts": {},
                "oldest": {},
                "latest": {},
            })
            item["counts"][status] = int(row.get("row_count") or 0)
            item["oldest"][status] = str(row.get("oldest") or "")
            item["latest"][status] = str(row.get("latest") or "")
        return {"deployments": list(deployments.values())}

    @staticmethod
    def row_payload(row: Mapping[str, object]) -> Dict[str, object]:
        values = dict(row or {})
        return {
            "jobId": str(values.get("job_id") or ""),
            "dedupeKey": str(values.get("dedupe_key") or ""),
            "scopeKey": str(values.get("scope_key") or ""),
            "baselineDeploymentId": str(values.get("baseline_deployment_id") or ""),
            "candidateDeploymentId": str(values.get("candidate_deployment_id") or ""),
            "candidateReleaseId": str(values.get("candidate_release_id") or ""),
            "candidateRuntimeRevision": str(values.get("candidate_runtime_revision") or ""),
            "sourceEventId": str(values.get("source_event_id") or ""),
            "payload": json_value(values.get("payload_json"), {}),
            "status": str(values.get("job_status") or ""),
            "attemptCount": int(values.get("attempts") or 0),
            "createdAt": str(values.get("created_at") or ""),
            "updatedAt": str(values.get("updated_at") or ""),
        }


class MySQLReasoningEngineJobStore(MySQLOperationalConnection):
    """Direct source-event queue for independently executable engines."""

    @staticmethod
    def required_source_boundary_at(event) -> str:
        payload = dict(getattr(event, "payload", {}) or {})
        source_at = str(
            payload.get("sourceObservedAt")
            or payload.get("sourceAsOf")
            or ""
        ).strip()
        occurred_at = str(getattr(event, "occurred_at", "") or "").strip()
        trigger = str(payload.get("trigger") or "").strip().lower()
        source_event_name = str(payload.get("sourceEventName") or "").strip().lower()
        monitor_owned = bool(
            trigger == "verified-monitor-snapshot"
            or source_event_name == "monitoring.snapshot_collected"
        )
        # A monitor request is inserted after its verified source packet in
        # the same transaction. Mixed research or capital facts describe the
        # packet's contents and must not move this boundary to the event's
        # later outbox timestamp.
        if monitor_owned and source_at:
            return source_at
        work_class = str(payload.get("workClass") or "").strip().upper()
        if not work_class:
            work_class = work_class_for_fact_types(
                payload.get("factTypes") or [],
                trigger=payload.get("trigger"),
                full_reconciliation=bool(payload.get("fullReconciliation")),
            )
        # Other explicit market/portfolio events can name their verified
        # observation directly. Research facts need the first monitor packet
        # created after collection so they cannot use an older world state.
        if work_class in {"MARKET", "PORTFOLIO"} and source_at:
            return source_at
        return max(source_at, occurred_at) if source_at and occurred_at else source_at or occurred_at or iso_utc()

    @staticmethod
    def native_target_symbol_limit_with_connection(connection) -> int:
        try:
            row = connection.execute(
                "SELECT value FROM runtime_settings WHERE `key` = %s",
                ("typedbNativeRuleTargetSymbolLimit",),
            ).fetchone() or {}
            value = int(float(str(row.get("value") or "4")))
        except (AttributeError, TypeError, ValueError):
            value = 4
        return max(1, min(200, value))

    @staticmethod
    def target_deployments_with_connection(connection) -> List[str]:
        control = connection.execute(
            "SELECT active_deployment_id, delivery_deployment_id, candidate_deployment_id "
            "FROM reasoning_engine_control WHERE control_id = 'global'"
        ).fetchone() or {}
        requested = list(dict.fromkeys(
            str(control.get(key) or "").strip()
            for key in ["active_deployment_id", "delivery_deployment_id", "candidate_deployment_id"]
            if str(control.get(key) or "").strip()
        ))
        deployments = []
        rows = []
        if requested:
            placeholders = ",".join(["%s"] * len(requested))
            rows = connection.execute(
                "SELECT deployment_id, deployment_status, last_health_json FROM reasoning_engine_deployments "
                "WHERE engine_version = 'v2' AND deployment_id IN (" + placeholders + ")",
                tuple(requested),
            ).fetchall()
            deployments = [
                str(row.get("deployment_id") or "").strip()
                for row in rows or []
                if str(row.get("deployment_id") or "").strip()
            ]
        configured_row = connection.execute(
            "SELECT value FROM runtime_settings WHERE `key` = %s",
            ("reasoningEngineV2DeploymentId",),
        ).fetchone() or {}
        configured = str(configured_row.get("value") or "").strip()
        deployment_set = set(deployments)
        delivery_targets = {
            str(control.get(key) or "").strip()
            for key in ("active_deployment_id", "delivery_deployment_id")
            if str(control.get(key) or "").strip() in deployment_set
        }
        candidate = str(control.get("candidate_deployment_id") or "").strip()
        selected = next((row for row in rows if row["deployment_id"] == candidate), {})
        descriptor = {"engineVersion": "v2" if selected else "", "status": selected.get("deployment_status"),
                      "health": json_value(selected.get("last_health_json"), {})}
        ownership = EngineControlState(active_deployment_id=str(control.get("active_deployment_id") or ""),
                                       delivery_deployment_id=str(control.get("delivery_deployment_id") or ""),
                                       candidate_deployment_id=candidate)
        if candidate_consumes_source_events(ownership, descriptor, configured):
            delivery_targets.add(candidate)
        return sorted(delivery_targets)

    @staticmethod
    def source_boundaries_with_connection(connection, event) -> List[Dict[str, object]]:
        payload = dict(getattr(event, "payload", {}) or {})
        existing = []
        singular = payload.get("verifiedSourceSnapshot")
        if isinstance(singular, Mapping) and singular:
            existing.append(dict(singular))
        for value in payload.get("verifiedSourceSnapshots") or []:
            if isinstance(value, Mapping) and value:
                existing.append(dict(value))
        if existing:
            return list({
                str(value.get("accountId") or "") + "|" + str(value.get("snapshotId") or value.get("generatedAt") or ""): value
                for value in existing
                if str(value.get("snapshotId") or value.get("generatedAt") or "").strip()
            }.values())
        scope = reasoning_event_scope(event)
        account_ids = [str(value or "").strip() for value in scope.get("accountIds") or [] if str(value or "").strip()]
        required_at = MySQLReasoningEngineJobStore.required_source_boundary_at(event)
        account_filter = ""
        params: List[object] = [required_at]
        if account_ids:
            account_filter = " AND source.account_id IN (" + ",".join(["%s"] * len(account_ids)) + ")"
            params.extend(account_ids)
        rows = connection.execute(
            """
            SELECT source.snapshot_id, source.account_id, source.generated_at,
                   source.contract_version, source.fingerprint
            FROM verified_reasoning_source_snapshots source
            INNER JOIN (
                SELECT account_id, MIN(generated_at) AS generated_at
                FROM verified_reasoning_source_snapshots
                WHERE generated_at >= %s
                GROUP BY account_id
            ) latest
              ON latest.account_id = source.account_id
             AND latest.generated_at = source.generated_at
            WHERE 1 = 1
            """ + account_filter + " ORDER BY source.account_id",
            tuple(params),
        ).fetchall()
        return [{
            "snapshotId": str(row.get("snapshot_id") or ""),
            "accountId": str(row.get("account_id") or ""),
            "generatedAt": str(row.get("generated_at") or ""),
            "contractVersion": str(row.get("contract_version") or ""),
            "fingerprint": str(row.get("fingerprint") or ""),
        } for row in rows or [] if str(row.get("snapshot_id") or "")]

    @classmethod
    def bind_source_boundaries_with_connection(cls, connection, event):
        boundaries = cls.source_boundaries_with_connection(connection, event)
        payload = dict(getattr(event, "payload", {}) or {})
        if boundaries:
            payload["verifiedSourceSnapshots"] = boundaries
            if len(boundaries) == 1:
                payload["verifiedSourceSnapshot"] = boundaries[0]
        return DomainEvent(
            name=event.name,
            aggregate_id=event.aggregate_id,
            schema_version=event.schema_version,
            payload=payload,
            occurred_at=event.occurred_at,
            event_id=event.event_id,
            correlation_id=event.correlation_id,
        )

    @classmethod
    def backfill_source_boundaries_with_connection(
        cls,
        connection,
        deployment_id: str,
        limit: int = 200,
    ) -> Dict[str, object]:
        """Upgrade queued pre-cutover jobs to immutable point-in-time inputs."""

        rows = connection.execute(
            "SELECT job_id, request_json, source_boundary_json FROM reasoning_engine_jobs "
            "WHERE deployment_id = %s AND job_status IN ('queued', 'retry', 'awaiting_source') "
            "ORDER BY created_at, job_id LIMIT %s FOR UPDATE SKIP LOCKED",
            (str(deployment_id or ""), max(1, min(1000, int(limit or 200)))),
        ).fetchall()
        updated = 0
        waiting = 0
        stamp = iso_utc()
        for row in rows or []:
            job_id = str(row.get("job_id") or "")
            stored = json_value(row.get("request_json"), {})
            source_payload = stored.get("sourceEvent") if isinstance(stored, Mapping) else {}
            if not isinstance(source_payload, Mapping) or not source_payload:
                boundaries = []
                bounded_event = None
            else:
                source_event = DomainEvent.from_dict(dict(source_payload))
                required_at = cls.required_source_boundary_at(source_event)
                current_boundaries = json_value(row.get("source_boundary_json"), [])
                current_boundaries = current_boundaries if isinstance(current_boundaries, list) else []
                if current_boundaries and all(
                    str(value.get("generatedAt") or "") >= required_at
                    for value in current_boundaries
                    if isinstance(value, Mapping)
                ):
                    continue
                clean_payload = dict(source_event.payload or {})
                clean_payload.pop("verifiedSourceSnapshot", None)
                clean_payload.pop("verifiedSourceSnapshots", None)
                source_event = DomainEvent(
                    name=source_event.name,
                    aggregate_id=source_event.aggregate_id,
                    schema_version=source_event.schema_version,
                    payload=clean_payload,
                    occurred_at=source_event.occurred_at,
                    event_id=source_event.event_id,
                    correlation_id=source_event.correlation_id,
                )
                bounded_event = cls.bind_source_boundaries_with_connection(
                    connection,
                    source_event,
                )
                boundaries = cls.source_boundaries_with_connection(connection, bounded_event)
            if not boundaries or bounded_event is None:
                connection.execute(
                    "UPDATE reasoning_engine_jobs SET job_status = 'awaiting_source', source_boundary_json = '[]', "
                    "source_snapshot_id = '', source_snapshot_at = '', source_payload_hash = '', "
                    "last_error = %s, updated_at = %s WHERE job_id = %s",
                    (
                        "Waiting for the first verified source snapshot that covers this fact revision.",
                        stamp,
                        job_id,
                    ),
                )
                waiting += 1
                continue
            request = independent_reasoning_request(str(deployment_id or ""), [bounded_event])
            primary = boundaries[0]
            connection.execute(
                "UPDATE reasoning_engine_jobs SET job_status = 'queued', source_snapshot_id = %s, source_snapshot_at = %s, "
                "source_boundary_json = %s, source_payload_hash = %s, scope_key = %s, "
                "input_fingerprint = %s, request_json = %s, reasoning_lane = %s, available_at = %s, "
                "last_error = '', updated_at = %s "
                "WHERE job_id = %s",
                (
                    str(primary.get("snapshotId") or "")[:191],
                    str(primary.get("generatedAt") or "")[:40],
                    canonical_json(boundaries),
                    payload_fingerprint(bounded_event.to_dict()),
                    request.scope_id[:191],
                    request.input_fingerprint[:64],
                    canonical_json({
                        "request": request.to_dict(),
                        "sourceEvent": bounded_event.to_dict(),
                    }),
                    FactDelta.from_request(request).lane,
                    stamp,
                    stamp,
                    job_id,
                ),
            )
            updated += 1
        return {
            "scannedCount": len(rows or []),
            "updatedCount": updated,
            "waitingCount": waiting,
        }

    @staticmethod
    def event_priority(event) -> int:
        payload = dict(getattr(event, "payload", {}) or {})
        if (payload.get("candidateValidationReplay") is True
                and payload.get("trigger") == "paired-current-source-validation"
                and isinstance(payload.get("validationPair"), Mapping)):
            # Explicit, finite operator validation must not starve behind an
            # endless market mailbox. This is execution priority, not a market
            # review level, and validation requests retain zero delivery.
            return 100
        level = str(payload.get("reviewLevel") or payload.get("materialityReviewLevel") or "").lower()
        priority = {"critical": 100, "urgent": 90, "caution": 80, "check": 70, "observe": 50}.get(level, 60)
        boundary = payload.get("verifiedSourceSnapshot") or {}
        boundary_symbols = set(payload.get("pendingRuleBoundarySymbols") or [])
        if (isinstance(boundary, Mapping) and boundary.get("ruleBoundaryReleaseId")
                and isinstance(boundary.get("ruleBoundaryCrossings"), Mapping)):
            boundary_symbols.update(boundary["ruleBoundaryCrossings"])
        return max(priority, 70) if set(payload.get("symbols") or []).intersection(boundary_symbols) else priority

    @staticmethod
    def stored_source_event(row: Mapping[str, object]):
        stored = json_value(dict(row or {}).get("request_json"), {})
        source = stored.get("sourceEvent") if isinstance(stored, Mapping) else {}
        return DomainEvent.from_dict(dict(source)) if isinstance(source, Mapping) and source else None

    @staticmethod
    def source_boundaries(event) -> List[Dict[str, object]]:
        payload = dict(getattr(event, "payload", {}) or {})
        singular = payload.get("verifiedSourceSnapshot")
        boundaries = [
            dict(value)
            for value in payload.get("verifiedSourceSnapshots") or []
            if isinstance(value, Mapping) and value
        ]
        if not boundaries and isinstance(singular, Mapping) and singular:
            boundaries = [dict(singular)]
        return list({
            str(value.get("accountId") or "") + "|" + str(value.get("snapshotId") or value.get("generatedAt") or ""): value
            for value in boundaries
            if str(value.get("snapshotId") or value.get("generatedAt") or "").strip()
        }.values())

    @classmethod
    def queued_job_material(cls, deployment_id: str, event):
        request = independent_reasoning_request(str(deployment_id or ""), [event])
        lane = FactDelta.from_request(request).lane
        boundaries = cls.source_boundaries(event)
        primary = max(
            boundaries,
            key=lambda value: str(value.get("generatedAt") or ""),
            default={},
        )
        scope_key = (
            reasoning_queue_slot_key(event, lane)
            if request.supersedable
            else request.scope_id
        )
        return {
            "request": request,
            "lane": lane,
            "boundaries": boundaries,
            "primary": primary,
            "scopeKey": scope_key,
            "requestJson": canonical_json({
                "request": request.to_dict(),
                "sourceEvent": event.to_dict(),
            }),
        }

    @classmethod
    def pending_slot_events_with_connection(
        cls,
        connection,
        deployment_id: str,
        scope_key: str,
    ) -> List[object]:
        rows = connection.execute(
            "SELECT job_id, request_json FROM reasoning_engine_jobs "
            "WHERE deployment_id = %s AND scope_key = %s AND supersedable = 1 "
            "AND job_status IN ('queued', 'retry', 'awaiting_source', 'awaiting_world_projection') "
            "ORDER BY source_snapshot_at, created_at, job_id FOR UPDATE",
            (str(deployment_id or ""), str(scope_key or "")),
        ).fetchall()
        return [
            event for event in (cls.stored_source_event(row) for row in rows or []) if event is not None
        ]

    @classmethod
    def pending_slot_rows_with_connection(cls, connection, deployment_id: str, scope_key: str):
        return connection.execute(
            "SELECT job_id, request_json FROM reasoning_engine_jobs "
            "WHERE deployment_id = %s AND scope_key = %s AND supersedable = 1 "
            "AND job_status IN ('queued', 'retry', 'awaiting_source', 'awaiting_world_projection') "
            "ORDER BY source_snapshot_at, created_at, job_id FOR UPDATE",
            (str(deployment_id or ""), str(scope_key or "")),
        ).fetchall() or []

    @staticmethod
    def source_event_already_materialized_with_connection(
        connection,
        deployment_id: str,
        source_event_id: str,
    ) -> bool:
        """Return whether durable lineage already represents this source event.

        Latest-state mailbox updates replace the pending job's direct source
        identity, so lineage is the durable source-of-truth for predecessors.
        The direct job lookup remains necessary for rows created before lineage
        backfill and for the mailbox's current source event.
        """

        clean_event_id = str(source_event_id or "").strip()
        if not clean_event_id:
            return False
        row = connection.execute(
            "SELECT ("
            "EXISTS(SELECT 1 FROM reasoning_engine_job_sources "
            "WHERE deployment_id = %s AND source_event_id = %s) OR "
            "EXISTS(SELECT 1 FROM reasoning_engine_jobs "
            "WHERE deployment_id = %s AND source_event_id = %s)"
            ") AS represented",
            (
                str(deployment_id or ""),
                clean_event_id,
                str(deployment_id or ""),
                clean_event_id,
            ),
        ).fetchone()
        return bool((row or {}).get("represented"))

    @classmethod
    def persist_job_sources_with_connection(
        cls,
        connection,
        deployment_id: str,
        survivor_job_id: str,
        source_event,
        predecessor_job_ids=(),
    ) -> None:
        """Carry every represented source identity into the surviving job."""

        predecessor_ids = tuple(sorted({str(value or "").strip() for value in predecessor_job_ids if str(value or "").strip()}))
        if predecessor_ids:
            placeholders = ",".join(["%s"] * len(predecessor_ids))
            connection.execute(
                "INSERT IGNORE INTO reasoning_engine_job_sources ("
                "deployment_id, survivor_job_id, source_event_id, account_id, symbol, "
                "source_snapshot_id, source_snapshot_at, representation_mode, created_at) "
                "SELECT deployment_id, %s, source_event_id, account_id, symbol, "
                "source_snapshot_id, source_snapshot_at, 'coalesced', %s "
                "FROM reasoning_engine_job_sources WHERE survivor_job_id IN (" + placeholders + ")",
                (str(survivor_job_id or "")[:191], iso_utc(), *predecessor_ids),
            )
        scope = market_observation_completion_scope(source_event.to_dict())
        payload = dict(getattr(source_event, "payload", {}) or {})
        boundaries = cls.source_boundaries(source_event)
        primary = max(boundaries, key=lambda value: str(value.get("generatedAt") or ""), default={})
        account_ids = scope["accountIds"] or ("",)
        symbols = scope["symbols"] or ("",)
        direct_event_id = str(getattr(source_event, "event_id", "") or "")
        stamp = iso_utc()
        for represented_event_id in scope["eventIds"]:
            for account_id in account_ids:
                for symbol in symbols:
                    connection.execute(
                        "INSERT IGNORE INTO reasoning_engine_job_sources ("
                        "deployment_id, survivor_job_id, source_event_id, account_id, symbol, "
                        "source_snapshot_id, source_snapshot_at, representation_mode, created_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (
                            str(deployment_id or "")[:191], str(survivor_job_id or "")[:191],
                            str(represented_event_id or "")[:191], str(account_id or "")[:191],
                            str(symbol or "").upper()[:64], str(primary.get("snapshotId") or "")[:191],
                            str(primary.get("generatedAt") or "")[:40],
                            "direct" if represented_event_id == direct_event_id else "coalesced", stamp,
                        ),
                    )

    @classmethod
    def ingress_event_with_connection(cls, connection, event) -> Dict[str, object]:
        deployments = cls.target_deployments_with_connection(connection)
        if not deployments:
            return {
                "saved": False,
                "savedJobIds": [],
                "deploymentIds": [],
                "status": "no-v2-target",
            }
        symbol_limit = cls.native_target_symbol_limit_with_connection(connection)
        event = cls.bind_source_boundaries_with_connection(connection, event)
        # Persist one stable scope per symbol. The runner can still combine
        # compatible symbol jobs up to the native TypeDB execution limit.
        source_events = shard_reasoning_event(event, 1)
        stamp = iso_utc()
        saved_jobs = []
        superseded = 0
        mailbox_updates = 0
        for deployment_id in deployments:
            for source_event in source_events:
                if cls.source_event_already_materialized_with_connection(
                    connection,
                    deployment_id,
                    source_event.event_id,
                ):
                    continue
                material = cls.queued_job_material(deployment_id, source_event)
                request = material["request"]
                pending_rows = []
                if request.supersedable:
                    pending_rows = cls.pending_slot_rows_with_connection(
                        connection,
                        deployment_id,
                        material["scopeKey"],
                    )
                    pending = [
                        value for value in (cls.stored_source_event(row) for row in pending_rows) if value is not None
                    ]
                    if pending:
                        source_event = merge_reasoning_events([*pending, source_event])
                        material = cls.queued_job_material(deployment_id, source_event)
                        request = material["request"]
                source_boundary = material["primary"]
                source_boundaries = material["boundaries"]
                if request.supersedable and pending_rows:
                    # A latest-state scope is a durable mailbox slot, not an
                    # append-only execution queue. Rewrite the newest pending
                    # owner in place and retain every predecessor in the
                    # lineage table. At most one waiting row can therefore
                    # exist per account/symbol/lane even during event bursts.
                    survivor_row = pending_rows[-1]
                    job_id = str(survivor_row.get("job_id") or "")
                    predecessor_job_ids = [
                        str(row.get("job_id") or "")
                        for row in pending_rows
                        if str(row.get("job_id") or "") and str(row.get("job_id") or "") != job_id
                    ]
                    cls.persist_job_sources_with_connection(
                        connection,
                        deployment_id,
                        job_id,
                        source_event,
                        predecessor_job_ids=predecessor_job_ids,
                    )
                    priority = cls.event_priority(source_event)
                    cursor = connection.execute(
                        """
                        UPDATE reasoning_engine_jobs
                        SET source_event_id = %s, source_snapshot_id = %s,
                            source_snapshot_at = %s, source_boundary_json = %s,
                            source_payload_hash = %s, scope_key = %s,
                            input_fingerprint = %s, request_json = %s,
                            result_json = '{}', job_status = %s, priority = %s,
                            supersedable = 1, attempts = 0, reasoning_lane = %s,
                            available_at = %s, lease_owner = '', lease_expires_at = '',
                            heartbeat_at = '', claimed_at = '', current_stage = '',
                            stage_started_at = '', stage_updated_at = '',
                            stage_details_json = NULL, release_fingerprint = '',
                            validation_cohort_id = '', runtime_revision = '',
                            superseded_by_job_id = '', terminal_reason_code = '',
                            queue_wait_ms = 0, duration_ms = 0, last_error = '',
                            completed_at = '', updated_at = %s
                        WHERE job_id = %s
                          AND job_status IN ('queued', 'retry', 'awaiting_source', 'awaiting_world_projection')
                        """,
                        (
                            str(source_event.event_id or "")[:191],
                            str(source_boundary.get("snapshotId") or "")[:191],
                            str(source_boundary.get("generatedAt") or "")[:40],
                            canonical_json(source_boundaries),
                            payload_fingerprint(source_event.to_dict()),
                            str(material["scopeKey"] or "")[:191],
                            request.input_fingerprint[:64],
                            material["requestJson"],
                            "queued" if source_boundaries else "awaiting_source",
                            priority,
                            material["lane"],
                            stamp,
                            stamp,
                            job_id,
                        ),
                    )
                    if int(getattr(cursor, "rowcount", 0) or 0) != 1:
                        raise RuntimeError(
                            "The durable reasoning mailbox slot changed during ingress."
                        )
                    if predecessor_job_ids:
                        placeholders = ",".join(["%s"] * len(predecessor_job_ids))
                        updated = connection.execute(
                            "UPDATE reasoning_engine_jobs SET job_status = 'superseded', "
                            "completed_at = %s, available_at = '', lease_owner = '', "
                            "lease_expires_at = '', superseded_by_job_id = %s, "
                            "terminal_reason_code = 'newer-scope-owner', "
                            "last_error = 'Merged into the durable latest-state mailbox slot.', "
                            "updated_at = %s WHERE job_id IN (" + placeholders + ")",
                            (stamp, job_id, stamp, *predecessor_job_ids),
                        )
                        superseded += int(getattr(updated, "rowcount", 0) or 0)
                    saved_jobs.append(job_id)
                    mailbox_updates += 1
                    continue
                job_id = "reasoning-engine-job:" + uuid.uuid4().hex
                cursor = connection.execute(
                    """
                    INSERT IGNORE INTO reasoning_engine_jobs (
                        job_id, deployment_id, source_event_id, source_snapshot_id,
                        source_snapshot_at, source_boundary_json, source_payload_hash, scope_key,
                        input_fingerprint, request_json, result_json, job_status,
                        priority, supersedable, reasoning_lane, available_at, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}', %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        job_id,
                        str(deployment_id or "")[:191],
                        str(source_event.event_id or "")[:191],
                        str(source_boundary.get("snapshotId") or "")[:191],
                        str(source_boundary.get("generatedAt") or "")[:40],
                        canonical_json(source_boundaries),
                        payload_fingerprint(source_event.to_dict()),
                        str(material["scopeKey"] or "")[:191],
                        request.input_fingerprint[:64],
                        material["requestJson"],
                        "queued" if source_boundaries else "awaiting_source",
                        cls.event_priority(source_event),
                        1 if request.supersedable else 0,
                        material["lane"],
                        stamp,
                        stamp,
                        stamp,
                    ),
                )
                saved = bool(int(getattr(cursor, "rowcount", 0) or 0))
                if not saved:
                    continue
                saved_jobs.append(job_id)
                cls.persist_job_sources_with_connection(
                    connection,
                    deployment_id,
                    job_id,
                    source_event,
                    predecessor_job_ids=[row.get("job_id") for row in pending_rows],
                )
                if request.supersedable:
                    updated = connection.execute(
                        """
                        UPDATE reasoning_engine_jobs
                        SET job_status = 'superseded', completed_at = %s,
                            lease_owner = '', lease_expires_at = '', updated_at = %s,
                            superseded_by_job_id = %s,
                            terminal_reason_code = 'newer-scope-owner',
                            last_error = 'A newer direct source revision owns this scope.'
                        WHERE deployment_id = %s AND scope_key = %s
                          AND job_id <> %s AND supersedable = 1
                          AND job_status IN ('queued', 'retry', 'awaiting_source', 'awaiting_world_projection')
                        """,
                        (stamp, stamp, job_id, deployment_id, material["scopeKey"], job_id),
                    )
                    superseded += int(getattr(updated, "rowcount", 0) or 0)
        return {
            "saved": bool(saved_jobs),
            "savedJobIds": saved_jobs,
            "deploymentIds": deployments,
            "supersededCount": superseded,
            "mailboxUpdatedCount": mailbox_updates,
            "sourceShardCount": len(source_events),
            "sourceShardSymbolLimit": 1,
            "nativeTargetSymbolLimit": symbol_limit,
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-ingress")
    def ingress_event(self, event) -> Dict[str, object]:
        """Idempotently materialize one durable source event for V2."""

        with self.transaction() as connection:
            return self.ingress_event_with_connection(connection, event)

    @reasoning_queue_deadlock_retry("reasoning-engine-reshard")
    def reshard_claimed_job(
        self,
        job_id: str,
        event,
        max_symbols: int,
        worker_id: str = "",
        claimed_at: str = "",
    ) -> Dict[str, object]:
        """Atomically replace one legacy oversized job with bounded shards."""

        source_events = shard_reasoning_event(event, max_symbols)
        if len(source_events) <= 1:
            return {"status": "unchanged", "shardCount": len(source_events)}
        stamp = iso_utc()
        inserted_job_ids = []
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM reasoning_engine_jobs WHERE job_id = %s FOR UPDATE",
                (str(job_id or ""),),
            ).fetchone() or {}
            if not row:
                return {"status": "missing", "shardCount": 0}
            if str(row.get("job_status") or "") != "processing":
                return {"status": "lease-lost", "shardCount": 0}
            if str(worker_id or "") and str(row.get("lease_owner") or "") != str(worker_id or ""):
                return {"status": "lease-lost", "shardCount": 0}
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            deployment_id = str(row.get("deployment_id") or "")
            priority = int(row.get("priority") or self.event_priority(event))
            first_event = source_events[0]
            first_request = independent_reasoning_request(deployment_id, [first_event])
            first_payload = dict(first_event.payload or {})
            first_boundary = first_payload.get("verifiedSourceSnapshot")
            first_boundary = dict(first_boundary or {}) if isinstance(first_boundary, Mapping) else {}
            first_boundaries = [
                dict(value)
                for value in first_payload.get("verifiedSourceSnapshots") or []
                if isinstance(value, Mapping) and value
            ] or ([first_boundary] if first_boundary else [])
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET source_event_id = %s, source_snapshot_id = %s,
                    source_snapshot_at = %s, source_boundary_json = %s,
                    source_payload_hash = %s, scope_key = %s,
                    input_fingerprint = %s, request_json = %s, result_json = '{}',
                    job_status = 'queued', supersedable = %s, reasoning_lane = %s,
                    available_at = %s, lease_owner = '', lease_expires_at = '',
                    heartbeat_at = '', claimed_at = '', current_stage = '',
                    stage_started_at = '', stage_updated_at = '', stage_details_json = NULL,
                    duration_ms = 0,
                    last_error = 'Oversized source event was split before TypeDB execution.',
                    completed_at = '', updated_at = %s
                WHERE job_id = %s
                """,
                (
                    str(first_event.event_id or "")[:191],
                    str(first_boundary.get("snapshotId") or "")[:191],
                    str(first_boundary.get("generatedAt") or "")[:40],
                    canonical_json(first_boundaries),
                    payload_fingerprint(first_event.to_dict()),
                    first_request.scope_id[:191],
                    first_request.input_fingerprint[:64],
                    canonical_json({
                        "request": first_request.to_dict(),
                        "sourceEvent": first_event.to_dict(),
                    }),
                    1 if first_request.supersedable else 0,
                    FactDelta.from_request(first_request).lane,
                    stamp,
                    stamp,
                    str(job_id or ""),
                ),
            )
            connection.execute(
                "DELETE FROM reasoning_engine_job_sources WHERE survivor_job_id = %s",
                (str(job_id or ""),),
            )
            self.persist_job_sources_with_connection(
                connection,
                deployment_id,
                str(job_id or ""),
                first_event,
            )
            inserted_job_ids.append(str(job_id or ""))
            for source_event in source_events[1:]:
                request = independent_reasoning_request(deployment_id, [source_event])
                event_payload = dict(source_event.payload or {})
                source_boundary = event_payload.get("verifiedSourceSnapshot")
                source_boundary = dict(source_boundary or {}) if isinstance(source_boundary, Mapping) else {}
                source_boundaries = [
                    dict(value)
                    for value in event_payload.get("verifiedSourceSnapshots") or []
                    if isinstance(value, Mapping) and value
                ] or ([source_boundary] if source_boundary else [])
                child_job_id = "reasoning-engine-job:" + uuid.uuid4().hex
                cursor = connection.execute(
                    """
                    INSERT IGNORE INTO reasoning_engine_jobs (
                        job_id, deployment_id, source_event_id, source_snapshot_id,
                        source_snapshot_at, source_boundary_json, source_payload_hash, scope_key,
                        input_fingerprint, request_json, result_json, job_status,
                        priority, supersedable, reasoning_lane, available_at, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}', 'queued', %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        child_job_id,
                        deployment_id[:191],
                        str(source_event.event_id or "")[:191],
                        str(source_boundary.get("snapshotId") or "")[:191],
                        str(source_boundary.get("generatedAt") or "")[:40],
                        canonical_json(source_boundaries),
                        payload_fingerprint(source_event.to_dict()),
                        request.scope_id[:191],
                        request.input_fingerprint[:64],
                        canonical_json({
                            "request": request.to_dict(),
                            "sourceEvent": source_event.to_dict(),
                        }),
                        priority,
                        1 if request.supersedable else 0,
                        FactDelta.from_request(request).lane,
                        stamp,
                        stamp,
                        stamp,
                    ),
                )
                if int(getattr(cursor, "rowcount", 0) or 0):
                    inserted_job_ids.append(child_job_id)
                    self.persist_job_sources_with_connection(
                        connection,
                        deployment_id,
                        child_job_id,
                        source_event,
                    )
        return {
            "status": "resharded",
            "shardCount": len(source_events),
            "jobIds": inserted_job_ids,
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-backlog-compaction")
    def compact_supersedable_backlog(
        self,
        deployment_id: str,
        limit: int = 2000,
    ) -> Dict[str, object]:
        """Collapse historical pending deltas into one latest-state job per slot.

        This is both a one-time migration for pre-slot V2 jobs and a bounded
        recovery path after an interrupted ingress transaction. Processing and
        non-fungible jobs are deliberately excluded.
        """

        stamp = iso_utc()
        scanned = 0
        compacted = 0
        migrated = 0
        age_resets = 0
        groups = {}
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM reasoning_engine_jobs WHERE deployment_id = %s "
                "AND supersedable = 1 AND job_status IN ('queued', 'retry', 'awaiting_source', 'awaiting_world_projection') "
                "ORDER BY source_snapshot_at, created_at, job_id LIMIT %s FOR UPDATE",
                (str(deployment_id or ""), max(1, min(10000, int(limit or 2000)))),
            ).fetchall()
            for row in rows or []:
                event = self.stored_source_event(row)
                if event is None:
                    continue
                lane = str(row.get("reasoning_lane") or "") or FactDelta.from_request(
                    independent_reasoning_request(deployment_id, [event])
                ).lane
                slot = reasoning_queue_slot_key(event, lane)
                groups.setdefault(slot, []).append((dict(row), event))
                scanned += 1

            for slot, items in groups.items():
                survivor_row, survivor_event = max(
                    items,
                    key=lambda value: (
                        str(value[0].get("source_snapshot_at") or ""),
                        str((value[1].payload or {}).get("sourceObservedAt") or ""),
                        str(value[0].get("created_at") or ""),
                        str(value[0].get("job_id") or ""),
                    ),
                )
                merged_event = merge_reasoning_events([event for _, event in items])
                if merged_event.event_id != survivor_event.event_id:
                    merged_event = DomainEvent(
                        name=merged_event.name,
                        aggregate_id=merged_event.aggregate_id,
                        schema_version=merged_event.schema_version,
                        payload=dict(merged_event.payload or {}),
                        occurred_at=max(merged_event.occurred_at, survivor_event.occurred_at),
                        event_id=survivor_event.event_id,
                        correlation_id=survivor_event.correlation_id or merged_event.correlation_id,
                    )
                material = self.queued_job_material(deployment_id, merged_event)
                survivor_id = str(survivor_row.get("job_id") or "")
                replaced_ids = [
                    str(row.get("job_id") or "")
                    for row, _ in items
                    if str(row.get("job_id") or "") != survivor_id
                ]
                if replaced_ids:
                    placeholders = ",".join(["%s"] * len(replaced_ids))
                    connection.execute(
                        "UPDATE reasoning_engine_jobs SET job_status = 'superseded', completed_at = %s, "
                        "available_at = '', lease_owner = '', lease_expires_at = '', heartbeat_at = '', "
                        "current_stage = '', stage_started_at = '', stage_updated_at = '', stage_details_json = NULL, "
                        "last_error = 'Merged into the newest durable reasoning slot.', updated_at = %s "
                        "WHERE job_id IN (" + placeholders + ")",
                        (stamp, stamp, *replaced_ids),
                    )
                    compacted += len(replaced_ids)
                scope_migrated = str(survivor_row.get("scope_key") or "") != slot
                if scope_migrated:
                    migrated += 1
                self.persist_job_sources_with_connection(
                    connection,
                    deployment_id,
                    survivor_id,
                    merged_event,
                    predecessor_job_ids=replaced_ids,
                )
                compacted_age_reset = bool(
                    str(survivor_row.get("last_error") or "").startswith("Coalesced ")
                    and str(survivor_row.get("created_at") or "")
                    < str(survivor_row.get("updated_at") or "")
                )
                if not replaced_ids and not scope_migrated and not compacted_age_reset:
                    continue
                if compacted_age_reset:
                    age_resets += 1
                primary = material["primary"]
                connection.execute(
                    "UPDATE reasoning_engine_jobs SET source_snapshot_id = %s, source_snapshot_at = %s, "
                    "source_boundary_json = %s, source_payload_hash = %s, scope_key = %s, "
                    "input_fingerprint = %s, request_json = %s, job_status = %s, priority = %s, "
                    "reasoning_lane = %s, available_at = %s, lease_owner = '', lease_expires_at = '', "
                    "heartbeat_at = '', current_stage = '', stage_started_at = '', stage_updated_at = '', "
                    "stage_details_json = NULL, last_error = %s, completed_at = '', created_at = %s, updated_at = %s "
                    "WHERE job_id = %s",
                    (
                        str(primary.get("snapshotId") or "")[:191],
                        str(primary.get("generatedAt") or "")[:40],
                        canonical_json(material["boundaries"]),
                        payload_fingerprint(merged_event.to_dict()),
                        slot[:191],
                        material["request"].input_fingerprint[:64],
                        material["requestJson"],
                        "queued" if material["boundaries"] else "awaiting_source",
                        max(int(row.get("priority") or 0) for row, _ in items),
                        material["lane"],
                        stamp,
                        (
                            "Coalesced " + str(len(items)) + " pending fact changes into the latest source snapshot."
                            if len(items) > 1 else ""
                        ),
                        min((str(row.get('created_at') or stamp) for row, _ in items), default=stamp),
                        stamp,
                        survivor_id,
                    ),
                )
        return {
            "status": "compacted" if compacted or migrated or age_resets else "unchanged",
            "scannedCount": scanned,
            "slotCount": len(groups),
            "compactedCount": compacted,
            "migratedCount": migrated,
            "queueAgeResetCount": age_resets,
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-stale-observation-supersede")
    def supersede_stale_observation_jobs(
        self,
        deployment_id: str,
        maximum_age_seconds: int = 900,
        limit: int = 500,
    ) -> Dict[str, object]:
        """Expire obsolete market snapshots without replaying stale alerts.

        Price and portfolio observations are replaceable current-state inputs.
        Context, disclosure, research and user-action events remain durable and
        are never terminalized by this age policy.
        """

        bounded_age = max(60, min(24 * 60 * 60, int(maximum_age_seconds or 900)))
        cutoff = iso_utc(utc_now() - timedelta(seconds=bounded_age))
        stamp = iso_utc()
        stale_ids = []
        stale_classes = {}
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT job_id, request_json FROM reasoning_engine_jobs "
                "WHERE deployment_id = %s AND supersedable = 1 "
                "AND job_status IN ('queued', 'retry', 'awaiting_source', 'awaiting_world_projection') "
                "AND created_at < %s "
                "AND (source_snapshot_at = '' OR source_snapshot_at < %s) "
                "ORDER BY created_at, job_id LIMIT %s FOR UPDATE SKIP LOCKED",
                (
                    str(deployment_id or ""),
                    cutoff,
                    cutoff,
                    max(1, min(5000, int(limit or 500))),
                ),
            ).fetchall()
            for row in rows or []:
                stored = json_value(row.get("request_json"), {})
                source = stored.get("sourceEvent") if isinstance(stored, Mapping) else {}
                payload = source.get("payload") if isinstance(source, Mapping) else {}
                payload = payload if isinstance(payload, Mapping) else {}
                request = stored.get("request") if isinstance(stored, Mapping) else {}
                request = request if isinstance(request, Mapping) else {}
                context = request.get("context") if isinstance(request, Mapping) else {}
                context = context if isinstance(context, Mapping) else {}
                context_work_classes = [
                    str(value or "").strip().upper()
                    for value in context.get("workClasses") or []
                    if str(value or "").strip()
                ]
                work_class = str(
                    (payload or {}).get("workClass") or ""
                ).strip().upper()
                if not work_class and len(set(context_work_classes)) == 1:
                    work_class = context_work_classes[0]
                by_symbol = payload.get("factTypesBySymbol")
                symbols = request.get("symbols") or []
                if not work_class and symbols and isinstance(by_symbol, Mapping):
                    # A shard retains its parent's batch-wide factTypes for
                    # audit. Classify every actual subject with the existing
                    # per-symbol contract; another subject's research must
                    # not turn an obsolete quote into durable evidence.
                    event = DomainEvent.from_dict(dict(source))
                    classes = {event_work_class(event, symbol) for symbol in symbols}
                    if classes and classes <= {"MARKET", "PORTFOLIO"}:
                        work_class = "PORTFOLIO" if "PORTFOLIO" in classes else "MARKET"
                    else:
                        continue
                if not work_class and len(set(context_work_classes)) > 1:
                    # An ambiguous mixed request is not replaceable merely
                    # because its fallback fact list contains a quote.
                    continue
                if not work_class:
                    fact_types = (
                        (payload or {}).get("factTypes")
                        or request.get("fact_types")
                        or context.get("factTypes")
                        or []
                    )
                    work_class = work_class_for_fact_types(
                        fact_types,
                        trigger=(payload or {}).get("trigger") or request.get("trigger"),
                    )
                if work_class not in {"MARKET", "PORTFOLIO"}:
                    continue
                stale_ids.append(str(row.get("job_id") or ""))
                stale_classes[work_class] = stale_classes.get(work_class, 0) + 1
            if stale_ids:
                placeholders = ",".join(["%s"] * len(stale_ids))
                connection.execute(
                    "UPDATE reasoning_engine_jobs SET job_status = 'superseded', "
                    "lease_owner = '', lease_expires_at = '', heartbeat_at = '', "
                    "current_stage = '', stage_started_at = '', stage_updated_at = '', "
                    "stage_details_json = NULL, available_at = '', completed_at = %s, "
                    "last_error = %s, updated_at = %s WHERE job_id IN (" + placeholders + ")",
                    (
                        stamp,
                        "Obsolete current-state observation expired before replay; a fresh source event will be evaluated.",
                        stamp,
                        *stale_ids,
                    ),
                )
        return {
            "status": "superseded" if stale_ids else "unchanged",
            "deploymentId": str(deployment_id or ""),
            "supersededCount": len(stale_ids),
            "workClassCounts": stale_classes,
            "maximumAgeSeconds": bounded_age,
            "cutoff": cutoff,
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-local-lease-recovery")
    def recover_dead_local_leases(
        self,
        deployment_id: str,
        current_worker_id: str = "",
        host_name: str = "",
        process_alive=None,
    ) -> Dict[str, object]:
        """Immediately return jobs owned by a dead worker on this machine.

        The durable expiry remains authoritative for remote or ambiguous
        owners. A supervised local restart has stronger evidence: the worker
        ID contains its host and PID, so the replacement can recover only a
        process that the local OS confirms no longer exists.
        """

        local_host = str(host_name or socket.gethostname()).strip()
        alive = process_alive if callable(process_alive) else local_process_is_alive
        stamp = iso_utc()
        recovered_job_ids = []
        superseded_job_ids = []
        recovered_owners = []
        with self.transaction() as connection:
            protected_deployments = {str(deployment_id or "")}
            try:
                control = connection.execute(
                    "SELECT active_deployment_id, delivery_deployment_id, candidate_deployment_id "
                    "FROM reasoning_engine_control WHERE control_id = 'global'"
                ).fetchone() or {}
                protected_deployments.update(
                    str(control.get(key) or "").strip()
                    for key in (
                        "active_deployment_id",
                        "delivery_deployment_id",
                        "candidate_deployment_id",
                    )
                    if str(control.get(key) or "").strip()
                )
            except (AttributeError, TypeError):
                pass
            # Only this host's bounded lease slice can be proven dead by the
            # local OS.  The previous global FOR UPDATE scan locked every
            # active worker claim and could stall ordinary queue traffic.
            rows = connection.execute(
                "SELECT job_id, deployment_id, lease_owner FROM reasoning_engine_jobs "
                "WHERE job_status = 'processing' AND lease_owner LIKE %s "
                "ORDER BY updated_at ASC LIMIT 256 FOR UPDATE SKIP LOCKED",
                (local_host.replace("%", "\\%").replace("_", "\\_") + ":%",),
            ).fetchall()
            for row in rows or []:
                owner = str(row.get("lease_owner") or "")
                if not owner or owner == str(current_worker_id or ""):
                    continue
                owner_host, process_id = reasoning_worker_process_owner(owner)
                if owner_host != local_host or process_id <= 0:
                    continue
                try:
                    owner_alive = bool(alive(process_id))
                except Exception:  # noqa: BLE001 - uncertain ownership keeps the lease.
                    owner_alive = True
                if owner_alive:
                    continue
                job_id = str(row.get("job_id") or "")
                job_deployment = str(row.get("deployment_id") or deployment_id or "")
                if job_deployment in protected_deployments:
                    recovered_job_ids.append(job_id)
                else:
                    superseded_job_ids.append(job_id)
                recovered_owners.append(owner)
            recovered_job_ids = [value for value in recovered_job_ids if value]
            superseded_job_ids = [value for value in superseded_job_ids if value]
            if recovered_job_ids:
                placeholders = ",".join(["%s"] * len(recovered_job_ids))
                connection.execute(
                    "UPDATE reasoning_engine_jobs SET job_status = 'retry', "
                    "lease_owner = '', lease_expires_at = '', heartbeat_at = '', "
                    "claimed_at = '', current_stage = '', stage_started_at = '', "
                    "stage_updated_at = '', stage_details_json = NULL, available_at = %s, "
                    "last_error = 'The previous local V2 worker stopped; retrying immediately.', "
                    "updated_at = %s WHERE job_status = 'processing' "
                    "AND job_id IN (" + placeholders + ")",
                    (stamp, stamp, *recovered_job_ids),
                )
            if superseded_job_ids:
                placeholders = ",".join(["%s"] * len(superseded_job_ids))
                connection.execute(
                    "UPDATE reasoning_engine_jobs SET job_status = 'superseded', "
                    "lease_owner = '', lease_expires_at = '', heartbeat_at = '', claimed_at = '', "
                    "current_stage = '', stage_started_at = '', stage_updated_at = '', "
                    "stage_details_json = NULL, available_at = '', completed_at = %s, "
                    "last_error = 'Obsolete V2 deployment worker stopped; claim superseded.', "
                    "updated_at = %s WHERE job_status = 'processing' "
                    "AND job_id IN (" + placeholders + ")",
                    (stamp, stamp, *superseded_job_ids),
                )
        return {
            "status": "recovered" if recovered_job_ids or superseded_job_ids else "unchanged",
            "recoveredCount": len(recovered_job_ids),
            "recoveredJobIds": recovered_job_ids,
            "supersededCount": len(superseded_job_ids),
            "supersededJobIds": superseded_job_ids,
            "recoveredOwnerCount": len(set(recovered_owners)),
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-worker-lease-release")
    def release_worker_leases(
        self,
        deployment_id: str,
        worker_id: str,
        reason: str = "The V2 worker stopped; retrying immediately.",
    ) -> Dict[str, object]:
        """Return this worker's in-flight jobs before a managed restart.

        Lease expiry remains the crash fallback. A supervised SIGTERM has an
        exact owner identity, so retaining those claims for the full lease
        interval only creates avoidable queue latency.
        """

        owner = str(worker_id or "").strip()
        if not owner:
            return {"status": "unchanged", "releasedCount": 0, "workerId": ""}
        stamp = iso_utc()
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE reasoning_engine_jobs SET job_status = 'retry', "
                "lease_owner = '', lease_expires_at = '', heartbeat_at = '', "
                "claimed_at = '', current_stage = '', stage_started_at = '', "
                "stage_updated_at = '', stage_details_json = NULL, "
                "available_at = %s, last_error = %s, updated_at = %s "
                "WHERE deployment_id = %s AND job_status = 'processing' AND lease_owner = %s",
                (
                    stamp,
                    str(reason or "The V2 worker stopped; retrying immediately.")[:500],
                    stamp,
                    str(deployment_id or ""),
                    owner,
                ),
            )
        released = max(0, int(getattr(cursor, "rowcount", 0) or 0))
        return {
            "status": "released" if released else "unchanged",
            "releasedCount": released,
            "workerId": owner,
            "deploymentId": str(deployment_id or ""),
            "availableAt": stamp if released else "",
        }

    def lane_aged_cutoff(self):
        try:
            maximum_wait = int(float(str(self.runtime_settings.get("reasoningEngineV2LaneMaxWaitSeconds") or "120")))
        except (TypeError, ValueError):
            maximum_wait = 120
        return iso_utc(utc_now() - timedelta(seconds=max(30, min(1800, maximum_wait))))

    def next_lane(self, deployment_id: str) -> str:
        stamp = iso_utc()
        aged_cutoff = self.lane_aged_cutoff()
        boundary_filter = (
            " AND source_boundary_json IS NOT NULL AND source_boundary_json NOT IN ('', '[]') "
            if str(self.runtime_settings.get("reasoningEngineV2RequireSourceBoundary") or "1").strip().lower()
            not in {"0", "false", "no", "off", "disabled"}
            else ""
        )
        with self.connect() as connection:
            order, order_params = claim_order(claim_turn(connection, deployment_id), aged_cutoff)
            row = connection.execute(
                "SELECT /* operation:reasoning-lane-peek */ reasoning_lane FROM reasoning_engine_jobs WHERE deployment_id = %s "
                "AND job_status IN ('queued', 'retry', 'awaiting_world_projection') AND (available_at = '' OR available_at <= %s) "
                + boundary_filter + source_predecessor_filter() +
                "ORDER BY " + order + " LIMIT 1",
                (str(deployment_id or ""), stamp, *order_params),
            ).fetchone()
        return str((row or {}).get("reasoning_lane") or "")

    @reasoning_queue_deadlock_retry("reasoning-engine-job-claim")
    def claim(
        self,
        deployment_id: str,
        worker_id: str,
        limit: int = 1,
        lease_seconds: int = 600,
        reasoning_lane: str = "",
    ) -> List[Dict[str, object]]:
        stamp = iso_utc()
        lease_until = iso_utc(utc_now() + timedelta(seconds=max(60, int(lease_seconds or 600))))
        bounded = max(1, min(20, int(limit or 1)))
        # Look past an incompatible boundary without claiming and deferring it.
        # Locks and deserialization stay bounded even during a large backlog.
        lookahead = min(100, bounded * 5) if bounded > 1 else 1
        aged_cutoff = self.lane_aged_cutoff()
        boundary_filter = (
            " AND source_boundary_json IS NOT NULL AND source_boundary_json NOT IN ('', '[]')"
            if str(self.runtime_settings.get("reasoningEngineV2RequireSourceBoundary") or "1").strip().lower()
            not in {"0", "false", "no", "off", "disabled"}
            else ""
        )
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = 'retry', lease_owner = '', lease_expires_at = '',
                    heartbeat_at = '', current_stage = '', stage_started_at = '',
                    stage_updated_at = '', stage_details_json = NULL,
                    available_at = %s,
                    last_error = 'The prior V2 worker lease expired; retrying safely.',
                    updated_at = %s
                WHERE deployment_id = %s AND job_status = 'processing'
                  AND lease_expires_at <> '' AND lease_expires_at < %s
                """,
                (stamp, stamp, str(deployment_id or ""), stamp),
            )
            lane_filter = " AND reasoning_lane = %s" if str(reasoning_lane or "") else ""
            lane_params = (str(reasoning_lane or ""),) if lane_filter else ()
            streak = claim_turn(connection, str(deployment_id or ""), lock=True, stamp=stamp)
            order, order_params = claim_order(streak, aged_cutoff)
            columns = "job_id, request_json" if bounded > 1 else "*"
            rows = connection.execute(
                "SELECT /* operation:reasoning-claim-candidates */ " + columns + """ FROM reasoning_engine_jobs
                WHERE deployment_id = %s
                  AND job_status IN ('queued', 'retry', 'awaiting_world_projection')
                  AND (available_at = '' OR available_at <= %s)
                  AND (lease_expires_at = '' OR lease_expires_at < %s)
                """ + boundary_filter + lane_filter + source_predecessor_filter() + " ORDER BY " + order
                + " LIMIT %s FOR UPDATE SKIP LOCKED",
                (str(deployment_id or ""), stamp, stamp, *lane_params, *order_params, lookahead),
            ).fetchall()
            if rows and bounded > 1:
                def compatible_key(row):
                    event = self.stored_source_event(row)
                    if event is None:
                        return ("unbound-job", str(row.get("job_id") or ""))
                    lane = FactDelta.from_request(independent_reasoning_request(deployment_id, [event])).lane
                    return reasoning_batch_key(event.to_dict(), lane)
                anchor_key = compatible_key(rows[0])
                try:
                    symbol_limit = max(1, min(200, int(float(
                        self.runtime_settings.get("typedbNativeRuleTargetSymbolLimit") or 4
                    ))))
                except (TypeError, ValueError):
                    symbol_limit = 4
                selected = []
                selected_events = []
                for row in rows:
                    if compatible_key(row) != anchor_key:
                        continue
                    event = self.stored_source_event(row)
                    source = event.to_dict() if event is not None else {}
                    # An oversized anchor still reaches the existing durable
                    # resharding path; additional jobs must fit before claim.
                    if selected and not reasoning_batch_fits([*selected_events, source], symbol_limit):
                        continue
                    selected.append(row)
                    selected_events.append(source)
                    if len(selected) >= bounded:
                        break
                rows = selected
            job_ids = [str(row.get("job_id") or "") for row in rows or []]
            if not job_ids:
                return []
            placeholders = ",".join(["%s"] * len(job_ids))
            if bounded > 1:
                # Retry results may hold full graph packets. Read them only
                # for the selected claims, never for the lookahead window.
                hydrated = connection.execute(
                    "SELECT * FROM reasoning_engine_jobs WHERE job_id IN (" + placeholders + ")",
                    tuple(job_ids),
                ).fetchall()
                by_id = {str(row.get("job_id") or ""): row for row in hydrated or []}
                if set(by_id) != set(job_ids):
                    raise RuntimeError("Locked reasoning claim inventory changed")
                rows = [by_id[job_id] for job_id in job_ids]
            connection.execute(
                "UPDATE reasoning_engine_jobs SET job_status = 'processing', lease_owner = %s, "
                "lease_expires_at = %s, heartbeat_at = %s, claimed_at = %s, "
                "current_stage = 'claimed', stage_started_at = %s, stage_updated_at = %s, "
                "stage_details_json = NULL, "
                "queue_wait_ms = TIMESTAMPDIFF(MICROSECOND, STR_TO_DATE(REPLACE(REPLACE(created_at, 'T', ' '), 'Z', ''), '%%Y-%%m-%%d %%H:%%i:%%s.%%f'), UTC_TIMESTAMP(6)) DIV 1000, "
                "updated_at = %s WHERE job_id IN (" + placeholders + ")",
                (
                    str(worker_id or "reasoning-v2"), lease_until, stamp, stamp,
                    stamp, stamp, stamp, *job_ids,
                ),
            )
            finish_claim_turn(connection, str(deployment_id or ""), streak, rows[0], stamp)
        return [
            self.row_payload(
                {
                    **row,
                    "job_status": "processing",
                    "lease_owner": str(worker_id or "reasoning-v2"),
                    "lease_expires_at": lease_until,
                    "heartbeat_at": stamp,
                    "claimed_at": stamp,
                    "current_stage": "claimed",
                }
            )
            for row in rows or []
        ]

    @reasoning_queue_deadlock_retry("reasoning-engine-release-bind")
    def bind_release(
        self,
        job_ids: Iterable[str],
        release_identity: Mapping[str, object],
        reasoning_lane: str,
        worker_id: str = "",
        claimed_tokens: Mapping[str, str] = None,
    ) -> None:
        selected = [str(job_id or "") for job_id in job_ids or [] if str(job_id or "")]
        if not selected:
            return
        release = dict(release_identity or {})
        placeholders = ",".join(["%s"] * len(selected))
        with self.transaction() as connection:
            for job_id in sorted(set(selected)):
                lock_job_claim(
                    connection,
                    job_id,
                    worker_id,
                    (claimed_tokens or {}).get(job_id, ""),
                )
            connection.execute(
                "UPDATE reasoning_engine_jobs SET release_fingerprint = %s, "
                "validation_cohort_id = %s, runtime_revision = %s, reasoning_lane = %s "
                "WHERE job_id IN (" + placeholders + ")",
                (
                    str(release.get("releaseFingerprint") or "")[:64],
                    str(release.get("validationCohortId") or "")[:96],
                    str(release.get("runtimeRevision") or "")[:64],
                    str(reasoning_lane or "CONTEXT")[:32],
                    *selected,
                ),
            )

    @reasoning_queue_deadlock_retry("reasoning-engine-heartbeat")
    def heartbeat(
        self,
        job_ids: Iterable[str],
        worker_id: str,
        lease_seconds: int,
        progress: Mapping[str, object] = None,
        claimed_tokens: Mapping[str, str] = None,
    ) -> bool:
        selected = [str(job_id or "") for job_id in job_ids or [] if str(job_id or "")]
        if not selected:
            return False
        stamp = iso_utc()
        lease_until = iso_utc(utc_now() + timedelta(seconds=max(60, int(lease_seconds or 600))))
        progress_values = dict(progress or {})
        stage = str(progress_values.get("stage") or "")[:96]
        details = dict(progress_values.get("details") or {})
        placeholders = ",".join(["%s"] * len(selected))
        attempt_filter = ""
        attempt_params = []
        if claimed_tokens:
            attempt_filter = (
                " AND ("
                + " OR ".join("(job_id = %s AND claimed_at = %s)" for _ in selected)
                + ")"
            )
            for job_id in selected:
                attempt_params.extend((job_id, str(claimed_tokens.get(job_id) or "")))
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE reasoning_engine_jobs SET heartbeat_at = %s, lease_expires_at = %s, "
                "stage_started_at = CASE WHEN current_stage <> %s THEN %s ELSE stage_started_at END, "
                "current_stage = %s, stage_updated_at = %s, stage_details_json = %s, "
                "updated_at = %s WHERE job_status = 'processing' AND lease_owner = %s "
                "AND lease_expires_at > %s AND job_id IN ("
                + placeholders
                + ")"
                + attempt_filter,
                (
                    stamp,
                    lease_until,
                    stage,
                    stamp,
                    stage,
                    stamp,
                    canonical_json(details),
                    stamp,
                    str(worker_id or ""),
                    stamp,
                    *selected,
                    *attempt_params,
                ),
            )
        return int(getattr(cursor, "rowcount", 0) or 0) == len(selected)

    @reasoning_queue_deadlock_retry("reasoning-engine-job-complete")
    def complete(
        self,
        job_id: str,
        result: Mapping[str, object],
        worker_id: str = "",
        claimed_at: str = "",
    ) -> Dict[str, object]:
        stamp = iso_utc()
        values = dict(result or {})
        with self.transaction() as connection:
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            completion_summary = publish_job_receipts(connection, job_id, values, stamp)
            stored_values = {**values, "market_observation_completion_receipt": completion_summary}
            where = "job_id = %s"
            params = [str(job_id or "")]
            if str(worker_id or ""):
                where += " AND job_status = 'processing' AND lease_owner = %s"
                params.append(str(worker_id or ""))
            cursor = connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = 'completed', result_json = %s,
                    duration_ms = %s, lease_owner = '', lease_expires_at = '',
                    heartbeat_at = '', current_stage = '', stage_started_at = '',
                    stage_updated_at = '', stage_details_json = NULL,
                    last_error = '', terminal_reason_code = 'completed',
                    completed_at = %s, updated_at = %s
                WHERE """ + where,
                (
                    canonical_json(stored_values),
                    max(0, int(values.get("duration_ms") or values.get("durationMs") or 0)),
                    stamp,
                    stamp,
                    *params,
                ),
            )
            if str(worker_id or "") and int(getattr(cursor, "rowcount", 0) or 0) != 1:
                raise RuntimeError("The V2 reasoning job lease was lost before completion publication.")
            publish_evidence = getattr(self, "completion_event_writer", None)
            if publish_evidence is not None:
                publish_evidence(connection, job_id, values)
        return completion_summary

    @reasoning_queue_deadlock_retry("reasoning-engine-receipt-repair")
    def repair_completed_receipts(self, job_id: str) -> Dict[str, object]:
        """Repair from the locked durable result without rewriting a job's state."""
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT job_status, result_json FROM reasoning_engine_jobs "
                "WHERE job_id = %s FOR UPDATE",
                (str(job_id or ""),),
            ).fetchone()
            if not row or str(row.get("job_status") or "") != "completed":
                return {"status": "not-completed", "eventIds": [], "completedCount": 0}
            values = json_value(row.get("result_json"), {})
            if not isinstance(values, Mapping):
                raise ValueError("A completed reasoning result must be an object.")
            return publish_job_receipts(connection, job_id, values, iso_utc())

    @reasoning_queue_deadlock_retry("reasoning-engine-job-defer")
    def defer(
        self,
        job_id: str,
        reason: str,
        retry_after_seconds: int = 15,
        worker_id: str = "",
        claimed_at: str = "",
    ) -> None:
        with self.transaction() as connection:
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = 'queued', lease_owner = '', lease_expires_at = '',
                    heartbeat_at = '', current_stage = '', stage_started_at = '',
                    stage_updated_at = '', stage_details_json = NULL,
                    available_at = %s, last_error = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (
                    iso_utc(utc_now() + timedelta(seconds=max(1, int(retry_after_seconds or 15)))),
                    str(reason or "")[:500],
                    iso_utc(),
                    str(job_id or ""),
                ),
            )

    @reasoning_queue_deadlock_retry("reasoning-engine-world-projection-wait")
    def await_world_projection(
        self,
        job_id: str,
        result: Mapping[str, object],
        reason: str,
        retry_after_seconds: int = 30,
        max_attempts: int = 5,
        worker_id: str = "",
        claimed_at: str = "",
    ) -> Dict[str, object]:
        """Park a tracked subject whose SharedPremiseWorld is not ready.

        This is an expected dependency state, not a generic execution error.
        The bounded counter prevents a deterministic TypeDB projection defect
        from becoming an immortal queue item.
        """

        with self.transaction() as connection:
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            row = connection.execute(
                "SELECT attempts FROM reasoning_engine_jobs WHERE job_id = %s FOR UPDATE",
                (str(job_id or ""),),
            ).fetchone() or {"attempts": 0}
            attempts = int(row.get("attempts") or 0) + 1
            terminal = attempts >= max(1, int(max_attempts or 5))
            base_delay = max(10, int(retry_after_seconds or 30))
            delay = min(900, base_delay * (2 ** min(5, attempts - 1)))
            stamp = iso_utc()
            values = dict(result or {})
            values.update({
                "status": "failed" if terminal else "awaiting_world_projection",
                "retryable": not terminal,
                "retry_after_seconds": 0 if terminal else delay,
                "reason": str(reason or values.get("reason") or "SharedPremiseWorld projection is pending.")[:500],
                "reason_code": str(
                    values.get("reason_code")
                    or values.get("reasonCode")
                    or "shared-premise-world-projection-pending"
                )[:96],
                "world_projection_attempt": attempts,
                "world_projection_max_attempts": max(1, int(max_attempts or 5)),
            })
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = %s, attempts = %s, result_json = %s,
                    lease_owner = '', lease_expires_at = '', heartbeat_at = '',
                    current_stage = '', stage_started_at = '', stage_updated_at = '',
                    stage_details_json = NULL,
                    available_at = %s, last_error = %s, completed_at = %s,
                    updated_at = %s
                WHERE job_id = %s
                """,
                (
                    "failed" if terminal else "awaiting_world_projection",
                    attempts,
                    canonical_json(values),
                    "" if terminal else iso_utc(utc_now() + timedelta(seconds=delay)),
                    str(reason or "")[:500] if terminal else "",
                    stamp if terminal else "",
                    stamp,
                    str(job_id or ""),
                ),
            )
        return {
            "jobId": str(job_id or ""),
            "attemptCount": attempts,
            "terminal": terminal,
            "retryAfterSeconds": 0 if terminal else delay,
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-target-scope-repair-wait")
    def await_target_scope_repair(
        self,
        job_id: str,
        result: Mapping[str, object],
        reason: str,
        retry_after_seconds: int = 60,
        max_attempts: int = 2,
        worker_id: str = "",
        claimed_at: str = "",
    ) -> Dict[str, object]:
        """Bound retries after scoped and complete-source Manifest repair fail.

        The projection boundary has already preserved the active ABox. Repeating
        the same immutable input forever cannot improve it and prevents unrelated
        graph work from receiving a fair queue turn.
        """

        with self.transaction() as connection:
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            row = connection.execute(
                "SELECT attempts FROM reasoning_engine_jobs WHERE job_id = %s FOR UPDATE",
                (str(job_id or ""),),
            ).fetchone() or {"attempts": 0}
            attempts = int(row.get("attempts") or 0) + 1
            bounded_max_attempts = max(1, int(max_attempts or 2))
            terminal = attempts >= bounded_max_attempts
            base_delay = max(15, int(retry_after_seconds or 60))
            delay = min(900, base_delay * (2 ** min(4, attempts - 1)))
            stamp = iso_utc()
            values = dict(result or {})
            values.update({
                "status": "failed" if terminal else "awaiting_target_scope_repair",
                "retryable": not terminal,
                "retry_after_seconds": 0 if terminal else delay,
                "reason": str(
                    reason
                    or values.get("reason")
                    or "Target-scoped Manifest repair is pending."
                )[:500],
                "reason_code": (
                    "target-scope-repair-exhausted"
                    if terminal
                    else "target-scope-repair-required"
                ),
                "projection_failure_reason_code": "target-scope-repair-required",
                "target_scope_repair_attempt": attempts,
                "target_scope_repair_max_attempts": bounded_max_attempts,
            })
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = %s, attempts = %s, result_json = %s,
                    lease_owner = '', lease_expires_at = '', heartbeat_at = '',
                    current_stage = '', stage_started_at = '', stage_updated_at = '',
                    stage_details_json = NULL,
                    available_at = %s, last_error = %s, completed_at = %s,
                    terminal_reason_code = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (
                    "failed" if terminal else "retry",
                    attempts,
                    canonical_json(values),
                    "" if terminal else iso_utc(utc_now() + timedelta(seconds=delay)),
                    str(reason or "")[:500],
                    stamp if terminal else "",
                    "target-scope-repair-exhausted" if terminal else "",
                    stamp,
                    str(job_id or ""),
                ),
            )
        return {
            "jobId": str(job_id or ""),
            "attemptCount": attempts,
            "maximumAttemptCount": bounded_max_attempts,
            "terminal": terminal,
            "reasonCode": (
                "target-scope-repair-exhausted"
                if terminal
                else "target-scope-repair-required"
            ),
            "retryAfterSeconds": 0 if terminal else delay,
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-job-exclude")
    def exclude(
        self,
        job_id: str,
        result: Mapping[str, object],
        reason: str,
        reason_code: str = "reasoning-scope-not-applicable",
        worker_id: str = "",
        claimed_at: str = "",
    ) -> None:
        """Finish a durable request that has no applicable investment scope."""

        stamp = iso_utc()
        values = dict(result or {})
        values.update({
            "status": "excluded",
            "retryable": False,
            "retry_after_seconds": 0,
            "reason": str(reason or values.get("reason") or "Reasoning scope is not applicable.")[:500],
            "reason_code": str(
                reason_code
                or values.get("reason_code")
                or values.get("reasonCode")
                or "reasoning-scope-not-applicable"
            )[:96],
        })
        with self.transaction() as connection:
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = 'excluded', result_json = %s,
                    lease_owner = '', lease_expires_at = '', heartbeat_at = '',
                    current_stage = '', stage_started_at = '', stage_updated_at = '',
                    stage_details_json = NULL,
                    available_at = '', last_error = '', completed_at = %s,
                    duration_ms = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (
                    canonical_json(values),
                    stamp,
                    max(0, int(values.get("duration_ms") or values.get("durationMs") or 0)),
                    stamp,
                    str(job_id or ""),
                ),
            )

    @reasoning_queue_deadlock_retry("reasoning-engine-job-fail")
    def fail(
        self,
        job_id: str,
        result: Mapping[str, object],
        reason: str,
        reason_code: str = "reasoning-execution-failed",
        worker_id: str = "",
        claimed_at: str = "",
    ) -> None:
        """Finish a durable request after a non-transient execution failure."""

        stamp = iso_utc()
        values = dict(result or {})
        values.update({
            "status": "failed",
            "retryable": False,
            "retry_after_seconds": 0,
            "reason": str(reason or values.get("reason") or "Reasoning execution failed.")[:500],
            "reason_code": str(
                reason_code
                or values.get("reason_code")
                or values.get("reasonCode")
                or "reasoning-execution-failed"
            )[:96],
        })
        with self.transaction() as connection:
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = 'failed', result_json = %s,
                    lease_owner = '', lease_expires_at = '', heartbeat_at = '',
                    current_stage = '', stage_started_at = '', stage_updated_at = '',
                    stage_details_json = NULL,
                    available_at = '', last_error = %s, completed_at = %s,
                    duration_ms = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (
                    canonical_json(values),
                    str(reason or "")[:500],
                    stamp,
                    max(0, int(values.get("duration_ms") or values.get("durationMs") or 0)),
                    stamp,
                    str(job_id or ""),
                ),
            )

    @reasoning_queue_deadlock_retry("reasoning-engine-transient-failure-recovery")
    def replay_unresolved_failures(
        self,
        deployment_id: str,
        limit: int = 3,
        maximum_recovery_attempts: int = 1,
    ) -> Dict[str, object]:
        """Create bounded recovery jobs while preserving immutable failure rows."""

        clean_deployment_id = str(deployment_id or "").strip()
        if not clean_deployment_id:
            return {"status": "not-configured", "replayedCount": 0, "jobIds": []}
        replay_limit = max(1, min(10, int(limit or 3)))
        maximum_attempts = max(0, min(2, int(maximum_recovery_attempts or 0)))
        if maximum_attempts == 0:
            return {"status": "disabled", "replayedCount": 0, "jobIds": []}
        replayed_job_ids = []
        skipped_reason_codes = {}
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM reasoning_engine_jobs WHERE deployment_id = %s "
                "AND job_status IN ('failed', 'completed', 'excluded', 'superseded') "
                "AND (job_status = 'failed' OR release_fingerprint <> '') "
                "ORDER BY updated_at DESC, job_id DESC LIMIT 1000 FOR UPDATE",
                (clean_deployment_id,),
            ).fetchall() or []
            latest_by_scope = {}
            for raw in rows:
                row = dict(raw or {})
                scope_key = str(row.get("scope_key") or row.get("job_id") or "").strip()
                if scope_key and scope_key not in latest_by_scope:
                    latest_by_scope[scope_key] = row
            for row in latest_by_scope.values():
                if len(replayed_job_ids) >= replay_limit:
                    break
                if str(row.get("job_status") or "").lower() != "failed":
                    continue
                result = json_value(row.get("result_json"), {})
                reason_code = str(
                    result.get("reason_code")
                    or result.get("reasonCode")
                    or row.get("terminal_reason_code")
                    or "unclassified"
                ).strip()
                if not reasoning_failure_recovery_allowed(reason_code, result):
                    skipped_reason_codes[reason_code or "unclassified"] = int(
                        skipped_reason_codes.get(reason_code or "unclassified") or 0
                    ) + 1
                    continue
                source_event = self.stored_source_event(row)
                if source_event is None:
                    skipped_reason_codes["source-event-unavailable"] = int(
                        skipped_reason_codes.get("source-event-unavailable") or 0
                    ) + 1
                    continue
                source_payload = dict(source_event.payload or {})
                prior_recovery = dict(source_payload.get("reasoningRecovery") or {})
                recovery_attempt = int(prior_recovery.get("attempt") or 0) + 1
                if recovery_attempt > maximum_attempts:
                    skipped_reason_codes["maximum-recovery-attempts"] = int(
                        skipped_reason_codes.get("maximum-recovery-attempts") or 0
                    ) + 1
                    continue
                source_job_id = str(row.get("job_id") or "")
                recovery_identity = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    "orbit-alpha:reasoning-recovery:"
                    + clean_deployment_id
                    + ":"
                    + source_job_id
                    + ":"
                    + str(recovery_attempt),
                ).hex
                source_payload["reasoningRecovery"] = {
                    "attempt": recovery_attempt,
                    "sourceJobId": source_job_id,
                    "sourceEventId": str(source_event.event_id or ""),
                    "reasonCode": reason_code,
                    "requestedAt": iso_utc(),
                }
                recovery_event = DomainEvent(
                    name=source_event.name,
                    aggregate_id=source_event.aggregate_id,
                    schema_version=source_event.schema_version,
                    payload=source_payload,
                    occurred_at=source_event.occurred_at,
                    event_id=("reasoning-recovery:" + recovery_identity)[:191],
                    correlation_id=source_event.correlation_id or source_event.event_id,
                )
                material = self.queued_job_material(clean_deployment_id, recovery_event)
                request = material["request"]
                source_boundary = material["primary"]
                source_boundaries = material["boundaries"]
                recovery_job_id = "reasoning-engine-recovery:" + recovery_identity
                stamp = iso_utc()
                cursor = connection.execute(
                    """
                    INSERT IGNORE INTO reasoning_engine_jobs (
                        job_id, deployment_id, source_event_id, source_snapshot_id,
                        source_snapshot_at, source_boundary_json, source_payload_hash, scope_key,
                        input_fingerprint, request_json, result_json, job_status,
                        priority, supersedable, reasoning_lane, available_at, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}', %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        recovery_job_id,
                        clean_deployment_id[:191],
                        str(recovery_event.event_id or "")[:191],
                        str(source_boundary.get("snapshotId") or "")[:191],
                        str(source_boundary.get("generatedAt") or "")[:40],
                        canonical_json(source_boundaries),
                        payload_fingerprint(recovery_event.to_dict()),
                        str(material["scopeKey"] or "")[:191],
                        request.input_fingerprint[:64],
                        material["requestJson"],
                        "queued" if source_boundaries else "awaiting_source",
                        max(70, int(row.get("priority") or 60)),
                        1 if request.supersedable else 0,
                        material["lane"],
                        stamp,
                        stamp,
                        stamp,
                    ),
                )
                if int(getattr(cursor, "rowcount", 0) or 0) <= 0:
                    continue
                self.persist_job_sources_with_connection(
                    connection,
                    clean_deployment_id,
                    recovery_job_id,
                    recovery_event,
                    predecessor_job_ids=[source_job_id],
                )
                replayed_job_ids.append(recovery_job_id)
        return {
            "status": "replayed" if replayed_job_ids else "unchanged",
            "deploymentId": clean_deployment_id,
            "replayedCount": len(replayed_job_ids),
            "jobIds": replayed_job_ids,
            "skippedReasonCodes": skipped_reason_codes,
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-job-supersede")
    def supersede(
        self, job_id: str, reason: str, worker_id: str = "", claimed_at: str = ""
    ) -> None:
        stamp = iso_utc()
        with self.transaction() as connection:
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = 'superseded', lease_owner = '', lease_expires_at = '',
                    heartbeat_at = '', current_stage = '', stage_started_at = '',
                    stage_updated_at = '', stage_details_json = NULL,
                    available_at = '', last_error = %s,
                    completed_at = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (str(reason or "")[:500], stamp, stamp, str(job_id or "")),
            )

    @reasoning_queue_deadlock_retry("reasoning-engine-deployment-supersede")
    def supersede_pending_deployment(
        self,
        deployment_id: str,
        reason: str,
    ) -> Dict[str, object]:
        """Terminalize work for a deployment that no worker can consume."""

        stamp = iso_utc()
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = 'superseded', lease_owner = '', lease_expires_at = '',
                    heartbeat_at = '', current_stage = '', stage_started_at = '',
                    stage_updated_at = '', stage_details_json = NULL,
                    available_at = '', last_error = %s,
                    completed_at = %s, updated_at = %s
                WHERE deployment_id = %s
                  AND job_status IN ('queued', 'retry', 'awaiting_source', 'awaiting_world_projection')
                """,
                (
                    str(reason or "")[:500],
                    stamp,
                    stamp,
                    str(deployment_id or ""),
                ),
            )
        return {
            "status": "superseded",
            "deploymentId": str(deployment_id or ""),
            "supersededCount": int(getattr(cursor, "rowcount", 0) or 0),
        }

    @reasoning_queue_deadlock_retry("reasoning-engine-job-retry")
    def retry(
        self,
        job_id: str,
        error: str,
        max_attempts: int = 3,
        worker_id: str = "",
        claimed_at: str = "",
    ) -> Dict[str, object]:
        with self.transaction() as connection:
            lock_job_claim(connection, job_id, worker_id, claimed_at)
            row = connection.execute(
                "SELECT attempts FROM reasoning_engine_jobs WHERE job_id = %s FOR UPDATE",
                (str(job_id or ""),),
            ).fetchone() or {"attempts": 0}
            attempts = int(row.get("attempts") or 0) + 1
            terminal = attempts >= max(1, int(max_attempts or 3))
            delay = min(900, 10 * (2 ** min(6, attempts - 1)))
            stamp = iso_utc()
            connection.execute(
                """
                UPDATE reasoning_engine_jobs
                SET job_status = %s, attempts = %s, lease_owner = '',
                    lease_expires_at = '', heartbeat_at = '', current_stage = '',
                    stage_started_at = '', stage_updated_at = '', stage_details_json = NULL,
                    available_at = %s, last_error = %s,
                    completed_at = %s, updated_at = %s
                WHERE job_id = %s
                """,
                (
                    "failed" if terminal else "retry",
                    attempts,
                    "" if terminal else iso_utc(utc_now() + timedelta(seconds=delay)),
                    str(error or "")[:500],
                    stamp if terminal else "",
                    stamp,
                    str(job_id or ""),
                ),
            )
        return {"jobId": str(job_id or ""), "attemptCount": attempts, "terminal": terminal}

    def get(self, job_id: str) -> Dict[str, object]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM reasoning_engine_jobs WHERE job_id = %s",
                (str(job_id or ""),),
            ).fetchone()
            if not row:
                from digital_twin.infrastructure.mysql_history_archive import read_archived_row
                row = read_archived_row(connection, "reasoning_engine_jobs", {"job_id": str(job_id or "")})
        return self.row_payload(row) if row else {}

    def live_queue_state(self, deployment_id: str) -> Dict[str, object]:
        """Return the small TypeDB-writer queue view used by background jobs."""

        clean_deployment_id = str(deployment_id or "").strip()
        if not clean_deployment_id:
            return {
                "status": "not-configured",
                "deploymentId": "",
                "effectivePendingCount": 0,
            }
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT job_status, COUNT(*) AS row_count, MIN(created_at) AS oldest "
                "FROM reasoning_engine_jobs WHERE deployment_id = %s "
                "AND job_status IN ('queued', 'retry', 'processing', 'awaiting_world_projection') "
                "GROUP BY job_status",
                (clean_deployment_id,),
            ).fetchall()
        counts = {
            str(row.get("job_status") or ""): int(row.get("row_count") or 0)
            for row in rows or []
        }
        oldest_values = [
            str(row.get("oldest") or "")
            for row in rows or []
            if str(row.get("job_status") or "") in {"queued", "retry", "processing"}
            and str(row.get("oldest") or "")
        ]
        waiting_oldest_values = [
            str(row.get("oldest") or "")
            for row in rows or []
            if str(row.get("job_status") or "") == "awaiting_world_projection"
            and str(row.get("oldest") or "")
        ]
        pending = sum(counts.get(status, 0) for status in ["queued", "retry", "processing"])
        return {
            "status": "active" if pending else "waiting" if counts.get("awaiting_world_projection", 0) else "idle",
            "probeMode": "active-v2-reasoning-live-queue",
            "deploymentId": clean_deployment_id,
            "effectivePendingCount": pending,
            "pendingCount": pending,
            "queuedCount": counts.get("queued", 0),
            "retryingCount": counts.get("retry", 0),
            "processingCount": counts.get("processing", 0),
            "awaitingWorldProjectionCount": counts.get("awaiting_world_projection", 0),
            "oldestRequestAt": min(oldest_values) if oldest_values else "",
            "oldestAwaitingWorldProjectionAt": (
                min(waiting_oldest_values) if waiting_oldest_values else ""
            ),
        }

    def market_observation_completion_summary(
        self,
        deployment_id: str = "",
        limit: int = 20,
    ) -> Dict[str, object]:
        """Expose the durable observation-to-inference acknowledgement ledger."""

        clean_deployment_id = str(deployment_id or "").strip()
        where = " WHERE deployment_id = %s" if clean_deployment_id else ""
        params = (clean_deployment_id,) if clean_deployment_id else ()
        bounded = max(1, min(200, int(limit or 20)))
        try:
            with self.connect() as connection:
                counts = connection.execute(
                    "SELECT completion_mode, COUNT(*) AS row_count, MAX(completed_at) AS latest "
                    "FROM market_observation_reasoning_receipts" + where
                    + " GROUP BY completion_mode",
                    params,
                ).fetchall()
                latest = connection.execute(
                    "SELECT source_event_id, account_id, symbol, survivor_job_id, deployment_id, "
                    "source_snapshot_id, source_snapshot_at, source_abox_snapshot_id, "
                    "inference_generation_id, release_fingerprint, tbox_release_id, "
                    "tbox_fingerprint, rulebox_release_id, rulebox_fingerprint, "
                    "completion_mode, completed_at "
                    "FROM market_observation_reasoning_receipts" + where
                    + " ORDER BY completed_at DESC, source_event_id DESC LIMIT %s",
                    (*params, bounded),
                ).fetchall()
                pending = connection.execute(
                    "SELECT COUNT(*) AS row_count, MIN(pending_at) AS oldest "
                    "FROM market_observation_reasoning_anchors WHERE pending_event_id <> ''"
                ).fetchone() or {}
        except Exception as error:  # Schema rollout must not hide the queue itself.
            return {
                "contractVersion": MARKET_OBSERVATION_REASONING_RECEIPT_VERSION,
                "status": "unavailable",
                "deploymentId": clean_deployment_id,
                "reason": str(error)[:220],
                "receiptCount": 0,
                "pendingAnchorCount": 0,
                "latestReceipts": [],
            }
        mode_counts = {
            str(row.get("completion_mode") or "unknown"): int(row.get("row_count") or 0)
            for row in counts or []
        }
        rows = []
        for row in latest or []:
            rows.append(MarketObservationReasoningReceipt(
                source_event_id=str(row.get("source_event_id") or ""),
                account_id=str(row.get("account_id") or ""),
                symbol=str(row.get("symbol") or ""),
                survivor_job_id=str(row.get("survivor_job_id") or ""),
                deployment_id=str(row.get("deployment_id") or ""),
                source_snapshot_id=str(row.get("source_snapshot_id") or ""),
                source_snapshot_at=str(row.get("source_snapshot_at") or ""),
                source_abox_snapshot_id=str(row.get("source_abox_snapshot_id") or ""),
                inference_generation_id=str(row.get("inference_generation_id") or ""),
                release_fingerprint=str(row.get("release_fingerprint") or ""),
                tbox_release_id=str(row.get("tbox_release_id") or ""),
                tbox_fingerprint=str(row.get("tbox_fingerprint") or ""),
                rulebox_release_id=str(row.get("rulebox_release_id") or ""),
                rulebox_fingerprint=str(row.get("rulebox_fingerprint") or ""),
                completion_mode=str(row.get("completion_mode") or "direct"),
                completed_at=str(row.get("completed_at") or ""),
            ).to_dict())
        return {
            "contractVersion": MARKET_OBSERVATION_REASONING_RECEIPT_VERSION,
            "status": "pending" if int(pending.get("row_count") or 0) else "healthy",
            "deploymentId": clean_deployment_id,
            "receiptCount": sum(mode_counts.values()),
            "receiptCountByMode": mode_counts,
            "pendingAnchorCount": int(pending.get("row_count") or 0),
            "oldestPendingAnchorAt": str(pending.get("oldest") or ""),
            "missingTboxIdentityCount": sum(
                1 for row in rows if not str(row.get("tboxFingerprint") or "")
            ),
            "latestCompletedAt": max(
                (str(row.get("latest") or "") for row in counts or []),
                default="",
            ),
            "latestReceipts": rows,
        }

    @staticmethod
    def percentile(values: Iterable[int], percentile: float = 0.95) -> int:
        ordered = sorted(max(0, int(value or 0)) for value in values or [])
        if not ordered:
            return 0
        index = max(0, min(len(ordered) - 1, int((len(ordered) - 1) * percentile + 0.999999)))
        return ordered[index]

    def completed_comparison_pairs(
        self,
        baseline_deployment_id: str,
        candidate_deployment_id: str,
        source_event_ids: Iterable[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, object]]:
        """Return unrecorded pairs while serializing the expensive reconciliation read."""

        baseline_id = str(baseline_deployment_id or "").strip()
        candidate_id = str(candidate_deployment_id or "").strip()
        if not baseline_id or not candidate_id or baseline_id == candidate_id:
            return []
        lock_name = "reasoning-comparison-pairs:" + uuid.uuid5(
            uuid.NAMESPACE_URL,
            baseline_id + "|" + candidate_id,
        ).hex
        lock_connection = self.raw_connection(autocommit=True)
        try:
            with lock_connection.cursor() as cursor:
                cursor.execute("SELECT GET_LOCK(%s, 0) AS acquired", (lock_name,))
                row = cursor.fetchone() or {}
            if int(row.get("acquired") or 0) != 1:
                return []
            return self._completed_comparison_pairs_locked(
                baseline_id,
                candidate_id,
                source_event_ids=source_event_ids,
                limit=limit,
            )
        finally:
            # Closing this dedicated connection releases the named lock even
            # when MySQL aborts the bounded SELECT. Never return it to the pool.
            lock_connection.close()

    def _completed_comparison_pairs_locked(
        self,
        baseline_deployment_id: str,
        candidate_deployment_id: str,
        source_event_ids: Iterable[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, object]]:
        """Read comparison pairs after the cross-process lock is acquired."""

        baseline_id = str(baseline_deployment_id or "").strip()
        candidate_id = str(candidate_deployment_id or "").strip()
        if not baseline_id or not candidate_id or baseline_id == candidate_id:
            return []
        selected_source_ids = sorted({
            str(value or "").strip()
            for value in source_event_ids or []
            if str(value or "").strip()
        })[:200]
        direct_source_filter = ""
        lineage_source_filter = ""
        direct_source_params = ()
        lineage_source_params = ()
        if selected_source_ids:
            placeholders = ",".join(["%s"] * len(selected_source_ids))
            direct_source_filter = " AND candidate.source_event_id IN (" + placeholders + ")"
            lineage_source_filter = " AND candidate_source.source_event_id IN (" + placeholders + ")"
            direct_source_params = tuple(selected_source_ids)
            lineage_source_params = tuple(selected_source_ids)
        bounded = max(1, min(200, int(limit or 20)))
        try:
            query_timeout_ms = int(float(str(
                self.runtime_settings.get("reasoningEngineComparisonQueryTimeoutMs")
                or "5000"
            ).strip()))
        except (TypeError, ValueError):
            query_timeout_ms = 5000
        query_timeout_ms = max(1000, min(30000, query_timeout_ms))
        with self.connect() as connection:
            pairs = connection.execute(
                """
                SELECT /*+ MAX_EXECUTION_TIME(""" + str(query_timeout_ms) + """) */
                       pair.candidate_job_id, pair.baseline_job_id,
                       COALESCE(
                           MIN(CASE WHEN pair.source_priority = 0
                                    THEN pair.comparison_source_event_id END),
                           MIN(pair.comparison_source_event_id)
                       ) AS comparison_source_event_id,
                       pair.candidate_release_fingerprint,
                       pair.candidate_completed_at
                FROM (
                    SELECT candidate.job_id AS candidate_job_id,
                           baseline.job_id AS baseline_job_id,
                           candidate.source_event_id AS comparison_source_event_id,
                           candidate.release_fingerprint AS candidate_release_fingerprint,
                           candidate.completed_at AS candidate_completed_at,
                           0 AS source_priority
                    FROM reasoning_engine_jobs candidate
                    INNER JOIN reasoning_engine_jobs baseline
                      ON baseline.source_event_id = candidate.source_event_id
                     AND baseline.scope_key = candidate.scope_key
                     AND baseline.source_snapshot_id = candidate.source_snapshot_id
                     AND baseline.source_snapshot_at = candidate.source_snapshot_at
                     AND baseline.source_payload_hash = candidate.source_payload_hash
                     AND baseline.deployment_id = %s
                     AND baseline.job_status = 'completed'
                    WHERE candidate.deployment_id = %s
                      AND candidate.job_status = 'completed'
                      AND candidate.release_fingerprint <> ''
                      AND candidate.source_event_id <> ''
                    """ + direct_source_filter + """
                    UNION DISTINCT
                    SELECT candidate.job_id AS candidate_job_id,
                           baseline.job_id AS baseline_job_id,
                           candidate_source.source_event_id AS comparison_source_event_id,
                           candidate.release_fingerprint AS candidate_release_fingerprint,
                           candidate.completed_at AS candidate_completed_at,
                           1 AS source_priority
                    FROM reasoning_engine_jobs candidate
                    INNER JOIN reasoning_engine_job_sources candidate_source
                      ON candidate_source.deployment_id = candidate.deployment_id
                     AND candidate_source.survivor_job_id = candidate.job_id
                    INNER JOIN reasoning_engine_job_sources baseline_source
                      ON baseline_source.deployment_id = %s
                     AND baseline_source.source_event_id = candidate_source.source_event_id
                    INNER JOIN reasoning_engine_jobs baseline
                      ON baseline.job_id = baseline_source.survivor_job_id
                     AND baseline.scope_key = candidate.scope_key
                     AND baseline.source_snapshot_id = candidate.source_snapshot_id
                     AND baseline.source_snapshot_at = candidate.source_snapshot_at
                     AND baseline.source_payload_hash = candidate.source_payload_hash
                     AND baseline.deployment_id = %s
                     AND baseline.job_status = 'completed'
                    WHERE candidate.deployment_id = %s
                      AND candidate.job_status = 'completed'
                      AND candidate.release_fingerprint <> ''
                      AND candidate_source.source_event_id <> ''
                      AND NOT EXISTS (
                          SELECT 1 FROM reasoning_engine_jobs direct_baseline
                          WHERE direct_baseline.deployment_id = %s
                            AND direct_baseline.job_status = 'completed'
                            AND direct_baseline.source_event_id = candidate.source_event_id
                            AND direct_baseline.scope_key = candidate.scope_key
                            AND direct_baseline.source_snapshot_id = candidate.source_snapshot_id
                            AND direct_baseline.source_snapshot_at = candidate.source_snapshot_at
                            AND direct_baseline.source_payload_hash = candidate.source_payload_hash
                      )
                    """ + lineage_source_filter + """
                ) pair
                WHERE NOT EXISTS (
                    SELECT 1 FROM reasoning_engine_comparisons comparison_row
                    WHERE comparison_row.candidate_job_id = pair.candidate_job_id
                      AND comparison_row.baseline_job_id = pair.baseline_job_id
                      AND comparison_row.comparison_contract_version = '""" + COMPARISON_INPUT_CONTRACT_VERSION + """'
                )
                GROUP BY pair.candidate_job_id, pair.baseline_job_id,
                         pair.candidate_release_fingerprint, pair.candidate_completed_at
                ORDER BY pair.candidate_completed_at,
                         COALESCE(
                             MIN(CASE WHEN pair.source_priority = 0
                                      THEN pair.comparison_source_event_id END),
                             MIN(pair.comparison_source_event_id)
                         )
                LIMIT %s
                """,
                (
                    baseline_id,
                    candidate_id,
                    *direct_source_params,
                    baseline_id,
                    baseline_id,
                    candidate_id,
                    baseline_id,
                    *lineage_source_params,
                    bounded,
                ),
            ).fetchall()
            job_ids = sorted({
                str(row.get(key) or "")
                for row in pairs or []
                for key in ("candidate_job_id", "baseline_job_id")
                if str(row.get(key) or "")
            })
            if not job_ids:
                return []
            placeholders = ",".join(["%s"] * len(job_ids))
            jobs = connection.execute(
                "SELECT * FROM reasoning_engine_jobs WHERE job_id IN ("
                + placeholders
                + ")",
                tuple(job_ids),
            ).fetchall()
        jobs_by_id = {
            str(row.get("job_id") or ""): self.row_payload(row)
            for row in jobs or []
            if str(row.get("job_id") or "")
        }
        return [
            {
                "sourceEventId": str(row.get("comparison_source_event_id") or ""),
                "baseline": jobs_by_id.get(str(row.get("baseline_job_id") or ""), {}),
                "candidate": jobs_by_id.get(str(row.get("candidate_job_id") or ""), {}),
            }
            for row in pairs or []
            if jobs_by_id.get(str(row.get("baseline_job_id") or ""))
            and jobs_by_id.get(str(row.get("candidate_job_id") or ""))
        ]

    def runtime_summary(self, deployment_id: str) -> Dict[str, object]:
        """Only indexed pending state; no terminal history or result payloads."""
        if not str(deployment_id or "").strip():
            raise ValueError("runtime summary requires a deployment")
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT job_status, reasoning_lane, current_stage, COUNT(*) AS row_count, MIN(created_at) AS oldest, "
                "MIN(NULLIF(source_snapshot_at, '')) AS oldest_source_at, "
                "SUM(CASE WHEN source_snapshot_at = '' THEN 1 ELSE 0 END) AS missing_source_clock_count "
                "FROM reasoning_engine_jobs WHERE deployment_id = %s "
                "AND job_status IN ('queued', 'retry', 'processing', 'awaiting_source', 'awaiting_world_projection') "
                "GROUP BY job_status, reasoning_lane, current_stage", (deployment_id,),
            ).fetchall()
        counts = {status: sum(int(row.get("row_count") or 0) for row in rows
                              if row.get("job_status") == status)
                  for status in ("queued", "retry", "processing", "awaiting_source", "awaiting_world_projection")}
        pending = [row for row in rows if row.get("job_status") in {"queued", "retry", "processing"}]
        oldest = min((str(row.get("oldest") or "") for row in pending), default="")
        source_at = min((str(row["oldest_source_at"]) for row in pending if row.get("oldest_source_at")), default="")
        now = utc_now()
        def age(stamp):
            try:
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                return max(0, int((now - parsed.replace(tzinfo=parsed.tzinfo or timezone.utc)).total_seconds()))
            except (ValueError, TypeError):
                return None
        return {"deploymentId": deployment_id, "status": "ok", "historyIncluded": False,
                "counts": counts, "jobRowCounts": counts,
                "queuedCount": counts["queued"], "retryCount": counts["retry"],
                "processingCount": counts["processing"],
                "pendingCount": sum(counts[key] for key in ("queued", "retry", "processing")),
                "awaitingSourceCount": counts["awaiting_source"],
                "awaitingWorldProjectionCount": counts["awaiting_world_projection"],
                "oldestPendingAt": oldest, "oldestPendingAgeSeconds": age(oldest),
                "oldestPendingSourceAt": source_at, "oldestPendingSourceAgeSeconds": age(source_at),
                "pendingSourceClockMissingCount": sum(int(row["missing_source_clock_count"] or 0) for row in pending),
                "pendingByLane": {lane: sum(int(row["row_count"]) for row in pending if row["reasoning_lane"] == lane)
                                  for lane in sorted({row["reasoning_lane"] for row in pending})},
                "processingStages": [dict(row) for row in pending if row["job_status"] == "processing"],
                "observedAt": iso_utc(now)}

    def summary(
        self,
        deployment_id: str = "",
        lookback: int = 200,
        release_fingerprint: str = "",
        validation_cohort_id: str = "",
        completed_since: str = "",
    ) -> Dict[str, object]:
        params = []
        where = ""
        if str(deployment_id or ""):
            where = " WHERE deployment_id = %s"
            params.append(str(deployment_id or ""))
        cohort_conditions = []
        cohort_params = list(params)
        if str(release_fingerprint or ""):
            cohort_conditions.append("release_fingerprint = %s")
            cohort_params.append(str(release_fingerprint or ""))
        if str(validation_cohort_id or ""):
            cohort_conditions.append("validation_cohort_id = %s")
            cohort_params.append(str(validation_cohort_id or ""))
        if str(completed_since or ""):
            # A validation window owns executions that started after the
            # marker. Filtering by completion time admits an already-running
            # warmup job and its historical queue wait into the cohort.
            cohort_conditions.append("claimed_at >= %s")
            cohort_params.append(str(completed_since or ""))
        cohort_where = where
        for condition in cohort_conditions:
            cohort_where += (" AND " if cohort_where else " WHERE ") + condition
        with self.connect() as connection:
            counts = connection.execute(
                "SELECT job_status, COUNT(*) AS row_count, MIN(created_at) AS oldest, MAX(updated_at) AS latest "
                "FROM reasoning_engine_jobs" + where + " GROUP BY job_status",
                tuple(params),
            ).fetchall()
            cohort_counts = connection.execute(
                "SELECT job_status, COUNT(*) AS row_count FROM reasoning_engine_jobs"
                + cohort_where
                + " GROUP BY job_status",
                tuple(cohort_params),
            ).fetchall()
            completed_where = cohort_where + (" AND" if cohort_where else " WHERE") + " job_status = 'completed'"
            rows = connection.execute(
                # Request/source packets are not health metrics. Avoid loading
                # them, while preserving the exact result used by the gates.
                "SELECT job_id, completed_at, duration_ms, queue_wait_ms, result_json "
                "FROM reasoning_engine_jobs" + completed_where + " ORDER BY completed_at DESC LIMIT %s",
                (*cohort_params, max(1, min(2000, int(lookback or 200)))),
            ).fetchall()
            pending_where = where + (" AND" if where else " WHERE") + " job_status IN ('queued', 'retry', 'processing')"
            pending_lanes = connection.execute(
                "SELECT job_status, reasoning_lane, current_stage, "
                "COUNT(*) AS row_count, MIN(created_at) AS oldest, "
                "MIN(NULLIF(source_snapshot_at, '')) AS oldest_source_at, "
                "SUM(CASE WHEN source_snapshot_at = '' THEN 1 ELSE 0 END) AS missing_source_clock_count, "
                "MIN(stage_started_at) AS stage_started_at, MAX(stage_updated_at) AS stage_updated_at "
                "FROM reasoning_engine_jobs" + pending_where
                + " GROUP BY job_status, reasoning_lane, current_stage",
                tuple(params),
            ).fetchall()
            terminal_where = cohort_where + (
                " AND" if cohort_where else " WHERE"
            ) + " job_status IN ('failed', 'completed', 'excluded', 'superseded')"
            terminal_rows = connection.execute(
                # Successful rows settle earlier failures by scope; only
                # failed rows need their result for the diagnostic reason.
                "SELECT job_id, scope_key, job_status, updated_at, last_error, "
                "CASE WHEN job_status = 'failed' THEN result_json ELSE '{}' END AS result_json "
                "FROM reasoning_engine_jobs" + terminal_where
                + " ORDER BY updated_at DESC, job_id DESC LIMIT %s",
                (
                    *cohort_params,
                    max(1000, min(10000, int(lookback or 200) * 10)),
                ),
            ).fetchall()
        count_map = {str(row.get("job_status") or ""): int(row.get("row_count") or 0) for row in counts or []}
        cohort_count_map = {
            str(row.get("job_status") or ""): int(row.get("row_count") or 0)
            for row in cohort_counts or []
        }
        oldest = {str(row.get("job_status") or ""): str(row.get("oldest") or "") for row in counts or []}
        latest = {str(row.get("job_status") or ""): str(row.get("latest") or "") for row in counts or []}
        unique_runs = {}
        for row in rows or []:
            result = json_value(row.get("result_json"), {})
            run_id = str(
                result.get("request_id")
                or result.get("requestId")
                or row.get("job_id")
                or ""
            )
            unique_runs.setdefault(run_id, (row, result))
        run_rows = [item[0] for item in unique_runs.values()]
        results = [item[1] for item in unique_runs.values()]
        symbols = sorted({
            str(symbol or "").upper().strip()
            for result in results
            for symbol in result.get("symbols") or []
            if str(symbol or "").strip()
        })
        successful = [result for result in results if str(result.get("status") or "") in {"ok", "partial"}]
        trace_complete = [result for result in results if result.get("trace_complete") or result.get("traceComplete")]
        candidate_runs = [result for result in results if result.get("candidate_events") or result.get("candidateEvents")]
        decision_synthesis_runs = [
            result
            for result in results
            if result.get("decision_syntheses") or result.get("decisionSyntheses")
        ]
        shadow_delivery_authorized = [
            result for result in results
            if result.get("delivery_authorized") or result.get("deliveryAuthorized")
        ]
        pending_times = [
            _timestamp
            for status, _timestamp in oldest.items()
            if status in {"queued", "retry", "processing"} and _timestamp
        ]
        oldest_pending_age = 0
        if pending_times:
            try:
                pending_at = min(
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                    for value in pending_times
                )
                if pending_at.tzinfo is None:
                    pending_at = pending_at.replace(tzinfo=timezone.utc)
                oldest_pending_age = max(0, int((utc_now() - pending_at.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                oldest_pending_age = 0
        stage_values: Dict[str, list] = {}
        for result in results:
            stages = result.get("stage_durations_ms") or result.get("stageDurationsMs") or {}
            if not isinstance(stages, Mapping):
                continue
            for stage, value in stages.items():
                try:
                    stage_values.setdefault(str(stage or "unknown"), []).append(int(value or 0))
                except (TypeError, ValueError):
                    continue
        pending_by_lane = {}
        oldest_pending_by_lane = {}
        pending_source_times = []
        pending_source_clock_missing_count = 0
        processing_stages = {}
        now = utc_now()
        for row in pending_lanes or []:
            if row.get("oldest_source_at"):
                pending_source_times.append(str(row["oldest_source_at"]))
            pending_source_clock_missing_count += int(row.get("missing_source_clock_count") or 0)
            lane = str(row.get("reasoning_lane") or "unclassified")
            pending_by_lane[lane] = (
                int(pending_by_lane.get(lane) or 0)
                + int(row.get("row_count") or 0)
            )
            oldest_at = str(row.get("oldest") or "")
            age = 0
            try:
                parsed = datetime.fromisoformat(oldest_at.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                age = max(0, int((now - parsed.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                pass
            previous = dict(oldest_pending_by_lane.get(lane) or {})
            if not previous or oldest_at < str(previous.get("createdAt") or oldest_at):
                oldest_pending_by_lane[lane] = {"createdAt": oldest_at, "ageSeconds": age}
            if str(row.get("job_status") or "") == "processing":
                stage = str(row.get("current_stage") or "unknown")
                previous_stage = dict(processing_stages.get(stage) or {})
                processing_stages[stage] = {
                    "count": int(previous_stage.get("count") or 0) + int(row.get("row_count") or 0),
                    "startedAt": min(
                        value for value in [
                            str(previous_stage.get("startedAt") or ""),
                            str(row.get("stage_started_at") or ""),
                        ] if value
                    ) if previous_stage.get("startedAt") or row.get("stage_started_at") else "",
                    "updatedAt": str(row.get("stage_updated_at") or ""),
                }
        duration_values = [int(row.get("duration_ms") or 0) for row in run_rows]
        queue_wait_values = [int(row.get("queue_wait_ms") or 0) for row in run_rows]
        end_to_end_values = [
            int(row.get("duration_ms") or 0) + int(row.get("queue_wait_ms") or 0)
            for row in run_rows
        ]
        failure_health = self.failure_health(
            terminal_rows,
            total_failure_count=int(cohort_count_map.get("failed") or 0),
        )
        oldest_pending_source_at = min(pending_source_times, default="")
        oldest_pending_source_age = None
        if oldest_pending_source_at:
            try:
                source_at = datetime.fromisoformat(oldest_pending_source_at.replace("Z", "+00:00"))
                if source_at.tzinfo is None:
                    source_at = source_at.replace(tzinfo=timezone.utc)
                oldest_pending_source_age = max(0, int((now - source_at.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                pass
        return {
            "deploymentId": str(deployment_id or ""),
            "releaseFingerprint": str(release_fingerprint or ""),
            "validationCohortId": str(validation_cohort_id or ""),
            # One coalesced execution can own several durable source-event
            # rows. Keep those row counts for queue auditing, but never expose
            # them as the number of reasoning runs.
            "counts": count_map,
            "jobRowCounts": count_map,
            "cohortCounts": cohort_count_map,
            "oldest": oldest,
            "latest": latest,
            "sampleCount": len(results),
            "uniqueCompletedRunCount": len(results),
            "successfulRunCount": len(successful),
            "traceCompleteRunCount": len(trace_complete),
            "candidateEventRunCount": len(candidate_runs),
            "decisionSynthesisRunCount": len(decision_synthesis_runs),
            "shadowDeliveryAuthorizedRunCount": len(shadow_delivery_authorized),
            "distinctSymbolCount": len(symbols),
            "symbols": symbols[:200],
            "durationP95Ms": self.percentile(duration_values),
            "queueWaitP95Ms": self.percentile(queue_wait_values),
            "endToEndP95Ms": self.percentile(end_to_end_values),
            "stageDurationP95Ms": {
                stage: self.percentile(values)
                for stage, values in sorted(stage_values.items())
            },
            "failureCount": int(cohort_count_map.get("failed") or 0),
            **failure_health,
            "pendingCount": sum(int(count_map.get(status) or 0) for status in ["queued", "retry", "processing"]),
            "awaitingSourceCount": int(count_map.get("awaiting_source") or 0),
            "awaitingWorldProjectionCount": int(count_map.get("awaiting_world_projection") or 0),
            "excludedCount": int(count_map.get("excluded") or 0),
            "oldestPendingAgeSeconds": oldest_pending_age,
            # A coalesced mailbox retains its first queue timestamp. Expose
            # its current source clock separately without resetting queue debt.
            "oldestPendingSourceAt": oldest_pending_source_at,
            "oldestPendingSourceAgeSeconds": oldest_pending_source_age,
            "pendingSourceClockMissingCount": pending_source_clock_missing_count,
            "pendingByLane": pending_by_lane,
            "oldestPendingByLane": oldest_pending_by_lane,
            "processingStages": processing_stages,
            "latestCompletedAt": str(rows[0].get("completed_at") or "") if rows else "",
        }

    @staticmethod
    def failure_health(
        terminal_rows: Iterable[Mapping[str, object]],
        total_failure_count: int = 0,
        now: datetime = None,
    ) -> Dict[str, object]:
        """Separate immutable failure history from currently unresolved scopes."""

        rows = sorted(
            (dict(raw or {}) for raw in terminal_rows or []),
            key=lambda row: (
                str(row.get("updated_at") or ""),
                str(row.get("job_id") or ""),
            ),
            reverse=True,
        )
        latest_by_scope: Dict[str, Dict[str, object]] = {}
        recent_failure_count = 0
        cutoff = (now or utc_now()) - timedelta(hours=24)
        for row in rows:
            status = str(row.get("job_status") or "").strip().lower()
            updated_at = str(row.get("updated_at") or "").strip()
            if status == "failed":
                try:
                    parsed = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    if parsed.astimezone(timezone.utc) >= cutoff:
                        recent_failure_count += 1
                except ValueError:
                    pass
            scope_key = str(row.get("scope_key") or row.get("job_id") or "").strip()
            if scope_key and scope_key not in latest_by_scope:
                latest_by_scope[scope_key] = row
        unresolved = [
            row
            for row in latest_by_scope.values()
            if str(row.get("job_status") or "").strip().lower() == "failed"
        ]
        reason_counts: Dict[str, int] = {}
        failures = []
        for row in unresolved[:100]:
            result = json_value(row.get("result_json"), {})
            reason_code = str(
                result.get("reason_code")
                or result.get("reasonCode")
                or "unclassified"
            ).strip()
            reason_counts[reason_code] = int(reason_counts.get(reason_code) or 0) + 1
            failures.append({
                "jobId": str(row.get("job_id") or ""),
                "scopeKey": str(row.get("scope_key") or ""),
                "updatedAt": str(row.get("updated_at") or ""),
                "reasonCode": reason_code,
                "reason": str(
                    result.get("reason") or row.get("last_error") or ""
                )[:220],
            })
        latest_failure_at = max(
            (str(row.get("updated_at") or "") for row in unresolved),
            default="",
        )
        total = max(0, int(total_failure_count or 0))
        unresolved_count = len(unresolved)
        return {
            "failureCountTotal": total,
            "unresolvedFailureCount": unresolved_count,
            "resolvedFailureCount": max(0, total - unresolved_count),
            "recentFailureCount24h": recent_failure_count,
            "latestUnresolvedFailureAt": latest_failure_at,
            "unresolvedFailureReasonCounts": reason_counts,
            "unresolvedFailures": failures,
            "failureHealthWindowTerminalRowCount": len(rows),
        }

    @staticmethod
    def row_payload(row: Mapping[str, object]) -> Dict[str, object]:
        values = dict(row or {})
        request = json_value(values.get("request_json"), {})
        return {
            "jobId": str(values.get("job_id") or ""),
            "deploymentId": str(values.get("deployment_id") or ""),
            "sourceEventId": str(values.get("source_event_id") or ""),
            "sourceSnapshotId": str(values.get("source_snapshot_id") or ""),
            "sourceSnapshotAt": str(values.get("source_snapshot_at") or ""),
            "sourceBoundaries": json_value(values.get("source_boundary_json"), []),
            "sourcePayloadHash": str(values.get("source_payload_hash") or ""),
            "scopeKey": str(values.get("scope_key") or ""),
            "inputFingerprint": str(values.get("input_fingerprint") or ""),
            "request": dict(request.get("request") or {}),
            "sourceEvent": dict(request.get("sourceEvent") or {}),
            "result": json_value(values.get("result_json"), {}),
            "status": str(values.get("job_status") or ""),
            "attemptCount": int(values.get("attempts") or 0),
            "priority": int(values.get("priority") or 0),
            "queueWaitMs": int(values.get("queue_wait_ms") or 0),
            "durationMs": int(values.get("duration_ms") or 0),
            "releaseFingerprint": str(values.get("release_fingerprint") or ""),
            "validationCohortId": str(values.get("validation_cohort_id") or ""),
            "runtimeRevision": str(values.get("runtime_revision") or ""),
            "reasoningLane": str(values.get("reasoning_lane") or ""),
            "heartbeatAt": str(values.get("heartbeat_at") or ""),
            "claimedAt": str(values.get("claimed_at") or ""),
            "currentStage": str(values.get("current_stage") or ""),
            "stageStartedAt": str(values.get("stage_started_at") or ""),
            "stageUpdatedAt": str(values.get("stage_updated_at") or ""),
            "stageDetails": json_value(values.get("stage_details_json"), {}),
            "availableAt": str(values.get("available_at") or ""),
            "lastError": str(values.get("last_error") or ""),
            "createdAt": str(values.get("created_at") or ""),
            "updatedAt": str(values.get("updated_at") or ""),
            "completedAt": str(values.get("completed_at") or ""),
        }


class MySQLReasoningEngineComparisonStore(MySQLOperationalConnection):
    def record(
        self,
        baseline_deployment_id: str,
        candidate_deployment_id: str,
        source_event_id: str,
        comparison: Mapping[str, object],
    ) -> Dict[str, object]:
        values = dict(comparison or {})
        source_input = dict(values.get("sourceInput") or {})
        baseline_job_id = str(source_input.get("baselineJobId") or "").strip()
        candidate_job_id = str(source_input.get("candidateJobId") or "").strip()
        comparison_subject = (
            "jobs|" + baseline_job_id + "|" + candidate_job_id
            if baseline_job_id and candidate_job_id
            else "event|" + str(source_event_id or "")
        )
        comparison_identity = "|".join([
            str(baseline_deployment_id or ""),
            str(candidate_deployment_id or ""),
            str(values.get("candidateReleaseFingerprint") or ""),
            comparison_subject,
            str(source_input.get("contractVersion") or "legacy"),
        ])
        comparison_id = "reasoning-comparison:" + uuid.uuid5(
            uuid.NAMESPACE_URL,
            comparison_identity,
        ).hex
        stamp = iso_utc()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO reasoning_engine_comparisons (
                    comparison_id, baseline_deployment_id, candidate_deployment_id,
                    baseline_job_id, candidate_job_id, comparison_contract_version,
                    baseline_release_id, candidate_release_id,
                    candidate_release_fingerprint, validation_cohort_id,
                    candidate_runtime_revision, source_event_id,
                    comparison_status, fact_parity_pct,
                    rule_slot_coverage_pct, unexplained_decision_difference_count,
                    shadow_delivery_count, payload_json, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    baseline_job_id = VALUES(baseline_job_id),
                    candidate_job_id = VALUES(candidate_job_id),
                    comparison_contract_version = VALUES(comparison_contract_version),
                    baseline_release_id = VALUES(baseline_release_id),
                    candidate_release_id = VALUES(candidate_release_id),
                    validation_cohort_id = VALUES(validation_cohort_id),
                    candidate_runtime_revision = VALUES(candidate_runtime_revision),
                    comparison_status = VALUES(comparison_status),
                    fact_parity_pct = VALUES(fact_parity_pct),
                    rule_slot_coverage_pct = VALUES(rule_slot_coverage_pct),
                    unexplained_decision_difference_count = VALUES(unexplained_decision_difference_count),
                    shadow_delivery_count = VALUES(shadow_delivery_count),
                    payload_json = VALUES(payload_json),
                    updated_at = VALUES(updated_at)
                """,
                (
                    comparison_id,
                    str(baseline_deployment_id or "")[:191],
                    str(candidate_deployment_id or "")[:191],
                    baseline_job_id[:191],
                    candidate_job_id[:191],
                    str(source_input.get("contractVersion") or "legacy")[:96],
                    str(values.get("baselineReleaseId") or "")[:191],
                    str(values.get("candidateReleaseId") or "")[:191],
                    str(values.get("candidateReleaseFingerprint") or "")[:64],
                    str(values.get("validationCohortId") or "")[:96],
                    str(values.get("candidateRuntimeRevision") or "")[:64],
                    str(source_event_id or "")[:191],
                    str(values.get("status") or "unknown")[:32],
                    float(values.get("factParityPct") or 0.0),
                    float(values.get("ruleSlotCoveragePct") or 0.0),
                    int(values.get("unexplainedDecisionDifferenceCount") or 0),
                    int(values.get("shadowDeliveryCount") or 0),
                    canonical_json(values),
                    stamp,
                    stamp,
                ),
            )
            stored = connection.execute(
                "SELECT created_at, updated_at FROM reasoning_engine_comparisons "
                "WHERE comparison_id = %s",
                (comparison_id,),
            ).fetchone() or {}
        return {
            "comparisonId": comparison_id,
            "createdAt": str(stored.get("created_at") or stamp),
            "updatedAt": str(stored.get("updated_at") or stamp),
            **values,
        }

    def latest(
        self,
        candidate_deployment_id: str,
        limit: int = 100,
        candidate_release_fingerprint: str = "",
        validation_cohort_id: str = "",
    ) -> List[Dict[str, object]]:
        filters = ["candidate_deployment_id = %s"]
        params = [str(candidate_deployment_id or "")]
        if str(candidate_release_fingerprint or ""):
            filters.append("candidate_release_fingerprint = %s")
            params.append(str(candidate_release_fingerprint or ""))
        if str(validation_cohort_id or ""):
            filters.append("validation_cohort_id = %s")
            params.append(str(validation_cohort_id or ""))
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM reasoning_engine_comparisons
                WHERE """ + " AND ".join(filters) + """
                ORDER BY created_at DESC, comparison_id DESC LIMIT %s
                """,
                (*params, max(1, min(1000, int(limit or 100)))),
            ).fetchall()
        return [self.row_payload(row) for row in rows or []]

    def summary(
        self,
        candidate_deployment_id: str,
        limit: int = 200,
        candidate_release_fingerprint: str = "",
        validation_cohort_id: str = "",
    ) -> Dict[str, object]:
        rows = self.latest(
            candidate_deployment_id,
            limit=limit,
            candidate_release_fingerprint=candidate_release_fingerprint,
            validation_cohort_id=validation_cohort_id,
        )
        return reasoning_comparison_summary(
            rows,
            candidate_deployment_id=candidate_deployment_id,
            candidate_release_fingerprint=candidate_release_fingerprint,
            validation_cohort_id=validation_cohort_id,
        )

    @staticmethod
    def row_payload(row: Mapping[str, object]) -> Dict[str, object]:
        values = dict(row or {})
        payload = json_value(values.get("payload_json"), {})
        return {
            "comparisonId": str(values.get("comparison_id") or ""),
            "baselineDeploymentId": str(values.get("baseline_deployment_id") or ""),
            "candidateDeploymentId": str(values.get("candidate_deployment_id") or ""),
            "baselineJobId": str(values.get("baseline_job_id") or ""),
            "candidateJobId": str(values.get("candidate_job_id") or ""),
            "comparisonContractVersion": str(values.get("comparison_contract_version") or ""),
            "baselineReleaseId": str(values.get("baseline_release_id") or ""),
            "candidateReleaseId": str(values.get("candidate_release_id") or ""),
            "candidateReleaseFingerprint": str(values.get("candidate_release_fingerprint") or ""),
            "validationCohortId": str(values.get("validation_cohort_id") or ""),
            "candidateRuntimeRevision": str(values.get("candidate_runtime_revision") or ""),
            "sourceEventId": str(values.get("source_event_id") or ""),
            "status": str(values.get("comparison_status") or ""),
            "factParityPct": float(values.get("fact_parity_pct") or 0.0),
            "ruleSlotCoveragePct": float(values.get("rule_slot_coverage_pct") or 0.0),
            "unexplainedDecisionDifferenceCount": int(values.get("unexplained_decision_difference_count") or 0),
            "shadowDeliveryCount": int(values.get("shadow_delivery_count") or 0),
            "payload": payload,
            "createdAt": str(values.get("created_at") or ""),
            "updatedAt": str(values.get("updated_at") or ""),
        }
