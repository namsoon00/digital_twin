"""Receipt-backed follow-ups; delivery policy, never investment inference."""

from copy import deepcopy
from datetime import datetime
import math

from digital_twin.modules.reasoning.contracts import condition_execution_proven, rule_notice_execution_proven


VERSION = "relation-follow-up-v1"
ACTIVE_STATES = {"observed", "maintained", "strengthened", "weakened"}
SOURCE_LABELS = {"quote": "시세", "flow": "체결·수급", "financial": "재무", "financials": "재무",
                 "news": "뉴스", "disclosure": "공시", "macro": "경제 지표"}


def mapping(value):
    return value if isinstance(value, dict) else {}


def source_age(source_at, checked_at):
    try:
        source = datetime.fromisoformat(str(source_at).replace("Z", "+00:00"))
        checked = datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
        if source.tzinfo and checked.tzinfo and checked >= source:
            return (checked - source).total_seconds() / 60
    except (ValueError, TypeError):
        pass
    return None


def source_issues(relation, transition):
    """Retain only the affected hypothesis's authored source requirements."""
    snapshot = mapping(mapping(transition.get("record")).get("snapshot"))
    refresh = mapping(snapshot.get("judgementRefresh"))
    checks = [row for row in refresh.get("rules", []) if isinstance(row, dict)]
    domains = set(mapping(snapshot.get("policy")).get("requiredFreshnessDomains") or [])
    domains.update(row.get("domain") for row in checks)
    rule_ids = set(snapshot.get("sourceRuleIds") or transition.get("sourceRuleIds") or [])
    for identity in rule_ids:
        signal = str(mapping(mapping(relation.get("modelEvidenceObservations")).get(identity)).get("signalType") or "")
        if signal.startswith("price-"):
            domains.add("quote")
        elif signal.startswith("flow-"):
            domains.add("flow")
    restored = mapping(transition.get("dataAvailabilityChange")).get("kind") == "data-restored"
    availability = mapping(snapshot.get("dataAvailability"))
    if availability.get("version") == "hypothesis-data-readiness-v1" and not restored:
        # New packets preserve the actual failing input. A fresh quote beside
        # missing model proof is not a quote interruption, nor a flow outage.
        return [source_issue_clock({**deepcopy(row), "label": SOURCE_LABELS[row["domain"]],
                 "source": str(row.get("source") or "").split(" /api/")[0]}, transition, restored=False)
                for row in availability.get("issues") or []
                if isinstance(row, dict) and row.get("sourceProblem") is True
                and row.get("domain") in SOURCE_LABELS
                and (not rule_ids or row.get("ruleId") in rule_ids)]
    result = []
    for domain in sorted(value for value in domains if value in SOURCE_LABELS):
        profile = mapping(mapping(relation.get("observationProfiles")).get(domain))
        check = next((row for row in checks if row.get("domain") == domain), {})
        # A failed model input can coexist with a perfectly current quote.
        # The generic refresh status alone cannot prove a feed interruption.
        unavailable = (profile.get("judgementEvidenceUsable") is False
                       or profile.get("freshnessStatus") in {"stale", "expired", "unavailable"})
        if (not profile and not check) or (not restored and not unavailable):
            continue
        if restored and (unavailable or profile.get("judgementEvidenceUsable") is not True):
            continue
        source_at = profile.get("sourceAsOf") or check.get("sourceAsOf") or ""
        result.append(source_issue_clock({"domain": domain, "label": SOURCE_LABELS[domain],
                       "ruleId": check.get("ruleId") or (next(iter(rule_ids)) if len(rule_ids) == 1 else ""),
                       "sourceAsOf": source_at,
                       "source": str(profile.get("observationSource") or "").split(" /api/")[0],
                       "freshnessStatus": profile.get("freshnessStatus") or "unavailable",
                       "checkedAt": profile.get("checkedAt") or profile.get("marketSessionLocalTime"),
                       "maxAgeMinutes": profile.get("maxAgeMinutes"),
                       "marketSessionStatus": profile.get("marketSessionStatus") or check.get("marketSessionStatus") or "unknown"}, transition, restored=restored))
    return result


def source_issue_clock(issue, transition, *, restored=False):
    """Separate late processing from a source already stale at the frozen cutoff.

    Never renew the original evidence or turn this transport check into a new
    market judgment. Legacy packets without an evaluation clock stay auditable.
    """
    row = deepcopy(issue)
    cutoff = transition.get("occurredAt")
    age_at_cutoff = source_age(row.get("sourceAsOf"), cutoff)
    checked = row.get("checkedAt") or cutoff
    age = source_age(row.get("sourceAsOf"), checked)
    row.update(checkedAt=checked, ageMinutes=age, sourceAgeAtEventMinutes=age_at_cutoff)
    stale = row.get("reasonCode") == "source-stale" or row.get("freshnessStatus") in {"stale", "expired"}
    try:
        maximum = float(row.get("maxAgeMinutes"))
    except (TypeError, ValueError):
        maximum = 0
    if not restored and stale:
        if age_at_cutoff is not None and math.isfinite(maximum) and 0 < maximum and age_at_cutoff <= maximum:
            row["notificationSourceState"] = "processing-expiry"
        elif age is None or age_at_cutoff is None or not math.isfinite(maximum) or maximum <= 0 or age <= maximum:
            row["notificationSourceState"] = "clock-unverified"
    return row


def delivered_continuity(previous):
    """Only a successful receipt can seed a hypothesis conversation."""
    if not previous.get("deliveredAt") or not previous.get("receiptJobId"):
        return {}
    if previous.get("followUpVersion") == VERSION:
        return deepcopy(mapping(previous.get("hypothesisContinuity")))
    # Upgrade retained pre-policy receipts conservatively. An old data-status
    # notice is not proof that its hypothesis was ever explained to the user.
    result = {}
    for row in previous.get("transitions") or []:
        if (not row.get("lifecycleKey") or row.get("changeCategory") == "data-availability"
                or row.get("currentState") not in {"observed", "strengthened", "weakened"}):
            continue
        names = matching_hypotheses(previous.get("hypotheses") or [], row)
        result[row["lifecycleKey"]] = {
            "rootJobId": previous["receiptJobId"], "lastJobId": previous["receiptJobId"],
            "lastState": row.get("currentState"), "unavailabilityNotified": False,
            "hypotheses": compact_names(names),
        }
    return result


def compact_names(hypotheses):
    return [{key: deepcopy(h.get(key)) for key in ("id", "label", "claim", "ruleIds", "expectedOutcome", "claimContract")}
            for h in hypotheses[:3]]


def matching_hypotheses(hypotheses, transition):
    exact = [h for h in hypotheses if h.get("id") in (transition.get("hypothesisIds") or [])]
    return exact or [h for h in hypotheses if set(h.get("ruleIds") or []) & set(transition.get("sourceRuleIds") or [])]


def delivered_source_dependencies(packet, transition):
    """Bind the delivered hypothesis evidence to its actual usable rule inputs."""
    current = packet["current"]
    if current.get("proofIdentityVerified") is not True or transition.get("currentState") not in ACTIVE_STATES:
        return []
    used_rules = set()
    for event in packet.get("customerEvents") or []:
        rule_id = mapping(event.get("intent")).get("ruleId")
        if (event.get("eligible") is True and event.get("active") is True and event.get("purpose") == "hypothesis-evidence"
                and event.get("transitionId") == transition.get("transitionId")
                and event.get("lifecycleKey") == transition.get("lifecycleKey")
                and rule_id in (event.get("sourceRuleIds") or [])):
            used_rules.add(rule_id)
    dependencies = []
    for rule in current.get("rules") or []:
        rule_id = rule.get("id")
        if (rule_id not in used_rules or rule.get("matched") is not True or rule.get("evidenceUsableForJudgement") is not True
                or rule.get("referenceOnly") or not rule_notice_execution_proven(rule)):
            continue
        domains = set(rule.get("requiredFreshnessDomains") or [])
        for condition in rule.get("conditions") or []:
            domain = condition.get("observationDomain")
            if (domain in SOURCE_LABELS and condition.get("matched") is not False
                    and condition.get("judgementEvidenceUsable") is not False and condition_execution_proven(condition)):
                domains.add(domain)
                if condition.get("conditionId"):
                    dependencies.append({"ruleId": rule_id, "domain": domain, "conditionId": condition["conditionId"]})
        dependencies.extend({"ruleId": rule_id, "domain": domain} for domain in sorted(domains & SOURCE_LABELS.keys()))
    return dependencies


def used_source_issue(issue, anchor, row):
    return (issue.get("marketSessionStatus") not in {"closed", "closed_exception"}
            and issue.get("ruleId") in (row.get("sourceRuleIds") or [])
            and any(dependency.get("ruleId") == issue.get("ruleId") and dependency.get("domain") == issue.get("domain")
                    and (not issue.get("conditionId") or dependency.get("conditionId") == issue["conditionId"])
                    for dependency in anchor.get("usedSourceDependencies") or []))


def follow_up_policy(transitions, previous, *, require_receipt):
    history = delivered_continuity(previous)
    admitted, excluded = [], []
    for raw in transitions:
        row = deepcopy(raw)
        anchor = history.get(row.get("lifecycleKey")) or {}
        data = row.get("changeCategory") == "data-availability"
        reason = ""
        reason_code = ""
        # A timer expiring without a changed premise is not a customer event.
        if row.get("currentState") == "expired" and str(row.get("reason") or "").startswith("RuleBox 유효기간 "):
            reason = "새 근거 변화 없이 확인 기간만 지나 웹 이력에 저장합니다."
        elif data:
            issues = row.get("dataIssues") or []
            uncertain = [issue for issue in issues if issue.get("notificationSourceState")]
            if issues and all(issue.get("marketSessionStatus") in {"closed", "closed_exception"} for issue in issues):
                reason = "휴장에 따른 자료 갱신 대기는 알리지 않습니다."
            elif uncertain:
                reason = "원본 자료 시점의 시세 중단을 입증하지 못했습니다. 처리 지연 또는 시간 기준 불일치는 운영 이력에 남기고 새 자료로 다시 확인합니다."
                excluded.append({"transitionId": row.get("transitionId"), "reason": reason,
                    "reasonCode": "source_status_recheck_required", "sourceRecheckRequired": True,
                    "dataIssues": deepcopy(uncertain)})
                issues = row["dataIssues"] = [issue for issue in issues if not issue.get("notificationSourceState")]
                if not issues:
                    continue
                reason = ""
            if not reason and not issues:
                detail = mapping(row.get("judgementReadiness")).get("reason")
                reason = ("판단 보류: " + detail + " 웹 이력에 저장합니다." if detail else
                          "어떤 원천 자료를 확인하지 못했는지 특정할 수 없어 웹 이력에 저장합니다.")
            elif not reason and require_receipt:
                if not anchor.get("rootJobId"):
                    reason = "이 가설을 실제 전달한 원본 알림이 없어 자료 안내를 보내지 않습니다."
                elif row.get("changeKind") == "data-restored" and not anchor.get("unavailabilityNotified"):
                    reason = "자료 중단을 실제 알린 적이 없어 복구 답글을 보내지 않습니다."
                elif row.get("changeKind") == "data-unavailable" and anchor.get("unavailabilityNotified"):
                    reason = "이미 안내한 자료 중단이 계속돼 답글을 반복하지 않습니다."
                elif row.get("changeKind") == "data-unavailable":
                    availability = mapping(row.get("dataAvailabilityChange"))
                    if any(state not in ACTIVE_STATES for state in (anchor.get("lastState"), row.get("previousState"), row.get("currentState"))):
                        reason = "활성 판단에 영향을 준 자료 중단이 아니어서 웹 이력에 저장합니다."
                        reason_code = "data_followup_inactive_judgement"
                    elif (availability.get("previousState"), availability.get("currentState")) != ("usable", "unavailable"):
                        reason = "직전 사용 가능 상태에서 새로 중단된 사실이 확인되지 않아 웹 이력에 저장합니다."
                        reason_code = "data_followup_no_new_interruption"
                    elif not source_age(anchor.get("sourceJudgedAt"), row.get("occurredAt")):
                        reason = "자료 중단이 마지막으로 전달된 판단 이후에 생겼는지 확인되지 않아 웹 이력에 저장합니다."
                        reason_code = "data_followup_interruption_order_unverified"
                    else:
                        matched = [issue for issue in issues if used_source_issue(issue, anchor, row)]
                        unused = [issue for issue in issues if issue not in matched]
                        if unused:
                            excluded.append({"transitionId": row.get("transitionId"),
                                "reason": "직전 알림의 판단 근거에 연결되지 않은 자료는 웹 이력에 저장합니다.",
                                "reasonCode": "data_followup_prior_use_unverified", "dataIssues": unused})
                        row["dataIssues"] = matched
                        if not matched:
                            continue
        if reason:
            excluded.append({"transitionId": row.get("transitionId"), "reason": reason,
                             **({"reasonCode": reason_code, "dataIssues": row["dataIssues"]} if reason_code else {})})
        else:
            if anchor.get("rootJobId"):
                row["parentJobId"] = anchor["rootJobId"]
            admitted.append(row)
    parents = {row.get("parentJobId") for row in admitted}
    # Do not attach several unrelated hypotheses to an arbitrary original.
    if len(parents) > 1 and any(row.get("changeCategory") == "data-availability" for row in admitted):
        for row in admitted[:]:
            if row.get("changeCategory") == "data-availability":
                admitted.remove(row)
                excluded.append({"transitionId": row.get("transitionId"), "reason": "서로 다른 원본의 자료 안내는 웹 이력에 저장합니다."})
    parents = {row.get("parentJobId") for row in admitted}
    parent = next(iter(parents)) if len(parents) == 1 and None not in parents else ""
    admitted.sort(key=lambda row: row.get("changeCategory") == "data-availability")
    return admitted, excluded, {"version": VERSION, "parentJobId": parent or "",
                                "mode": "reply" if parent else "new"}


def delivery_snapshot(packet, job_id, account_id):
    """Carry compact per-hypothesis receipts across unrelated subject notices."""
    current = deepcopy(packet["current"])
    previous = packet.get("previous") or {}
    same_scope = (current.get("symbol") == previous.get("symbol") and current.get("worldId")
                  and current.get("worldId") == previous.get("worldId") and previous.get("accountId") == account_id)
    history = delivered_continuity(previous) if same_scope else {}
    from .rule_notification_event import carry_intent_receipts
    carry_intent_receipts(current, previous if same_scope else {}, packet.get("customerEvents") or [], job_id)
    current["customerEvents"] = deepcopy(packet.get("customerEvents") or [])
    for row in packet.get("transitions") or []:
        identity = row.get("lifecycleKey")
        if not identity:
            continue
        prior = history.pop(identity, {})
        data = row.get("changeCategory") == "data-availability"
        if data and not prior.get("rootJobId"):
            continue  # A legacy partially delivered data notice is no hypothesis origin.
        entry = {**prior, "rootJobId": prior.get("rootJobId") or job_id, "lastJobId": job_id}
        if data:
            entry["unavailabilityNotified"] = row.get("changeKind") == "data-unavailable"
        else:
            entry.update(lastState=row.get("currentState"), unavailabilityNotified=prior.get("unavailabilityNotified", False))
            entry["usedSourceDependencies"] = delivered_source_dependencies(packet, row)
            entry["sourceJudgedAt"] = row.get("occurredAt") or ""
            names = matching_hypotheses(current.get("hypotheses") or [], row)
            if names:
                entry["hypotheses"] = compact_names(names)
        history[identity] = entry
    # Bound the small receipt independently from large graph payload retention.
    current.update(followUpVersion=VERSION, accountId=account_id,
                   hypothesisContinuity=dict(list(history.items())[-64:]),
                   transitions=deepcopy(packet.get("transitions") or []))
    return current
