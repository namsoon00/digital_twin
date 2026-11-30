"""Explain review limits from the frozen decision, without deciding a trade."""

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven

from .composed_rule_presentation import AVERAGE_DAYS, number_comparison, selected_measurements
from .observation_market_snapshot import decimal, numeric, snapshot_facts
from .relation_change_presentation import OPERATORS
from .rule_event_presentation import ACTION_LABELS
from .relation_notice_focus import RULE_WORDS, notice_rule_ids
from .rule_observation_digest import band_rows, compact_market_values, measured_bands


SCOPE = ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId")
PENDING = {"shadow", "observed", "limited-active"}


def _results(entry, current):
    pending = {row.get("id"): row for row in entry.get("hypotheses") or []
               if row.get("id") and row.get("executionEligible") is False and row.get("qualification") in PENDING}
    for hypothesis in current.get("hypotheses") or []:
        saved = pending.get(hypothesis.get("id"))
        qualification = hypothesis.get("qualification") or {}
        count, rate = numeric(qualification.get("decisiveOutcomeCount")), numeric(qualification.get("directionalHitRate"))
        if (saved and qualification.get("status") == saved.get("qualification")
                and count is not None and count >= 0 and count == numeric(saved.get("outcomeCount"))
                and rate is not None and 0 <= rate <= 1):
            result = ("판정 가능한 " + decimal(count, 0) + "건의 적중률은 " + decimal(rate * 100) + "%였습니다."
                      if count else "아직 판정 가능한 결과가 없습니다.")
            floor = numeric((qualification.get("policy") or {}).get("activeFloor"))
            if floor is not None and floor > count:
                result += " 운영 검토에는 최소 " + decimal(floor, 0) + "건이 필요합니다."
            return result
    return ""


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
    entry_deferred = (numeric(facts.get("quantity")) == 0 and "BUY" in actions
                      and "BUY" not in (brief.get("candidateActions") or [])
                      and any(r.get("action") == "BUY" and r.get("exclusionReasons") == ["outside-allowed-actions"]
                              for r in candidates))
    checks = [("매수 대기 기준", r["ruleId"]) for r in brief.get("checks") or []
              if entry_deferred and r.get("decisionEffect") == "defer" and r.get("ruleId") in rules]
    support = [(ACTION_LABELS[r["action"]] + " 검토 근거", r["ruleId"]) for r in candidates if r["action"] in actions]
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
    entries = [row for key in ("unavailableCandidates", "candidates") for row in brief.get(key) or []
               if row.get("action") in ACTION_LABELS and row.get("ruleId") in rules
               and "blocked-action" not in (row.get("exclusionReasons") or [])
               and any(h.get("executionEligible") is False and h.get("qualification") in PENDING
                       for h in row.get("hypotheses") or [])]
    limit_rows = []
    seen = set()
    for row in entries:
        action = row["action"]
        if action in seen or any(c.get("action") == action and c.get("executionEligible") is True
                                 for c in brief.get("candidates") or []):
            continue
        seen.add(action)
        limit_rows.append(ACTION_LABELS[action] + " 근거는 성과 검증 단계입니다. " + _results(row, current))
    result = {"limits": [line.rstrip() for line in limit_rows[:2]]}

    # A price band only explains the decision when the saved brief identifies
    # that exact rule as a current deferral and no explicit buy block supersedes it.
    facts = snapshot_facts(current)
    blocked = set(brief.get("blockedActions") or []) | set(judgment.get("blockedActions") or [])
    if numeric(facts.get("quantity")) != 0 or "BUY" in blocked or brief.get("comparisonRequired") is True:
        return result
    defer_rules = {c.get("ruleId") for c in brief.get("checks") or [] if c.get("decisionEffect") == "defer"}
    band = next((b for b in measured_bands(selections) if b["ruleId"] in defer_rules & rules.keys()
                 and b["field"] in AVERAGE_DAYS and b["low"] <= b["actual"] <= b["high"]), None)
    if not band or "BUY" in (brief.get("candidateActions") or []):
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
    next_check = ("위쪽 경계를 넘으면 이 가격 대기 조건을 다시 봅니다. "
                  "아래쪽 경계를 밑돌면 평균 가격을 다시 회복하는지 확인합니다. "
                  "신규 매수 검토에는 수급 등 진입 근거의 유지와 적용 중인 대기 조건 해제, 성과 검증 통과가 필요합니다."
                  if excluded else "주가가 정해진 범위에 머무는지, 위쪽이나 아래쪽으로 벗어나는지 확인합니다.")
    return {**result, "lead": "지금은 신규 매수를 보류합니다.",
            "reason": "주가가 평균 가격 주변의 진입 대기 범위에 있습니다.",
            "range": band_rows(band, currency, facts, "대기 범위"),
            "support": joined,
            "next": next_check}
