"""Explain review limits from the frozen decision, without deciding a trade."""

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven

from .composed_rule_presentation import AVERAGE_DAYS, number_comparison, selected_measurements
from .observation_market_snapshot import decimal, numeric, snapshot_facts
from .relation_change_presentation import OPERATORS
from .rule_event_presentation import ACTION_LABELS, horizon_label, scoped_response_plan
from .relation_notice_focus import RULE_WORDS, notice_rule_ids
from .rule_observation_digest import (
    average_band_prices, band_rows, compact_market_values, measured_bands, measurement_next_rows,
)


SCOPE = ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId")
PENDING = {"shadow", "observed", "limited-active"}


def _verified_qualifications(entry, current):
    pending = {row.get("id"): row for row in entry.get("hypotheses") or []
               if row.get("id") and row.get("executionEligible") is False and row.get("qualification") in PENDING}
    for hypothesis in current.get("hypotheses") or []:
        saved = pending.get(hypothesis.get("id"))
        qualification = hypothesis.get("qualification") or {}
        count, rate = numeric(qualification.get("decisiveOutcomeCount")), numeric(qualification.get("directionalHitRate"))
        if (saved and qualification.get("status") == saved.get("qualification")
                and count is not None and count >= 0 and count.is_integer() and count == numeric(saved.get("outcomeCount"))
                and rate is not None and 0 <= rate <= 1):
            yield hypothesis["id"], qualification, int(count), rate


def _results(measured):
    if not measured:
        return ""
    _, qualification, count, _ = measured
    if not count:
        return "아직 판정 가능한 결과가 없습니다."
    floor = numeric((qualification.get("policy") or {}).get("activeFloor"))
    return "검증 사례가 아직 부족합니다." if floor is not None and floor > count else ""


def _qualification_detail(action, measured):
    _, qualification, count, rate = measured
    policy = qualification.get("policy") or {}
    floor, required = numeric(policy.get("activeFloor")), numeric(policy.get("activeMinHitRate"))
    horizon = numeric(qualification.get("primaryHorizonMinutes"))
    parts = [ACTION_LABELS[action] + " 근거의 과거 검증"]
    if horizon and horizon > 0 and horizon.is_integer():
        parts.append("신호 " + horizon_label(horizon) + " 뒤 결과")
    parts.append((str(count) + "건 · 방향 적중률 " + decimal(rate * 100) + "%") if count
                 else "판정 가능한 결과 없음")
    if floor is not None and floor > 0 and floor.is_integer():
        parts.append("최소 " + decimal(floor, 0) + "건 필요")
    if required is not None and 0 < required <= 1:
        parts.append("적중률 기준 " + decimal(required * 100) + "%")
    return " · ".join(parts) + ". 이번 가격이 움직일 확률을 뜻하지 않습니다."


def _buy_validation(current, brief, judgment, rules):
    """Use one exact pending BUY hypothesis to explain the frozen decision."""
    blocked = set(brief.get("blockedActions") or []) | set(judgment.get("blockedActions") or [])
    if "BUY" in blocked:
        return {}
    candidates = [row for row in brief.get("candidates") or [] if row.get("action") == "BUY"]
    if not candidates or any(row.get("ruleId") not in rules or row.get("executionEligible") is not False
                             for row in candidates):
        return {}
    hypotheses = [h for row in candidates for h in row.get("hypotheses") or []]
    results = [item for row in candidates for item in _verified_qualifications(row, current)]
    if len({h.get("id") for h in hypotheses}) != 1 or len(results) != len(hypotheses):
        return {}
    identity, qualification, count, rate = results[0]
    policy = qualification.get("policy") or {}
    floor = numeric(policy.get("activeFloor"))
    required = numeric(policy.get("activeMinHitRate"))
    rate_short = count > 0 and required is not None and 0 < required <= 1 and rate < required
    sample_short = floor is not None and floor.is_integer() and count < floor
    if not (rate_short or sample_short):
        return {}

    reasons = []
    if count == 0 and sample_short:
        reasons.append("이 종목에서 같은 기준의 신호가 나온 뒤 성과를 판정할 수 있었던 사례는 아직 0건입니다.")
        claim = rules[candidates[0]["ruleId"]].get("claimContract") or {}
        owner = next((h.get("claimContract") for h in current.get("hypotheses") or []
                      if h.get("id") == identity), None)
        contract = claim.get("outcomeContract") or {}
        horizons = contract.get("outcomeHorizonMinutes") or []
        if (claim == owner and claim.get("ruleFingerprint") and claim.get("outcomeMetric") == "benchmark-adjusted-return"
                and len({r["ruleId"] for r in candidates}) == 1 and horizons
                and all(type(n) is int and n > 0 for n in horizons)):
            windows = "·".join(horizon_label(n) for n in sorted(set(horizons)))
            reasons.append("신호 발생 " + windows + " 뒤 종목 수익률을 같은 기간의 시장 기준 수익률과 비교합니다.")
    elif sample_short:
        reasons.append("검증 사례가 아직 부족합니다.")
    if rate_short:
        reasons.append("과거 검증 결과도 필요한 적중 기준에 못 미쳤습니다." if sample_short
                       else "과거 검증 결과가 필요한 적중 기준에 못 미쳤습니다.")
    return {"reason": " ".join(reasons), "hypothesisId": identity}


def _decision_rules(current, brief, judgment):
    if (not judgment or current.get("proofIdentityVerified") is not True
            or brief.get("authority") != "typedb-materialized-decision-effects"
            or any(not current.get(k) or brief.get(k) != current[k] for k in SCOPE)):
        return {}
    return {rule["id"]: rule for rule in current.get("rules") or []
            if rule.get("id") and rule.get("matched") is True
            and rule.get("evidenceUsableForJudgement") is True
            and not rule.get("referenceOnly") and rule_notice_execution_proven(rule)}


def related_decision_measurements(current, brief, judgment, events, currency):
    """Show other proven rules from the same decision, distinct from the alert trigger."""
    rules = _decision_rules(current, brief, judgment)
    if not rules or not events or any(e.get("policyState") or e.get("contextState") or e.get("strategyPhases")
                                     or e.get("outcome") for e in events):
        return []
    if any(key in event and event[key] != current.get(key) for event in events for key in SCOPE):
        return []
    changed = {rid for event in events for rid in notice_rule_ids(event)}
    linked = changed | {rid for event in events for rid in event.get("sourceRuleIds") or []}
    candidates = [row for key in ("candidates", "unavailableCandidates") for row in brief.get(key) or []
                  if row.get("action") in ACTION_LABELS and row.get("decisionEffect") == "support"
                  and row.get("ruleId") in rules and row.get("exclusionReasons") in (None, [], ["outside-allowed-actions"])]
    actions = {row["action"] for row in candidates if row["ruleId"] in linked}
    if not actions:
        return []
    facts = snapshot_facts(current)
    quantity = numeric(facts.get("quantity"))
    entry_deferred = (quantity == 0 and "BUY" in actions
                      and "BUY" not in (brief.get("candidateActions") or [])
                      and any(r.get("action") == "BUY" and r.get("exclusionReasons") == ["outside-allowed-actions"]
                              for r in candidates))
    checks = [("매수 대기 기준", r["ruleId"]) for r in brief.get("checks") or []
              if entry_deferred and r.get("decisionEffect") == "defer" and r.get("ruleId") in rules]
    support = [("가격 흐름 참고" if r["action"] == "HOLD" and quantity == 0 else ACTION_LABELS[r["action"]] + " 검토 근거",
                r["ruleId"]) for r in candidates if r["action"] in actions]
    rows, seen = [], set(changed)
    for role, rid in checks + support:
        if rid in seen:
            continue
        seen.add(rid)
        measured = selected_measurements(judgment, {}, [{"sourceRuleIds": [rid]}], currency,
                                         limit=2, cause_only=True, rule_labels={rid: rules[rid].get("label")})
        if not measured:
            continue
        if role == "매수 대기 기준" and (bands := measured_bands(measured)):
            values = band_rows(bands[0], currency, facts, "대기 범위")
        else:
            values, _ = compact_market_values(measured, currency, facts)
        rule = rules[rid]
        statement = (rule.get("claimContract") or {}).get("statement")
        name = RULE_WORDS.get(statement, (rule.get("label") or "", ""))[0]
        title = role + (" · " + name if name and name != rid else "")
        rows.append(title + " — " + ". ".join(values))
        if len(rows) == 2:
            break
    return rows


def action_explanation(current, brief, judgment, selections, currency):
    rules = _decision_rules(current, brief, judgment)
    if not rules:
        return {}
    facts = snapshot_facts(current)
    quantity = numeric(facts.get("quantity"))
    entries = [row for key in ("unavailableCandidates", "candidates") for row in brief.get(key) or []
               if row.get("action") in ACTION_LABELS and row.get("ruleId") in rules
               and (quantity != 0 or row.get("action") != "HOLD")
               and "blocked-action" not in (row.get("exclusionReasons") or [])
               and any(h.get("executionEligible") is False and h.get("qualification") in PENDING
                       for h in row.get("hypotheses") or [])]
    limit_rows = {}
    limit_hypotheses = {}
    details = {}
    for row in entries:
        action = row["action"]
        if action in limit_rows or any(c.get("action") == action and c.get("executionEligible") is True
                                 for c in brief.get("candidates") or []):
            continue
        measured = list(_verified_qualifications(row, current))
        if len(row.get("hypotheses") or []) == len(measured) == 1:
            limit_hypotheses[action] = measured[0][0]
            details.setdefault(measured[0][0], _qualification_detail(action, measured[0]))
        limit_rows[action] = (ACTION_LABELS[action] + " 근거는 성과 검증 단계입니다. "
                              + _results(measured[0] if measured else None)).rstrip()
        if len(limit_rows) == 2:
            break
    result = {"limits": limit_rows, "limitHypotheses": limit_hypotheses, "qualificationDetails": list(details.values()),
              "buyValidation": _buy_validation(current, brief, judgment, rules)}

    # A price band only explains the decision when the saved brief identifies
    # that exact rule as a current deferral and no explicit buy block supersedes it.
    blocked = set(brief.get("blockedActions") or []) | set(judgment.get("blockedActions") or [])
    plan = scoped_response_plan(judgment)
    if (numeric(facts.get("quantity")) != 0 or "BUY" in blocked
            or any(row.get("action") == "BUY" for row in plan.get("activeRestrictions") or [])):
        return result
    defer_rules = {c.get("ruleId") for c in brief.get("checks") or [] if c.get("decisionEffect") == "defer"}
    bands = [b for b in measured_bands(selections) if b["ruleId"] in defer_rules & rules.keys()
             and b["field"] in AVERAGE_DAYS and b["low"] <= b["actual"] <= b["high"]]
    if len(bands) != 1:
        return result
    band = bands[0]
    days = str(AVERAGE_DAYS[band["field"]])
    prices = average_band_prices(band, currency, facts)
    if prices:
        result["buyPriceWait"] = "현재가가 " + days + "일 평균 기준 매수 대기 범위(" + "~".join(prices) + ") 안에 있습니다."
    else:
        result["buyPriceWait"] = "현재가가 " + days + "일 평균 기준 매수 대기 범위 안에 있습니다."
    if "BUY" in (brief.get("candidateActions") or []) or brief.get("comparisonRequired") is True:
        return result
    excluded = [r for r in brief.get("unavailableCandidates") or []
                if r.get("action") == "BUY" and r.get("ruleId") in rules
                and r.get("exclusionReasons") == ["outside-allowed-actions"]]
    support = []
    if excluded:
        support = selected_measurements(judgment, {}, [{"sourceRuleIds": [r["ruleId"] for r in excluded]}], currency,
                                        limit=2, cause_only=True)
    joined = []
    for selected in support:
        row, field = selected["measurement"], selected["field"]
        target, operator = numeric(row.get("expectedValue")), row.get("operator")
        if target is not None and operator in OPERATORS:
            joined.append(number_comparison(field, numeric(row["observedValue"]), currency,
                                            target=target, operator=operator))
    next_check = measurement_next_rows([selections[index] for index in band["indices"]], currency, facts)[0]
    if excluded:
        next_check += " 신규 매수 검토에는 진입 근거의 유지와 성과 검증 기준 충족도 필요합니다."
    return {**result, "lead": "지금은 신규 매수를 보류합니다.",
            "reason": "주가가 평균 가격 주변의 진입 대기 범위에 있습니다.",
            "range": band_rows(band, currency, facts, "대기 범위"),
            "support": joined,
            "next": next_check}
