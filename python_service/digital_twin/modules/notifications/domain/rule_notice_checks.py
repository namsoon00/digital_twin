"""Present frozen rule checks separately from that exact rule's past outcomes."""

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven

from .composed_rule_presentation import (
    AVERAGE_DAYS, removal_measurements, removal_measurement_text, removal_next_check, selected_measurements,
)
from .observation_market_snapshot import decimal, numeric, snapshot_facts
from .relation_change_presentation import OPERATORS
from .relation_notice_focus import SCOPE, changed_rule_rows, rule_display_name
from .rule_event_presentation import ACTION_LABELS, horizon_label
from .rule_observation_digest import compact_market_values, measured_bands, measurement_next_rows


BUY_WAIT_RULE = "graph.watchlist.pullback.entry.v1"
RULE_MEANINGS = {
    "graph.price.reclaim.thesis_support.v1": "주가가 이동평균 위에 있는지 봅니다.",
    BUY_WAIT_RULE: "주가가 평균선 주변의 대기 범위에 있는지 봅니다.",
    "graph.watchlist.temporal.recovery_entry.v1": "저점에서 반등한 뒤 상승이 이어지는지 봅니다.",
}


def exact_rule_qualification(rule, hypothesis):
    claim, owner = rule.get("claimContract") or {}, hypothesis.get("claimContract") or {}
    keys = ("ruleId", "claimContractId", "ruleFingerprint")
    if (claim.get("claimType") == "market-hypothesis" and claim.get("ruleId") == rule.get("id")
            and all(claim.get(key) and owner.get(key) == claim[key] for key in keys)):
        return hypothesis.get("qualification") or {}
    return {}


def _performance(rule, current):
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


def _role(rule_id, brief, changes):
    if not changes or all(row["state"] in {"처음 확인", "조건 충족", "지지 근거 추가"} for row in changes):
        if any(row.get("ruleId") == rule_id and row.get("decisionEffect") == "defer" for row in brief.get("checks") or []):
            return "매수 대기 조건" if rule_id == BUY_WAIT_RULE else "추가 확인 조건"
        names = [ACTION_LABELS[row["action"]] for key in ("candidates", "unavailableCandidates")
                 for row in brief.get(key) or [] if row.get("ruleId") == rule_id
                 and row.get("decisionEffect") == "support"
                 and row.get("action") in ACTION_LABELS
                 and row.get("exclusionReasons") in (None, [], ["outside-allowed-actions"])]
        if names:
            return "·".join(dict.fromkeys(names)) + " 검토 근거"
    return next((row["role"] for row in changes if row["role"]), "")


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
    before = (previous.get("decisionBrief") or {}).get("judgment") or {}
    facts = snapshot_facts(current)
    groups = []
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
        if usable and not removed:
            selections = [s for s in selected_measurements(judgment, before, [{"sourceRuleIds": [rid]}], currency,
                                                           limit=8, cause_only=True, rule_labels={})
                          if s["ruleId"] == rid and s["measurement"].get("operator") in OPERATORS
                          and numeric(s["measurement"].get("expectedValue")) is not None]
        values, _ = compact_market_values(selections, currency, facts)
        if removed:
            values = [removal_measurement_text(row, currency) for row in removed]
        checks = [removal_next_check(removed, currency)] if removed else measurement_next_rows(selections, currency, facts)
        state = " · ".join(dict.fromkeys(row["state"] for row in change)) if change else "현재도 적용 중"
        compact_check = checks[0] if checks else "새 자료에서 이 규칙의 조건을 다시 확인합니다."
        bands = measured_bands(selections)
        if (len(bands) == 1 and len(selections) == 2 and bands[0]["field"] in AVERAGE_DAYS
                and bands[0]["low"] <= bands[0]["actual"] <= bands[0]["high"]):
            compact_check = "새 평균으로 범위를 계산해 주가가 범위 밖으로 움직이는지 봅니다."
        groups.append({"ruleId": rid, "title": rule_display_name(rule, change[0]["label"] if change else "매수 대기 기준"),
                       "state": state, "trigger": bool(change), "role": _role(rid, brief, change) if usable else "",
                       "meaning": RULE_MEANINGS.get(rid) or next((r["meaning"] for r in change if r["meaning"]), ""),
                       "values": values, "checks": checks or [compact_check], "compactCheck": compact_check,
                       "performance": _performance(rule, current)})

    original = {key: (title, rows) for key, title, rows in summary["sections"]}
    sections = []
    # Leave room for the reference price, detail link and any continuing restriction.
    room = 760 - len(lead) - sum(len(row) for key in ("current-snapshot", "remaining-policy")
                                 for row in original.get(key, ("", []))[1])
    shown = 0
    for group in groups:
        values = group["values"][:2] or ["이번 판정의 비교 수치가 확인되지 않았습니다."]
        state = group["state"] + (" · " + group["role"] if group["role"] else "")
        if group["meaning"] and (not group["role"] or group["ruleId"] in RULE_MEANINGS):
            state += " — " + group["meaning"]
        rows = [state, *values, "다음 확인 · " + group["compactCheck"]]
        size = len(group["title"]) + sum(len(row) + 1 for row in rows)
        if shown == 3 or size > room:
            break
        sections.append(("rule-check-" + str(shown + 1), group["title"], rows))
        shown += 1
        room -= size
    if not shown:
        return summary
    if shown < len(groups):
        sections.append(("rule-check-more", "상세에서 이어 보기", ["추가 규칙 " + str(len(groups) - shown) + "개"]))
    for key in ("remaining-policy", "current-snapshot"):
        if key in original:
            sections.append((key, *original[key]))
    return {**summary, "lead": lead, "sections": sections, "ruleChecks": groups}
