"""Explain only the captured waiting transition and its price comparisons."""

from .alert_formatting import price_money
from .investment_notice_change import DecisionView
from .observation_market_snapshot import clock, decimal
from .relation_notice_focus import SCOPE
from .rule_event_presentation import ACTION_LABELS


POSITION_LABEL = {"inside": "범위 안", "above": "범위 상단 위", "below": "범위 하단 아래"}


def _band_text(state, level):
    band = state["bands"][level]
    price_range = " ~ ".join(price_money(band["average"] * (1 + band[key] / 100), state["currency"])
                             for key in ("low", "high"))
    return str(band["days"]) + "일 평균 기준 " + price_range


def _decision_context(state, snapshot, prior_state, previous):
    view = DecisionView.read(snapshot) if snapshot and all(
        snapshot.get(k) and state.get(k) == snapshot[k] for k in SCOPE) else None
    if not view:
        return "이 대기 규칙만으로 매매 행동을 결정하지 않습니다."
    candidate = "·".join(ACTION_LABELS[a] for a in view.visible())
    before = DecisionView.read(previous) if (previous and previous.get("receiptJobId") and previous.get("deliveredAt")
        and all(previous.get(k) and previous[k] == prior_state.get(k) for k in SCOPE)
        and all(previous[k] == state[k] for k in ("accountId", "worldId", "symbol"))) else None
    prefix = ("직전과 같은 검토 후보: " if before and before.visible() == view.visible()
              else "종합 판단의 검토 후보: ")
    return " ".join(filter(None, [
        prefix + candidate + "." if candidate else "",
        "이번에 매수나 매도를 결정하지 않았습니다." if view.final == "NO_ACTION"
        else "이번 최종 판단은 " + ACTION_LABELS[view.final] + "입니다.",
    ]))


def entry_wait_presentation(event, snapshot=None, previous=None):
    current, prior = event["entryWaitState"], event.get("previousEntryWaitState") or {}
    level = current["level"]
    band = current["bands"][level]
    applied = current["state"] == "applied"
    title = ("이동평균 근처 매수 대기" if applied else
             "현재가, " + str(band["days"]) + "일 대기 범위 " + {"above": "상단 위", "below": "하단 아래"}[band["position"]])
    price = price_money(current["price"], current["currency"])
    quote = "현재가 " + price
    prior_notice = "직전 대기 해제 알림" if applied else "직전 대기 적용 알림"
    if prior and level in prior["bands"]:
        quote = prior_notice + " 기준가 " + price_money(prior["price"], prior["currency"]) + " → " + quote
    bands_by_period = sorted(current["bands"], key=lambda name: current["bands"][name]["days"])
    if applied:
        quote += " · " + str(band["days"]) + "일 평균 대비 " + decimal(band["distance"], signed=True) + "%"
    band_rows = {}
    for name in bands_by_period:
        current_range = _band_text(current, name)
        row = current_range + " · " + POSITION_LABEL[current["bands"][name]["position"]]
        bounds = current["bands"][name]
        row += " (평균 대비 " + decimal(bounds["low"], signed=True) + "% ~ " + decimal(bounds["high"], signed=True) + "%)"
        if name == level and name in prior.get("bands", {}):
            prior_range = _band_text(prior, name)
            if prior_range != current_range:
                row += " (" + prior_notice + ": " + prior_range + ")"
        band_rows[name] = row
    periods = "·".join(str(current["bands"][name]["days"]) for name in bands_by_period)
    lead = ("현재가가 대기 범위 안에 있어 이동평균 기준으로는 매수 대기입니다." if applied
            else "새 시세가 " + periods + "일 평균의 대기 범위를 모두 벗어나 매수 대기 조건이 해제됐습니다.")
    reason = ("직전 대기 해제 알림 이후, 이번 시세에서 매수 대기 조건이 다시 적용됐습니다." if applied
              else "직전 대기 적용 알림에서 확인된 조건이 이번 시세에서 해제됐습니다.")
    if not prior:
        reason = "이번 시세에서 매수 대기 조건을 확인했습니다. 이전 대기 상태를 비교할 기록은 없습니다."
    impact = _decision_context(current, snapshot, prior, previous) + " 이 규칙은 고평가·저평가를 판단하지 않습니다."
    check = ("새 시세에서도 범위 안에 있는지 확인합니다." if applied else
             "다음 시세가 어느 범위 안으로 돌아오는지, 별도의 가격 회복 근거가 확인되는지 봅니다.")
    rule = "이동평균 근처 매수 대기: 현재가가 어느 한 이동평균의 범위 안에 있으면 대기하고, 모든 범위를 벗어나면 해제합니다."
    return {"title": title, "lead": lead, "reason": reason, "rows": [rule, quote, *band_rows.values()], "impact": impact, "check": check,
            "sourceTime": clock(current["sourceAsOf"])}
