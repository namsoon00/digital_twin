"""Preserve the cause of a policy notice through every presentation boundary.

This is a projection of frozen native decisions, never a policy evaluator.
Numbers, operators and release proof come from the same rule and condition.
"""

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven, condition_execution_proven

from copy import deepcopy

from .observation_market_snapshot import decimal, numeric, snapshot_facts
from .composed_rule_presentation import number_comparison
from .relation_change_presentation import FIELDS, OPERATORS, measurement


VERSION = "rule-notice-evidence-v1"
SCOPE = ("accountId", "symbol", "worldId", "sourceAboxSnapshotId", "inferenceGenerationId")


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, (list, tuple)) else []


def _value(field, value, currency):
    return decimal(value) + "%" if field in {"positionAccountWeight", "positionWeight"} else measurement(field, value, currency)


def _measurement(rule_id, condition, previous, role, currency):
    field = condition.get("field")
    actual = numeric(condition.get("observedValue"))
    target = numeric((condition.get("resolvedThreshold") or {}).get("value"))
    resolution = condition.get("resolutionMatchedByTypeDB") is True
    operator = condition.get("resolutionOperator") if resolution else condition.get("operator")
    if field not in FIELDS or actual is None or target is None or operator not in OPERATORS:
        return None
    old = [r for r in previous if r.get("field") == field and r.get("conditionId") == condition.get("conditionId")]
    prior = old[0] if len(old) == 1 else {}
    before = numeric(prior.get("observedValue"))
    old_target = numeric((prior.get("resolvedThreshold") or {}).get("value"))
    prefix = "해제 근거: " if resolution else "변경 근거: "
    text = prefix + number_comparison(field, actual, currency, target=target, operator=operator,
                                      prior=before, criterion="해제 기준" if resolution else "적용 기준", show_result=False)
    if old_target is not None and old_target != target:
        text += " · 기준 변경 " + _value(field, old_target, currency) + " → " + _value(field, target, currency)
    return {"role": role, "ruleId": rule_id, "conditionId": condition.get("conditionId"), "field": field,
            "observedValue": actual, "previousValue": before, "threshold": target, "previousThreshold": old_target,
            "operator": operator, "resolution": resolution, "observedAt": condition.get("observedAt"), "text": text}


def policy_notice_evidence(packet):
    """Bind selected policy events, their measurements and remaining actions."""
    events = [e for e in _rows(packet.get("customerEvents")) if e.get("policyState")]
    if not events:
        return {}
    current = packet.get("current") or {}
    brief = current.get("decisionBrief") or {}
    management = brief.get("managementDecision") or {}
    currency = snapshot_facts(current).get("currency") or ("USD" if current.get("market") == "US" else "KRW")
    issues, causes, remaining = [], [], []
    identity = {key: current.get(key) for key in SCOPE}
    if (brief.get("authority") != "typedb-materialized-decision-effects"
            or not all(identity.values()) or any(brief.get(k) != v for k, v in identity.items())):
        issues.append("policy-evidence-scope-mismatch")
    rules = {r.get("id"): r for r in _rows(current.get("rules"))}
    for event in events:
        if any(event.get(k) != v for k, v in identity.items()):
            issues.append("policy-event-scope-mismatch")
            continue
        if not event.get("sourceRuleIds"):
            issues.append("policy-source-rule-missing")
        released = event.get("policyState") == "released"
        for rid in event.get("sourceRuleIds") or []:
            rows = []
            rule = rules.get(rid) or {}
            if not rule_notice_execution_proven(rule):
                issues.append("policy-native-proof-missing")
                continue
            for condition in _rows(event.get("conditions")):
                if (condition.get("judgementEvidenceUsable") is False
                        or condition.get("freshnessStatus") in {"stale", "expired", "missing", "unknown"}):
                    continue
                if released:
                    if condition.get("resolutionMatchedByTypeDB") is not True:
                        continue
                elif not (condition.get("matchedByTypeDB") is True or condition.get("matched") is True):
                    continue
                row = _measurement(rid, condition, _rows(event.get("previousConditions")), "cause", currency)
                if row:
                    row.update(eventId=event.get("eventId"), policyState=event.get("policyState"))
                    if rule.get("label") and rule["label"] != rid:
                        row["text"] = rule["label"] + " · " + row["text"]
                    rows.append(row)
            responses = [r for r in _rows(management.get("resolutions" if released else "responses")) if r.get("ruleId") == rid]
            # A native resolution and its condition must describe the same fact.
            for response in responses:
                objective = response.get("objective") or {}
                matches = [r for r in rows if r["field"] == objective.get("field")]
                if not matches:
                    issues.append("policy-response-condition-missing")
                if matches and any(r["observedValue"] != numeric(response.get("observedValue"))
                                   or r["threshold"] != numeric(response.get("targetValue"))
                                   or (released and r["operator"] != objective.get("operator")) for r in matches):
                    issues.append("policy-response-condition-mismatch")
                    rows = []
            if not rows:
                issues.append("policy-cause-measurement-missing")
            causes.extend(rows)
    cause_ids = {rid for e in events for rid in e.get("sourceRuleIds") or []}
    for response in _rows(management.get("responses")):
        rid = response.get("ruleId")
        if rid in cause_ids:
            continue
        objective = response.get("objective") or {}
        field, operator = objective.get("field"), objective.get("operator")
        actual, target = numeric(response.get("observedValue")), numeric(response.get("targetValue"))
        if field not in FIELDS or actual is None or target is None or operator not in OPERATORS:
            issues.append("remaining-policy-measurement-missing")
            continue
        remaining.append({"role": "remaining", "ruleId": rid, "field": field,
            "observedValue": actual, "threshold": target, "operator": operator,
            "text": number_comparison(field, actual, currency, target=target, operator=operator,
                                      criterion="해제 기준", show_result=False)})
    measurements = causes + remaining
    if any("scope-mismatch" in issue for issue in issues):
        measurements = []
    elif issues:
        for row in measurements:
            row["text"] = row["text"].replace("해제 근거: ", "기록된 비교: ").replace("변경 근거: ", "기록된 비교: ")
    return {"version": VERSION, "sourceIdentity": identity, "status": "partial" if issues else "complete",
            "issues": sorted(set(issues)), "events": [{"eventId": e.get("eventId"), "policyState": e.get("policyState"),
                "sourceRuleIds": list(e.get("sourceRuleIds") or [])} for e in events],
            "measurements": measurements, "remainingRestrictions": deepcopy(brief.get("restrictions") or []),
            "blockedActions": list(brief.get("blockedActions") or []), "currency": currency}


def bind_policy_notice(summary, packet):
    """Direct cause rows cannot be replaced by unrelated market measurements."""
    evidence = policy_notice_evidence(packet)
    if not evidence:
        return summary
    result = deepcopy(summary)
    result["evidenceContract"] = evidence
    sections = {key: (title, list(rows)) for key, title, rows in result["sections"]}
    required = [r["text"] for r in evidence["measurements"] if r["role"] == "cause"]
    remaining = [r["text"] for r in evidence["measurements"] if r["role"] == "remaining"]
    # A simultaneous market event keeps its own proven measurements, clearly
    # separate from the policy cause. Unrelated reference groups stay in detail.
    other_events = [e for e in _rows(packet.get("customerEvents")) if not e.get("policyState")]
    if other_events:
        from .composed_rule_presentation import selected_measurements
        from .relation_notice_focus import measurement_roles
        from .rule_observation_digest import compact_market_values
        previous = ((packet.get("previous") or {}).get("decisionBrief") or {}).get("judgment") or {}
        selections = selected_measurements(summary.get("judgment") or {}, previous, other_events,
                                          evidence["currency"], cause_only=True)
        market_values, _ = compact_market_values(selections, evidence["currency"], snapshot_facts(packet.get("current") or {}),
                                                roles=measurement_roles(packet) if evidence["status"] == "complete" else None)
        required += ["함께 바뀐 근거: " + line for line in market_values]
    # Keep every cause and remaining restriction, even when several use the
    # same field. A reference measurement is never a substitute for a cause.
    sections["decision-impact"] = ("핵심 수치", required or ["판정에 쓴 값이나 기준을 확인할 수 없습니다."])
    if remaining:
        sections["remaining-policy"] = ("계속 적용되는 조건", remaining)
    if evidence["status"] != "complete":
        result["lead"] = "관리 제한이 달라졌는지 판단을 보류합니다."
        sections["notification-purpose"] = ("알림 이유", ["판정과 실제 수치를 함께 확인할 자료가 부족합니다."])
        sections["decision-basis"] = ("함께 보면", ["앞서 적용되던 제한을 기준으로 확인합니다."])
        sections["next-check-contract"] = ("다음 확인", ["새 자료의 수치와 설정한 기준을 다시 비교합니다."])
    else:
        released = any(e["policyState"] == "released" for e in evidence["events"])
        if any(r.get("previousThreshold") is not None and r["previousThreshold"] != r["threshold"]
               for r in evidence["measurements"] if r["role"] == "cause"):
            sections["notification-purpose"] = ("알림 이유", ["설정한 관리 기준이 바뀌어 새 기준으로 판단했습니다."])
        if released and "ADD" in evidence["blockedActions"]:
            sections["decision-basis"] = ("함께 보면", ["다른 조건에 따른 추가매수 제한은 계속 적용됩니다."])
    result["sections"] = [(key, title, rows) for key, (title, rows) in sections.items()]
    return result
