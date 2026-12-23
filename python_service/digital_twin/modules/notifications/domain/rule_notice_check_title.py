"""Write a check the reader can make from the same frozen rule notice."""

from digital_twin.modules.reasoning.contracts import condition_execution_proven, rule_notice_execution_proven

from .composed_rule_presentation import FLOW_PARTIES, _context, _usable_clock, number_boundary, number_comparison, number_name, removal_measurements
from .observation_market_snapshot import numeric, snapshot_facts
from .relation_change_presentation import FIELDS, OPERATORS
from .relation_notice_focus import SCOPE, notice_rule_ids
from .relation_observation_proof import source_time
from .rule_context_event import verified_context_comparisons


_DETAIL_CHECK = "달라진 조건과 기준을 확인하세요"
_DATA_CHECK = "판단에 필요한 자료가 갱신됐는지 확인하세요"


def _check_sentence(text):
    text = text.strip().rstrip(".")
    if text.startswith("직전 알림 기준: "):
        return ""
    for prefix in ("다음 시세에서도 ", "다음 시세에서 ", "새 시세에서 ", "새 자료에서 "):
        text = text.removeprefix(prefix)
    for ending in (" 확인합니다", " 확인해야 합니다", " 살펴봅니다", " 계속 지켜봅니다", " 봅니다"):
        if text.endswith(ending):
            text = text.removesuffix(ending) + " 확인하세요"
            break
    if text.endswith(("는지", "인지")):
        text += " 확인하세요"
    if text.endswith("여부"):
        text += "를 확인하세요"
    if (len(text) <= 64 and text.endswith("확인하세요") and "상세 근거" not in text
            and not any(generic in text for generic in ("조건을 다시", "판단에 쓰인 조건", "같은 시장 조건", "기준을 다시"))):
        return text
    return ""


def _threshold_title(field, target, operator, currency):
    name = number_name(field)
    particle = "이" if (ord(name[-1]) - ord("가")) % 28 else "가"
    return name + particle + " " + number_boundary(field, target, operator, currency) + "인지 확인하세요"


def _confirmed_condition_title(current, events):
    changed = {rid for event in events if event.get("changeKind") in {"observed", "reactivated", "support-added", "counter-added"}
               for rid in notice_rule_ids(event)}
    facts = snapshot_facts(current)
    currency = facts.get("currency") or ("USD" if current.get("market") == "US" else "KRW")
    for rule in current.get("rules") or []:
        if (rule.get("id") not in changed or not rule_notice_execution_proven(rule)
                or rule.get("referenceOnly") or rule.get("evidenceUsableForJudgement") is False):
            continue
        for condition in rule.get("conditions") or []:
            field, operator = condition.get("field"), condition.get("operator")
            target = numeric((condition.get("resolvedThreshold") or {}).get("value"))
            if (field in FIELDS and operator in OPERATORS and target is not None
                    and numeric(condition.get("observedValue")) is not None and condition_execution_proven(condition)
                    and condition.get("judgementEvidenceUsable") is not False
                    and condition.get("freshnessStatus") not in {"stale", "expired", "missing", "unknown"}):
                return _threshold_title(field, target, operator, currency)
    return ""


def _verified_rule_group(triggering, events, current):
    if len(triggering) != 1:
        return None
    group = triggering[0]
    if not group.get("values") or not group.get("title"):
        return None
    rid = group["ruleId"]
    if not any(rule.get("id") == rid and rule.get("matched") is True
               and rule.get("evidenceUsableForJudgement") is True and not rule.get("referenceOnly")
               and rule_notice_execution_proven(rule) for rule in current.get("rules") or []):
        return None
    if not all(any(row.get("ruleId") == rid and row.get("comparison") == "verified"
                   for row in event.get("ruleComparisons") or []) for event in events):
        return None
    return group


def _confirmed_group_title(triggering, events, current):
    # A multi-rule reactivation is an observed event, too. Only summarize it
    # when every triggering rule and comparison belongs to that event.
    if len(triggering) > 1 and all(event.get("changeKind") == "reactivated" for event in events):
        ids = {group["ruleId"] for group in triggering}
        if (len(ids) == len(triggering)
                and ids == {rid for event in events for rid in notice_rule_ids(event)}
                and all(group.get("state") == "조건 충족"
                        and _verified_rule_group([group], [event for event in events
                                                           if group["ruleId"] in notice_rule_ids(event)], current)
                        for group in triggering)):
            return f"투자 근거 {len(ids)}개 재확인"
    group = _verified_rule_group(triggering, events, current)
    if not group:
        return ""
    kinds = {event.get("changeKind") for event in events}
    if kinds == {"reactivated"} and group.get("state") == "조건 충족":
        return group["title"] + " · 조건 재확인"
    confirmed_labels = {
        ("counter-added", "반대 근거 추가"): "반대 근거 확인",
        ("support-added", "지지 근거 추가"): "새 지지 근거 확인",
        ("observed", "처음 확인"): "새 조건 확인",
    }
    if len(kinds) == 1 and (label := confirmed_labels.get((next(iter(kinds)), group.get("state")))):
        value = group["values"][0]
        return label + " · " + value if len(value) <= 50 else label
    return ""


def rule_notice_check_title(summary, packet):
    events = packet.get("customerEvents") or []
    if not events:
        return ""
    current = packet.get("current") or {}
    if (current.get("proofIdentityVerified") is not True or not all(current.get(k) for k in SCOPE)
            or any(k in e and e[k] != current[k] for e in events for k in SCOPE)):
        return _DATA_CHECK
    contract = summary.get("evidenceContract") or {}
    if contract.get("status") == "partial":
        return _DATA_CHECK
    if summary.get("observedChangeTitle"):
        return summary["observedChangeTitle"]
    if all(e.get("contextState") for e in events):
        rules = {r.get("id"): r for r in current.get("rules") or []}
        comparisons = [row for e in events for rid in e.get("sourceRuleIds") or []
                       for row in verified_context_comparisons(current, e, rules.get(rid) or {})]
        if len(comparisons) == 1:
            row = comparisons[0]
            return row["horizon"] + " 변동 " + row["actual"] + " · 관찰 기준 충족"
    triggering = [group for group in summary.get("ruleChecks") or [] if group["trigger"]]
    if len(triggering) == 1 and triggering[0].get("observedTitle"):
        return triggering[0]["observedTitle"]
    decision_change = summary.get("decisionChange") or {}
    # A changed candidate or final decision takes priority over a generic
    # confirmation headline; the evidence details remain in the body.
    if (decision_change.get("materialChange") and decision_change.get("title")
            and all(e.get("changeKind") in {"support-added", "observed"} for e in events)):
        return decision_change["title"]
    if title := _confirmed_group_title(triggering, events, current):
        return title
    # When no proven observation already supplies a headline, describe the
    # actual decision transition before falling back to a future check.
    if decision_change.get("materialChange") and decision_change.get("title"):
        return decision_change["title"]
    # An exact threshold crossing is a measured result even when a separate
    # rule was removed in the same notice. Keep that removal in the body.
    crossings = [g["observedTitle"] for g in triggering if g.get("showsCrossing") and g.get("observedTitle")
                 and _verified_rule_group([g], [e for e in events if g["ruleId"] in notice_rule_ids(e)], current)]
    if len(crossings) == 1:
        return crossings[0]
    if all(e.get("changeKind") in {"support-removed", "counter-removed", "invalidated"} for e in events):
        failed = [r for r in removal_measurements(current, packet.get("previous") or {}, events) if r["failed"]]
        if len(failed) == 1:
            row = failed[0]
            currency = snapshot_facts(current).get("currency") or ("USD" if current.get("market") == "US" else "KRW")
            actual = number_comparison(row["field"], row["value"], currency)
            context = _context(row["measurement"])
            investor = (current.get("marketSignalCoverage") or {}).get("investor") or {}
            at = source_time(investor.get("sourceAsOf"))
            if (row["field"] in FLOW_PARTIES and investor.get("isEstimate") is True and at
                    and _usable_clock(row["measurement"]) == at):
                actual += " (장중 추정)"
            return (context + " · " if context else "") + actual + " · 기존 기준 미충족"
        if failed:
            return "기존 비교 조건 일부 미충족 확인"
    if len(triggering) == 1:
        group = triggering[0]
        kind = {"지지 근거 제외": "support-removed", "반대 근거 제외": "counter-removed"}.get(group.get("state"))
        if (kind and group.get("title") and not group.get("values")
                and all(e.get("changeKind") == kind and any(r.get("ruleId") == group["ruleId"]
                        and r.get("comparison") == "verified" for r in e.get("ruleComparisons") or []) for e in events)):
            return group["title"] + " 근거가 이번 판단에서 빠짐"
    for row in contract.get("measurements") or []:
        if row["role"] == "cause":
            return _threshold_title(row["field"], row["threshold"], row["operator"], contract["currency"])
    # With a known trigger, a continuing rule's follow-up is not the headline.
    if triggering:
        return (next((title for group in triggering for row in group["checks"] if (title := _check_sentence(row))), "")
                or _confirmed_condition_title(current, events)
                or (summary.get("decisionChange") or {}).get("title") or _DETAIL_CHECK)
    rows = [item for key, _, checks in summary["sections"] if key == "next-check-contract" for item in checks]
    return (next((title for row in rows if (title := _check_sentence(row))), "")
            or _confirmed_condition_title(current, events) or _DETAIL_CHECK)


def rule_notice_headline(check_title, subject):
    return "🔗 " + (subject + " · " if subject else "") + check_title
