"""Outcomes runtime composition, loaded only when requested."""

from __future__ import annotations

from typing import TYPE_CHECKING


def build_notification_timing_service(settings, market_series=None):
    from digital_twin.modules.outcomes.public import NotificationTimingService
    from digital_twin.modules.outcomes.infrastructure.mysql_notification_timing import MySQLNotificationTimingStore
    from digital_twin.modules.notifications.infrastructure.timing_receipts import NotificationTimingReceiptSource

    return NotificationTimingService(MySQLNotificationTimingStore(settings),
        NotificationTimingReceiptSource(settings) if market_series else None, market_series)


def build_hypothesis_performance_report_service(settings):
    from digital_twin.infrastructure.operational_store import investment_decision_episode_store
    from digital_twin.modules.outcomes.public import HypothesisPerformanceReportService

    return HypothesisPerformanceReportService(investment_decision_episode_store(settings), settings)

if TYPE_CHECKING:
    from digital_twin.modules.outcomes.public import (
        HistoricalDecisionReplayService,
        HistoricalReplayJobService,
        HypothesisLifecycleService,
    )


def build_hypothesis_lifecycle_service(settings=None, event_publisher=None) -> HypothesisLifecycleService:
    from digital_twin.infrastructure import operational_store as stores
    from digital_twin.infrastructure.settings import runtime_settings
    from digital_twin.modules.outcomes.public import HypothesisLifecycleService

    configured_settings = settings or runtime_settings()
    return HypothesisLifecycleService(
        store=stores.hypothesis_lifecycle_store(configured_settings),
        event_publisher=event_publisher,
        settings=configured_settings,
    )


def build_historical_decision_replay_service(settings=None) -> HistoricalDecisionReplayService:
    """Build the read-only point-in-time replay audit without heavy brain dependencies."""
    from digital_twin.infrastructure import operational_store as stores
    from digital_twin.infrastructure.settings import runtime_settings
    from digital_twin.modules.outcomes.public import HistoricalDecisionReplayService

    configured_settings = settings or runtime_settings()
    return HistoricalDecisionReplayService(
        decision_episode_store=stores.investment_decision_episode_store(configured_settings),
    )


def build_historical_replay_job_service(
    settings=None,
    *,
    execution_enabled: bool = True,
) -> HistoricalReplayJobService:
    """Build isolated replay work without notification or ABox writers."""
    from digital_twin.infrastructure import operational_store as stores
    from digital_twin.infrastructure.composition.decisions import build_investment_brain_service
    from digital_twin.infrastructure.settings import runtime_settings
    from digital_twin.modules.decisions.infrastructure.mysql_strategy_scenarios import MySQLStrategyScenarioStore
    from digital_twin.modules.outcomes.public import HistoricalReplayJobService, PriceRecoveryPaperService

    configured_settings = settings or runtime_settings()
    brain = build_investment_brain_service(configured_settings) if execution_enabled else None
    studies = stores.historical_replay_job_store(configured_settings)
    return HistoricalReplayJobService(
        store=studies,
        decision_replay_service=(
            build_historical_decision_replay_service(configured_settings)
            if execution_enabled else None
        ),
        hypothesis_replay_service=(
            brain.hypothesis_outcome_replay_service if brain else None
        ),
        paper_service=PriceRecoveryPaperService(
            releases=stores.reasoning_engine_registry_store(configured_settings),
            scenarios=MySQLStrategyScenarioStore(configured_settings) if execution_enabled else None,
            quotes=stores.raw_mysql_market_time_series_store(configured_settings) if execution_enabled else None,
        ),
        complete_paper_study=(
            build_paper_study_report_publication(configured_settings, studies).complete
            if execution_enabled else None
        ),
    )


def build_paper_study_report_publication(settings, studies=None):
    from digital_twin.infrastructure import operational_store as stores
    from digital_twin.infrastructure.transactions.paper_study_publication import PaperStudyPublication

    return PaperStudyPublication(
        studies if studies is not None else stores.historical_replay_job_store(settings),
        stores.notification_job_store(settings),
    )
