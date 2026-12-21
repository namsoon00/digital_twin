"""V2 candidate construction from verified TypeDB relation contexts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import inspect
import json
import time
from typing import Dict, Iterable, Mapping

from digital_twin.modules.notifications.contracts import entry_wait_events, management_observation_assessment, typedb_context_observation_contract, typedb_review_observation_contract
from digital_twin.modules.market_data.contracts import freshness_from_snapshot_subject
from digital_twin.modules.model_registry.contracts import relation_lifecycle_transition_contract
from digital_twin.modules.reasoning.domain.independent_reasoning import IndependentReasoningRequest
from digital_twin.modules.reasoning.domain.rule_execution_proof import rule_execution_completed
from digital_twin.modules.reasoning.domain.investment_alert_coverage import reasoning_delivery_trigger
from digital_twin.modules.decisions.contracts import decision_synthesis_from_relation_context
from digital_twin.modules.decisions.contracts import reasoning_disposition_delivery, reasoning_disposition_requires_ai
from digital_twin.modules.notifications.contracts import CRYPTO_ONTOLOGY_SIGNAL, DEFAULT_CADENCE, HOLDING_TIMING, INVESTMENT_INSIGHT, MIN_CADENCE_MINUTES, PORTFOLIO_ONTOLOGY_SIGNAL, WATCHLIST_ONTOLOGY_SIGNAL
from digital_twin.modules.reasoning.domain.ontology_inference_context import portfolio_relation_context_from_snapshot, relation_contexts_from_snapshot
from digital_twin.modules.reasoning.domain.ontology_insights import build_investment_insight_events
from digital_twin.modules.notifications.contracts import holding_review_baseline_is_deliverable
from digital_twin.shared_kernel.parsing import parse_assignments
from digital_twin.modules.portfolio.contracts import AlertEvent


def _mapping(value: object) -> Dict[str, object]:
    return dict(value or {}) if isinstance(value, Mapping) else {}


def _text(value: object) -> str:
    return str(value or "").strip()


def _float_text(value: object) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    return ("%.2f" % number).rstrip("0").rstrip(".")


def _notification_contract_failure(relation, synthesis):
    assessment = management_observation_assessment({
        "ontologyRelationContext": relation, "v2DecisionSynthesis": synthesis.to_dict(),
    })
    if assessment.get("status") != "invalid":
        return {}
    return {**assessment, "accountId": synthesis.account_id, "symbol": synthesis.symbol,
            "synthesisId": synthesis.synthesis_id, "sourceAboxSnapshotId": synthesis.source_abox_snapshot_id,
            "inferenceGenerationId": synthesis.inference_generation_id}


class V2NotificationCadence:
    """Delivery-only cooldown; it never scores or changes an investment action."""

    def __init__(
        self,
        settings: Mapping[str, object],
        monitor_store,
        delivery_history_store=None,
    ):
        self.settings = dict(settings or {})
        self.monitor_store = monitor_store
        self.delivery_history_store = delivery_history_store
        self.cadence = parse_assignments(
            _text(self.settings.get("alertCadenceMinutes")),
            DEFAULT_CADENCE,
        )

    def minutes(self, event: AlertEvent) -> int:
        if event.rule == INVESTMENT_INSIGHT and _text(self.settings.get("notificationCooldownMinutes")):
            raw = self.settings.get("notificationCooldownMinutes")
        else:
            raw = self.cadence.get(event.rule, DEFAULT_CADENCE.get(event.rule, MIN_CADENCE_MINUTES))
        try:
            value = int(float(raw))
        except (TypeError, ValueError):
            value = MIN_CADENCE_MINUTES
        return max(MIN_CADENCE_MINUTES, value)

    def delivered_at_by_cadence_key(self, events: Iterable[AlertEvent]):
        candidates = list(events or [])
        provider = getattr(
            self.delivery_history_store,
            "delivered_cadence_timestamps",
            None,
        )
        if callable(provider):
            try:
                # Use the subjects already owned by these events, rather than
                # parsing opaque cadence keys or scanning every account's JSON.
                scopes = sorted({
                    (_text(event.account_id), _text(event.symbol).upper())
                    for event in candidates
                })
                parameters = inspect.signature(provider).parameters
                kwargs = (
                    {"account_symbols": scopes}
                    if scopes and all(account and symbol for account, symbol in scopes)
                    and "account_symbols" in parameters
                    else {}
                )
                if candidates and "delivered_since" in parameters:
                    # Older receipts cannot block any of these cooldowns. Keep
                    # the full longest window, including its boundary, rather
                    # than reading every historical multi-megabyte proof.
                    since = datetime.now(timezone.utc) - timedelta(
                        minutes=max(self.minutes(event) for event in candidates), seconds=1)
                    kwargs["delivered_since"] = since.isoformat().replace("+00:00", "Z")
                return dict(provider([event.cadence_key() for event in candidates], **kwargs) or {})
            except Exception:  # noqa: BLE001 - retain the conservative legacy gate on storage failure.
                pass
        return dict(getattr(self.monitor_store, "sent", {}) or {})

    def holding_review_is_active_or_delivered(self, account_id: str, symbol: str) -> bool:
        """Keep a missing first review retryable without creating steady churn."""

        provider = getattr(
            self.delivery_history_store,
            "active_or_delivered_holding_review_exists",
            None,
        )
        if not callable(provider):
            return False
        try:
            return bool(provider(account_id, symbol))
        except Exception:  # noqa: BLE001 - fail open so a useful first review is not lost.
            return False

    def ready(self, events: Iterable[AlertEvent], force: bool = False):
        candidates = list(events or [])
        if force:
            return candidates
        sent = self.delivered_at_by_cadence_key(candidates)
        now = datetime.now(timezone.utc).timestamp()
        ready = []
        for event in candidates:
            sent_at = sent.get(event.cadence_key())
            if not sent_at:
                ready.append(event)
                continue
            try:
                previous = datetime.fromisoformat(_text(sent_at).replace("Z", "+00:00")).timestamp()
            except (TypeError, ValueError):
                ready.append(event)
                continue
            if now - previous >= self.minutes(event) * 60:
                ready.append(event)
        return ready


class V2GraphDecisionCandidateBuilder:
    """Package TypeDB output for AI without invoking V1 monitoring logic."""

    def __init__(
        self,
        settings: Mapping[str, object],
        monitor_store,
        delivery_history_store=None,
        strategy_scenario_service=None,
    ):
        self.settings = dict(settings or {})
        self.strategy_scenario_service = strategy_scenario_service
        self.cadence = V2NotificationCadence(
            self.settings,
            monitor_store,
            delivery_history_store=delivery_history_store,
        )

    @staticmethod
    def _requested(request: IndependentReasoningRequest, symbol: str) -> bool:
        return not request.symbols or _text(symbol).upper() in set(request.symbols)

    @staticmethod
    def _signal_rule(relation: Mapping[str, object]) -> str:
        subject = _mapping(relation.get("subject"))
        facts = _mapping(relation.get("facts"))
        market = _text(subject.get("market") or facts.get("market")).upper()
        source_kind = _text(
            next((
                item.get("ruleSourceKind")
                for item in relation.get("activeRules") or relation.get("matchedRules") or []
                if isinstance(item, Mapping) and item.get("ruleSourceKind")
            ), "")
        ).lower()
        if market in {"CRYPTO", "COIN"} or source_kind == "crypto-asset":
            return CRYPTO_ONTOLOGY_SIGNAL
        source = _text(facts.get("source") or relation.get("targetRole")).lower()
        return WATCHLIST_ONTOLOGY_SIGNAL if source == "watchlist" or facts.get("isWatchlist") else HOLDING_TIMING

    @staticmethod
    def _notification_severity(relation: Mapping[str, object]) -> str:
        decision = _mapping(relation.get("decision"))
        plan = _mapping(relation.get("executionPlan"))
        severity = _text(
            plan.get("notificationSeverity")
            or decision.get("notificationSeverity")
        ).upper()
        return severity if severity in {"ALERT", "WATCH"} else ""

    def _base_event(self, snapshot, relation, synthesis, source_trigger=None):
        subject = _mapping(relation.get("subject"))
        facts = _mapping(relation.get("facts"))
        decision = _mapping(relation.get("decision"))
        source_trigger = _mapping(source_trigger)
        rule = V2GraphDecisionCandidateBuilder._signal_rule(relation)
        severity = V2GraphDecisionCandidateBuilder._notification_severity(relation)
        contract_payload = {
            "ontologyRelationContext": dict(relation),
            "v2DecisionSynthesis": synthesis.to_dict(),
        }
        if management_observation_assessment(contract_payload).get("status") == "invalid":
            return None
        context_observation = typedb_context_observation_contract(contract_payload)
        policy_baseline = {}
        management = synthesis.management_decision or {}
        if context_observation.get("messageClass") == "typedb-entry-wait-observation":
            wait = relation["entryWaitEvaluation"]
            reader = getattr(self.cadence.delivery_history_store, "entry_wait_receipt_baseline", None)
            if callable(reader):
                policy_baseline = reader(wait["accountId"], wait["symbol"], wait["worldId"])
            if entry_wait_events({**wait, "proofIdentityVerified": True, "entryWaitEvaluation": wait}, policy_baseline):
                severity = severity or "WATCH"
            else:
                # An unchanged wait must not mask a separate candidate.
                contract_payload["ontologyRelationContext"].pop("entryWaitEvaluation", None)
                relation = contract_payload["ontologyRelationContext"]
                context_observation = typedb_context_observation_contract(contract_payload)
        if management.get('resolutions'):
            reader = getattr(self.cadence.delivery_history_store, 'rule_policy_receipt_baseline', None)
            if callable(reader):
                policy_baseline = reader(synthesis.account_id, synthesis.symbol, management['worldId'])
            prior_ids = {r.get('ruleId') for r in (policy_baseline.get('decisionBrief') or {}).get('restrictions') or []}
            prior_ids.update(rid for entry in (policy_baseline.get('notificationIntentContinuity') or {}).values()
                             if entry.get('policyState') in {'applied', 'updated'} for rid in entry.get('sourceRuleIds') or [])
            if not management.get('responses') and not prior_ids.intersection(r['ruleId'] for r in management['resolutions']):
                return None
        review_observation = typedb_review_observation_contract(contract_payload)
        narrative_observation = context_observation or review_observation
        disposition_delivery = reasoning_disposition_delivery(contract_payload)
        requires_ai_judgement = reasoning_disposition_requires_ai(contract_payload)
        lifecycle_transition = _mapping(
            narrative_observation.get("relationLifecycleTransition")
            if narrative_observation
            else {}
        ) or relation_lifecycle_transition_contract(relation)
        first_holding_review = (
            requires_ai_judgement
            and
            holding_review_baseline_is_deliverable({
                "ontologyRelationContext": dict(relation),
                "v2DecisionSynthesis": synthesis.to_dict(),
            })
            and not self.cadence.holding_review_is_active_or_delivered(
                _text(getattr(snapshot, "account_id", "")),
                synthesis.symbol,
            )
        )
        opinion = (synthesis.rulebox_judgment or {}).get("marketOpinion") or {}
        if not severity and opinion.get("state") in {"selected", "conflict"}:
            severity = "WATCH"
        if not severity and first_holding_review:
            severity = "WATCH"
        if not severity and (lifecycle_transition.get("material") or lifecycle_transition.get("deliverable")):
            severity = "WATCH"
        if not severity and source_trigger.get("material"):
            severity = "WATCH"
        if not severity and context_observation.get("messageClass") == "typedb-management-policy":
            # TypeDB already selected a fresh, purpose-bound policy response.
            # This is notification priority, not a market action or forecast.
            severity = "WATCH"
        if not severity and context_observation.get('messageClass') == 'typedb-context-rule-observation':
            severity = 'WATCH'
        if (
            not severity
            and review_observation
            and synthesis.change_state in {
                "new-condition",
                "new-evidence",
                "improving",
                "worsening",
                "direction-changed",
            }
        ):
            severity = "WATCH"
        if not severity:
            return None
        if not narrative_observation and disposition_delivery.get("decision") == "suppress":
            return None
        if not narrative_observation and not synthesis.eligible_hypothesis_ids:
            return None
        symbol = synthesis.symbol
        name = _text(subject.get("name")) or symbol
        action = "NO_ACTION" if narrative_observation else synthesis.graph_candidate_action or "NO_ACTION"
        label = _text(decision.get("label")) or action
        if narrative_observation:
            if lifecycle_transition:
                lines = [
                    "관계 변화: " + _text(lifecycle_transition.get("changeLabel") or label),
                    "변화 이유: " + _text(lifecycle_transition.get("reason")),
                    "투자 행동: 관계 변화만으로 매수·매도 판단을 만들지 않음",
                ]
            else:
                lines = [
                    "TypeDB 관계 검토: " + label,
                    "투자 행동: 이 관계만으로 매수·매도 판단을 만들지 않음",
                ]
            if source_trigger:
                trigger_reasons = [
                    _text(item) for item in source_trigger.get("reasons") or [] if _text(item)
                ]
                lines.append(
                    "추론 시작 근거: "
                    + (", ".join(trigger_reasons[:3]) or "검증된 시장·근거 변화")
                )
        else:
            lines = [
                "TypeDB 판단 후보: " + label,
                "행동 대안: " + ", ".join(
                    alternative.action
                    for alternative in synthesis.alternatives
                    if alternative.execution_eligible
                ) if any(
                    alternative.execution_eligible
                    for alternative in synthesis.alternatives
                ) else "실행 가능한 행동 대안: 없음 · 검증 이력 축적 필요",
            ]
        current_price = _float_text(facts.get("currentPrice"))
        if current_price:
            lines.append("현재가: " + current_price)
        price_change = _float_text(facts.get("priceChangeRate"))
        if narrative_observation and price_change:
            lines.append("24시간 변동: " + price_change + "%")
        provider = _text(facts.get("quoteSource"))
        if narrative_observation and provider:
            lines.append("데이터 출처: " + provider)
        profit_loss = _float_text(facts.get("profitLossRate"))
        if profit_loss and not narrative_observation:
            lines.append("수익률: " + profit_loss + "%")
        if synthesis.missing_data:
            lines.append("판단 한계: " + ", ".join(synthesis.missing_data[:4]))
        metadata = {
            "reviewLevel": synthesis.review_level,
            "dataState": synthesis.data_state,
            "changeState": synthesis.change_state,
            "conflictState": synthesis.conflict_state,
            "validationState": (
                "reference-only"
                if context_observation
                else "review-only"
                if review_observation
                else "blocked" if synthesis.judgement_blocked else "conditional"
            ),
            "sourceAboxSnapshotId": synthesis.source_abox_snapshot_id,
            "inferenceGenerationId": synthesis.inference_generation_id,
            "selectedRuleId": synthesis.selected_rule_id,
            "reasoningEngineVersion": _text(self.settings.get("_reasoningEngineVersion")) or "v2",
            "reasoningEngineDeploymentId": _text(self.settings.get("_reasoningEngineDeploymentId")),
            "v2DecisionSynthesis": synthesis.to_dict(),
            "ontologyRelationContext": dict(relation),
            "ontologyPromptContext": _mapping(relation.get("promptContext")),
            "dataFreshness": freshness_from_snapshot_subject(
                snapshot,
                symbol,
                rule,
                settings=self.settings,
            ),
            "dataFreshnessRequired": True,
            "reasoningSourceObservedAt": _text(getattr(snapshot, "generated_at", "")),
            "firstHoldingReviewCandidate": first_holding_review,
            "hypothesisLifecycle": _mapping(relation.get("hypothesisLifecycle")),
            "relationLifecycleTransition": lifecycle_transition,
            "reasoningDeliveryTrigger": source_trigger,
            "reasoningDispositionDelivery": disposition_delivery,
            **({'rulePolicyReceiptBaseline': policy_baseline} if policy_baseline else {}),
        }
        if narrative_observation:
            metadata.update({
                "contextObservationDecision": narrative_observation,
                "notificationDecisionMode": narrative_observation["decisionMode"],
                "requiresAiJudgement": False,
            })
        else:
            metadata["requiresAiJudgement"] = requires_ai_judgement
        return AlertEvent(
            snapshot.account_id,
            snapshot.account_label,
            severity,
            rule,
            ":".join([
                snapshot.account_id,
                "v2-typedb-decision",
                symbol,
                synthesis.inference_generation_id or synthesis.synthesis_id,
            ]),
            name,
            [line for line in lines if line and not line.endswith(": ")],
            symbol,
            criteria=(
                [
                    (
                        "설정: TypeDB 관계가 생성·강화·약화·해제·만료될 때"
                        if lifecycle_transition
                        else "설정: TypeDB 참고 관찰 규칙의 시장 상태가 변경될 때"
                    ),
                    "감지: "
                    + _text(lifecycle_transition.get("changeLabel") or label)
                    + " · 투자 행동 판단 없음",
                ]
                if narrative_observation
                else [
                    "설정: TypeDB 규칙이 행동 대안과 근거 가설을 생성할 때",
                    "감지: " + label + " · 검증 가능 가설 " + str(len(synthesis.eligible_hypothesis_ids)) + "개",
                ]
            ),
            metadata=metadata,
        )

    def build(self, request, snapshots, previous_by_account, projection_results, force=False):
        del previous_by_account
        timings = {}
        context_count = 0

        def timed(stage, callback, *args, **kwargs):
            started = time.perf_counter()
            try:
                return callback(*args, **kwargs)
            finally:
                timings[stage] = timings.get(stage, 0) + round((time.perf_counter() - started) * 1000)

        base_events = []
        syntheses = []
        hypothesis_candidates = []
        notification_contract_failures = []
        for snapshot in snapshots or []:
            account_id = _text(getattr(snapshot, "account_id", ""))
            projection = _mapping(projection_results.get(account_id))
            inference = _mapping(projection.get("inferenceBox"))
            if not (
                inference.get("generationAligned")
                and inference.get("sourceAboxSnapshotId")
                and rule_execution_completed(inference)
            ):
                continue
            contexts = timed("relationContextMs", relation_contexts_from_snapshot,
                snapshot,
                self.settings,
                include_crypto_market_subjects=True,
                target_symbols=request.symbols,
            )
            context_count += len(contexts)
            for symbol, relation in contexts.items():
                if not self._requested(request, symbol):
                    continue
                synthesis = timed("synthesisMs", decision_synthesis_from_relation_context, account_id, relation)
                if self.strategy_scenario_service is not None:
                    scenarios = timed("scenarioWriteMs", self.strategy_scenario_service.observe,
                        synthesis.rulebox_judgment, getattr(snapshot, "generated_at", ""))
                    if scenarios:
                        synthesis.rulebox_judgment["strategyScenarios"] = scenarios
                        relation["strategyScenarios"] = scenarios
                syntheses.append(synthesis)
                failure = _notification_contract_failure(relation, synthesis)
                if failure:
                    notification_contract_failures.append(failure)
                hypothesis_candidates.append({
                    "context": {"ontologyRelationContext": dict(relation)},
                })
                source_trigger = reasoning_delivery_trigger(
                    request.source_events,
                    symbol,
                    changed_fields_by_symbol=_mapping(request.context).get(
                        "changedFieldsBySymbol"
                    ),
                )
                event = timed("eventContextMs", self._base_event,
                    snapshot,
                    relation,
                    synthesis,
                    source_trigger=source_trigger,
                )
                if event is not None:
                    base_events.append(event)

            portfolio_scope = bool(
                "PORTFOLIO" in set(request.context.get("subjectKinds") or [])
                and (not request.account_ids or account_id in request.account_ids)
            )
            if portfolio_scope:
                relation = timed("relationContextMs", portfolio_relation_context_from_snapshot, snapshot)
                if relation:
                    context_count += 1
                    synthesis = timed("synthesisMs", decision_synthesis_from_relation_context, account_id, relation)
                    syntheses.append(synthesis)
                    failure = _notification_contract_failure(relation, synthesis)
                    if failure:
                        notification_contract_failures.append(failure)
                    hypothesis_candidates.append({
                        "context": {"ontologyRelationContext": dict(relation)},
                    })
                    event = timed("eventContextMs", self._base_event, snapshot, relation, synthesis)
                    if event is not None:
                        event.rule = PORTFOLIO_ONTOLOGY_SIGNAL
                        base_events.append(event)

        detected = timed("insightPackagingMs", build_investment_insight_events_by_snapshot, snapshots, base_events)
        delivery_ready = timed("cadenceMs", self.cadence.ready, detected, force=force)
        delivery_ready_keys = {event.key for event in delivery_ready}
        for event in detected:
            metadata = dict(getattr(event, "metadata", {}) or {})
            metadata["preDecisionDeliveryCadence"] = {
                "version": "pre-decision-delivery-cadence-v1",
                "eligible": event.key in delivery_ready_keys,
                "minutes": self.cadence.minutes(event),
                "decisionBoundary": "delivery-only",
            }
            event.metadata = metadata
        if str(self.settings.get("_reasoningEngineVersion") or "").lower() == "v2":
            print("V2 candidate timings " + json.dumps({
                "requestId": request.request_id,
                "requestedSymbolCount": len(request.symbols), "contextCount": context_count, **timings,
            }, separators=(",", ":")), flush=True)
        return {
            "detected": detected,
            # Every material TypeDB candidate is judgment-ready. Delivery
            # cadence is evaluated after the immutable decision is persisted.
            "judgmentReady": detected,
            "deliveryReady": delivery_ready,
            "ready": detected,
            "syntheses": syntheses,
            "notificationContractFailures": notification_contract_failures,
            # Hypothesis capture is an audit boundary, not a notification
            # boundary. A quiet relation context must still become a durable
            # subject decision case even when no user alert is warranted.
            "hypothesisCandidates": hypothesis_candidates,
        }


def build_investment_insight_events_by_snapshot(snapshots, events):
    """Preserve account ownership when packaging graph signals as insights."""

    by_account = {}
    for event in events or []:
        by_account.setdefault(event.account_id, []).append(event)
    insights = []
    for snapshot in snapshots or []:
        account_insights = build_investment_insight_events(
            snapshot,
            by_account.get(_text(getattr(snapshot, "account_id", ""))) or [],
        )
        generated_at = _text(getattr(snapshot, "generated_at", ""))
        for insight in account_insights:
            if generated_at:
                insight.generated_at = generated_at
            insight.metadata = dict(insight.metadata or {})
            insight.metadata.setdefault("reasoningSourceObservedAt", generated_at)
        insights.extend(account_insights)
    return insights
