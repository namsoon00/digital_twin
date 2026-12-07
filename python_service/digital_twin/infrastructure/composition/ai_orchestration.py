"""Wire central AI to source facts and existing, owned research capabilities."""
import json


CENTRAL_AI_MODEL = "gpt-6.2-sol"


def call_observation_model(envelope, configured):
    from digital_twin.modules.model_registry.infrastructure.model_reviewer import codex_process_arguments, background_ai_runtime_dir, run_background_ai_prompt
    from digital_twin.infrastructure.news_ai_analyzer import first_json_object
    from digital_twin.modules.ai_orchestration.infrastructure.observation_model import StructuredObservationModel
    from digital_twin.modules.ai_orchestration.domain.token_budget import execution_pool

    # Routing chooses IDs and read operations against a server-validated schema.
    # Reserve deeper reasoning for writing, independent review and repair.
    pool = execution_pool("independent-observation", envelope["promptVersion"])
    effort = {"retrieval": "low", "preparation": "medium", "completion": "high"}[pool]
    adapter = StructuredObservationModel(
        lambda schema: codex_process_arguments(effort, background_ai_runtime_dir(), output_schema_path=schema,
                                              model=CENTRAL_AI_MODEL, structured_only=True),
        run_background_ai_prompt, first_json_object)
    return adapter(envelope, configured)


def ai_control_subjects(configured):
    from digital_twin.infrastructure.operational_store import monitor_store
    from digital_twin.modules.portfolio.contracts import account_snapshot_from_monitor_state
    from digital_twin.modules.reasoning.contracts import world_from_snapshot, market_world
    from digital_twin.modules.accounts.infrastructure.mysql_watchlist_account_reader import MySQLWatchlistAccountReader
    accounts = {account.account_id: account for account in MySQLWatchlistAccountReader(configured).load_all() if account.enabled}
    result = {}
    for account_id, state in monitor_store(configured).load_previous().items():
        if account_id not in accounts:
            continue
        snapshot = account_snapshot_from_monitor_state(state)
        if not snapshot or not snapshot.has_live_account_data():
            continue
        world = world_from_snapshot(snapshot, configured)
        watchlist = [position for position in snapshot.watchlist if position.symbol in accounts[account_id].watchlist_symbols]
        from digital_twin.modules.ai_orchestration.domain.crypto_observation import configured_crypto_assets
        for symbol, name in configured_crypto_assets(configured):
            result[(account_id, symbol)] = {"accountId": account_id, "symbol": symbol,
                "name": name, "worldId": world.world_id,
                "marketWorldId": market_world(world.market_id, configured.get("ontologySharedMarketTenantId") or "shared").world_id}
        from digital_twin.modules.ai_orchestration.domain.work_attention import subject_context
        for position in watchlist + snapshot.positions:
            symbol = str(position.symbol or "").upper().strip()
            if symbol:
                result[(account_id, symbol)] = {"accountId": account_id, "symbol": symbol,
                    "name": position.name, "worldId": world.world_id,
                    "workContext": subject_context(position, snapshot.portfolio.total, snapshot.generated_at),
                    "marketWorldId": market_world(world.market_id, configured.get("ontologySharedMarketTenantId") or "shared").world_id}
    return list(result.values())


def observation_checkpoint_ports(configured, *, producer=False):
    from digital_twin.modules.reasoning.infrastructure.mysql_observation_checkpoints import MySQLObservationCheckpointStore
    from digital_twin.modules.reasoning.infrastructure.observation_binding import active_observation_binding
    from digital_twin.infrastructure.transactions.observation_checkpoint_publication import publish_checkpoint
    store = MySQLObservationCheckpointStore(configured, publisher=publish_checkpoint if producer else None)
    def binding():
        with store.connect() as connection:
            return active_observation_binding(connection)
    return store, binding


def deployment_observation_reader(configured, connect, binding_reader):
    from digital_twin.infrastructure.typedb_ontology import typedb_repository_from_settings
    from digital_twin.modules.reasoning.domain.rule_execution_proof import COMPILED_BACKEND
    from digital_twin.modules.reasoning.public import (CompiledObservationEvidenceSource,
        DeploymentObservationEvidenceReader, ObservationEvidenceReader, TypeDBObservationEvidenceSource,
        WorldRoutedObservationEvidenceSource)

    def native_source(database):
        return TypeDBObservationEvidenceSource(typedb_repository_from_settings({**configured, "typedbDatabase": database}))

    def factory(binding, job):
        compiled = binding.get("ruleExecutionBackend") == COMPILED_BACKEND
        source = CompiledObservationEvidenceSource(connect, binding, job, configured) if compiled else native_source(binding["graphStoreBinding"])
        market = job.get("marketWorldId", "")
        if market and (compiled or binding["sharedGraphStoreBinding"] != binding["graphStoreBinding"]):
            source = WorldRoutedObservationEvidenceSource(source, native_source(binding["sharedGraphStoreBinding"]), market)
        return ObservationEvidenceReader(source, macro_world_id=market)

    return DeploymentObservationEvidenceReader(binding_reader, factory)


def build_ai_evidence_service(settings=None):
    from digital_twin.infrastructure.settings import runtime_settings
    from digital_twin.modules.reasoning.public import ObservationCheckpointService
    from digital_twin.modules.ai_orchestration.contracts import enabled
    from digital_twin.infrastructure.mysql_operational_connection import mysql_failure_diagnostic
    configured = dict(settings if settings is not None else runtime_settings())
    store, binding_reader = observation_checkpoint_ports(configured, producer=True)
    reader = deployment_observation_reader(configured, store.connect, binding_reader)
    return ObservationCheckpointService(store, reader,
        binding_reader, lambda: ai_control_subjects(configured), enabled=lambda: enabled(configured),
        failure_diagnostic=mysql_failure_diagnostic)


def build_ai_control_runtime(settings=None):
    """Initialize the worker ledger once, independently of heavy-turn admission."""
    from digital_twin.infrastructure.settings import runtime_settings
    from digital_twin.modules.ai_orchestration.infrastructure.mysql_control import MySQLAIControlStore
    return MySQLAIControlStore(settings if settings is not None else runtime_settings())


def build_ai_control_service(settings=None, *, store=None):
    from digital_twin.infrastructure.settings import runtime_settings
    from digital_twin.infrastructure.operational_store import investment_research_store
    from digital_twin.infrastructure.composition.news_intelligence import build_investment_research_orchestrator
    from digital_twin.modules.ai_orchestration.public import AIControlService
    from digital_twin.modules.ai_orchestration.infrastructure.mysql_control import MySQLAIControlStore
    from digital_twin.modules.ai_orchestration.infrastructure.execution import CURRENT_TASK, CURRENT_INPUT

    configured = dict(settings if settings is not None else runtime_settings())
    from digital_twin.modules.ai_orchestration.domain.execution_lanes import VERSION as lane_policy
    configured["aiObservationLanePolicy"] = lane_policy
    from digital_twin.modules.ai_orchestration.domain.evidence_readiness import VERSION as read_policy
    configured["aiEvidenceReadPolicy"] = read_policy
    from digital_twin.modules.ai_orchestration.domain.judgment_policy import VERSION as judgment_policy
    configured["aiJudgmentQualityPolicy"] = judgment_policy
    from digital_twin.modules.ai_orchestration.domain.investment_meaning import VERSION as meaning_policy
    configured["aiInvestmentMeaningPolicy"] = meaning_policy
    from digital_twin.modules.ai_orchestration.domain.argument_quality import VERSION as argument_policy
    configured["aiArgumentQualityPolicy"] = argument_policy
    store = store if store is not None else MySQLAIControlStore(configured)
    store.runtime_settings = configured
    def projection_status(job):
        from digital_twin.modules.reasoning.public import observation_projection_status
        with store.connect() as connection:
            return observation_projection_status(connection, job)
    store.projection_status = projection_status
    research_store = investment_research_store(configured)

    def subjects():
        return ai_control_subjects(configured)

    from digital_twin.modules.reasoning.public import CheckpointEvidenceReader
    evidence_store, evidence_binding = observation_checkpoint_ports(configured)
    evidence = CheckpointEvidenceReader(evidence_store, evidence_binding).capture_session

    def planner(envelope, input_id):
        token = CURRENT_TASK.set(envelope["current"]["taskId"])
        input_token = CURRENT_INPUT.set(input_id)
        try:
            return call_observation_model(envelope, {**configured, "aiWorkload": "independent-observation"})
        finally:
            CURRENT_INPUT.reset(input_token)
            CURRENT_TASK.reset(token)

    def company_memory(account_id, symbol, cutoff_at):
        from digital_twin.modules.news_intelligence.infrastructure.mysql_company_report_state import MySQLCompanyReportStateStore
        dated = MySQLCompanyReportStateStore(configured).research_memory(account_id, symbol, cutoff_at)
        return {**dated, "kind": "company-research-record"} if dated else {}

    def research_memory(account_id, symbol):
        result = []
        for row in research_store.list_runs(account_id=account_id, symbol=symbol, limit=3):
            claims = list(row.get("verifiedClaims") or [])
            result.append({**{key: row.get(key) for key in ("runId", "status", "completedAt", "stopReason")},
                           "verifiedClaimCount": len(claims), "verifiedClaims": claims[:8],
                           "taskAssessments": list(row.get("taskAssessments") or [])[:6]})
        return result

    def researcher(job):
        from digital_twin.modules.ai_orchestration.application.research import execute_research
        token = CURRENT_TASK.set(job["taskId"])
        try:
            return execute_research(job, research_store,
                lambda: build_investment_research_orchestrator(configured, research_store,
                    central_model=CENTRAL_AI_MODEL))
        finally:
            CURRENT_TASK.reset(token)

    from digital_twin.infrastructure.transactions.ai_control_publication import AIControlPublication
    from digital_twin.infrastructure.operational_store import notification_job_store
    publication = AIControlPublication(configured, store, notification_job_store(configured), subjects)
    publication.retire_legacy_work()
    store.outbox_writer = publication.publish
    from digital_twin.infrastructure.transactions.ai_control_development import AIControlDevelopment
    from digital_twin.infrastructure.operational_store import hypothesis_development_store
    from digital_twin.modules.news_intelligence.infrastructure.mysql_observation_development import MySQLObservationDevelopmentStore
    development = AIControlDevelopment(MySQLObservationDevelopmentStore(configured), lambda case_id: hypothesis_development_store(configured).get(case_id))
    store.development_writer = development.record
    from digital_twin.modules.ai_orchestration.infrastructure.mysql_brain_agenda import MySQLBrainAgendaStore
    agenda = MySQLBrainAgendaStore(configured)
    from digital_twin.infrastructure.operational_store import research_evidence_store
    from digital_twin.modules.news_intelligence.infrastructure.research_material_reader import ResearchMaterialReader
    from digital_twin.modules.ai_orchestration.infrastructure.research_route_reader import ResearchRouteReader
    routes = ["dart-original-document"] if str(configured.get("opendartApiKey") or "").strip() else []
    agenda.research_route_reader = ResearchRouteReader(research_store.get_run, routes)
    agenda.research_source_reader = ResearchMaterialReader(research_evidence_store(configured),
        route_reader=agenda.research_route_reader)
    from digital_twin.infrastructure.transactions.research_progress_publication import ResearchProgressPublication
    agenda.progress_writer = ResearchProgressPublication(publication.notifications, configured).publish
    store.agenda_writer, store.agenda_failure = agenda.record, agenda.failed
    knowledge = None
    if str(configured.get("aiResearchKnowledgeEnabled", "false")).lower() not in {"false", "0", "off"}:
        from digital_twin.modules.research_knowledge.public import ResearchKnowledgeService
        from digital_twin.modules.research_knowledge.infrastructure.mysql_repository import MySQLResearchKnowledgeRepository
        from digital_twin.modules.reasoning.public import research_knowledge_projection
        from digital_twin.infrastructure.transactions.ai_control_research_knowledge import AIControlResearchKnowledge
        knowledge = AIControlResearchKnowledge(ResearchKnowledgeService(MySQLResearchKnowledgeRepository(configured)),
                                              agenda, research_knowledge_projection)
        store.knowledge_writer = knowledge.record
    from digital_twin.infrastructure.transactions.ai_observation_wake import AIObservationEvidenceWake
    evidence_wake = AIObservationEvidenceWake(configured)
    def wake_brain(subjects):
        from digital_twin.modules.ai_orchestration.infrastructure.mysql_question_resolution import refresh_development
        refresh_development(agenda, subjects, development.progress)
        agenda.wake_due(subjects)

    def rulebox_feedback(packet):
        from digital_twin.modules.notifications.infrastructure.rule_feedback import RuleBoxNotificationFeedbackReader
        from digital_twin.modules.decisions.infrastructure.rule_feedback import RuleBoxCaseFeedbackReader
        from digital_twin.modules.ai_orchestration.domain.rulebox_feedback import improvement_feedback
        from digital_twin.infrastructure.operational_store import investment_decision_episode_store, subject_decision_case_store
        notices, outcomes, cases, unavailable = [], [], [], []
        try:
            notices = RuleBoxNotificationFeedbackReader(publication.notifications).read(
                packet["accountId"], packet["symbol"], packet["worldId"], packet["capturedAt"])
        except Exception:
            unavailable.append("notification-history")
        try:
            outcomes = investment_decision_episode_store(configured).outcome_history_for_symbols(
                [packet["symbol"]], account_id=packet["accountId"], as_of=packet["capturedAt"], limit_per_symbol=6, maximum_episode_count=6)
        except Exception:
            unavailable.append("outcome-history")
        try:
            cases = RuleBoxCaseFeedbackReader(subject_decision_case_store(configured)).read(
                packet["accountId"], packet["symbol"], packet["worldId"], packet["capturedAt"])
        except Exception:
            unavailable.append("publication-history")
        return improvement_feedback(packet, notices, outcomes, unavailable, cases)

    from digital_twin.infrastructure.transactions.ai_observation_source_refresh import AIObservationSourceRefresh
    from digital_twin.modules.notifications.infrastructure.delivery_context_reader import DeliveredInsightContextReader
    from digital_twin.infrastructure.composition.runtime_support import setting_truthy
    from digital_twin.modules.ai_orchestration.application.portfolio_analysis import PortfolioAnalysisWorker
    from digital_twin.modules.ai_orchestration.infrastructure.mysql_portfolio_analysis import MySQLPortfolioAnalysisStore
    from digital_twin.infrastructure.composition.portfolio_reports import build_portfolio_report_service
    reports = build_portfolio_report_service(settings=configured)
    report_runs = MySQLPortfolioAnalysisStore(configured, initialize=True)
    store.portfolio_report_writer, store.portfolio_report_failure = report_runs.complete, report_runs.failed
    report_worker = PortfolioAnalysisWorker(report_runs, store, evidence, subjects, planner, reports.publisher, reports.accounts)
    reports.analyses.focus_work = agenda.prioritize_holding_question
    report_account = str(configured.get("aiPortfolioDailyReportAccountId") or "").strip()
    from digital_twin.infrastructure.mysql_operational_connection import mysql_failure_diagnostic
    return AIControlService(store, subjects, evidence, planner, researcher, research_memory, configured,
                            failure_diagnostic=mysql_failure_diagnostic,
                            portfolio_reports=report_worker,
                            daily_portfolio_report=(lambda: reports.schedule_daily(report_account)) if report_account else None,
                            delivery_memory=publication.memory,
                            delivery_context=DeliveredInsightContextReader(publication.notifications).read,
                            reviewer=planner, development_memory=development.memory,
                            brain_memory=lambda account, symbol, world: agenda.memory(account, symbol, world, max_cases=12 if knowledge else 5), brain_waker=wake_brain, read_planner=planner,
                            evidence_waker=evidence_wake.run_once, read_round_budget=store.retrieval_round_budget, company_memory=company_memory,
                            research_plan_memory=lambda account, symbol, world, **kw: agenda.memory(account, symbol, world, research_only=True, max_cases=12 if knowledge else 5, **kw),
                            research_gate=agenda.research_admission,
                            knowledge_context=knowledge.context if knowledge else None,
                            knowledge_refresh=knowledge.refresh if knowledge else None, rulebox_feedback=rulebox_feedback,
                            market_brain_memory=agenda.market_memory, source_refresher=AIObservationSourceRefresh(
                                store, account_queue_enabled=setting_truthy(configured.get("monitorAccountQueueEnabled"), default=False)))


def ai_control_status(settings=None, account_id=""):
    from digital_twin.infrastructure.settings import runtime_settings
    from digital_twin.modules.ai_orchestration.infrastructure.mysql_control import MySQLAIControlStore
    from digital_twin.modules.ai_orchestration.contracts import CAPABILITIES, enabled
    configured = dict(settings if settings is not None else runtime_settings(
        fast_operational_read=True, require_store_read=True))
    from digital_twin.modules.ai_orchestration.domain.execution_lanes import VERSION as lane_policy
    configured["aiObservationLanePolicy"] = lane_policy
    # Dashboard reads must not inherit long worker socket timeouts or its pool.
    configured.update(mysqlOperationTimeoutSeconds=8, _mysqlPoolRole="ai-status",
                      _skipOperationalSchemaBootstrap="1")
    control_store = MySQLAIControlStore(configured, initialize=False)
    status = control_store.status(account_id)
    from digital_twin.modules.reasoning.infrastructure.mysql_observation_checkpoints import checkpoint_status
    try:
        with control_store.connect() as connection:
            status["evidencePreparation"] = checkpoint_status(connection, account_id)
    except Exception as error:
        status["evidencePreparation"] = {"status": "unavailable", "reason": type(error).__name__}
    from digital_twin.modules.ai_orchestration.infrastructure.mysql_brain_agenda import MySQLBrainAgendaStore
    status["brain"] = MySQLBrainAgendaStore(configured, initialize=False).status(account_id)
    knowledge_enabled = str(configured.get("aiResearchKnowledgeEnabled", "false")).lower() not in {"false", "0", "off"}
    from digital_twin.modules.research_knowledge.public import ResearchKnowledgeService
    from digital_twin.modules.research_knowledge.infrastructure.mysql_repository import MySQLResearchKnowledgeRepository
    try:
        repository = MySQLResearchKnowledgeRepository(configured, initialize=False)
        status["researchKnowledge"] = {"status": "ready", "enabled": knowledge_enabled, **ResearchKnowledgeService(repository).status(account_id)}
    except Exception:
        status["researchKnowledge"] = {"status": "unavailable", "enabled": knowledge_enabled,
                                      "reason": "연구 지식 저장소의 상태를 확인하지 못했습니다."}
    from digital_twin.infrastructure.transactions.ai_control_development import AIControlDevelopment
    from digital_twin.infrastructure.operational_store import hypothesis_development_store
    from digital_twin.modules.news_intelligence.infrastructure.mysql_observation_development import MySQLObservationDevelopmentStore
    development = AIControlDevelopment(MySQLObservationDevelopmentStore(configured), lambda case_id: hypothesis_development_store(configured).get(case_id))
    development_records = {}
    for task in status["tasks"]:
        request_id = task["result"].get("development", {}).get("requestId")
        if request_id:
            subject = (task["accountId"], task["symbol"])
            if subject not in development_records:
                development_records[subject] = {row["requestId"]: row for row in development.memory(*subject)}
            task["developmentProgress"] = development_records[subject].get(request_id, {"status": "unavailable"})
    from digital_twin.infrastructure.operational_store import notification_job_store
    publications = []
    for case in status["brain"]["cases"]:
        publication = (case.get("workflow") or {}).get("publication") or {}
        if publication.get("jobId"):
            publications.append(publication)
    for task in status["tasks"]:
        publication = task["result"].get("publication") or {}
        publications.extend(item for item in (publication, publication.get("diagnostic") or {}) if item.get("jobId"))
    for lane in (status.get("executionLanes") or {}).get("lanes", []):
        for key in ("latestTask", "latestJudgment", "latestAlert"):
            publication = (lane.get(key) or {}).get("publication") or {}
            if publication.get("jobId"):
                publications.append(publication)
    if publications:
        import json
        from digital_twin.modules.notifications.contracts import delivery_progress
        from digital_twin.infrastructure.operational_common import MAX_NOTIFICATION_DELIVERY_ATTEMPTS
        with notification_job_store(configured).connect() as connection:
            ids = [publication["jobId"] for publication in publications]
            rows = connection.execute("SELECT /*+ MAX_EXECUTION_TIME(5000) */ job_id,status,last_error,attempts,retry_at,created_at,message_type,"
                "JSON_EXTRACT(payload_json,'$.context.deliveryRecovery') AS recovery,"
                "JSON_EXTRACT(payload_json,'$.context.deliveryRetryAfterSeconds') AS retry_after "
                "FROM notification_jobs WHERE job_id IN (" + ",".join(["%s"] * len(ids)) + ")", tuple(ids)).fetchall()
            receipts = connection.execute("SELECT /*+ MAX_EXECUTION_TIME(5000) */ job_id,completed_at,JSON_UNQUOTE(JSON_EXTRACT(metadata_json,'$.renderedMessage')) AS body "
                "FROM notification_delivery_attempts WHERE status='delivered' AND job_id IN (" + ",".join(["%s"] * len(ids)) + ") "
                "ORDER BY completed_at DESC", tuple(ids)).fetchall()
        deliveries = {row["job_id"]: row for row in rows}
        delivered = {}
        for receipt in receipts:
            delivered.setdefault(receipt["job_id"], {"deliveredAt": receipt["completed_at"], "body": receipt["body"] or "", "source": "transport-receipt"})
        for publication in publications:
            delivery = deliveries.get(publication["jobId"], {})
            delivery["context"] = {"deliveryRecovery": json.loads(delivery.get("recovery") or "null") or {},
                                   "deliveryRetryAfterSeconds": int(json.loads(delivery.get("retry_after") or "0") or 0)}
            publication.update(delivery_progress(delivery, delivered.get(publication["jobId"]),
                               max_attempts=MAX_NOTIFICATION_DELIVERY_ATTEMPTS))
            if delivery.get("last_error") and not publication.get("receipt"):
                publication["reason"] = delivery["last_error"]
    from digital_twin.modules.ai_orchestration.domain.question_progress import task_wait
    from datetime import datetime, timezone
    for task in status["tasks"]:
        task["executionWait"] = task_wait(task, status["executionHealth"].get("sharedExecution") or {}, datetime.now(timezone.utc))
    from digital_twin.modules.ai_orchestration.domain.question_closure import summarize
    status["brain"]["questionPerformance"] = summarize(status["brain"]["cases"])
    results = [task["result"] for task in status["tasks"] if task["result"].get("summary")]
    return {"notificationRoute": "ai-control", "legacyInvestmentNotifications": "retired",
            "qualitySummary": {"scope": "최근 관찰 기록", "reviewed": sum(bool(row.get("quality", {}).get("reviewInputId")) for row in results),
                "accepted": sum(row.get("quality", {}).get("status") == "accepted" for row in results),
                "rejected": sum(row.get("quality", {}).get("status") == "rejected" for row in results),
                "valueQualification": "사용자 유용성과 유료 가치는 별도 평가가 필요합니다."},
            "notificationPolicy": {"cooldownMinutes": 180, "invalidationCooldownMinutes": 60, "dailySubjectLimit": 2, "dailyAccountLimit": 8},
            "enabled": enabled(configured),
            "configuredEnabled": str(configured.get("aiControlEnabled", "true")).lower() not in {"false", "0", "off"},
            "activityNotificationsEnabled": str(configured.get("aiActivityNotificationsEnabled", "false")).lower() in {"true", "1", "on"},
            "capabilities": {**CAPABILITIES, "research-plan": "자료 답변과 부족한 항목을 보고 추가 조사 방법과 재개 조건을 정합니다."},
            **status}


def save_ai_control_settings(payload):
    from digital_twin.infrastructure.settings import save_runtime_settings
    if not isinstance(payload, dict) or set(payload) - {"aiControlEnabled", "aiResearchKnowledgeEnabled", "aiCompanyResearchEnabled", "aiControlBudgetEnabled", "aiControlDailyTaskBudget", "aiControlDailyCallBudget", "aiObservationPromptMaxBytes", "aiTokenBudgetEnabled", "aiDailyTokenBudget", "aiActivityNotificationsEnabled"}:
        raise ValueError("지원하지 않는 중앙 AI 설정입니다.")
    if "aiObservationPromptMaxBytes" in payload and not 65536 <= int(payload["aiObservationPromptMaxBytes"]) <= 524288:
        raise ValueError("관찰 입력 한도는 64–512 KiB 범위여야 합니다.")
    for key, maximum in (("aiControlDailyTaskBudget", 200), ("aiControlDailyCallBudget", 300), ("aiDailyTokenBudget", 100_000_000)):
        if key in payload and not 0 <= int(payload[key]) <= maximum:
            raise ValueError("작업 또는 호출 한도를 확인하세요.")
    for key in ("aiControlEnabled", "aiControlBudgetEnabled", "aiResearchKnowledgeEnabled", "aiCompanyResearchEnabled", "aiTokenBudgetEnabled", "aiActivityNotificationsEnabled"):
        if key in payload and payload[key] not in {"true", "false"}:
            raise ValueError("관찰 또는 한도 사용 여부를 확인하세요.")
    save_runtime_settings(payload)
    return {"saved": True}


def review_ai_service_feedback(payload):
    from digital_twin.infrastructure.settings import runtime_settings
    from digital_twin.modules.ai_orchestration.infrastructure.mysql_brain_agenda import MySQLBrainAgendaStore
    return MySQLBrainAgendaStore(runtime_settings()).review_feedback(payload)
