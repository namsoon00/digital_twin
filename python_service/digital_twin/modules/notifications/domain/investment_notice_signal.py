"""Present the direction of changed evidence, not a new investment decision."""

from digital_twin.modules.reasoning.contracts import rule_notice_execution_proven
from digital_twin.modules.model_registry.contracts import is_entry_review_deferral_claim

from .investment_notice_change import DecisionView, qualification_wait_label
from .message_types import INVESTMENT_INSIGHT, PAPER_STUDY_REPORT
from .relation_notice_focus import SCOPE
from .rule_event_presentation import ACTION_LABELS
from .rule_opinion_event import snapshot_opinion, opinion_text


_UP, _DOWN = "buy-favorable", "sell-trim-favorable"
_LABELS = {
    _UP: "매수에 우호적",
    _DOWN: "하락 위험 신호",
    "mixed": "매수 우호 근거와 하락 위험 혼재",
    "risk-counter": "기존 하락 위험을 완화하는 근거",
    "neutral": "방향 없음",
}
# Stored messages may still have the former heading when they are rendered again.
_HEADINGS = tuple("근거 방향: " + label for label in _LABELS.values()) + (
    "근거 방향: 매도·축소 쪽 위험 근거",
)
_BUY = {"BUY", "ADD"}
_SELL = {"SELL", "TRIM"}
_CONFIRMED = {"observed", "reactivated", "support-added", "counter-added", "mixed-evidence"}


def _scoped_snapshot(packet, account_id, symbol):
    if not isinstance(packet, dict):
        return {}
    current = packet.get("current") or {}
    events = packet.get("customerEvents") or []
    if (not isinstance(current, dict) or current.get("proofIdentityVerified") is not True
            or not account_id or current.get("accountId") != account_id or (symbol and current.get("symbol") != symbol)
            or not all(current.get(k) for k in SCOPE) or not events
            or any(not isinstance(e, dict) or any(k in e and e[k] != current[k] for k in SCOPE) for e in events)):
        return {}
    return current


def _changed_evidence_ids(events):
    for event in events:
        kind = event.get("changeKind")
        if (event.get("eligible") is not True or event.get("purpose") != "hypothesis-evidence"
                or event.get("active") is False or kind not in _CONFIRMED
                or any(event.get(k) for k in ("contextState", "policyState", "entryWaitState", "outcome", "strategyPhases"))):
            continue
        changes = event.get("evidenceChanges") or []
        if changes or kind in {"counter-added", "mixed-evidence"}:
            yield from (evidence["ruleId"] for change in changes
                        if change.get("kind") in {"support-added", "counter-added"}
                        for row in change.get("evidence") or []
                        if row.get("change") == "added" and (evidence := row.get("evidence") or {}).get("ruleId"))
        else:
            yield from event.get("sourceRuleIds") or []


def _rule_direction(row, *, explicit_action):
    if row.get("ruleKind") not in {"predictive-hypothesis", "predictive"}:
        return ""
    role, relation, effect = (row.get(k) for k in ("evidenceRole", "relationType", "decisionEffect"))
    # A restriction on buying is not itself a sell signal; check the
    # authored effect, never the action enumerated by a restriction.
    action = row.get("action") if explicit_action else None
    if role == "support" and ((action in _BUY and effect == "support")
                               or (not action and relation in {"HAS_INFERRED_SUPPORT", "HAS_INFERRED_ENTRY_OPPORTUNITY"})):
        return _UP
    if role == "risk" and ((action in _SELL and effect in {"constrain", "support"})
                            or relation == "HAS_INFERRED_RISK"):
        return _DOWN
    return ""


def verified_market_rule_ids(current, ids):
    return {rule["id"] for rule in current.get("rules") or [] if rule.get("id") in ids
              and rule.get("matched") is True and rule.get("evidenceUsableForJudgement") is True
              and not rule.get("referenceOnly") and rule_notice_execution_proven(rule)
              and not is_entry_review_deferral_claim(rule.get("claimContract"))
              and (rule.get("claimContract") or {}).get("claimType") == "market-hypothesis"
              and (rule.get("claimContract") or {}).get("ruleId") == rule["id"]}


def verified_rule_directions(current, ids):
    """Return authored market directions for the specified proven rule IDs."""
    proven = verified_market_rule_ids(current, ids)
    brief = current["decisionBrief"]
    directions = {}
    for group in ("candidates", "unavailableCandidates", "checks"):
        for row in brief.get(group) or []:
            excluded = set(row.get("exclusionReasons") or [])
            if (row.get("ruleId") in proven and not excluded & {"unusable-rule-evidence", "reference-only-rule"}
                    and (direction := _rule_direction(row, explicit_action=group != "checks"))):
                directions.setdefault(row["ruleId"], set()).add(direction)
    return directions


def _risk_counter_confirmed(current, events, ids):
    """A counter to a risk hypothesis need not be a buy candidate."""
    rules = {rule["id"]: rule for rule in current.get("rules") or [] if rule.get("id")}
    for event in events:
        if event.get("changeKind") != "counter-added":
            continue
        causes = {row["ruleId"] for row in event.get("ruleComparisons") or []
                  if row.get("ruleId") and row.get("comparison") == "verified"} & ids & set(_changed_evidence_ids([event]))
        owners = set(event.get("sourceRuleIds") or []) - causes
        if not causes or not owners:
            continue
        if verified_market_rule_ids(current, causes | owners) != causes | owners:
            continue
        if (all(rules[rid]["claimContract"].get("expectedDirection") == "support" for rid in causes)
                and all(rules[rid]["claimContract"].get("expectedDirection") == "risk" for rid in owners)):
            return True
    return False


def relation_signal_presentation(packet, account_id, symbol):
    current = _scoped_snapshot(packet, account_id, symbol)
    view = DecisionView.read(current) if current else None
    if view is None:
        return "neutral", ""
    ids = set(_changed_evidence_ids(packet["customerEvents"]))
    directions = {direction for values in verified_rule_directions(current, ids).values() for direction in values}
    brief = current["decisionBrief"]
    direction = "mixed" if len(directions) > 1 else next(iter(directions), "neutral")
    if direction == "neutral" and _risk_counter_confirmed(current, packet["customerEvents"], ids):
        direction = "risk-counter"
    candidates = "·".join(ACTION_LABELS[a] for a in view.visible()) or "없음"
    final = (qualification_wait_label(current, view) or "매수·매도 결정 없음"
             if view.final == "NO_ACTION" else ACTION_LABELS[view.final])
    opinion = opinion_text(snapshot_opinion(current)) if any(e.get("marketOpinion") for e in packet["customerEvents"]) else ""
    if opinion:
        return direction, opinion + "\n매매 검토 후보: " + candidates + " · 실행 판단: " + final
    return direction, "매매 검토 후보: " + candidates + " · 최종 판단: " + final


def _is_data_only_observation(packet, context, account_id):
    if not isinstance(packet, dict) or packet.get("eligible") is not True or packet.get("customerEvents"):
        return False
    current = packet.get("current") or {}
    transitions = packet.get("transitions") or []
    return bool(
        account_id and account_id == current.get("accountId")
        and context.get("symbol") and context["symbol"] == current.get("symbol")
        and (context.get("typedbObservationPublication") or {}).get("outcomeKind") == "OBSERVATION"
        and (context.get("decisionPublication") or {}).get("outcomeKind") in {"OBSERVATION", "REVIEW_ONLY"}
        and transitions and all(isinstance(row, dict) and row.get("changeCategory") == "data-availability"
                                and row.get("changeKind") in {"data-unavailable", "data-restored"}
                                for row in transitions)
    )


def signal_header(body, *, direction="neutral", decision="", keep_title=False):
    if not body:
        return body
    heading, separator, remainder = body.partition("\n\n")
    prefix = ""
    if keep_title and separator and heading.removeprefix("<b>").startswith("🔗 "):
        prefix = heading + separator
        body = remainder
    first, sep, rest = body.partition("\n")
    if sep and first in _HEADINGS:
        if rest.startswith("룰박스 투자 의견 · "):
            rest = rest.partition("\n")[2]
        if rest.startswith("매매 검토 후보: "):
            rest = rest.partition("\n")[2]
        body = rest.lstrip("\n")
    if prefix and direction != "neutral":
        body, prefix = prefix + body, ""
    lines = ["근거 방향: " + _LABELS[direction]]
    if decision:
        lines.append(decision)
    return prefix + "\n".join(lines) + "\n\n" + body


def apply_investment_notice_signal(body, message_type, context, account_id):
    if message_type == INVESTMENT_INSIGHT:
        unverified = (context.get("finalRuleEvidenceQuality") or {}).get("status") == "unverified"
        packet = None if unverified else context.get("relationChangeEvidence")
        direction, decision = relation_signal_presentation(packet, account_id, context.get("symbol"))
        if not decision and _is_data_only_observation(packet, context, account_id):
            decision = "매매 검토 후보: 이번 알림에서 제시하지 않음 · 최종 판단: 매수·매도 결정 없음"
        return signal_header(body, direction=direction, decision=decision,
                             keep_title=bool((context.get("ruleboxNotificationSummary") or {}).get("checkTitle")))
    if message_type == PAPER_STUDY_REPORT:
        return signal_header(body)
    return body
