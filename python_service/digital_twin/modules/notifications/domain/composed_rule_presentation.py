"""Factual, bounded rendering of the saved native composition read model."""

import operator as comparison

from digital_twin.modules.notifications.domain.observation_market_snapshot import decimal, numeric
from digital_twin.modules.notifications.domain.relation_change_presentation import FIELDS, OPERATORS, measurement
from digital_twin.modules.model_registry.contracts import verified_measurement_packet
from digital_twin.modules.notifications.domain.relation_notice_focus import notice_rule_ids
from digital_twin.modules.notifications.domain.relation_observation_proof import source_time


MEASURES = {
    "relativeReturnPct": ("비교 자산 대비 등락률 차이", "%p"),
    "proxyChangeRate": ("비교 자산 등락", "%"),
    "stockChangeRate": ("종목 등락", "%"),
    "delta5dBp": ("최근 5개 관측 구간 금리 변화", "bp"),
    "delta1dBp": ("전일 금리 변화", "bp"),
    "priceChangePct": ("구간 가격 등락", "%"),
    "recentPriceChangePct": ("후반 구간 가격 등락", "%"),
    "priceVelocityChangePct": ("앞 구간 대비 후반 등락률 차이", "%p"),
    "drawdownFromPeakPct": ("구간 고점 대비", "%"),
    "reboundFromTroughPct": ("구간 저점 대비", "%"),
    "change24h": ("가상자산 24시간 등락률", "%"),
    "change7d": ("가상자산 7일 등락률", "%"),
    **FIELDS,
}

FLOW_PARTIES = {"foreignNetVolume": "외국인", "institutionNetVolume": "기관",
                "smartMoneyNetVolume": "외국인·기관 합산", "individualNetVolume": "개인"}
PRICE_CHANGES = {"priceChangeRate": "전일 대비 주가", "priceChangePct": "전체 주가",
                 "recentPriceChangePct": "후반 주가", "change24h": "24시간 가격", "change7d": "7일 가격"}
AVERAGE_DAYS = {"ma5Distance": 5, "ma20Distance": 20, "ma60Distance": 60}
REFERENCE_LEVELS = {**{field: f"{days}일 평균" for field, days in AVERAGE_DAYS.items()},
                    "reboundFromTroughPct": "저점", "drawdownFromPeakPct": "고점"}
NUMBER_OPERATORS = {">": comparison.gt, ">=": comparison.ge, "<": comparison.lt, "<=": comparison.le,
                    "=": comparison.eq, "==": comparison.eq, "!=": comparison.ne}


def saved_composition(judgment):
    row = judgment.get("evidenceComposition") or {}
    return row if (row.get("version") == "native-evidence-composition-v1"
        and row.get("authority") == "typedb-materialized-synthesis"
        and all(row.get(k) == judgment.get(k) for k in
                ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId"))) else {}


def _context(row):
    context = row.get("context") or {}
    window = context.get("windowKey")
    if row.get("targetKind") == "crypto-exposure" and context.get("cryptoSymbol"):
        return str(context["cryptoSymbol"])
    if context.get("comparisonWindow") == "session-change":
        return "전일 종가 대비 · " + str(context.get("proxySymbol") or "비교 자산")
    if context.get("rateSeriesId"):
        series = str(context["rateSeriesId"])
        return {"DGS10": "미국 10년 국채 금리", "DGS2": "미국 2년 국채 금리"}.get(series, series)
    if window:
        from digital_twin.modules.notifications.domain.relation_observation_proof import window_name
        return window_name(window)
    return ""


def _number(field, value, currency):
    if field in FIELDS:
        return measurement(field, value, currency)
    unit = MEASURES[field][1]
    if unit == "bp":
        return decimal(float(value) / 100, signed=True) + "%p"
    return decimal(value, signed=unit in {"%", "%p", "bp"}) + unit


def number_name(field):
    return FLOW_PARTIES.get(field) or PRICE_CHANGES.get(field) or REFERENCE_LEVELS.get(field) or MEASURES[field][0]


def price_offset(value):
    if value == 0:
        return "같은 가격"
    return decimal(abs(value)) + ("% 아래" if value < 0 else "% 위")


def number_boundary(field, target, operator, currency):
    if field in FLOW_PARTIES and target == 0 and operator in {"<", ">"}:
        return "순매도" if operator == "<" else "순매수"
    if field in PRICE_CHANGES:
        if target > 0 and operator in {">", ">="}:
            return decimal(target) + ("% 넘게 상승" if operator == ">" else "% 이상 상승")
        if target < 0 and operator in {"<", "<="}:
            return decimal(abs(target)) + ("% 넘게 하락" if operator == "<" else "% 이상 하락")
        if target == 0 and operator in {"<", ">"}:
            return "하락" if operator == "<" else "상승"
    if field in REFERENCE_LEVELS:
        if target == 0 and operator in {"<", "<=", ">", ">="}:
            return {"<": "아래", "<=": "같거나 아래", ">": "위", ">=": "같거나 위"}[operator]
        if (target > 0 and operator in {">", ">="}) or (target < 0 and operator in {"<", "<="}):
            exact = "% 이상 " if operator in {">=", "<="} else "% 넘게 "
            return decimal(abs(target)) + exact + ("위" if target > 0 else "아래")
    value = decimal(target) + "%" if field in {"positionAccountWeight", "positionWeight"} else _number(field, target, currency)
    return value + " " + OPERATORS[operator]


def number_comparison(field, value, currency, *, target=None, operator=None, prior=None,
                      criterion="기준", show_result=True, display=None):
    """Read one stored value and its threshold. A result applies only to that number."""
    def actual(number):
        if field in FLOW_PARTIES:
            if number == 0:
                return "순매수·순매도 차이 0주"
            return ("순매도 " if number < 0 else "순매수 ") + decimal(abs(number), 0) + "주"
        if field in PRICE_CHANGES:
            if number == 0:
                return "변동 없음(0%)"
            return decimal(abs(number)) + ("% 하락" if number < 0 else "% 상승")
        if field in REFERENCE_LEVELS:
            return price_offset(number)
        if field in {"positionAccountWeight", "positionWeight"}:
            return decimal(number) + "%"
        return _number(field, number, currency)

    label = display or number_name(field)
    join = ("과 " if value == 0 else "보다 ") if field in REFERENCE_LEVELS else " "
    text = label + join + actual(value)
    if target is not None and operator in NUMBER_OPERATORS:
        text += " · " + criterion + " " + number_boundary(field, target, operator, currency)
        if show_result:
            text += " · 충족" if NUMBER_OPERATORS[operator](value, target) else " · 미충족"
    if prior is not None and prior != value:
        text += " (이전 알림 " + actual(prior) + ")"
    return text


def _groups(composition):
    for group in composition.get("evidenceGroups") or []:
        packet = group.get("sourceMeasurements") or {}
        verified = verified_measurement_packet(packet, rule_id=group.get("ruleId"),
            symbol=composition.get("symbol"), release_id=packet.get("modelReleaseId"),
            feature_snapshot_id=packet.get("sourceFeatureSnapshotId"), cutoff=packet.get("knowledgeCutoffAt"))
        if verified:
            yield group, verified


def _display_field(row):
    field, context = row.get("field"), row.get("context") or {}
    if field == "value":
        if context.get("levelType") in {"ma5", "ma20", "ma60"}:
            return context["levelType"] + "Distance"
        return context.get("field") or field
    return field


def failed_measurement_names(events, symbol):
    """Name a failed condition from its prior witness, without quoting it as current."""
    names = []
    for event in events:
        if event.get("changeKind") not in {"support-removed", "counter-removed", "invalidated", "mixed-evidence"}:
            continue
        causes = set(notice_rule_ids(event))
        for comparison in event.get("ruleComparisons") or []:
            rule = comparison.get("ruleId")
            before, after = comparison.get("previous") or {}, comparison.get("current") or {}
            if (rule not in causes or comparison.get("comparison") != "verified"
                    or before.get("contractMatched") is not True or after.get("status") != "not-supported"
                    or after.get("sourceMeasurements")):
                continue
            failed = set(after.get("failedConditionIds") or []) - set(after.get("unknownConditionIds") or [])
            packet = before.get("sourceMeasurements") or {}
            verified = verified_measurement_packet(packet, rule_id=rule, symbol=symbol,
                release_id=before.get("releaseId"), feature_snapshot_id=before.get("sourceFeatureSnapshotId"),
                cutoff=packet.get("knowledgeCutoffAt"))
            for row in verified.get("measurements") or []:
                field = _display_field(row)
                if row.get("conditionId") in failed and field in MEASURES and numeric(row.get("observedValue")) is not None:
                    names.append(MEASURES[field][0])
    return list(dict.fromkeys(names))[:2]


def selected_measurements(current, previous, events, currency, limit=4, *, cause_only=False, rule_labels=None):
    """Select frozen witnesses once for both prose and structured presentation."""
    now, old = saved_composition(current), saved_composition(previous)
    if any(old.get(k) != now.get(k) for k in ("accountId", "symbol", "worldId")):
        old = {}
    causes = {rid for event in events for rid in (notice_rule_ids(event) if cause_only else event.get("sourceRuleIds") or [])}
    strategy_only = bool(events) and all(e.get("strategyPhases") for e in events)
    before = {}
    for group, packet in _groups(old):
        for row in packet.get("measurements") or []:
            before[(group["ruleId"], packet["modelReleaseId"], row["conditionId"],
                    row["evidenceId"], row["field"], _context(row), (row.get("context") or {}).get("currency"))] = (row, packet["knowledgeCutoffAt"])
    choices = []
    for group, packet in _groups(now):
        is_cause = group["ruleId"] in causes or bool(set(group.get("nativeRuleIds") or []) & causes)
        if (strategy_only or cause_only) and not is_cause:
            continue
        for row in packet.get("measurements") or []:
            field, value = _display_field(row), numeric(row.get("observedValue"))
            if field not in MEASURES or value is None:
                continue
            saved = before.get((group["ruleId"], packet["modelReleaseId"], row["conditionId"],
                                row["evidenceId"], row["field"], _context(row), (row.get("context") or {}).get("currency")))
            prior = saved[0] if saved and source_time(saved[1]) <= source_time(packet["knowledgeCutoffAt"]) else None
            changed = prior is not None and numeric(prior.get("observedValue")) != value
            label = MEASURES[field][0]
            text = (_context(row) + " · " if _context(row) else "") + label + " "
            text += (_number(field, prior["observedValue"], currency) + " → ") if changed else ""
            text += _number(field, value, currency)
            expected = numeric(row.get("expectedValue"))
            if expected is not None:
                text += " / 기준 " + _number(field, expected, currency) + " " + OPERATORS.get(row.get("operator"), str(row.get("operator") or ""))
            if prior and not changed:
                text += " (유지)"
            elif not prior:
                text += " (이전 비교값 없음)"
            context, provenance = row.get("context") or {}, row.get("provenance") or {}
            if field == "relativeReturnPct":
                stock, proxy = numeric(context.get("stockChangeRate")), numeric(context.get("proxyChangeRate"))
                if stock is not None and proxy is not None:
                    text += " [종목 " + decimal(stock, signed=True) + "%, 비교 " + decimal(proxy, signed=True) + "%]"
            at = provenance.get("sourceAsOf") or provenance.get("observedAt")
            # Source timestamps belong to the detail receipt; macro day-only
            # observations need their date in the concise message as well.
            if isinstance(at, str) and len(at) == 10:
                text += " · " + at + " 자료"
            # Show one source value once. Each rule's distinct threshold remains
            # in its full receipt; the displayed threshold belongs to this row.
            semantic = (field, row.get("evidenceId"), _context(row), value)
            if rule_labels is not None:
                # Distinct triggering rules may use the same observation with
                # different boundaries. Neither threshold may erase the other.
                semantic += (group["ruleId"], row.get("conditionId"), row.get("operator"), expected)
                rid = next((rid for rid in [group["ruleId"], *group.get("nativeRuleIds", [])]
                            if rid in causes and rule_labels.get(rid)), None)
                if rid and rule_labels[rid] != rid:
                    text = str(rule_labels[rid]) + ": " + text
            field_order = list(MEASURES).index(field)
            if strategy_only and field in {"foreignNetVolume", "institutionNetVolume", "smartMoneyNetVolume", "tradeStrength", "bidAskImbalance"}:
                field_order -= len(MEASURES)
            selected = {"ruleId": group["ruleId"], "nativeRuleIds": list(group.get("nativeRuleIds") or []),
                        "field": field, "measurement": row, "previous": prior, "text": text}
            choices.append((not is_cause, not changed, group["ruleId"],
                            field_order, semantic, selected))
    # Give each rule one measurement before taking additional fields from it.
    # No interpretation is based on the number of clauses.
    ordered, seen, used = [], set(), set()
    owners = {}
    for _, _, rid, _, semantic, _ in choices:
        owners.setdefault(semantic, set()).add(rid)
    # Prefer the rule's own distinguishing input before a confirmation value
    # shared with another rule. Changed values and triggering rules stay first.
    choices.sort(key=lambda c: (*c[:3], len(owners[c[4]]), c[3]))
    for first_pass in (True, False):
        for cause, unchanged, rid, field, semantic, selected in choices:
            if semantic in seen or (first_pass and rid in used):
                continue
            ordered.append(selected)
            seen.add(semantic)
            used.add(rid)
            if len(ordered) == limit:
                return ordered
    return ordered


def exact_measurements(current, previous, events, currency, limit=4, *, cause_only=False, rule_labels=None):
    return [row["text"] for row in selected_measurements(current, previous, events, currency, limit,
            cause_only=cause_only, rule_labels=rule_labels)]


def composition_explanation(judgment, *, include_policy=True):
    packet = saved_composition(judgment)
    rows, relationships = packet.get("compositions") or [], packet.get("relationships") or []
    text = []
    policy = [r for r in rows if r.get("policyRuleId")]
    market = [r for r in rows if not r.get("policyRuleId")]
    if include_policy:
        text.extend(r["label"] for r in policy)
    opposing = any(r.get("opposingDirections") for r in relationships)
    different_periods = any(r.get("differentHorizons") and r.get("opposingDirections") for r in relationships)
    for row in market:
        if not (opposing and row.get("code") == "OPPOSING_MARKET_EVIDENCE"):
            text.append(row["label"])
    if different_periods:
        text.append("서로 다른 기간에서 상승·하락 조건이 각각 확인됐습니다.")
    elif opposing:
        text.append("반대 방향의 조건이 함께 확인돼 방향 판단은 보류합니다.")
    if any(r.get("sharedObservation") for r in relationships):
        text.append("일부 규칙은 같은 관측을 사용하므로 근거가 여러 개라는 이유로 판단을 강화하지 않습니다.")
    return " ".join(dict.fromkeys(text))


def composition_next(judgment, events, currency):
    packet = saved_composition(judgment)
    policies = [r for r in packet.get("compositions") or [] if r.get("policyRuleId")]
    if policies or (judgment.get("managementDecision") or {}).get("responses"):
        return ""  # The policy renderer uses the saved numeric release targets.
    values = exact_measurements(judgment, {}, events, currency, limit=2)
    if values:
        # Check continuation of the authored predicates; this is not an
        # invented inverse rule or a promise of automated follow-up.
        clauses = [v.split(" (이전 비교값 없음)", 1)[0] for v in values]
        return "다음 자료에서 " + " · ".join(clauses) + " 조건의 유지 여부를 확인합니다."
    return ""
