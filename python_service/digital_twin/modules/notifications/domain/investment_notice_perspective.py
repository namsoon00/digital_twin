"""Explain the investment meaning of frozen evidence before listing rule checks."""

from .composed_rule_presentation import NUMBER_OPERATORS, _context, _usable_clock, number_comparison, selected_measurements
from .investment_notice_change import (DecisionView, GENERIC_EVIDENCE_LEAD, NO_ACTION_SUFFIX,
                                       NO_CANDIDATES_AFTER_REMOVAL, unheld_holding_observation)
from .investment_notice_signal import verified_market_rule_ids, verified_rule_directions
from .observation_market_snapshot import decimal, numeric, snapshot_facts
from .relation_notice_focus import SCOPE, notice_rule_ids
from .rule_observation_digest import compact_market_values, relative_performance_sentence
from .rule_opinion_event import snapshot_opinion
from .rule_event_presentation import ACTION_LABELS
from .relation_observation_proof import source_time


_UP = "buy-favorable"
_DOWN = "sell-trim-favorable"
_CURRENT = {"처음 확인", "조건 충족", "지지 근거 추가", "반대 근거 추가", "현재도 적용 중"}


def _satisfied(selection):
    row = selection["measurement"]
    value, target = numeric(row.get("observedValue")), numeric(row.get("expectedValue"))
    compare = NUMBER_OPERATORS.get(row.get("operator"))
    return value is not None and target is not None and compare and compare(value, target) and _usable_clock(row)


def _relative_reading(selection):
    if selection["field"] != "relativeReturnPct":
        return ""
    row = selection["measurement"]
    context = row.get("context") or {}
    stock, proxy_change = (numeric(context.get(k)) for k in ("stockChangeRate", "proxyChangeRate"))
    proxy, value = context.get("proxySymbol"), numeric(row.get("observedValue"))
    if (context.get("comparisonWindow") != "session-change" or context.get("timestampsAligned") is not True
            or not proxy or value in (None, 0) or stock is None or proxy_change is None
            or abs(stock - proxy_change - value) > 0.001):
        return ""
    text = relative_performance_sentence(str(proxy), value, both_down=stock < 0 and proxy_change < 0)
    if stock < 0:
        text += " 종목 자체도 " + decimal(abs(stock)) + "% 하락했습니다."
    prior = selection.get("previous") or {}
    old = numeric(prior.get("observedValue"))
    old_context = prior.get("context") or {}
    old_stock, old_proxy = (numeric(old_context.get(k)) for k in ("stockChangeRate", "proxyChangeRate"))
    old_clock, new_clock = _usable_clock(prior), _usable_clock(row)
    if (old is not None and old * value > 0 and old_clock and new_clock and old_clock < new_clock
            and old_context.get("proxySymbol") == proxy and old_context.get("comparisonWindow") == "session-change"
            and old_context.get("comparisonBasis") == context.get("comparisonBasis")
            and old_context.get("timestampsAligned") is True and old_stock is not None and old_proxy is not None
            and abs(old_stock - old_proxy - old) <= 0.001 and decimal(old) != decimal(value)):
        text += (" 상대 " + ("우위" if value > 0 else "열위") + " 폭은 이전 알림 "
                 + decimal(abs(old)) + "%p에서 " + decimal(abs(value)) + "%p로 "
                 + ("줄었습니다." if abs(value) < abs(old) else "늘었습니다."))
    return text


def _evidence_reading(selections, currency, facts, investor_coverage, *, short=False):
    relative_rules = {row["ruleId"] for row in selections if row["field"] == "relativeReturnPct"}
    selections = [row for row in selections if _satisfied(row)]
    for row in selections:
        if text := _relative_reading(row):
            return text
    other = [row for row in selections if row["ruleId"] not in relative_rules]
    if other and short:
        # Prefer the distinguishing flow observation over a price that moves
        # against the authored risk. Never treat a price change as its cause.
        row = next((s for s in other if s["field"] in {"smartMoneyNetVolume", "foreignNetVolume", "institutionNetVolume", "tradeStrength"}), other[0])
        measurement = row["measurement"]
        text = number_comparison(row["field"], numeric(measurement["observedValue"]), currency, show_result=False)
        if row["field"] in {"smartMoneyNetVolume", "foreignNetVolume", "institutionNetVolume"} and investor_coverage.get("isEstimate") is True:
            if _usable_clock(measurement) == source_time(investor_coverage.get("sourceAsOf")):
                text += " (장중 추정)"
            else:
                text += " (수급 관측값)"
        return (" · ".join(filter(None, [_context(measurement), text]))).rstrip(".")
    if other:
        values, _ = compact_market_values(other[:1], currency, facts)
        if values:
            return values[0].rstrip(".") + "."
    return ""


def _market_perspective(summary, packet, current):
    events = packet["customerEvents"]
    if any(e.get("purpose") != "hypothesis-evidence" or any(e.get(k) for k in
           ("contextState", "entryWaitState", "policyState", "strategyPhases", "outcome", "managementResponseChanged"))
           for e in events):
        return "", {}
    groups = summary.get("ruleChecks") or []
    if groups:
        # Removed/expired evidence is never a current positive or negative signal.
        ids = {g["ruleId"] for g in groups if g.get("state") in _CURRENT}
    else:
        ids = {rid for e in events if e.get("changeKind") in {"observed", "reactivated", "support-added", "counter-added"}
               for rid in notice_rule_ids(e)
               if any(r.get("ruleId") == rid and r.get("comparison") == "verified" for r in e.get("ruleComparisons") or [])}
    directions = verified_rule_directions(current, ids)
    recovery_ids = set()
    if not directions and unheld_holding_observation(current):
        recovery = {g["ruleId"] for g in groups if g.get("role") == "회복 흐름을 보는 근거" and g["ruleId"] in ids}
        recovery_ids = verified_market_rule_ids(current, recovery) & {
            r.get("ruleId") for r in current["decisionBrief"].get("candidates") or []
            if r.get("action") == "HOLD" and r.get("decisionEffect") == "support" and r.get("evidenceRole") == "support"
            and not set(r.get("exclusionReasons") or []) & {"unusable-rule-evidence", "reference-only-rule"}}
    if not directions and not recovery_ids:
        return "", {}
    judgment = current["decisionBrief"].get("judgment") or {}
    if judgment.get("authority") != "typedb-materialized-synthesis" or any(judgment.get(k) != current[k] for k in SCOPE):
        return "", {}
    previous = packet.get("previous") or {}
    if (packet.get("baselineAvailable") is not True or previous.get("proofIdentityVerified") is not True
            or any(previous.get(k) != current[k] for k in ("accountId", "symbol", "worldId"))):
        previous = {}
    before = (previous.get("decisionBrief") or {}).get("judgment") or {}
    facts = snapshot_facts(current)
    investor_coverage = (current.get("marketSignalCoverage") or {}).get("investor") or {}
    currency = facts.get("currency") or ("USD" if current.get("market") == "US" else "KRW")
    selected = selected_measurements(judgment, before, [{"sourceRuleIds": sorted(ids)}], currency,
                                     limit=None, cause_only=True, rule_labels={})
    if recovery_ids:
        reading = _evidence_reading([s for s in selected if s["ruleId"] in recovery_ids],
                                    currency, facts, investor_coverage)
        return ("현재 가격 회복을 살펴볼 근거가 확인됐습니다. " + reading, {}) if reading else ("", {})
    readings = {}
    mixed = any(_UP in v for v in directions.values()) and any(_DOWN in v for v in directions.values())
    for direction in (_UP, _DOWN):
        rows = [s for s in selected if direction in directions.get(s["ruleId"], set())]
        by_rule = {}
        for row in rows:
            by_rule.setdefault(row["ruleId"], []).append(row)
        if not mixed and len(by_rule) > 1:
            details = list(dict.fromkeys(text.rstrip(".") for own in by_rule.values()
                                       if (text := _evidence_reading(own, currency, facts, investor_coverage, short=True))))
            if len(details) > 1:
                readings[direction] = " / ".join(details[:2]) + " 조건이 함께 확인됐습니다."
                continue
        readings[direction] = _evidence_reading(rows, currency, facts, investor_coverage, short=mixed)
    if readings[_UP] and readings[_DOWN]:
        return ("현재 판단에는 긍정 근거(" + readings[_UP].rstrip(".") + ")와 주의 근거("
                + readings[_DOWN].rstrip(".") + ")가 함께 있습니다."), directions
    if readings[_UP] and not any(_DOWN in values for values in directions.values()):
        return "현재 확인된 지지 근거: " + readings[_UP], directions
    if readings[_DOWN] and not any(_UP in values for values in directions.values()):
        return "현재 확인된 위험 근거: " + readings[_DOWN], directions
    return "", {}


def investment_perspective(summary, packet):
    """Keep the verified decision, trigger and rule details; change their reading order."""
    current = packet.get("current") or {}
    events = packet.get("customerEvents") or []
    if (DecisionView.read(current) is None or not events or summary.get("evidenceContract")
            or any(e.get("eligible") is not True or any(k in e and e[k] != current[k] for k in SCOPE) for e in events)):
        return summary
    opinion = snapshot_opinion(current)
    directions = {}
    if (all(e.get("marketOpinion") == opinion for e in events) and opinion.get("state") in {"selected", "conflict"}):
        action = ACTION_LABELS.get(opinion.get("action"))
        lead = ("서로 다른 시장 근거가 함께 성립해 " + action + " 검토 의견이 나왔습니다."
                if action else "상승과 하락 근거가 함께 성립해 한 방향의 투자 의견을 선택하지 않았습니다.")
    else:
        lead, directions = _market_perspective(summary, packet, current)
    if not lead or not summary.get("lead"):
        return summary
    sections = list(summary.get("sections") or [])
    # Preserve the saved decision explanation, including prior candidate changes.
    # The direction/candidate/final header is still produced by the existing contract.
    decision = next((s for s in sections if s[0] == "decision-basis"), None)
    if decision is None:
        return summary
    change = summary.get("decisionChange") or {}
    # The candidate-removal title and the separate decision header already
    # convey this exact conclusion; do not repeat it as a third sentence.
    redundant_removal = (change.get("previousCandidates") and change.get("currentCandidates") == []
                         and change.get("previousAction") == change.get("finalAction") == "NO_ACTION"
                         and summary["lead"] == NO_CANDIDATES_AFTER_REMOVAL + NO_ACTION_SUFFIX)
    redundant_observation = (change.get("currentCandidates") == [] and not change.get("previousCandidates")
                             and change.get("previousAction") in (None, "NO_ACTION") and change.get("finalAction") == "NO_ACTION"
                             and summary["lead"] == GENERIC_EVIDENCE_LEAD + NO_ACTION_SUFFIX)
    rows = list(dict.fromkeys([*([] if redundant_removal or redundant_observation else [summary["lead"]]), *decision[2]]))
    reordered = []
    visible = {"rule-check-" + str(i): rid for i, rid in enumerate(summary.get("visibleRuleIds") or [], 1)}
    for section in sections:
        if section[0] == "decision-basis":
            continue
        roles = directions.get(visible.get(section[0]), set())
        label = ("지지·위험 근거" if roles == {_UP, _DOWN} else
                 "긍정 근거" if roles == {_UP} else "주의 근거" if roles == {_DOWN} else "")
        reordered.append((section[0], label + " · " + section[1], section[2]) if label else section)
        if section[0] == "notification-purpose":
            reordered.append(("decision-basis", "현재 투자 판단과 제한", rows))
    if not any(s[0] == "decision-basis" for s in reordered):
        return summary
    return {**summary, "lead": lead, "sections": reordered, "investmentPerspective": True}
