"""Describe the frozen decision change; never choose a trade or a delivery."""

from dataclasses import dataclass
from typing import Optional

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven

from .observation_market_snapshot import numeric, snapshot_facts
from .relation_notice_focus import SCOPE
from .relation_observation_proof import source_time
from .rule_event_presentation import ACTION_LABELS, scoped_response_plan


NO_ACTION_SUFFIX = " 이번에 매수나 매도를 결정하지 않았습니다."
NO_CANDIDATES_AFTER_REMOVAL = "직전과 달리 현재 검토 중인 매매 후보가 없습니다."
GENERIC_EVIDENCE_LEAD = "이번 알림은 판단에 쓰인 근거의 변화입니다."


@dataclass(frozen=True)
class DecisionView:
    candidates: tuple
    final: str
    quantity: Optional[float]

    @classmethod
    def read(cls, snapshot):
        brief = snapshot.get("decisionBrief") or {}
        actions = brief.get("candidateActions")
        selected, action = brief.get("finalActionSelected"), brief.get("action")
        if (snapshot.get("proofIdentityVerified") is not True
                or brief.get("authority") != "typedb-materialized-decision-effects"
                or any(not snapshot.get(k) or brief.get(k) != snapshot[k] for k in SCOPE)
                or not isinstance(actions, list) or any(not isinstance(a, str) or a not in ACTION_LABELS for a in actions)
                or not ((selected is False and action == "NO_ACTION") or (selected is True and action in ACTION_LABELS))):
            return None
        return cls(tuple(a for a in ACTION_LABELS if a in actions), action,
                   numeric(snapshot_facts(snapshot).get("quantity")))

    def visible(self):
        # HOLD for an unheld stock is recovery evidence, not a portfolio decision.
        return tuple(a for a in self.candidates if a != "HOLD" or self.quantity != 0)


def unheld_holding_observation(snapshot):
    view = DecisionView.read(snapshot)
    return bool(view and view.quantity == 0 and view.candidates == ("HOLD",) and view.final == "NO_ACTION")


def qualification_pending_rules(snapshot):
    judgment = (snapshot.get("decisionBrief") or {}).get("judgment") or {}
    if (judgment.get("authority") != "typedb-materialized-synthesis"
            or any(not snapshot.get(k) or judgment.get(k) != snapshot[k] for k in SCOPE)):
        return {}
    plan = scoped_response_plan(judgment)
    blocked = set(judgment.get("blockedActions") or []) | set(snapshot["decisionBrief"].get("blockedActions") or [])
    pending = {}
    for row in plan.get("pendingCandidates") or []:
        action = row.get("action")
        if (action in {"BUY", "ADD", "TRIM", "SELL"} and action not in blocked
                and row.get("executionEligible") is False
                and row.get("pendingReason") == "execution-qualification-pending"
                and row.get("supportingRuleIds")):
            pending.setdefault(action, set()).update(row["supportingRuleIds"])
    return pending


def qualification_wait_label(snapshot, view):
    actions = view.visible()
    if view.final != "NO_ACTION" or len(actions) != 1:
        return ""
    if actions[0] in qualification_pending_rules(snapshot):
        return ACTION_LABELS[actions[0]] + " 보류"
    return ""


def _review_scope_exclusions(snapshot, events, removed):
    """Separate a verified condition from permission to include its action in review."""
    if not removed:
        return []
    confirmed = {comparison.get("ruleId") for event in events
                 if event.get("changeKind") in {"observed", "reactivated", "support-added"}
                 for comparison in event.get("ruleComparisons") or []
                 if comparison.get("comparison") == "verified"}
    rules = {row.get("id") for row in snapshot.get("rules") or []
             if row.get("id") in confirmed and row.get("matched") is True
             and row.get("evidenceUsableForJudgement") is True
             and not row.get("referenceOnly") and rule_notice_execution_proven(row)}
    unavailable = snapshot["decisionBrief"].get("unavailableCandidates") or []
    result = []
    for action in removed:
        rows = [row for row in unavailable if row.get("action") == action]
        if rows and all(row.get("ruleId") in rules and row.get("decisionEffect") == "support"
                        and row.get("exclusionReasons") == ["outside-allowed-actions"]
                        and (row.get("eligibility") or {}).get("status") == "eligible"
                        and (row.get("eligibility") or {}).get("freshnessStatus") == "fresh"
                        and (row.get("eligibility") or {}).get("evidenceUsableForJudgement") is True
                        for row in rows):
            result.append(action)
    return result


def investment_notice_change(packet):
    events = packet.get("customerEvents") or []
    current, previous = packet.get("current") or {}, packet.get("previous") or {}
    if (not events or any(e.get("purpose") != "hypothesis-evidence" or e.get("eligible") is not True
                          or any(e.get(k) for k in ("contextState", "strategyPhases", "policyState", "outcome", "managementResponseChanged"))
                          or (e.get("deliveryValue") or {}).get("reasonCode") == "eligible-response-changed"
                          or (e.get("deliveryValue") or {}).get("executionAuthorized") is True
                          or any(k in e and e[k] != current.get(k) for k in SCOPE) for e in events)):
        return None
    now = DecisionView.read(current)
    if now is None:
        return None
    last = None
    if packet.get("baselineAvailable") is True:
        before, after = source_time(previous.get("observedAt")), source_time(current.get("observedAt"))
        if (before and after and before <= after
                and all(previous.get(k) == current[k] for k in ("accountId", "worldId", "symbol"))):
            last = DecisionView.read(previous)
    def names(actions):
        return "·".join(ACTION_LABELS[a] for a in actions)

    visible = now.visible()
    # Only compare candidate membership. Acquiring or closing a position must
    # not manufacture a new candidate merely because its display label changed.
    added = [a for a in visible if last and a not in last.candidates]
    removed = [a for a in last.visible() if a not in now.candidates] if last else []
    wait = qualification_wait_label(current, now)
    if now.final != "NO_ACTION":
        state = "유지" if last and now.final == last.final else "변경" if last else "확인"
        title = ACTION_LABELS[now.final] + " 판단 " + state
        lead = ("직전 판단은 " + ACTION_LABELS[last.final] + ", 이번 판단은 " + ACTION_LABELS[now.final] + "입니다."
                if last and last.final not in (now.final, "NO_ACTION") else "이번 최종 판단은 " + ACTION_LABELS[now.final] + "입니다.")
    elif last and last.final != "NO_ACTION":
        title = "매매 판단 보류"
        lead = "직전 판단은 " + ACTION_LABELS[last.final] + "였지만 이번에는 매매 행동을 정하지 않았습니다."
    else:
        if added and removed:
            title = names(last.visible()) + " → " + names(visible) + " 검토 후보 변경"
            lead = "직전 검토 후보: " + names(last.visible()) + ". 현재 검토 후보: " + names(visible) + "."
        elif added:
            title, lead = names(added) + " 후보 추가", "이번에 새로 검토하는 선택지는 " + names(added) + "입니다."
        elif removed:
            title = names(removed) + " 후보 제외"
            lead = ("현재 남은 검토 후보는 " + names(visible) + "입니다." if visible
                    else NO_CANDIDATES_AFTER_REMOVAL)
        elif visible and last and all(a in last.visible() for a in visible):
            title, lead = names(visible) + " 후보 유지", "직전과 마찬가지로 " + names(visible) + " 가능성을 검토 중입니다."
        elif visible:
            title, lead = names(visible) + " 후보 확인", "현재 검토 후보는 " + names(visible) + "입니다."
        else:
            watchlist = now.quantity == 0 and (snapshot_facts(current).get("source") or current.get("source")) == "watchlist"
            title = "관심종목 근거 변화" if watchlist else "판단 근거 변화"
            lead = "현재 보유하지 않은 관심종목입니다." if watchlist else GENERIC_EVIDENCE_LEAD
        if excluded := _review_scope_exclusions(current, events, removed):
            reason = ("이번 시장 조건은 충족했지만 종합 판단의 검토 범위에는 "
                      + names(excluded) + "가 포함되지 않아 이전 후보에서 제외됐습니다.")
            lead = reason if not visible and set(excluded) == set(removed) else lead + " " + reason
        lead = (wait + " 상태입니다. 근거의 성과 검증 기준이 충족되면 다시 평가합니다. " + lead
                if wait else lead + NO_ACTION_SUFFIX)
    return {"title": title, "lead": lead, "currentCandidates": list(now.candidates),
            "previousCandidates": list(last.candidates) if last else None, "finalAction": now.final,
            "previousAction": last.final if last else None,
            "materialChange": bool(last and (added or removed or last.final != now.final))}
