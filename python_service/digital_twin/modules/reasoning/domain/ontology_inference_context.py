from typing import Dict, Iterable, List, Optional
from .rule_execution_proof import rule_execution_completed, rule_execution_used, compiled_execution_identity

from digital_twin.modules.outcomes.contracts import attach_abox_hypothesis_calibrations
from digital_twin.modules.model_registry.contracts import relation_lifecycle_transition_contract
from digital_twin.modules.market_data.contracts import crypto_market_positions
from digital_twin.modules.decisions.contracts import hypothesis_set_from_relation_context
from digital_twin.modules.decisions.contracts import decision_data_gaps_from_relation_context
from digital_twin.modules.market_data.contracts import number
from digital_twin.modules.reasoning.domain.ontology_decision_state import ACTION_ENVELOPE_STATUS_LABELS, CHANGE_STATE_LABELS, CONFLICT_STATE_LABELS, DATA_STATE_LABELS, DECISION_EFFECT_LABELS, REVIEW_LEVEL_LABELS, conflict_state_from_roles, data_state_from_evidence, decision_effect_from_relation, evidence_role_from_relation, review_level_for, semantic_relation_sort_key, state_payload
from digital_twin.modules.reasoning.domain.ontology_decision_assessments import decision_assessment_bundle
from digital_twin.modules.model_registry.contracts import HOLDING_TARGET_ROLE, WATCHLIST_ACTION_POLICY, WATCHLIST_ALLOWED_ACTIONS, WATCHLIST_BLOCKED_ACTIONS, WATCHLIST_TARGET_ROLE
from digital_twin.modules.reasoning.domain.ontology_observation_quality import position_observation_profiles
from digital_twin.modules.model_registry.contracts import decision_stage_from_relation
from digital_twin.modules.reasoning.domain.ontology_worlds import market_world
from digital_twin.modules.reasoning.domain.ontology_relation_reasoning import OntologyRuleMatch, build_ai_prompt_context, execution_plan_from_relation_context, position_signal_facts
from digital_twin.modules.portfolio.contracts import AccountSnapshot, PortfolioSummary, Position


TYPEDB_RELATION_CONTEXT_VERSION = "typedb-inferencebox-relation-context-v1"
GRAPH_STORE_RELATION_CONTEXT_VERSION = "graph-store-inferencebox-relation-context-v1"


def _decision_gap_payload(gap: object) -> Dict[str, object]:
    details = dict(getattr(gap, "details", {}) or {})
    return {
        "key": str(getattr(gap, "code", "") or "missing"),
        "label": str(getattr(gap, "label", "") or ""),
        "status": str(getattr(gap, "state", "") or "missing"),
        "effect": str(getattr(gap, "effect", "") or ""),
        "source": str(getattr(gap, "source", "") or ""),
        "expectedAt": str(getattr(gap, "expected_at", "") or ""),
        "blocking": bool(getattr(gap, "blocking", False)),
        "decisionImpact": str(
            getattr(gap, "decision_impact", "") or "advisory"
        ),
        "requiredByRuleIds": list(
            getattr(gap, "required_by_rule_ids", ()) or ()
        ),
        "details": details,
    }


def _apply_decision_missing_data_boundary(
    facts: Dict[str, object],
    action_envelope: Dict[str, object],
    assessment_bundle: Dict[str, object],
) -> List[object]:
    """Keep operational gaps out of hypothesis and AI decision inputs."""

    raw_missing = list(facts.get("missingData") or [])
    opinion = (
        assessment_bundle.get("investmentOpinion")
        if isinstance(assessment_bundle.get("investmentOpinion"), dict)
        else {}
    )
    selected_rule_id = str(
        opinion.get("selectedRuleId")
        or action_envelope.get("selectedRuleId")
        or ""
    ).strip()
    classified = decision_data_gaps_from_relation_context(
        {"facts": facts},
        selected_rule_id=selected_rule_id,
    )
    facts["operationalMissingData"] = raw_missing
    facts["missingData"] = [
        _decision_gap_payload(gap)
        for gap in classified
        if str(getattr(gap, "decision_impact", "") or "")
        != "not-applicable"
    ]
    return raw_missing

META_INFERENCE_RELATION_TYPES = {
    "EXPLAINED_BY_TRACE",
    "HAS_INFERENCE_TIMELINE",
    "HAS_INFERENCE_TRACE",
    "HAS_SIGNAL_CONFLICT",
    "HAS_WHY_NOW",
    "TRIGGERED_INFERENCE",
}

EVIDENCE_DOMAIN_TOKENS = {
    "position": {"holding", "loss", "profit", "pnl", "position", "rebalance", "concentration"},
    "trend": {"breakdown", "breakout", "ma5", "ma20", "ma60", "recovery", "support", "trend"},
    "flow": {"flow", "investor", "orderbook", "smart-money", "trade-strength", "volume"},
    "news": {"disclosure", "event", "filing", "news", "research"},
    "macro": {"crypto", "fx", "macro", "rate", "regime"},
    "valuation": {"fair-value", "margin-of-safety", "multiple", "per", "valuation"},
    "execution": {"capacity", "execution", "liquidity", "slippage"},
    "portfolio": {"allocation", "concentration", "exposure", "factor", "portfolio", "rebalance"},
    "temporal": {"episode", "timeline", "temporal", "transition"},
    "data-quality": {"conflict", "coverage", "data-quality", "freshness", "missing", "stale"},
}

FIELD_EVIDENCE_DOMAINS = {
    "profitLossRate": {"position"},
    "positionWeight": {"position", "portfolio"},
    "positionAccountWeight": {"position", "portfolio"},
    "quantity": {"position", "execution"},
    "sellableQuantity": {"position", "execution"},
    "priceChangeRate": {"trend"},
    "changeRate": {"trend"},
    "ma5Distance": {"trend"},
    "ma20Distance": {"trend"},
    "ma60Distance": {"trend"},
    "ma20Slope": {"trend"},
    "ma60Slope": {"trend"},
    "trendCurve": {"trend"},
    "volume": {"flow"},
    "volumeRatio": {"flow"},
    "tradeStrength": {"flow"},
    "bidAskImbalance": {"flow", "execution"},
    "smartMoneyNetVolume": {"flow"},
    "directNewsCount": {"news"},
    "usdKrwRate": {"macro"},
    "us10yRate": {"macro"},
    "us2yRate": {"macro"},
    "btcChange24h": {"macro"},
    "btcChange7d": {"macro"},
    "valuationFairValue": {"valuation"},
    "marginOfSafetyPct": {"valuation"},
}


def ontology_projection_from_metadata(metadata: Dict[str, object]) -> Dict[str, object]:
    metadata = metadata if isinstance(metadata, dict) else {}
    ontology = metadata.get("ontology") if isinstance(metadata.get("ontology"), dict) else {}
    preferred = str(ontology.get("activeGraphStore") or "").strip()
    candidates = []
    if preferred:
        candidates.append(ontology.get(preferred))
    candidates.extend([
        ontology.get("projection"),
        ontology.get("typedb"),
    ])
    for candidate in candidates:
        if isinstance(candidate, dict) and candidate:
            return candidate
    return {}


def inferencebox_from_snapshot(snapshot: AccountSnapshot) -> Dict[str, object]:
    metadata = snapshot.metadata if isinstance(snapshot.metadata, dict) else {}
    projection = ontology_projection_from_metadata(metadata)
    if not isinstance(projection, dict):
        return {}
    inference = projection.get("inferenceBox") if isinstance(projection.get("inferenceBox"), dict) else {}
    if isinstance(inference, dict) and inference:
        inference = dict(inference)
        inference.setdefault("graphStore", projection.get("graphStore") or "")
    return dict(inference or {}) if isinstance(inference, dict) else {}


def relation_contexts_from_snapshot(
    snapshot: AccountSnapshot,
    settings: Optional[Dict[str, object]] = None,
    include_crypto_market_subjects: bool = False,
    target_symbols: Optional[Iterable[str]] = None,
) -> Dict[str, Dict[str, object]]:
    inferencebox = inferencebox_from_snapshot(snapshot)
    if not inferencebox:
        return {}
    positions = [
        item
        for item in list(snapshot.positions or []) + list(snapshot.watchlist or [])
        if getattr(item, "symbol", "") and not item.is_cash()
    ]
    if include_crypto_market_subjects:
        known_symbols = {str(item.symbol or "").upper().strip() for item in positions}
        positions.extend([
            item for item in crypto_market_positions(snapshot.external_signals)
            if str(item.symbol or "").upper().strip() not in known_symbols
        ])
    result: Dict[str, Dict[str, object]] = {}
    lifecycle_by_symbol = (
        snapshot.metadata.get("hypothesisLifecycle", {}).get("bySymbol", {})
        if isinstance(snapshot.metadata, dict)
        and isinstance(snapshot.metadata.get("hypothesisLifecycle"), dict)
        else {}
    )
    account_context = (
        snapshot.metadata.get("accountContext")
        if isinstance(snapshot.metadata, dict)
        and isinstance(snapshot.metadata.get("accountContext"), dict)
        else {}
    )
    holding_symbols = {str(item.symbol or "").upper() for item in snapshot.positions or [] if getattr(item, "symbol", "") and not item.is_cash()}
    selected_symbols = {str(item or "").upper().strip() for item in target_symbols or [] if str(item or "").strip()}
    for position in positions:
        symbol = str(position.symbol or "").upper().strip()
        if not symbol or symbol in result or (selected_symbols and symbol not in selected_symbols):
            continue
        source = "holding" if symbol in holding_symbols else "watchlist"
        context = relation_context_from_inferencebox(
            position,
            snapshot.portfolio,
            inferencebox,
            external_signals=snapshot.external_signals,
            settings=settings,
            source=source,
            account_id=snapshot.account_id,
            portfolio_world_id=str(inferencebox.get("worldId") or ""),
            hypothesis_lifecycle=(
                lifecycle_by_symbol.get(symbol)
                if isinstance(lifecycle_by_symbol.get(symbol), dict)
                else {}
            ),
            account_context=account_context,
        )
        if not context:
            context = relation_lifecycle_context_from_inferencebox(
                position,
                snapshot.portfolio,
                inferencebox,
                external_signals=snapshot.external_signals,
                settings=settings,
                source=source,
                account_id=snapshot.account_id,
                portfolio_world_id=str(inferencebox.get("worldId") or ""),
                hypothesis_lifecycle=(
                    lifecycle_by_symbol.get(symbol)
                    if isinstance(lifecycle_by_symbol.get(symbol), dict)
                    else {}
                ),
                account_context=account_context,
            )
        if context:
            context["modelEvidenceObservations"] = dict((inferencebox.get("modelEvidenceObservations") or {}).get(symbol) or {})
            wait = (inferencebox.get("entryWaitEvaluations") or {}).get(symbol)
            if wait:
                context["entryWaitEvaluation"] = dict(wait)
            result[symbol] = context
    return result


def relation_lifecycle_context_from_inferencebox(
    position: Position,
    portfolio: PortfolioSummary,
    inferencebox: Dict[str, object],
    external_signals: Optional[Dict[str, object]] = None,
    settings: Optional[Dict[str, object]] = None,
    source: str = "",
    account_id: str = "",
    portfolio_world_id: str = "",
    hypothesis_lifecycle: Optional[Dict[str, object]] = None,
    account_context: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Keep a verified relation disappearance visible without inventing a rule.

    This context is emitted only from a healthy TypeDB generation and a
    current-cycle lifecycle transition. It is an audit/delivery observation,
    not an investment decision fallback.
    """

    symbol = str(position.symbol or "").upper().strip()
    lifecycle = dict(hypothesis_lifecycle or {})
    transition = relation_lifecycle_transition_contract(lifecycle)
    wait = (inferencebox.get("entryWaitEvaluations") or {}).get(symbol)
    if not symbol or (not wait and not (transition.get("material") or transition.get("deliverable"))):
        return {}
    if str(inferencebox.get("status") or "").lower() not in ({"ok", "empty"} if wait else {"ok"}):
        return {}
    if not rule_execution_used(inferencebox) and not (wait and rule_execution_completed(inferencebox)):
        return {}
    if not bool(inferencebox.get("generationAligned")):
        return {}
    targets = {
        str(item or "").upper().strip()
        for item in inferencebox.get("targetSymbols") or []
        if str(item or "").strip()
    }
    if symbol not in targets:
        return {}

    facts = position_signal_facts(
        position_with_source(position, source),
        portfolio,
        external_signals or {},
        account_context=account_context or {},
        settings=settings or {},
    )
    source_name = inferencebox_source_name(inferencebox)
    generation_id = str(inferencebox.get("inferenceGenerationId") or "")
    source_abox_snapshot_id = str(inferencebox.get("sourceAboxSnapshotId") or "")
    market_world_id = market_world(facts.get("market") or position.market or "global").world_id
    label = str(transition.get("changeLabel") or ("매수 대기 조건 확인" if wait else "관계 변화 확인"))
    data_state = "partial" if transition.get("changeKind") == "data-unavailable" else "sufficient"
    action_envelope = {
        "status": "NO_ELIGIBLE_THESIS",
        "preferredAction": "NO_ACTION",
        "investmentViewAction": "",
        "executionAction": "NO_ACTION",
        "investmentJudgementAvailable": False,
        "judgementBlocked": False,
        "decisionDisposition": "observe",
        "dataReadiness": {"state": data_state, "judgementBlocked": False},
    }
    decision = {
        "basis": source_name,
        "label": label,
        "notificationSeverity": "WATCH",
        "candidateAction": "NO_ACTION",
        "primaryAction": "NO_ACTION",
        "decisionEffect": "observe",
        "selectedRuleId": "",
        "actionEnvelope": action_envelope,
    }
    observation_profiles = position_observation_profiles(
        position,
        {
            "settings": settings or {},
            "asOf": str(inferencebox.get("inferenceGenerationAt") or ""),
        },
    )
    return {
        "engineVersion": relation_context_version(source_name),
        "source": source_name,
        "graphStore": str(inferencebox.get("graphStore") or "typedb"),
        "graphStoreUsed": True,
        "fallbackUsed": False,
        "nativeTypeDbReasoningUsed": bool(inferencebox.get("nativeTypeDbReasoningUsed")),
        "inferenceStatus": "ok",
        "subject": {
            "symbol": facts.get("symbol"),
            "name": facts.get("name"),
            "market": facts.get("market"),
            "sector": facts.get("sector"),
        },
        "facts": facts,
        "observationProfiles": observation_profiles,
        "matchedRules": [],
        "activeRules": [],
        "referenceRules": [],
        "missingData": [],
        "dominantSignals": [label],
        "reviewLevel": "check",
        "dataState": data_state,
        "changeState": "changed",
        "conflictState": "context-only",
        "decisionState": {
            "reviewLevel": "check",
            "dataState": data_state,
            "changeState": "changed",
            "conflictState": "context-only",
            "validationState": "lifecycle-observation",
        },
        "actionEnvelope": action_envelope,
        "decision": decision,
        "executionPlan": {
            "primaryAction": "NO_ACTION",
            "notificationSeverity": "WATCH",
            "status": "observe",
        },
        "assessmentBundle": {},
        "investmentBrain": {"hypothesisSet": {"hypotheses": []}},
        "hypothesisSet": {"hypotheses": []},
        "hypothesisLifecycle": lifecycle,
        "relationLifecycleTransition": transition,
        "relationLifecycleOnly": True,
        "inferenceGenerationId": generation_id,
        "inferenceGenerationAt": str(inferencebox.get("inferenceGenerationAt") or ""),
        "sourceAboxSnapshotId": source_abox_snapshot_id,
        "activeAboxSnapshotId": str(inferencebox.get("activeAboxSnapshotId") or ""),
        "generationAligned": True,
        "worldId": str(inferencebox.get("worldId") or ""),
        "accountId": str(account_id or facts.get("accountId") or ""),
        "portfolioWorldId": str(portfolio_world_id or ""),
        "marketWorldId": market_world_id,
        "targetRole": "watchlist" if source == "watchlist" else "holding",
        "allowedActions": [],
        "blockedActions": [],
        "graphStoreInference": {
            **compiled_execution_identity(inferencebox),
            "graphStore": str(inferencebox.get("graphStore") or "typedb"),
            "sourceAboxSnapshotId": source_abox_snapshot_id,
            "inferenceGenerationId": generation_id,
            "inferenceGenerationAt": str(inferencebox.get("inferenceGenerationAt") or ""),
            "relations": [],
            "traces": [],
        },
        "promptContext": {
            "subject": {
                "symbol": facts.get("symbol"),
                "name": facts.get("name"),
                "market": facts.get("market"),
            },
            "hypothesisLifecycle": lifecycle,
            "relationLifecycleTransition": transition,
            "actionEnvelope": action_envelope,
        },
    }


def portfolio_relation_context_from_snapshot(
    snapshot: AccountSnapshot,
) -> Dict[str, object]:
    """Build a graph-backed context for first-class portfolio RuleBox output."""

    inferencebox = inferencebox_from_snapshot(snapshot)
    if not inferencebox or str(inferencebox.get("status") or "").lower() not in {"ok", "partial", ""}:
        return {}
    if str(inferencebox.get("graphStore") or "").lower() == "typedb" and not bool(
        inferencebox.get("nativeTypeDbReasoningUsed")
    ):
        return {}
    if inferencebox.get("graphStore") == "compiled-rulebox" and not rule_execution_completed(inferencebox):
        return {}
    relations = [
        dict(item)
        for item in inferencebox.get("relations") or []
        if isinstance(item, dict)
        and (
            str(item.get("source") or "").lower().startswith("portfolio:")
            or str(item.get("ruleId") or "").startswith("graph.portfolio.")
        )
    ]
    rule_ids = {
        str(item.get("ruleId") or "").strip()
        for item in relations
        if str(item.get("ruleId") or "").strip()
    }
    traces = [
        dict(item)
        for item in inferencebox.get("traces") or []
        if isinstance(item, dict) and str(item.get("ruleId") or "").strip() in rule_ids
    ]
    source_name = inferencebox_source_name(inferencebox)
    matches = matches_from_inference(
        relations,
        traces,
        facts={"accountId": snapshot.account_id, "positionRole": "portfolio"},
        source_name=source_name,
        context_version=relation_context_version(source_name),
    )
    active = [item for item in matches if item.matched and not item.reference_only]
    if not active:
        return {}
    review_order = {"normal": 0, "observe": 1, "check": 2, "act": 3, "immediate": 4, "blocked": -1}
    lead = max(active, key=lambda item: review_order.get(item.review_level, 0))
    data_state = "sufficient" if all(item.data_state == "sufficient" for item in active) else "partial"
    decision_state = state_payload(lead.review_level, data_state, "new-condition", "context-only")
    active_rules = [item.to_dict() for item in active]
    decision = {
        "basis": source_name,
        "label": lead.decision_label or "포트폴리오 리밸런싱 점검",
        "action": lead.candidate_action or lead.primary_action or "HOLD",
        "actionLabel": lead.candidate_action_label or lead.primary_action_label or "조건 확인",
        "actionGroup": lead.action_group or "rebalance",
        "actionLevel": lead.action_level or "review",
        "decisionStage": lead.decision_stage or "REBALANCE_REVIEW",
        "reviewLevel": lead.review_level,
        "dataState": data_state,
        "notificationSeverity": lead.notification_severity or "WATCH",
    }
    return {
        "engineVersion": relation_context_version(source_name),
        "source": source_name,
        "graphStore": str(inferencebox.get("graphStore") or "typedb"),
        "graphStoreUsed": True,
        "fallbackUsed": False,
        "nativeTypeDbReasoningUsed": bool(inferencebox.get("nativeTypeDbReasoningUsed")),
        "subject": {"kind": "portfolio", "id": "portfolio:" + snapshot.account_id, "name": "포트폴리오"},
        "facts": {
            "accountId": snapshot.account_id,
            "portfolioTotal": snapshot.portfolio.total,
            "invested": snapshot.portfolio.invested,
            "cash": snapshot.portfolio.cash,
            "concentrationPct": snapshot.portfolio.concentration,
            "valuationSnapshotId": snapshot.portfolio.valuation_snapshot_id,
            "valuationBasis": snapshot.portfolio.valuation_basis or "legacy-unknown",
            "brokerGrossTotal": snapshot.portfolio.broker_gross_total,
            "brokerNetTotal": snapshot.portfolio.broker_net_total,
            "markToMarketTotal": snapshot.portfolio.mark_to_market_total,
        },
        "matchedRules": [item.to_dict() for item in matches if item.matched],
        "activeRules": active_rules,
        "referenceRules": [item.to_dict() for item in matches if item.reference_only],
        "dominantSignals": [item.label for item in active[:3]],
        "reviewLevel": decision_state["reviewLevel"],
        "reviewLevelLabel": decision_state["reviewLevelLabel"],
        "dataState": decision_state["dataState"],
        "dataStateLabel": decision_state["dataStateLabel"],
        "changeState": decision_state["changeState"],
        "changeStateLabel": decision_state["changeStateLabel"],
        "conflictState": decision_state["conflictState"],
        "conflictStateLabel": decision_state["conflictStateLabel"],
        "decisionState": decision_state,
        "decision": decision,
        "executionPlan": {
            "notificationCategory": "portfolioShift",
            "notificationSeverity": decision["notificationSeverity"],
            "candidateAction": decision["action"],
            "nextChecks": list(dict.fromkeys(
                check
                for item in active
                for check in item.next_checks
                if str(check or "").strip()
            ))[:8],
        },
        "promptContext": {
            "promptId": "portfolioRebalance",
            "subject": {"kind": "portfolio", "accountId": snapshot.account_id},
            "facts": {
                "portfolioTotal": snapshot.portfolio.total,
                "invested": snapshot.portfolio.invested,
                "cash": snapshot.portfolio.cash,
                "concentrationPct": snapshot.portfolio.concentration,
                "valuationSnapshotId": snapshot.portfolio.valuation_snapshot_id,
                "valuationBasis": snapshot.portfolio.valuation_basis or "legacy-unknown",
                "brokerGrossTotal": snapshot.portfolio.broker_gross_total,
                "brokerNetTotal": snapshot.portfolio.broker_net_total,
                "markToMarketTotal": snapshot.portfolio.mark_to_market_total,
            },
            "activeRules": active_rules,
        },
        "inferenceGenerationId": str(inferencebox.get("inferenceGenerationId") or ""),
        "inferenceGenerationAt": str(inferencebox.get("inferenceGenerationAt") or ""),
        "sourceAboxSnapshotId": str(inferencebox.get("sourceAboxSnapshotId") or ""),
        "activeAboxSnapshotId": str(inferencebox.get("activeAboxSnapshotId") or ""),
        "generationAligned": bool(inferencebox.get("generationAligned")),
        "worldId": str(inferencebox.get("worldId") or ""),
        "accountId": snapshot.account_id,
        "graphStoreInference": {
            **compiled_execution_identity(inferencebox),
            "source": source_name,
            "graphStore": str(inferencebox.get("graphStore") or "typedb"),
            "relations": relations,
            "traces": traces,
            "inferenceGenerationId": inferencebox.get("inferenceGenerationId"),
        },
    }


def relation_context_from_inferencebox(
    position: Position,
    portfolio: PortfolioSummary,
    inferencebox: Dict[str, object],
    external_signals: Optional[Dict[str, object]] = None,
    settings: Optional[Dict[str, object]] = None,
    source: str = "",
    prompt_id: str = "holdingTiming",
    account_id: str = "",
    portfolio_world_id: str = "",
    market_world_id: str = "",
    hypothesis_lifecycle: Optional[Dict[str, object]] = None,
    account_context: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    symbol = str(position.symbol or "").upper().strip()
    if not symbol or not isinstance(inferencebox, dict):
        return {}
    if str(inferencebox.get("status") or "").lower() not in {"ok", "partial", ""}:
        return {}
    graph_store = str(inferencebox.get("graphStore") or "").strip() or "graph-store"
    if graph_store == "compiled-rulebox" and not rule_execution_completed(inferencebox):
        return {}
    if graph_store.lower() == "typedb" and not bool(inferencebox.get("nativeTypeDbReasoningUsed")):
        return {}
    if not bool(inferencebox.get("nativeTypeDbReasoningUsed")) and not inferencebox.get("relations") and not inferencebox.get("traces"):
        return {}
    source_name = inferencebox_source_name(inferencebox)
    shared_root = (
        inferencebox.get("sharedInstrumentInference")
        if isinstance(inferencebox.get("sharedInstrumentInference"), dict)
        else {}
    )
    shared_symbols = shared_root.get("symbols") if isinstance(shared_root.get("symbols"), dict) else {}
    shared_inference = (
        dict(shared_symbols.get(symbol) or {})
        if isinstance(shared_symbols.get(symbol), dict)
        else {}
    )
    context_version = relation_context_version(source_name)
    relations = symbol_inference_relations(symbol, inferencebox.get("relations") or [])
    traces = symbol_inference_traces(symbol, inferencebox.get("traces") or [])
    if not relations and not traces:
        return {}
    facts = position_signal_facts(
        position_with_source(position, source),
        portfolio,
        external_signals or {},
        account_context=account_context or {},
        settings=settings or {},
    )
    observation_profiles = position_observation_profiles(
        position,
        {
            "settings": settings or {},
            "asOf": str(inferencebox.get("inferenceGenerationAt") or ""),
        },
    )
    resolved_account_id = str(account_id or facts.get("accountId") or "").strip()
    resolved_portfolio_world_id = str(portfolio_world_id or inferencebox.get("worldId") or "").strip()
    if not resolved_portfolio_world_id.lower().startswith("portfolio:"):
        resolved_portfolio_world_id = ""
    resolved_market_world_id = str(market_world_id or "").strip() or market_world(
        facts.get("market") or position.market or "global"
    ).world_id
    matches = matches_from_inference(relations, traces, facts=facts, source_name=source_name, context_version=context_version)
    if not matches and not any(t.get('managementResolution') for t in traces):
        return {}
    assessment_bundle = decision_assessment_bundle(matches, relations)
    decision = decision_from_inference(
        facts,
        matches,
        relations,
        traces,
        source_name=source_name,
        assessment_bundle=assessment_bundle,
    )
    action_envelope = decision.get("actionEnvelope") if isinstance(decision.get("actionEnvelope"), dict) else {}
    operational_missing_data = _apply_decision_missing_data_boundary(
        facts,
        action_envelope,
        assessment_bundle,
    )
    execution_plan = execution_plan_from_relation_context(facts, decision, matches)
    prompt_context = build_ai_prompt_context(prompt_id, facts, matches, settings or {}, execution_plan)
    active_matches = [item for item in matches if item.matched and not item.reference_only]
    evidence_state = aggregate_evidence_state(active_matches or matches)
    evidence_subgraph = evidence_subgraph_packet(position, facts, matches, relations, traces)
    why_now = why_now_packet(facts, active_matches, decision, relations, traces, inferencebox)
    signal_conflicts = signal_conflict_packet(facts, active_matches, relations)
    data_state = str((action_envelope.get("dataReadiness") or {}).get("dataState") or evidence_state.get("dataState") or "partial")
    review_level = (
        "blocked"
        if decision.get("judgementBlocked")
        else review_level_for(decision.get("actionLevel"), data_state)
    )
    decision_state = state_payload(
        review_level,
        data_state,
        str(why_now.get("changeState") or "unchanged"),
        str(signal_conflicts.get("conflictState") or "context-only"),
    )
    decision.update(decision_state)
    inference_timeline = inference_timeline_packet(facts, active_matches, decision, inferencebox)
    investment_brain = hypothesis_set_from_relation_context({
        "subject": {
            "symbol": facts.get("symbol"),
            "name": facts.get("name"),
            "market": facts.get("market"),
            "sector": facts.get("sector"),
        },
        "facts": facts,
        "activeRules": [item.to_dict() for item in active_matches],
        "matchedRules": [item.to_dict() for item in matches if item.matched],
        "missingData": list(facts.get("missingData") or []),
        "signalConflicts": signal_conflicts,
        "inferenceGenerationId": str(inferencebox.get("inferenceGenerationId") or ""),
        "accountId": resolved_account_id,
        "portfolioWorldId": resolved_portfolio_world_id,
        "marketWorldId": resolved_market_world_id,
        "marketId": facts.get("market") or position.market or "",
        "graphStoreInference": {
            **compiled_execution_identity(inferencebox),
            "relations": relations,
            "traces": traces,
        },
        "hypothesisPolicy": {
            "minimumIndependentEvidenceFamilies": (
                (settings or {}).get("investmentBrainMinimumIndependentEvidenceFamilies") or 1
            ),
            "maximumComparisonCount": (settings or {}).get("investmentBrainMaximumHypothesisCount") or 4,
        },
    })
    investment_brain = attach_abox_hypothesis_calibrations(
        investment_brain,
        inferencebox.get("hypothesisCalibration") if isinstance(inferencebox.get("hypothesisCalibration"), dict) else {},
        subject_symbol=symbol,
        inference_generation_id=str(inferencebox.get("inferenceGenerationId") or ""),
        inference_generation_at=str(inferencebox.get("inferenceGenerationAt") or ""),
        source_abox_snapshot_id=str(inferencebox.get("sourceAboxSnapshotId") or ""),
        generation_aligned=bool(inferencebox.get("generationAligned")),
    )
    if isinstance(prompt_context, dict):
        prompt_context["evidenceSubgraph"] = evidence_subgraph
        prompt_context["evidenceState"] = evidence_state
        prompt_context["decisionState"] = decision_state
        prompt_context["whyNow"] = why_now
        prompt_context["signalConflicts"] = signal_conflicts
        prompt_context["actionEnvelope"] = action_envelope
        prompt_context["assessmentBundle"] = assessment_bundle
        prompt_context["inferenceTimeline"] = inference_timeline
        prompt_context["investmentBrain"] = investment_brain
        prompt_context["hypothesisSet"] = investment_brain.get("hypothesisSet") or {}
        prompt_context["hypothesisCalibration"] = investment_brain.get("hypothesisCalibration") or {}
        prompt_context["researchPlan"] = investment_brain.get("researchPlan") or {}
        if shared_inference:
            prompt_context["sharedInstrumentInference"] = shared_inference
        if hypothesis_lifecycle:
            prompt_context["hypothesisLifecycle"] = dict(hypothesis_lifecycle)
    return {
        "engineVersion": context_version,
        "source": source_name,
        "graphStore": graph_store,
        "graphStoreUsed": True,
        "fallbackUsed": False,
        "nativeTypeDbReasoningUsed": bool(inferencebox.get("nativeTypeDbReasoningUsed")),
        "typedbBootstrapReasoningUsed": bool(inferencebox.get("typedbBootstrapReasoningUsed")),
        "inferenceStatus": str(inferencebox.get("status") or ""),
        "subject": {
            "symbol": facts.get("symbol"),
            "name": facts.get("name"),
            "market": facts.get("market"),
            "sector": facts.get("sector"),
        },
        "facts": facts,
        "observationProfiles": observation_profiles,
        "matchedRules": [item.to_dict() for item in matches if item.matched],
        "activeRules": [item.to_dict() for item in active_matches],
        "referenceRules": [item.to_dict() for item in matches if item.reference_only],
        "missingData": list(facts.get("missingData") or []),
        "operationalMissingData": operational_missing_data,
        "dominantSignals": [item.label for item in active_matches[:3]],
        "reviewLevel": decision_state["reviewLevel"],
        "reviewLevelLabel": decision_state["reviewLevelLabel"],
        "dataState": decision_state["dataState"],
        "dataStateLabel": decision_state["dataStateLabel"],
        "changeState": decision_state["changeState"],
        "changeStateLabel": decision_state["changeStateLabel"],
        "conflictState": decision_state["conflictState"],
        "conflictStateLabel": decision_state["conflictStateLabel"],
        "decisionState": decision_state,
        "evidenceState": evidence_state,
        "whyNow": why_now,
        "signalConflicts": signal_conflicts,
        "actionEnvelope": action_envelope,
        "assessmentBundle": assessment_bundle,
        "inferenceTimeline": inference_timeline,
        "investmentBrain": investment_brain,
        "hypothesisSet": investment_brain.get("hypothesisSet") or {},
        "hypothesisCalibration": investment_brain.get("hypothesisCalibration") or {},
        "researchPlan": investment_brain.get("researchPlan") or {},
        "hypothesisLifecycle": dict(hypothesis_lifecycle or {}),
        "hypothesisTemplates": investment_brain.get("hypothesisTemplates") or [],
        "sharedInstrumentInference": shared_inference,
        "selfQuestions": investment_brain.get("selfQuestions") or [],
        "epistemicState": investment_brain.get("epistemicState") or {},
        "inferenceGenerationId": str(inferencebox.get("inferenceGenerationId") or ""),
        "inferenceGenerationAt": str(inferencebox.get("inferenceGenerationAt") or ""),
        "sourceAboxSnapshotId": str(inferencebox.get("sourceAboxSnapshotId") or ""),
        "activeAboxSnapshotId": str(inferencebox.get("activeAboxSnapshotId") or ""),
        "generationAligned": bool(inferencebox.get("generationAligned")),
        "worldId": str(inferencebox.get("worldId") or ""),
        "accountId": resolved_account_id,
        "portfolioWorldId": resolved_portfolio_world_id,
        "marketWorldId": resolved_market_world_id,
        "ruleboxRulesHash": str(inferencebox.get("ruleboxRulesHash") or ""),
        "ruleboxShortHash": str(inferencebox.get("ruleboxShortHash") or ""),
        "ruleboxRuleCount": inferencebox.get("ruleboxRuleCount"),
        "ruleboxConditionCount": inferencebox.get("ruleboxConditionCount"),
        "ruleboxDerivationCount": inferencebox.get("ruleboxDerivationCount"),
        "targetRole": decision.get("targetRole"),
        "actionPolicy": decision.get("actionPolicy"),
        "allowedActions": decision.get("allowedActions") or [],
        "blockedActions": decision.get("blockedActions") or [],
        "decision": decision,
        "executionPlan": execution_plan,
        "evidenceSubgraph": evidence_subgraph,
        "promptContext": prompt_context,
        "graphStoreInference": {
            **compiled_execution_identity(inferencebox),
            "source": source_name,
            "graphStore": graph_store,
            "relations": relations,
            "traces": traces,
            "entityCount": inferencebox.get("entityCount"),
            "relationCount": inferencebox.get("relationCount"),
            "traceCount": inferencebox.get("traceCount"),
            "nativeRelationCount": inferencebox.get("nativeRelationCount"),
            "inferenceGenerationId": inferencebox.get("inferenceGenerationId"),
            "inferenceGenerationAt": inferencebox.get("inferenceGenerationAt"),
            "sourceAboxSnapshotId": inferencebox.get("sourceAboxSnapshotId"),
            "activeAboxSnapshotId": inferencebox.get("activeAboxSnapshotId"),
            "generationAligned": bool(inferencebox.get("generationAligned")),
            "worldId": inferencebox.get("worldId"),
            "marketWorldId": resolved_market_world_id,
            "ruleboxRulesHash": inferencebox.get("ruleboxRulesHash"),
            "ruleboxRuleCount": inferencebox.get("ruleboxRuleCount"),
            "hypothesisCalibration": investment_brain.get("hypothesisCalibration") or {},
            "sharedInstrumentInference": shared_inference,
        },
        "typedbInference": {
            "source": source_name,
            "graphStore": graph_store,
            "reasoningMode": str(inferencebox.get("reasoningMode") or ""),
            "relations": relations,
            "traces": traces,
            "entityCount": inferencebox.get("entityCount"),
            "relationCount": inferencebox.get("relationCount"),
            "traceCount": inferencebox.get("traceCount"),
            "nativeRelationCount": inferencebox.get("nativeRelationCount"),
            "inferenceGenerationId": inferencebox.get("inferenceGenerationId"),
            "inferenceGenerationAt": inferencebox.get("inferenceGenerationAt"),
            "sourceAboxSnapshotId": inferencebox.get("sourceAboxSnapshotId"),
            "activeAboxSnapshotId": inferencebox.get("activeAboxSnapshotId"),
            "generationAligned": bool(inferencebox.get("generationAligned")),
            "worldId": inferencebox.get("worldId"),
            "ruleboxRulesHash": inferencebox.get("ruleboxRulesHash"),
            "ruleboxRuleCount": inferencebox.get("ruleboxRuleCount"),
            "hypothesisCalibration": investment_brain.get("hypothesisCalibration") or {},
            "sharedInstrumentInference": shared_inference,
        },
    }


def inferencebox_source_name(inferencebox: Dict[str, object]) -> str:
    graph_store = str((inferencebox or {}).get("graphStore") or "").strip().lower()
    source = str((inferencebox or {}).get("source") or "").strip()
    if (
        graph_store == "typedb"
        or source == "typedbInferenceBox"
        or bool((inferencebox or {}).get("nativeTypeDbReasoningUsed"))
    ):
        return "typedbInferenceBox"
    return "graphStoreInferenceBox"


def relation_context_version(source_name: str) -> str:
    return TYPEDB_RELATION_CONTEXT_VERSION if source_name == "typedbInferenceBox" else GRAPH_STORE_RELATION_CONTEXT_VERSION


def position_with_source(position: Position, source: str) -> Position:
    if not source:
        return position
    try:
        from dataclasses import replace

        return replace(position, source=source)
    except Exception:  # noqa: BLE001 - source is optional context.
        return position


def symbol_inference_relations(symbol: str, rows: Iterable[object]) -> List[Dict[str, object]]:
    result: List[Dict[str, object]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        if relation_mentions_symbol(symbol, item):
            result.append(dict(item))
    return result


def symbol_inference_traces(symbol: str, rows: Iterable[object]) -> List[Dict[str, object]]:
    result: List[Dict[str, object]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("symbol") or "").upper().strip() == symbol:
            result.append(dict(item))
    return result


def relation_mentions_symbol(symbol: str, item: Dict[str, object]) -> bool:
    symbol = str(symbol or "").upper().strip()
    if not symbol:
        return False
    for key in ["symbol", "source", "target"]:
        value = str(item.get(key) or "").upper()
        if value == symbol or value.endswith(":" + symbol):
            return True
    return False


def matches_from_inference(
    relations: List[Dict[str, object]],
    traces: List[Dict[str, object]],
    facts: Optional[Dict[str, object]] = None,
    source_name: str = "typedbInferenceBox",
    context_version: str = TYPEDB_RELATION_CONTEXT_VERSION,
) -> List[OntologyRuleMatch]:
    trace_by_rule: Dict[str, Dict[str, object]] = {}
    for item in traces or []:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("ruleId") or "").strip()
        if not rule_id:
            continue
        existing = trace_by_rule.get(rule_id)
        if existing is None or trace_grounding_key(item) > trace_grounding_key(existing):
            trace_by_rule[rule_id] = item
    matches: List[OntologyRuleMatch] = []
    seen = set()
    primary_relations = [item for item in relations or [] if is_primary_inference_relation(item)]
    for relation in sorted(primary_relations, key=semantic_relation_sort_key):
        rule_id = str(relation.get("ruleId") or "").strip()
        if not rule_id:
            continue
        response = relation.get("managementResponse")
        response = response if isinstance(response, dict) else {}
        # A policy response and a request to check it again are separate native
        # conclusions, even when the old causal grouping gives them one key.
        # Preserve legacy/predictive grouping and never upgrade a check to HOLD.
        response_code = response.get("code") if (
            response.get("version") == "management-response-v1"
            and response.get("authority") == "account-policy"
            and (relation.get("knowledgeBasis") or {}).get("ruleKind") == "policy-constraint"
        ) else ""
        key = (inference_causal_path_key(relation), response_code or "",
               (relation.get("compositionResponse") or {}).get("code") or "")
        if key in seen:
            continue
        seen.add(key)
        trace = trace_by_rule.get(rule_id, {})
        evidence_state = inference_evidence_state(relation, facts or {}, trace)
        data_state = str(evidence_state.get("dataState") or "partial")
        stage = decision_stage_from_relation(relation)
        decision_effect = decision_effect_from_relation(relation)
        policy_reason_code = ""
        if stage is None:
            policy_reason_code = "missing-decision-stage"
        elif not decision_effect:
            policy_reason_code = "missing-decision-effect"
        if policy_reason_code:
            policy_reason = (
                "TypeDB 추론 관계에 판단 단계·행동 그룹·행동 수준이 완전하지 않습니다."
                if policy_reason_code == "missing-decision-stage"
                else "TypeDB 추론 관계에 decisionEffect가 없어 실행 범위를 안전하게 결정할 수 없습니다."
            )
            evidence_state.update({
                "dataState": "unavailable",
                "dataStateLabel": DATA_STATE_LABELS["unavailable"],
                "evidenceUsableForJudgement": False,
                "judgementBlocked": True,
                "inferenceEligibilityStatus": "reference-only",
                "inferenceEligibilityReason": policy_reason,
                "freshnessGateReason": policy_reason,
                "policyReasonCode": policy_reason_code,
                "drivers": [
                    "TypeDB 판단 정책 누락"
                    if policy_reason_code == "missing-decision-stage"
                    else "TypeDB 판단 효과 누락"
                ],
            })
            data_state = "unavailable"
        review_level = "blocked" if policy_reason_code else review_level_for(stage.action_level, data_state)
        role = evidence_role_from_relation(relation)
        label = str(relation.get("aiInfluenceLabel") or relation.get("targetLabel") or trace.get("label") or rule_id)
        evidence = [
            value
            for value in [
                label,
                str(relation.get("type") or ""),
                str(trace.get("label") or ""),
            ]
            if value
        ][:4]
        matches.append(OntologyRuleMatch(
            rule_id=rule_id,
            label=label,
            version=context_version,
            relation_type=str(relation.get("type") or "INFERRED_RELATION"),
            signal_type=inference_signal_type(source_name),
            matched=True,
            review_level=review_level,
            review_label=REVIEW_LEVEL_LABELS[review_level],
            data_state=data_state,
            evidence_role=role,
            decision_effect=decision_effect,
            evidence=evidence,
            missing=list(trace.get("missingData") or []),
            reference_only=str(evidence_state.get("inferenceEligibilityStatus") or "") != "eligible",
            prompt_hint=inference_prompt_hint(source_name, "relation"),
            evidence_state=evidence_state,
            decision_stage=stage.stage_key if stage else "",
            action_group=stage.action_group if stage else "",
            action_level=stage.action_level if stage else "",
            decision_label=stage.label if stage else "",
            decision_tone=stage.tone if stage else "",
            target_role=str(relation.get("targetRole") or relation.get("target_role") or ""),
            action_policy=str(relation.get("actionPolicy") or relation.get("action_policy") or ""),
            allowed_actions=string_list(relation.get("allowedActions") or relation.get("allowed_actions")),
            blocked_actions=string_list(relation.get("blockedActions") or relation.get("blocked_actions")),
            action_applicability=dict(relation.get("actionApplicability") or {}),
            primary_action=str(relation.get("primaryAction") or relation.get("primary_action") or ""),
            primary_action_label=str(relation.get("primaryActionLabel") or relation.get("primary_action_label") or ""),
            candidate_action=str(relation.get("candidateAction") or relation.get("candidate_action") or ""),
            candidate_action_label=str(relation.get("candidateActionLabel") or relation.get("candidate_action_label") or ""),
            blocked_action_labels=string_list(relation.get("blockedActionLabels") or relation.get("blocked_action_labels")),
            strengthen_conditions=string_list(relation.get("strengthenConditions") or relation.get("strengthen_conditions")),
            weaken_conditions=string_list(relation.get("weakenConditions") or relation.get("weaken_conditions")),
            next_checks=string_list(relation.get("nextChecks") or relation.get("next_checks")),
            management_response=dict(relation.get("managementResponse") or {}),
            composition_response=dict(relation.get("compositionResponse") or {}),
            strategy_response=dict(relation.get("strategyResponse") or {}),
            notification_category=str(relation.get("notificationCategory") or relation.get("notification_category") or ""),
            notification_severity=str(relation.get("notificationSeverity") or relation.get("notification_severity") or ""),
            rule_source_kind=str(relation.get("ruleSourceKind") or relation.get("rule_source_kind") or ""),
            rule_scope_families=string_list(relation.get("ruleScopeFamilies") or relation.get("rule_scope_families")),
            assessment_scope=str(relation.get("assessmentScope") or relation.get("assessment_scope") or ""),
            rule_domain_module=str(relation.get("ruleDomainModule") or relation.get("rule_domain_module") or ""),
            rule_lifecycle_class=str(relation.get("ruleLifecycleClass") or relation.get("rule_lifecycle_class") or ""),
            rule_trigger_families=string_list(relation.get("ruleTriggerFamilies") or relation.get("rule_trigger_families")),
            rule_required_facts=string_list(relation.get("ruleRequiredFacts") or relation.get("rule_required_facts")),
            rule_context_requirements=[
                dict(item)
                for item in relation.get("ruleContextRequirements") or relation.get("rule_context_requirements") or []
                if isinstance(item, dict)
            ],
            rule_invalidation_contract=(
                dict(relation.get("ruleInvalidationContract") or {})
                if isinstance(relation.get("ruleInvalidationContract"), dict) else {}
            ),
            rule_derived_outputs=[
                dict(item)
                for item in relation.get("ruleDerivedOutputs") or relation.get("rule_derived_outputs") or []
                if isinstance(item, dict)
            ],
            context_completeness_policy=(
                dict(relation.get("contextCompletenessPolicy") or {})
                if isinstance(relation.get("contextCompletenessPolicy"), dict) else {}
            ),
            rule_dependency_contract_version=str(
                relation.get("ruleDependencyContractVersion")
                or relation.get("rule_dependency_contract_version")
                or ""
            ),
            rule_output_contract=(
                dict(relation.get("ruleOutputContract") or {})
                if isinstance(relation.get("ruleOutputContract"), dict) else {}
            ),
            knowledge_basis=(
                dict(relation.get("knowledgeBasis") or {})
                if isinstance(relation.get("knowledgeBasis"), dict) else {}
            ),
        ))
    if matches:
        return sorted(matches, key=lambda item: semantic_relation_sort_key(relation_for_match(item, primary_relations)))
    for trace in traces or []:
        rule_id = str(trace.get("ruleId") or "").strip()
        if not rule_id:
            continue
        trace_blocked = True
        data_state = data_state_from_evidence(
            usable=not trace_blocked,
            freshness_status=trace.get("freshnessStatus"),
            missing=(facts or {}).get("missingData") or [],
            has_evidence=bool(trace.get("matchedConditions") or trace.get("evidenceRelationIds")),
        )
        review_level = "blocked"
        matches.append(OntologyRuleMatch(
            rule_id=rule_id,
            label=str(trace.get("label") or rule_id),
            version=context_version,
            relation_type="HAS_INFERENCE_TRACE",
            signal_type=inference_signal_type(source_name),
            matched=True,
            review_level=review_level,
            review_label=REVIEW_LEVEL_LABELS[review_level],
            data_state=data_state,
            evidence_role="blocking",
            evidence=[str(trace.get("label") or rule_id)],
            missing=list((facts or {}).get("missingData") or []),
            reference_only=True,
            prompt_hint=inference_prompt_hint(source_name, "trace"),
            evidence_state={
                "dataState": data_state,
                "evidenceRole": "blocking",
                "evidenceUsableForJudgement": False,
                "judgementBlocked": True,
                "freshnessStatus": str(trace.get("freshnessStatus") or "unknown"),
                "freshnessGateReason": str(trace.get("freshnessGateReason") or ""),
                "drivers": ["TypeDB 조건 추적은 있으나 판단 관계가 없습니다."],
            },
            knowledge_basis=(
                dict(trace.get("knowledgeBasis") or {})
                if isinstance(trace.get("knowledgeBasis"), dict) else {}
            ),
        ))
    return matches


def is_primary_inference_relation(relation: Dict[str, object]) -> bool:
    if not isinstance(relation, dict):
        return False
    relation_type = str(relation.get("type") or relation.get("relationType") or "").strip().upper()
    if not relation_type or relation_type in META_INFERENCE_RELATION_TYPES:
        return False
    if relation.get("derivationIndex") not in (None, ""):
        return True
    if bool(str(relation.get("decisionStage") or relation.get("actionGroup") or relation.get("polarity") or "").strip()):
        return True
    return False


def inference_causal_path_key(relation: Dict[str, object]) -> str:
    return "|".join([
        str(relation.get("ruleId") or "").strip(),
        str(relation.get("decisionStage") or "").strip(),
        str(relation.get("actionGroup") or "").strip(),
        str(relation.get("polarity") or "context").strip(),
    ])


def trace_grounding_key(trace: Dict[str, object]):
    conditions = [item for item in (trace or {}).get("matchedConditions") or [] if isinstance(item, dict)]
    grounded = sum(
        1
        for item in conditions
        if item.get("observedValue") not in (None, "")
        or str(item.get("relationId") or "").strip()
        or bool(item.get("absenceSatisfied"))
    )
    return grounded, len((trace or {}).get("evidenceRelationIds") or [])


def inference_evidence_domains(
    relation: Dict[str, object],
    trace: Optional[Dict[str, object]] = None,
) -> List[str]:
    relation = relation or {}
    trace = trace or {}
    domains = set()
    for condition in trace.get("matchedConditions") or []:
        if not isinstance(condition, dict):
            continue
        domains.update(FIELD_EVIDENCE_DOMAINS.get(str(condition.get("field") or ""), set()))
        condition_text = " ".join([
            str(condition.get("relationType") or ""),
            str(condition.get("targetKind") or ""),
            str(condition.get("dataScope") or ""),
            str(condition.get("domainScope") or ""),
        ]).lower()
        for domain, tokens in EVIDENCE_DOMAIN_TOKENS.items():
            if any(token in condition_text for token in tokens):
                domains.add(domain)
    semantic_text = " ".join([
        str(relation.get("ruleId") or ""),
        str(relation.get("type") or ""),
        str(relation.get("decisionStage") or ""),
        str(relation.get("actionGroup") or ""),
        str(relation.get("target") or ""),
        str(trace.get("ruleLabel") or trace.get("label") or ""),
    ]).lower().replace("_", "-").replace(".", "-")
    for domain, tokens in EVIDENCE_DOMAIN_TOKENS.items():
        if any(token in semantic_text for token in tokens):
            domains.add(domain)
    return sorted(domains or {"semantic"})


def inference_signal_type(source_name: str) -> str:
    if source_name == "typedbInferenceBox":
        return "typedb_inference"
    return "graph_store_inference"


def inference_prompt_hint(source_name: str, unit: str) -> str:
    store_label = "TypeDB" if source_name == "typedbInferenceBox" else "그래프 저장소"
    suffix = "trace" if unit == "trace" else "관계"
    return f"{store_label}의 추론 결과에서 생성된 {suffix}를 우선 근거로 사용합니다."


def inference_evidence_state(
    relation: Dict[str, object],
    facts: Dict[str, object],
    trace: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    relation = relation or {}
    facts = facts or {}
    trace = trace or {}
    matched_conditions = [item for item in trace.get("matchedConditions") or [] if isinstance(item, dict)]
    applied_fields = unique_texts([item.get("field") for item in matched_conditions])
    domains = inference_evidence_domains(relation, trace)
    freshness = str(trace.get("freshnessStatus") or relation.get("freshnessStatus") or "unknown").strip().lower()
    usable = trace.get("evidenceUsableForJudgement")
    if usable is None:
        usable = relation.get("evidenceUsableForJudgement")
    if usable is None:
        usable = True
    freshness_blocked = freshness in {"stale", "expired", "invalid", "unavailable", "no-tick"}
    evidence_usable = usable is not False and not freshness_blocked
    trace_data_state = str(trace.get("dataState") or "").strip().lower()
    # A materialized trace can retain its former ``partial`` state after its
    # source observation expires. Explicit usability and freshness always
    # outrank that cached label when deciding whether the relation may act.
    if not evidence_usable:
        data_state = "unavailable"
    elif trace_data_state in DATA_STATE_LABELS:
        data_state = trace_data_state
    else:
        data_state = data_state_from_evidence(
            usable=evidence_usable,
            freshness_status=freshness,
            missing=trace.get("missingData") or [],
            has_evidence=bool(matched_conditions or trace.get("evidenceRelationIds") or relation.get("ruleId")),
        )
    role = evidence_role_from_relation(relation)
    drivers = unique_texts([
        relation.get("aiInfluenceLabel"),
        relation.get("targetLabel"),
        trace.get("label"),
        trace.get("freshnessGateReason") if usable is False else "",
    ])
    judgement_blocked = not evidence_usable or data_state in {"unavailable", "insufficient"}
    eligibility_status = "reference-only" if judgement_blocked else "eligible"
    eligibility_reason = ""
    if usable is False:
        eligibility_reason = str(
            trace.get("freshnessGateReason")
            or relation.get("freshnessGateReason")
            or "원천 근거가 판단에 사용할 수 없는 상태입니다."
        )
    elif freshness_blocked:
        eligibility_reason = str(
            trace.get("freshnessGateReason")
            or relation.get("freshnessGateReason")
            or ("근거 신선도 상태가 " + freshness + "입니다.")
        )
    elif data_state in {"unavailable", "insufficient"}:
        eligibility_reason = "판단에 필요한 근거가 충분하지 않습니다."
    return {
        "dataState": data_state,
        "dataStateLabel": DATA_STATE_LABELS[data_state],
        "evidenceRole": role,
        "evidenceDomains": domains,
        "appliedFactFields": applied_fields,
        "evidenceCount": len(matched_conditions) or len(trace.get("evidenceRelationIds") or []) or 1,
        "evidenceUsableForJudgement": evidence_usable,
        "judgementBlocked": judgement_blocked,
        "inferenceEligibilityStatus": eligibility_status,
        "inferenceEligibilityReason": eligibility_reason,
        "freshnessStatus": freshness,
        "freshnessGateReason": str(trace.get("freshnessGateReason") or relation.get("freshnessGateReason") or ""),
        "drivers": drivers[:6],
    }


def aggregate_evidence_state(matches: List[OntologyRuleMatch]) -> Dict[str, object]:
    rows = [item.evidence_state for item in matches or [] if isinstance(item.evidence_state, dict)]
    if not rows:
        no_eligible_thesis = not missing_effect_rule_ids and not missing_stage
        return {
            "dataState": "insufficient",
            "dataStateLabel": DATA_STATE_LABELS["insufficient"],
            "conflictState": "context-only",
            "conflictStateLabel": CONFLICT_STATE_LABELS["context-only"],
            "evidenceRoles": [],
            "drivers": [],
        }
    states = {str(item.get("dataState") or "partial") for item in rows}
    if states == {"unavailable"}:
        data_state = "unavailable"
    elif not (states & {"sufficient", "partial"}):
        data_state = "insufficient"
    elif "partial" in states or "unavailable" in states or "insufficient" in states:
        data_state = "partial"
    else:
        data_state = "sufficient"
    roles = unique_texts([item.get("evidenceRole") for item in rows])
    conflict_state = conflict_state_from_roles(roles)
    drivers = unique_texts([
        driver
        for item in rows
        for driver in item.get("drivers") or []
    ])
    return {
        "dataState": data_state,
        "dataStateLabel": DATA_STATE_LABELS[data_state],
        "conflictState": conflict_state,
        "conflictStateLabel": CONFLICT_STATE_LABELS[conflict_state],
        "evidenceRoles": roles,
        "evidenceDomains": unique_texts([
            domain
            for item in rows
            for domain in item.get("evidenceDomains") or []
        ]),
        "appliedFactFields": unique_texts([
            field
            for item in rows
            for field in item.get("appliedFactFields") or []
        ]),
        "usableEvidenceCount": sum(1 for item in rows if item.get("evidenceUsableForJudgement") is not False),
        "blockedEvidenceCount": sum(1 for item in rows if item.get("judgementBlocked")),
        "drivers": drivers[:8],
    }


def why_now_packet(
    facts: Dict[str, object],
    active_matches: List[OntologyRuleMatch],
    decision: Dict[str, object],
    relations: List[Dict[str, object]],
    traces: List[Dict[str, object]],
    inferencebox: Dict[str, object],
) -> Dict[str, object]:
    """Explain an InferenceBox generation without recreating numeric gates.

    A RuleBox relation becoming active is the change event.  Raw deltas are
    shown only when the TypeDB trace says they grounded a rule.
    """
    decision = decision or {}
    drivers: List[str] = []
    changed_facts: List[Dict[str, object]] = []

    def add_driver(label: str) -> None:
        text = str(label or "").strip()
        if text and text not in drivers:
            drivers.append(text)

    stage = str(decision.get("decisionStage") or "").strip()
    if stage:
        add_driver("현재 판단 단계는 " + stage + "입니다.")
    relation_rule_ids = unique_texts([item.rule_id for item in active_matches or []])
    trace_ids = unique_texts([str(item.get("id") or "") for item in traces or [] if isinstance(item, dict)])
    for match in active_matches or []:
        add_driver("TypeDB RuleBox 관계 성립: " + str(match.label or match.rule_id))
    for trace in traces or []:
        if not isinstance(trace, dict):
            continue
        if str(trace.get("ruleId") or "") not in relation_rule_ids:
            continue
        for condition in trace.get("matchedConditions") or []:
            if not isinstance(condition, dict):
                continue
            field = str(condition.get("field") or condition.get("conditionId") or "").strip()
            observed = condition.get("observedValue")
            if not field or observed in (None, ""):
                continue
            item = {"key": field, "label": field, "current": observed, "previous": "", "delta": ""}
            if item not in changed_facts:
                changed_facts.append(item)
    change_state = "new-condition" if relation_rule_ids else "unchanged"
    should_escalate = bool(relation_rule_ids and str(decision.get("actionLevel") or "").lower() in {"action", "urgent"})
    return {
        "tboxClass": "WhyNow",
        "reasoningQuestion": "왜 지금 다시 봐야 하는가",
        "changeState": change_state,
        "changeStateLabel": CHANGE_STATE_LABELS[change_state],
        "shouldEscalate": should_escalate,
        "changeDrivers": drivers[:6],
        "changedFacts": changed_facts[:6],
        "activeRuleIds": relation_rule_ids[:8],
        "traceIds": trace_ids[:8],
        "decisionStage": stage,
        "inferenceGenerationId": str(inferencebox.get("inferenceGenerationId") or ""),
        "inferenceGenerationAt": str(inferencebox.get("inferenceGenerationAt") or ""),
    }


def signal_conflict_packet(
    facts: Dict[str, object],
    active_matches: List[OntologyRuleMatch],
    relations: List[Dict[str, object]],
) -> Dict[str, object]:
    """Compare only decision-eligible predictive hypotheses.

    Policy, execution, quality and freshness rules can constrain a hypothesis,
    but they are not an opposing market thesis. Treating their polarity as a
    competitor produced a permanent ``mixed`` state even when TypeDB had only
    one eligible investment hypothesis.
    """
    risk_drivers: List[str] = []
    support_drivers: List[str] = []
    context_drivers: List[str] = []
    predictive_matches: List[OntologyRuleMatch] = []

    def add(target: List[str], label: str) -> None:
        text = str(label or "").strip()
        if text and text not in target:
            target.append(text)

    for match in active_matches or []:
        knowledge_basis = (
            dict(match.knowledge_basis or {})
            if isinstance(match.knowledge_basis, dict)
            else {}
        )
        rule_kind = str(knowledge_basis.get("ruleKind") or "").strip().lower()
        eligibility = str(
            (match.evidence_state or {}).get("inferenceEligibilityStatus")
            or "eligible"
        ).strip().lower()
        predictive = bool(
            not match.reference_only
            and eligibility == "eligible"
            and (
                rule_kind == "predictive-hypothesis"
                or knowledge_basis.get("requiresHypothesis") is True
            )
        )
        polarity = str(match.evidence_role or "context")
        label = str(match.label or match.decision_label or match.rule_id).strip()
        if not predictive:
            add(context_drivers, label)
            continue
        predictive_matches.append(match)
        if polarity in {"risk", "blocking"}:
            add(risk_drivers, label)
        elif polarity in {"support", "counter"}:
            add(support_drivers, label)

    roles = [item.evidence_role for item in predictive_matches]
    if risk_drivers:
        roles.append("risk")
    if support_drivers:
        roles.append("support")
    conflict_state = conflict_state_from_roles(roles)
    has_conflict = conflict_state == "mixed"
    if has_conflict:
        effect = "위험과 지지 근거가 동시에 강해 단정적 판단을 낮춰야 합니다."
    elif conflict_state == "risk-only":
        effect = "현재 확인된 근거는 위험 관리 쪽입니다."
    elif conflict_state == "support-only":
        effect = "현재 확인된 근거는 버티거나 좋아질 가능성을 확인하는 쪽입니다."
    else:
        effect = "방향을 정하기보다 참고 자료로 확인할 근거입니다."
    return {
        "tboxClass": "SignalConflict",
        "hasConflict": has_conflict,
        "conflictState": conflict_state,
        "conflictStateLabel": CONFLICT_STATE_LABELS[conflict_state],
        "riskDrivers": risk_drivers[:8],
        "supportDrivers": support_drivers[:8],
        "contextDrivers": context_drivers[:8],
        "decisionEffect": effect,
        "activeRuleIds": unique_texts([item.rule_id for item in predictive_matches])[:8],
        "contextRuleIds": unique_texts([
            item.rule_id for item in active_matches or [] if item not in predictive_matches
        ])[:8],
    }


def inference_timeline_packet(
    facts: Dict[str, object],
    active_matches: List[OntologyRuleMatch],
    decision: Dict[str, object],
    inferencebox: Dict[str, object],
) -> Dict[str, object]:
    facts = facts or {}
    decision = decision or {}
    phases: List[Dict[str, object]] = []
    if facts.get("previousProfitLossRate") not in (None, ""):
        phases.append({
            "phase": "previous-observation",
            "label": "이전 손익 상태",
            "profitLossRate": facts.get("previousProfitLossRate"),
        })
    phases.append({
        "phase": "current-facts",
        "label": "현재 관측 상태",
        "profitLossRate": facts.get("profitLossRate"),
        "priceChangeRate": facts.get("priceChangeRate"),
        "ma20Distance": facts.get("ma20Distance"),
        "ma60Distance": facts.get("ma60Distance"),
    })
    phases.append({
        "phase": "current-inference",
        "label": "현재 추론 세대",
        "decisionStage": decision.get("decisionStage"),
        "selectedRuleId": decision.get("selectedRuleId"),
        "reviewLevel": decision.get("reviewLevel"),
        "inferenceGenerationId": str(inferencebox.get("inferenceGenerationId") or ""),
        "inferenceGenerationAt": str(inferencebox.get("inferenceGenerationAt") or ""),
    })
    return {
        "tboxClass": "InferenceTimeline",
        "timelineBasis": "previous-fact-delta-and-current-inference-generation",
        "currentStateKey": timeline_state_key(decision, active_matches),
        "phases": phases,
        "activeRuleIds": unique_texts([item.rule_id for item in active_matches or []])[:8],
    }


def timeline_state_key(decision: Dict[str, object], active_matches: List[OntologyRuleMatch]) -> str:
    return "|".join([
        str((decision or {}).get("decisionStage") or ""),
        str((decision or {}).get("selectedRuleId") or ""),
        ",".join(unique_texts([item.rule_id for item in active_matches or []])[:4]),
    ]).strip("|")


def signed_number_text(value: object) -> str:
    parsed = number(value)
    prefix = "+" if parsed > 0 else ""
    return prefix + str(round(parsed, 2))


def unique_texts(values: Iterable[object]) -> List[str]:
    result: List[str] = []
    for value in values or []:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def action_envelope_from_inference(
    facts: Dict[str, object],
    matches: List[OntologyRuleMatch],
    relations: List[Dict[str, object]],
    assessment_bundle: Dict[str, object] = None,
) -> Dict[str, object]:
    """Combine TypeDB relation effects into one bounded action envelope.

    This is a read model over materialized RuleBox relations.  It does not
    inspect raw prices, numeric thresholds, or action-group names to create a
    recommendation.  The only semantic inputs are the per-derivation
    ``decisionEffect`` and candidate/allowed/blocked action metadata that
    TypeDB returned with the current InferenceBox generation.
    """

    facts = facts or {}
    assessment_bundle = dict(assessment_bundle or decision_assessment_bundle(matches, relations))
    investment_opinion = dict(assessment_bundle.get("investmentOpinion") or {})
    portfolio_fit = dict(assessment_bundle.get("portfolioFit") or {})
    execution_readiness = dict(assessment_bundle.get("executionReadiness") or {})
    evidence_quality = dict(assessment_bundle.get("evidenceQuality") or {})
    market_context = dict(assessment_bundle.get("marketContext") or {})
    recommended_plan = dict(assessment_bundle.get("recommendedPlan") or {})
    entries: List[Dict[str, object]] = []
    excluded_entries: List[Dict[str, object]] = []
    blocked_policy_entries: List[Dict[str, object]] = []
    for match in matches or []:
        if not match.matched:
            continue
        relation = relation_for_match(match, relations)
        if match.reference_only:
            excluded = {
                "match": match,
                "relation": relation,
                "reason": str(
                    (match.evidence_state or {}).get("inferenceEligibilityReason")
                    or (match.evidence_state or {}).get("policyReasonCode")
                    or "judgement-evidence-ineligible"
                ),
            }
            if str((match.evidence_state or {}).get("policyReasonCode") or "").startswith("missing-decision-"):
                excluded["reason"] = str((match.evidence_state or {}).get("policyReasonCode"))
                blocked_policy_entries.append(excluded)
            else:
                excluded_entries.append(excluded)
            continue
        stage = decision_stage_from_relation(relation)
        if stage is None:
            blocked_policy_entries.append({
                "match": match,
                "relation": relation,
                "reason": "missing-decision-stage",
            })
            continue
        effect = decision_effect_from_relation(relation)
        if not effect:
            blocked_policy_entries.append({
                "match": match,
                "relation": relation,
                "reason": "missing-decision-effect",
            })
            continue
        entries.append({
            "match": match,
            "relation": relation,
            "stage": stage,
            "effect": effect,
            "policy": action_policy_from_relation_or_facts(facts, relation),
        })

    fallback_role = (
        WATCHLIST_TARGET_ROLE
        if facts.get("isWatchlist") is True or str(facts.get("source") or "").strip().lower() == "watchlist"
        else (HOLDING_TARGET_ROLE if facts.get("isHolding") is True or str(facts.get("source") or "").strip().lower() == "holding" else "")
    )
    target_role = next(
        (str(item["policy"].get("targetRole") or "").strip() for item in entries if str(item["policy"].get("targetRole") or "").strip()),
        fallback_role,
    )
    action_policy = next(
        (str(item["policy"].get("actionPolicy") or "").strip() for item in entries if str(item["policy"].get("actionPolicy") or "").strip()),
        WATCHLIST_ACTION_POLICY if target_role == WATCHLIST_TARGET_ROLE else "",
    )

    allowed_actions: List[str] = []
    blocked_actions: List[str] = []
    for item in entries:
        for value in item["policy"].get("allowedActions") or []:
            code = str(value or "").strip().upper()
            if code and code not in allowed_actions:
                allowed_actions.append(code)
        for value in item["policy"].get("blockedActions") or []:
            code = str(value or "").strip().upper()
            if code and code not in blocked_actions:
                blocked_actions.append(code)
    if target_role == WATCHLIST_TARGET_ROLE:
        allowed_actions = allowed_actions or list(WATCHLIST_ALLOWED_ACTIONS)
        for code in WATCHLIST_BLOCKED_ACTIONS:
            if code not in blocked_actions:
                blocked_actions.append(code)
    action_envelope_conflicts = [
        code for code in allowed_actions if code in set(blocked_actions)
    ]
    allowed_actions = [
        code for code in allowed_actions if code not in set(blocked_actions)
    ]

    by_effect = {effect: [item for item in entries if item["effect"] == effect] for effect in ("support", "defer", "constrain", "block")}
    partial = [item for item in entries if str(item["match"].data_state or "").lower() == "partial"]
    opinion_rule_ids = set(investment_opinion.get("ruleIds") or [])
    opinion_entries = [item for item in entries if item["match"].rule_id in opinion_rule_ids]
    context_rule_ids = set(market_context.get("ruleIds") or [])
    context_entries = [item for item in entries if item["match"].rule_id in context_rule_ids]
    opinion_candidate_actions = unique_texts(
        str(value or "").strip().upper()
        for value in investment_opinion.get("candidateActions") or []
    )
    comparison_required = bool(
        investment_opinion.get("actionConflict") and len(opinion_candidate_actions) > 1
    )
    investment_view_action = str(investment_opinion.get("candidateAction") or "").strip().upper()
    candidate_contract_conflict = bool(
        investment_view_action
        and (
            investment_view_action in set(blocked_actions)
            or (allowed_actions and investment_view_action not in set(allowed_actions))
        )
    )
    opinion_effect_counts = dict(investment_opinion.get("decisionEffectCounts") or {})
    opinion_deferred = bool(opinion_effect_counts.get("defer"))
    quality_blocked = bool(evidence_quality.get("judgementBlocked"))
    execution_blocked = execution_readiness.get("status") == "blocked"
    execution_deferred = execution_readiness.get("status") == "deferred"
    if not investment_view_action or quality_blocked or execution_blocked or candidate_contract_conflict:
        execution_action = "NO_ACTION"
    elif (
        target_role == WATCHLIST_TARGET_ROLE
        and investment_view_action == "BUY"
        and (opinion_deferred or execution_deferred)
    ):
        execution_action = "HOLD"
    elif investment_view_action in set(blocked_actions) or (
        allowed_actions and investment_view_action not in set(allowed_actions)
    ):
        execution_action = "HOLD" if "HOLD" not in set(blocked_actions) else "NO_ACTION"
    else:
        execution_action = investment_view_action

    if comparison_required and not quality_blocked and not blocked_policy_entries:
        status = "HYPOTHESIS_COMPARISON_REQUIRED"
    elif not investment_view_action and context_entries and not quality_blocked:
        status = "CONTEXT_OBSERVATION"
    elif not investment_view_action and not quality_blocked and not blocked_policy_entries:
        status = "NO_ELIGIBLE_THESIS"
    elif not investment_view_action or quality_blocked or candidate_contract_conflict:
        status = "JUDGEMENT_BLOCKED"
    elif target_role == WATCHLIST_TARGET_ROLE and investment_view_action == "BUY" and execution_action == "BUY":
        status = "ENTRY_ELIGIBLE"
    elif target_role == WATCHLIST_TARGET_ROLE and investment_view_action == "BUY":
        status = (
            "ENTRY_BLOCKED"
            if execution_blocked or "BUY" in set(blocked_actions)
            else "ENTRY_DEFERRED"
            if execution_deferred or opinion_deferred
            else "ENTRY_ELIGIBLE"
        )
    elif target_role == WATCHLIST_TARGET_ROLE:
        status = "ENTRY_OBSERVING"
    else:
        status = "HOLDING_REVIEW"
    driving = opinion_entries or context_entries
    preferred_action = execution_action

    if comparison_required:
        ai_allowed_actions = [
            code for code in opinion_candidate_actions
            if code not in set(blocked_actions)
            and (not allowed_actions or code in set(allowed_actions))
        ]
    elif not investment_view_action:
        ai_allowed_actions = []
    elif target_role == WATCHLIST_TARGET_ROLE:
        if status == "ENTRY_ELIGIBLE":
            ai_allowed_actions = [code for code in ["BUY", "HOLD", "AVOID"] if code in allowed_actions and code not in blocked_actions]
        elif status in {"ENTRY_DEFERRED", "ENTRY_OBSERVING", "ENTRY_BLOCKED", "JUDGEMENT_BLOCKED"}:
            ai_allowed_actions = [code for code in ["HOLD", "AVOID"] if code in allowed_actions and code not in blocked_actions]
        else:
            ai_allowed_actions = [code for code in allowed_actions if code not in blocked_actions]
    else:
        ai_allowed_actions = [code for code in allowed_actions if code not in blocked_actions]
    if not ai_allowed_actions and preferred_action and preferred_action != "NO_ACTION":
        ai_allowed_actions = [preferred_action]

    blocked_rule_ids = unique_texts(
        [item["match"].rule_id for item in excluded_entries]
        + [item["match"].rule_id for item in blocked_policy_entries]
    )[:8]
    missing_effect_rule_ids = unique_texts(
        item["match"].rule_id
        for item in blocked_policy_entries
        if item.get("reason") == "missing-decision-effect"
    )[:8]
    context_partial = [
        item for item in context_entries
        if str(item["match"].data_state or "").lower() == "partial"
    ]
    decision_entries = opinion_entries or context_entries
    factual_observation_available = bool(
        str(facts.get("symbol") or "").strip()
        and number(facts.get("currentPrice")) > 0
    )
    data_state = (
        "unavailable"
        if not decision_entries and (quality_blocked or not factual_observation_available)
        else "partial"
        if partial or context_partial or not decision_entries
        else "sufficient"
    )
    data_readiness = {
        "state": (
            "blocked"
            if not decision_entries and data_state == "unavailable"
            else "no-eligible-thesis"
            if not decision_entries
            else ("partial" if partial or context_partial else "ready")
        ),
        "dataState": data_state,
        "usable": bool(opinion_entries),
        "contextUsable": bool(context_entries),
        "investmentJudgementUsable": bool(opinion_entries),
        "blockedRuleIds": blocked_rule_ids,
        "excludedRuleIds": unique_texts([item["match"].rule_id for item in excluded_entries])[:12],
        "eligibleRuleIds": unique_texts([item["match"].rule_id for item in opinion_entries])[:12],
        "contextRuleIds": unique_texts([item["match"].rule_id for item in context_entries])[:12],
        "partialRuleIds": unique_texts([item["match"].rule_id for item in partial])[:8],
        "requiredDomains": unique_texts(
            domain
            for item in entries
            for domain in inference_evidence_domains(item["relation"])
        )[:8],
    }

    def rule_ids(effect: str) -> List[str]:
        return unique_texts([item["match"].rule_id for item in by_effect[effect]])[:8]

    def metadata_rows(field: str, selected_entries: List[Dict[str, object]]) -> List[str]:
        values: List[str] = []
        for item in selected_entries:
            source = getattr(item["match"], field, []) or []
            for value in source:
                text = str(value or "").strip()
                if text and text not in values:
                    values.append(text)
        return values[:6]

    status_label = ACTION_ENVELOPE_STATUS_LABELS.get(status, "조건 확인")
    selected_rule_id = ""
    opinion_effects = {
        str(item.get("effect") or "").strip().lower()
        for item in opinion_entries
        if str(item.get("effect") or "").strip()
    }
    selected_effect = next(
        (effect for effect in ("support", "block", "constrain", "defer") if effect in opinion_effects),
        "",
    )
    candidate_actions = unique_texts(
        item["relation"].get("candidateAction")
        or item["relation"].get("candidate_action")
        or item["match"].candidate_action
        for item in opinion_entries
    )
    decision_disposition = (
        "compare"
        if status == "HYPOTHESIS_COMPARISON_REQUIRED"
        else
        "observe"
        if status in {"CONTEXT_OBSERVATION", "NO_ELIGIBLE_THESIS"}
        else "blocked"
        if status == "JUDGEMENT_BLOCKED"
        else "defer"
        if selected_effect == "defer" or execution_deferred
        else "act"
        if execution_action not in {"", "NO_ACTION", "HOLD"}
        else "hold"
    )
    disposition_by_status = {
        "HYPOTHESIS_COMPARISON_REQUIRED": "comparison-required",
        "CONTEXT_OBSERVATION": "context-observation",
        "NO_ELIGIBLE_THESIS": "no-material-predictive-rule-match",
        "JUDGEMENT_BLOCKED": "judgement-blocked",
    }
    execution_disposition = disposition_by_status.get(status, "")
    if not execution_disposition:
        execution_disposition = str(recommended_plan.get("status") or "").strip()
    if not execution_disposition:
        execution_disposition = (
            "action-ready"
            if execution_action not in {"", "NO_ACTION", "HOLD"}
            else "holding-review"
        )
    return {
        "version": "typedb-action-envelope-v6",
        "source": "typedb-materialized-decision-effects",
        "status": status,
        "statusLabel": status_label,
        "targetRole": target_role,
        "actionPolicy": action_policy,
        "investmentViewAction": investment_view_action,
        "executionAction": execution_action,
        "executionDisposition": execution_disposition,
        "preferredAction": preferred_action,
        "allowedActions": allowed_actions,
        "blockedActions": blocked_actions,
        "aiAllowedActions": ai_allowed_actions,
        "aiMayUpgradeToBuy": bool(target_role == WATCHLIST_TARGET_ROLE and status == "ENTRY_ELIGIBLE"),
        "aiMayDowngrade": bool(preferred_action and len(ai_allowed_actions) > 1),
        "decisionDisposition": decision_disposition,
        "investmentJudgementAvailable": bool(opinion_entries),
        "comparisonAvailable": len(candidate_actions) > 1,
        "singleCandidateAction": len(candidate_actions) == 1,
        "judgementBlocked": bool(
            (
                not investment_view_action
                and status not in {
                    "CONTEXT_OBSERVATION",
                    "NO_ELIGIBLE_THESIS",
                    "HYPOTHESIS_COMPARISON_REQUIRED",
                }
            )
            or quality_blocked
            or candidate_contract_conflict
            or (comparison_required and not ai_allowed_actions)
        ),
        "opinionActionConflict": bool(investment_opinion.get("actionConflict")),
        "opinionCandidateActions": list(investment_opinion.get("candidateActions") or []),
        "opinionConflictReason": str(investment_opinion.get("conflictReason") or ""),
        "actionEnvelopeConflicts": action_envelope_conflicts,
        "constrainedActionConflicts": action_envelope_conflicts,
        "candidateContractConflict": candidate_contract_conflict,
        "dataReadiness": data_readiness,
        "missingDecisionEffectRuleIds": missing_effect_rule_ids,
        "supportRuleIds": rule_ids("support"),
        "deferRuleIds": rule_ids("defer"),
        "constraintRuleIds": rule_ids("constrain"),
        "blockingRuleIds": rule_ids("block"),
        "drivingRuleIds": unique_texts([item["match"].rule_id for item in driving])[:8],
        "selectedRuleId": selected_rule_id,
        "selectedDecisionEffect": selected_effect,
        "portfolioConstraintRuleIds": list(portfolio_fit.get("ruleIds") or []),
        "executionConstraintRuleIds": list(execution_readiness.get("ruleIds") or []),
        "dataQualityRuleIds": list(evidence_quality.get("ruleIds") or []),
        "assessmentBundleVersion": str(assessment_bundle.get("version") or ""),
        "inferenceEligibilityAssessments": [
            {
                "tboxClass": "InferenceEligibilityAssessment",
                "ruleId": item["match"].rule_id,
                "status": "eligible",
                "freshnessStatus": str((item["match"].evidence_state or {}).get("freshnessStatus") or "unknown"),
                "evidenceUsableForJudgement": True,
            }
            for item in entries[:12]
        ] + [
            {
                "tboxClass": "InferenceEligibilityAssessment",
                "ruleId": item["match"].rule_id,
                "status": "reference-only",
                "freshnessStatus": str((item["match"].evidence_state or {}).get("freshnessStatus") or "unknown"),
                "evidenceUsableForJudgement": False,
                "reason": str(item.get("reason") or ""),
            }
            for item in (excluded_entries + blocked_policy_entries)[:12]
        ],
        "coreInferenceSelection": {
            "tboxClass": "CoreInferenceSelection",
            "selectedRuleId": "",
            "relationSetIds": unique_texts([item["match"].rule_id for item in opinion_entries])[:12],
            "eligibleRuleIds": unique_texts([item["match"].rule_id for item in opinion_entries])[:12],
            "excludedRuleIds": unique_texts([item["match"].rule_id for item in excluded_entries])[:12],
            "selectionBasis": "complete-fresh-usable-typedb-relation-set",
        },
        "contextObservationSelection": {
            "tboxClass": "ContextObservationSelection",
            "selectedRuleId": "",
            "relationSetIds": unique_texts([item["match"].rule_id for item in context_entries])[:12],
            "eligibleRuleIds": unique_texts(
                [item["match"].rule_id for item in context_entries]
            )[:12],
            "selectionBasis": "complete-fresh-usable-typedb-context-set",
        },
        "nextChecks": metadata_rows("next_checks", driving or entries),
        "invalidationConditions": metadata_rows("weaken_conditions", by_effect["block"] + by_effect["defer"] + by_effect["constrain"]),
        "strengthenConditions": metadata_rows("strengthen_conditions", by_effect["support"]),
        "effectLabels": [
            {"effect": effect, "label": DECISION_EFFECT_LABELS[effect], "ruleIds": rule_ids(effect)}
            for effect in ("support", "defer", "constrain", "block")
            if rule_ids(effect)
        ],
    }


def decision_from_inference(
    facts: Dict[str, object],
    matches: List[OntologyRuleMatch],
    relations: List[Dict[str, object]],
    traces: List[Dict[str, object]],
    source_name: str = "typedbInferenceBox",
    assessment_bundle: Dict[str, object] = None,
) -> Dict[str, object]:
    assessment_bundle = dict(assessment_bundle or decision_assessment_bundle(matches, relations))
    investment_opinion = dict(assessment_bundle.get("investmentOpinion") or {})
    opinion_rule_ids = set(investment_opinion.get("ruleIds") or [])
    active = [
        item
        for item in matches
        if item.matched
        and not item.reference_only
        and str((item.evidence_state or {}).get("inferenceEligibilityStatus") or "eligible") == "eligible"
        and decision_stage_from_relation(relation_for_match(item, relations)) is not None
        and decision_effect_from_relation(relation_for_match(item, relations))
        and item.rule_id in opinion_rule_ids
    ]
    candidates = active
    action_envelope = action_envelope_from_inference(
        facts,
        matches,
        relations,
        assessment_bundle=assessment_bundle,
    )
    if not candidates:
        market_context = dict(assessment_bundle.get("marketContext") or {})
        context_rule_ids = set(market_context.get("ruleIds") or [])
        context_matches = [
            item for item in matches
            if item.matched
            and not item.reference_only
            and item.rule_id in context_rule_ids
        ]
        if context_matches:
            context_relations = [
                relation_for_match(item, relations) for item in context_matches
            ]
            context_labels = unique_texts(
                relation.get("decisionLabel") or match.label
                for match, relation in zip(context_matches, context_relations)
            )
            context_stages = unique_texts(
                relation.get("decisionStage") for relation in context_relations
            )
            context_types = unique_texts(
                relation.get("type") or relation.get("relationType")
                for relation in context_relations
            )
            return {
                "label": context_labels[0] if len(context_labels) == 1 else "여러 시장 관계 확인",
                "tone": "watch",
                "basis": source_name,
                "selectedRuleId": "",
                "selectionRole": "context-observation-relation-set",
                "finalDecisionOwner": "typedb-semantic-context",
                "candidateRuleIds": unique_texts(
                    [item.rule_id for item in matches if item.matched]
                )[:12],
                "eligibleRuleIds": unique_texts(item.rule_id for item in context_matches)[:12],
                "relationSetIds": unique_texts(item.rule_id for item in context_matches)[:12],
                "excludedRuleIds": list(
                    (action_envelope.get("dataReadiness") or {}).get(
                        "excludedRuleIds"
                    ) or []
                ),
                "candidateDecisionStages": [],
                "selectedInferenceTraceId": "",
                "decisionStage": context_stages[0] if len(context_stages) == 1 else "CONTEXT_RELATION_SET",
                "actionGroup": "alertReview",
                "actionLevel": "watch",
                "reviewLevel": "observe",
                "reviewLevelLabel": REVIEW_LEVEL_LABELS["observe"],
                "dataState": str((action_envelope.get("dataReadiness") or {}).get("dataState") or "partial"),
                "dataStateLabel": DATA_STATE_LABELS.get(
                    str((action_envelope.get("dataReadiness") or {}).get("dataState") or "partial"),
                    DATA_STATE_LABELS["partial"],
                ),
                "evidenceRole": "context",
                "sourceRelationType": context_types[0] if len(context_types) == 1 else "",
                "sourceRelationTypes": context_types,
                "stagePolicySource": "typedbContextObservation",
                "judgementBlocked": False,
                "investmentJudgementAvailable": False,
                "actionPolicyApplied": False,
                "nativeTypeDbReasoned": True,
                "primaryAction": "REVIEW_EVIDENCE",
                "primaryActionLabel": "근거 원문과 후속 반응 확인",
                "candidateAction": "",
                "candidateActionLabel": "",
                "blockedActionLabels": [],
                "strengthenConditions": list(action_envelope.get("strengthenConditions") or []),
                "weakenConditions": list(action_envelope.get("invalidationConditions") or []),
                "nextChecks": list(action_envelope.get("nextChecks") or []),
                "notificationCategory": "relationshipChange",
                "notificationSeverity": "WATCH",
                "actionEnvelope": action_envelope,
            }
        missing_effect_rule_ids = list(action_envelope.get("missingDecisionEffectRuleIds") or [])
        missing_stage = any(
            str((item.evidence_state or {}).get("policyReasonCode") or "") == "missing-decision-stage"
            for item in matches
            if item.matched
        )
        no_eligible_thesis = not missing_effect_rule_ids and not missing_stage
        return {
            "label": (
                "TypeDB 판단 효과 누락"
                if missing_effect_rule_ids else "예측 가설 미성립"
            ),
            "tone": "caution",
            "basis": source_name,
            "selectedRuleId": "",
            "selectionRole": (
                "blocked-missing-typedb-decision-effect"
                if missing_effect_rule_ids
                else "no-eligible-predictive-hypothesis"
            ),
            "finalDecisionOwner": "typedb-direct-typeql-rules",
            "candidateRuleIds": unique_texts([item.rule_id for item in matches if item.matched])[:12],
            "eligibleRuleIds": [],
            "excludedRuleIds": list((action_envelope.get("dataReadiness") or {}).get("excludedRuleIds") or []),
            "candidateDecisionStages": [],
            "selectedInferenceTraceId": "",
            "decisionStage": "",
            "actionGroup": "dataQuality",
            "actionLevel": "reference",
            "reviewLevel": "observe" if no_eligible_thesis else "blocked",
            "reviewLevelLabel": REVIEW_LEVEL_LABELS["observe" if no_eligible_thesis else "blocked"],
            "dataState": str((action_envelope.get("dataReadiness") or {}).get("dataState") or ("partial" if no_eligible_thesis else "unavailable")),
            "dataStateLabel": DATA_STATE_LABELS.get(
                str((action_envelope.get("dataReadiness") or {}).get("dataState") or ("partial" if no_eligible_thesis else "unavailable")),
                DATA_STATE_LABELS["partial" if no_eligible_thesis else "unavailable"],
            ),
            "evidenceRole": "context" if no_eligible_thesis else "blocking",
            "sourceRelationType": "",
            "stagePolicySource": (
                "missingTypeDbDecisionEffect"
                if missing_effect_rule_ids
                else ("missingTypeDbDecisionStage" if missing_stage else "typedbNoEligibleHypothesis")
            ),
            "judgementBlocked": not no_eligible_thesis,
            "investmentJudgementAvailable": False,
            "hypothesisState": "NO_ELIGIBLE_THESIS" if no_eligible_thesis else "INVALID_RULE_CONTRACT",
            "aiInterpretationEligible": no_eligible_thesis,
            "actionPolicyApplied": False,
            "nativeTypeDbReasoned": no_eligible_thesis,
            "primaryAction": "",
            "primaryActionLabel": "",
            "candidateAction": "",
            "candidateActionLabel": "",
            "blockedActionLabels": [],
            "strengthenConditions": [],
            "weakenConditions": [],
            "nextChecks": [],
            "notificationCategory": "",
            "notificationSeverity": "",
            "missingDecisionEffectRuleIds": missing_effect_rule_ids,
            "actionEnvelope": action_envelope,
        }
    candidate_relations = [relation_for_match(item, relations) for item in candidates]
    candidate_stages = [
        decision_stage_from_relation(relation) for relation in candidate_relations
    ]
    action_policy = {
        "targetRole": action_envelope.get("targetRole") or action_policy_from_relation_or_facts(facts, {}).get("targetRole"),
        "actionPolicy": action_envelope.get("actionPolicy") or action_policy_from_relation_or_facts(facts, {}).get("actionPolicy"),
        "allowedActions": list(action_envelope.get("allowedActions") or action_policy_from_relation_or_facts(facts, {}).get("allowedActions") or []),
        "blockedActions": list(action_envelope.get("blockedActions") or action_policy_from_relation_or_facts(facts, {}).get("blockedActions") or []),
    }
    if any(stage is None for stage in candidate_stages):
        # ``active`` above already excludes this state.  Keep the guard here so
        # a malformed relation can never be converted into a default hold.
        return {
            "label": "TypeDB 판단 정책 누락",
            "tone": "caution",
            "basis": source_name,
            "selectedRuleId": "",
            "selectionRole": "blocked-missing-typedb-decision-policy",
            "finalDecisionOwner": "typedb-direct-typeql-rules",
            "candidateRuleIds": unique_texts([item.rule_id for item in matches if item.matched])[:12],
            "relationSetIds": unique_texts([item.rule_id for item in candidates])[:12],
            "candidateDecisionStages": [],
            "selectedInferenceTraceId": "",
            "decisionStage": "",
            "actionGroup": "dataQuality",
            "actionLevel": "reference",
            "reviewLevel": "blocked",
            "reviewLevelLabel": REVIEW_LEVEL_LABELS["blocked"],
            "dataState": "unavailable",
            "dataStateLabel": DATA_STATE_LABELS["unavailable"],
            "evidenceRole": "blocking",
            "sourceRelationType": "",
            "stagePolicySource": "missingTypeDbDecisionMetadata",
            "judgementBlocked": True,
            "actionPolicyApplied": False,
            "nativeTypeDbReasoned": False,
            "primaryAction": "",
            "primaryActionLabel": "",
            "candidateAction": "",
            "candidateActionLabel": "",
            "blockedActionLabels": [],
            "strengthenConditions": [],
            "weakenConditions": [],
            "nextChecks": [],
            "notificationCategory": "",
            "notificationSeverity": "",
            "actionEnvelope": action_envelope,
        }
    materialized_candidate_actions = unique_texts(
        relation.get("candidateAction")
        or relation.get("candidate_action")
        or candidate.candidate_action
        for candidate, relation in zip(candidates, candidate_relations)
    )
    materialized_candidate_action = (
        materialized_candidate_actions[0]
        if len(materialized_candidate_actions) == 1
        else ""
    )
    candidate_action = str(
        action_envelope.get("investmentViewAction")
        or materialized_candidate_action
    ).strip().upper()
    allowed_actions = {
        value.strip().upper()
        for value in action_policy.get("allowedActions") or []
        if str(value or "").strip()
    }
    blocked_actions = {
        value.strip().upper()
        for value in action_policy.get("blockedActions") or []
        if str(value or "").strip()
    }
    # This target-role boundary consumes only the action shared by the
    # materialized relation set. It never derives an action from a stage name.
    execution_action = str(action_envelope.get("executionAction") or "NO_ACTION").strip().upper()
    action_policy_applied = bool(
        candidate_action
        and execution_action not in {candidate_action, ""}
    )
    materialized_labels = unique_texts(
        relation.get("decisionLabel")
        or relation.get("decision_label")
        or candidate.decision_label
        or stage.label
        for candidate, relation, stage in zip(candidates, candidate_relations, candidate_stages)
    )
    label = (
        "신규 진입 보류"
        if action_policy_applied and action_policy.get("targetRole") == WATCHLIST_TARGET_ROLE
        else materialized_labels[0]
        if len(materialized_labels) == 1
        else str(action_envelope.get("statusLabel") or "여러 투자 관계 비교")
    )
    envelope_data_state = str(
        (action_envelope.get("dataReadiness") or {}).get("dataState") or "partial"
    )
    stage_keys = unique_texts(stage.stage_key for stage in candidate_stages)
    action_groups = unique_texts(stage.action_group for stage in candidate_stages)
    action_levels = unique_texts(stage.action_level for stage in candidate_stages)
    tones = unique_texts(stage.tone for stage in candidate_stages)
    relation_types = unique_texts(
        relation.get("type") or relation.get("relationType")
        for relation in candidate_relations
    )
    evidence_roles = unique_texts(candidate.evidence_role for candidate in candidates)
    candidate_action_labels = unique_texts(
        relation.get("candidateActionLabel")
        or relation.get("candidate_action_label")
        or candidate.candidate_action_label
        for candidate, relation in zip(candidates, candidate_relations)
    )
    primary_actions = unique_texts(
        relation.get("primaryAction")
        or relation.get("primary_action")
        or candidate.primary_action
        for candidate, relation in zip(candidates, candidate_relations)
    )
    primary_action_labels = unique_texts(
        relation.get("primaryActionLabel")
        or relation.get("primary_action_label")
        or candidate.primary_action_label
        for candidate, relation in zip(candidates, candidate_relations)
    )
    action_level = action_levels[0] if len(action_levels) == 1 else "watch"
    review_level = review_level_for(action_level, envelope_data_state)
    return {
        "label": label,
        "tone": tones[0] if len(tones) == 1 else "watch",
        "basis": source_name,
        "selectedRuleId": "",
        "selectionRole": "typedb-relation-set-baseline-not-final-opinion",
        "finalDecisionOwner": "ai-hypothesis-competition",
        "candidateRuleIds": unique_texts([item.rule_id for item in matches if item.matched])[:12],
        "eligibleRuleIds": unique_texts([item.rule_id for item in candidates])[:12],
        "relationSetIds": unique_texts([item.rule_id for item in candidates])[:12],
        "excludedRuleIds": list((action_envelope.get("dataReadiness") or {}).get("excludedRuleIds") or []),
        "candidateDecisionStages": stage_keys[:8],
        "selectedInferenceTraceId": "",
        "decisionStage": stage_keys[0] if len(stage_keys) == 1 else "RELATION_SET_COMPARISON",
        "actionGroup": action_groups[0] if len(action_groups) == 1 else "multiRelation",
        "actionLevel": action_level,
        "reviewLevel": review_level,
        "reviewLevelLabel": REVIEW_LEVEL_LABELS[review_level],
        "dataState": envelope_data_state,
        "dataStateLabel": DATA_STATE_LABELS.get(envelope_data_state, DATA_STATE_LABELS["partial"]),
        "evidenceRole": evidence_roles[0] if len(evidence_roles) == 1 else "mixed",
        "decisionEffect": str(action_envelope.get("selectedDecisionEffect") or ""),
        "sourceRelationType": relation_types[0] if len(relation_types) == 1 else "",
        "sourceRelationTypes": relation_types,
        "stagePolicySource": inference_relation_policy_source(source_name),
        "judgementBlocked": bool(action_envelope.get("judgementBlocked")),
        "primaryAction": primary_actions[0] if len(primary_actions) == 1 else "",
        "primaryActionLabel": primary_action_labels[0] if len(primary_action_labels) == 1 else label,
        "candidateAction": candidate_action,
        "investmentViewAction": candidate_action,
        "executionAction": execution_action,
        # Preserve a source action only when every relation agrees on it.
        "sourceCandidateAction": materialized_candidate_action,
        "candidateActionLabel": candidate_action_labels[0] if len(candidate_action_labels) == 1 else "",
        "blockedActionLabels": [],
        "strengthenConditions": list(action_envelope.get("strengthenConditions") or []),
        "weakenConditions": list(action_envelope.get("invalidationConditions") or []),
        "nextChecks": list(action_envelope.get("nextChecks") or []),
        "notificationCategory": "",
        "notificationSeverity": "",
        **action_policy,
        "actionPolicyApplied": action_policy_applied,
        "nativeTypeDbReasoned": any(
            bool(relation.get("nativeTypeDbReasoned")) for relation in candidate_relations
        ),
        "actionEnvelope": action_envelope,
    }


def inference_relation_policy_source(source_name: str) -> str:
    if source_name == "typedbInferenceBox":
        return "typedbInferenceRelation"
    return "graphStoreInferenceRelation"


def action_policy_from_relation_or_facts(facts: Dict[str, object], relation: Dict[str, object]) -> Dict[str, object]:
    facts = facts or {}
    relation = relation or {}
    target_role = str(relation.get("targetRole") or relation.get("target_role") or "").strip()
    if not target_role:
        if facts.get("isWatchlist") is True or str(facts.get("source") or "").strip().lower() == "watchlist":
            target_role = WATCHLIST_TARGET_ROLE
        elif facts.get("isHolding") is True or str(facts.get("source") or "").strip().lower() == "holding":
            target_role = HOLDING_TARGET_ROLE
    action_policy = str(relation.get("actionPolicy") or relation.get("action_policy") or "").strip()
    allowed_actions = string_list(relation.get("allowedActions") or relation.get("allowed_actions"))
    blocked_actions = string_list(relation.get("blockedActions") or relation.get("blocked_actions"))
    if target_role == WATCHLIST_TARGET_ROLE:
        action_policy = action_policy or WATCHLIST_ACTION_POLICY
        allowed_actions = allowed_actions or list(WATCHLIST_ALLOWED_ACTIONS)
        blocked_actions = blocked_actions or list(WATCHLIST_BLOCKED_ACTIONS)
    return {
        "targetRole": target_role,
        "actionPolicy": action_policy,
        "allowedActions": allowed_actions,
        "blockedActions": blocked_actions,
    }


def string_list(value: object) -> List[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item or "").strip()]
    if value is None or value == "":
        return []
    if isinstance(value, tuple):
        return [str(item) for item in value if str(item or "").strip()]
    return [item.strip() for item in str(value).replace("\n", ",").split(",") if item.strip()]


def stage_key_for_inference(rule_id: str, relation: Dict[str, object]) -> str:
    return str((relation or {}).get("decisionStage") or "").strip()


def relation_for_match(match: OntologyRuleMatch, relations: List[Dict[str, object]]) -> Dict[str, object]:
    matched = next(
        (
            item
            for item in relations or []
            if str(item.get("ruleId") or "") == match.rule_id
            and str(item.get("type") or "") == match.relation_type
        ),
        None,
    )
    if matched:
        return matched
    return next((item for item in relations or [] if str(item.get("ruleId") or "") == match.rule_id), {})


def evidence_subgraph_packet(
    position: Position,
    facts: Dict[str, object],
    matches: List[OntologyRuleMatch],
    relations: List[Dict[str, object]],
    traces: List[Dict[str, object]],
) -> Dict[str, object]:
    symbol = str(position.symbol or facts.get("symbol") or "").upper().strip()

    def source_symbol(value: object) -> str:
        raw = str(value or "").strip()
        kind, separator, candidate = raw.partition(":")
        if separator and kind in {"stock", "crypto-asset"}:
            return candidate.upper()
        return ""

    target_id = next(
        (
            str(item.get("source") or "")
            for item in relations or []
            if isinstance(item, dict) and source_symbol(item.get("source")) == symbol
        ),
        "",
    )
    if not target_id and symbol:
        target_id = ("crypto-asset:" if str(position.market or "").upper() == "CRYPTO" else "stock:") + symbol
    target_kind = target_id.split(":", 1)[0] if ":" in target_id else "stock"
    nodes: Dict[str, Dict[str, object]] = {}

    def add_node(node_id: str, label: str, kind: str, **properties: object) -> None:
        if not node_id:
            return
        nodes[node_id] = {
            "id": node_id,
            "label": str(label or node_id),
            "kind": str(kind or "node"),
            "properties": {key: value for key, value in properties.items() if value not in (None, "", [], {})},
        }

    add_node(target_id, position.name or symbol, target_kind, symbol=symbol, market=position.market, sector=position.sector)
    edges: List[Dict[str, object]] = []
    for relation in relations or []:
        if not isinstance(relation, dict):
            continue
        source = str(relation.get("source") or target_id)
        target = str(relation.get("target") or "")
        add_node(
            source,
            relation.get("sourceLabel") or source,
            target_kind if source == target_id else "source",
            symbol=symbol if source == target_id else "",
        )
        add_node(
            target,
            relation.get("targetLabel") or target,
            str(relation.get("targetKind") or "inference"),
            ruleId=relation.get("ruleId"),
            polarity=relation.get("polarity"),
        )
        edges.append({
            "source": source,
            "target": target,
            "type": str(relation.get("type") or "INFERRED_RELATION"),
            "ruleId": str(relation.get("ruleId") or ""),
            "evidenceRole": evidence_role_from_relation(relation),
            "decisionStage": str(relation.get("decisionStage") or ""),
            "actionLevel": str(relation.get("actionLevel") or ""),
            "targetRole": str(relation.get("targetRole") or ""),
            "actionPolicy": str(relation.get("actionPolicy") or ""),
            "allowedActions": string_list(relation.get("allowedActions")),
            "blockedActions": string_list(relation.get("blockedActions")),
            "label": str(relation.get("aiInfluenceLabel") or relation.get("targetLabel") or ""),
        })
    return {
        "packetId": "ai-context:" + symbol if symbol else "ai-context",
        "target": {
            "id": target_id,
            "symbol": symbol,
            "name": position.name,
            "market": position.market,
            "sector": position.sector,
        },
        "nodes": list(nodes.values())[:24],
        "edges": edges[:32],
        "matchedRuleIds": [item.rule_id for item in matches if item.matched][:12],
        "traces": [
            {
                "id": str(item.get("id") or ""),
                "ruleId": str(item.get("ruleId") or ""),
                "label": str(item.get("label") or ""),
                "dataState": data_state_from_evidence(
                    usable=item.get("evidenceUsableForJudgement") is not False,
                    freshness_status=item.get("freshnessStatus"),
                    has_evidence=bool(item.get("matchedConditions") or item.get("evidenceRelationIds")),
                ),
                "matchedConditionIds": list(item.get("matchedConditionIds") or [])[:12],
                "evidenceRelationIds": list(item.get("evidenceRelationIds") or [])[:12],
            }
            for item in traces[:12]
            if isinstance(item, dict)
        ],
        "factSummary": {
            "profitLossRate": facts.get("profitLossRate"),
            "profitLossRateDeltaPct": facts.get("profitLossRateDeltaPct"),
            "ma5Distance": facts.get("ma5Distance"),
            "ma20Distance": facts.get("ma20Distance"),
            "ma60Distance": facts.get("ma60Distance"),
            "priceChangeRate": facts.get("priceChangeRate"),
            "volumeRatio": facts.get("volumeRatio"),
            "timeAdjustedVolumeRatio": facts.get("timeAdjustedVolumeRatio"),
            "tradeStrength": facts.get("tradeStrength"),
            "bidAskImbalance": facts.get("bidAskImbalance"),
            "foreignNetVolume": facts.get("foreignNetVolume"),
            "institutionNetVolume": facts.get("institutionNetVolume"),
            "individualNetVolume": facts.get("individualNetVolume"),
            "dataQuality": facts.get("dataQuality"),
            "targetRole": WATCHLIST_TARGET_ROLE if facts.get("isWatchlist") else (HOLDING_TARGET_ROLE if facts.get("isHolding") else ""),
        },
        "missingData": list(facts.get("missingData") or [])[:8],
    }
