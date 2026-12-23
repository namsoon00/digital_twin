"""A bounded notification view of a frozen judgment and receipt comparison."""

from digital_twin.modules.reasoning.contracts import condition_execution_proven
from digital_twin.modules.notifications.domain.observation_market_snapshot import clock, decimal, numeric, quote_change_label, snapshot_facts
from digital_twin.modules.notifications.domain.alert_formatting import price_money
from digital_twin.modules.notifications.domain.relation_change_presentation import (
    FIELDS, OPERATORS, condition_clause, current_input_rows, measurement, model_input_change_rows,
)
from digital_twin.modules.notifications.domain.relation_observation_language import hypothesis_words, next_check_words
from digital_twin.modules.notifications.domain.relation_observation_proof import window_limitation, window_name, source_time
from digital_twin.modules.notifications.domain.rule_event_presentation import (
    ACTION_LABELS, event_conclusion, event_impact, qualification_notice, scoped_response_plan,
)
from digital_twin.modules.notifications.domain.rule_policy_lifecycle import release_conclusion
from digital_twin.modules.notifications.domain.rule_notice_evidence import bind_policy_notice
from digital_twin.modules.notifications.domain.rule_action_explanation import action_explanation, related_decision_measurements
from digital_twin.modules.notifications.domain.rule_notice_checks import continuing_risk_rows, grouped_rule_notice, pending_candidate_context
from .investment_notice_change import DecisionView, investment_notice_change
from .rule_context_event import verified_context_comparisons
from .rule_notice_check_title import rule_notice_check_title
from digital_twin.modules.notifications.domain.rule_entry_wait_presentation import entry_wait_presentation
from digital_twin.modules.notifications.domain.relation_notice_focus import (
    RULE_NAMES, changed_rule_rows, evidence_removal_reason, focus_relation_notice, measurement_roles, new_candidate_roles, notice_rule_ids,
)
from digital_twin.modules.notifications.domain.rule_observation_digest import (
    BUY_VALIDATION_PENDING_LEAD, added_risk_observations, compact_market_values, correction_digest, current_policy_lead,
    measurement_next_rows, observation_digest, observation_judgment, reactivation_detail,
)


from digital_twin.modules.notifications.domain.composed_rule_presentation import (
    number_comparison, selected_measurements, composition_explanation, composition_next, failed_measurement_names, saved_composition,
    removal_measurements, removal_measurement_text, removal_observation, removal_next_check, number_name,
)


VERSION = "compact-rulebox-v23"
MISSING_CHANGE_COMPARISON = "이번 변화의 비교 수치를 확인할 자료가 부족합니다."

MARKET_CHANGES = {
    "observed": "주가 흐름을 살펴볼 조건이 처음 확인됐습니다.",
    "reactivated": "전에 확인했던 주가 조건이 다시 성립했습니다.",
    "support-added": "앞선 판단을 뒷받침하는 근거가 추가됐습니다.",
    "support-removed": "앞선 판단을 뒷받침하던 근거가 약해졌습니다.",
    "counter-added": "앞선 판단에 다시 살펴볼 시장 조건이 추가됐습니다.",
    "counter-removed": "앞선 판단에 사용한 조건 일부가 이번 비교에서 빠졌습니다.",
    "invalidated": "앞선 판단에 쓰인 규칙 조건이 더 이상 성립하지 않습니다.",
    "expired": "앞선 판단에 쓰인 근거의 확인 기한이 지났습니다.",
}


def _unique(values):
    return list(dict.fromkeys(v for v in values if v))


def _conclusion(judgment, events):
    plan = scoped_response_plan(judgment)
    management = {'responses': plan.get('policyResponses') or []} if plan else judgment.get("managementDecision") or {}
    if management.get("responses"):
        return " · ".join(_unique(r.get("label") for r in management["responses"])) + "."
    groups = [*plan.get('reviewCandidates', []), *plan.get('pendingCandidates', [])] if plan else judgment.get('candidateGroups') or []
    actions = [ACTION_LABELS[r["action"]] for r in groups if r["action"] in ACTION_LABELS]
    blocked_codes = _unique(r.get('action') for r in plan.get('activeRestrictions') or []) if plan else judgment.get('blockedActions') or []
    blocked = [ACTION_LABELS[a] for a in blocked_codes if a in ACTION_LABELS]
    restriction = "·".join(blocked) + " 제한이 적용돼 있습니다." if blocked else ""
    if restriction:
        return restriction
    if len(actions) > 1:
        return "여러 대응 후보를 비교하고 있습니다."
    if actions:
        pending = any(not r.get("executionEligible") for r in groups)
        return actions[0] + " 검토에는 근거가 더 필요합니다." if pending else "다음 검토 대상은 " + actions[0] + "입니다."
    released = [e for e in events if e.get("policyState") == "released"]
    if released:
        return event_conclusion(released[0])
    return "지금은 흐름을 더 지켜볼 단계입니다."


def _window_measurement(window, older, condition, old_condition, symbol):
    if (window_limitation(window, condition, symbol) or window.get('hasSufficientHistory') is not True
            or numeric(window.get('priceChangePct')) is None):
        return ''
    prior = next((w for w in older if condition.get('releaseId') and condition.get('releaseId') == old_condition.get('releaseId')
                  and w.get('windowKey') == window.get('windowKey')
                  and w.get('hasSufficientHistory') is True and not window_limitation(w, old_condition, symbol)
                  and numeric(w.get('priceChangePct')) is not None
                  and source_time(w.get('knowledgeCutoffAt')) <= source_time(window.get('knowledgeCutoffAt'))), None)
    text = window_name(window.get('windowKey')) + ' 가격 등락 '
    if prior and numeric(prior['priceChangePct']) == numeric(window['priceChangePct']):
        return text + decimal(window['priceChangePct'], signed=True) + '% (이전 알림과 같음)'
    if prior:
        text += decimal(prior['priceChangePct'], signed=True) + '% → '
    text += decimal(window['priceChangePct'], signed=True) + '%'
    return text + (' (직전 알림 → 이번)' if prior else '')


def _purpose(events):
    policy = [e for e in events if e.get("purpose") in {"management-policy", "execution-constraint"}]
    selected = policy or events
    if any(e.get("managementResponseChanged") for e in selected):
        return "관리 규칙이 요구하는 대응 또는 목표가 새로 정해졌습니다."
    kinds = {e.get("changeKind") for e in selected}
    if policy:
        if len(policy) == 1:
            value = event_conclusion(policy[0])
            if len(value) <= 130:
                return value
        states = {e.get("policyState") for e in policy}
        return ("앞서 적용하던 관리 제한의 해제 조건이 확인됐습니다." if states == {"released"}
                else "관리 제한의 적용 조건이 새로 확인됐거나 달라졌습니다.")
    if len(kinds) == 1 and selected:
        value = event_conclusion(selected[0], include_qualification=False)
        if len(value) <= 130:
            return value
    return "이전 판단에 쓴 여러 조건이 달라졌습니다."


def _context_comparisons(current, events):
    rules = {r.get("id"): r for r in current.get("rules") or []}
    return [row for event in events for rid in event.get("sourceRuleIds") or []
            for row in verified_context_comparisons(current, event, rules.get(rid) or {})]


def _context_windows(current, events):
    return _unique(row["horizon"] for row in _context_comparisons(current, events))


def _market_purpose(events, failed, selections, current):
    if all(event.get("contextState") for event in events):
        windows = _context_windows(current, events)
        if windows:
            return "·".join(windows) + " 가격 변동률이 관찰 기준에 도달했습니다."
        if any(e.get("measurements") for e in events):
            return "이번 시장 관측값과 기준을 함께 확인할 수 없습니다."
        names = _unique(e.get("ruleLabel") for e in events if e.get("ruleLabel") not in (e.get("sourceRuleIds") or []))
        return names[0].rstrip(".") + "." if names else "시장 흐름에 새 변화가 확인됐습니다."
    kinds = {e.get("changeKind") for e in events}
    if failed:
        text = "기존 ‘" + "·".join(failed) + "’ 조건은 이번에 기준을 충족하지 않았습니다."
        if "reactivated" in kinds:
            text += " 다른 관찰 조건은 다시 성립했습니다."
        elif kinds & {"observed", "support-added"}:
            text += " 다른 관찰 조건은 새로 확인됐습니다."
        return text
    if len(kinds) != 1:
        return "앞선 판단에 쓰인 여러 근거가 달라졌습니다."
    kind = next(iter(kinds))
    removal = evidence_removal_reason(events, current)
    if removal:
        return removal
    if kind == "counter-added":
        labels = _unique(row["measurement"].get("conditionLabel") for row in selections)
        if len(labels) == 1 and len(labels[0]) <= 100:
            return labels[0].rstrip(".") + ". 이 근거로 앞선 판단을 다시 살펴봅니다."
    topics = _unique(hypothesis_words(e.get("hypothesis") or {})[0] for e in events)
    if len(topics) == 1 and topics[0] != "관찰 가설" and kind in {"counter-added", "counter-removed", "support-added", "support-removed"}:
        prefix = "‘" + topics[0] + "’"
        return (prefix + "에 " + MARKET_CHANGES[kind].removeprefix("앞선 판단에 ") if kind.startswith("counter-")
                else prefix + "을 " + MARKET_CHANGES[kind].removeprefix("앞선 판단을 "))
    return MARKET_CHANGES.get(kind, "판단에 쓰인 근거가 달라졌습니다.")


def _new_action_line(events):
    changes = [e["deliveryValue"] for e in events if (e.get("deliveryValue") or {}).get("allowed") is True
               and e["deliveryValue"].get("reasonCode") == "eligible-response-changed"]
    added = {action for row in changes for action in row.get("addedEligibleActions") or []}
    removed = {action for row in changes for action in row.get("removedEligibleActions") or []}
    if added & removed:
        return ""
    parts = []
    for actions, suffix in ((added, " 검토 조건이 새로 충족됐습니다."),
                            (removed, " 검토 대상에서 빠졌습니다.")):
        labels = [label for action, label in ACTION_LABELS.items() if action in actions]
        if labels:
            parts.append("·".join(labels) + suffix)
    return " ".join(parts)


def _pending_action_line(events, plan, quantity):
    pending = {r.get("action") for r in plan.get("pendingCandidates") or []
               if r.get("pendingReason") == "execution-qualification-pending"}
    added, removed = set(), set()
    for event in events:
        impact = event.get("decisionImpact") or {}
        if impact.get("status") == "changed":
            before = set((impact.get("previous") or {}).get("candidateActions") or [])
            after = set((impact.get("current") or {}).get("candidateActions") or [])
            added.update(after - before)
            removed.update(before - after)
    if quantity == 0:
        added.discard("HOLD")
    labels = [label for code, label in ACTION_LABELS.items() if code in added & pending]
    if labels and not removed and added <= pending:
        return "새 검토 대상은 " + "·".join(labels) + "입니다. 근거를 더 확인할 때까지 매매 판단은 보류합니다."
    return ""


def _measurements(current, previous, judgment, events, currency, transitions):
    before_rules = {r.get("id"): r for r in previous.get("rules", [])}
    for event in events:
        for rid in event.get('sourceRuleIds') or []:
            if rid not in before_rules and event.get('previousConditions'):
                before_rules[rid] = {'conditions': event['previousConditions']}
    cause_ids = {rid for e in events for rid in notice_rule_ids(e)}
    strategy_ids = {rid for e in events if e.get("strategyPhases") for rid in e.get("sourceRuleIds") or []}
    packet = {"current": current, "previous": previous, "customerEvents": events}
    roles = measurement_roles(packet)
    used = cause_ids
    changed, unchanged, reference = [], [], []
    unchanged.extend(row["text"] for row in _context_comparisons(current, events))
    for transition in transitions:
        for comparison in (transition.get("changeBasis") or {}).get("ruleComparisons") or []:
            if comparison.get("ruleId") not in cause_ids:
                continue
            changed.extend(model_input_change_rows(comparison))
            if not comparison.get("previous"):
                unchanged.extend(current_input_rows(comparison)[:1])
    seen = set()
    ordered_rules = sorted(current.get("rules", []), key=lambda r: r.get("id") not in cause_ids)
    def value_text(field, value):
        return decimal(value) + "%" if field in {"positionAccountWeight", "positionWeight"} else measurement(field, value, currency)
    for rule in ordered_rules:
        if (rule.get("id") not in used or (rule.get("id") not in strategy_ids
                and (rule.get("referenceOnly") or rule.get("evidenceUsableForJudgement") is False))):
            continue
        for condition in rule.get("conditions", []):
            field, actual = condition.get("field"), condition.get("observedValue")
            if (condition.get("judgementEvidenceUsable") is False
                    or condition.get("freshnessStatus") in {"stale", "expired", "missing", "unknown"}
                    or not (condition_execution_proven(condition) or condition.get("matched") is True
                            or condition.get('resolutionMatchedByTypeDB') is True)):
                continue
            if rule.get("id") in cause_ids and condition.get("modelSignalMatched"):
                prior = [c for c in before_rules.get(rule.get('id'), {}).get('conditions', [])
                         if c.get('conditionId') == condition.get('conditionId')]
                old_condition = prior[0] if len(prior) == 1 else {}
                for window in condition.get("sourceTemporalWindows") or []:
                    text = _window_measurement(window, old_condition.get('sourceTemporalWindows') or [],
                                               condition, old_condition, current.get('symbol'))
                    if not text:
                        continue
                    key = (rule.get("id"), window.get("windowKey"))
                    if key not in seen:
                        seen.add(key)
                        (changed if '→' in text else unchanged).append('규칙 입력: ' + text)
            condition_key = (rule.get("id"), condition.get("conditionId"), field)
            if field not in FIELDS or numeric(actual) is None or condition_key in seen:
                continue
            seen.add(condition_key)
            old = [c for c in before_rules.get(rule.get("id"), {}).get("conditions", [])
                   if c.get("field") == field and c.get("conditionId") == condition.get("conditionId")]
            older = old[0].get("observedValue") if len(old) == 1 else None
            is_cause = rule.get("id") in cause_ids
            has_change = is_cause and numeric(older) is not None and older != actual
            label = rule.get("label") if rule.get("label") != rule.get("id") else ""
            saved = condition.get("resolvedThreshold") or {}
            resolution = condition.get('resolutionMatchedByTypeDB') is True
            operator = condition.get('resolutionOperator') if resolution else condition.get('operator')
            text = number_comparison(field, numeric(actual), currency, target=numeric(saved.get("value")),
                                     operator=operator, prior=numeric(older) if has_change else None,
                                     criterion="해제 기준" if resolution else "기준")
            grouping = roles.get(rule.get("id")) or (label if len(cause_ids) > 1 else "")
            if grouping:
                text = str(grouping) + " · " + text
            at = condition.get("observedAt")
            if at and at != current.get("observedAt"):
                text += " · " + clock(at)
            (changed if has_change else unchanged if is_cause else reference).append(text)
    # Native policy responses carry their exact objective and bound values,
    # even when an old receipt did not keep condition detail.
    for response in (judgment.get("managementDecision") or {}).get("responses", []):
        if response.get("ruleId") not in cause_ids:
            continue
        objective = response.get("objective") or {}
        field = objective.get("field")
        if field in FIELDS and not any(isinstance(key, tuple) and key[0] == response.get("ruleId") and key[-1] == field for key in seen):
            is_cause = response.get("ruleId") in cause_ids
            (unchanged if is_cause else reference).append(("" if is_cause else "현재 판단 참고: ")
                             + FIELDS[field][0] + " 현재 " + value_text(field, response.get("observedValue"))
                             + " / 관리 목표 " + value_text(field, response.get("targetValue"))
                             + " " + {"<=": "이하", ">=": "이상"}.get(objective.get("operator"), ""))
    policy_values = []
    for response in (judgment.get("managementDecision") or {}).get("responses") or []:
        if response.get("ruleId") not in cause_ids:
            continue
        objective = response.get("objective") or {}
        field = objective.get("field")
        if field in FIELDS and numeric(response.get("observedValue")) is not None and numeric(response.get("targetValue")) is not None:
            policy_values.append("계좌 관리: " + FIELDS[field][0] + " " + value_text(field, response["observedValue"])
                + " / 해제 기준 " + value_text(field, response["targetValue"]) + " "
                + {"<=": "이하", ">=": "이상", "<": "미만", ">": "초과"}.get(objective.get("operator"), ""))
    exact = selected_measurements(judgment, (previous.get("decisionBrief") or {}).get("judgment") or {},
                               events, currency, limit=max(2, 4 - len(policy_values)), cause_only=True,
                               rule_labels={r.get("id"): r.get("label") for r in current.get("rules") or []})
    if exact:
        candidate_roles = new_candidate_roles(packet)
        known = {rid for s in exact for rid in (s["ruleId"], *s["nativeRuleIds"])}
        missing = set(candidate_roles) - known if len(exact) + len(policy_values) <= 2 else set()
        additional = selected_measurements(judgment, {}, [{"sourceRuleIds": sorted(missing)}],
                                           currency, limit=2, cause_only=True) if missing else []
        values, _ = compact_market_values(exact + additional, currency, snapshot_facts(current),
                                          roles={**candidate_roles, **roles})
        return "\n".join(values + policy_values[:2]), exact
    result = _unique(changed + unchanged + reference)
    return ("\n".join(result[:3]) if result else MISSING_CHANGE_COMPARISON), []


def _comparison(judgment, current, events):
    plan = scoped_response_plan(judgment)
    groups = [*plan.get('reviewCandidates', []), *plan.get('pendingCandidates', [])] if plan else judgment.get("candidateGroups") or []
    if groups and not any(g.get('executionEligible') for g in groups):
        return '연결된 가설의 예측 검증이 충분하지 않아 매매 대응은 아직 검토 단계입니다.'
    if len(groups) > 1:
        return "서로 다른 대응을 뒷받침하는 근거가 함께 있어 대안 비교가 남아 있습니다."
    if groups:
        ids = set(groups[0].get("hypothesisIds") or [])
        names = _unique(hypothesis_words(h)[0] for h in current.get("hypotheses", []) if h.get("id") in ids)
        readable = [n for n in names if n != "관찰 가설"]
        text = "·".join(readable[:2]) + "의 근거를 같은 대응 후보로 함께 검토합니다." if readable else "연결된 근거를 같은 대응 후보로 함께 검토합니다."
        if groups[0].get("counterEvidenceIds"):
            text += " 반대 근거도 있어 아래 확인 조건을 함께 봅니다."
        return text
    if judgment.get("managementDecision") or judgment.get("blockedActions"):
        return "계정에 설정한 관리 기준에 따른 대응입니다. 가격 전망에 따른 보유·매도 선택은 별도로 남아 있습니다."
    kinds = {e.get("changeKind") for e in events}
    if kinds & {"counter-added", "support-removed", "invalidated"}:
        return "기존 설명을 그대로 유지할 수 있는지 다시 확인해야 합니다. 위험 해소나 보유 유지로 해석하지 않습니다."
    return "조건의 성립과 이후 가격 예측의 적중은 구분해 확인합니다."


def _next(judgment, events, currency):
    hypothesis_next = ""
    if events and all(e.get('purpose') in {'hypothesis-evidence', 'context-evidence'} for e in events):
        for event in events:
            text = next_check_words((event.get('nextCheck') or {}).get('condition') or
                                    (event.get('hypothesis') or {}).get('falsificationContract'))
            if text and len(text) <= 150:
                hypothesis_next = text.rstrip('. ') + '.'
                return hypothesis_next
        return "이번 가설의 구체적인 재확인 기준은 상세 근거에서 확인합니다."
    targets = []
    for response in (judgment.get("managementDecision") or {}).get("responses", []):
        objective = response.get("objective") or {}
        field = objective.get("field")
        if field in FIELDS and numeric(response.get("targetValue")) is not None:
            targets.append((FIELDS[field][0] + " " + decimal(response["targetValue"]) + "% "
                            + {"<=": "이하", ">=": "이상"}.get(objective.get("operator"), ""))
                           if field in {"positionAccountWeight", "positionWeight"}
                           else condition_clause(field, objective.get("operator"), response["targetValue"], currency))
    if targets:
        return (" · ".join(targets[:2]) + "인지 새 자료에서 각각 확인합니다. 다른 제한 조건도 함께 재검사합니다."
                + (" 가설 확인: " + hypothesis_next if hypothesis_next else ""))
    if any(e.get('policyState') == 'released' for e in events):
        boundaries = [condition_clause(c['field'], c['operator'], c['resolvedThreshold']['value'], currency).replace("+", "")
                      if c['field'] in {'positionAccountWeight', 'positionWeight'}
                      else condition_clause(c['field'], c['operator'], c['resolvedThreshold']['value'], currency)
                      for e in events if e.get('policyState') == 'released' for c in e.get('conditions') or []
                      if c.get('resolutionMatchedByTypeDB') is True and c.get('field') in FIELDS
                      and numeric((c.get('resolvedThreshold') or {}).get('value')) is not None]
        return (' · '.join(_unique(boundaries)[:2]) + ' 조건이 다시 성립하는지 새 자료에서 확인합니다.' if boundaries
                else '새 자료에서 해제된 관리 조건이 다시 성립하는지 확인합니다.')
    restriction_ids = {r.get("ruleId") for r in judgment.get("restrictions") or []}
    cause_ids = {rid for e in events for rid in e.get("sourceRuleIds") or []}
    conditions = []
    for row in sorted(judgment.get("conditions") or [], key=lambda r: r.get("ruleId") not in cause_ids):
        field, target = row.get("field"), (row.get("resolvedThreshold") or {}).get("value")
        if row.get("ruleId") in restriction_ids and field in FIELDS and numeric(target) is not None:
            clause = condition_clause(field, row.get("operator") or "=", target, currency)
            if field in {"positionAccountWeight", "positionWeight"}:
                clause = clause.replace("+", "")
            conditions.append(clause)
    if conditions:
        return " · ".join(_unique(conditions)[:2]) + " 조건이 계속 성립하는지 새 자료에서 확인합니다. 각 제한은 별도로 재검사합니다."
    checks = _unique(list(judgment.get("nextChecks") or []) + [
        (e.get("hypothesis") or {}).get("falsificationContract") or (e.get("nextCheck") or {}).get("condition") for e in events])
    for value in checks:
        text = next_check_words(value)
        if text and len(text) <= 150:
            return text.rstrip(". ") + "."
    return "이번 규칙의 구체적인 재확인 기준이 기록되지 않았습니다. 상세 근거에서 확인이 필요합니다."


def _decision_validation(lead, explanation):
    limits = explanation.get("limits") or {}
    validation = explanation.get("buyValidation") or {}
    reasons = list(filter(None, [explanation.get("buyPriceWait"), validation.get("reason")]))
    if lead == BUY_VALIDATION_PENDING_LEAD and reasons:
        shared = explanation.get("limitHypotheses") or {}
        displayed = validation.get("hypothesisId")
        other_limits = [line for action, line in limits.items()
                        if not displayed or (action != "BUY" and shared.get(action) != displayed)]
        intro = "신규 매수 보류 · " if explanation.get("buyPriceWait") else "매수 검토 후보이며, 매수를 결정한 것은 아닙니다. "
        return intro + " ".join(reasons), other_limits
    rows, described = [], set()
    for action, line in limits.items():
        hypothesis = (explanation.get("limitHypotheses") or {}).get(action)
        if not hypothesis or hypothesis not in described:
            rows.append(line)
        if hypothesis:
            described.add(hypothesis)
    return lead, rows


def _current_use_lead(lead, explanation):
    price_wait = explanation.get("buyPriceWait")
    if lead == BUY_VALIDATION_PENDING_LEAD:
        intro = ("신규 매수 보류 · 현재가는 매수 대기 범위 안입니다. " if price_wait
                 else "매수 검토 후보이며, 매수를 결정한 것은 아닙니다. ")
        return intro + ((explanation.get("buyValidation") or {}).get("reason")
                        or "이 신호를 매수 판단에 쓸 수 있는지는 아직 확인되지 않았습니다.")
    if price_wait and explanation.get("range") and lead.startswith("지금은 흐름을 더 지켜볼 단계입니다."):
        return "신규 매수 보류 · " + price_wait
    return lead


def _observation_with_decision_context(observation, packet, brief, judgment, explanation, currency):
    grouped = grouped_rule_notice(observation, packet, judgment, currency,
                                  lead=_current_use_lead(observation["lead"], explanation))
    if grouped is not observation:
        return _with_review_context(grouped, packet, judgment, explanation)
    current, events = packet.get("current") or {}, packet.get("customerEvents") or []
    extra = related_decision_measurements(current, brief, judgment, events, currency)
    lead, limits = _decision_validation(observation["lead"], explanation)
    sections = []
    for key, title, rows in observation["sections"]:
        if key == "decision-impact" and extra and len(rows) < 7:
            rows = rows + ["현재 판단에 함께 쓰인 다른 규칙", *extra[:7 - len(rows)]]
        elif key == "decision-basis":
            rows = rows + limits
        sections.append((key, title, rows))
    return {**observation, "lead": lead, "sections": sections,
            "qualificationDetails": explanation.get("qualificationDetails") or []}


def _with_review_context(summary, packet, judgment, explanation):
    current = packet["current"]
    policy = current_policy_lead(current, scoped_response_plan(judgment))
    validation = (explanation.get("buyValidation") or {}).get("reason")
    limits = explanation.get("limits") or {}
    details = _unique([policy, explanation.get("buyPriceWait"), validation,
                       *(text for action, text in limits.items() if action != "BUY" or not validation)])
    if "BUY" in (current["decisionBrief"].get("blockedActions") or []):
        details.append("현재 신규 매수가 제한돼 있습니다.")
    return {**summary, "reviewContext": details}


def _watchlist_evidence_removed(summary, packet, change):
    """Say what left the judgment, without implying a failed market condition."""
    current = packet["current"]
    view = DecisionView.read(current)
    events = packet["customerEvents"]
    if (view is None or view.quantity != 0 or view.visible() or view.final != "NO_ACTION"
            or change["previousCandidates"] or change["previousAction"] not in (None, "NO_ACTION")
            or any(e.get("changeKind") != "support-removed" for e in events)
            or summary.get("ruleChecks")
            or not any(key == "decision-impact" and rows == [MISSING_CHANGE_COMPARISON]
                       for key, _, rows in summary["sections"])):
        return None
    brief = current["decisionBrief"]
    plan = scoped_response_plan(summary.get("judgment") or {})
    if ("BUY" in (brief.get("blockedActions") or [])
            or any(r.get("action") == "BUY" for key in ("activeRestrictions", "reviewCandidates", "pendingCandidates")
                   for r in plan.get(key) or [])):
        return None
    for event in events:
        ids = set(notice_rule_ids(event))
        verified = {r.get("ruleId") for r in event.get("ruleComparisons") or [] if r.get("comparison") == "verified"}
        if not ids or not ids <= verified:
            return None
    names = _unique(row["displayName"] for row in changed_rule_rows(packet))
    name = names[0] if len(names) == 1 and names[0] in RULE_NAMES.values() else "이전 판단"
    title = name + " 근거가 빠졌습니다"
    sections = []
    for key, heading, rows in summary["sections"]:
        if key in {"changed-rules", "decision-basis"}:
            continue
        if key == "notification-purpose":
            rows = ["이전 판단에서 참고한 신호를 이번에는 사용하지 않았습니다. 신호가 실제로 약해졌는지는 확인되지 않았습니다."]
        elif key == "decision-impact":
            heading, rows = "확인할 수 없는 정보", ["이 규칙의 실제 비교값과 기준을 확인할 수 없습니다."]
        elif key == "next-check-contract":
            rows = [text[:-1] + " 확인합니다." if text.endswith(("는지.", "인지.")) else text for text in rows]
        sections.append((key, heading, rows))
    return {**summary, "decisionChange": change, "title": title, "checkTitle": title,
            "lead": change["lead"], "sections": sections}


def compact_rulebox_summary(packet):
    events = packet.get("customerEvents") or []
    entry = next((e for e in events if e.get("purpose") == "entry-wait" and e.get("entryWaitState")), None)
    opinion_event = next((e for e in events if e.get("marketOpinion")), None)
    if opinion_event and entry is None and not any(e.get("policyState") or e.get("strategyPhases") or e.get("outcome") for e in events):
        from .rule_opinion_event import snapshot_opinion
        current, previous = packet.get("current") or {}, packet.get("previous") or {}
        opinion = snapshot_opinion(current)
        if opinion == opinion_event["marketOpinion"]:
            judgment = current["decisionBrief"]["judgment"]
            facts = snapshot_facts(current)
            currency = facts.get("currency") or ("USD" if current.get("market") == "US" else "KRW")
            values, _ = _measurements(current, previous, judgment, [opinion_event], currency, [])
            composed = saved_composition(judgment).get("compositions") or []
            relevant = [r for r in composed if r.get("ruleId") in opinion_event.get("sourceRuleIds", [])]
            reasons = _unique(r.get("label") for r in relevant)
            checks = _unique(r.get("nextCheck") for r in relevant)
            lead = ("가격 흐름과 별도 시장 자료의 조건이 함께 확인됐습니다." if opinion.get("action")
                    else "서로 다른 시장 조건이 충돌해 매매를 대기하는 의견입니다.")
            return {"version": VERSION, "lead": lead, "judgment": judgment,
                "checkTitle": ACTION_LABELS[opinion["action"]] + " 검토 조건" if opinion.get("action") else "서로 다른 판단 조건 확인",
                "sections": [("notification-purpose", "이번 의견이 나온 근거", reasons),
                    ("decision-impact", "판단에 쓰인 수치", values.splitlines()),
                    ("decision-basis", "성과 검증", ["기초 가설 검증 기준 충족 · 조합 성과는 별도 추적 중" if opinion.get("primaryHypothesesQualified") else "기초 가설과 규칙 조합의 성과를 추적 중입니다."]),
                    ("current-snapshot", "현재 시세", [price_money(numeric(facts.get("currentPrice")), currency)] if numeric(facts.get("currentPrice")) is not None else []),
                    ("next-check-contract", "다음 확인", checks)]}
    if entry is None:
        summary = _compact_rulebox_summary(packet)
        change = investment_notice_change(packet)
        if change and not summary.get("evidenceContract"):
            summary["decisionChange"] = change
        summary["checkTitle"] = rule_notice_check_title(summary, packet)
        if not change or summary.get("evidenceContract"):
            return summary
        if simplified := _watchlist_evidence_removed(summary, packet, change):
            return simplified
        story = summary.get("ruleDecisionStory") or {}
        sections = []
        review = summary.get("reviewContext", [summary["lead"]]) if change["finalAction"] == "NO_ACTION" else []
        # Removal-only notices can lack a grouped view even when a different
        # rule still supports the saved candidate. Do not confuse the two.
        candidate_rows, validation_rows = [], []
        if not summary.get("ruleChecks") and change["currentCandidates"] and all(
                e.get("changeKind") in {"support-removed", "counter-removed", "invalidated"} for e in events):
            current = packet["current"]
            currency = snapshot_facts(current).get("currency") or ("USD" if current.get("market") == "US" else "KRW")
            candidate_rows, validation_rows = pending_candidate_context(current, summary.get("judgment") or {}, currency)
        review_key = ("decision-basis" if any(k == "decision-basis" for k, _, _ in summary["sections"])
                      else "next-check-contract")
        for key, title, rows in summary["sections"]:
            if key == "notification-purpose" and story.get("evidenceReason"):
                rows = [story["evidenceReason"]]
            if key == review_key and (review or candidate_rows):
                title = "현재 검토 조건" if key == "decision-basis" else "검토 조건과 다음 확인"
                rows = list(dict.fromkeys([*candidate_rows, *validation_rows, *review, *rows]))
            sections.append((key, title, rows))
        if story:
            summary = {**summary, "ruleDecisionStory": {**story, "reason": story["evidenceReason"]}}
        return {**summary, "title": change["title"],
                "lead": change["lead"], "sections": sections}
    display = entry_wait_presentation(entry, packet.get("current"), packet.get("previous"))
    remaining = [e for e in events if e is not entry]
    if remaining:
        combined = compact_rulebox_summary({**packet, "customerEvents": remaining})
        sections = [("entry-wait-change", display["ruleTitle"], [*display["rows"], display["impact"]])]
        for key, title, rows in combined["sections"]:
            if key == "notification-purpose":
                sections.insert(0, (key, title, [display["reason"], *rows]))
            elif key == "next-check-contract":
                sections.append((key, title, [display["check"], *rows]))
            else:
                sections.append((key, title, rows))
        story = combined.get("ruleDecisionStory")
        if story:
            combined = {**combined, "ruleDecisionStory": {**story,
                "reason": display["reason"] + " " + story["reason"],
                "nextChecks": [display["check"], *story["nextChecks"]]}}
        return {**combined, "sections": sections, "checkTitle": display["title"] + " · 판단 근거 변화",
                "lead": display["lead"] + " " + combined["lead"]}
    return {"version": VERSION, "purpose": "entry-wait", "checkTitle": display["title"], "lead": display["lead"], "sections": [
        ("notification-purpose", "이번 알림이 온 이유", [display["reason"]]),
        ("decision-impact", "적용 규칙과 비교값", display["rows"]),
        ("decision-basis", "현재 검토 범위", [display["impact"]]),
        ("current-snapshot", "시세 기준", [display["sourceTime"]]),
        ("next-check-contract", "다음 확인", [display["check"]]),
    ]}


def _compact_rulebox_summary(packet):
    current, previous = packet.get("current") or {}, packet.get("previous") or {}
    events = packet.get("customerEvents") or []
    brief = current.get("decisionBrief") or {}
    judgment = brief.get("judgment") or {}
    if judgment and (judgment.get("authority") != "typedb-materialized-synthesis" or any(
            judgment.get(k) != current.get(k) for k in ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId"))):
        judgment = {}
    facts = snapshot_facts(current)
    currency = facts.get("currency") or ("USD" if current.get("market") == "US" else "KRW")
    price, daily, profit = numeric(facts.get("currentPrice")), numeric(facts.get("priceChangeRate")), numeric(facts.get("profitLossRate"))
    market = "가격 " + price_money(price, currency) if price is not None else "현재가 미확인"
    if daily is not None:
        label = quote_change_label(current)
        market += " (" + ("전일" if label == "전일 대비" else label) + " " + decimal(daily, signed=True) + "%)"
    quote_only = market
    if profit is not None and (numeric(facts.get("quantity")) or 0) > 0:
        market += " · 보유 수익률 " + decimal(profit, signed=True) + "%"
    from .rule_strategy_event import strategy_summary
    strategy_events = [e for e in events if e.get("strategyPhases")]
    plan = scoped_response_plan(judgment)
    policy_lead = current_policy_lead(current, plan)
    strategy = strategy_summary(packet, market, _measurements(current, previous, judgment, strategy_events, currency,
                                                                 packet.get("transitions") or [])[0]) if strategy_events else None
    if strategy:
        strategy["judgment"] = judgment
        if any(e.get("policyState") for e in events):
            strategy["lead"] = release_conclusion(packet) or policy_lead or _conclusion(judgment, events)
        elif policy_lead:
            strategy["lead"] = policy_lead + " " + strategy["lead"]
        return focus_relation_notice(bind_policy_notice(strategy, packet), packet)
    observation = observation_digest(packet, judgment, currency, VERSION) or correction_digest(packet, judgment, currency, VERSION)
    if observation and not any(row.get("decisionEffect") == "defer" for row in brief.get("checks") or []):
        explanation = action_explanation(current, brief, judgment, [], currency)
        return _observation_with_decision_context(observation, packet, brief, judgment, explanation, currency)
    released_lead = release_conclusion(packet)
    lead = released_lead or policy_lead or _conclusion(judgment, events)
    impact = ((packet.get('policyLifecycle') or {}).get('decisionImpact') or {}) if judgment else {}
    hypothesis_change = bool(events) and all(e.get('purpose') in {'hypothesis-evidence', 'context-evidence'} for e in events)
    evidence_only = hypothesis_change and not (impact.get('changedResponses') or impact.get('releasedRuleIds')
        or any(e.get("managementResponseChanged") for e in events))
    action = _new_action_line(events)
    context_only = hypothesis_change and all(e.get("contextState") for e in events)
    released_conditions = removal_measurements(current, previous, events)
    released_names = _unique(number_name(row["field"]) for row in released_conditions if row["failed"])
    missing = failed_measurement_names(events, current.get("symbol"), released_conditions) if evidence_only else []
    failed = _unique(released_names + missing)
    measurements, selections = _measurements(current, previous, judgment, events, currency, packet.get("transitions") or [])
    explanation = action_explanation(current, brief, judgment, selections, currency) if evidence_only and not context_only else {}
    focused_wait = explanation.get("range") and len(selections) == 2 and len(events) == 1 and not failed and not action and not policy_lead
    if observation and not focused_wait:
        return _observation_with_decision_context(observation, packet, brief, judgment, explanation, currency)
    if hypothesis_change:
        opposing = any(r.get("opposingDirections") for r in saved_composition(judgment).get("relationships") or [])
        rule_ids = {rid for event in events for rid in notice_rule_ids(event)}
        quantity = numeric(facts.get("quantity"))
        if quantity is not None and quantity > 0 and current.get("proofIdentityVerified") is True and not policy_lead:
            scoped_restrictions = {r.get("action") for r in plan.get("activeRestrictions") or []}
            names = [label for code, label in ACTION_LABELS.items() if code in scoped_restrictions]
            if names:
                policy_lead = "·".join(names) + " 제한이 적용돼 있습니다."
        lead = ("시장 흐름 관찰 알림입니다. 이번에는 추이를 지켜봅니다." if context_only
                else action or policy_lead or observation_judgment(plan, quantity, rule_ids, opposing))
    elif impact.get('changedResponses') and not released_lead and not policy_lead:
        lead = ' · '.join(_unique(r.get('label') for r in impact['changedResponses'])) + '.'
    prior_judgment = (previous.get("decisionBrief") or {}).get("judgment") or {}
    if (not released_lead and not policy_lead and not hypothesis_change and judgment.get("conclusionFingerprint") and judgment.get("conclusionFingerprint") == prior_judgment.get("conclusionFingerprint")
            and judgment.get("status") in {"management-response", "restriction-only"}):
        lead = "기존 관리 대응 유지: " + lead
    lifecycle = packet.get('policyLifecycle') or {}
    causes = {t.get('cause') for t in lifecycle.get('transitions') or []}
    target_changes = [t for transition in lifecycle.get('transitions') or [] for t in transition.get('targetChanges') or []]
    target_text = ' · '.join(FIELDS[t['field']][0] + ' 관리 목표 ' + decimal(t['previous']) + '% → ' + decimal(t['current']) + '%'
                            for t in target_changes[:2] if t['field'] in FIELDS)
    purpose = ('설정된 관리 목표가 바뀌어 해당 제한의 해제 기준을 충족했습니다. 시장 개선을 뜻하지 않습니다.'
               if released_lead and 'policy-target-changed' in causes else
               '새 자료에서 이전 관리 조건의 해제 기준을 충족한 사실을 확인했습니다.' if released_lead else
               '설정된 관리 목표가 바뀌었습니다. 시장이 새로 악화됐다는 뜻은 아닙니다.' if causes == {'policy-target-changed'} else
               '해제됐던 관리 조건이 다시 성립해 해당 대응을 재적용합니다.' if causes == {'policy-reapplied'} else
               '현재 자료에서 이 관리 대응의 적용을 처음 확인해 알려드립니다.' if causes == {'first-delivered-confirmation'} else
               (removal_observation(released_conditions, currency) or _market_purpose(events, failed, selections, current))
               if hypothesis_change else _purpose(events))
    together = ('해제된 관리 조건의 범위를 확인합니다. 매매 판단은 별도로 검토합니다.' if released_lead
                else _comparison(judgment, current, events))
    remaining = _unique(r.get('label') for r in impact.get('remainingResponses') or [])
    pending_change = _pending_action_line(events, plan, numeric(facts.get("quantity"))) if evidence_only else ""
    if evidence_only:
        changes = _unique(event_impact(e, brief, changes_only=True, current=current) for e in events
                          if (e.get("decisionImpact") or {}).get("status") == "changed")
        exclusions = _unique(qualification_notice(e) for e in events
                             if ((e.get("hypothesis") or {}).get("qualification") or {}).get("status") == "quarantined")
        if context_only:
            together = "이번 관찰로 새로 정해진 매매 대응은 없습니다."
        elif action:
            together = " ".join(filter(None, [policy_lead, "매매 시점과 수량은 아직 정해지지 않았습니다."]))
        elif pending_change:
            together = " ".join([pending_change, *exclusions])
        elif changes or exclusions:
            together = " ".join(_unique([*changes, *exclusions]))
        elif policy_lead:
            together = ("계좌 관리 기준은 이전과 같습니다. 새로 정한 매매 대응은 없습니다."
                        if all((e.get("decisionImpact") or {}).get("status") == "unchanged" for e in events)
                        else "매매 시점과 수량은 아직 정해지지 않았습니다.")
        elif all((e.get("decisionImpact") or {}).get("status") == "unchanged" for e in events):
            together = "이번 변화로 새로 정해진 매매 대응은 없습니다."
        else:
            together = "다음 자료에서 이 변화가 이어지는지 살펴봅니다."
        comparison = "여러 대응 후보의 근거를 비교 중입니다."
        if (judgment.get("comparisonRequired") is True and numeric(facts.get("quantity")) != 0
                and "비교 중인 대응" not in lead and comparison not in lead and not action):
            together = comparison if not (changes or exclusions) else together + " " + comparison
    elif remaining and not released_lead:
        together = ('유지 중인 관리 기준: ' if impact.get('status') == 'maintained' else '현재 적용 중인 관리 기준: ') + ' · '.join(remaining) + '.'
        if hypothesis_change:
            together += (' 이번 근거 변화로 관리 대응이 바뀌지는 않았습니다.' if impact.get('status') == 'maintained'
                         else ' 이번에 달라진 가설 근거와 별도로 적용되는 관리 기준입니다.')
    elif hypothesis_change and (judgment.get('candidateGroups') or judgment.get('blockedActions')):
        together = _conclusion(judgment, events)
    if not evidence_only:
        combined = composition_explanation(judgment, include_policy=not remaining)
        if combined:
            together = together + " " + combined
    next_text = _next(judgment, events, currency) if hypothesis_change else (
        composition_next(judgment, events, currency) or _next(judgment, events, currency))
    next_rows = []
    if context_only:
        windows = _context_windows(current, events)
        next_text = ("새 자료에서 " + "·".join(windows) + " 가격 변동률이 기준에 계속 해당하는지 확인합니다."
                     if windows else "새 자료에서 같은 시장 조건이 유지되는지 확인합니다.")
    elif released_conditions:
        next_text = removal_next_check(released_conditions, currency)
    elif failed:
        next_text = "다음 시세에서 " + "·".join(failed) + " 조건이 다시 성립하는지 확인합니다."
    elif selections and hypothesis_change:
        next_rows = measurement_next_rows(selections, currency, facts)
    # Separate rows survive the shared customer-language normalizer, which
    # deliberately folds whitespace inside a single prose row.
    measurement_rows = [target_text] if target_text else []
    if released_conditions:
        measurement_rows.extend(removal_measurement_text(row, currency) for row in released_conditions)
        if selections:
            measurement_rows.extend(measurements.splitlines()[:max(0, 4 - len(measurement_rows))])
    else:
        measurement_rows.extend(measurements.splitlines())
    if missing:
        measurement_rows.insert(0, "조건을 충족하지 않은 시점의 " + "·".join(missing) + " 수치는 확인할 수 없습니다.")
    current_use_lead = _current_use_lead(lead, explanation)
    lead, limits = _decision_validation(lead, explanation)
    decision_rows = [together, *limits]
    show_wait = focused_wait and not opposing
    if show_wait:
        lead, next_text = explanation["lead"], explanation["next"]
        next_rows = []
        purpose = explanation["reason"]
        measurement_rows = explanation["range"]
        decision_rows = explanation["support"] + limits
        if not decision_rows:
            decision_rows = [together]
    summary = focus_relation_notice(bind_policy_notice({"version": VERSION, "lead": lead, "judgment": judgment, "decisionImpact": impact,
        "qualificationDetails": explanation.get("qualificationDetails") or [],
        "sections": [("notification-purpose", "알림 이유", [purpose]),
                     ("decision-impact", "현재가와 대기 범위" if show_wait else "핵심 수치", measurement_rows),
                     ("decision-basis", "매수세와 검증 결과" if show_wait and limits else "함께 보면", decision_rows),
                     ("current-snapshot", "현재", [quote_only if evidence_only else market]),
                     ("next-check-contract", "다음 확인", next_rows or [next_text])]}, packet), packet)
    grouped = grouped_rule_notice(summary, packet, judgment, currency, lead=current_use_lead)
    if grouped is summary:
        if risk_rows := continuing_risk_rows(current, events, judgment, currency):
            index = next((i for i, section in enumerate(summary["sections"]) if section[0] == "decision-basis"),
                         len(summary["sections"]))
            summary["sections"].insert(index, ("continuing-risk-context", "계속 확인된 하락 위험", risk_rows))
        if added_risks := added_risk_observations(events, current, selections, currency):
            summary["observedChangeTitle"], (reason, *values) = added_risks
            summary["sections"] = [
                ("notification-purpose", "알림 이유", [reason]),
                ("decision-impact", "새로 확인한 위험 근거", values),
                *(section for section in summary["sections"] if section[0] not in {"notification-purpose", "decision-impact"}),
            ]
        elif detail := reactivation_detail(events, current, selections, currency):
            summary["sections"] = [(key, title, [*rows, detail] if key == "notification-purpose" else rows)
                                   for key, title, rows in summary["sections"]]
    return _with_review_context(grouped, packet, judgment, explanation) if grouped is not summary else grouped
