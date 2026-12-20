import json
import os
import re
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Mapping, Sequence

from digital_twin.modules.market_data.domain.external_data_contracts import (
    SOURCE_SCHEMA_LEGACY_VERSION,
    canonical_payload_hash,
    normalized_availability,
    source_revision_id,
)
from digital_twin.modules.market_data.domain.external_dataset_catalog import external_dataset_semantics


IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_]+$")


@dataclass(frozen=True)
class MySQLIndexDefinition:
    table: str
    name: str
    columns_sql: str
    unique: bool = False

    def alter_sql(self) -> str:
        return (
            "ALTER TABLE "
            + quote_identifier(self.table)
            + (" ADD UNIQUE INDEX " if self.unique else " ADD INDEX ")
            + quote_identifier(self.name)
            + " ("
            + self.columns_sql
            + ")"
        )


@dataclass(frozen=True)
class MySQLUniqueIndexRetirementDefinition:
    table: str
    name: str

    def alter_sql(self) -> str:
        return "ALTER TABLE " + quote_identifier(self.table) + " DROP INDEX " + quote_identifier(self.name)


@dataclass(frozen=True)
class MySQLColumnDefinition:
    table: str
    name: str
    definition_sql: str

    def alter_sql(self) -> str:
        return (
            "ALTER TABLE "
            + quote_identifier(self.table)
            + " ADD COLUMN "
            + quote_identifier(self.name)
            + " "
            + self.definition_sql
        )


@dataclass(frozen=True)
class MySQLColumnCompatibilityDefinition:
    table: str
    name: str
    definition_sql: str

    def alter_sql(self) -> str:
        return (
            "ALTER TABLE "
            + quote_identifier(self.table)
            + " MODIFY COLUMN "
            + quote_identifier(self.name)
            + " "
            + self.definition_sql
        )


@dataclass(frozen=True)
class MySQLColumnWidthDefinition:
    """A character column whose legacy schema may be too narrow."""

    table: str
    name: str
    minimum_character_length: int
    definition_sql: str

    def alter_sql(self) -> str:
        return (
            "ALTER TABLE "
            + quote_identifier(self.table)
            + " MODIFY COLUMN "
            + quote_identifier(self.name)
            + " "
            + self.definition_sql
        )


@dataclass(frozen=True)
class MySQLColumnRetirementDefinition:
    """A no-longer-used column that can be removed after its replacement ships."""

    table: str
    name: str

    def alter_sql(self) -> str:
        return "ALTER TABLE " + quote_identifier(self.table) + " DROP COLUMN " + quote_identifier(self.name)


@dataclass(frozen=True)
class MySQLKeyPartitionDefinition:
    table: str
    columns: Sequence[str]
    partitions: int

    def alter_sql(self) -> str:
        columns_sql = ", ".join(quote_identifier(column) for column in self.columns)
        return (
            "ALTER TABLE "
            + quote_identifier(self.table)
            + " PARTITION BY KEY("
            + columns_sql
            + ") PARTITIONS "
            + str(max(1, int(self.partitions or 1)))
        )


MYSQL_OPERATIONAL_INDEXES: Dict[str, Sequence[MySQLIndexDefinition]] = {
    "reasoning_engine_job_sources": (
        MySQLIndexDefinition("reasoning_engine_job_sources", "idx_reasoning_job_source_coverage",
                             "`deployment_id`, `created_at`, `source_event_id`, `account_id`, `symbol`"),
    ),
    "investment_alert_coverage": (
        MySQLIndexDefinition("investment_alert_coverage", "idx_alert_coverage_pending",
                             "`deployment_id`, `terminal`, `updated_at`, `coverage_id`"),
        MySQLIndexDefinition("investment_alert_coverage", "idx_alert_coverage_event_time",
                             "`deployment_id`, `event_at`, `coverage_id`"),
    ),
    "investment_decision_outcomes": (
        MySQLIndexDefinition("investment_decision_outcomes", "idx_outcome_recovery_candidate", "`recovery_candidate`, `outcome_id`"),
        MySQLIndexDefinition("investment_decision_outcomes", "idx_outcome_calibration_selection", "`account_id`, `symbol`, `observed_at`, `episode_id`"),
    ),
    "investment_hypothesis_observation_outcomes": (
        MySQLIndexDefinition("investment_hypothesis_observation_outcomes", "idx_outcome_recovery_candidate", "`recovery_candidate`, `outcome_id`"),
    ),
    "investment_decision_outcome_targets": (
        MySQLIndexDefinition("investment_decision_outcome_targets", "idx_outcome_target_recovery", "`outcome_id`, `account_id`, `status`"),
        MySQLIndexDefinition("investment_decision_outcome_targets", "idx_outcome_target_coverage", "`account_id`, `status`, `observed_at`, `episode_id`"),
    ),
    "investment_hypothesis_observation_targets": (
        MySQLIndexDefinition("investment_hypothesis_observation_targets", "idx_outcome_target_recovery", "`outcome_id`, `account_id`, `status`"),
        MySQLIndexDefinition("investment_hypothesis_observation_targets", "idx_outcome_target_coverage", "`account_id`, `status`, `observed_at`, `observation_episode_id`"),
    ),
    "external_collection_runs": (
        MySQLIndexDefinition("external_collection_runs", "idx_external_collection_retention", "`completed_at`"),
    ),
    "external_fact_revision": (
        MySQLIndexDefinition("external_fact_revision", "idx_external_revision_retention", "`created_at`"),
        MySQLIndexDefinition(
            "external_fact_revision",
            "idx_external_fact_revision_history",
            "`subject_key`, `dataset_id`, `fetched_at`",
        ),
        MySQLIndexDefinition(
            "external_fact_revision",
            "idx_external_fact_source_revision",
            "`dataset_id`, `subject_key`, `source_revision`",
        ),
    ),
    "account_watchlist_symbols": (
        MySQLIndexDefinition(
            "account_watchlist_symbols",
            "idx_account_watchlist_symbols_reverse",
            "`symbol`, `account_id`",
        ),
    ),
    "portfolio_decision_action_observations": (
        MySQLIndexDefinition(
            "portfolio_decision_action_observations",
            "idx_decision_action_prior_subject",
            "`prior_decision_episode_id`, `account_id`, `symbol`, `observed_at`",
        ),
    ),
    "investment_decision_episodes": (
        MySQLIndexDefinition(
            "investment_decision_episodes",
            "idx_decision_episodes_account_decided",
            "`account_id`, `decided_at`, `episode_id`",
        ),
    ),
    "reasoning_engine_comparisons": (
        MySQLIndexDefinition(
            "reasoning_engine_comparisons",
            "idx_reasoning_comparison_retention",
            "`created_at`, `comparison_id`",
        ),
        MySQLIndexDefinition(
            "reasoning_engine_comparisons",
            "idx_reasoning_comparison_release_time",
            "`candidate_deployment_id`, `candidate_release_fingerprint`, `created_at`",
        ),
        MySQLIndexDefinition(
            "reasoning_engine_comparisons",
            "idx_reasoning_comparison_job_pair",
            "`candidate_job_id`, `baseline_job_id`, `comparison_contract_version`",
        ),
    ),
    "reasoning_engine_shadow_jobs": (
        MySQLIndexDefinition(
            "reasoning_engine_shadow_jobs",
            "idx_reasoning_shadow_release_ready",
            "`candidate_deployment_id`, `candidate_release_id`, `candidate_runtime_revision`, `job_status`, `created_at`",
        ),
    ),
    "reasoning_engine_jobs": (
        MySQLIndexDefinition(
            "reasoning_engine_jobs",
            "idx_reasoning_engine_job_release",
            "`deployment_id`, `release_fingerprint`, `job_status`, `completed_at`",
        ),
        MySQLIndexDefinition(
            "reasoning_engine_jobs",
            "idx_reasoning_engine_job_source_snapshot",
            "`source_snapshot_id`, `job_status`, `created_at`",
        ),
        MySQLIndexDefinition(
            "reasoning_engine_jobs",
            "idx_reasoning_engine_job_local_lease",
            "`job_status`, `lease_owner`, `updated_at`, `job_id`",
        ),
        MySQLIndexDefinition(
            "reasoning_engine_jobs",
            "idx_reasoning_engine_job_expired_lease",
            "`job_status`, `lease_expires_at`, `job_id`",
        ),
    ),
    "statistical_model_signal_snapshots": (
        MySQLIndexDefinition(
            "statistical_model_signal_snapshots",
            "idx_model_signal_retention",
            "`created_at`, `snapshot_id`",
        ),
    ),
    "investment_hypothesis_observation_episodes": (
        MySQLIndexDefinition(
            "investment_hypothesis_observation_episodes",
            "idx_hypothesis_observation_candidate",
            "`candidate_set_id`",
        ),
    ),
    "investment_subject_decision_cases": (
        MySQLIndexDefinition(
            "investment_subject_decision_cases",
            "idx_subject_decision_account_latest",
            "`account_id`, `updated_at` DESC, `subject_case_id` DESC",
        ),
        MySQLIndexDefinition(
            "investment_subject_decision_cases",
            "idx_subject_decision_stage_updated",
            "`stage`, `updated_at`, `subject_case_id`",
        ),
        MySQLIndexDefinition(
            "investment_subject_decision_cases",
            "idx_subject_decision_deployment_latest",
            "`deployment_id`, `updated_at` DESC, `subject_case_id` DESC, `created_at`",
        ),
        MySQLIndexDefinition(
            "investment_subject_decision_cases",
            "idx_subject_decision_retention",
            "`completed_at`, `subject_case_id`",
        ),
    ),
    "investment_reasoning_cases": (
        MySQLIndexDefinition(
            "investment_reasoning_cases",
            "idx_reasoning_case_retention_completed",
            "`stage`, `completed_at`, `case_id`",
        ),
        MySQLIndexDefinition(
            "investment_reasoning_cases",
            "idx_reasoning_case_retention_updated",
            "`stage`, `updated_at`, `case_id`",
        ),
    ),
    "temporal_feature_snapshots": (
        MySQLIndexDefinition(
            "temporal_feature_snapshots",
            "idx_temporal_feature_created",
            "`created_at`, `snapshot_id`",
        ),
    ),
    "time_series_projection_outbox": (
        MySQLIndexDefinition(
            "time_series_projection_outbox",
            "idx_time_series_projection_completed",
            "`job_status`, `updated_at`, `job_id`",
        ),
    ),
    "service_accounts": (
        MySQLIndexDefinition("service_accounts", "idx_service_accounts_enabled_created", "`enabled`, `created_at`, `id`"),
    ),
    "domain_events": (
        MySQLIndexDefinition("domain_events", "idx_domain_events_time", "`occurred_at`, `event_id`"),
        MySQLIndexDefinition(
            "domain_events",
            "idx_domain_events_name_time_event",
            "`name`, `occurred_at`, `event_id`",
        ),
        MySQLIndexDefinition(
            "domain_events",
            "idx_domain_events_name_aggregate_time",
            "`name`, `aggregate_id`, `occurred_at`, `event_id`",
        ),
    ),
    "ontology_reasoning_mailbox_events": (
        MySQLIndexDefinition(
            "ontology_reasoning_mailbox_events",
            "idx_reasoning_mailbox_events_state_occurred",
            "`state`, `occurred_at`, `event_id`",
        ),
        MySQLIndexDefinition(
            "ontology_reasoning_mailbox_events",
            "idx_reasoning_mailbox_events_source_snapshot",
            "`source_snapshot_id`, `state`, `event_id`",
        ),
    ),
    "ontology_reasoning_mailbox": (
        MySQLIndexDefinition(
            "ontology_reasoning_mailbox",
            "idx_reasoning_mailbox_lane_pending",
            "`reasoning_lane`, `priority_hint`, `occurred_at`, `mailbox_key`",
        ),
    ),
    "monitor_snapshot_history": (
        MySQLIndexDefinition(
            "monitor_snapshot_history",
            "idx_monitor_snapshot_history_generated",
            "`generated_at`, `account_id`",
        ),
        MySQLIndexDefinition(
            "monitor_snapshot_history",
            "idx_monitor_snapshot_history_account_generated",
            "`account_id`, `generated_at`",
        ),
    ),
    "monitor_sent": (
        MySQLIndexDefinition("monitor_sent", "idx_monitor_sent_sent_at", "`sent_at`, `sent_key_hash`"),
    ),
    "notification_jobs": (
        MySQLIndexDefinition("notification_jobs", "idx_notification_jobs_created", "`created_at`, `job_id`"),
        MySQLIndexDefinition("notification_jobs", "idx_notification_jobs_coverage_subject",
                             "`coverage_subject_case_id`, `message_type`, `created_at`, `job_id`"),
        MySQLIndexDefinition(
            "notification_jobs",
            "idx_notification_jobs_symbol_account_updated",
            "`symbol`, `account_id`, `updated_at`, `job_id`",
        ),
        MySQLIndexDefinition(
            "notification_jobs",
            "idx_notification_jobs_type_status_created",
            "`message_type`, `status`, `created_at`, `job_id`",
        ),
        MySQLIndexDefinition(
            "notification_jobs",
            "idx_notification_jobs_status_attempts_created",
            "`status`, `attempts`, `created_at`, `job_id`",
        ),
        MySQLIndexDefinition(
            "notification_jobs",
            "idx_notification_jobs_status_processing_age",
            "`status`, `processing_started_at`, `updated_at`, `created_at`, `job_id`",
        ),
        MySQLIndexDefinition("notification_jobs", "idx_notification_jobs_source_event", "`source_event_id`, `job_id`"),
        MySQLIndexDefinition(
            "notification_jobs",
            "idx_notification_jobs_account_status_updated",
            "`account_id`, `status`, `updated_at`, `job_id`",
        ),
        MySQLIndexDefinition(
            "notification_jobs",
            "idx_notification_jobs_decision_link",
            "`account_id`, `symbol`, `decision_episode_id`, `updated_at`, `job_id`",
        ),
    ),
    "notification_delivery_attempts": (
        MySQLIndexDefinition(
            "notification_delivery_attempts",
            "idx_notification_delivery_relation_scope",
            "`receipt_account_id`, `receipt_relation_symbol`, `receipt_relation_world`, `status`, `completed_at`, `attempt_id`",
        ),
        MySQLIndexDefinition(
            "notification_delivery_attempts",
            "idx_notification_delivery_subject_scope",
            "`receipt_message_type`, `receipt_account_id`, `receipt_subject_symbol`, `status`, `completed_at`, `attempt_id`",
        ),
        MySQLIndexDefinition(
            "notification_delivery_attempts",
            "idx_notification_delivery_ai_scope",
            "`receipt_message_type`, `receipt_account_id`, `status`, `completed_at`, `attempt_id`, `receipt_ai_symbol`",
        ),
        MySQLIndexDefinition(
            "notification_delivery_attempts",
            "idx_notification_delivery_completed",
            "`status`, `completed_at`, `attempt_id`",
        ),
    ),
    "notification_inbox_receipts": (
        MySQLIndexDefinition(
            "notification_inbox_receipts",
            "idx_notification_inbox_recipient_important",
            "`recipient_id`, `important`, `updated_at`, `job_id`",
        ),
    ),
    "ai_inference_subject_heads": (
        MySQLIndexDefinition(
            "ai_inference_subject_heads",
            "idx_ai_inference_subject_heads_updated",
            "`updated_at`, `subject_key`",
        ),
    ),
    "hypothesis_development_cases": (
        MySQLIndexDefinition("hypothesis_development_cases", "idx_hypothesis_development_ready",
                             "`status`, `next_check_at`, `case_id`"),
    ),
    "ai_inference_requests": (
        MySQLIndexDefinition(
            "ai_inference_requests",
            "idx_ai_inference_requests_ready",
            "`status`, `available_at`, `priority`, `created_at`, `request_id`",
        ),
        MySQLIndexDefinition(
            "ai_inference_requests",
            "idx_ai_inference_requests_subject",
            "`subject_key`, `status`, `updated_at`, `request_id`",
        ),
        MySQLIndexDefinition(
            "ai_inference_requests",
            "idx_ai_inference_requests_lease",
            "`status`, `lease_expires_at`, `request_id`",
        ),
        MySQLIndexDefinition(
            "ai_inference_requests",
            "idx_ai_inference_requests_completed",
            "`status`, `completed_at`, `request_id`",
        ),
        MySQLIndexDefinition(
            "ai_inference_requests",
            "idx_ai_inference_requests_origin",
            "`origin_kind`, `origin_id`, `created_at`",
        ),
    ),
    "investment_ai_insight_episodes": (
        MySQLIndexDefinition(
            "investment_ai_insight_episodes",
            "uq_ai_insight_episode_subject",
            "`subject_case_id`",
            unique=True,
        ),
    ),
    "ai_inference_results": (
        MySQLIndexDefinition(
            "ai_inference_results",
            "idx_ai_inference_results_notification",
            "`notification_job_id`, `created_at`",
        ),
        MySQLIndexDefinition(
            "ai_inference_results",
            "idx_ai_inference_results_created",
            "`created_at`, `result_id`",
        ),
    ),
    "mysql_retention_runs": (
        MySQLIndexDefinition(
            "mysql_retention_runs",
            "idx_mysql_retention_runs_created",
            "`created_at`, `run_id`",
        ),
    ),
    "model_review_jobs": (
        MySQLIndexDefinition("model_review_jobs", "idx_model_review_jobs_created", "`created_at`, `job_id`"),
        MySQLIndexDefinition(
            "model_review_jobs",
            "idx_model_review_jobs_status_attempts_created",
            "`status`, `attempts`, `created_at`, `job_id`",
        ),
    ),
    "market_time_series_observations": (
        MySQLIndexDefinition(
            "market_time_series_observations",
            "idx_market_time_series_snapshot_cutoff",
            "`account_id`, `symbol`, `granularity`, `observed_at`, `bucket_at`",
        ),
        MySQLIndexDefinition(
            "market_time_series_observations",
            "idx_market_time_series_projection_source",
            "`account_id`, `symbol`, `observed_at`, `granularity`, `bucket_at`",
        ),
    ),
    "symbol_universe": (
        MySQLIndexDefinition("symbol_universe", "idx_symbol_universe_active_market_seen", "`active`, `market`, `last_seen_at`"),
        MySQLIndexDefinition("symbol_universe", "idx_symbol_universe_active_symbol_market", "`active`, `symbol`, `market`"),
        MySQLIndexDefinition("symbol_universe", "idx_symbol_universe_active_name_market", "`active`, `name`, `market`"),
    ),
    "investment_research_runs": (
        MySQLIndexDefinition(
            "investment_research_runs", "idx_research_runs_retention", "`updated_at`, `run_id`",
        ),
    ),
    "research_evidence": (
        MySQLIndexDefinition(
            "research_evidence",
            "idx_research_evidence_latest",
            "`last_seen_at`, `published_at`, `evidence_id`",
        ),
        MySQLIndexDefinition(
            "research_evidence",
            "idx_research_evidence_symbol_kind_latest",
            "`symbol`, `kind`, `last_seen_at`, `published_at`, `evidence_id`",
        ),
        MySQLIndexDefinition("research_evidence", "idx_research_evidence_source_latest", "`source`, `last_seen_at`"),
        MySQLIndexDefinition("research_evidence", "idx_research_evidence_polarity_latest", "`polarity`, `last_seen_at`"),
        MySQLIndexDefinition(
            "research_evidence",
            "idx_research_evidence_lifecycle_kind_time",
            "`lifecycle_state`, `kind`, `published_at`, `evidence_id`",
        ),
        MySQLIndexDefinition(
            "research_evidence",
            "idx_research_evidence_lifecycle_kind_seen",
            "`lifecycle_state`, `kind`, `last_seen_at`, `evidence_id`",
        ),
        MySQLIndexDefinition(
            "research_evidence",
            "idx_research_evidence_lifecycle_kind_latest",
            "`lifecycle_state`, `kind`, `last_seen_at`, `published_at`, `evidence_id`",
        ),
        MySQLIndexDefinition(
            "research_evidence",
            "idx_research_evidence_lifecycle_latest",
            "`lifecycle_state`, `last_seen_at`, `published_at`, `evidence_id`",
        ),
    ),
    "news_article_enrichment_revisions": (
        MySQLIndexDefinition(
            "news_article_enrichment_revisions",
            "idx_news_enrichment_subject",
            "`evidence_id`, `source_revision`, `analyzer_release`, `updated_at`",
        ),
    ),
    "ontology_ai_opinion_samples": (
        MySQLIndexDefinition("ontology_ai_opinion_samples", "idx_ontology_quality_created", "`created_at`, `sample_id`"),
    ),
    "ontology_projection_runs": (
        MySQLIndexDefinition(
            "ontology_projection_runs",
            "idx_ontology_projection_runs_account_updated",
            "`account_id`, `updated_at`, `run_id`",
        ),
        MySQLIndexDefinition(
            "ontology_projection_runs",
            "idx_ontology_projection_runs_world_updated",
            "`world_id`, `updated_at`, `run_id`",
        ),
        MySQLIndexDefinition(
            "ontology_projection_runs",
            "idx_ontology_projection_runs_namespace",
            "`execution_namespace_id`, `world_id`, `updated_at`, `run_id`",
        ),
        MySQLIndexDefinition(
            "ontology_projection_runs",
            "idx_ontology_projection_runs_status_updated",
            "`status`, `updated_at`, `run_id`",
        ),
        MySQLIndexDefinition("ontology_projection_runs", "idx_ontology_projection_runs_abox", "`abox_snapshot_id`"),
        MySQLIndexDefinition(
            "ontology_projection_runs",
            "idx_ontology_projection_runs_material",
            "`account_id`, `material_fingerprint`",
        ),
    ),
    "ontology_current_state_heads": (
        MySQLIndexDefinition(
            "ontology_current_state_heads",
            "idx_ontology_current_state_heads_status",
            "`status`, `updated_at`, `world_id`",
        ),
    ),
    "ontology_current_state_transitions": (
        MySQLIndexDefinition(
            "ontology_current_state_transitions",
            "idx_current_state_transitions_recovery",
            "`world_id`, `status`, `updated_at`, `run_id`",
        ),
        MySQLIndexDefinition(
            "ontology_current_state_transitions",
            "idx_current_state_transitions_namespace",
            "`execution_namespace_id`, `status`, `updated_at`, `run_id`",
        ),
    ),
    "ontology_current_fact_heads": (
        MySQLIndexDefinition(
            "ontology_current_fact_heads",
            "idx_ontology_current_fact_slot",
            "`world_id`, `physical_generation_id`, `owner_kind`",
        ),
    ),
    "ontology_reasoning_run_stages": (
        MySQLIndexDefinition(
            "ontology_reasoning_run_stages",
            "idx_reasoning_run_stages_generation",
            "`inference_generation_id`, `account_id`, `updated_at`",
        ),
        MySQLIndexDefinition(
            "ontology_reasoning_run_stages",
            "idx_reasoning_run_stages_updated",
            "`updated_at`, `run_id`, `stage_key`",
        ),
    ),
    "ontology_reasoning_rule_runs": (
        MySQLIndexDefinition(
            "ontology_reasoning_rule_runs",
            "idx_reasoning_rule_runs_generation",
            "`inference_generation_id`, `account_id`, `updated_at`",
        ),
        MySQLIndexDefinition(
            "ontology_reasoning_rule_runs",
            "idx_reasoning_rule_runs_updated",
            "`updated_at`, `run_id`, `rule_run_key`",
        ),
    ),
    "ontology_reasoning_rule_result_slots": (
        MySQLIndexDefinition(
            "ontology_reasoning_rule_result_slots",
            "idx_reasoning_rule_slots_catalog",
            "`execution_namespace_id`, `world_id`, `account_id`, `rulebox_rules_hash`, `tbox_fingerprint`, `symbol`",
        ),
        MySQLIndexDefinition(
            "ontology_reasoning_rule_result_slots",
            "idx_reasoning_rule_slots_generation",
            "`inference_generation_id`, `account_id`, `updated_at`",
        ),
        MySQLIndexDefinition(
            "ontology_reasoning_rule_result_slots",
            "idx_reasoning_rule_slots_rule",
            "`rule_id`, `matched`, `updated_at`",
        ),
    ),
    "ontology_world_projection_outbox": (
        MySQLIndexDefinition(
            "ontology_world_projection_outbox",
            "idx_world_projection_outbox_completed",
            "`status`, `completed_at`, `job_id`",
        ),
        MySQLIndexDefinition(
            "ontology_world_projection_outbox",
            "idx_world_projection_outbox_world_kind_updated",
            "`world_id`, `projection_kind`, `updated_at`, `job_id`",
        ),
        MySQLIndexDefinition(
            "ontology_world_projection_outbox",
            "idx_world_projection_outbox_status_world_kind_updated",
            "`status`, `world_id`, `projection_kind`, `updated_at`, `job_id`",
        ),
        MySQLIndexDefinition(
            "ontology_world_projection_outbox",
            "idx_world_projection_outbox_status_world_kind_completed",
            "`status`, `world_id`, `projection_kind`, `completed_at`, `job_id`",
        ),
    ),
    "ontology_inference_detail_outbox": (
        MySQLIndexDefinition(
            "ontology_inference_detail_outbox",
            "idx_inference_detail_outbox_completed",
            "`status`, `completed_at`, `job_id`",
        ),
    ),
    "investment_strategy_proposals": (
        MySQLIndexDefinition(
            "investment_strategy_proposals",
            "idx_investment_strategy_proposals_status",
            "`status`, `updated_at`, `proposal_id`",
        ),
        MySQLIndexDefinition(
            "investment_strategy_proposals",
            "idx_investment_strategy_proposals_experiment",
            "`source_experiment_id`",
        ),
        MySQLIndexDefinition(
            "investment_strategy_proposals",
            "idx_investment_strategy_proposals_trigger",
            "`source_trigger`, `updated_at`",
        ),
        MySQLIndexDefinition(
            "investment_strategy_proposals",
            "idx_investment_strategy_proposals_updated",
            "`updated_at`, `proposal_id`",
        ),
    ),
    "investment_hypothesis_lifecycle_states": (
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_states",
            "idx_hypothesis_lifecycle_account_symbol",
            "`account_id`, `symbol`, `updated_at`",
        ),
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_states",
            "idx_hypothesis_lifecycle_market_symbol",
            "`market_id`, `symbol`, `updated_at`",
        ),
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_states",
            "idx_hypothesis_lifecycle_state_updated",
            "`state`, `updated_at`",
        ),
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_states",
            "idx_hypothesis_lifecycle_generation",
            "`inference_generation_id`",
        ),
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_states",
            "idx_hypothesis_lifecycle_live_subject",
            "`symbol`, `scope`, `account_id`, `lifecycle_key`",
        ),
    ),
    "investment_hypothesis_lifecycle_events": (
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_events",
            "idx_hypothesis_lifecycle_events_occurred",
            "`occurred_at`, `transition_id`",
        ),
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_events",
            "idx_hypothesis_lifecycle_events_key_time",
            "`lifecycle_key`, `occurred_at`",
        ),
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_events",
            "idx_hypothesis_lifecycle_events_account_symbol",
            "`account_id`, `symbol`, `occurred_at`",
        ),
        MySQLIndexDefinition(
            "investment_hypothesis_lifecycle_events",
            "idx_hypothesis_lifecycle_events_state_time",
            "`current_state`, `occurred_at`",
        ),
    ),
}

MYSQL_OPERATIONAL_UNIQUE_INDEX_RETIREMENTS: Sequence[MySQLUniqueIndexRetirementDefinition] = (
    MySQLUniqueIndexRetirementDefinition(
        "news_article_enrichment_revisions",
        "idx_news_enrichment_subject",
    ),
    MySQLUniqueIndexRetirementDefinition(
        "external_fact_revision",
        "uq_external_fact_source_revision",
    ),
)


# This is an exact physical projection of the existing recovery predicate.
# Generated values follow legacy rows and every payload update atomically;
# there is no stale cache, history rewrite or additional qualification policy.
OUTCOME_RECOVERY_CANDIDATE_COLUMN = (
    "TINYINT GENERATED ALWAYS AS (IF("
    "COALESCE(JSON_UNQUOTE(JSON_EXTRACT(payload_json, '$.payload.evaluationRecovery.automaticRetryStopped')), 'false') <> 'true' "
    "AND JSON_UNQUOTE(JSON_EXTRACT(payload_json, '$.payload.calibrationEligibility')) "
    "IN ('excluded-contract-data-gap', 'excluded-criterion-data-gap'), 1, 0)) VIRTUAL"
)


# Mirror JSON_TABLE's scalar-to-text and JSON-null behavior before the legacy
# scoped-job fallback. Original metadata is still rechecked by the reader.
RECEIPT_SUBJECT_COLUMN = "VARCHAR(191) GENERATED ALWAYS AS (IF(JSON_VALID(metadata_json),COALESCE(" + ",".join(
    "CASE WHEN JSON_TYPE(JSON_EXTRACT(metadata_json,'$." + path + "')) IN ('STRING','INTEGER','DOUBLE','BOOLEAN','DECIMAL') "
    "THEN LEFT(JSON_UNQUOTE(JSON_EXTRACT(metadata_json,'$." + path + "')),191) END"
    for path in ("notificationSubject.symbol", "notificationConversation.symbol", "aiControlObservation.symbol")
) + "),NULL)) VIRTUAL"


MYSQL_OPERATIONAL_COLUMNS: Dict[str, Sequence[MySQLColumnDefinition]] = {
    "investment_alert_coverage": (
        MySQLColumnDefinition("investment_alert_coverage", "source_representation_key",
                             "VARCHAR(232) NOT NULL DEFAULT ''"),
    ),
    # Virtual projections index immutable receipt identity without depending on
    # retained job payloads. LEFT keeps unrelated oversized metadata writable;
    # readers also check the full original identity before accepting a receipt.
    "notification_delivery_attempts": tuple(
        MySQLColumnDefinition(
            "notification_delivery_attempts", name,
            "VARCHAR(" + str(width) + ") GENERATED ALWAYS AS (LEFT(IF(JSON_VALID(metadata_json),"
            "JSON_UNQUOTE(JSON_EXTRACT(metadata_json,'$." + path + "')),NULL)," + str(width) + ")) VIRTUAL",
        ) for name, path, width in (
            ("receipt_message_type", "messageType", 64),
            ("receipt_account_id", "accountId", 191),
            ("receipt_ai_symbol", "aiControlObservation.symbol", 64),
            ("receipt_relation_symbol", "relationChangeSnapshot.symbol", 64),
            ("receipt_relation_world", "relationChangeSnapshot.worldId", 128),
        )
    ) + (MySQLColumnDefinition("notification_delivery_attempts", "receipt_subject_symbol", RECEIPT_SUBJECT_COLUMN),),
    "investment_decision_outcomes": (
        MySQLColumnDefinition("investment_decision_outcomes", "recovery_candidate", OUTCOME_RECOVERY_CANDIDATE_COLUMN),
    ),
    "investment_hypothesis_observation_outcomes": (
        MySQLColumnDefinition("investment_hypothesis_observation_outcomes", "recovery_candidate", OUTCOME_RECOVERY_CANDIDATE_COLUMN),
    ),
    "external_fact_current": (
        MySQLColumnDefinition("external_fact_current", "revision_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition(
            "external_fact_current",
            "source_schema_version",
            "VARCHAR(96) NOT NULL DEFAULT 'external-source-legacy-v1'",
        ),
        MySQLColumnDefinition("external_fact_current", "availability", "VARCHAR(32) NOT NULL DEFAULT 'unknown'"),
    ),
    "external_fact_revision": (
        MySQLColumnDefinition(
            "external_fact_revision",
            "source_schema_version",
            "VARCHAR(96) NOT NULL DEFAULT 'external-source-legacy-v1'",
        ),
        MySQLColumnDefinition("external_fact_revision", "availability", "VARCHAR(32) NOT NULL DEFAULT 'unknown'"),
    ),
    "hypothesis_development_cases": (
        MySQLColumnDefinition("hypothesis_development_cases", "next_check_at", "VARCHAR(40) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("hypothesis_development_cases", "last_checked_at", "VARCHAR(40) NOT NULL DEFAULT ''"),
    ),
    "ai_inference_requests": (
        MySQLColumnDefinition(
            "ai_inference_requests",
            "origin_kind",
            "VARCHAR(32) NOT NULL DEFAULT 'notification'",
        ),
        MySQLColumnDefinition(
            "ai_inference_requests",
            "origin_id",
            "VARCHAR(191) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ai_inference_requests",
            "material_fingerprint",
            "CHAR(64) NOT NULL DEFAULT ''",
        ),
    ),
    "ai_inference_results": (
        MySQLColumnDefinition("ai_inference_results", "publication_mode", "VARCHAR(32) NOT NULL DEFAULT 'unknown'"),
        MySQLColumnDefinition("ai_inference_results", "ai_authored", "TINYINT NOT NULL DEFAULT 0"),
        MySQLColumnDefinition("ai_inference_results", "publication_contract_passed", "TINYINT NOT NULL DEFAULT 0"),
        MySQLColumnDefinition("ai_inference_results", "contract_failure_code", "VARCHAR(96) NOT NULL DEFAULT ''"),
    ),
    "ai_inference_execution_audits": (
        MySQLColumnDefinition("ai_inference_execution_audits", "model_call_count", "INT NOT NULL DEFAULT 0"),
        MySQLColumnDefinition("ai_inference_execution_audits", "input_tokens", "BIGINT NOT NULL DEFAULT 0"),
        MySQLColumnDefinition("ai_inference_execution_audits", "cached_input_tokens", "BIGINT NOT NULL DEFAULT 0"),
        MySQLColumnDefinition("ai_inference_execution_audits", "output_tokens", "BIGINT NOT NULL DEFAULT 0"),
        MySQLColumnDefinition("ai_inference_execution_audits", "reasoning_output_tokens", "BIGINT NOT NULL DEFAULT 0"),
    ),
    "ontology_reasoning_mailbox_events": (
        MySQLColumnDefinition(
            "ontology_reasoning_mailbox_events",
            "source_snapshot_id",
            "VARCHAR(191) NOT NULL DEFAULT ''",
        ),
    ),
    "reasoning_engine_jobs": (
        MySQLColumnDefinition("reasoning_engine_jobs", "heartbeat_at", "VARCHAR(40) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "current_stage", "VARCHAR(96) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "stage_started_at", "VARCHAR(40) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "stage_updated_at", "VARCHAR(40) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "stage_details_json", "LONGTEXT NULL"),
        MySQLColumnDefinition("reasoning_engine_jobs", "source_snapshot_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "source_snapshot_at", "VARCHAR(40) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "source_boundary_json", "LONGTEXT NULL"),
        MySQLColumnDefinition("reasoning_engine_jobs", "source_payload_hash", "CHAR(64) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "release_fingerprint", "VARCHAR(64) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "validation_cohort_id", "VARCHAR(96) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "runtime_revision", "VARCHAR(64) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "reasoning_lane", "VARCHAR(32) NOT NULL DEFAULT 'CONTEXT'"),
        MySQLColumnDefinition("reasoning_engine_jobs", "superseded_by_job_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_jobs", "terminal_reason_code", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ),
    "reasoning_engine_comparisons": (
        MySQLColumnDefinition("reasoning_engine_comparisons", "baseline_job_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_comparisons", "candidate_job_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_comparisons", "comparison_contract_version", "VARCHAR(96) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_comparisons", "baseline_release_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_comparisons", "candidate_release_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_comparisons", "candidate_release_fingerprint", "VARCHAR(64) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_comparisons", "validation_cohort_id", "VARCHAR(96) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_comparisons", "candidate_runtime_revision", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ),
    "reasoning_engine_shadow_jobs": (
        MySQLColumnDefinition("reasoning_engine_shadow_jobs", "candidate_release_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("reasoning_engine_shadow_jobs", "candidate_runtime_revision", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ),
    "market_time_series_observations": (
        MySQLColumnDefinition(
            "market_time_series_observations",
            "investor_coverage_json",
            "LONGTEXT NULL",
        ),
    ),
    "notification_jobs": (
        MySQLColumnDefinition(
            "notification_jobs", "coverage_subject_case_id",
            "VARCHAR(191) GENERATED ALWAYS AS (CASE WHEN JSON_VALID(payload_json) THEN "
            "LEFT(TRIM(JSON_UNQUOTE(JSON_EXTRACT(payload_json, IF("
            "JSON_TYPE(JSON_EXTRACT(payload_json, '$.context')) = 'OBJECT', "
            "'$.context.investmentSubjectDecisionCaseId', '$.investmentSubjectDecisionCaseId')))), 191) "
            "END) VIRTUAL",
        ),
        MySQLColumnDefinition("notification_jobs", "list_presentation_json", "LONGTEXT DEFAULT NULL"),
        MySQLColumnDefinition("notification_jobs", "symbol", "VARCHAR(64) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("notification_jobs", "decision_episode_id", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("notification_jobs", "decision_key", "VARCHAR(191) NOT NULL DEFAULT ''"),
        MySQLColumnDefinition("notification_jobs", "api_source", "VARCHAR(191) NOT NULL DEFAULT 'notification_jobs'"),
        MySQLColumnDefinition("notification_jobs", "data_quality", "VARCHAR(32) NOT NULL DEFAULT 'actual'"),
        MySQLColumnDefinition("notification_jobs", "is_mock", "TINYINT NOT NULL DEFAULT 0"),
    ),
    "notification_inbox_receipts": (
        MySQLColumnDefinition(
            "notification_inbox_receipts",
            "usefulness",
            "VARCHAR(24) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "notification_inbox_receipts",
            "feedback_reason",
            "VARCHAR(64) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "notification_inbox_receipts",
            "feedback_at",
            "VARCHAR(40) NOT NULL DEFAULT ''",
        ),
    ),
    "notification_rules": (
        MySQLColumnDefinition(
            "notification_rules",
            "immediate_cooldown_minutes",
            "INT NOT NULL DEFAULT 10",
        ),
        MySQLColumnDefinition(
            "notification_rules",
            "material_cooldown_minutes",
            "INT NOT NULL DEFAULT 60",
        ),
        MySQLColumnDefinition(
            "notification_rules",
            "off_hours_delivery_mode",
            "VARCHAR(32) NOT NULL DEFAULT 'important_only'",
        ),
    ),
    "monitor_snapshot_history": (
        MySQLColumnDefinition(
            "monitor_snapshot_history",
            "projection_payload_json",
            "LONGTEXT NULL",
        ),
        MySQLColumnDefinition(
            "monitor_snapshot_history", "temporal_payload_json", "LONGTEXT NULL",
        ),
        MySQLColumnDefinition(
            "monitor_snapshot_history", "temporal_projection_version",
            "VARCHAR(64) NOT NULL DEFAULT ''",
        ),
    ),
    "service_accounts": (
        MySQLColumnDefinition(
            "service_accounts",
            "notification_detail_level",
            "VARCHAR(32) NOT NULL DEFAULT 'concise'",
        ),
        MySQLColumnDefinition(
            "service_accounts",
            "investment_strategy_profile",
            "VARCHAR(64) NOT NULL DEFAULT 'balanced'",
        ),
    ),
    "investment_calendar_candidates": (
        MySQLColumnDefinition(
            "investment_calendar_candidates",
            "readiness_state",
            "VARCHAR(32) NOT NULL DEFAULT 'needs-review'",
        ),
    ),
    "ontology_projection_runs": (
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "execution_namespace_id",
            "VARCHAR(64) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "engine_deployment_id",
            "VARCHAR(96) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "graph_database",
            "VARCHAR(96) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "release_fingerprint",
            "VARCHAR(64) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "validation_cohort_id",
            "VARCHAR(96) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "tenant_id",
            "VARCHAR(191) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "world_id",
            "VARCHAR(191) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "world_type",
            "VARCHAR(64) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_projection_runs",
            "market_world_id",
            "VARCHAR(191) NOT NULL DEFAULT ''",
        ),
    ),
    "ontology_reasoning_rule_result_slots": (
        MySQLColumnDefinition(
            "ontology_reasoning_rule_result_slots",
            "execution_namespace_id",
            "VARCHAR(64) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_rule_result_slots",
            "engine_deployment_id",
            "VARCHAR(96) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_rule_result_slots",
            "graph_database",
            "VARCHAR(96) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_rule_result_slots",
            "release_fingerprint",
            "VARCHAR(64) NOT NULL DEFAULT ''",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_rule_result_slots",
            "validation_cohort_id",
            "VARCHAR(96) NOT NULL DEFAULT ''",
        ),
    ),
    "ontology_reasoning_run_stages": (
        MySQLColumnDefinition(
            "ontology_reasoning_run_stages",
            "inference_generation_id",
            "VARCHAR(191) NOT NULL DEFAULT ''",
        ),
    ),
    "ontology_reasoning_rule_runs": (
        MySQLColumnDefinition(
            "ontology_reasoning_rule_runs",
            "inference_generation_id",
            "VARCHAR(191) NOT NULL DEFAULT ''",
        ),
    ),
    "ontology_reasoning_mailbox": (
        MySQLColumnDefinition(
            "ontology_reasoning_mailbox",
            "work_class",
            "VARCHAR(32) NOT NULL DEFAULT 'MARKET'",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_mailbox",
            "impact_scope",
            "VARCHAR(32) NOT NULL DEFAULT 'SUBJECT'",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_mailbox",
            "reasoning_lane",
            "VARCHAR(40) NOT NULL DEFAULT 'REALTIME_REASONING'",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_mailbox",
            "market_scope",
            "VARCHAR(96) NOT NULL DEFAULT 'market'",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_mailbox",
            "rule_families_json",
            "TEXT NOT NULL",
        ),
        MySQLColumnDefinition(
            "ontology_reasoning_mailbox",
            "revision_vector_json",
            "TEXT NOT NULL",
        ),
    ),
    "ontology_reasoning_work_items": (
        MySQLColumnDefinition(
            "ontology_reasoning_work_items",
            "stage_started_at",
            "VARCHAR(40) NOT NULL DEFAULT ''",
        ),
    ),
    "investment_decision_episodes": (
        MySQLColumnDefinition(
            "investment_decision_episodes",
            "review_level",
            "VARCHAR(32) NOT NULL DEFAULT 'check'",
        ),
        MySQLColumnDefinition(
            "investment_decision_episodes",
            "data_state",
            "VARCHAR(32) NOT NULL DEFAULT 'partial'",
        ),
        MySQLColumnDefinition(
            "investment_decision_episodes",
            "validation_state",
            "VARCHAR(32) NOT NULL DEFAULT 'conditional'",
        ),
    ),
    "research_evidence": (
        MySQLColumnDefinition(
            "research_evidence",
            "source_trust_state",
            "VARCHAR(32) NOT NULL DEFAULT 'unknown'",
        ),
        MySQLColumnDefinition(
            "research_evidence",
            "materiality_state",
            "VARCHAR(32) NOT NULL DEFAULT 'context'",
        ),
        MySQLColumnDefinition(
            "research_evidence",
            "data_state",
            "VARCHAR(32) NOT NULL DEFAULT 'partial'",
        ),
        MySQLColumnDefinition(
            "research_evidence",
            "validation_state",
            "VARCHAR(32) NOT NULL DEFAULT 'conditional'",
        ),
        MySQLColumnDefinition(
            "research_evidence",
            "lifecycle_state",
            "VARCHAR(32) NOT NULL DEFAULT 'active'",
        ),
        MySQLColumnDefinition(
            "research_evidence",
            "lifecycle_changed_at",
            "VARCHAR(40) NOT NULL DEFAULT ''",
        ),
    ),
    "ontology_ai_opinion_samples": (
        MySQLColumnDefinition(
            "ontology_ai_opinion_samples",
            "overall_state",
            "VARCHAR(32) NOT NULL DEFAULT 'blocked'",
        ),
        MySQLColumnDefinition(
            "ontology_ai_opinion_samples",
            "data_state",
            "VARCHAR(32) NOT NULL DEFAULT 'unavailable'",
        ),
        MySQLColumnDefinition(
            "ontology_ai_opinion_samples",
            "context_state",
            "VARCHAR(32) NOT NULL DEFAULT 'insufficient'",
        ),
        MySQLColumnDefinition(
            "ontology_ai_opinion_samples",
            "reasoning_state",
            "VARCHAR(32) NOT NULL DEFAULT 'blocked'",
        ),
        MySQLColumnDefinition(
            "ontology_ai_opinion_samples",
            "relation_state",
            "VARCHAR(32) NOT NULL DEFAULT 'empty'",
        ),
        MySQLColumnDefinition(
            "ontology_ai_opinion_samples",
            "validation_state",
            "VARCHAR(32) NOT NULL DEFAULT 'blocked'",
        ),
        MySQLColumnDefinition(
            "ontology_ai_opinion_samples",
            "action_required_count",
            "INT NOT NULL DEFAULT 0",
        ),
    ),
}


MYSQL_OPERATIONAL_COLUMN_COMPATIBILITY: Dict[str, Sequence[MySQLColumnCompatibilityDefinition]] = {
    "market_time_series_observations": (
        MySQLColumnCompatibilityDefinition(
            "market_time_series_observations",
            "investor_coverage_json",
            "LONGTEXT NULL",
        ),
        MySQLColumnCompatibilityDefinition(
            "market_time_series_observations",
            "trade_strength",
            "DOUBLE NULL",
        ),
        MySQLColumnCompatibilityDefinition(
            "market_time_series_observations",
            "bid_ask_imbalance",
            "DOUBLE NULL",
        ),
        MySQLColumnCompatibilityDefinition(
            "market_time_series_observations",
            "foreign_net_volume",
            "DOUBLE NULL",
        ),
        MySQLColumnCompatibilityDefinition(
            "market_time_series_observations",
            "institution_net_volume",
            "DOUBLE NULL",
        ),
        MySQLColumnCompatibilityDefinition(
            "market_time_series_observations",
            "individual_net_volume",
            "DOUBLE NULL",
        ),
    ),
}


MYSQL_OPERATIONAL_COLUMN_WIDTHS: Dict[str, Sequence[MySQLColumnWidthDefinition]] = {
    "investment_decision_outcome_targets": (
        MySQLColumnWidthDefinition(
            "investment_decision_outcome_targets",
            "contract_fingerprint",
            71,
            "VARCHAR(96) NOT NULL DEFAULT ''",
        ),
    ),
    "investment_hypothesis_observation_targets": (
        MySQLColumnWidthDefinition(
            "investment_hypothesis_observation_targets",
            "contract_fingerprint",
            71,
            "VARCHAR(96) NOT NULL DEFAULT ''",
        ),
    ),
}


# The delivery system now stores only categorical conditions and state-based
# cooldowns. These former aggregate score columns have no remaining readers.
MYSQL_OPERATIONAL_RETIRED_COLUMNS: Dict[str, Sequence[MySQLColumnRetirementDefinition]] = {
    "notification_rules": (
        MySQLColumnRetirementDefinition("notification_rules", "threshold"),
        MySQLColumnRetirementDefinition("notification_rules", "base_score"),
        MySQLColumnRetirementDefinition("notification_rules", "low_score_action"),
        MySQLColumnRetirementDefinition("notification_rules", "similarity_penalty"),
        MySQLColumnRetirementDefinition("notification_rules", "similarity_bypass_score_delta"),
    ),
}


MYSQL_MONITORING_INDEXES: Dict[str, Sequence[MySQLIndexDefinition]] = {
    "monitor_account_jobs": (
        MySQLIndexDefinition(
            "monitor_account_jobs",
            "idx_monitor_account_jobs_status_priority_due",
            "`status`, `priority`, `next_run_at`, `account_id`",
        ),
        MySQLIndexDefinition("monitor_account_jobs", "idx_monitor_account_jobs_updated", "`status`, `updated_at`, `account_id`"),
    ),
}


MYSQL_OPERATIONAL_KEY_PARTITIONS: Dict[str, MySQLKeyPartitionDefinition] = {
    "domain_events": MySQLKeyPartitionDefinition("domain_events", ("event_id",), 16),
    "monitor_snapshot_history": MySQLKeyPartitionDefinition("monitor_snapshot_history", ("account_id", "generated_at"), 8),
    "model_review_jobs": MySQLKeyPartitionDefinition("model_review_jobs", ("job_id",), 8),
    "market_quote_cache": MySQLKeyPartitionDefinition("market_quote_cache", ("provider", "account_id", "symbol"), 8),
    "symbol_universe": MySQLKeyPartitionDefinition("symbol_universe", ("market", "symbol"), 8),
    "research_evidence": MySQLKeyPartitionDefinition("research_evidence", ("evidence_id",), 8),
    "ontology_ai_opinion_samples": MySQLKeyPartitionDefinition("ontology_ai_opinion_samples", ("sample_id",), 8),
    "investment_strategy_proposals": MySQLKeyPartitionDefinition("investment_strategy_proposals", ("proposal_id",), 8),
}


def quote_identifier(value: str) -> str:
    name = str(value or "").strip()
    if not IDENTIFIER_PATTERN.match(name):
        raise ValueError("Unsafe MySQL identifier: " + name)
    return "`" + name + "`"


def _execute(connection, sql: str, params=()):
    if hasattr(connection, "execute"):
        return connection.execute(sql, params)
    cursor = connection.cursor()
    cursor.execute(sql, params or ())
    return cursor


def _is_duplicate_index_error(error: Exception) -> bool:
    args = getattr(error, "args", ())
    code = args[0] if args else None
    return code == 1061 or "Duplicate key name" in str(error)


def mysql_index_exists(connection, table: str, index_name: str) -> bool:
    cursor = _execute(connection, "SHOW INDEX FROM " + quote_identifier(table) + " WHERE Key_name = %s", (index_name,))
    return bool(cursor.fetchone())


def mysql_index_is_unique(connection, table: str, index_name: str) -> bool:
    cursor = _execute(connection, "SHOW INDEX FROM " + quote_identifier(table) + " WHERE Key_name = %s", (index_name,))
    row = cursor.fetchone()
    if not row:
        return False
    if isinstance(row, Mapping):
        return int(row.get("Non_unique") if row.get("Non_unique") is not None else row.get("NON_UNIQUE") or 0) == 0
    return len(row) > 1 and int(row[1] or 0) == 0


def mysql_column_exists(connection, table: str, column_name: str) -> bool:
    cursor = _execute(connection, "SHOW COLUMNS FROM " + quote_identifier(table) + " LIKE %s", (column_name,))
    return bool(cursor.fetchone())


def mysql_column_is_nullable(connection, table: str, column_name: str) -> bool:
    cursor = _execute(connection, "SHOW COLUMNS FROM " + quote_identifier(table) + " LIKE %s", (column_name,))
    row = cursor.fetchone()
    if not row:
        return False
    if isinstance(row, Mapping):
        return str(row.get("Null") or row.get("NULL") or "").upper() == "YES"
    return len(row) > 2 and str(row[2] or "").upper() == "YES"


def mysql_column_character_length(connection, table: str, column_name: str) -> int:
    cursor = _execute(connection, "SHOW COLUMNS FROM " + quote_identifier(table) + " LIKE %s", (column_name,))
    row = cursor.fetchone()
    if not row:
        return 0
    column_type = (
        str(row.get("Type") or row.get("TYPE") or "")
        if isinstance(row, Mapping)
        else str(row[1] or "") if len(row) > 1 else ""
    )
    match = re.match(r"^(?:var)?char\((\d+)\)", column_type.strip().lower())
    return int(match.group(1)) if match else 0


def ensure_mysql_columns(
    connection,
    column_map: Mapping[str, Sequence[MySQLColumnDefinition]],
) -> List[str]:
    created: List[str] = []
    for table, definitions in column_map.items():
        for definition in definitions:
            if mysql_column_exists(connection, table, definition.name):
                continue
            try:
                _execute(connection, definition.alter_sql())
            except Exception as error:
                args = getattr(error, "args", ())
                code = args[0] if args else None
                if code == 1060 or "Duplicate column name" in str(error):
                    continue
                raise
            created.append(definition.table + "." + definition.name)
    return created


def ensure_mysql_column_compatibility(
    connection,
    column_map: Mapping[str, Sequence[MySQLColumnCompatibilityDefinition]],
) -> List[str]:
    modified: List[str] = []
    for table, definitions in column_map.items():
        pending: List[MySQLColumnCompatibilityDefinition] = []
        for definition in definitions:
            if not mysql_column_exists(connection, table, definition.name):
                continue
            if mysql_column_is_nullable(connection, table, definition.name):
                continue
            pending.append(definition)
        if not pending:
            continue
        # One online table rebuild is substantially safer than one rebuild per
        # column for the large time-series tables.
        _execute(
            connection,
            "ALTER TABLE "
            + quote_identifier(table)
            + " "
            + ", ".join(
                "MODIFY COLUMN "
                + quote_identifier(definition.name)
                + " "
                + definition.definition_sql
                for definition in pending
            ),
        )
        for definition in pending:
            modified.append(definition.table + "." + definition.name)
    return modified


def backfill_reasoning_comparison_identity(connection, limit=25) -> int:
    """Move the hot comparison identity out of the historical JSON payload.

    The durable cursor bounds rows examined as well as rows updated. It wraps
    after reaching the end, so legacy rows inserted behind it are not lost.
    JSON extraction never runs as part of schema bootstrap.
    """

    key = "maintenance:comparison-identity-v1"
    checkpoint = _execute(connection, "SELECT payload_json FROM service_runtime_checkpoints WHERE checkpoint_id = %s", (key,)).fetchone()
    try:
        after = str(json.loads(checkpoint["payload_json"]).get("after") or "") if checkpoint else ""
    except (ValueError, TypeError, AttributeError):
        after = ""
    rows = _execute(connection,
        "SELECT comparison_id FROM reasoning_engine_comparisons WHERE comparison_id > %s ORDER BY comparison_id LIMIT %s",
        (after, max(1, min(100, int(limit)))),
    ).fetchall()
    updated = 0
    if rows:
        cursor = _execute(
            connection,
            """
        UPDATE reasoning_engine_comparisons
        SET baseline_job_id = LEFT(COALESCE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(
                payload_json, '$.sourceInput.baselineJobId'
            )), 'null'), ''), 191),
            candidate_job_id = LEFT(COALESCE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(
                payload_json, '$.sourceInput.candidateJobId'
            )), 'null'), ''), 191),
            comparison_contract_version = LEFT(COALESCE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(
                payload_json, '$.sourceInput.contractVersion'
            )), 'null'), 'legacy'), 96)
        WHERE comparison_contract_version = ''
          AND JSON_VALID(payload_json)
            """ + " AND comparison_id IN (" + ",".join("%s" for _ in rows) + ")",
            tuple(row["comparison_id"] for row in rows),
        )
        updated = max(0, int(getattr(cursor, "rowcount", 0) or 0))
    _execute(connection,
        "INSERT INTO service_runtime_checkpoints (checkpoint_id, payload_json, updated_at) VALUES (%s, %s, %s) "
        "ON DUPLICATE KEY UPDATE payload_json=VALUES(payload_json),updated_at=VALUES(updated_at)",
        (key, json.dumps({"after": rows[-1]["comparison_id"] if rows else ""}), datetime.now(timezone.utc).isoformat()),
    )
    return updated


def ensure_mysql_column_widths(
    connection,
    column_map: Mapping[str, Sequence[MySQLColumnWidthDefinition]],
) -> List[str]:
    widened: List[str] = []
    for table, definitions in column_map.items():
        for definition in definitions:
            if not mysql_column_exists(connection, table, definition.name):
                continue
            current_length = mysql_column_character_length(connection, table, definition.name)
            if current_length >= definition.minimum_character_length:
                continue
            _execute(connection, definition.alter_sql())
            widened.append(definition.table + "." + definition.name)
    return widened


def retire_mysql_columns(
    connection,
    column_map: Mapping[str, Sequence[MySQLColumnRetirementDefinition]],
) -> List[str]:
    retired: List[str] = []
    for table, definitions in column_map.items():
        for definition in definitions:
            if not mysql_column_exists(connection, table, definition.name):
                continue
            _execute(connection, definition.alter_sql())
            retired.append(table + "." + definition.name)
    return retired


def ensure_mysql_indexes(
    connection,
    index_map: Mapping[str, Sequence[MySQLIndexDefinition]],
) -> List[str]:
    created: List[str] = []
    for table, definitions in index_map.items():
        for definition in definitions:
            if mysql_index_exists(connection, table, definition.name):
                continue
            try:
                _execute(connection, definition.alter_sql())
            except Exception as error:
                if _is_duplicate_index_error(error):
                    continue
                raise
            created.append(definition.name)
    return created


def retire_mysql_unique_indexes(
    connection,
    definitions: Sequence[MySQLUniqueIndexRetirementDefinition],
) -> List[str]:
    retired: List[str] = []
    for definition in definitions or ():
        if not mysql_index_is_unique(connection, definition.table, definition.name):
            continue
        _execute(connection, definition.alter_sql())
        retired.append(definition.table + "." + definition.name)
    return retired


def mysql_primary_key_columns(connection, table: str) -> List[str]:
    cursor = _execute(
        connection,
        """
        SELECT COLUMN_NAME
        FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND INDEX_NAME = 'PRIMARY'
        ORDER BY SEQ_IN_INDEX
        """,
        (table,),
    )
    columns: List[str] = []
    for row in cursor.fetchall() or []:
        if isinstance(row, Mapping):
            value = row.get("COLUMN_NAME") or row.get("column_name")
        else:
            value = row[0] if row else ""
        clean = str(value or "").strip()
        if clean:
            columns.append(clean)
    return columns


def ensure_reasoning_rule_slot_namespace_primary_key(connection) -> List[str]:
    """Separate V1/V2/V3 result slots before any proof can be reused."""
    table = "ontology_reasoning_rule_result_slots"
    expected = ["execution_namespace_id", "world_id", "symbol", "rule_id"]
    current = mysql_primary_key_columns(connection, table)
    if current == expected:
        return []
    if not current:
        _execute(
            connection,
            "ALTER TABLE `" + table + "` ADD PRIMARY KEY "
            "(`execution_namespace_id`, `world_id`, `symbol`, `rule_id`)",
        )
    else:
        _execute(
            connection,
            "ALTER TABLE `" + table + "` DROP PRIMARY KEY, ADD PRIMARY KEY "
            "(`execution_namespace_id`, `world_id`, `symbol`, `rule_id`)",
        )
    return [table + ".PRIMARY"]


def mysql_partitioning_mode(settings: Mapping[str, object] = None) -> str:
    configured = settings or {}
    raw = str(
        configured.get("mysqlTablePartitioning")
        or configured.get("mysqlEnableTablePartitioning")
        or os.environ.get("MYSQL_TABLE_PARTITIONING")
        or os.environ.get("MYSQL_ENABLE_TABLE_PARTITIONING")
        or "auto"
    ).strip().lower()
    if raw in {"0", "false", "no", "off", "disabled", "disable", "none"}:
        return "off"
    if raw in {"force", "always", "all", "rebuild"}:
        return "force"
    return "auto"


def mysql_table_is_partitioned(connection, table: str) -> bool:
    cursor = _execute(
        connection,
        """
        SELECT PARTITION_NAME
        FROM information_schema.PARTITIONS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND PARTITION_NAME IS NOT NULL
        LIMIT 1
        """,
        (table,),
    )
    return bool(cursor.fetchone())


def mysql_table_is_empty(connection, table: str) -> bool:
    cursor = _execute(connection, "SELECT 1 FROM " + quote_identifier(table) + " LIMIT 1")
    return not bool(cursor.fetchone())


def ensure_mysql_key_partitions(
    connection,
    partition_map: Mapping[str, MySQLKeyPartitionDefinition],
    settings: Mapping[str, object] = None,
) -> List[str]:
    mode = mysql_partitioning_mode(settings)
    if mode == "off":
        return []
    partitioned: List[str] = []
    for table, definition in partition_map.items():
        if mysql_table_is_partitioned(connection, table):
            continue
        if mode == "auto" and not mysql_table_is_empty(connection, table):
            continue
        try:
            _execute(connection, definition.alter_sql())
        except Exception as error:
            if mode == "force":
                raise
            warnings.warn(
                "MySQL table partitioning skipped for " + table + ": " + str(error),
                RuntimeWarning,
                stacklevel=2,
            )
            continue
        partitioned.append(table)
    return partitioned


def backfill_external_fact_revision_identities(connection, batch_size: int = 500) -> int:
    """Adopt exact source identities without manufacturing change events."""

    total = 0
    bounded = max(1, min(2000, int(batch_size or 500)))
    rows = _execute(
        connection,
        """
        SELECT dataset_id, subject_key, provider_id, source_revision,
               source_as_of, fetched_at, payload_json, quality_json, updated_at
        FROM external_fact_current
        WHERE revision_id = ''
        ORDER BY dataset_id, subject_key
        LIMIT %s
        """,
        (bounded,),
    ).fetchall()
    if not rows:
        return total
    for row in rows:
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        try:
            quality = json.loads(row.get("quality_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            quality = {}
        if not isinstance(payload, dict):
            payload = {}
        if not isinstance(quality, dict):
            quality = {}
        dataset_id = str(row.get("dataset_id") or "")
        subject_key = str(row.get("subject_key") or "")
        provider_id = str(row.get("provider_id") or "")
        provider_revision = str(row.get("source_revision") or "")
        source_as_of = str(row.get("source_as_of") or "")
        try:
            schema_version = external_dataset_semantics(dataset_id).source_schema_version
        except KeyError:
            schema_version = SOURCE_SCHEMA_LEGACY_VERSION
        content_hash = canonical_payload_hash(payload)
        availability = normalized_availability(
            quality.get("availability"),
            empty_result=bool(quality.get("emptyResult")),
            quality=quality,
        )
        revision_id = source_revision_id(
            dataset_id=dataset_id,
            provider_id=provider_id,
            subject_key=subject_key,
            provider_revision=provider_revision or content_hash,
            source_as_of=source_as_of,
            payload_hash=content_hash,
            source_schema_version=schema_version,
            availability=availability,
            quality=quality,
        )
        _execute(
            connection,
            """
            INSERT IGNORE INTO external_fact_revision (
                revision_id, dataset_id, subject_key, provider_id, source_revision,
                payload_hash, source_schema_version, availability, source_as_of,
                fetched_at, payload_json, quality_json, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                revision_id,
                dataset_id,
                subject_key,
                provider_id,
                provider_revision or content_hash,
                content_hash,
                schema_version,
                availability,
                source_as_of,
                str(row.get("fetched_at") or ""),
                json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str),
                json.dumps(quality, ensure_ascii=False, separators=(",", ":"), default=str),
                str(row.get("updated_at") or row.get("fetched_at") or ""),
            ),
        )
        cursor = _execute(
            connection,
            """
            UPDATE external_fact_current
            SET revision_id = %s, payload_hash = %s, source_schema_version = %s,
                availability = %s
            WHERE dataset_id = %s AND subject_key = %s AND revision_id = ''
            """,
            (
                revision_id,
                content_hash,
                schema_version,
                availability,
                dataset_id,
                subject_key,
            ),
        )
        total += int(cursor.rowcount or 0)
    return total


def ensure_mysql_operational_schema_tuning(connection, settings: Mapping[str, object] = None) -> Dict[str, object]:
    columns = ensure_mysql_columns(connection, MYSQL_OPERATIONAL_COLUMNS)
    primary_keys = ensure_reasoning_rule_slot_namespace_primary_key(connection)
    indexes = ensure_mysql_indexes(connection, MYSQL_OPERATIONAL_INDEXES)
    retired_unique_indexes = retire_mysql_unique_indexes(connection, MYSQL_OPERATIONAL_UNIQUE_INDEX_RETIREMENTS)
    return {
        "columns": columns,
        "historicalBackfillsStatus": "deferred-to-bounded-maintenance",
        "primaryKeys": primary_keys,
        "compatibleColumns": ensure_mysql_column_compatibility(connection, MYSQL_OPERATIONAL_COLUMN_COMPATIBILITY),
        "widenedColumns": ensure_mysql_column_widths(connection, MYSQL_OPERATIONAL_COLUMN_WIDTHS),
        "retiredColumns": retire_mysql_columns(connection, MYSQL_OPERATIONAL_RETIRED_COLUMNS),
        "retiredUniqueIndexes": retired_unique_indexes,
        "indexes": indexes,
        "partitions": ensure_mysql_key_partitions(connection, MYSQL_OPERATIONAL_KEY_PARTITIONS, settings),
    }


def repair_mysql_legacy_metadata(connection, limit=25):
    """One finite maintenance turn; never invoked from store constructors."""
    from digital_twin.modules.notifications.infrastructure.list_projection import backfill_list_presentations
    return {
        "comparisonIdentityBackfillCount": backfill_reasoning_comparison_identity(connection, limit),
        "notificationListBackfillCount": backfill_list_presentations(connection, limit=limit),
        "externalFactRevisionBackfillCount": backfill_external_fact_revision_identities(connection, batch_size=limit),
    }


def ensure_mysql_monitoring_schema_tuning(connection) -> Dict[str, List[str]]:
    return {
        "indexes": ensure_mysql_indexes(connection, MYSQL_MONITORING_INDEXES),
        "partitions": [],
    }
