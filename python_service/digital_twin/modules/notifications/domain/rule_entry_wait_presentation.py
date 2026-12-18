"""Explain only the captured waiting transition and its price comparisons."""

from .alert_formatting import price_money
from .investment_notice_change import DecisionView, qualification_wait_label
from .observation_market_snapshot import clock, decimal
from .relation_notice_focus import SCOPE
from .relation_observation_proof import source_time
from .rule_event_presentation import ACTION_LABELS


POSITION_LABEL = {"inside": "범위 안", "above": "범위 상단 위", "below": "범위 하단 아래"}


def _boundary(band, key):
    return band["average"] * (1 + band[key] / 100)


def _band_text(state, level):
    band = state["bands"][level]
    price_range = " ~ ".join(price_money(_boundary(band, key), state["currency"])
                             for key in ("low", "high"))
    return str(band["days"]) + "일 평균 기준 " + price_range


def _price(state, precise=False):
    if not precise:
        return price_money(state["price"], state["currency"])
    amount = decimal(state["price"], 6)
    currency = state["currency"]
    return "$" + amount if currency == "USD" else amount + ("원" if currency == "KRW" else " " + currency)


def _boundary_note(state, band):
    """Distinguish the saved percentage verdict from its price approximation."""
    price, average = state["price"], band["average"]
    low, high = (_boundary(band, key) for key in ("low", "high"))
    def position(value, lower, upper):
        return "below" if value < lower else "above" if value > upper else "inside"
    precision = 0 if state["currency"] == "KRW" else 2
    if (position(price, low, high) == band["position"]
            and position(round(price, precision), round(low, precision), round(high, precision)) == band["position"]):
        return ""
    raw_distance = (price / average - 1) * 100
    rounded = "(소수 둘째 자리까지 반올림)" if round(raw_distance, 2) == band["distance"] else ""
    return (str(band["days"]) + "일 평균 대비 계산값 " + decimal(raw_distance, 6, signed=True) + "% · 판정값 "
            + decimal(band["distance"], signed=True) + "%" + rounded + " · 기준 "
            + decimal(band["low"], signed=True) + "% ~ " + decimal(band["high"], signed=True)
            + "% · " + POSITION_LABEL[band["position"]] + ". 환산 가격 범위는 참고값입니다.")


def _decision_context(state, snapshot, prior_state, previous):
    view = DecisionView.read(snapshot) if snapshot and all(
        snapshot.get(k) and state.get(k) == snapshot[k] for k in SCOPE) else None
    if not view:
        return "이 대기 규칙만으로 매매 행동을 결정하지 않습니다."
    candidate = "·".join(ACTION_LABELS[a] for a in view.visible())
    before = DecisionView.read(previous) if (previous and previous.get("receiptJobId") and previous.get("deliveredAt")
        and all(previous.get(k) and previous[k] == prior_state.get(k) for k in SCOPE)
        and all(previous[k] == state[k] for k in ("accountId", "worldId", "symbol"))) else None
    # The preceding investment receipt may not have contained a waiting rule.
    prior_candidate = before
    if not prior_candidate and not prior_state and previous and previous.get("receiptJobId"):
        delivered, evaluated = source_time(previous.get("deliveredAt")), source_time(state.get("evaluatedAt"))
        if delivered and evaluated and delivered <= evaluated and all(
                previous.get(k) and previous[k] == state[k] for k in ("accountId", "worldId", "symbol")):
            prior_candidate = DecisionView.read(previous)
    removed_buy = (state["state"] == "applied" and view.final == "NO_ACTION"
                   and prior_candidate and "BUY" in prior_candidate.visible() and "BUY" not in view.visible())
    prefix = ("직전과 같은 검토 후보: " if before and before.visible() == view.visible()
              else "종합 판단의 검토 후보: ")
    decision = "이번에 매수나 매도를 결정하지 않았습니다."
    if view.final != "NO_ACTION":
        decision = "이번 최종 판단은 " + ACTION_LABELS[view.final] + "입니다."
    elif removed_buy:
        decision = "이동평균 기준으로 대기하며, 종합 매매 결정은 내리지 않았습니다."
    elif wait := qualification_wait_label(snapshot, view):
        decision = ("이동평균 조건과 별개로 최종 판단은 " + wait + "입니다. "
                    "이 후보의 근거는 성과 검증 기준을 아직 충족하지 못했습니다.")
    return " ".join(filter(None, [
        "직전 알림의 신규 매수 후보는 이번 검토 목록에 없습니다." if removed_buy else "",
        prefix + candidate + "." if candidate else "",
        decision,
    ]))


def entry_wait_presentation(event, snapshot=None, previous=None):
    current, prior = event["entryWaitState"], event.get("previousEntryWaitState") or {}
    level = current["level"]
    band = current["bands"][level]
    applied = current["state"] == "applied"
    boundary_notes = {name: _boundary_note(current, item) for name, item in current["bands"].items()}
    prior_notes = {name: _boundary_note(prior, item) for name, item in (prior.get("bands") or {}).items()}
    near_boundary = any(boundary_notes.values())
    prior_near_boundary = any(prior_notes.values())
    price = _price(current, near_boundary)
    quote = "현재가 " + price
    prior_notice = "이전 대기 해제 시세" if applied else "이전 대기 적용 시세"
    prior_rule_quote = "이 대기 규칙의 이전 비교 시세"
    if prior:
        prior_notice += " (" + clock(prior.get("sourceAsOf")) + ")"
        prior_rule_quote += " (" + clock(prior.get("sourceAsOf")) + ")"
    if prior and level in prior["bands"]:
        quote = prior_notice + " " + _price(prior, prior_near_boundary) + " → " + quote
    bands_by_period = sorted(current["bands"], key=lambda name: current["bands"][name]["days"])
    if applied:
        quote += " · " + str(band["days"]) + "일 평균 대비 " + decimal(band["distance"], signed=True) + "%"
    band_rows = []
    for name in bands_by_period:
        current_range = _band_text(current, name)
        row = current_range + " · " + ("판정 비율 기준 " if boundary_notes[name] else "") + POSITION_LABEL[current["bands"][name]["position"]]
        bounds = current["bands"][name]
        row += " (평균 대비 " + decimal(bounds["low"], signed=True) + "% ~ " + decimal(bounds["high"], signed=True) + "%)"
        if name == level and name in prior.get("bands", {}):
            prior_range = _band_text(prior, name)
            if prior_range != current_range:
                row += " (" + prior_notice + ": " + prior_range + ")"
        band_rows.append(row)
        if boundary_notes[name]:
            band_rows.append(boundary_notes[name])
        if name == level and prior_notes.get(name):
            band_rows.append("이전 판정: " + prior_notes[name])
    periods = "·".join(str(current["bands"][name]["days"]) for name in bands_by_period)
    if applied:
        days = str(band["days"])
        returned = prior.get("state") == "released"
        title = days + "일 평균 매수 대기 범위 " + ("재진입" if returned else "안")
        lead = "현재가는 " + price + "입니다. " + days + "일 평균 대기 범위 안에 있어 이동평균 기준으로는 매수 대기입니다."
        reason = prior_rule_quote + "에서는 대기 조건이 해제됐지만, 이번 시세는 이동평균 대기 범위 안입니다." if returned else (
            "이번 시세가 이동평균 대기 범위 안에 있습니다. 이전 대기 상태를 비교할 기록은 없습니다.")
        check = "시스템이 새 시세로 " + days + "일 평균 대기 범위를 다시 계산하고, 주가가 그 안에 있는지 확인합니다."
        if boundary_notes[level]:
            title = days + "일 평균 기준 매수 대기 조건 " + ("재적용" if returned else "충족")
            lead = ("현재가는 " + price + "입니다. " + days + "일 평균 대비 판정값 "
                    + decimal(band["distance"], signed=True) + "%가 대기 기준을 충족해 이동평균 기준으로는 매수 대기입니다.")
            reason = (prior_rule_quote + "에서는 대기 조건이 해제됐지만, 이번 판정 비율은 대기 기준을 충족했습니다." if returned else
                      "이번 판정 비율이 대기 기준을 충족했습니다. 이전 대기 상태를 비교할 기록은 없습니다.")
            check = "시스템이 새 시세의 " + days + "일 평균 대비 판정값을 갱신해 대기 기준을 충족하는지 확인합니다."
    else:
        positions = {r["position"] for r in current["bands"].values()}
        edges = [(r, _boundary(r, "low" if r["position"] == "below" else "high"))
                 for r in current["bands"].values()]
        nearest, edge = min(edges, key=lambda pair: abs(current["price"] - pair[1]))
        reference = price_money(edge, current["currency"])
        title = periods + "일 평균 매수 대기 조건 해제"
        placement = ({"below": "모두 밑돌아", "above": "모두 웃돌아"}.get(band["position"])
                     if len(positions) == 1 else "모두 벗어나")
        lead = "현재가는 " + price + "입니다. " + periods + "일 평균 대기 범위를 " + placement + " 이동평균에 따른 매수 대기가 풀렸습니다."
        reason = (prior_rule_quote + "에서는 주가가 이동평균 대기 범위 중 하나에 있었습니다. 이번에는 어느 범위에도 들어가지 않습니다."
                  if prior else "이번 시세에서는 이동평균 대기 범위에 들어가지 않습니다.")
        check = ("이번 시세에서 가장 가까운 경계는 " + str(nearest["days"]) + "일 평균 기준 약 " + reference
                 + "입니다. 시스템이 새 시세에서 주가가 갱신된 범위 안으로 돌아오는지 확인합니다.")
        if prior_near_boundary:
            reason = prior_rule_quote + "에서는 판정 비율이 대기 기준을 충족했습니다. 이번에는 어느 기준도 충족하지 않습니다."
        if near_boundary:
            lead = "현재가는 " + price + "입니다. " + periods + "일 평균 대비 판정값이 모두 대기 기준 밖이어서 이동평균에 따른 매수 대기가 풀렸습니다."
            if not prior_near_boundary:
                reason = (prior_rule_quote + "에서는 대기 조건이 적용됐습니다. 이번 판정 비율은 어느 대기 기준도 충족하지 않습니다."
                          if prior else "이번 판정 비율은 어느 대기 기준도 충족하지 않습니다.")
            check = "시스템이 새 시세에서 각 이동평균 대비 판정값을 다시 계산해 대기 기준을 충족하는지 확인합니다."
    impact = _decision_context(current, snapshot, prior, previous) + " 이 규칙은 고평가·저평가를 판단하지 않습니다."
    rule = ("이동평균 근처 매수 대기: 주가가 여러 이동평균 대기 범위 중 하나에 들어 있으면 매수를 미룹니다. "
            "모든 범위를 벗어나면 이 대기 조건이 풀립니다.")
    if near_boundary or prior_near_boundary:
        rule = ("이동평균 근처 매수 대기: 각 이동평균 대비 판정 비율이 어느 한 대기 기준에 해당하면 매수를 미룹니다. "
                "모든 기준을 벗어나면 이 대기 조건이 풀립니다.")
    return {"title": title, "ruleTitle": "이동평균 근처 매수 대기", "lead": lead, "reason": reason,
            "rows": [rule, quote, *band_rows], "impact": impact, "check": check,
            "sourceTime": clock(current["sourceAsOf"])}
