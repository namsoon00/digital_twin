"""Recheck the frozen evidence used by a rule notice, without changing its judgment."""

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven, condition_execution_proven

from datetime import datetime, timezone
import math

from digital_twin.modules.market_data.contracts import known_stock, max_age_minutes_for_message_type, verified_relative_returns, PAIRED_RETURN_BASIS
from digital_twin.modules.model_registry.contracts import verified_measurement_packet
from .relation_notice_focus import notice_rule_ids


VERSION = "rule-notice-dispatch-validity-v5"


def relative_removal_rows(event):
    for comparison in event.get("ruleComparisons") or []:
        if comparison.get("comparison") == "verified":
            for row in comparison.get("relativeRemovalWitnesses") or []:
                yield comparison.get("ruleId"), row


def _removal_deadlines(events, symbol):
    for event in events:
        for comparison in event.get("ruleComparisons") or []:
            current, rid = comparison.get("current") or {}, comparison.get("ruleId")
            if (comparison.get("comparison") != "verified" or current.get("status") != "not-supported"
                    or current.get("unknownConditionIds")):
                continue
            packet = verified_measurement_packet(current.get("unmatchedMeasurements"),
                rule_id=rid, symbol=symbol, release_id=current.get("releaseId"),
                feature_snapshot_id=current.get("sourceFeatureSnapshotId"), cutoff=current.get("observedAt"))
            for row in packet.get("measurements") or []:
                deadline = (row.get("provenance") or {}).get("assessmentValidUntil")
                if deadline:
                    yield rid, deadline


def rule_event_proof(event, current):
    """Check native proof closure without inventing a missing rule or clock."""
    if event.get("outcome"):
        return {"allowed": True, "checks": [], "reasonCode": "", "reason": ""}
    if event.get("marketOpinion"):
        from .rule_opinion_event import snapshot_opinion
        if snapshot_opinion(current) != event["marketOpinion"]:
            failed = {"status": "missing-proof", "reasonCode": "rule_dispatch_proof_missing"}
            return {"allowed": False, "checks": [failed], "reasonCode": failed["reasonCode"], "reason": failure_description(failed)}
    if event.get("purpose") == "entry-wait":
        witness = event.get("entryWaitState") or {}
        evaluation = current.get("entryWaitEvaluation") or {}
        allowed = bool(current.get("proofIdentityVerified") and evaluation
            and witness.get("level") in (evaluation.get("bands") or {})
            and {k: v for k, v in witness.items() if k != "level"} == evaluation
            and event.get("changeKind") == "entry-wait-" + str(evaluation.get("state") or "")
            and event.get("sourceRuleIds") == [evaluation.get("ruleId")])
        code = "" if allowed else "rule_dispatch_proof_missing"
        failed = [] if allowed else [{"status": "missing-proof", "reasonCode": code}]
        return {"allowed": allowed, "checks": failed, "reasonCode": code,
                "reason": failure_description(failed[0]) if failed else ""}
    rules = {r["id"]: r for r in current.get("rules", [])}
    ids = event.get("sourceRuleIds") or []
    failed = []
    if not ids:
        failed.append({"status": "missing-proof", "reasonCode": "rule_dispatch_proof_missing"})
    for rid in ids:
        rule = rules.get(rid) or {}
        conditions = rule.get("conditions") or []
        if not rule_notice_execution_proven(rule) or not conditions:
            failed.append({"ruleId": rid, "status": "missing-proof", "reasonCode": "rule_dispatch_proof_missing"})
            continue
        by_id = {c.get("conditionId"): c for c in conditions}
        for group in conditions:
            if group.get("kind") != "any-condition-group":
                continue
            members = set(group.get("matchedConditionIds") or [])
            minimum = group.get("minimumCount")
            if (not condition_execution_proven(group) or group.get("detailDeferred") is not False
                    or type(minimum) is not int or minimum < 1 or len(members) < minimum
                    or any(not condition_execution_proven(by_id.get(cid, {}))
                           or by_id[cid].get("role") not in {"any", "optional"} for cid in members)):
                failed.append({"ruleId": rid, "conditionId": group.get("conditionId"),
                    "status": "missing-group-proof", "reasonCode": "rule_dispatch_group_proof_missing"})
    comparisons = event.get('ruleComparisons') or []
    verified_relative = {rid for rid, row in relative_removal_rows(event)
                         if timestamp(row.get("sourceAsOf")) and timestamp(row.get("proxySourceAsOf"))}
    verified_models = {c.get("ruleId") for c in comparisons if c.get("comparison") == "verified"
        and c.get("current") and (c.get("ruleId") in verified_relative
            or not str((c.get("previous") or {}).get("signalType") or c["current"].get("signalType") or ""
                       ).startswith("cross-asset-residual-"))}
    removed_models = {
        evidence["ruleId"] for change in event.get("evidenceChanges") or []
        if change.get("kind") in {"support-removed", "counter-removed"}
        for row in change.get("evidence") or []
        for evidence in [row.get("evidence") or {}]
        if evidence.get("relationType") == "HAS_MODEL_SIGNAL" and evidence.get("ruleId")
    }
    for rid in sorted(removed_models - verified_models):
        failed.append({"ruleId": rid, "status": "missing-removal-proof",
                       "reasonCode": "rule_dispatch_model_removal_unverified"})
    # An empty-baseline migration/identity change cannot prove that an
    # actively matching premise was invalidated. Preserve it as an audit
    # conflict, without suppressing independent, well-grounded events.
    if (event.get('changeKind') == 'invalidated' and not event.get('evidenceChanges') and comparisons
            and all(c.get('ruleId') in ids and (c.get('current') or {}).get('contractMatched') is True
                    and not c.get('previous') for c in comparisons)):
        failed.append({'status': 'transition-proof-conflict', 'reasonCode': 'rule_dispatch_transition_conflict'})
    return {"allowed": not failed, "checks": failed, "reasonCode": failed[0]["reasonCode"] if failed else "",
            "reason": failure_description(failed[0]) if failed else ""}


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except ValueError:
        return None


def failure_description(check):
    """Explain the recorded failure without treating every rejection as age."""
    code = check.get("reasonCode")
    if code == "rule_dispatch_return_window_mismatch":
        return "종목과 비교 자산의 수익률 기준 기간이 달라 상대성과를 재확인해야 합니다."
    if code == "rule_dispatch_transition_conflict":
        return "현재도 성립한 규칙 근거와 해제 기록이 서로 달라 변화 내용을 확인해야 합니다."
    if code == "rule_dispatch_model_removal_unverified":
        return "이전에 사용한 규칙의 조건이 미충족인지 새 자료로 확인하지 못해 상세 이력에 남깁니다."
    if code in {"rule_dispatch_proof_missing", "rule_dispatch_group_proof_missing"}:
        return "규칙이 성립한 개별 조건의 원본 근거를 확인할 수 없습니다."
    subject = str(check.get("source") or "규칙 근거") + " 자료"
    kind = check.get("failureKind")
    if kind == "missing-source-clock":
        return subject + "의 원천 기준 시각을 확인할 수 없습니다."
    if kind == "future-source-clock":
        return subject + "의 원천 기준 시각이 발송 확인 시각보다 뒤여서 사용할 수 없습니다."
    if kind == "invalid-validity-contract":
        return subject + "의 허용 경과 시간 또는 유효 종료 시각이 올바르게 기록되지 않았습니다."
    if kind == "source-age-exceeded":
        return (subject + "의 원천 확인 후 " + str(check["ageMinutes"]) + "분이 지나 "
                + str(check["maxAgeMinutes"]) + "분의 허용 시간을 초과했습니다.")
    if kind == "validity-ended":
        return subject + "의 유효 종료 시각이 지났습니다."
    if kind == "quality-rejected":
        return subject + "가 분석에 사용할 수 없는 상태로 기록됐습니다." + (
            " 사유: " + str(check["freshnessGateReason"]) if check.get("freshnessGateReason") else
            " 원천 품질 판정 사유를 확인해야 합니다.")
    return subject + "의 신선도 상태가 사용 가능한 것으로 확인되지 않았습니다."


def _unverified_crypto_comparison(context):
    proxy = str(context.get("proxySymbol") or "").upper()
    if context.get("comparisonBasis") == PAIRED_RETURN_BASIS:
        values = verified_relative_returns(context)
        return not values or any(context.get(key) != value for key, value in
                                 zip(("stockChangeRate", "proxyChangeRate", "relativeReturnPct"), values))
    return bool(proxy and (
        context.get("proxyReturnBasis") == "rolling-24h"
        or str(known_stock(proxy).get("assetType") or "").upper() == "CRYPTO"
        or proxy in {"BTC", "ETH"}
    ))


def _incompatible_relative_conditions(condition):
    """Retire queued legacy relative witnesses using incompatible return windows."""
    return any(
        row.get("targetKind") == "relative-performance-observation"
        and _unverified_crypto_comparison(row.get("context") or {})
        for row in (condition.get("sourceMeasurements") or {}).get("measurements") or []
    ) or _unverified_crypto_comparison(condition.get("matchedTargetProperties") or {})


def rule_dispatch_validity(packet, settings=None, now=None):
    """Outcome/source-status replies retain their historical observation clock.

    Only the exact rules behind a new evidence/policy notice are required.
    An unrelated stale quote cannot expire a filing or a static policy fact.
    Fetching the same quote again never renews a price premise.
    """
    current = packet.get("current") or {}
    clock = now or datetime.now(timezone.utc)
    clock = clock.replace(tzinfo=timezone.utc) if clock.tzinfo is None else clock.astimezone(timezone.utc)
    events = [e for e in packet.get("customerEvents", []) if e.get("eligible") and not e.get("outcome")]
    rule_ids = sorted({rid for event in events if event.get("purpose") != "entry-wait" for rid in event.get("sourceRuleIds", [])})
    rules = {r["id"]: r for r in current.get("rules", [])}
    checks = [check for event in events for check in rule_event_proof(event, current)["checks"]]
    for event in events:
        if event.get("marketOpinion"):
            until = timestamp(event["marketOpinion"].get("validUntil"))
            invalid = until is None or clock > until
            checks.append({"ruleId": "rulebox-market-opinion", "source": "종합 투자 의견 원천",
                "validUntil": event["marketOpinion"].get("validUntil"), "status": "expired" if invalid else "fresh",
                "reasonCode": "rule_evidence_expired_at_dispatch" if invalid else ""})
        if event.get("purpose") != "entry-wait":
            continue
        state = event.get("entryWaitState") or {}
        observed = timestamp(state.get("sourceAsOf"))
        maximum = state.get("maxAgeMinutes")
        age = (clock - observed).total_seconds() / 60 if observed else None
        invalid = (age is None or age < 0 or type(maximum) not in (int, float)
                   or not math.isfinite(maximum) or maximum <= 0)
        expired = not invalid and age > maximum
        checks.append({"ruleId": state.get("ruleId"), "source": "매수 대기 가격",
                       "observedAt": state.get("sourceAsOf"), "maxAgeMinutes": maximum,
                       "ageMinutes": round(age, 2) if age is not None else None,
                       "status": "unusable" if invalid else "expired" if expired else "fresh",
                       "failureKind": ("missing-source-clock" if age is None else "future-source-clock" if age < 0
                                       else "invalid-validity-contract" if invalid else "source-age-exceeded" if expired else ""),
                       "reasonCode": "rule_evidence_unavailable_at_dispatch" if invalid else
                                     "rule_evidence_expired_at_dispatch" if expired else ""})
    for rid, stamp in sorted(set(_removal_deadlines(events, current.get("symbol")))):
        deadline = timestamp(stamp)
        if deadline is None or clock > deadline:
            checks.append({"ruleId": rid, "source": "조건 해제에 사용한 원천", "validUntil": stamp,
                "status": "expired" if deadline else "unusable",
                "failureKind": "validity-ended" if deadline else "invalid-validity-contract",
                "reasonCode": "rule_evidence_expired_at_dispatch" if deadline else "rule_evidence_unavailable_at_dispatch"})
    for event in events:
        for rid, witness in relative_removal_rows(event):
            if _unverified_crypto_comparison(witness):
                checks.append({"ruleId": rid, "status": "unusable",
                               "reasonCode": "rule_dispatch_return_window_mismatch"})
    relative_sources = {(rid, source, row.get(field)) for event in events for rid, row in relative_removal_rows(event)
                        for source, field in (("종목 시세", "sourceAsOf"), (row.get("proxySymbol") or "비교 자산", "proxySourceAsOf"))}
    if relative_sources:
        maximum = max_age_minutes_for_message_type("investmentInsight", settings or {})
        for rid, source, stamp in sorted(relative_sources, key=lambda row: tuple(str(v) for v in row)):
            observed = timestamp(stamp)
            age = (clock - observed).total_seconds() / 60 if observed else None
            invalid = age is None or age < -1
            expired = not invalid and age > maximum
            checks.append({"ruleId": rid, "source": source, "observedAt": stamp, "maxAgeMinutes": maximum,
                           "ageMinutes": round(age, 2) if age is not None else None,
                           "status": "unusable" if invalid else "expired" if expired else "fresh",
                           "failureKind": "missing-source-clock" if age is None else "future-source-clock" if invalid else
                                          "source-age-exceeded" if expired else "",
                           "reasonCode": "rule_evidence_unavailable_at_dispatch" if invalid else
                                         "rule_evidence_expired_at_dispatch" if expired else ""})
    # A counter-evidence rule can differ from the owner of the hypothesis.
    # The changed rule's measurement must also survive dispatch verification.
    comparison_ids = set(rule_ids) | {rid for event in events for rid in notice_rule_ids(event)}
    for rid in sorted(comparison_ids):
        rule = rules.get(rid) or {}
        if rule.get("matched") is not True:
            continue
        for condition in rule.get("conditions") or []:
            if _incompatible_relative_conditions(condition):
                checks.append({"ruleId": rid, "conditionId": condition.get("conditionId"), "status": "unusable",
                               "reasonCode": "rule_dispatch_return_window_mismatch"})
                continue
            # Check both end quotes, including a changed counter whose owner is a different rule.
            contexts = [row.get("context") or {} for row in
                        (condition.get("sourceMeasurements") or {}).get("measurements") or []]
            pair_clocks = {(context.get(key), source) for context in contexts if context.get("comparisonBasis") == PAIRED_RETURN_BASIS
                           for key, source in (("stockEndAt", "종목 시세"), ("proxyEndAt", context.get("proxySymbol") or "비교 자산"))}
            maximum = max_age_minutes_for_message_type("investmentInsight", settings or {})
            for stamp, source in sorted(pair_clocks, key=lambda item: str(item)):
                observed = timestamp(stamp)
                age = (clock - observed).total_seconds() / 60 if observed else None
                invalid = age is None or age < -1
                expired = not invalid and age > maximum
                if invalid or expired:
                    checks.append({"ruleId": rid, "conditionId": condition.get("conditionId"), "source": source,
                                   "observedAt": stamp, "maxAgeMinutes": maximum, "ageMinutes": age,
                                   "status": "unusable" if invalid else "expired",
                                   "failureKind": "missing-source-clock" if age is None else "future-source-clock" if invalid else "source-age-exceeded",
                                   "reasonCode": "rule_evidence_unavailable_at_dispatch" if invalid else "rule_evidence_expired_at_dispatch"})
    for rid in rule_ids:
        rule = rules.get(rid) or {}
        conditions = rule.get("conditions") or []
        if not rule_notice_execution_proven(rule) or not conditions:
            continue
        for condition in conditions:
            if condition.get("kind") == "any-condition-group":
                continue  # Its measured members, not the structural marker, own validity.
            row = {"ruleId": rid, "conditionId": condition.get("conditionId"), "field": condition.get("field"),
                   "observedAt": condition.get("observedAt"), "source": condition.get("source"),
                   "freshnessStatus": condition.get("freshnessStatus"),
                   "judgementEvidenceUsable": condition.get("judgementEvidenceUsable"),
                   "freshnessGateReason": condition.get("freshnessGateReason")}
            static = condition.get("freshnessRequired") is False or condition.get("freshnessStatus") == "not-applicable"
            if static and condition.get("judgementEvidenceUsable") is not False:
                checks.append({**row, "status": "not-applicable"})
                continue
            observed = timestamp(condition.get("observedAt"))
            try:
                raw_maximum = condition.get("maxAgeMinutes")
                maximum = float(max_age_minutes_for_message_type("investmentInsight", settings or {})
                                if raw_maximum in (None, "") else raw_maximum)
            except (ValueError, TypeError):
                maximum = 0
            age = (clock - observed).total_seconds() / 60 if observed else None
            until = timestamp(condition.get("validUntil"))
            invalid = (condition.get("judgementEvidenceUsable") is False
                       or condition.get("freshnessStatus") not in {"fresh", "live", "current", "available"}
                       or age is None or age < -1 or not math.isfinite(maximum) or maximum <= 0
                       or bool(condition.get("validUntil") and until is None))
            expired = not invalid and (age > maximum or (until is not None and clock > until))
            failure_kind = (
                "quality-rejected" if static and condition.get("judgementEvidenceUsable") is False else
                "missing-source-clock" if age is None else
                "future-source-clock" if age < -1 else
                "invalid-validity-contract" if not math.isfinite(maximum) or maximum <= 0
                    or bool(condition.get("validUntil") and until is None) else
                "source-age-exceeded" if age > maximum else
                "validity-ended" if until is not None and clock > until else
                "quality-rejected" if condition.get("judgementEvidenceUsable") is False else
                "freshness-unconfirmed" if invalid else ""
            )
            checks.append({**row, "status": "unusable" if invalid else "expired" if expired else "fresh",
                           "ageMinutes": round(age, 2) if age is not None else None, "maxAgeMinutes": maximum,
                           "failureKind": failure_kind,
                           "reasonCode": "rule_evidence_unavailable_at_dispatch" if invalid else
                                         "rule_evidence_expired_at_dispatch" if expired else ""})
    failed = [c for c in checks if c["status"] not in {"fresh", "not-applicable"}]
    for check in failed:
        check["reason"] = failure_description(check)
    return {"version": VERSION, "applies": bool(events), "allowed": not failed,
            "checkedAt": clock.isoformat().replace("+00:00", "Z"),
            "reasonCode": failed[0]["reasonCode"] if failed else "",
            "reason": (failed[0]["reason"]
                       if failed else "알림에 사용한 규칙 근거의 원천 시각과 유효기간을 확인했습니다."),
            "checks": checks}
