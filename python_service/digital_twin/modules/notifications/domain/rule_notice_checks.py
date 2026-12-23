"""Present frozen rule checks separately from that exact rule's past outcomes."""

from datetime import date

from digital_twin.modules.decisions.contracts import HYPOTHESIS_QUALIFICATION_PENDING
from digital_twin.modules.model_registry.contracts import is_entry_review_deferral_claim
from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven

from .alert_formatting import price_money
from .composed_rule_presentation import (
    AVERAGE_DAYS, FLOW_PARTIES, NUMBER_OPERATORS, _context, _usable_clock, number_comparison, reactivation_comparisons,
    removal_measurements, removal_measurement_text, removal_observation, removal_next_check, selected_measurements,
)
from .observation_market_snapshot import clock, decimal, numeric, snapshot_facts
from .relation_change_presentation import OPERATORS
from .relation_notice_focus import RULE_NAMES, SCOPE, changed_rule_rows, evidence_removal_reason, notice_rule_ids, plain_change_state, reactivation_limit, rule_display_name
from .relation_observation_language import hypothesis_words
from .relation_observation_proof import source_time
from .rule_event_presentation import ACTION_LABELS, event_impact, horizon_label
from .rule_observation_digest import (
    NO_ENTRY_LEAD, average_band_prices, compact_market_values, measured_bands, measurement_next_rows, verified_crossing_text,
    relative_performance_sentence,
)
from .investment_notice_change import DecisionView, qualification_pending_rules, unheld_holding_observation


BUY_WAIT_RULE = "graph.watchlist.pullback.entry.v1"
RECLAIM_RULE = "graph.price.reclaim.thesis_support.v1"
RECOVERY_RULE = "graph.watchlist.temporal.recovery_entry.v1"
RULE_MEANINGS = {
    RECLAIM_RULE: "주가가 이동평균 위에 있는지 봅니다.",
    BUY_WAIT_RULE: "주가가 평균선 주변의 대기 범위에 있는지 봅니다.",
    RECOVERY_RULE: "저점에서 반등한 뒤 상승이 이어지는지 봅니다.",
}
CONFIRMATIONS = {"처음 확인", "조건 충족", "지지 근거 추가"}
CONFIRMING_KINDS = {"observed", "reactivated", "support-added"}
RATE_PERIODS = {"delta1dBp": "직전 기록보다", "delta5dBp": "5회 전 기록보다"}
EVENT_REASONS = {
    "observed": "조건이 처음 확인됐습니다.",
    "reactivated": "조건이 다시 확인됐습니다.",
    "support-added": "을 살펴볼 조건이 하나 더 확인됐습니다.",
    "support-removed": "을 볼 때 쓰던 조건 일부가 이번 판단에서 빠졌습니다.",
    "counter-added": "의 판단을 다시 살펴볼 시장 조건이 확인됐습니다.",
    "counter-removed": "을 볼 때 주의하던 조건 일부가 이번 판단에서 빠졌습니다.",
    "mixed-evidence": "을 볼 때 쓰던 조건 여러 개가 바뀌었습니다.",
    "invalidated": "을 뒷받침하던 조건이 더 이상 충족되지 않습니다.",
    "expired": "에 쓰인 근거의 확인 기한이 지났습니다.",
}


def exact_rule_qualification(rule, hypothesis):
    claim, owner = rule.get("claimContract") or {}, hypothesis.get("claimContract") or {}
    keys = ("ruleId", "claimContractId", "ruleFingerprint")
    if (claim.get("claimType") == "market-hypothesis" and claim.get("ruleId") == rule.get("id")
            and all(claim.get(key) and owner.get(key) == claim[key] for key in keys)):
        return hypothesis.get("qualification") or {}
    return {}


def continuing_risk_rows(current, events, judgment, currency):
    """Keep a verified risk owner visible when only its counter evidence leaves."""
    from .investment_notice_signal import verified_rule_directions

    if not DecisionView.read(current) or not events or not all(
            e.get("purpose") == "hypothesis-evidence" and e.get("changeKind") == "counter-removed"
            and e.get("eligible") is True and all(k not in e or e[k] == current[k] for k in SCOPE)
            for e in events):
        return []
    owners = {rid for e in events for rid in set(e.get("sourceRuleIds") or []) - set(notice_rule_ids(e))
              if any(r.get("ruleId") == rid and r.get("comparison") == "verified" for r in e.get("ruleComparisons") or [])}
    risks = {rid for rid, directions in verified_rule_directions(current, owners).items()
             if "sell-trim-favorable" in directions}
    selections = selected_measurements(judgment, {}, [{"sourceRuleIds": sorted(risks)}], currency,
                                       limit=4, cause_only=True, rule_labels={}) if risks else []
    selections = [s for s in selections if s["ruleId"] in risks]
    values, _ = compact_market_values(selections, currency, snapshot_facts(current))
    investor = (current.get("marketSignalCoverage") or {}).get("investor") or {}
    at = source_time(investor.get("sourceAsOf"))
    if investor.get("isEstimate") is True and at and any(
            s["field"] in FLOW_PARTIES and _usable_clock(s["measurement"]) == at for s in selections):
        values.append("투자자 수급은 장중 추정치입니다.")
    return values


def _performance(rule, current):
    if is_entry_review_deferral_claim(rule.get("claimContract")):
        return "같은 회복 신호에서 즉시 진입과 대기 후 재검토를 비교합니다."
    results = [result for h in current.get("hypotheses") or []
               if (result := exact_rule_qualification(rule, h))]
    if not results or any(result != results[0] for result in results[1:]):
        return "같은 규칙 버전의 개별 성과 기록이 없습니다."
    result = results[0]
    count, rate = numeric(result.get("decisiveOutcomeCount")), numeric(result.get("directionalHitRate"))
    if count is None or not count.is_integer() or count <= 0 or rate is None or not 0 <= rate <= 1:
        return "아직 판정 가능한 개별 성과가 없습니다."
    policy = result.get("policy") or {}
    floor, required = numeric(policy.get("activeFloor")), numeric(policy.get("activeMinHitRate"))
    horizon = numeric(result.get("primaryHorizonMinutes"))
    window = "신호 " + horizon_label(horizon) + " 뒤 · " if horizon and horizon > 0 and horizon.is_integer() else ""
    row = window + decimal(count, 0) + "건 · 방향 적중률 " + decimal(rate * 100) + "%"
    if required is not None and 0 < required <= 1 and rate < required:
        row += " · 적중률 기준 " + decimal(required * 100) + "% 미달"
    if floor is not None and count < floor:
        row += " · 표본 기준 " + decimal(floor, 0) + "건 미달"
    return row


def _qualification_deferral_rows(current, brief, groups, active):
    """Explain a saved qualification delay even when no candidate was published."""
    disposition = (brief.get("dispositionCode"), brief.get("executionDisposition"))
    pending = disposition == (HYPOTHESIS_QUALIFICATION_PENDING, "hypothesis-qualification-required")
    research_only = disposition == ("HYPOTHESIS_RESEARCH_ONLY", "hypothesis-research-only")
    unheld = pending and unheld_holding_observation(current)
    view = DecisionView.read(current)
    waiting = {action: ids for action, ids in qualification_pending_rules(current).items()
               if view and action in view.visible()} if pending else {}
    if (not (pending or research_only) or brief.get("action") != "NO_ACTION" or brief.get("finalActionSelected") is not False
            or (brief.get("candidateActions") != [] and not (unheld or waiting))):
        return []
    rows = (["이 신호는 관심종목 관찰 근거이며 신규 매수 후보는 아닙니다. 성과 검증도 아직 진행 중입니다."] if unheld
            else ["종합 판단에서는 근거의 성과 검증 기준을 아직 충족하지 않아 매매 후보로 선정하지 않았습니다."] if pending and not waiting else [])
    excluded = {row.get("ruleId") for row in brief.get("unavailableCandidates") or []
                if row.get("exclusionReasons") == ["no-eligible-linked-hypothesis"]}
    unqualified = {row.get("ruleId") for row in brief.get("unavailableCandidates") or []
                   if row.get("exclusionReasons") == ["outside-allowed-actions"]
                   and any(h.get("executionEligible") is False and h.get("qualification") in {"shadow", "observed", "limited-active"}
                           for h in row.get("hypotheses") or [])}
    candidate_groups = (brief.get("judgment") or {}).get("candidateGroups") or []
    for group in groups:
        rule = active.get(group["ruleId"]) or {}
        linked = [candidate for candidate in candidate_groups
                  if candidate.get("executionEligible") is False
                  and group["ruleId"] in (candidate.get("supportingRuleIds") or [])
                  and candidate.get("action") in ACTION_LABELS
                  and (not unheld or candidate.get("action") == "HOLD")
                  and (not waiting or group["ruleId"] in waiting.get(candidate.get("action"), set()))]
        continuing = pending and not group["trigger"] and group["state"] == "현재도 적용 중" and bool(linked)
        if ((waiting and not linked) or not (continuing or (group["trigger"] and group["state"] in CONFIRMATIONS | {"반대 근거 추가"}))
                or rule.get("matched") is not True or rule.get("evidenceUsableForJudgement") is not True
                or rule.get("referenceOnly") or not rule_notice_execution_proven(rule)):
            continue
        linked_ids = {hid for candidate in linked for hid in candidate.get("hypothesisIds") or []}
        matched = [(hypothesis.get("id"), q) for hypothesis in current.get("hypotheses") or []
                   if not (continuing or unheld or waiting) or hypothesis.get("id") in linked_ids
                   if (q := exact_rule_qualification(rule, hypothesis))]
        results = [q for _, q in matched]
        if not results or any(q != results[0] for q in results[1:]):
            if ((pending and group["trigger"]) or (research_only and group["ruleId"] in unqualified)):
                label = group["title"] + ": " if len(groups) > 1 else ""
                rows.append(label + "이번에 확인된 규칙의 개별 성과 검증 기록은 확인되지 않았습니다.")
                if len(rows) == 3:
                    break
            continue
        q = results[0]
        count = numeric(q.get("decisiveOutcomeCount"))
        policy = q.get("policy") or {}
        floor, required = numeric(policy.get("activeFloor")), numeric(policy.get("activeMinHitRate"))
        rate = numeric(q.get("directionalHitRate"))
        quarantined = research_only and q.get("status") == "quarantined" and group["ruleId"] in excluded
        research_unqualified = research_only and group["ruleId"] in unqualified
        if not quarantined and not ((pending or research_unqualified) and q.get("status") in {"shadow", "observed", "limited-active"}):
            continue
        details = []
        if quarantined:
            details.append("이 신호는 성과 재검증 중이며 매매 후보에서 제외됐습니다")
        if count is not None and count >= 0 and count.is_integer():
            if floor is not None and floor.is_integer() and count < floor:
                details.append("성과 판정 사례 " + decimal(count, 0) + "건 / 최소 " + decimal(floor, 0) + "건 필요")
            if count > 0 and rate is not None and required is not None and 0 <= rate < required <= 1:
                if not (floor is not None and floor.is_integer() and count < floor):
                    details.append("성과 판정 사례 " + decimal(count, 0) + "건")
                details.append("과거 방향 적중률 " + decimal(rate * 100) + "% / 기준 " + decimal(required * 100) + "% 미달")
        if details:
            label = group["title"] + ": " if len(groups) > 1 else ""
            if research_unqualified:
                label = rule_display_name(rule, group["title"]) + ": "
            if unheld:
                label += "관찰 근거의 "
            elif continuing or waiting:
                matched_ids = {hid for hid, _ in matched}
                actions = "·".join(dict.fromkeys(ACTION_LABELS[candidate["action"]] for candidate in linked
                                                 if matched_ids.intersection(candidate.get("hypothesisIds") or [])))
                label += actions + " 검토 근거의 "
            rows.append(label + " · ".join(details) + ".")
            if len(rows) == 3:
                break
    return rows


def pending_candidate_context(current, judgment, currency):
    """Explain a still-matched candidate independently of a removed alert premise."""
    view = DecisionView.read(current)
    brief = current.get("decisionBrief") or {}
    if (not view or view.final != "NO_ACTION" or judgment != brief.get("judgment")
            or brief.get("dispositionCode") != HYPOTHESIS_QUALIFICATION_PENDING
            or brief.get("executionDisposition") != "hypothesis-qualification-required"):
        return [], []
    active = {r["id"]: r for r in current.get("rules") or [] if r.get("id")}
    groups, rows = [], []
    for action, ids in qualification_pending_rules(current).items():
        if action not in view.visible():
            continue
        for rid in sorted(ids):
            rule = active.get(rid) or {}
            if (rule.get("matched") is not True or rule.get("evidenceUsableForJudgement") is not True
                    or rule.get("referenceOnly") or not rule_notice_execution_proven(rule)
                    or (rule.get("claimContract") or {}).get("claimType") != "market-hypothesis"):
                continue
            selections = selected_measurements(judgment, {}, [{"sourceRuleIds": [rid]}], currency,
                                              limit=8, cause_only=True, rule_labels={}, show_missing_previous=False)
            if not selections or any(s["ruleId"] != rid or not _usable_clock(m := s["measurement"])
                    or m.get("operator") not in NUMBER_OPERATORS or numeric(m.get("expectedValue")) is None
                    or not NUMBER_OPERATORS[m["operator"]](numeric(m["observedValue"]), numeric(m["expectedValue"]))
                    for s in selections):
                continue
            values, _ = compact_market_values(selections, currency, snapshot_facts(current))
            title = rule_display_name(rule)
            rows.append(ACTION_LABELS[action] + " 검토 이유: " + title + " 조건이 충족됐습니다. " + " / ".join(values) + ".")
            groups.append({"ruleId": rid, "title": title, "state": "현재도 적용 중", "trigger": False})
            if len(groups) >= 2:
                return rows, _qualification_deferral_rows(current, brief, groups, active)
    return rows, _qualification_deferral_rows(current, brief, groups, active)


def _excluded_support(rule_id, brief, quantity):
    if any(row.get("ruleId") == rule_id and row.get("decisionEffect") == "support"
           for row in brief.get("candidates") or []):
        return []
    return list(dict.fromkeys(row["action"] for row in brief.get("unavailableCandidates") or []
                if row.get("ruleId") == rule_id and row.get("decisionEffect") == "support"
                and row.get("action") in ACTION_LABELS and (quantity != 0 or row["action"] != "HOLD")
                and row.get("exclusionReasons") == ["outside-allowed-actions"]))


def _role(rule_id, brief, changes, quantity):
    if not changes or all(row["state"] in CONFIRMATIONS for row in changes):
        if any(row.get("ruleId") == rule_id and row.get("decisionEffect") == "defer" for row in brief.get("checks") or []):
            return "매수 대기 조건" if rule_id == BUY_WAIT_RULE else "추가 확인 조건"
        if excluded := _excluded_support(rule_id, brief, quantity):
            return "·".join(ACTION_LABELS[a] for a in excluded) + " 후보에는 미반영"
        actions = [row["action"] for row in brief.get("candidates") or [] if row.get("ruleId") == rule_id
                 and row.get("decisionEffect") == "support"
                 and row.get("action") in ACTION_LABELS
                 and row.get("exclusionReasons") in (None, [], ["outside-allowed-actions"])]
        if quantity == 0 and rule_id == RECLAIM_RULE and actions == ["HOLD"]:
            return "회복 흐름을 보는 근거"
        actions = [a for a in actions if a != "HOLD" or quantity != 0]
        if actions:
            return "·".join(ACTION_LABELS[a] for a in dict.fromkeys(actions)) + " 검토 근거"
    return next((row["role"] for row in changes if row["role"]
                 and (quantity != 0 or ACTION_LABELS["HOLD"] not in row["role"])), "")


def _named_counter_reason(events, current):
    kinds = {e.get("changeKind") for e in events}
    if kinds not in ({"counter-added"}, {"counter-removed"}):
        return ""
    kind, = kinds
    links = set()
    for event in events:
        owners = event.get("sourceRuleIds") or []
        changed = {((row.get("evidence") or {}).get("ruleId")) for change in event.get("evidenceChanges") or []
                   if change.get("kind") == kind for row in change.get("evidence") or []}
        if len(owners) != 1 or not changed or not (changed | set(owners)) <= RULE_NAMES.keys():
            return ""
        links.update((owner, other) for owner in owners for other in changed if owner != other)
    buy = {row.get("ruleId") for row in (current.get("decisionBrief") or {}).get("candidates") or []
           if row.get("action") == "BUY" and row.get("decisionEffect") == "support"}
    if kind == "counter-added":
        # Reciprocal evidence links describe the same conflict. Explain it from the candidate's side.
        links = {(owner, other) for owner, other in links if owner in buy}
    if len(links) != 1:
        return ""
    owner, other = links.pop()
    if kind == "counter-added":
        return ("‘" + RULE_NAMES[other] + "’이 함께 확인돼, ‘" + RULE_NAMES[owner]
                + "’ 판단에 쓰인 조건을 다시 살펴봅니다."
                + (" 금리와 주가 사이의 원인은 확인되지 않았습니다." if other == "graph.macro.rate.rise.confirmed_risk.v1" else ""))
    return ("‘" + RULE_NAMES[other] + "’ 신호가 이번 판단에서 빠졌습니다. ‘" + RULE_NAMES[owner]
            + "’은 새 자료에서 다시 확인할 조건입니다. 시장 상황이 좋아졌다는 뜻은 아닙니다.")


def _relative_witness(rule_id, active, judgment, currency):
    rule = active.get(rule_id) or {}
    if (not rule_notice_execution_proven(rule) or rule.get("matched") is not True
            or rule.get("evidenceUsableForJudgement") is not True or rule.get("referenceOnly")):
        return None
    comparisons = []
    for selected in selected_measurements(judgment, {}, [{"sourceRuleIds": [rule_id]}], currency,
                                           limit=None, cause_only=True, rule_labels={}):
        if selected["ruleId"] != rule_id or selected["field"] != "relativeReturnPct":
            continue
        row = selected["measurement"]
        context = row.get("context") or {}
        value, target = numeric(row.get("observedValue")), numeric(row.get("expectedValue"))
        compare = NUMBER_OPERATORS.get(row.get("operator"))
        if (context.get("comparisonWindow") == "session-change" and context.get("proxySymbol")
                and all(numeric(context.get(k)) is not None for k in ("stockChangeRate", "proxyChangeRate"))
                and value and target is not None and compare and compare(value, target) and _usable_clock(row)):
            comparisons.append(selected)
    return comparisons[0] if len(comparisons) == 1 else None


def _relative_counter_evidence(events, active, judgment, currency):
    if not events or any(e.get("changeKind") != "counter-added" for e in events):
        return "", "", "", None
    added = set()
    for event in events:
        verified = {r.get("ruleId") for r in event.get("ruleComparisons") or [] if r.get("comparison") == "verified"}
        causes = {(row.get("evidence") or {}).get("ruleId") for change in event.get("evidenceChanges") or []
                  if change.get("kind") == "counter-added" for row in change.get("evidence") or []
                  if row.get("change") == "added"}
        if not causes or None in causes or not causes <= verified:
            return "", "", "", None
        added.update(causes)
    if len(added) != 1 or not (cause := _relative_witness(next(iter(added)), active, judgment, currency)):
        return "", "", "", None
    row = cause["measurement"]
    context = row["context"]
    proxy = str(context["proxySymbol"])
    both_down = all(numeric(context[k]) < 0 for k in ("stockChangeRate", "proxyChangeRate"))
    value = numeric(row["observedValue"])
    title = relative_performance_sentence(proxy, value, both_down=both_down, compact=True)
    title = title + " · 기준 충족" if len(title) <= 54 else ""
    owners = {rid for e in events for rid in e.get("sourceRuleIds") or []} - added
    claim = (active[cause["ruleId"]].get("claimContract") or {})
    direction = claim.get("expectedDirection") if claim.get("ruleId") == cause["ruleId"] else None
    # A counter link can oppose a risk hypothesis as well as a support
    # hypothesis. Its relationship role alone does not imply market risk.
    if direction == "risk" and value < 0:
        meaning = "기준을 충족해 새 주의 근거가 됐습니다."
    elif direction == "support" and value > 0:
        meaning = "기준을 충족해 기존 판단과 비교할 상대 강세 근거가 됐습니다."
        if len(owners) == 1:
            rid = next(iter(owners))
            owner = active.get(rid) or {}
            owner_claim = owner.get("claimContract") or {}
            if (owner_claim.get("ruleId") == rid and owner_claim.get("expectedDirection") == "risk"
                    and owner.get("matched") is True and owner.get("evidenceUsableForJudgement") is True
                    and not owner.get("referenceOnly") and rule_notice_execution_proven(owner)):
                meaning = "기준을 충족해 기존 하락 위험 판단의 반대 근거가 됐습니다."
    else:
        meaning = "기준을 충족해 기존 판단과 비교할 근거가 추가됐습니다."
    reason = relative_performance_sentence(proxy, value, both_down=both_down) + " " + meaning
    reference = ""
    reference_witness = None
    if len(owners) == 1 and (owner := _relative_witness(next(iter(owners)), active, judgment, currency)):
        if owner["measurement"]["context"].get("proxySymbol") != proxy:
            context_values, _ = compact_market_values([owner], currency)
            reference = context_values[0] + ". 이번 알림을 보낸 조건은 아닙니다."
            reference_witness = owner
    return title, reason, reference, reference_witness


def _mixed_change_reason(events, groups):
    if not events or any(e.get("changeKind") != "mixed-evidence" for e in events):
        return ""
    if any(not set(notice_rule_ids(e)) <= {r.get("ruleId") for r in e.get("ruleComparisons") or []
                                          if r.get("comparison") == "verified"} for e in events):
        return ""
    verified = {r.get("ruleId") for e in events for r in e.get("ruleComparisons") or []
                if r.get("comparison") == "verified"}
    changed = [g for g in groups if g["trigger"]]
    labels = {"지지 근거 추가": "새 지지 근거", "반대 근거 추가": "새 반대 근거",
              "지지 근거 제외": "이번 판단에서 제외된 지지 근거", "반대 근거 제외": "이번 판단에서 제외된 반대 근거"}
    if (len(changed) < 2 or any(g["ruleId"] not in verified or g["state"] not in labels
                               or not g["title"] for g in changed)):
        return ""
    parts = [labels[state] + ": " + "·".join(g["title"] for g in changed if g["state"] == state) + "."
             for state in labels if any(g["state"] == state for g in changed)]
    if any(g["state"] == "반대 근거 제외" for g in changed):
        parts.append("제외된 근거만으로 시장 상황이 좋아졌다고 판단할 수 없습니다.")
    return " ".join(parts)


def _alert_reason(events, current, groups, *, rate_and_stock, relative_counter):
    topics = {hypothesis_words(event.get("hypothesis") or {})[0] for event in events}
    kinds = {event.get("changeKind") for event in events}
    crossing = next((g["observationReason"] for g in groups if g["showsCrossing"]), "")
    concrete = crossing or next((g["observationReason"] for g in groups if g["observationReason"]), "")
    if concrete:
        reason = concrete
    elif relative_counter:
        reason = relative_counter
    elif named := _named_counter_reason(events, current):
        reason = named
    elif removal := evidence_removal_reason(events, current):
        reason = removal
        if kinds == {"support-removed"} and any(g["trigger"] and g["state"] == "지지 근거 제외"
                                                and not g["values"] for g in groups):
            reason += " 이 신호가 실제로 약해졌는지는 확인되지 않았습니다."
    elif mixed := _mixed_change_reason(events, groups):
        reason = mixed
    elif rate_and_stock and kinds <= CONFIRMING_KINDS:
        reason = ("신호가 다시 확인됐습니다. " if kinds == {"reactivated"} else "") + "금리와 주가는 각각 현재 기준을 충족합니다."
        rate_values = {v for g in groups if g["rateAndStock"] for v in g["values"]}
        companions = []
        for group in groups:
            if group["trigger"] and not group["rateAndStock"] and group["state"] in CONFIRMATIONS:
                value = next((v for v in group["values"] if v not in rate_values and v not in companions), None)
                if value:
                    companions.append(value)
        if companions:
            reason += " 함께 확인한 수치: " + " / ".join(companions[:2]) + ". 이 수치만으로 주가 변동의 원인을 특정할 수 없습니다."
    elif len(groups) == 1 and groups[0]["trigger"] and groups[0]["buyWaitBand"] and kinds <= CONFIRMING_KINDS:
        reason = "이번 시세가 정해 둔 관찰 가격 범위 안에 있습니다."
    elif len(topics) == len(kinds) == 1 and (kind := next(iter(kinds))) in EVENT_REASONS:
        topic = "‘" + next(iter(topics)) + "’"
        if kind == "reactivated" and all(e.get("previousState") == "invalidated" for e in events):
            reason = topic + " 신호가 다시 확인됐습니다."
        else:
            reason = topic + ("의 " if kind in {"observed", "reactivated"} else "") + EVENT_REASONS[kind]
    else:
        reason = "이번 자료에서 판단에 쓰인 여러 조건이 달라졌습니다."
    if limit := reactivation_limit(events, current, crossing_shown=bool(crossing)):
        reason += " " + limit
        if contrast := next((g["reboundComparison"] for g in groups if g["reboundComparison"]), ""):
            reason += " " + contrast
    evidence_reason = reason
    if all((event.get("decisionImpact") or {}).get("status") == "unchanged" for event in events):
        continuing_buy = all(all((e["decisionImpact"].get(side) or {}).get("candidateActions") == ["BUY"]
                                 for side in ("previous", "current")) for e in events)
        reason += (" 이전과 같이 신규 매수 검토 후보이며, 매수 결정은 없습니다." if continuing_buy
                   and (current.get("decisionBrief") or {}).get("finalActionSelected") is False else " 새로 정한 매매 대응은 없습니다.")
    else:
        effects = {event_impact(e, changes_only=True, current=current) for e in events if (e.get("decisionImpact") or {}).get("status") == "changed"}
        if len(effects) == 1 and (effect := effects.pop()):
            reason += " " + effect.replace(". · ", ". ")
    return evidence_reason, reason


def _story_next(groups, recovery_with_wait):
    if recovery_with_wait:
        return ["새 시세로 대기 범위를 다시 계산하고, 범위를 벗어나는지와 저점 이후 회복세가 이어지는지를 함께 봅니다."]
    checks = list(dict.fromkeys([*(c for g in groups if g["observationReason"] for c in g["checks"]),
                                 *(g["checks"][0] for g in groups if g["checks"]),
                                 *(c for g in groups for c in g["checks"][1:])]))
    return checks[:2] or ["새 자료에서 이번 판단에 쓰인 조건을 다시 확인합니다."]


def _observation_reason(selections, currency, investor_coverage, *, headline=False):
    if crossing := verified_crossing_text(selections, currency, headline=headline):
        return crossing
    prices = [s for s in selections if s["field"] == "priceChangeRate"]
    flows = [s for s in selections if s["field"] in FLOW_PARTIES]
    if len(prices) == len(flows) == 1:
        price, flow = prices[0], flows[0]
        p, f = (numeric(s["measurement"]["observedValue"]) for s in (price, flow))
        flow_clock = _usable_clock(flow["measurement"])
        if None not in (p, f) and p * f < 0 and flow_clock and _usable_clock(price["measurement"]):
            estimated = (investor_coverage.get("isEstimate") is True
                         and flow_clock == source_time(investor_coverage.get("sourceAsOf")))
            volume = number_comparison(flow["field"], f, currency)
            if headline:
                for selection, actual in ((price, p), (flow, f)):
                    row = selection["measurement"]
                    compare, target = NUMBER_OPERATORS.get(row.get("operator")), numeric(row.get("expectedValue"))
                    if not compare or target is None or not compare(actual, target):
                        return ""
                return "주가 " + decimal(p, signed=True) + "% · " + volume + (" (장중 추정)" if estimated else "")
            return ("전일 대비 주가는 " + decimal(abs(p)) + ("% 올랐지만 " if p > 0 else "% 내렸지만 ")
                    + volume + ("로 장중 추정됐습니다." if estimated else "로 관측됐습니다."))
    return ""


def _rebound_comparison(selections):
    for s in selections:
        if s["field"] != "reboundFromTroughPct" or not s.get("previous") or s.get("priorLabel"):
            continue
        row, prior = s["measurement"], s["previous"]
        window = _context(row)
        old, new = numeric(prior.get("observedValue")), numeric(row.get("observedValue"))
        before, after = _usable_clock(prior), _usable_clock(row)
        if (window and window == _context(prior) and before and after and before < after
                and None not in (old, new) and 0 <= new < old and decimal(old) != decimal(new)):
            return (window + " 저점 대비 반등폭은 이전 알림 " + decimal(old) + "%에서 "
                    + decimal(new) + "%로 줄었습니다.")
    return ""


def _confirmed_recovery(selections):
    fields = set()
    for selection in selections:
        row = selection["measurement"]
        actual, threshold = numeric(row.get("observedValue")), numeric(row.get("expectedValue"))
        compare = NUMBER_OPERATORS.get(row.get("operator"))
        if compare and None not in (actual, threshold, _usable_clock(row)) and compare(actual, threshold):
            fields.add(selection["field"])
    return {"reboundFromTroughPct", "recentPriceChangePct"} <= fields


def _rate_and_stock_observation(selections, facts):
    """Pair the confirmed numeric witnesses of one rule, with their own periods."""
    rates, prices = [], []
    for selection in selections:
        row, field = selection["measurement"], selection["field"]
        provenance, context = row.get("provenance") or {}, row.get("context") or {}
        value, threshold = numeric(row.get("observedValue")), numeric(row.get("expectedValue"))
        compare = NUMBER_OPERATORS.get(row.get("operator"))
        if (not value or threshold is None or not compare or not compare(value, threshold)
                or provenance.get("judgementEvidenceUsable") is False
                or provenance.get("freshnessStatus") in {"stale", "expired", "missing", "unavailable"}):
            continue
        if (row.get("targetKind") == "interest-rate" and field in RATE_PERIODS
                and context.get("rateSeriesId") in {"DGS2", "DGS10"}):
            try:
                observed = date.fromisoformat(str(provenance.get("sourceAsOf") or ""))
            except ValueError:
                continue
            if context.get("observationDate") in (None, observed.isoformat()):
                rates.append((_context(row), RATE_PERIODS[field], value))
        elif (row.get("targetKind") == "stock" and field == "priceChangeRate"
              and source_time(provenance.get("sourceAsOf"))):
            prices.append(value)
    if len(rates) != 1 or len(prices) != 1:
        return ""
    rate_name, period, rate = rates[0]
    price = prices[0]
    stock = (str(facts["name"]).strip() + " 주가") if facts.get("name") else "주가"
    return (rate_name + "는 " + period + " " + decimal(abs(rate) / 100) + "%p " + ("올랐고, " if rate > 0 else "내렸고, ")
            + stock + "는 전일 대비 " + decimal(abs(price)) + "% " + ("올랐습니다." if price > 0 else "내렸습니다."))


def grouped_rule_notice(summary, packet, judgment, currency, *, lead):
    current, previous = packet.get("current") or {}, packet.get("previous") or {}
    events = packet.get("customerEvents") or []
    brief = current.get("decisionBrief") or {}
    impact = summary.get("decisionImpact") or {}
    if (not judgment or current.get("proofIdentityVerified") is not True or not events
            or any(not current.get(k) or brief.get(k) != current[k] for k in SCOPE)
            or brief.get("authority") != "typedb-materialized-decision-effects"
            or impact.get("changedResponses") or impact.get("releasedRuleIds")
            or any(e.get("purpose") != "hypothesis-evidence"
                   or any(e.get(k) for k in ("contextState", "strategyPhases", "policyState", "outcome", "managementResponseChanged"))
                   or (e.get("deliveryValue") or {}).get("executionAuthorized") is True
                   or any(k in e and e[k] != current[k] for k in SCOPE) for e in events)):
        return summary

    transitions = changed_rule_rows(packet)
    changes = {}
    for row in transitions:
        changes.setdefault(row["ruleId"], []).append(row)
    active = {r["id"]: r for r in current.get("rules") or [] if r.get("id")}
    rules = {**{r["id"]: r for r in previous.get("rules") or [] if r.get("id")}, **active}
    if not changes or any((rules.get(rid, {}).get("claimContract") or {}).get("claimType") != "market-hypothesis" for rid in changes):
        return summary
    # Receipt comparisons keep the actual alert trigger separate from same-generation
    # checks that still matter to the decision. Other candidates stay in the detail.
    related = [r.get("ruleId") for r in brief.get("checks") or [] if r.get("decisionEffect") == "defer"]
    related.extend(rid for event in events if event.get("changeKind") in {"counter-added", "counter-removed"}
                   for rid in event.get("sourceRuleIds") or [] if rid not in changes)
    view = DecisionView.read(current)
    if view and view.final == "NO_ACTION" and brief.get("dispositionCode") == HYPOTHESIS_QUALIFICATION_PENDING:
        related.extend(rid for action, ids in qualification_pending_rules(current).items() if action in view.visible()
                       for rid in sorted(ids))
    before = (previous.get("decisionBrief") or {}).get("judgment") or {}
    facts = snapshot_facts(current)
    investor_coverage = (current.get("marketSignalCoverage") or {}).get("investor") or {}
    groups, observations, selections_by_rule = [], [], {}
    for rid in dict.fromkeys([*changes, *related]):
        change = changes.get(rid) or []
        rule = rules.get(rid, {})
        witness = active.get(rid) or {}
        usable = (rule_notice_execution_proven(witness) and witness.get("matched") is not False
                  and witness.get("evidenceUsableForJudgement") is not False and not witness.get("referenceOnly"))
        if not change and not (usable and witness.get("matched") is True
                               and (witness.get("claimContract") or {}).get("claimType") == "market-hypothesis"):
            continue
        removed = removal_measurements(current, previous, [
            {**e, "ruleComparisons": [r for r in e.get("ruleComparisons") or [] if r.get("ruleId") == rid]} for e in events])
        selections = []
        # A currently matched rule may have a different role from its removed
        # evidence link. Only an actual removal witness can explain that change.
        removed_only = bool(change) and all(
            set(row["state"].replace(" · ", "·").split("·")) <= {"지지 근거 제외", "반대 근거 제외", "조건 미충족 확인", "근거 만료"}
            for row in change)
        if usable and not removed and not removed_only:
            selections = [s for s in selected_measurements(judgment, before, [{"sourceRuleIds": [rid]}], currency,
                                                           limit=8, cause_only=True, rule_labels={})
                          if s["ruleId"] == rid and s["measurement"].get("operator") in OPERATORS
                          and numeric(s["measurement"].get("expectedValue")) is not None]
        if selections and change:
            selections = reactivation_comparisons(selections, events, current["symbol"])
        selections_by_rule[rid] = selections
        values, _ = compact_market_values(selections, currency, facts)
        if removed:
            values = [removal_measurement_text(row, currency) for row in removed]
        checks = [removal_next_check([row], currency) for row in removed if row["failed"]] if removed else measurement_next_rows(selections, currency, facts)
        if (not checks and previous.get("proofIdentityVerified") is True and all(
                previous.get(k) == current[k] for k in ("accountId", "symbol", "worldId"))
                and change and all(row["state"] == "반대 근거 제외" for row in change)):
            prior = selected_measurements(before, {}, [{"sourceRuleIds": [rid]}], currency, limit=8, cause_only=True)
            checks = ["직전 알림 기준: " + line for line in measurement_next_rows(
                [s for s in prior if s["ruleId"] == rid], currency, snapshot_facts(previous))]
        state = " · ".join(dict.fromkeys(row["state"] for row in change)) if change else "현재도 적용 중"
        bands = measured_bands(selections)
        role = _role(rid, brief, change, numeric(facts.get("quantity"))) if usable else ""
        band = bands[0] if len(bands) == 1 and len(selections) == 2 else {}
        buy_wait = (role == "매수 대기 조건" and band and band["field"] in AVERAGE_DAYS
                    and band["low"] <= band["actual"] <= band["high"])
        observation = (_rate_and_stock_observation(selections, facts)
                       if change and all(row["state"] in CONFIRMATIONS for row in change) else "")
        if observation:
            observations.append(observation)
        title = "금리와 주가 비교" if observation else rule_display_name(rule, change[0]["label"] if change else "추가 확인 조건")
        if buy_wait:
            title = "이동평균 근처 매수 대기"
        if role.endswith("후보에는 미반영"):
            title = "확인된 시장 조건"
        if (change and all(row["state"] == "처음 확인" for row in change) and values and selections):
            times = {clock((s["measurement"].get("provenance") or {}).get("sourceAsOf")) for s in selections}
            if len(times) == 1 and "기준 시각 미확인" not in times:
                title += " (" + times.pop() + " 자료)"
            qualifications = [result for h in current.get("hypotheses") or []
                              if (result := exact_rule_qualification(rule, h))]
            if qualifications and all(numeric(q.get("decisiveOutcomeCount")) == 0 for q in qualifications):
                title += " · 이 신호의 성과 판정 0건"
        groups.append({"ruleId": rid, "title": title,
                       "state": state, "trigger": bool(change), "role": role,
                       "meaning": next((r["meaning"] for r in change if r["meaning"]), "") if removed_only
                           else RULE_MEANINGS.get(rid) or next((r["meaning"] for r in change if r["meaning"]), ""),
                       "values": values, "checks": checks, "buyWaitBand": bool(buy_wait),
                       "observationReason": (removal_observation(removed, currency) or _observation_reason(selections, currency, investor_coverage)) if change else "",
                       "rateAndStock": bool(observation),
                       "showsCrossing": any(s.get("priorLabel") for s in selections),
                       "observedTitle": _observation_reason(selections, currency, investor_coverage, headline=True) if change else "",
                       "reboundComparison": _rebound_comparison(selections) if change else "",
                       "containsQuote": bool(buy_wait and average_band_prices(band, currency, facts)),
                       "confirmedRecovery": rid == RECOVERY_RULE and _confirmed_recovery(selections),
                       "performance": _performance(rule, current)})

    original = {key: (title, rows) for key, title, rows in summary["sections"]}
    observations = list(dict.fromkeys(observations))
    shows_rate_and_stock = len(observations) == 1 and all(event.get("changeKind") in CONFIRMING_KINDS for event in events)
    relative_title, relative_reason, relative_context, reference_witness = _relative_counter_evidence(events, active, judgment, currency)
    evidence_reason, reason = _alert_reason(events, current, groups, rate_and_stock=shows_rate_and_stock,
                                            relative_counter=relative_reason)
    if shows_rate_and_stock:
        lead = observations[0] + " " + lead
    recovery_with_wait = any(g["buyWaitBand"] for g in groups) and any(
        g["ruleId"] == RECOVERY_RULE and g["values"] and g["state"] in CONFIRMATIONS
        and g["role"] in {"신규 매수 검토 근거", "신규 매수 후보에는 미반영"} for g in groups)
    recovery_title = ""
    if (recovery_with_wait and brief.get("finalActionSelected") is False and brief.get("action") == "NO_ACTION"
            and any(g["containsQuote"] for g in groups)
            and any(g["trigger"] and g["confirmedRecovery"] for g in groups)
            and all(e.get("changeKind") in {"support-added", "reactivated"} and any(
                r.get("ruleId") == RECOVERY_RULE and r.get("comparison") == "verified"
                for r in e.get("ruleComparisons") or []) for e in events)):
        recovery_title = "저점 대비 반등 기준 충족 · 현재가는 매수 대기 범위 안"
        if all(e.get("changeKind") == "support-added" for e in events) and any(
                g["trigger"] and g["confirmedRecovery"] and g["role"] == "신규 매수 검토 근거" for g in groups):
            evidence_reason = "저점에서 반등한 폭이 기준을 충족해 신규 매수 검토 근거가 추가됐습니다."
        elif all(e.get("changeKind") == "support-added" for e in events):
            evidence_reason = "저점 대비 반등 기준을 충족했습니다."
        evidence_reason += " 다만 현재가는 매수 대기 범위 안입니다."
        reason = evidence_reason
    if recovery_with_wait and lead.startswith("신규 매수 보류 · "):
        lead = lead.replace("신규 매수 보류 · ", "신규 매수 보류 · 저점 이후 회복 조건은 충족했습니다. ", 1)
    elif any(g["buyWaitBand"] for g in groups) and lead == NO_ENTRY_LEAD:
        lead = "현재가는 매수 대기 범위 안에 있어 신규 매수 판단을 보류합니다."
    next_rows = _story_next(groups, recovery_with_wait)
    qualification_rows = _qualification_deferral_rows(current, brief, groups, active)
    ordered = sorted(groups, key=lambda g: g["ruleId"] != RECOVERY_RULE) if recovery_with_wait else groups
    sections = [("notification-purpose", "이번 알림이 온 이유", [reason])]
    # Keep space for the conclusion, one shared recheck and any continuing restriction.
    room = 740 - len(lead) - len(reason) - len(relative_context) - sum(map(len, next_rows)) - sum(map(len, qualification_rows)) - sum(
        len(row) for key in ("current-snapshot", "remaining-policy") for row in original.get(key, ("", []))[1])
    ordered = sorted(ordered, key=lambda g: not g["observationReason"])
    shown, seen_rows = [], set()
    for group in ordered:
        values = [row for row in group["values"] if row not in seen_rows][:2]
        if group["values"] and not values:
            continue
        values = values or ["이번 판정의 비교 수치가 확인되지 않았습니다."]
        label = group["role"] if group["role"] and group["state"] in CONFIRMATIONS | {"현재도 적용 중"} else group["state"]
        title = group["title"] if group["buyWaitBand"] else group["title"] + " · " + plain_change_state(label)
        rows = values if group["values"] or not group["meaning"] else [group["meaning"], *values]
        size = len(title) + sum(len(row) + 1 for row in rows)
        if len(shown) == 3:
            break
        # The continuing rule already explains this comparison, including its
        # previous value when available. Do not print it again as reference.
        reference_credit = 0
        if (reference_witness and group["ruleId"] == reference_witness["ruleId"]
                and group["state"] == "현재도 적용 중"):
            for selected in selections_by_rule[group["ruleId"]]:
                if selected["measurement"] == reference_witness["measurement"]:
                    reference_values, _ = compact_market_values([selected], currency, facts)
                    if reference_values and reference_values[0] in values:
                        reference_credit = len(relative_context)
                        break
        if size > room + reference_credit:
            continue
        if reference_credit:
            room += reference_credit
            relative_context = ""
        shown.append(group)
        seen_rows.update(values)
        sections.append(("rule-check-" + str(len(shown)), title, rows))
        room -= size
    if not shown:
        return summary
    if len(shown) < len(groups):
        sections.append(("rule-check-more", "상세에서 이어 보기", ["추가 규칙 " + str(len(groups) - len(shown)) + "개"]))
    if qualification_rows:
        sections.append(("decision-basis", "매매 후보가 없는 이유", qualification_rows))
    if relative_context:
        sections.append(("reference-comparison", "다른 비교 자산 참고", [relative_context]))
    if "remaining-policy" in original:
        sections.append(("remaining-policy", *original["remaining-policy"]))
    snapshot = original.get("current-snapshot")
    if snapshot:
        price = numeric(facts.get("currentPrice"))
        quote = price_money(price, currency) if price is not None else ""
        quote_repeated = any(g["containsQuote"] for g in shown) and snapshot[1] in ([quote], ["가격 " + quote])
        if not quote_repeated:
            sections.append(("current-snapshot", *snapshot))
    sections.append(("next-check-contract", "다음 확인", next_rows))
    return {**summary, "lead": lead, "sections": sections, "ruleChecks": groups,
            "visibleRuleIds": [group["ruleId"] for group in shown],
            "observedChangeTitle": recovery_title or (relative_title if relative_reason == evidence_reason else ""),
            "ruleDecisionStory": {"reason": reason, "evidenceReason": evidence_reason, "nextChecks": next_rows}}
