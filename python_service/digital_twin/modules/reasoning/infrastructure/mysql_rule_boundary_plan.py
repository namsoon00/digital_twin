"""Read a cached monitoring plan from the current delivery release."""

import logging

from digital_twin.infrastructure.storage_values import json_value
from digital_twin.modules.market_data.contracts import payload_fingerprint
from digital_twin.modules.reasoning.application.projection_input.model_evidence import governed_statistical_rules_for_catalog
from digital_twin.modules.reasoning.domain.rule_boundary_monitoring import rule_boundary_plan


logger = logging.getLogger(__name__)


class MySQLRuleBoundaryPlan:
    def __init__(self):
        self._cached = (None, None)
        self._warmup_needed = True

    def warmup(self, connect):
        if self._warmup_needed:
            with connect() as connection:
                self.current(connection)
            self._warmup_needed = False

    def current(self, connection):
        # This read uses the snapshot transaction's control view. Cache only
        # the immutable release-derived predicates, never the live pointer.
        row = connection.execute(
            "SELECT deployment.deployment_id, artifact.artifact_fingerprint "
            "FROM reasoning_engine_control control "
            "JOIN reasoning_engine_deployments deployment ON deployment.deployment_id = control.delivery_deployment_id "
            "JOIN reasoning_engine_release_artifacts artifact ON artifact.deployment_id = deployment.deployment_id "
            "WHERE control.control_id = 'global' AND control.active_deployment_id = control.delivery_deployment_id "
            "AND deployment.engine_version = 'v2' AND deployment.deployment_status = 'active'"
        ).fetchone()
        if not row or not row.get("artifact_fingerprint"):
            return None
        identity = (row["deployment_id"], row["artifact_fingerprint"])
        cached_identity, plan = self._cached
        if cached_identity != identity:
            plan = self._load(connection, *identity)
            self._cached = (identity, plan)
        return plan

    @staticmethod
    def _load(connection, deployment_id, fingerprint):
        row = connection.execute(
            "SELECT artifact.artifact_json, deployment.release_bundle_json "
            "FROM reasoning_engine_release_artifacts artifact "
            "JOIN reasoning_engine_deployments deployment ON deployment.deployment_id = artifact.deployment_id "
            "WHERE artifact.deployment_id = %s AND artifact.artifact_fingerprint = %s",
            (deployment_id, fingerprint),
        ).fetchone() or {}
        artifact = json_value(row.get("artifact_json"), {})
        bundle = json_value(row.get("release_bundle_json"), {})
        try:
            if (not isinstance(bundle, dict) or not bundle or not isinstance(artifact, dict)
                    or not artifact.get("rules") or artifact.get("releaseBundle") != bundle
                    or payload_fingerprint(artifact) != fingerprint):
                logger.warning("Rule boundary monitoring could not verify delivery release %s", deployment_id)
                return None
            rows = artifact["rules"]
            model_rules = governed_statistical_rules_for_catalog({"rules": rows}, bundle.get("feature_set_version"))
            plan = rule_boundary_plan(rows, model_rules, deployment_id)
        except (KeyError, TypeError, ValueError):
            logger.exception("Rule boundary monitoring could not load delivery release %s", deployment_id)
            return None
        logger.info("Rule boundary monitoring ready for %s: %s of %s rules have directly comparable predicates",
                    deployment_id, len({boundary.rule_id for boundary in plan.boundaries}), len(plan.enabled_rule_ids))
        return plan
