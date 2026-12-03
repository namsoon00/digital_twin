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
    title = "매수 대기 조건 확인" if applied else "매수 대기 조건 해제"
    price = price_money(current["price"], current["currency"])
    quote = "현재가 " + price
    if prior and level in prior["bands"]:
        quote = "이전 알림 " + price_money(prior["price"], prior["currency"]) + " → " + quote
    bands_by_period = sorted(current["bands"], key=lambda name: current["bands"][name]["days"])
    if applied:
        shown = [level]
        quote += " · " + str(band["days"]) + "일 평균 대비 " + decimal(band["distance"], signed=True) + "%"
    else:
        shown = bands_by_period
    band_rows = {}
    for name in bands_by_period:
        current_range = _band_text(current, name)
        row = current_range + " · " + POSITION_LABEL[current["bands"][name]["position"]]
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
    impact = "신규 매수를 검토하려면 가격 회복을 뒷받침하는 별도 근거가 필요합니다."
    check = ("새 시세에서도 범위 안에 있는지 확인합니다." if applied else
             "새 시세에서 범위 밖 상태와 회복 근거가 이어지는지 확인합니다.")
    return {"title": title, "lead": lead, "reason": reason, "rows": [quote, *(band_rows[name] for name in shown)], "impact": impact, "check": check,
            "otherBands": [band_rows[name] for name in bands_by_period if name not in shown],
            "sourceTime": clock(current["sourceAsOf"])}
