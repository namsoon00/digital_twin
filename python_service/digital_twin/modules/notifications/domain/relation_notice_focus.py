"""Separate selected rule transitions from unchanged supporting context."""

from copy import deepcopy

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven

from .observation_market_snapshot import numeric, snapshot_facts
from .relation_observation_language import hypothesis_words
from .rule_event_presentation import ACTION_LABELS


VERSION = "relation-notice-focus-v2"
CHANGES = {"support-added": "지지 근거 추가", "support-removed": "지지 근거 제외",
           "counter-added": "반대 근거 추가", "counter-removed": "반대 근거 제외",
           "mixed-evidence": "근거 구성 변경", "observed": "처음 확인", "reactivated": "조건 충족",
           "invalidated": "조건 미충족 확인", "expired": "근거 만료"}
SCOPE = ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId")
RULE_WORDS = {
    "가격 상승 중 외국인·기관 합산 순매도 추정 이후 가격 반응을 검증하는 가설":
        ("주가 상승 중 외국인·기관 순매도 추정",
         "주가는 오르는데 외국인·기관 합산 수급이 순매도로 추정되는지 봅니다."),
    "관심 종목 + 기준선 재시험 -> 진입 관찰 추론: 과도한 가격 이탈이 기준 경로로 수렴":
        ("평균 가격 근처에서 매수 대기", "주가가 평균 가격 가까이에 머무는지 보고, 회복이 이어지는지 확인합니다."),
    "관심 종목 + 기간 회복/매집 -> 진입 관찰 추론: 과도한 가격 이탈이 기준 경로로 수렴":
        ("저점 이후 주가 회복 확인", "최근 저점에서 주가가 얼마나 회복했고, 이후에도 오르는 흐름이 이어지는지 봅니다."),
}
RULE_NAMES = {
    "graph.price.reclaim.thesis_support.v1": "이동평균 위 주가 확인",
    "graph.watchlist.pullback.entry.v1": "이동평균 부근의 주가 회복 가능성",
    "graph.watchlist.temporal.recovery_entry.v1": "저점 이후 주가 회복",
    "graph.watchlist.trend_transition.support.v1": "주가 상승세",
    "graph.macro.rate.rise.confirmed_risk.v1": "금리 상승과 주가 하락",
    "graph.temporal.failed_recovery.risk.v1": "반등 뒤 주가 재하락 점검",
    "graph.market_proxy.relative_resilience.support.v1": "비교 자산 대비 주가 방어력",
    "graph.crypto.exposure.volatility_risk.v1": "가상자산 연동 위험",
}
RULE_METHODS = {
    "graph.watchlist.pullback.entry.v1": "이동평균 근처에서 주가 회복이 이어질 가능성을 살펴봅니다.",
    "graph.watchlist.temporal.recovery_entry.v1": "최근 저점에서 주가가 회복했고 상승 흐름이 이어졌는지 봅니다.",
    "graph.temporal.failed_recovery.risk.v1": "반등했던 주가가 고점에서 밀리고 최근 구간에서도 내렸는지 봅니다.",
}
REMOVED_SIGNALS = {
    "graph.flow.price_up_smart_money_outflow.divergence.v1.current-flow.v3":
        ("주가 상승 중 외국인·기관 순매도 추정 신호", "순매수 전환이나 수급 개선을 확인한 것은 아닙니다."),
    "graph.crypto.exposure.volatility_risk.v1":
        ("가상자산과의 연동 위험 신호", "가상자산 위험이 해소됐다는 뜻은 아닙니다."),
}


def reactivation_limit(events, current, *, crossing_shown=False):
    """A lifecycle transition is not proof that a particular market value crossed."""
    if crossing_shown or not events or current.get("proofIdentityVerified") is not True:
        return ""
    if not all(e.get("purpose") == "hypothesis-evidence" and e.get("changeKind") == "reactivated"
               and e.get("previousState") == "invalidated"
               and not any(e.get(k) for k in ("strategyPhases", "policyState", "contextState", "outcome"))
               and all(k not in e or e[k] == current.get(k) for k in SCOPE) for e in events):
        return ""
    return "이번 비교로는 어떤 수치가 기준을 다시 넘었는지 알 수 없습니다."


def evidence_removal_reason(events, current):
    kinds = {e.get("changeKind") for e in events}
    if (kinds not in ({"counter-removed"}, {"support-removed"}) or current.get("proofIdentityVerified") is not True
            or any(key in e and e[key] != current.get(key) for e in events for key in SCOPE)):
        return ""
    kind = next(iter(kinds))
    ids = {item["ruleId"] for event in events for change in event.get("evidenceChanges") or []
           if change.get("kind") == kind for row in change.get("evidence") or []
           if row.get("change") == "removed" and (item := row.get("evidence") or {}).get("ruleId")}
    signal, caveat = REMOVED_SIGNALS.get(next(iter(ids)) if len(ids) == 1 else "", ("", ""))
    if signal:
        return "이전에 확인한 ‘" + signal + "’가 이번 판단에서 빠졌습니다. " + caveat
    if kind == "counter-removed":
        return "이전 판단에서 주의하던 조건 일부가 이번 비교에서 빠졌습니다. 시장 상황이 좋아졌는지는 새 자료에서 확인해야 합니다."
    if len(ids) == 1:
        rid, = ids
        if rid in RULE_NAMES and all(_removed_rule_label(current, e, rid) for e in events):
            return "이전 판단에 참고한 ‘" + RULE_NAMES[rid] + "’ 근거가 이번 판단에서 빠졌습니다."
    return "이전 판단에 사용한 조건 일부가 이번 비교에서 빠졌습니다. 어떤 조건이 달라졌는지 아래에서 확인하세요."


def plain_change_state(state):
    labels = {"반대 근거 추가": "다시 살펴볼 조건 확인", "반대 근거 제외": "이번 판단에서 빠짐",
              "지지 근거 추가": "판단에 쓰인 조건 추가", "지지 근거 제외": "이번 판단에서 빠짐"}
    return " · ".join(dict.fromkeys(labels.get(value.strip(), value.strip()) for value in state.split("·")))


def rule_display_name(rule, fallback="연결된 조건"):
    claim = rule.get("claimContract") or {}
    label = rule.get("label")
    name = RULE_NAMES.get(rule.get("id")) or RULE_WORDS.get(claim.get("statement"), ("", ""))[0] or (
        label if label and label != rule.get("id") else fallback)
    return name.replace("가격 경로 추세 지속 신호", "가격 흐름 지속 신호") if isinstance(name, str) else name


def notice_rule_ids(event):
    """A lifecycle can contain unchanged rules; prefer the exact changed links."""
    changes = [(r.get("evidence") or {}).get("ruleId")
               for change in event.get("evidenceChanges") or [] for r in change.get("evidence") or []]
    exact = list(dict.fromkeys(rid for rid in changes if rid))
    if exact:
        return exact
    comparisons = [r.get("ruleId") for r in event.get("ruleComparisons") or [] if r.get("ruleId")]
    return list(dict.fromkeys(comparisons)) or list(event.get("sourceRuleIds") or [])


def _scoped_brief(current):
    brief = current.get("decisionBrief") or {}
    return brief if (current.get("proofIdentityVerified") is True
                    and brief.get("authority") == "typedb-materialized-decision-effects"
                    and all(current.get(key) and brief.get(key) == current[key] for key in SCOPE)) else {}


def _candidate_names(brief, rule_ids, hypothesis_id=""):
    return list(dict.fromkeys(ACTION_LABELS[row["action"]] for row in brief.get("candidates") or []
        if row.get("action") in ACTION_LABELS and row.get("decisionEffect") == "support" and row.get("ruleId") in rule_ids
        and (not hypothesis_id or any(h.get("id") == hypothesis_id for h in row.get("hypotheses") or []))))


def _role(event, rid, kinds, brief):
    purpose = event.get("purpose")
    if purpose in {"management-policy", "execution-constraint"}:
        return "계좌 관리 기준" if purpose == "management-policy" else "거래 가능 조건"
    if event.get("contextState") or purpose == "context-evidence":
        return "시장 상황 참고"
    if event.get("strategyPhases"):
        return "전략 단계 확인"
    if kinds == {"counter-added"}:
        hypothesis = event.get("hypothesis") or {}
        names = _candidate_names(brief, event.get("sourceRuleIds") or [], hypothesis.get("id")) if hypothesis.get("id") else []
        if len(names) == 1:
            return names[0] + "에 신중할 근거"
        topic, _ = hypothesis_words(hypothesis)
        return "‘" + topic + "’을 다시 살펴볼 근거" if topic != "관찰 가설" else "앞선 판단을 다시 살펴볼 조건"
    if kinds & {"counter-removed", "support-removed", "invalidated", "expired", "mixed-evidence"}:
        return ""
    if "counter-added" in kinds:
        return "서로 다른 판단에 쓰인 근거"
    if kinds and kinds <= {"observed", "reactivated", "support-added"}:
        names = _candidate_names(brief, {rid})
        if names:
            return "·".join(names) + " 검토를 뒷받침한 근거"
        if any(row.get("ruleId") == rid and row.get("decisionEffect") == "defer" for row in brief.get("checks") or []):
            return "판단을 기다리는 기준"
        return "가설을 뒷받침한 조건"
    return ""


def _meaning(rule, event):
    claim = rule.get("claimContract") or {}
    if claim.get("statement") in RULE_WORDS:
        return RULE_WORDS[claim["statement"]][1]
    topic, explanation = hypothesis_words({"claimContract": claim})
    if topic != "관찰 가설":
        return explanation + "을 살피는 규칙입니다."
    check = next((c for c in rule.get("nextChecks") or [] if isinstance(c, str) and 0 < len(c) <= 95), "")
    if check:
        return "확인할 내용은 ‘" + check.rstrip(".") + "’입니다."
    fallback = {
        "management-policy": "계좌에 설정한 관리 한도를 지키는지 확인합니다.",
        "execution-constraint": "실제로 거래할 수 있는 조건인지 확인합니다.",
    }.get(event.get("purpose"), "")
    if fallback:
        return fallback
    topic, explanation = hypothesis_words(event.get("hypothesis") or {})
    return "이 변화는 " + explanation + "을 살펴볼 때 함께 확인합니다." if topic != "관찰 가설" else ""


def _removed_rule_label(current, event, rule_id):
    kind = event.get("changeKind")
    removed_kinds = {"support-removed", "counter-removed"} if kind == "mixed-evidence" else {kind}
    if (not removed_kinds <= {"support-removed", "counter-removed"}
            or not any(row.get("ruleId") == rule_id and row.get("comparison") == "verified"
                       for row in event.get("ruleComparisons") or [])
            or current.get("proofIdentityVerified") is not True
            or any(not current.get(key) or (key in event and event[key] != current[key]) for key in SCOPE)):
        return ""
    names = set()
    subject = str(snapshot_facts(current).get("name") or "").strip()
    for change in event.get("evidenceChanges") or []:
        if change.get("kind") not in removed_kinds:
            continue
        for row in change.get("evidence") or []:
            evidence = row.get("evidence") or {}
            label = evidence.get("label")
            if row.get("change") == "removed" and evidence.get("ruleId") == rule_id and isinstance(label, str):
                label = label.strip().removesuffix(" · 모델 신호")
                if subject:
                    label = label.removeprefix(subject + " · ")
                if label and label != rule_id:
                    names.add(label)
    return next(iter(names)) if len(names) == 1 else ""


def changed_rule_rows(packet):
    current = packet.get("current") or {}
    rules = {row.get("id"): row for snapshot in (packet.get("previous") or {}, current)
             for row in snapshot.get("rules") or []}
    brief = _scoped_brief(current)
    current_rules = {r.get("id"): r for r in current.get("rules") or []}
    rows, seen = [], set()
    for event in packet.get("customerEvents") or []:
        state = {"applied": "조건 적용", "updated": "적용 근거 변경", "released": "조건 해제"}.get(
            event.get("policyState"), CHANGES.get(event.get("changeKind"), "상태 변경"))
        entry_wait = event.get("purpose") == "entry-wait" and bool(event.get("entryWaitState"))
        if entry_wait:
            state = {"entry-wait-applied": "매수 대기 적용", "entry-wait-released": "매수 대기 해제"}.get(event.get("changeKind"), state)
        if event.get("policyState") == "applied" and not event.get("previousPolicyState"):
            state = "적용 처음 확인"
        for rid in notice_rule_ids(event):
            own_kinds = [change["kind"] for change in event.get("evidenceChanges") or []
                           if change.get("kind") in CHANGES and any((r.get("evidence") or {}).get("ruleId") == rid
                               for r in change.get("evidence") or [])]
            own_changes = [CHANGES[kind] for kind in own_kinds]
            own_state = "·".join(dict.fromkeys(own_changes)) or state
            if (rid, own_state) in seen:
                continue
            seen.add((rid, own_state))
            rule = rules.get(rid) or {}
            label = rule.get("label")
            if not label or label == rid:
                label = _removed_rule_label(current, event, rid) or event.get("ruleLabel")
            # Unknown internal IDs remain in the audit packet, not the prose.
            if not label or label == rid:
                label = "연결된 조건"
            kinds = set(own_kinds or [event.get("changeKind")])
            witness = current_rules.get(rid) or {}
            event_aligned = all(key not in event or event[key] == current.get(key) for key in SCOPE)
            proven = (current.get("proofIdentityVerified") is True and rule_notice_execution_proven(witness)
                      and witness.get("matched") is not False and witness.get("evidenceUsableForJudgement") is not False
                      and not witness.get("referenceOnly") and event_aligned)
            role = _role(event, rid, kinds, brief) if proven else ""
            meaning = (RULE_METHODS.get(rid) or _meaning(rule, event)) if event_aligned else ""
            short_name = rule_display_name({**rule, "id": rid}, label)
            if entry_wait:
                short_name = "이동평균 근처 매수 대기"
                meaning = "주가가 이동평균 대기 범위에 있으면 매수를 미루고 모든 범위를 벗어나면 이 조건을 해제합니다." if event_aligned else ""
            rows.append({"ruleId": rid, "eventId": event.get("eventId"), "state": own_state, "role": role,
                         "label": label, "displayName": short_name, "meaning": meaning,
                         "text": str(short_name) + " · " + plain_change_state(own_state) + (" — " + meaning if meaning else "")})
    return rows


def measurement_roles(packet):
    roles = {}
    watch_only = numeric(snapshot_facts(packet.get("current") or {}).get("quantity")) == 0
    for row in changed_rule_rows(packet):
        label = row["role"]
        if watch_only and label.startswith(ACTION_LABELS["HOLD"]):
            label = "가격 흐름 참고"
        if label:
            roles.setdefault(row["ruleId"], set()).add(label)
    return {rid: next(iter(values)) if len(values) == 1 else "서로 다른 판단에 쓰인 근거"
            for rid, values in roles.items()}


def new_candidate_roles(packet):
    """Read confirmed support for a candidate introduced by this alert."""
    current = packet.get("current") or {}
    brief = _scoped_brief(current)
    additions = set()
    for event in packet.get("customerEvents") or []:
        if any(key in event and event[key] != current.get(key) for key in SCOPE):
            continue
        impact = event.get("decisionImpact") or {}
        if impact.get("status") == "changed":
            additions.update(set((impact.get("current") or {}).get("candidateActions") or [])
                             - set((impact.get("previous") or {}).get("candidateActions") or []))
    rules = {r.get("id") for r in current.get("rules") or [] if rule_notice_execution_proven(r)
             and r.get("matched") is True and r.get("evidenceUsableForJudgement") is True and not r.get("referenceOnly")}
    eligible = additions & ACTION_LABELS.keys()
    actions = {}
    for row in brief.get("candidates") or []:
        if row.get("action") in eligible and row.get("decisionEffect") == "support" and row.get("ruleId") in rules:
            actions.setdefault(row["ruleId"], set()).add(row["action"])
    return {rid: "·".join(label for code, label in ACTION_LABELS.items() if code in codes) + " 검토를 뒷받침한 근거"
            for rid, codes in actions.items()}


def focus_relation_notice(summary, packet):
    result = deepcopy(summary)
    transitions = changed_rule_rows(packet)
    evidence = result.get("evidenceContract") or {}
    # A failed scope/evidence contract cannot acquire an affirmative release
    # claim merely by adding a new presentation section.
    if evidence.get("status") == "partial":
        transitions = []
    result["focusContract"] = {"version": VERSION, "comparisonBasis": "previous-successful-relation-receipt",
                               "changedRules": transitions, "marketSnapshotRole": "reference-only"}
    sections = []
    events = packet.get("customerEvents") or []
    context_only = bool(events) and all(event.get("contextState") for event in events)
    for key, title, rows in result["sections"]:
        if key == "notification-purpose":
            sections.append((key, title, rows))
            if transitions and not context_only:
                selected = changed_rule_text(transitions)
                sections.append(("changed-rules", "달라진 규칙", selected))
            continue
        if key == "decision-impact" and title in {"핵심 수치", "근거 수치", "확인된 수치"}:
            title = "판단에 쓰인 수치"
        elif key == "decision-basis" and title == "함께 보면":
            title = "판단의 범위"
        elif key == "current-snapshot":
            title = "참고 시세"
        sections.append((key, title, rows))
    # Keep a continuing restriction next to the combined judgment, before the
    # reference quote and next check.
    remaining = [section for section in sections if section[0] == "remaining-policy"]
    if remaining:
        sections = [section for section in sections if section[0] != "remaining-policy"]
        index = next((i + 1 for i, section in enumerate(sections) if section[0] == "decision-basis"), len(sections))
        sections[index:index] = remaining
    result["sections"] = sections
    return result


def changed_rule_text(transitions):
    return [row["text"] for row in transitions[:2]] + (
        ["나머지 " + str(len(transitions) - 2) + "개 규칙은 상세에서 확인"] if len(transitions) > 2 else [])
