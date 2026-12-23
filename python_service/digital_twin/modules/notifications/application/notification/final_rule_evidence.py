"""Verify rule explanations against the customer-visible artifact, after layout."""

import html
import re

from ...domain.composed_rule_presentation import FLOW_PARTIES, measurement_clock_note, number_comparison, selected_measurements, removal_measurements, removal_measurement_text, reactivation_comparisons
from ...domain.investment_notice_change import DecisionView, qualification_wait_label
from ...domain.observation_market_snapshot import snapshot_facts, numeric
from ...domain.relation_change_presentation import FIELDS, OPERATORS, condition_clause, measurement
from ...domain.relation_notice_focus import SCOPE, changed_rule_rows, notice_rule_ids, plain_change_state, rule_display_name
from ...domain.rule_entry_wait_presentation import entry_wait_presentation
from ...domain.rule_context_event import verified_context_comparisons
from ...domain.rule_event_presentation import ACTION_LABELS
from ...domain.rule_notice_evidence import policy_notice_evidence
from ...domain.rulebox_decision_presentation import threshold
from ...domain.rule_observation_digest import compact_market_values


def _text(value):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", value)).split())


def _comparisons(rows, currency, facts, *, outcome=False):
    for row in rows:
        if row.get("judgementEvidenceUsable") is False or row.get("freshnessStatus") in {"missing", "unknown", "stale", "expired"}:
            continue
        field = row.get("metric" if outcome else "field")
        value, op = row.get("observedValue"), row.get("operator")
        target = row.get("threshold") if outcome else threshold(row, facts).get("value")
        if field in FIELDS and op in OPERATORS and numeric(value) is not None and numeric(target) is not None:
            yield condition_clause(field, op, target, currency) + " / 확인값 " + measurement(field, value, currency)


def _blocks(packet):
    cur = packet["current"]
    events = packet["customerEvents"]
    rules = {r["id"]: r for r in cur.get("rules") or [] if r.get("id")}
    facts = snapshot_facts(cur)
    currency = facts.get("currency") or ("USD" if cur.get("market") == "US" else "KRW")
    brief = cur.get("decisionBrief") or {}
    judgment = brief.get("judgment") or {}
    if any(judgment.get(k) != cur[k] or brief.get(k) != cur[k] for k in SCOPE):
        judgment = {}
    policy = policy_notice_evidence(packet)
    view = DecisionView.read(cur)
    wait = qualification_wait_label(cur, view) if view else ""
    decision = ("종합 규칙 판단: " + wait + " (성과 검증 기준 미충족)." if wait else
                "이 규칙의 결과만으로 최종 매매 판단을 확인할 수 없습니다." if not view else
                "종합 규칙 판단에서는 매수나 매도를 결정하지 않았습니다." if view.final == "NO_ACTION" else
                "종합 규칙 판단: " + ACTION_LABELS[view.final] + ". 개별 규칙 하나의 결론은 아닙니다.")
    by_rule = {}
    compact_by_rule = {}
    if judgment and any(not any(e.get(k) for k in ("entryWaitState", "policyState", "outcome")) for e in events):
        # Reproduce the same rule-scoped comparisons used by the readable body.
        # Keep the raw comparison fallback independent of the rendered document.
        before = ((packet.get("previous") or {}).get("decisionBrief") or {}).get("judgment") or {}
        selections = selected_measurements(judgment, before, events, currency, limit=None,
                                           cause_only=True, rule_labels={})
        for rid in {row["ruleId"] for row in selections}:
            own = [row for row in selections if row["ruleId"] == rid]
            own = reactivation_comparisons(own, events, cur["symbol"])
            compact_by_rule[rid] = compact_market_values(own, currency, facts)[0]
        # This supplement checks the current witness only; the main body owns history.
        for row in selected_measurements(judgment, {}, events, currency, limit=None, cause_only=True, rule_labels={},
                                         show_missing_previous=False):
            measurement_row = row["measurement"]
            operator, target = measurement_row.get("operator"), numeric(measurement_row.get("expectedValue"))
            if operator in OPERATORS and target is not None:
                # A model signal may be shared; its own rule always owns its threshold.
                line = (number_comparison(row["field"], numeric(measurement_row["observedValue"]), currency,
                                          target=target, operator=operator, show_result=False) + measurement_clock_note(measurement_row)
                        if row["field"] in FLOW_PARTIES else row["text"])
                by_rule.setdefault(row["ruleId"], []).append(line)
    for event in events:
        if state := event.get("entryWaitState"):
            prior = event.get("previousEntryWaitState") or {}
            if (any(state.get(k) != cur[k] for k in SCOPE) or
                    (prior and any(prior.get(k) != cur[k] for k in ("accountId", "symbol", "worldId")))):
                raise ValueError("entry-wait-evidence-scope")
            display = entry_wait_presentation(event, cur, packet.get("previous"))
            yield None, [*display["rows"], display["lead"], display["impact"]], False, []
            continue
        single = {**packet, "customerEvents": [event]}
        changes = {r["ruleId"]: r for r in changed_rule_rows(single)}
        removed = removal_measurements(cur, packet.get("previous") or {}, [event])
        for rid in notice_rule_ids(event) or [None]:
            rule, change = rules.get(rid, {}), changes.get(rid, {})
            label = change.get("displayName") or rule_display_name(rule, event.get("ruleLabel") or "규칙명 미기록")
            if label == "연결된 조건" or label == rid:
                label = "규칙명 미기록"
            values = []
            if event.get("policyState"):
                values = [r["text"] for r in policy.get("measurements", [])
                          if r.get("ruleId") == rid and r.get("eventId") == event.get("eventId")]
            elif event.get("outcome"):
                values = list(_comparisons((event["outcome"].get("payload") or {}).get("criterionAssessments") or [],
                                           currency, facts, outcome=True))
            elif event.get("contextState"):
                values = [row["text"] for row in verified_context_comparisons(cur, event, rule)]
            else:
                values = [removal_measurement_text(r, currency) for r in removed if r["ruleId"] == rid]
                if not values and event.get("changeKind") not in {"invalidated", "support-removed", "counter-removed", "expired"}:
                    values = by_rule.get(rid, [])
                    if not values and not rule.get("referenceOnly") and rule.get("evidenceUsableForJudgement") is not False:
                        conditions = rule.get("conditions") or (event.get("conditions") if len(changes) == 1 else []) or []
                        values = list(_comparisons(conditions, currency, facts))
            result = {"outcome-confirmed": "관측 결과가 기준을 뒷받침함", "outcome-contradicted": "관측 결과가 기준에 반함",
                      "outcome-inconclusive": "결과 판정 보류"}.get(event.get("changeKind"), change.get("state"))
            if event.get("policyState") and policy.get("issues"):
                result = "관리 조건 변경 여부를 확인할 수 없음"
            decision_text = decision
            if event.get("contextState") and values:
                result = "시장 관찰 기준 충족"
                decision_text = "이 규칙은 시장 관찰용이며 매매 판단을 정하지 않습니다."
            method = change.get("meaning") or ("아래 확인값을 각각의 기준과 비교합니다." if values else "판정 방식 미기록")
            compact = compact_by_rule.get(rid, []) if values and values == by_rule.get(rid) else []
            yield rid, [label + ": " + method, *dict.fromkeys(values or ["이 규칙의 실제 비교값과 기준을 확인할 수 없습니다."]),
                   "규칙 결과: " + plain_change_state(result or "판정 기록 미확인"), decision_text], not values or label == "규칙명 미기록", compact


def _visible_rule_comparison(rendered, context, rid, expected):
    """Verify this rule's own readable section and every frozen comparison.

    A number appearing under another rule or in a headline is insufficient.
    """
    if not rid or not expected:
        return False
    summary = context.get("ruleboxNotificationSummary") or {}
    visible = summary.get("visibleRuleIds") or []
    if visible.count(rid) != 1:
        return False
    group = next((row for row in summary.get("ruleChecks") or [] if row.get("ruleId") == rid), {})
    section_key = "rule-check-" + str(visible.index(rid) + 1)
    section = next((row for row in (context.get("customerInvestmentDocument") or {}).get("sections") or []
                    if row.get("key") == section_key), {})
    rows = section.get("rows") or []
    title = section.get("title") or ""
    if (not title or not group.get("title") or not title.startswith(group["title"])
            or not all(value in group.get("values", []) and value in rows for value in expected)):
        return False
    # Match complete section blocks, ignoring HTML and bullet indentation only.
    def normalized_block(value):
        return tuple(_text(line).removeprefix("• ") for line in value.splitlines() if _text(line))
    expected_block = normalized_block("\n".join([title, *rows]))
    return any(normalized_block(block) == expected_block for block in rendered.split("\n\n"))


def ensure_final_rule_evidence(rendered, context, account_id):
    packet = context.get("relationChangeEvidence") or {}
    if not isinstance(packet, dict) or not packet.get("customerEvents"):
        if context.get("ruleEvidenceRequired") is True:
            context["finalRuleEvidenceQuality"] = {"status": "unverified", "reason": "source-missing"}
            return "판정에 사용한 규칙 이름·기준·실제 비교값이 전달되지 않아 규칙 결과와 매매 판단을 확인할 수 없습니다."
        return rendered
    current = packet.get("current") or {}
    events = packet["customerEvents"]
    if (not isinstance(current, dict) or current.get("proofIdentityVerified") is not True or not all(current.get(k) for k in SCOPE)
            or current["accountId"] != account_id or context.get("symbol") not in (None, "", current["symbol"])
            or not isinstance(events, (tuple, list))
            or any(not isinstance(e, dict) or any(k in e and e[k] != current[k] for k in SCOPE) for e in events)):
        context["finalRuleEvidenceQuality"] = {"status": "unverified", "reason": "source-identity"}
        return "규칙의 판단 근거를 이 알림의 계정·종목과 대조할 수 없어 비교 결과와 매매 판단을 표시하지 않습니다."
    original = _text(rendered)
    escape = html.escape if re.search(r"</(?:b|i|code|a)>", rendered) else str
    additions, count, partial = [], 0, False
    try:
        blocks = list(_blocks(packet))
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        context["finalRuleEvidenceQuality"] = {"status": "unverified", "reason": "malformed-rule-evidence"}
        return "판정 기록이 불완전해 규칙 기준과 실제 비교값을 대조할 수 없습니다. 이 알림으로 매매 판단을 확인할 수 없습니다."
    for rid, lines, incomplete, compact in blocks:
        count += 1
        partial |= incomplete
        if not incomplete and _visible_rule_comparison(rendered, context, rid, compact):
            continue
        # With multiple rules a value visible elsewhere is not a witness for this rule.
        if len(blocks) == 1:
            missing = [line for line in lines if _text(line) not in original]
            if not missing:
                continue
            lines = list(dict.fromkeys([lines[0], *missing]))
        elif _text(" ".join(lines)) in original:
            continue
        block = "\n".join(escape(line) for line in lines)
        if block not in additions:
            additions.append(block)
    context["finalRuleEvidenceQuality"] = {"version": "final-rule-evidence-v2", "ruleChecks": count,
                                         "supplemented": len(additions), "status": "partial" if partial else "verified"}
    if not additions:
        return rendered
    supplement = "\n\n규칙별 판단 근거\n" + "\n\n".join(additions)
    footer = re.search(r"\n\n(?:<i>)?(?:시세 기준|기준 |발송 )", rendered)
    index = footer.start() if footer else len(rendered)
    return rendered[:index] + supplement + rendered[index:]
