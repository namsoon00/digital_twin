"""Durable independent research loop, with capabilities supplied by composition."""
from datetime import datetime, timedelta, timezone
from digital_twin.modules.ai_orchestration.domain.continuity import judgment_continuity
from ..domain.memory_reference import historical_facts
from digital_twin.modules.reasoning.contracts import EvidenceContractError, EvidenceNotReady, EvidenceReadError, ObservationEvidenceSession
from digital_twin.modules.ai_orchestration.application.retrieval import RetrievalLeaseLost, RetrievalContractFailure
from .working_retrieval import retrieve_working_evidence
from ..domain.observation_wait import retry_key, disposition, unchanged_wait
from ..domain import opinion_memory, insight_progress, retrieval_budget
from ..domain.scoped_research import has_question_assessment
from ..domain import research_repeat as repeat, execution_lanes as lanes, evidence_readiness, evidence_purpose, company_value
from digital_twin.modules.ai_orchestration.domain.planning import enabled, identity, stamp, validate_plan, observation_fingerprint
from digital_twin.modules.ai_orchestration.domain.execution_input import LANE_PROMPT_VERSION, freeze_execution_input, freeze_review_input, freeze_repair_input, PROMPT_VERSION
from digital_twin.modules.ai_orchestration.domain.insight_repair import correction_warranted
from digital_twin.modules.ai_orchestration.domain.insight_quality import local_quality, accept_review
from digital_twin.modules.ai_orchestration.domain.observation_wording import OBSERVATION_WORDING_VERSION
from digital_twin.modules.ai_orchestration.domain.budget import AIControlBudgetWait
from digital_twin.modules.ai_orchestration.domain.research_wait import AIResearchWait
from digital_twin.modules.ai_orchestration.domain.execution_resilience import AIExecutionDeferred, AIExecutionError
from digital_twin.modules.outcomes.contracts import evaluate_observation_conditions
from digital_twin.modules.ai_orchestration.domain.observation_recovery import observation_resume
from digital_twin.modules.ai_orchestration.domain.validation_diagnostic import task_failure


class AIControlService:
    def __init__(self, store, subjects, evidence, planner, researcher, research_memory, settings=None, delivery_memory=None, reviewer=None, development_memory=None, brain_memory=None, brain_waker=None, read_planner=None, evidence_waker=None, read_round_budget=None, company_memory=None, research_plan_memory=None, research_gate=None, knowledge_context=None, knowledge_refresh=None, rulebox_feedback=None, market_brain_memory=None, source_refresher=None, delivery_context=None, portfolio_reports=None, failure_diagnostic=None, daily_portfolio_report=None):
        self.store, self.subjects, self.evidence = store, subjects, evidence
        self.planner, self.researcher, self.research_memory = planner, researcher, research_memory
        self.settings = dict(settings or {})
        self.delivery_memory = delivery_memory or (lambda account, symbol: {})
        self.delivery_context = delivery_context
        self.portfolio_reports = portfolio_reports
        self.daily_portfolio_report = daily_portfolio_report
        self.reviewer = reviewer
        self.development_memory = development_memory or (lambda account, symbol: [])
        self.brain_memory = brain_memory or (lambda account, symbol, world: [])
        self.market_brain_memory = market_brain_memory
        self.brain_waker = brain_waker or (lambda subjects: None)
        self.read_planner = read_planner
        self.evidence_waker = evidence_waker or (lambda subjects: None)
        self.read_round_budget = read_round_budget or (lambda: 3)
        self.company_memory = company_memory or (lambda account, symbol, cutoff: {})
        self.research_plan_memory = research_plan_memory or self.brain_memory
        self.research_gate = research_gate or (lambda job: {"allowed": True})
        self.knowledge_context = knowledge_context
        self.knowledge_refresh = knowledge_refresh or (lambda context, packet: context)
        self.rulebox_feedback = rulebox_feedback or (lambda packet: [])
        self.source_refresher = source_refresher or (lambda job, packet: {})
        self.failure_diagnostic = failure_diagnostic or (lambda error: {})

    def run_once(self):
        preparation = []
        try:
            self.store.record_runtime_pulse()
        except Exception as error:
            diagnostic = self.failure_diagnostic(error)
            if not diagnostic.get("retryable"):
                raise
            preparation.append({"stage": "runtime-heartbeat", **diagnostic})
        if not enabled(self.settings):
            return {"status": "paused", **({"preparationFailures": preparation} if preparation else {})}
        daily_report = None
        if self.daily_portfolio_report:
            try:
                daily_report = self.daily_portfolio_report()
            except Exception as error:
                diagnostic = self.failure_diagnostic(error)
                preparation.append({"stage": "daily-portfolio-report", "errorKind": type(error).__name__,
                                    **diagnostic})
        subjects = list(self.subjects())
        for subject in subjects:
            self.store.seed(subject)
        for stage, refresh in (("brain-wake", self.brain_waker), ("evidence-wake", self.evidence_waker)):
            try:
                refresh(subjects)
            except Exception as error:
                diagnostic = self.failure_diagnostic(error)
                if not diagnostic.get("retryable"):
                    raise
                # Refresh transactions retry on a later turn. Existing leased
                # work still has to pass all mandatory evidence/memory reads.
                preparation.append({"stage": stage, **diagnostic})
        result = self.run_scheduled(subjects)
        if daily_report:
            result["dailyPortfolioReport"] = daily_report
        if preparation:
            result["preparationFailures"] = preparation
        return result

    def run_scheduled(self, subjects):
        try:
            job = self.store.claim(subjects=subjects)
        except (AIControlBudgetWait, AIExecutionDeferred) as wait:
            return wait.result()
        if not job:
            return {"status": "idle"}
        stage = "subject-check"
        try:
            if job["capability"] == "portfolio-report" and self.portfolio_reports:
                stage = "portfolio-report"
                with self.store.keep_alive(job):
                    result, children = self.portfolio_reports(job)
                    saved = self.store.complete(job, result, children)
                return {"status": "completed" if saved else "lease-lost", "taskId": job["taskId"], "capability": job["capability"]}
            current_subject = next((subject for subject in subjects
                if all(subject[key] == job[key] for key in ("accountId", "symbol", "worldId"))), None)
            if current_subject is None:
                self.store.complete(job, {"status": "retired", "reason": "subject-no-longer-observed"}, [])
                return {"status": "retired", "taskId": job["taskId"]}
            with self.store.keep_alive(job):
                if job["capability"] in lanes.OBSERVATIONS:
                    # A provider wait is not an evidence failure. Check before
                    # reading memories, preparing inputs or opening a retrieval.
                    self.store.execution_wait()
                    stage = "evidence-capture"
                    self.store.record_activity(job, "evidence-started")
                    request = {**job, "marketWorldId": current_subject.get("marketWorldId", "")}
                    question_checkpoint_allowed = (job["capability"] == "observe" and lanes.enabled(self.settings)
                                                   and self.read_planner is not None)
                    if question_checkpoint_allowed:
                        request["allowQuestionCheckpoint"] = True
                    capture = self.evidence(request)
                    session = capture if isinstance(capture, ObservationEvidenceSession) else None
                    packet = session.packet() if session else capture
                    question_only = packet.get("macroCoverage") == "public-macro-graph-not-ready"
                    if not packet.get("facts") or not packet.get("sourceSnapshotId"):
                        raise ValueError("current verified graph facts unavailable")
                    self.store.record_activity(job, "evidence-ready", factCount=len(packet["facts"]))
                    if lanes.enabled(self.settings):
                        packet = lanes.annotate(packet, job)
                    if self.settings.get("aiEvidenceReadPolicy") == evidence_readiness.VERSION:
                        packet = evidence_purpose.annotate(evidence_readiness.annotate(packet))
                        if evidence_purpose.enabled(packet):
                            from ..domain import purpose_quality
                            packet[purpose_quality.FIELD] = purpose_quality.VERSION
                        recovery = self.source_refresher(job, packet)
                        if recovery.get("status") == "lease-lost":
                            return {"status": "lease-lost", "taskId": job["taskId"]}
                        if recovery:
                            packet["dataRecovery"] = recovery
                    reviewed_memory = (self.store.reviewed_memory
                                       if callable(getattr(type(self.store), "reviewed_memory", None)) else None)
                    history = (reviewed_memory(job["accountId"], job["symbol"], job["worldId"], job["capability"]) if reviewed_memory else
                               self.store.memory(job["accountId"], job["symbol"], lanes.MARKET) if lanes.market(job)
                               else self.store.memory(job["accountId"], job["symbol"]))
                    stage = "memory-and-followup"
                    history = [row for row in history if not row.get("worldId") or row["worldId"] == job["worldId"]]
                    self.store.record_activity(job, "memory-read", memoryCount=len(history))
                    packet = company_value.annotate(packet, history)
                    from ..domain import judgment_policy
                    if self.settings.get("aiJudgmentQualityPolicy") == judgment_policy.VERSION and evidence_purpose.enabled(packet):
                        packet["judgmentQualityPolicy"] = judgment_policy.VERSION
                        from ..domain.evidence_completion import VERSION as completion_policy
                        packet["evidenceCompletionPolicy"] = completion_policy
                        from ..domain.business_insight import VERSION as business_policy
                        packet["businessInsightPolicy"] = business_policy
                        from digital_twin.modules.reasoning.contracts import CRYPTO_EVIDENCE_PROFILE
                        if (str(self.settings.get("aiCompanyResearchEnabled", "false")).lower() in {"true", "1", "on"}
                                and packet.get("profile") != CRYPTO_EVIDENCE_PROFILE):
                            from ..domain.company_research_cycle import VERSION as company_research_policy
                            packet["companyResearchPolicy"] = company_research_policy
                        packet = company_value.refresh(packet)
                    brain_reader = (self.market_brain_memory or self.brain_memory) if lanes.market(packet) else self.brain_memory
                    research = list(brain_reader(job["accountId"], job["symbol"], job["worldId"]))
                    research.extend(self.research_memory(job["accountId"], job["symbol"]))
                    company = self.company_memory(job["accountId"], job["symbol"], packet["capturedAt"])
                    if company:
                        research.append(company)
                    research.extend(row for row in self.development_memory(job["accountId"], job["symbol"])
                                    if not row.get("worldId") or row["worldId"] == job["worldId"])
                    research.extend(self.rulebox_feedback(packet))
                    if lanes.market(packet):
                        research = lanes.market_memories(research)
                    elif lanes.identified(packet):
                        research = lanes.scoped_memories(research, False)
                    packet["taskId"] = job["taskId"]
                    if job.get("evidenceWake"):
                        packet["evidenceWake"] = job["evidenceWake"]
                    packet["questionsToCheck"] = job.get("watchQuestions", [])
                    packet["lastDeliveredNotification"] = self.delivery_memory(job["accountId"], job["symbol"])
                    if self.delivery_context and packet.get("businessInsightPolicy") and lanes.market(packet):
                        from ..domain import notification_contribution
                        packet["deliveredNotificationContext"] = self.delivery_context(
                            job["accountId"], job["symbol"], packet["capturedAt"])
                        packet["notificationContributionPolicy"] = notification_contribution.POLICY
                        notification_contribution.validate_context(packet)
                    packet["followUpEvaluations"] = evaluate_observation_conditions(packet, packet["lastDeliveredNotification"],
                        (history[0] if history else {}).get("followUpEvaluations", []))
                    knowledge = self.knowledge_context(packet) if self.knowledge_context else None
                    if knowledge:
                        from ..domain.scoped_retrieval import AUTHOR_SCOPE_POLICY
                        packet["researchKnowledge"] = lanes.compact_knowledge(knowledge) if lanes.identified(packet) else knowledge
                        packet["researchExecutionPolicy"] = AUTHOR_SCOPE_POLICY
                    if session and self.read_planner and (knowledge or lanes.identified(packet)):
                        from ..domain.memory_reference import VERSION as indexed_policy
                        packet["memoryReadPolicy"] = indexed_policy
                    if (knowledge or lanes.identified(packet)) and session and self.read_planner and not lanes.market(packet):
                        from ..domain.memory_reference import VERSION as memory_policy
                        packet["memoryReadPolicy"] = memory_policy
                        from ..domain.question_assessment import VERSION as question_policy
                        packet["questionWorkPolicy"] = question_policy
                        from ..domain.question_answer import VERSION as answer_policy
                        packet["questionAnswerPolicy"] = answer_policy
                        from ..domain.research_chain import VERSION as chain_policy
                        packet["researchChainPolicy"] = chain_policy
                        if packet.get("companyResearchPolicy"):
                            from ..domain.partial_judgment import VERSION as partial_policy
                            packet["partialJudgmentPolicy"] = partial_policy
                        from ..domain.question_assessment import prepare
                        research = prepare(research, session.question_work_inventory())
                        packet["questionWorkPending"] = sorted(row["questionWorkKey"] for row in research
                            if row.get("questionWorkKey") and not row.get("questionWorkUnchanged"))
                    if packet.get("companyResearchPolicy") and session and self.read_planner:
                        from ..domain.question_purpose import VERSION as purpose_policy
                        packet["questionPurposePolicy"] = purpose_policy
                        from ..domain.opinion_memory import VERSION as opinion_policy
                        packet["opinionMemoryPolicy"] = opinion_policy
                        from ..domain.reliable_retrieval import MARKER as completion_policy
                        packet["retrievalReliabilityPolicy"] = completion_policy
                        packet[retrieval_budget.FIELD] = retrieval_budget.VERSION
                        from digital_twin.modules.reasoning.contracts import HISTORICAL_CONTEXT_BUDGET_POLICY
                        packet["historicalContextPolicy"] = HISTORICAL_CONTEXT_BUDGET_POLICY
                        if lanes.market(packet):
                            packet["reviewedQuestionContext"] = opinion_memory.question_context(research)
                            from ..domain.analyst_memory import VERSION as analyst_memory_policy
                            packet["analystMemoryPolicy"] = analyst_memory_policy
                            from ..domain.investment_meaning import VERSION as meaning_policy
                            if self.settings.get("aiInvestmentMeaningPolicy") == meaning_policy:
                                packet["investmentMeaningPolicy"] = meaning_policy
                                from ..domain import argument_quality
                                if self.settings.get("aiArgumentQualityPolicy") == argument_quality.VERSION:
                                    packet[argument_quality.FIELD] = argument_quality.VERSION
                        if not lanes.market(packet):
                            from ..domain.question_gap_retrieval import MARKER as gap_policy
                            packet["questionGapPolicy"] = gap_policy
                        if lanes.market(packet) and not packet.get("investmentMeaningPolicy"):
                            from ..domain.external_influence import VERSION as influence_policy
                            packet["externalInfluencePolicy"] = influence_policy
                            from ..domain.market_explanation import VERSION as explanation_policy
                            packet["marketExplanationPolicy"] = explanation_policy
                            from ..domain.price_investigation import VERSION as investigation_policy
                            packet["priceInvestigationPolicy"] = investigation_policy
                            from ..domain.observation_abstention import VERSION as abstention_policy
                            packet["abstentionPolicy"] = abstention_policy
                            from ..domain.price_investigation_repeat import VERSION as repeat_policy
                            packet["priceInvestigationRepeatPolicy"] = repeat_policy
                            packet["priceInvestigationSourceKey"] = lanes.material_key(packet, research, evidence_identity=session.price_investigation_source_key())
                        if lanes.market(packet) and not packet.get("investmentMeaningPolicy"):
                            packet["insightProgressPolicy"] = insight_progress.VERSION
                            packet["sourceProgressKey"] = session.progress_identity()
                    from ..domain import company_evidence_wait as company_wait
                    company_wait_key = ""
                    if (packet.get("investmentMeaningPolicy") and lanes.market(packet) and session
                            and callable(getattr(type(session), "evidence_wait_identity", None))):
                        packet["companyEvidenceInventoryKey"] = session.evidence_wait_identity()
                        company_wait_key = lanes.material_key(packet, research, evidence_identity=packet["companyEvidenceInventoryKey"])
                    from .opinion_preparation import quote_blocker
                    blocker = quote_blocker(packet)
                    if blocker:
                        state = disposition(packet, retry_key(packet, research), "data-wait", [blocker.pop("reason")])
                        state.update(blocker, quoteWaitKey=evidence_purpose.quote_wait_key(packet, research))
                        return self.complete_wait(job, packet, state, [], "awaiting-evidence")
                    fingerprint = lanes.material_key(packet, research) if lanes.market(packet) else observation_fingerprint(packet, research)
                    repeat_key = fingerprint if lanes.market(packet) else repeat.observation_key(packet, research)
                    retry_identity = retry_key(packet, research)
                    outcome_reader = getattr(self.store, "last_processing_outcome", lambda *_: {})
                    previous_outcome = outcome_reader(job["accountId"], job["symbol"], lanes.MARKET) if lanes.market(job) else outcome_reader(job["accountId"], job["symbol"])
                    if (packet.get("questionWorkPolicy") and not packet.get("questionWorkPending")
                            and previous_outcome.get("questionWorkPending")):
                        # Parking the last cohort is our bookkeeping, not new
                        # evidence for an otherwise empty paid research pass.
                        parked_key = retry_key({**packet, "questionWorkPending": previous_outcome["questionWorkPending"]}, research)
                        if unchanged_wait(previous_outcome, parked_key):
                            retry_identity = parked_key
                    same_quote_wait = (previous_outcome.get("reasonCode") == "current-quote"
                        and bool(previous_outcome.get("quoteWaitKey"))
                        and previous_outcome["quoteWaitKey"] == evidence_purpose.quote_wait_key(packet, research))
                    due_thesis_review = (previous_outcome.get("reasonCode") == "insight-source-gaps"
                        and any(row.get("reviewDue") for row in research if row.get("kind") == "business-thesis"))
                    company_waiting = ((company_wait.waiting(previous_outcome, company_wait_key)
                        or company_wait.routing_waiting(previous_outcome, company_wait_key))
                        and not any(row.get("reviewDue") for row in research if row.get("kind") == "business-thesis"))
                    if ((unchanged_wait(previous_outcome, retry_identity) or same_quote_wait or company_waiting) and not due_thesis_review
                            and not retrieval_budget.retry_allowed(previous_outcome, packet)
                            and not any(row.get("transitionVerified") for row in packet["followUpEvaluations"])):
                        return self.complete_wait(job, packet, previous_outcome, [], "unchanged-wait")
                    if (not packet.get("questionWorkPending") and (question_only or
                            (lanes.identified(packet) and not lanes.market(packet) and packet.get("questionWorkPolicy")))):
                        state = disposition(packet, retry_identity, "data-wait", ["새 원문 또는 아직 평가하지 않은 원래 연구 질문을 기다립니다."])
                        return self.complete_wait(job, packet, state, [], "unchanged-wait")
                    previous = history[0] if history else {}
                    from ..domain.price_investigation_repeat import waiting as waiting_price_sources
                    if waiting_price_sources(packet, previous, research):
                        state = disposition(packet, retry_identity, "data-wait", ["가격 변동의 원인을 설명할 새 자료가 없어 같은 원문 조사를 잠시 보류합니다."])
                        state.update(reasonCode="unchanged-price-explanation-sources", repeatPolicy="unconfirmed-price-source-wait-v1")
                        return self.complete_wait(job, packet, state, [], "unchanged-wait")
                    # A case timer requests a fresh source check (already done),
                    # not another paid review of the same question and evidence.
                    if (not any(row.get("reviewDue") for row in research if row.get("kind") == "business-thesis")
                            and (previous.get("inputFingerprint") == fingerprint or previous.get("observationRepeatKey") == repeat_key) and previous.get("observedAt")
                            and previous.get("executionPromptVersion") == (evidence_purpose.author_version(packet) if evidence_purpose.enabled(packet) else evidence_readiness.PROMPT_VERSION if evidence_readiness.enabled(packet) else LANE_PROMPT_VERSION if lanes.identified(packet) else PROMPT_VERSION)
                            and (opinion_memory.approved_result(previous) if opinion_memory.enabled(packet) else
                                 previous.get("quality", {}).get("status") in {"accepted", "observation-only"})
                            and datetime.fromisoformat(previous["observedAt"].replace("Z", "+00:00")) <= datetime.now(timezone.utc)
                            and not any(row.get("transitionVerified") for row in packet["followUpEvaluations"])):
                        due = lanes.wait_until(packet) if lanes.market(packet) else (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat().replace("+00:00", "Z")
                        child = {**self.subject(job), "capability": job["capability"], "watchQuestions": job.get("watchQuestions", []), "taskId": identity(job["taskId"], "unchanged"), "availableAt": due}
                        saved = self.store.complete(job, {"status": "unchanged", "reason": "새 근거가 없어 AI 호출을 생략했습니다.",
                            **({"dataRecovery": packet["dataRecovery"]} if packet.get("dataRecovery") else {}),
                            "resumption": observation_resume(job, packet),
                            "followUpEvaluations": packet["followUpEvaluations"]}, [child])
                        return {"status": "unchanged" if saved else "lease-lost", "taskId": job["taskId"]}
                    abstention_memory = history
                    waiting_source_packet = packet
                    waiting_source_research = research
                    company_source_cases = []
                    if company_wait_key:
                        # Eligibility needs the research owner's repeat/source
                        # state, which market memory deliberately omits. Read it
                        # before any paid work, outside the completion writer.
                        company_source_cases = list(self.research_plan_memory(job["accountId"], job["symbol"], job["worldId"]))
                    retrieval_trace = []
                    stage = "evidence-retrieval"
                    if session and self.read_planner:
                        feedback = []
                        # Read process feedback only after all unchanged-input gates.
                        # It cannot renew source identity or schedule a paid turn.
                        if (packet.get("investmentMeaningPolicy") and packet.get("memoryReadPolicy")
                                and callable(getattr(type(self.store), "review_feedback", None))):
                            try:
                                feedback = self.store.review_feedback(job["accountId"], job["symbol"], job["worldId"],
                                    job["capability"], packet["capturedAt"])
                            except Exception as error:
                                diagnostic = self.failure_diagnostic(error)
                                if not diagnostic.get("retryable"):
                                    raise
                                packet["reviewFeedbackReadFailure"] = {"stage": "review-feedback", **diagnostic}
                        read_plans = []
                        if callable(getattr(type(self.store), "retrieval_read_plans", None)):
                            try:
                                read_plans = self.store.retrieval_read_plans(job)
                            except Exception as error:
                                diagnostic = self.failure_diagnostic(error)
                                if not diagnostic.get("retryable"):
                                    raise
                                packet["readContinuationFailure"] = {"stage": "read-continuation", **diagnostic}
                        packet, history, research, retrieval_trace = retrieve_working_evidence(session, packet, history, research,
                            self.read_planner, lambda value: self.store.save_execution_input(job, value),
                            self.settings.get("aiObservationPromptMaxBytes", 256 * 1024), self.read_round_budget(),
                            record_round=lambda step: self.store.save_retrieval_round(job, step),
                            resume_read_plans=read_plans,
                            review_feedback=feedback,
                            memory_search=(lambda query, offset, limit: self.store.search_opinions(
                                job["accountId"], job["symbol"], job["worldId"], packet["capturedAt"], query, offset, limit))
                                if callable(getattr(type(self.store), "search_opinions", None)) else None)
                        if packet["retrieval"]["status"] not in {"ready", "research-ready", "assessment-ready"}:
                            blocked_by = retrieval_budget.blockage(packet)
                            missing = [item for step in retrieval_trace for item in (step.get("decision") or {}).get("missingEvidence", [])]
                            blocked = (not missing or packet["retrieval"]["status"] == "context-budget" or any(
                                read["result"].get("status") in {"context-budget", "repeated-read"} for step in retrieval_trace for read in step["reads"]))
                            state = disposition(packet, retry_identity, "retrieval-blocked" if blocked else "data-wait",
                                missing or [blocked_by.get("reason", "조회 범위 또는 호출 한도 안에서 필요한 근거를 선택하지 못했습니다.")])
                            state.update(evidence_purpose.waiting_metadata(waiting_source_packet, retrieval_trace, waiting_source_research))
                            state.update({key: value for key, value in blocked_by.items() if key != "reason"})
                            routing_wait = company_wait.routing_wait(state, retrieval_trace, company_wait_key)
                            if routing_wait:
                                state["companyRoutingWait"] = routing_wait
                            return self.complete_wait(job, packet, state, retrieval_trace)
                    if question_only and not (question_checkpoint_allowed and has_question_assessment(packet)):
                        state = disposition(packet, retry_identity, "data-wait",
                            ["원래 질문을 평가할 근거가 선택될 때까지 기업별 검토를 보류합니다."])
                        state.update(reasonCode="question-assessment-scope-missing", authorCalled=False)
                        return self.complete_wait(job, packet, state, retrieval_trace, "unchanged-wait")
                    source_progress = insight_progress.assessment(packet, previous, research)
                    if source_progress.get("skipAuthor"):
                        state = disposition(packet, retry_identity, "data-wait",
                            [row["requirement"] for row in source_progress["needs"]])
                        state.update(reasonCode="insight-source-gaps", stage="pre-author-source-progress",
                                     sourceProgress=source_progress, authorCalled=False)
                        return self.complete_wait(job, packet, state, retrieval_trace)
                    stage = "pre-author-quote-check"
                    expired_quote = evidence_purpose.expired_current_quote(packet, stamp())
                    if expired_quote:
                        state = disposition(packet, retry_identity, "data-wait", ["조회 중 시세 유효시간이 지나 새 원천 시세를 기다립니다."])
                        state.update(reasonCode="current-quote", stage="pre-author-quote-check",
                            quoteWaitKey=evidence_purpose.quote_wait_key({**waiting_source_packet, "quoteAssessment": expired_quote}, waiting_source_research))
                        return self.complete_wait(job, packet, state, retrieval_trace)
                    stage = "business-memory-refresh"
                    from ..domain.business_research import evaluate_thesis
                    from copy import deepcopy
                    business_memory = []
                    for memory in research:
                        if memory.get("kind") == "business-thesis":
                            observations = evaluate_thesis(memory, packet)
                            memory["reviewDue"] = memory.get("reviewDue", False) or observations != memory.get("observations", [])
                            memory["observations"] = observations
                            business_memory.append(deepcopy(memory))
                    packet["businessThesisMemory"] = business_memory
                    from ..domain.analyst_memory import prepare as prepare_analyst_memory
                    packet = prepare_analyst_memory(packet, research)
                    if knowledge:
                        stage = "knowledge-refresh"
                        refreshed = self.knowledge_refresh(knowledge, packet)
                        packet["researchKnowledge"] = lanes.compact_knowledge(refreshed) if lanes.identified(packet) else refreshed
                    stage = "input-freeze"
                    from ..domain import observation_abstention
                    if observation_abstention.enabled(packet):
                        packet = observation_abstention.annotate(packet)
                    envelope = freeze_execution_input(packet, history, research,
                        max_prompt_bytes=self.settings.get("aiObservationPromptMaxBytes", 256 * 1024), retrieval_trace=retrieval_trace)
                    input_id = self.store.save_execution_input(job, envelope)
                    if not input_id:
                        return {"status": "lease-lost", "taskId": job["taskId"]}
                    stage = "author-execution"
                    raw = self.planner(envelope, input_id)
                    stage = "plan-validation"
                    from .author_validation import validate_author
                    plan, raw, envelope, input_id, validation_repair = validate_author(raw, envelope, input_id,
                        self.planner, lambda value: self.store.save_execution_input(job, value))
                    result = {**plan, "input": packet, "inputFingerprint": fingerprint, "observationRepeatKey": repeat_key, "observedAt": stamp(),
                              "executionInputId": input_id, "executionPromptVersion": evidence_purpose.author_version(packet) if evidence_purpose.enabled(packet) else evidence_readiness.PROMPT_VERSION if evidence_readiness.enabled(packet) else LANE_PROMPT_VERSION if lanes.identified(packet) else PROMPT_VERSION,
                              "wordingVersion": OBSERVATION_WORDING_VERSION,
                              "memoryCoverage": envelope["memoryCoverage"],
                              "judgmentContinuity": judgment_continuity(envelope),
                              "followUpEvaluations": packet["followUpEvaluations"],
                              "resumption": observation_resume(job, packet),
                              "comparisonFacts": historical_facts(envelope["previousAnalyses"])}
                    if validation_repair:
                        result["validationRepair"] = validation_repair
                    if packet.get("dataRecovery"):
                        result["dataRecovery"] = packet["dataRecovery"]
                    feedback_research = envelope["researchResults"]
                    reconsidered = False
                    if observation_abstention.enabled(packet):
                        result["quality"] = local_quality(result)
                        from .abstention_review import reconsider
                        raw, envelope, input_id, reconsidered = reconsider(result, raw, envelope, input_id,
                            abstention_memory, lambda value: self.store.save_execution_input(job, value), self.reviewer, self.planner)
                    for verification in range(2):
                        result["quality"] = local_quality(result)
                        if result["notification"]["send"] and result["quality"]["status"] == "awaiting-review" and self.reviewer:
                            review_input = freeze_review_input(result,
                                max_prompt_bytes=envelope["promptBudgetBytes"])
                            review_id = self.store.save_execution_input(job, review_input)
                            if not review_id:
                                return {"status": "lease-lost", "taskId": job["taskId"]}
                            try:
                                result["quality"] = accept_review(result, self.reviewer(review_input, review_id), review_id)
                            except (AIControlBudgetWait, AIExecutionDeferred):
                                raise
                            except Exception as error:
                                result["quality"].update(status="rejected", errors=["독립 검토를 완료하지 못해 발송을 보류했습니다."])
                                result["quality"]["failure"] = task_failure("independent-review", error)[1]
                        if (verification or validation_repair or reconsidered or packet.get("researchScope", {}).get("mode") == "research-only"
                                or packet.get("retrieval", {}).get("status") in {"deferred", "repeated-read", "context-budget"}
                                or not correction_warranted(result)):
                            break
                        result["repair"] = {"initialInputId": input_id, "initialErrors": result["quality"]["errors"], "status": "pending"}
                        try:
                            correction = freeze_repair_input(envelope, raw, result["quality"]["errors"], input_id, result["quality"].get("review"))
                            repair_id = self.store.save_execution_input(job, correction)
                            if not repair_id:
                                return {"status": "lease-lost", "taskId": job["taskId"]}
                            result["repair"]["inputId"] = repair_id
                            repaired = validate_plan(self.planner(correction, repair_id), packet, correction["researchResults"], require_research=True, require_resolution=True)
                            result.pop("conditionValidation", None)
                            result.pop("documentaryReview", None)
                            result.update(repaired, executionInputId=repair_id, observedAt=stamp(), memoryCoverage=correction["memoryCoverage"],
                                          judgmentContinuity=judgment_continuity(correction),
                                          comparisonFacts=historical_facts(correction["previousAnalyses"]))
                            envelope = correction
                        except (AIControlBudgetWait, AIExecutionDeferred):
                            raise
                        except Exception as error:
                            result["repair"].update(status="failed", errorKind=type(error).__name__)
                            result["repair"]["failure"] = task_failure("repair", error)[1]
                            break
                    if result.get("repair", {}).get("status") == "pending":
                        result["repair"]["status"] = result["quality"]["status"]
                    from ..domain import research_review
                    if research_review.needed(result) and (result["quality"]["status"] not in {"accepted", "observation-only"}
                            or (result.get("knowledgeResearch") or {}).get("claims")
                            or (packet.get("questionEvidencePolicy") and any(row["action"] in {"answered", "dismissed"}
                                for row in result.get("caseReviews", [])))
                            or (packet.get("questionWorkPolicy") and result.get("caseReviews"))
                            or result.get("questionPurposes")):
                        stage = "research-assessment-review"
                        result["researchQuality"] = {"version": research_review.version_for(packet), "status": "rejected"}
                        try:
                            review_input = research_review.freeze(result, envelope["researchResults"], envelope["promptBudgetBytes"])
                            review_id = self.store.save_execution_input(job, review_input)
                            if not review_id:
                                return {"status": "lease-lost", "taskId": job["taskId"]}
                            result["researchQuality"] = research_review.accept(result,
                                (self.reviewer or self.planner)(review_input, review_id), review_id)
                        except (AIControlBudgetWait, AIExecutionDeferred):
                            raise
                        except Exception as error:
                            result["researchQuality"]["failure"] = task_failure(stage, error)[1]
                    if result.get("conditionValidation", {}).get("reasonCode") == "condition-baseline-unusable":
                        result["dataRecovery"] = {"status": "awaiting-next-observation", "reasonCode": "condition-baseline-unusable",
                                                  "sameSnapshotRepairSkipped": True}
                    from ..domain.argument_quality import feedback_use
                    feedback_receipt = feedback_use(result, envelope, feedback_research)
                    if feedback_receipt:
                        result["reviewFeedbackUse"] = feedback_receipt
                    if judgment_policy.enabled(packet):
                        result["judgmentLinks"] = judgment_policy.judgment_links(result)
                        from ..domain.opinion_memory import contribution
                        result["questionContributions"] = contribution(result)
                    from ..domain.scoped_research import research_disposition
                    result["processingOutcome"] = disposition(packet, retry_identity,
                        research_disposition(result) or (evidence_purpose.authored_status(result) if evidence_purpose.enabled(packet) else "data-wait" if result.get("dataRecovery") else "output-invalid" if result["quality"]["status"] == "rejected" else "ready"),
                        result["quality"].get("errors", []))
                    from ..domain.purpose_quality import wait_metadata
                    result["processingOutcome"].update(wait_metadata(result))
                    if observation_abstention.enabled(packet):
                        result["abstention"] = observation_abstention.assessment(result)
                    children = []
                    company_wait_state = company_wait.state(result, company_wait_key)
                    if company_wait_state:
                        result["processingOutcome"]["companyEvidenceWait"] = company_wait_state
                        captured_cases = {c.get("caseId"): c for row in waiting_source_research
                                          for c in [row.get("body", {}) if row.get("kind") == "research-context" else row]
                                          if c.get("kind") == "brain-case" and c.get("capability") == "research"}
                        source_cases = [c for c in company_source_cases if c.get("caseId") in captured_cases
                                        and c.get("questionContract") == captured_cases[c["caseId"]].get("questionContract")]
                        handoff = company_wait.handoff(self.subject(job), result, source_cases, stamp())
                        if handoff:
                            children.append(handoff)
                            result["processingOutcome"]["companyEvidenceWait"]["researchTaskId"] = handoff["taskId"]
                        result["processingOutcome"]["companyEvidenceWait"]["researchStatus"] = (
                            "existing-question-plan-queued" if handoff else "waiting-existing-source-opportunity")
                    if source_progress.get("needs"):
                        result["sourceProgress"] = source_progress
                        source_job = insight_progress.research_job(self.subject(job), source_progress, stamp())
                        if source_job:
                            children.append(source_job)
                    for question in result["researchQuestions"]:
                        request = next((item.get("researchRequest", {}) for item in result["workQuestions"]
                                        if item["question"] == question and item["capability"] == "research"), {})
                        children.append({**self.subject(job), "capability": "research", "priority": 5, "question": question,
                                         "researchRequest": request,
                                         "taskId": identity(job["taskId"], question), "availableAt": stamp()})
                    due = (datetime.now(timezone.utc) + timedelta(minutes=result["nextCheckMinutes"])).isoformat().replace("+00:00", "Z")
                    children.append({**self.subject(job), "capability": job["capability"], "watchQuestions": result["questions"], "taskId": identity(job["taskId"], "next"), "availableAt": due})
                elif job["capability"] == "research-plan":
                    # Operational source planning has no dependency on graph
                    # readiness, narrative novelty or notification acceptance.
                    stage = "research-planning"
                    from ..domain.research_work import freeze, legacy_prompt_version, validate_plan as validate_research_plan, needs_research_plan
                    preferred = job.get("holdingResearchCaseId")
                    memories = list(self.research_plan_memory(job["accountId"], job["symbol"], job["worldId"],
                                    **({"preferred_ids": [preferred]} if preferred else {})))
                    cases = [row for row in memories if row.get("kind") == "brain-case" and needs_research_plan(row)]
                    for row in cases:
                        repeat.initialize(row)
                        row["planDue"] = repeat.planning_due(row, stamp())
                    cases = [repeat.planning_memory(row) for row in cases]
                    from ..domain import company_evidence_wait as company_wait
                    existing_only = company_wait.PLAN_FIELD in job
                    if existing_only:
                        if not company_wait.requested(job):
                            raise ValueError("invalid company evidence planning handoff")
                        cases = [row for row in cases if row["caseId"] in job[company_wait.PLAN_FIELD]["caseIds"]]
                    gaps = job.get("researchGaps", [])[:4]
                    plan_key = identity("research-plan-material-v1", self.subject(job), legacy_prompt_version(job, cases), list(gaps),
                        [{"caseId": r["caseId"], "contract": r.get("questionContract"),
                          "sources": r.get("latestSourceAnswer", {}).get("sources", []),
                          "opportunity": r.get("sourceFollowUpOpportunity"), "route": r.get("sourceRouteOpportunity")}
                         for r in cases if r.get("planDue")])
                    last_plan = (self.store.last_processing_outcome(job["accountId"], job["symbol"], "research-plan")
                                 if callable(getattr(type(self.store), "last_processing_outcome", None)) else {})
                    if existing_only and not any(row.get("planDue") for row in cases):
                        result, children = {"status": "research-plan-obsolete", "reasonCode": "existing-source-work-not-due", "modelCalled": False}, []
                    elif last_plan.get("emptyPlanKey") == plan_key:
                        result, children = {"status": "research-plan-unchanged", "processingOutcome": {**last_plan, "modelCalled": False}}, []
                    elif (not any(row.get("planDue") for row in cases) and (cases or not gaps)
                          and not insight_progress.source_gap_request(job)):
                        result, children = {"status": "research-plan-obsolete"}, []
                    else:
                        self.store.execution_wait()
                        envelope = freeze(job, cases, gaps, self.settings.get("aiObservationPromptMaxBytes", 256 * 1024),
                                          compact=True)
                        input_id = self.store.save_execution_input(job, envelope)
                        if not input_id:
                            return {"status": "lease-lost", "taskId": job["taskId"]}
                        plan = validate_research_plan(self.planner(envelope, input_id), envelope)
                        result = {"status": "research-planned", "researchPlan": plan, "executionInputId": input_id}
                        if not plan.get("reviews") and not plan.get("questions"):
                            result["processingOutcome"] = {"emptyPlanKey": plan_key, "reasonCode": "no-actionable-research-work", "modelCalled": True}
                        children = []
                elif job["capability"] == "research":
                    stage = "research"
                    admission = self.research_gate(job)
                    result = (self.researcher({**job, "knownSourceAnswer": admission.get("knownSourceAnswer", {})})
                              if admission["allowed"] else {"status": "research-repeat-suppressed", "reason": admission["reason"]})
                    if admission.get("version"):
                        result["researchAdmission"] = {key: value for key, value in admission.items() if key != "knownSourceAnswer"}
                    children = []
                else:
                    raise ValueError("unsupported AI capability")
                stage = "completion"
                if not self.store.complete(job, result, children):
                    return {"status": "lease-lost", "taskId": job["taskId"]}
            return {"status": "completed", "taskId": job["taskId"], "capability": job["capability"]}
        except RetrievalLeaseLost:
            return {"status": "lease-lost", "taskId": job["taskId"]}
        except RetrievalContractFailure as error:
            failure_result = {"failure": error.failure}
            if "packet" in locals() and lanes.identified(packet):
                failure_result.update(input={"executionLane": packet["executionLane"]},
                    processingOutcome=disposition(packet, retry_identity, "output-invalid", [error.code]))
            saved = self.store.fail(job, error.code, terminal=True, result=failure_result)
            return {"status": saved["status"], "taskId": job["taskId"], "reason": error.code}
        except AIResearchWait as wait:
            saved = self.store.defer_research(job, wait)
            return {**wait.result(), "taskId": job["taskId"], **({} if saved else {"status": "lease-lost"})}
        except AIControlBudgetWait as wait:
            saved = self.store.defer_budget(job, wait)
            return {**wait.result(), "taskId": job["taskId"], **({} if saved else {"status": "lease-lost"})}
        except AIExecutionDeferred as wait:
            saved = self.store.defer_execution(job, wait)
            return {**wait.result(), "taskId": job["taskId"], **({} if saved else {"status": "lease-lost"})}
        except EvidenceNotReady as wait:
            saved = self.store.defer_evidence(job, wait)
            return {"status": "awaiting-evidence" if saved else "lease-lost",
                    "taskId": job["taskId"], "reason": wait.code}
        except Exception as error:
            # Persist a safe category, never raw provider/credential-bearing errors.
            reason, diagnostic = task_failure(stage, error)
            diagnostic.update(self.failure_diagnostic(error))
            if isinstance(error, EvidenceContractError) and getattr(error, "required_baseline_budget", False):
                state = disposition(packet, retry_identity, "retrieval-blocked",
                    ["필수 근거와 기억을 보존한 입력이 용량 한도를 넘어 조회를 시작하지 않았습니다."])
                state.update(reasonCode="required-input-budget", stage="baseline-admission",
                    budget=getattr(error, "budget_diagnostic", {}), modelCalled=False)
                return self.complete_wait(job, packet, state, [])
            if isinstance(error, (EvidenceContractError, EvidenceReadError, AIExecutionError)):
                reason = error.code
            if isinstance(error, (EvidenceContractError, EvidenceReadError)):
                diagnostic.update(category="evidence-read" if isinstance(error, EvidenceReadError) else "evidence-contract",
                                  reasonCode=error.code)
                if getattr(error, "budget_diagnostic", None):
                    diagnostic["budget"] = error.budget_diagnostic
            failure_result = {"failure": diagnostic}
            if getattr(error, "author_validation", None):
                failure_result["authorValidation"] = error.author_validation
            stable_failure = ("packet" in locals() and lanes.identified(packet) and "retry_identity" in locals()
                              and (diagnostic.get("category") == "validation" or isinstance(error, EvidenceContractError)
                                   or bool(getattr(error, "author_validation", None))))
            if stable_failure:
                failure_result.update(input={"executionLane": packet["executionLane"]},
                    processingOutcome=disposition(packet, retry_identity, "output-invalid", [reason]))
            saved = self.store.fail(job, reason, **({"terminal": True} if stable_failure else {}), result=failure_result)
            status = saved.get("status") if isinstance(saved, dict) else "pending"
            return {"status": "deferred" if status == "pending" else status, "taskId": job["taskId"], "reason": reason}

    @staticmethod
    def subject(job):
        return {key: job[key] for key in ("accountId", "symbol", "name", "worldId")}

    def complete_wait(self, job, packet, outcome, trace, status="awaiting-evidence"):
        # No authored judgment, case resolution, hypothesis or notification is
        # manufactured from an incomplete read. Only the leased task advances.
        if lanes.market(packet):
            outcome = {**outcome, "retryAt": lanes.wait_until(packet), "repeatPolicy": "market-material-change-only-v1"}
            if outcome.get("reasonCode") == "current-quote":
                outcome["retryAt"] = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        elif status == "unchanged-wait":
            outcome = {**outcome, "retryAt": (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat().replace("+00:00", "Z"),
                       "repeatPolicy": "source-change-only-v1"}
        result = {"status": status, "processingOutcome": outcome, "input": packet,
                  "retrievalInputIds": [row["inputId"] for row in trace],
                  "followUpEvaluations": packet.get("followUpEvaluations", []),
                  "resumption": observation_resume(job, packet)}
        if packet.get("dataRecovery"):
            result["dataRecovery"] = packet["dataRecovery"]
        child = {**self.subject(job), "capability": job["capability"], "watchQuestions": job.get("watchQuestions", []),
                 "taskId": identity(job["taskId"], "wait"), "availableAt": outcome["retryAt"]}
        children = [child]
        if status != "unchanged-wait" and outcome.get("sourceProgress"):
            source_job = insight_progress.research_job(self.subject(job), outcome["sourceProgress"], stamp())
            if source_job:
                children.append(source_job)
        elif (status != "unchanged-wait" and outcome.get("status") == "data-wait" and outcome.get("requirements")
                and outcome.get("reasonCode") != "current-quote"):
            from ..domain.research_work import PRIORITY
            children.append({**self.subject(job), "capability": "research-plan", "priority": PRIORITY,
                "taskId": identity("research-gap-v1", job["accountId"], job["symbol"], job["worldId"], outcome["retryKey"]),
                "researchGaps": list(outcome["requirements"])[:4], "availableAt": stamp()})
        saved = self.store.complete(job, result, children)
        return {"status": status if saved else "lease-lost", "taskId": job["taskId"]}
