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
    where = POSITION_LABEL[band["position"]]
    price = price_money(current["price"], current["currency"])
    rows = [_band_text(current, level) + " · " + where,
            "현재가 " + price + " · " + str(band["days"]) + "일 평균 대비 " + decimal(band["distance"], signed=True) + "%"]
    if prior and level in prior["bands"]:
        prior_range, current_range = _band_text(prior, level), _band_text(current, level)
        if prior_range != current_range:
            rows[0] = "이전 알림 " + prior_range + " → 이번 " + current_range + " · " + where
        rows[1] = "이전 알림 " + price_money(prior["price"], prior["currency"]) + " → 현재가 " + price + (
            " · " + str(band["days"]) + "일 평균 대비 " + decimal(band["distance"], signed=True) + "%")
    bands_by_period = sorted(current["bands"].items(), key=lambda item: item[1]["days"])
    periods = "·".join(str(value["days"]) for _, value in bands_by_period)
    lead = ("현재가가 대기 범위 안에 들어 신규 매수 검토를 미룹니다." if applied
            else "새 시세가 " + periods + "일 평균의 대기 범위를 모두 벗어나 매수 대기 조건이 해제됐습니다.")
    impact = "신규 매수를 검토하려면 가격 회복을 뒷받침하는 별도 근거가 필요합니다."
    check = ("새 시세에서도 범위 안에 있는지 확인합니다." if applied else
             "새 시세에서 범위 밖 상태와 회복 근거가 이어지는지 확인합니다.")
    return {"title": title, "lead": lead, "rows": rows, "impact": impact, "check": check,
            "otherBands": [_band_text(current, name) + " · " + POSITION_LABEL[value["position"]]
                           for name, value in bands_by_period if name != level],
            "sourceTime": clock(current["sourceAsOf"])}
