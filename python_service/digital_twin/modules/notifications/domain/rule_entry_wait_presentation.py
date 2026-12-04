"""Explain only the captured waiting transition and its price comparisons."""

from .alert_formatting import price_money
from .observation_market_snapshot import clock, decimal


POSITION_LABEL = {"inside": "범위 안", "above": "범위 상단 위", "below": "범위 하단 아래"}


def _band_text(state, level):
    band = state["bands"][level]
    price_range = " ~ ".join(price_money(band["average"] * (1 + band[key] / 100), state["currency"])
                             for key in ("low", "high"))
    return str(band["days"]) + "일 평균 기준 " + price_range


def entry_wait_presentation(event):
    current, prior = event["entryWaitState"], event.get("previousEntryWaitState") or {}
    level = current["level"]
    band = current["bands"][level]
    applied = current["state"] == "applied"
    positions = {b["position"] for b in current["bands"].values()}
    title = ("이동평균 근처 매수 대기" if applied else "이동평균 대기 범위 상단 이탈" if positions == {"above"}
             else "이동평균 대기 범위 하단 이탈" if positions == {"below"} else "이동평균 매수 대기 조건 해제")
    price = price_money(current["price"], current["currency"])
    quote = "현재가 " + price
    if prior and level in prior["bands"]:
        quote = "이전 알림 " + price_money(prior["price"], prior["currency"]) + " → " + quote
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
                row += " (이전 " + prior_range + ")"
        band_rows[name] = row
    periods = "·".join(str(current["bands"][name]["days"]) for name in bands_by_period)
    lead = ("현재가가 대기 범위 안에 있어 신규 매수 검토를 미룹니다." if applied
            else "새 시세가 " + periods + "일 평균의 대기 범위를 모두 벗어나 매수 대기 조건이 해제됐습니다.")
    reason = ("이전 알림과 비교해 매수 대기 조건이 다시 적용됐습니다." if applied
              else "이전 알림에 적용된 매수 대기 조건이 이번 시세에서 해제됐습니다.")
    if not prior:
        reason = "이번 시세에서 매수 대기 조건을 확인했습니다. 이전 대기 상태를 비교할 기록은 없습니다."
    impact = "이 규칙은 고평가·저평가를 판단하지 않습니다. 신규 매수를 검토하려면 가격 회복을 뒷받침하는 별도 근거가 필요합니다."
    check = ("새 시세에서도 범위 안에 있는지 확인합니다." if applied else
             "다음 시세가 어느 범위 안으로 돌아오는지, 별도의 가격 회복 근거가 확인되는지 봅니다.")
    rule = "이동평균 근처 매수 대기: 현재가가 어느 한 이동평균의 범위 안에 있으면 대기하고, 모든 범위를 벗어나면 해제합니다."
    return {"title": title, "lead": lead, "reason": reason, "rows": [rule, quote, *band_rows.values()], "impact": impact, "check": check,
            "sourceTime": clock(current["sourceAsOf"])}
