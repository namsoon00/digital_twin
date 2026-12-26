"""A changed-rule view of proven observations, without a new trading judgment.

Only saved execution witnesses supply names, numbers and recheck predicates.
Policy/action changes and incomplete witnesses retain their existing renderer.
"""

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven
from .alert_formatting import price_money
from .composed_rule_presentation import (
    AVERAGE_DAYS, MEASURES, NUMBER_OPERATORS, PRICE_CHANGES, _context, _number, _usable_clock, number_boundary, number_comparison,
    measurement_clock_note, number_name, price_offset, reactivation_comparisons, saved_composition, selected_measurements,
)
from .observation_market_snapshot import clock, decimal, numeric, quote_change_label, snapshot_facts
from .relation_change_presentation import OPERATORS
from .relation_notice_focus import SCOPE, VERSION as FOCUS_VERSION, changed_rule_rows, changed_rule_text, measurement_roles, notice_rule_ids, reactivation_limit
from .relation_observation_language import hypothesis_words
from .rule_event_presentation import ACTION_LABELS, event_impact, scoped_response_plan


VERSION = "rule-observation-digest-v2"
STATES = {"support-added": "지지 근거 추가", "counter-added": "반대 근거 추가",
          "observed": "처음 확인", "reactivated": "조건 충족"}
OBSERVATION_STATES = {"shadow", "observed", "limited-active", "active"}
BUY_VALIDATION_PENDING_LEAD = "신규 매수 판단은 보류합니다. 근거를 더 확인할 단계입니다."
NO_ENTRY_LEAD = "지금은 흐름을 더 지켜볼 단계입니다. 신규 매수를 검토할 조건은 아직 확인되지 않았습니다."


def _observation_only(event):
    value = event.get("deliveryValue") or {}
    state = ((event.get("hypothesis") or {}).get("qualification") or {}).get("status")
    return (event.get("purpose") == "hypothesis-evidence" and event.get("changeKind") in STATES
            and not any(event.get(k) for k in ("strategyPhases", "outcome", "contextState", "managementResponseChanged"))
            and state in OBSERVATION_STATES and value.get("allowed") is True
            and value.get("observationOnly") is True and value.get("executionAuthorized") is False
            and not value.get("addedEligibleActions") and not value.get("removedEligibleActions")
            and not ((event.get("decisionImpact") or {}).get("status") == "changed"
                     and event_impact(event, changes_only=True)))


def observation_judgment(plan, quantity, causes, opposing):
    restrictions = plan.get("activeRestrictions") or []
    reviews = plan.get("reviewCandidates") or []
    pending = plan.get("pendingCandidates") or []
    if plan and quantity == 0:
        if any(row.get("action") == "BUY" for row in restrictions):
            return "현재 신규 매수가 제한돼 있습니다."
        if any(row.get("action") == "BUY" for row in pending) and not any(row.get("action") == "BUY" for row in reviews):
            return BUY_VALIDATION_PENDING_LEAD
        if opposing:
            return "신규 매수 판단은 보류합니다. 서로 반대되는 근거가 확인됐습니다."
        if any(row.get("action") == "BUY" for row in reviews):
            return "신규 매수는 계속 검토 중입니다."
        return NO_ENTRY_LEAD
    if opposing:
        return "매매 판단을 보류합니다. 서로 반대되는 근거가 확인됐습니다."
    if plan.get("comparisonRequired") is True:
        actions = {row.get("action") for row in [*reviews, *pending]}
        labels = [label for action, label in ACTION_LABELS.items() if action in actions]
        return ("매매 판단을 보류합니다. 비교 중인 대응은 " + "·".join(labels) + "입니다."
                if labels else "판단 보류. 여러 대응 후보의 근거를 비교 중입니다.")
    if quantity is not None and quantity > 0:
        blocked = {row.get("action") for row in restrictions if row.get("ruleId") in causes}
        labels = [label for action, label in ACTION_LABELS.items() if action in blocked]
        if labels:
            return "·".join(labels) + " 제한이 적용돼 있습니다."
    for rows, message in ((reviews, " 검토를 이어갑니다."),
                          (pending, " 검토에는 근거가 더 필요합니다.")):
        actions = {row.get("action") for row in rows if causes.intersection(row.get("supportingRuleIds") or [])}
        labels = [label for action, label in ACTION_LABELS.items() if action in actions]
        if labels:
            return "·".join(labels) + message
    return "지금은 흐름을 더 지켜볼 단계입니다."


def current_policy_lead(current, plan):
    """Read the currently proven account policy from this snapshot."""
    quantity = numeric(snapshot_facts(current).get("quantity"))
    if current.get("proofIdentityVerified") is not True or quantity is None or quantity <= 0:
        return ""
    rules = {row.get("id"): row for row in current.get("rules") or []}
    responses = []
    for response in plan.get("policyResponses") or []:
        rule = rules.get(response.get("ruleId")) or {}
        if (response.get("authority") == "account-policy" and rule.get("matched") is True
                and rule.get("evidenceUsableForJudgement") is True and not rule.get("referenceOnly")
                and rule_notice_execution_proven(rule)):
            responses.append(response)
    lead = []
    if any(r.get("code") == "PAUSE_AVERAGING_DOWN" for r in responses):
        lead.append("계좌에 설정한 관리 기준상 추가매수는 검토하지 않습니다.")
    for response in responses:
        objective = response.get("objective") or {}
        actual, target = numeric(response.get("observedValue")), numeric(response.get("targetValue"))
        if (response.get("code") == "RESTORE_POSITION_LIMIT"
                and objective.get("field") == "positionAccountWeight" and objective.get("operator") == "<="
                and actual is not None and target is not None and actual > target):
            if not lead and any(row.get("action") == "ADD" for row in plan.get("activeRestrictions") or []):
                lead.append("계좌에 설정한 비중 기준상 추가매수는 검토하지 않습니다.")
            lead.append("이 종목의 계좌 비중은 " + decimal(actual) + "%입니다. 설정한 관리 목표는 "
                        + decimal(target) + "% 이하입니다.")
            break
    return " ".join(lead)


def _name(selected, rules):
    row, field = selected["measurement"], selected["field"]
    context, target = row.get("context") or {}, numeric(row.get("expectedValue"))
    if field == "relativeReturnPct" and context.get("comparisonWindow") == "session-change" and context.get("proxySymbol"):
        label = str(context["proxySymbol"]) + " 대비 "
        if target is not None and target < 0 and row.get("operator") in {"<", "<="}:
            return label + "상대 약세"
        if target is not None and target > 0 and row.get("operator") in {">", ">="}:
            return label + "상대 강세"
        return label + "등락률 차이"
    rule = rules.get(selected["ruleId"]) or next((rules[r] for r in selected["nativeRuleIds"] if r in rules), {})
    label = rule.get("label")
    return label if label and label != rule.get("id") else ((_context(row) + " · ") if _context(row) else "") + MEASURES[field][0]


def _value_row(selected, currency):
    row, prior, field = selected["measurement"], selected.get("previous"), selected["field"]
    label = _measurement_name(row, field)
    text = number_comparison(field, numeric(row["observedValue"]), currency,
                             target=numeric(row.get("expectedValue")), operator=row.get("operator"),
                             prior=numeric((prior or {}).get("observedValue")), display=label,
                             prior_label=selected.get("priorLabel", "이전 알림"))
    source_at = (row.get("provenance") or {}).get("sourceAsOf")
    if isinstance(source_at, str) and len(source_at) == 10:
        text += " · " + source_at + " 자료"
    return text + measurement_clock_note(row)


def _measurement_name(row, field):
    if field == "recentPriceChangePct" and _context(row):
        return _context(row) + " 후반 주가"
    return " ".join(filter(None, (_context(row).removesuffix(" 구간"), number_name(field))))


def verified_crossing_text(selections, currency, *, headline=False):
    for s in selections:
        if s.get("priorLabel") != "직전 판정":
            continue
        row, prior, field = s["measurement"], s["previous"], s["field"]
        name = _measurement_name(row, field)
        now = number_comparison(field, numeric(row["observedValue"]), currency, display=name)
        if headline:
            return now + " · 기준 충족" if len(now) <= 54 else ""
        provenance = prior.get("provenance") or {}
        when = clock(provenance.get("sourceAsOf") or provenance.get("observedAt"))
        before = number_comparison(field, numeric(prior["observedValue"]), currency, display=name)
        return when + "에는 " + before + "로 기준 밖이었고, 이번에는 " + now + "로 기준을 충족했습니다."
    return ""


def reactivation_detail(events, current, selections, currency):
    limit = reactivation_limit(events, current)
    if not limit:
        return ""
    compared = reactivation_comparisons(selections, events, current.get("symbol"))
    return verified_crossing_text(compared, currency) or limit


def measurement_predicate(selected, currency):
    row, field = selected["measurement"], selected["field"]
    context = row.get("context") or {}
    label = _measurement_name(row, field)
    if field == "relativeReturnPct" and context.get("comparisonWindow") == "session-change" and context.get("proxySymbol"):
        period = "동일 관측 구간 " if context.get("comparisonBasis") == "paired-prior-close-v1" else "전일 종가 대비 "
        label = period + str(context["proxySymbol"]) + "와의 등락률 차이"
    # Recheck the authored predicate, never invent its inverse as a buy/release rule.
    return label + " " + number_boundary(field, numeric(row["expectedValue"]), row["operator"], currency)


def measured_bands(selections):
    """Two bounds can describe one measured condition, provided their witness is identical."""
    groups = {}
    for index, selected in enumerate(selections):
        row = selected["measurement"]
        if row.get("conditionId") and row.get("evidenceId"):
            key = selected["ruleId"], selected["field"], row["conditionId"], row["evidenceId"]
            groups.setdefault(key, []).append((index, row))
    bands = []
    for (rule_id, field, _, _), pair in groups.items():
        if len(pair) != 2:
            continue
        lower, upper = sorted((row for _, row in pair), key=lambda row: row.get("operator") != ">=")
        lo, hi = numeric(lower.get("expectedValue")), numeric(upper.get("expectedValue"))
        actual = numeric(lower.get("observedValue"))
        if (lower.get("operator") == ">=" and upper.get("operator") == "<="
                and lo is not None and hi is not None and actual is not None and lo < hi
                and all(lower.get(key) == upper.get(key) for key in ("observedValue", "provenance", "context", "role"))):
            bands.append({"ruleId": rule_id, "field": field, "low": lo, "high": hi, "actual": actual,
                          "indices": tuple(index for index, _ in pair)})
    return bands


def average_band_prices(band, currency, facts):
    days = AVERAGE_DAYS.get(band["field"])
    price, average = numeric(facts.get("currentPrice")), numeric(facts.get("ma" + str(days)))
    if (days and price is not None and price > 0 and average is not None and average > 0
            and decimal((price / average - 1) * 100) == decimal(band["actual"])):
        return tuple(price_money(average * (1 + band[key] / 100), currency) for key in ("low", "high"))
    return ()


def band_rows(band, currency, facts, criterion="기준 범위"):
    field, low, high, actual = (band[k] for k in ("field", "low", "high", "actual"))
    position = "범위 안" if low <= actual <= high else "범위 아래" if actual < low else "범위 위"
    days = AVERAGE_DAYS.get(field)
    if not days:
        value = _number(field, actual, currency)
        bounds = _number(field, low, currency) + "~" + _number(field, high, currency)
        return [MEASURES[field][0] + " " + value, criterion + " " + bounds + " · " + position]
    average = numeric(facts.get("ma" + str(days)))
    price = numeric(facts.get("currentPrice"))
    label = str(days) + "일 평균"
    seen = "현재가는 " + label + "보다 " + price_offset(actual) if actual else "현재가는 " + label + "과 같음"
    bounds = label + " 기준 " + price_offset(low) + "~" + price_offset(high)
    prices = average_band_prices(band, currency, facts)
    if prices:
        seen = "현재가 " + price_money(price, currency) + " · " + label + " " + price_money(average, currency)
        seen += ("보다 " + price_offset(actual)) if actual else "과 같음"
        bounds = "약 " + "~".join(prices) + " (" + bounds + ")"
    return [seen, criterion + " " + bounds + " · " + position]


def measurement_next_rows(selections, currency, facts):
    """Explain each frozen range once and keep independent predicates visible."""
    by_index = {idx: band for band in measured_bands(selections) for idx in band["indices"]}
    result = []
    for index, selected in enumerate(selections):
        band = by_index.get(index)
        if band:
            if index != band["indices"][0]:
                continue
            days = AVERAGE_DAYS.get(band["field"])
            prices = average_band_prices(band, currency, facts)
            if days and prices:
                low, high = prices
                result.append("새 시세로 " + str(days) + "일 평균 기준 범위를 계산해, 주가가 위쪽 경계(현재 "
                              + high + ")를 넘거나 아래쪽 경계(현재 " + low + ")를 밑도는지 봅니다.")
            else:
                low, high = band["low"], band["high"]
                bounds = (str(days) + "일 평균 기준 " + price_offset(low) + "~" + price_offset(high) if days
                          else _number(band["field"], low, currency) + "~" + _number(band["field"], high, currency))
                result.append("새 시세에서 " + bounds + " 범위를 벗어나는지 확인합니다.")
            continue
        row, field = selected["measurement"], selected["field"]
        operator, target = row.get("operator"), numeric(row.get("expectedValue"))
        if target is None or operator not in OPERATORS:
            continue
        if field in AVERAGE_DAYS and target == 0 and operator in {">=", ">", "<=", "<"}:
            result.append("새 시세에서 주가가 " + number_name(field) + " 가격 " + OPERATORS[operator] + "인지 확인합니다.")
        elif field == "recentPriceChangePct" and target == 0 and operator == ">" and _context(row):
            result.append(_context(row) + " 후반의 주가 상승이 이어지는지 확인합니다.")
        elif field in PRICE_CHANGES:
            result.append("다음 시세에서 다시 확인할 조건: " + measurement_predicate(selected, currency))
        elif row.get("targetKind") == "interest-rate":
            result.append("새 금리 자료가 나오면 " + measurement_predicate(selected, currency) + "인지 확인합니다.")
        else:
            result.append("다음 시세에서도 " + measurement_predicate(selected, currency) + "인지 확인합니다.")
    return list(dict.fromkeys(result))


def _correction_only(event):
    value = event.get("deliveryValue") or {}
    return (event.get("purpose") == "hypothesis-evidence" and event.get("changeKind") == "counter-added"
            and value.get("allowed") is True and value.get("deliveredPredecessor") is True
            and value.get("reasonCode") == "delivered-premise-correction"
            and not any(value.get(k) for k in ("addedEligibleActions", "removedEligibleActions", "executionAuthorized"))
            and ((event.get("hypothesis") or {}).get("qualification") or {}).get("status") != "quarantined"
            and (event.get("decisionImpact") or {}).get("status") == "unchanged"
            and not any(event.get(k) for k in ("strategyPhases", "outcome", "managementResponseChanged")))


def _measured_changes(current, previous, events, judgment, currency):
    rules = {r.get("id"): r for r in current.get("rules") or []}
    causes = {rid for event in events for rid in notice_rule_ids(event)}
    if not causes or len(causes) > 4 or any(not rule_notice_execution_proven(rules.get(rid) or {})
            or rules[rid].get("referenceOnly") or rules[rid].get("evidenceUsableForJudgement") is False for rid in causes):
        return causes, rules, []
    selections = selected_measurements(judgment, (previous.get("decisionBrief") or {}).get("judgment") or {},
        events, currency, cause_only=True, rule_labels={rid: r.get("label") for rid, r in rules.items()})
    covered = {rid for selected in selections for rid in [selected["ruleId"], *selected["nativeRuleIds"]]}
    if not causes.issubset(covered) or any(numeric(s["measurement"].get("expectedValue")) is None
            or s["measurement"].get("operator") not in OPERATORS for s in selections):
        return causes, rules, []
    return causes, rules, selections


def relative_performance_sentence(proxy, value, *, both_down, compact=False):
    difference = decimal(abs(value)) + "%p "
    if both_down:
        return proxy + "보다 " + difference + ("덜" if value > 0 else "더") + " 하락" + ("" if compact else "했습니다.")
    return proxy + "보다 수익률이 " + difference + ("높" if value > 0 else "낮") + ("음" if compact else "았습니다.")


def compact_market_values(selections, currency, facts=None, *, roles=None):
    if roles:
        groups = {}
        for selected in selections:
            own = roles.get(selected["ruleId"])
            linked = {roles[rid] for rid in selected["nativeRuleIds"] if rid in roles}
            label = own or (next(iter(linked)) if len(linked) == 1 else "")
            groups.setdefault(label, []).append(selected)
        values, proxies = [], set()
        for label, rows in groups.items():
            formatted, observed = compact_market_values(rows, currency, facts)
            values.extend([label, *formatted] if label else formatted)
            proxies.update(observed)
        return values, proxies
    rows, relative, paired_details = [], {}, {}
    bands = measured_bands(selections)
    by_index = {idx: band for band in bands for idx in band["indices"]}
    for index, selected in enumerate(selections):
        band = by_index.get(index)
        if band:
            if index == band["indices"][0]:
                rows.extend(band_rows(band, currency, facts or {}))
            continue
        row, field = selected["measurement"], selected["field"]
        prior = numeric((selected.get("previous") or {}).get("observedValue"))
        value = numeric(row["observedValue"])
        context = row.get("context") or {}
        proxy = context.get("proxySymbol")
        if (field != "relativeReturnPct" or context.get("comparisonWindow") != "session-change" or not proxy or not value
                or numeric(row.get("expectedValue")) is None or row.get("operator") not in OPERATORS):
            rows.append(_value_row(selected, currency))
            continue
        stock, comparison = numeric(context.get("stockChangeRate")), numeric(context.get("proxyChangeRate"))
        both_down = stock is not None and comparison is not None and stock < 0 and comparison < 0
        key = (str(proxy), row.get("evidenceId"), value, prior, both_down, stock, comparison,
               (row.get("provenance") or {}).get("sourceAsOf"), context.get("comparisonBasis"))
        if context.get("comparisonBasis") == "paired-prior-close-v1":
            prices = [numeric(context.get(name)) for name in
                      ("stockStartPrice", "stockEndPrice", "proxyStartPrice", "proxyEndPrice")]
            if all(value is not None for value in prices):
                paired_details[key] = (clock(context.get("stockStartAt")) + " → " + clock(context.get("stockEndAt"))
                    + " · 종목 " + price_money(prices[0], "USD") + "→" + price_money(prices[1], "USD")
                    + " · " + str(proxy) + " " + price_money(prices[2], "USD") + "→" + price_money(prices[3], "USD"))
        thresholds = relative.setdefault(key, [])
        operator, target = row["operator"], numeric(row["expectedValue"])
        boundary = number_boundary(field, target, operator, currency)
        boundary += " · 충족" if NUMBER_OPERATORS[operator](value, target) else " · 미충족"
        if boundary not in thresholds:
            thresholds.append(boundary)
    facts = []
    for key, thresholds in relative.items():
        proxy, _, value, prior, both_down, stock, comparison, at, basis = key
        line = relative_performance_sentence(proxy, value, both_down=both_down)
        if prior is not None and prior != value:
            line += " 이전 차이 " + _number("relativeReturnPct", prior, currency) + "."
        if stock is not None and comparison is not None:
            label = {"same-market-previous-close": " 같은 거래일 전일 종가 기준: 종목 ",
                     "paired-prior-close-v1": " 동일 관측 구간 수익률: 종목 "}.get(basis, " 각 공급자 기준 등락률: 종목 ")
            line += label + decimal(stock, signed=True) + "% · " + proxy + " " + decimal(comparison, signed=True) + "%."
        if isinstance(at, str) and len(at) == 10:
            line += " " + at + " 자료입니다."
        facts.append(line + " 기준 " + " / ".join(thresholds))
        if key in paired_details:
            facts.append(paired_details[key])
    return facts + rows, {(key[0], key[2] > 0) for key in relative}


def added_risk_observations(events, current, selections, currency):
    """Promote the observed values of added risks, never inferred threshold crossings."""
    if (not events or current.get("proofIdentityVerified") is not True
            or not all(current.get(key) for key in SCOPE)
            or any(e.get("purpose") != "hypothesis-evidence" or e.get("changeKind") != "mixed-evidence"
                   or any(e.get(key, current[key]) != current[key] for key in SCOPE) for e in events)):
        return None
    added, removed = set(), set()
    for event in events:
        verified = {r.get("ruleId") for r in event.get("ruleComparisons") or [] if r.get("comparison") == "verified"}
        for change in event.get("evidenceChanges") or []:
            kind = change.get("kind")
            if kind not in {"counter-added", "counter-removed"}:
                return None
            target = added if kind == "counter-added" else removed
            for link in change.get("evidence") or []:
                rid = (link.get("evidence") or {}).get("ruleId")
                if not rid or rid not in verified or link.get("change") != kind.removeprefix("counter-"):
                    return None
                target.add(rid)
    if len(added) < 2 or not removed or added & removed:
        return None
    labels, values, represented = [], [], set()
    for selection in selections:
        rid = selection["ruleId"]
        if rid not in added:
            continue
        row, field = selection["measurement"], selection["field"]
        actual, cutoff = numeric(row.get("observedValue")), numeric(row.get("expectedValue"))
        compare = NUMBER_OPERATORS.get(row.get("operator"))
        at = _usable_clock(row)
        if not compare or None in (actual, cutoff, at) or not compare(actual, cutoff):
            continue
        represented.add(rid)
        labels.append(number_comparison(field, actual, currency, display=_measurement_name(row, field)))
        data_time = (row.get("provenance") or {}).get("sourceAsOf")
        source = "" if isinstance(data_time, str) and len(data_time) == 10 else " · " + clock(at)
        values.append(_value_row(selection, currency) + source)
    if represented != added:
        return None
    observed = " · ".join(dict.fromkeys(labels))
    title = observed if len(labels) == len(added) == 2 and len(observed) <= 64 else "위험 조건 " + str(len(added)) + "개 확인"
    return title, ["이번 판단에 아래 위험 근거 " + str(len(added)) + "개가 추가됐습니다.", *dict.fromkeys(values)]


def correction_digest(packet, judgment, currency, summary_version):
    """Lead a delivered counter-evidence update with its frozen response."""
    current, previous = packet.get("current") or {}, packet.get("previous") or {}
    events = packet.get("customerEvents") or []
    impact = (packet.get("policyLifecycle") or {}).get("decisionImpact") or {}
    plan = scoped_response_plan(judgment)
    if (not plan or current.get("proofIdentityVerified") is not True or not events
            or not all(_correction_only(event) for event in events)
            or impact.get("changedResponses") or impact.get("releasedRuleIds")
            or plan.get("selectedMarketAction") or judgment.get("finalMarketActionSelected")):
        return None
    causes, rules, selections = _measured_changes(current, previous, events, judgment, currency)
    if not selections or any(rules[rid].get("evidenceUsableForJudgement") is not True for rid in causes):
        return None

    values, relative = compact_market_values(selections, currency, roles=measurement_roles(packet))
    proxies = sorted({name for name, _ in relative})
    mixed_proxies = len(proxies) > 1 and len({positive for _, positive in relative}) > 1
    facts = snapshot_facts(current)
    quantity = numeric(facts.get("quantity"))
    opposing = any(link.get("opposingDirections") for link in saved_composition(judgment).get("relationships") or [])
    policy = current_policy_lead(current, plan)
    lead = policy or observation_judgment(plan, quantity, causes, opposing)
    decision = ("매도 시점과 수량은 아직 정해지지 않았습니다." if policy
                else "이번 근거 변화로 매매 판단을 바꾸지 않았습니다.")
    purpose = ("비교 대상에 따라 주가 흐름이 다르게 나타났습니다." if mixed_proxies
               else "기존 판단을 다시 살펴볼 근거가 추가됐습니다.")
    price, daily = numeric(facts.get("currentPrice")), numeric(facts.get("priceChangeRate"))
    label = quote_change_label(current)
    market = (price_money(price, currency) + (" (" + ("전일" if label == "전일 대비" else label) + " " + decimal(daily, signed=True) + "%)" if daily is not None else "")
              if price is not None else "현재가 미확인")
    next_rows = (["다음 시세에서 " + "·".join(proxies) + "와의 등락률 차이가 이어지는지 확인합니다."] if mixed_proxies
                 else ["새 자료에서 " + measurement_predicate(selected, currency) + " 조건이 이어지는지 확인합니다."
                       for selected in selections[:2]])
    changes = changed_rule_rows(packet)
    return {"version": summary_version, "lead": lead, "judgment": judgment, "decisionImpact": impact,
            "focusContract": {"version": FOCUS_VERSION, "comparisonBasis": "previous-successful-relation-receipt",
                              "changedRules": changes, "marketSnapshotRole": "reference-only"},
            "sections": [("notification-purpose", "알림 이유", [purpose]),
                         ("changed-rules", "달라진 규칙", changed_rule_text(changes)),
                         ("decision-impact", "규칙에 사용된 수치", values),
                         ("decision-basis", "현재 판단", [decision]),
                         ("current-snapshot", "참고 시세", [market]),
                         ("next-check-contract", "다음 확인", next_rows)]}


def observation_digest(packet, judgment, currency, summary_version):
    current, previous = packet.get("current") or {}, packet.get("previous") or {}
    events = packet.get("customerEvents") or []
    impact = (packet.get("policyLifecycle") or {}).get("decisionImpact") or {}
    if (not judgment or current.get("proofIdentityVerified") is not True or not events
            or not all(_observation_only(e) for e in events)
            or impact.get("changedResponses") or impact.get("releasedRuleIds")):
        return None
    causes, rules, selections = _measured_changes(current, previous, events, judgment, currency)
    if not selections:
        return None
    states = list(dict.fromkeys(STATES[e["changeKind"]] for e in events))
    names = list(dict.fromkeys(_name(s, rules) for s in selections))
    change = " · ".join(names + states)
    market_facts = snapshot_facts(current)
    changes = changed_rule_rows(packet)
    values, _ = compact_market_values(selections, currency, market_facts, roles=measurement_roles(packet))
    bands = measured_bands(selections)
    band = bands[0] if len(bands) == 1 and len(selections) == 2 else None
    if band and band["low"] <= band["actual"] <= band["high"]:
        change = ("이번 시세가 관찰 기준으로 정한 가격 범위 안에 있습니다." if band["field"] in AVERAGE_DAYS
                  else "이번 관측값이 정해 둔 범위 안에 있습니다.")
    elif all(event.get("changeKind") == "reactivated" for event in events):
        change = "관찰 조건이 다시 확인됐습니다: " + " · ".join(names[:2]) + "."
    elif all(event.get("changeKind") in {"observed", "support-added"} for event in events):
        change = "살펴볼 근거가 새로 확인됐습니다: " + " · ".join(names[:2]) + "."
    if detail := reactivation_detail(events, current, selections, currency):
        change += " " + detail
    if all((event.get("decisionImpact") or {}).get("status") == "unchanged" for event in events):
        change += " 새로 정한 매매 대응은 없습니다."
    hypotheses = []
    for event in events:
        topic = hypothesis_words(event.get("hypothesis") or {})[0]
        if event.get("changeKind") == "reactivated":
            topic += {"invalidated": " · 근거가 해제된 뒤 이번 판정에서 조건이 성립했습니다.",
                      "expired": " · 이전 확인 기간이 끝난 뒤 이번 판정에서 조건이 성립했습니다."
                      }.get(event.get("previousState"), "")
        hypotheses.append(topic)
    hypotheses = list(dict.fromkeys(hypotheses))
    # Keep material opposing evidence visible even when the other rule did not change.
    composition = saved_composition(judgment)
    group_ids = {g["id"] for g in composition.get("evidenceGroups") or [] if g.get("id")
                 and (g.get("ruleId") in causes or set(g.get("nativeRuleIds") or []) & causes)}
    related = [r for r in composition.get("relationships") or [] if {r.get("left"), r.get("right")} & group_ids]
    opposing = any(r.get("opposingDirections") for r in related)
    if not opposing and len(causes) > 1 and any(r.get("sharedObservation") and {r.get("left"), r.get("right")} <= group_ids for r in related):
        hypotheses.append("같은 자료를 쓰는 규칙은 별개의 확인 근거로 합산하지 않음")
    facts = market_facts
    plan = scoped_response_plan(judgment)
    policy = current_policy_lead(current, plan)
    lead = policy or observation_judgment(plan, numeric(facts.get("quantity")), causes, opposing)
    if policy and opposing:
        hypotheses.append("서로 반대되는 근거가 있어 매매 방향은 판단을 보류합니다.")
    price = numeric(facts.get("currentPrice"))
    market = price_money(price, currency) if price is not None else "현재가 미확인"
    # The compact evidence rows may be regrouped; keep the caveat with the quote.
    if any(s["field"] == "priceChangeRate" and s.get("priorLabel", "이전 알림") == "이전 알림"
           and numeric((s.get("previous") or {}).get("observedValue")) is not None for s in selections):
        former = snapshot_facts(previous).get("quoteSource")
        latest = market_facts.get("quoteSource")
        if former and latest and former != latest:
            market += " · 이전 알림과 시세 출처가 달라 전일 대비 등락률의 기준 가격이 다를 수 있습니다."
    next_rows = measurement_next_rows(selections, currency, facts)
    return {"version": summary_version, "observationDigestVersion": VERSION,
        "lead": lead, "judgment": judgment, "decisionImpact": impact,
        "focusContract": {"version": FOCUS_VERSION, "comparisonBasis": "previous-successful-relation-receipt",
            "changedRules": changes, "marketSnapshotRole": "reference-only"},
        "sections": [("notification-purpose", "알림 이유", [change]),
                     *(([("changed-rules", "달라진 규칙", changed_rule_text(changes))]) if changes else []),
                     ("decision-impact", "규칙에 사용된 수치", values),
                     ("decision-basis", "관련 가설", hypotheses),
                     ("current-snapshot", "참고 시세", [market]),
                     ("next-check-contract", "다음 확인", next_rows)]}
