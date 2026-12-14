import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from digital_twin.modules.market_data.domain.data_freshness import combine_quality
from digital_twin.modules.market_data.domain.market_data import known_stock, number, optional_investor_net_volume, pct_distance
from digital_twin.modules.market_data.domain.trade_strength_quality import trade_strength_quality_snapshot
from digital_twin.modules.portfolio.domain.portfolio import Position, utc_now_iso
from digital_twin.modules.news_intelligence.domain.company_knowledge import merge_company_overview_rows
from digital_twin.modules.portfolio.domain.position_identity import preferred_instrument_name
from .external_signal_utils import ExternalCircuitOpen, root_api_error
from .operational_store import market_quote_cache
from .kis_realtime_validation import has_unvalidated_websocket_stage, validated_websocket_stage
from .settings import runtime_settings


KST = timezone(timedelta(hours=9))
KIS_CACHE_PROVIDER = "kis"
KIS_CACHE_ACCOUNT_ID = "__market_signals__"
PRICE_PATH = "/uapi/domestic-stock/v1/quotations/inquire-price"
CCNL_PATH = "/uapi/domestic-stock/v1/quotations/inquire-ccnl"
INVESTOR_PATH = "/uapi/domestic-stock/v1/quotations/inquire-investor"
INVESTOR_ESTIMATE_PATH = "/uapi/domestic-stock/v1/quotations/investor-trend-estimate"
INVESTOR_ESTIMATE_TR_ID = "HHPTJ04160200"
ORDERBOOK_PATH = "/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn"
ESTIMATE_PERFORM_PATH = "/uapi/domestic-stock/v1/quotations/estimate-perform"
ESTIMATE_PERFORM_TR_ID = "HHKST668300C0"
INVEST_OPINION_PATH = "/uapi/domestic-stock/v1/quotations/invest-opinion"
INVEST_OPINION_TR_ID = "FHKST663300C0"
KIS_FUNDAMENTAL_NORMALIZATION_VERSION = "kis-fundamental-v2"
DETAIL_SIGNAL_KEYS = [
    "tradeStrength",
    "buyVolume",
    "sellVolume",
    "foreignBuyVolume",
    "foreignSellVolume",
    "foreignNetVolume",
    "foreignNetAmount",
    "institutionBuyVolume",
    "institutionSellVolume",
    "institutionNetVolume",
    "institutionNetAmount",
    "individualBuyVolume",
    "individualSellVolume",
    "individualNetVolume",
    "individualNetAmount",
    "orderbookBidVolume",
    "orderbookAskVolume",
    "bidAskImbalance",
]
INVESTOR_SIGNAL_KEYS = [
    "foreignBuyVolume",
    "foreignSellVolume",
    "foreignNetVolume",
    "foreignNetAmount",
    "institutionBuyVolume",
    "institutionSellVolume",
    "institutionNetVolume",
    "institutionNetAmount",
    "individualBuyVolume",
    "individualSellVolume",
    "individualNetVolume",
    "individualNetAmount",
]
MICROSTRUCTURE_SIGNAL_KEYS = [
    "tradeStrength",
    "buyVolume",
    "sellVolume",
    "orderbookBidVolume",
    "orderbookAskVolume",
    "bidAskImbalance",
    *INVESTOR_SIGNAL_KEYS,
]
INVESTOR_RAW_KEYS = [
    "frgn_shnu_vol",
    "frgn_seln_vol",
    "frgn_ntby_qty",
    "frgn_ntby_tr_pbmn",
    "orgn_shnu_vol",
    "orgn_seln_vol",
    "orgn_ntby_qty",
    "orgn_ntby_tr_pbmn",
    "prsn_shnu_vol",
    "prsn_seln_vol",
    "prsn_ntby_qty",
    "prsn_ntby_tr_pbmn",
]
INVESTOR_ESTIMATE_RAW_KEYS = [
    "frgn_fake_ntby_qty",
    "orgn_fake_ntby_qty",
    "sum_fake_ntby_qty",
]
# KIS documents these as manually accumulated intraday estimates, not ticks.
# The code in bsop_hour_gb identifies the provider's scheduled input slot.
INVESTOR_ESTIMATE_SLOTS = {
    "1": (9, 30),
    "2": (10, 0),
    "3": (11, 20),
    "4": (13, 20),
    "5": (14, 30),
}
INVESTOR_DELAYED_LABEL = "KIS 투자자 수급 지연 가능"
INVESTOR_DELAYED_REASON = "KIS 투자자별 수급이 캐시·반복값·노후값으로 판정되어 실시간 근거로 쓰지 않습니다."
INVESTOR_REST_REFERENCE_REASON = "KIS 투자자별 수급은 REST 조회값이라 실시간 체결 근거는 아니지만 판단 참고 근거로 반영합니다."
INVESTOR_ESTIMATE_REASON = "KIS 장중 외국인·기관 수급은 실시간 체결값이 아니라 공식 시각에 갱신되는 추정 가집계입니다. 추정 여부와 제공 기준시각을 함께 반영합니다."
INVESTOR_FINAL_REASON = "KIS 투자자별 수급 확정값은 장 종료 후 제공되는 당일 집계입니다."

JsonFetcher = Callable[[str, str, Dict[str, str], Optional[Dict[str, object]], Optional[Dict[str, str]], int], Dict[str, object]]


def kis_http_json(
    method: str,
    url: str,
    headers: Dict[str, str],
    body: Optional[Dict[str, object]] = None,
    query: Optional[Dict[str, str]] = None,
    timeout: int = 12,
) -> Dict[str, object]:
    target = url
    if query:
        target += "?" + urllib.parse.urlencode(query)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(target, data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def http_error_text(error: Exception) -> str:
    if isinstance(error, KISAPIError):
        return error.message
    if isinstance(error, urllib.error.HTTPError):
        reason = str(error.reason or "").strip()
        return "HTTP " + str(error.code) + (" " + reason if reason else "")
    if isinstance(error, urllib.error.URLError):
        return "URL error " + str(error.reason or error)[:120]
    return str(error or type(error).__name__)[:120]


def retryable_http_error(error: Exception) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return int(error.code or 0) in {408, 409, 425, 429, 500, 502, 503, 504}
    return isinstance(error, (urllib.error.URLError, TimeoutError, OSError))


def parse_iso(value: object):
    try:
        return datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def clean_symbol(symbol: object) -> str:
    text = str(symbol or "").upper().strip()
    if text.startswith("A") and text[1:].isdigit() and len(text[1:]) == 6:
        return text[1:]
    if text.isdigit() and len(text) <= 6:
        return text.zfill(6)
    return text


def is_kr_equity_symbol(position: Position) -> bool:
    symbol = clean_symbol(position.symbol)
    if not (symbol.isdigit() and len(symbol) == 6):
        return False
    market = str(position.market or "").upper()
    currency = str(position.currency or "").upper()
    return not market or market in {"KR", "KOSPI", "KOSDAQ", "KONEX"} or currency == "KRW"


def optional_number(payload: Dict[str, object], keys: Iterable[str]):
    for key in keys:
        if key in payload and payload.get(key) not in (None, ""):
            return number(payload.get(key))
    return None


def has_raw_value(payload: Dict[str, object], keys: Iterable[str]) -> bool:
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value).strip() != "":
            return True
    return False


def kst_business_date_iso(value: object, time_value: object = "") -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) < 8:
        return ""
    date = digits[:8]
    time_digits = "".join(ch for ch in str(time_value or "").strip() if ch.isdigit())
    if len(time_digits) >= 6:
        hhmmss = time_digits[:6]
    else:
        hhmmss = "000000"
    return (
        date[:4]
        + "-"
        + date[4:6]
        + "-"
        + date[6:8]
        + "T"
        + hhmmss[:2]
        + ":"
        + hhmmss[2:4]
        + ":"
        + hhmmss[4:6]
        + "+09:00"
    )


def kst_iso_at(now: datetime, hour: int, minute: int) -> str:
    local = now.astimezone(KST).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return local.isoformat()


def investor_estimate_slot(now: datetime) -> Tuple[str, str]:
    local = now.astimezone(KST)
    current_minutes = local.hour * 60 + local.minute
    available = [
        (code, hour, minute)
        for code, (hour, minute) in INVESTOR_ESTIMATE_SLOTS.items()
        if hour * 60 + minute <= current_minutes
    ]
    if not available:
        return "", ""
    code, hour, minute = available[-1]
    return code, f"{hour:02d}:{minute:02d}"


def next_investor_estimate_at(now: datetime, slot_code: str = "") -> str:
    local = now.astimezone(KST)
    current_minutes = local.hour * 60 + local.minute
    for code, (hour, minute) in INVESTOR_ESTIMATE_SLOTS.items():
        if int(code) > int(slot_code or 0) and hour * 60 + minute > current_minutes:
            return kst_iso_at(now, hour, minute)
    return kst_iso_at(now, 15, 30)


def investor_estimate_valid_until(now: datetime, slot_code: str) -> str:
    next_at = parse_iso(next_investor_estimate_at(now, slot_code))
    if not next_at:
        return ""
    return (next_at + timedelta(minutes=10)).isoformat()


def investor_participant_status(
    fields: Iterable[str],
    status: str,
    measurement_type: str,
    measurement_metadata: Dict[str, object] = None,
) -> Dict[str, str]:
    observed = {str(field) for field in fields or []}
    measurement_metadata = measurement_metadata or {}
    result = {
        "foreign": "available" if "foreignNetVolume" in observed else "missing",
        "institution": "available" if "institutionNetVolume" in observed else "missing",
        "individual": "available" if "individualNetVolume" in observed else "missing",
    }
    normalized_status = str(status or "missing").strip().lower()
    if str(measurement_type or "") == "intraday-estimate" and not str(
        measurement_metadata.get("providerExpectedUpdateCode") or ""
    ):
        return {
            "foreign": "not-yet-published",
            "institution": "not-yet-published",
            "individual": "not-yet-published",
        }
    if normalized_status in {"stale", "stale-at-dispatch"}:
        return {
            party: "stale" if party_status == "available" else "missing"
            for party, party_status in result.items()
        }
    if normalized_status not in {"available", "partial"}:
        return {party: normalized_status for party in result}
    if str(measurement_type or "") == "intraday-estimate":
        # The estimate feed never publishes individual flow intraday. Its
        # first institution estimate is the 10:00 provider slot.
        result["individual"] = "not-yet-published"
        selected_code = str(measurement_metadata.get("providerUpdateCode") or "")
        expected_code = str(measurement_metadata.get("providerExpectedUpdateCode") or "")
        if result["foreign"] != "available" and not expected_code:
            result["foreign"] = "not-yet-published"
        if result["institution"] != "available" and (not selected_code or selected_code == "1"):
            result["institution"] = "not-yet-published"
    return result


def investor_final_valid_until(now: datetime) -> str:
    local = now.astimezone(KST) + timedelta(days=1)
    return local.replace(hour=8, minute=59, second=59, microsecond=0).isoformat()


def source_as_of_matches_kst_date(source_as_of: object, now: datetime) -> bool:
    parsed = parse_iso(source_as_of)
    if not parsed:
        return False
    return parsed.astimezone(KST).date() == now.astimezone(KST).date()


def investor_estimate_selection(items: List[Dict[str, object]], now: datetime) -> Tuple[Dict[str, object], Dict[str, object]]:
    expected_code, expected_slot = investor_estimate_slot(now)
    metadata: Dict[str, object] = {
        "measurementType": "intraday-estimate",
        "isEstimate": True,
        "providerExpectedUpdateCode": expected_code,
        "providerExpectedUpdateSlot": expected_slot,
    }
    if not expected_code:
        metadata["nextProviderUpdateAt"] = kst_iso_at(now, 9, 30)
        return {}, metadata

    candidates = []
    for item in items or []:
        if not isinstance(item, dict) or not has_raw_value(item, INVESTOR_ESTIMATE_RAW_KEYS):
            continue
        code = str(item.get("bsop_hour_gb") or "").strip()
        if code not in INVESTOR_ESTIMATE_SLOTS or int(code) > int(expected_code):
            continue
        candidates.append((int(code), item))
    if not candidates:
        metadata["providerUpdateCurrent"] = False
        metadata["nextProviderUpdateAt"] = (now + timedelta(seconds=60)).isoformat()
        return {}, metadata

    selected_code_number, selected = max(candidates, key=lambda item: item[0])
    selected_code = str(selected_code_number)
    hour, minute = INVESTOR_ESTIMATE_SLOTS[selected_code]
    selected_slot = f"{hour:02d}:{minute:02d}"
    metadata.update({
        "providerUpdateCode": selected_code,
        "providerUpdateSlot": selected_slot,
        "sourceAsOf": kst_iso_at(now, hour, minute),
        "sourceTimestampState": "provider-scheduled-estimate",
        "nextProviderUpdateAt": next_investor_estimate_at(now, selected_code),
        "providerUpdateCurrent": selected_code == expected_code,
    })
    if selected_code != expected_code:
        metadata["nextProviderUpdateAt"] = (now + timedelta(seconds=60)).isoformat()
    metadata["validUntil"] = investor_estimate_valid_until(now, selected_code)
    normalized = {
        "foreignNetVolume": optional_number(selected, ["frgn_fake_ntby_qty"]),
    }
    # KIS publishes the first foreign estimate at 09:30, while the first
    # institution estimate is scheduled for 10:00. A zero in slot 1 is not
    # evidence of balanced institution flow, so leave that fact unobserved.
    if selected_code != "1":
        normalized["institutionNetVolume"] = optional_number(selected, ["orgn_fake_ntby_qty"])
    return normalized, metadata


def stage_source_as_of(stage: str, raw_payload, fetched_at: str) -> Tuple[str, str]:
    if stage != "investor":
        # KIS REST quote/ccnl/orderbook responses do not reliably expose one
        # exchange-issued timestamp in every response shape. Keep the fetch
        # clock, but never describe it as a provider event timestamp.
        return fetched_at, "queried-at-fallback"
    rows = raw_payload if isinstance(raw_payload, list) else [raw_payload] if isinstance(raw_payload, dict) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        source_as_of = kst_business_date_iso(
            row.get("stck_bsop_date") or row.get("bsop_date"),
            row.get("stck_bsop_hour") or row.get("bsop_hour"),
        )
        if source_as_of:
            if source_as_of.endswith("00:00:00+09:00"):
                return source_as_of, "business-date-only"
            return source_as_of, "provider-timestamp"
    return fetched_at, "queried-at-fallback"


def merge_if_present(target: Dict[str, object], source: Dict[str, object]) -> Dict[str, object]:
    for key, value in source.items():
        if value not in (None, ""):
            target[key] = value
    return target


def merge_observation_rows(*values: object) -> List[Dict[str, object]]:
    result: List[Dict[str, object]] = []
    seen = set()
    for value in values:
        for item in value if isinstance(value, list) else []:
            if not isinstance(item, dict):
                continue
            key = (
                str(item.get("observationId") or item.get("evidenceId") or ""),
                str(item.get("provider") or ""),
                str(item.get("period") or item.get("asOf") or ""),
                number(item.get("base") or item.get("value") or item.get("eps") or item.get("per")),
            )
            if key in seen:
                continue
            seen.add(key)
            result.append(dict(item))
    return result


def append_source(existing: str, addition: str) -> str:
    base = str(existing or "").strip()
    extra = str(addition or "").strip()
    if not extra:
        return base
    if not base:
        return extra
    if extra in base:
        return base
    return base + " + " + extra


def append_message(existing: str, addition: str) -> str:
    base = str(existing or "").strip()
    extra = str(addition or "").strip()
    if not extra:
        return base
    if not base:
        return extra
    if extra in base:
        return base
    return base + " " + extra


def stage_coverage(
    stage: str,
    raw_payload,
    normalized: Dict[str, object],
    keys: Iterable[str],
    fetched_at: str = "",
    source_as_of: str = "",
    session: Dict[str, object] = None,
    real_time: bool = False,
    transport: str = "rest",
    source_timestamp_state: str = "",
    ai_usable_as_strong_evidence: Optional[bool] = None,
    measurement_type: str = "",
    measurement_metadata: Dict[str, object] = None,
) -> Dict[str, object]:
    session = session or {}
    measurement_metadata = measurement_metadata or {}
    fields = sorted([
        key
        for key in keys
        if key in normalized and normalized.get(key) not in (None, "")
    ])
    non_zero_fields = sorted([key for key in fields if number(normalized.get(key))])
    if fields:
        status = "available"
    elif raw_payload is None:
        status = "missing"
    else:
        status = "empty"
    payload = {
        "stage": stage,
        "status": status,
        "fields": fields,
        "observedFields": fields,
        "nonZeroFields": non_zero_fields,
    }
    if fetched_at:
        payload["fetchedAt"] = fetched_at
    if source_as_of:
        payload["sourceAsOf"] = source_as_of
    payload["transport"] = str(transport or "rest")
    if source_timestamp_state:
        payload["sourceTimestampState"] = str(source_timestamp_state)
    if ai_usable_as_strong_evidence is not None:
        payload["aiUsableAsStrongEvidence"] = bool(ai_usable_as_strong_evidence)
    if measurement_type:
        payload["measurementType"] = str(measurement_type)
    for key in [
        "isEstimate",
        "providerUpdateCode",
        "providerUpdateSlot",
        "providerExpectedUpdateCode",
        "providerExpectedUpdateSlot",
        "providerUpdateCurrent",
        "nextProviderUpdateAt",
        "validUntil",
        "amountUnit",
        "sourceAmountUnit",
        "amountNormalizationVersion",
    ]:
        if measurement_metadata.get(key) not in (None, ""):
            payload[key] = measurement_metadata.get(key)
    if payload["status"] == "available":
        if stage == "investor" and ai_usable_as_strong_evidence is False:
            payload["freshnessStatus"] = "reference-only"
        elif real_time:
            payload["freshnessStatus"] = "realtime"
        elif session and session.get("regular") is False:
            # A REST response can be freshly fetched after the close while its
            # economic value is still the prior regular-session close. Never
            # present that distinction as a near-live intraday observation.
            payload["freshnessStatus"] = "last-close"
            payload["cadence"] = "market-close-reference"
            payload["latencyStatus"] = "market-closed-reference"
            payload["latencyLabel"] = "장 마감 기준값"
            payload["latencyReason"] = "KIS REST 응답은 방금 조회했지만 정규장 외 시간이라 장중 실시간 시세가 아닌 최근 마감 기준값입니다."
        else:
            payload["freshnessStatus"] = "near-live"
    if stage in {"ccnl", "orderbook"} and payload["status"] == "available":
        regular_session = bool(session and session.get("regular"))
        payload["realTime"] = bool(real_time)
        payload["judgementEvidenceUsable"] = regular_session
        if not regular_session:
            payload["aiUsableAsStrongEvidence"] = False
    if session:
        payload["marketSession"] = str(session.get("key") or "")
        payload["marketSessionLabel"] = str(session.get("label") or "")
    if stage == "investor" and status == "available":
        investor_measurement = str(measurement_type or "").strip() or ("intraday-live-poll" if real_time else "rest-reference")
        payload["measurementType"] = investor_measurement
        payload["judgementEvidenceUsable"] = True
        if investor_measurement == "intraday-estimate":
            update_current = measurement_metadata.get("providerUpdateCurrent") is not False
            estimate_scope = "외국인·기관" if "institutionNetVolume" in fields else "외국인"
            payload["realTime"] = False
            payload["isEstimate"] = True
            payload["cadence"] = "scheduled-estimate"
            payload["freshnessStatus"] = "intraday-estimate" if update_current else "estimate-update-pending"
            payload["latencyStatus"] = "scheduled-batch" if update_current else "provider-update-pending"
            payload["latencyLabel"] = "KIS 장중 " + estimate_scope + " 추정 수급"
            payload["latencyReason"] = (
                INVESTOR_ESTIMATE_REASON
                if "institutionNetVolume" in fields
                else "KIS 09:30 공식 추정 구간은 외국인 수급만 제공합니다. 기관은 10:00부터, 개인은 장 마감 후 확인합니다."
            )
            payload["aiUsableAsStrongEvidence"] = False
        elif investor_measurement == "daily-final":
            payload["realTime"] = False
            payload["isEstimate"] = False
            payload["cadence"] = "daily-final"
            payload["freshnessStatus"] = "market-close-final"
            payload["latencyStatus"] = "market-close-final"
            payload["latencyLabel"] = "KIS 장 마감 투자자별 확정 수급"
            payload["latencyReason"] = INVESTOR_FINAL_REASON
            payload["aiUsableAsStrongEvidence"] = ai_usable_as_strong_evidence is not False
        elif not real_time:
            payload["realTime"] = False
            payload["cadence"] = "rest-reference"
            payload["latencyStatus"] = "delayed-or-batched"
            payload["latencyLabel"] = INVESTOR_DELAYED_LABEL
            payload["latencyReason"] = INVESTOR_REST_REFERENCE_REASON
            payload["aiUsableAsStrongEvidence"] = False
            payload["freshnessStatus"] = "reference-only"
        else:
            payload["realTime"] = True
            payload["cadence"] = "live-poll"
            payload["freshnessStatus"] = "realtime-polled"
            payload["latencyLabel"] = "KIS 장중 누적 수급 실시간 조회"
            payload["latencyReason"] = "KIS 투자자별 수급은 WebSocket 틱 데이터가 아니라 REST 장중 누적 조회값입니다. 매 주기 새로 조회하고 반복값이면 자동으로 약한 근거로 낮춥니다."
    if stage == "investor":
        payload["participantStatus"] = investor_participant_status(
            fields,
            status,
            str(payload.get("measurementType") or measurement_type or ""),
            measurement_metadata,
        )
        payload["notYetPublishedFields"] = [
            {
                "foreign": "foreignNetVolume",
                "institution": "institutionNetVolume",
                "individual": "individualNetVolume",
            }[party]
            for party, party_status in payload["participantStatus"].items()
            if party_status == "not-yet-published"
        ]
    return payload


def apply_trade_strength_quality(
    signal: Dict[str, object],
    coverage: Dict[str, object],
    previous_coverage: Dict[str, object] = None,
    changed_since_previous: Optional[bool] = None,
    stale_repeat_count: int = 3,
) -> Dict[str, object]:
    if not isinstance(coverage, dict):
        return coverage
    ccnl = coverage.get("ccnl") if isinstance(coverage.get("ccnl"), dict) else {}
    if not ccnl:
        return coverage
    previous_ccnl = (
        previous_coverage.get("ccnl")
        if isinstance(previous_coverage, dict) and isinstance(previous_coverage.get("ccnl"), dict)
        else {}
    )
    next_ccnl = dict(ccnl)
    next_ccnl.update(trade_strength_quality_snapshot(
        trade_strength=signal.get("tradeStrength"),
        coverage=next_ccnl,
        observed_at=next_ccnl.get("fetchedAt") or signal.get("updatedAt"),
        buy_volume=signal.get("buyVolume"),
        sell_volume=signal.get("sellVolume"),
        cumulative_volume=signal.get("volume"),
        changed_since_previous=changed_since_previous,
        previous_coverage=previous_ccnl,
        stale_repeat_count=stale_repeat_count,
    ))
    result = dict(coverage)
    result["ccnl"] = next_ccnl
    return result


def unavailable_stage_coverage(stage: str, session: Dict[str, object]) -> Dict[str, object]:
    payload = {
        "stage": stage,
        "status": "unavailable",
        "fields": [],
        "observedFields": [],
        "nonZeroFields": [],
        "transport": "rest",
        "freshnessStatus": "unavailable",
        "aiUsableAsStrongEvidence": False,
        "reason": str(session.get("reason") or "정규장 시작 전이라 장중 수급 신호를 사용하지 않습니다."),
        "marketSession": str(session.get("key") or ""),
        "marketSessionLabel": str(session.get("label") or ""),
    }
    if stage == "investor":
        pre_open = str(session.get("key") or "") == "pre_open"
        participant_status = "not-yet-published" if pre_open else "unavailable"
        payload["participantStatus"] = {
            "foreign": participant_status,
            "institution": participant_status,
            "individual": participant_status,
        }
        payload["notYetPublishedFields"] = (
            ["foreignNetVolume", "institutionNetVolume", "individualNetVolume"]
            if pre_open else []
        )
    return payload


def coverage_has_fields(coverage: Dict[str, object], stage: str, keys: Iterable[str]) -> bool:
    item = coverage.get(stage) if isinstance(coverage, dict) else {}
    if isinstance(item, dict):
        status = str(item.get("status") or "").strip()
        if status and status != "available":
            return False
    fields = item.get("fields") if isinstance(item, dict) else []
    return any(key in set(str(field) for field in fields or []) for key in keys)


def price_stage_is_reference(signal: Dict[str, object]) -> bool:
    """Return whether KIS supplied a last-close price rather than a live quote."""
    coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else {}
    price = coverage.get("price") if isinstance(coverage, dict) and isinstance(coverage.get("price"), dict) else {}
    execution = coverage.get("ccnl") or {}
    if "currentPrice" in (execution.get("fields") or []) and execution.get("transport") == "websocket":
        price = execution
    if not price:
        return False
    freshness = str(price.get("freshnessStatus") or "").strip().lower()
    cadence = str(price.get("cadence") or "").strip().lower()
    latency = str(price.get("latencyStatus") or "").strip().lower()
    return (
        freshness in {"last-close", "reference", "cached", "stale"}
        or cadence in {"market-close-reference", "rest-reference"}
        or latency in {"market-closed-reference", "last-close"}
    )


def selected_price_provenance(position: Position) -> Dict[str, object]:
    """Preserve the proven price, including across repeated mixed-field merges."""
    quality = position.data_quality
    for name in ("selectedPrice", "ccnl"):
        proof = (position.market_signal_coverage or {}).get(name) or {}
        if (quality == "mixed" and proof.get("dataQuality") == "actual"
                and proof.get("sourceTimestampState") == position.source_timestamp_state
                and parse_iso(proof.get("sourceAsOf")) == parse_iso(position.source_as_of)
                and number((proof.get("values") or {}).get("currentPrice")) == position.current_price):
            quality = "actual"
    return {"dataQuality": quality, "sourceAsOf": position.source_as_of,
            "sourceTimestampState": position.source_timestamp_state,
            "values": {"currentPrice": position.current_price}}


def keep_fresh_position_quote(position: Position, signal: Dict[str, object]) -> bool:
    """Prefer the account quote unless KIS has a genuine WebSocket price tick."""
    if not position.current_price:
        return False
    # A closing reference must never replace an observed trade, even when the
    # trade has aged while waiting for the next extended-session tick.
    if (price_stage_is_reference(signal)
            and position.source_timestamp_state in {"provider", "exchange", "provider-timestamp", "provider-execution"}
            and position.freshness_status not in {"last-close", "reference"}):
        return True
    execution = (signal.get("marketSignalCoverage") or {}).get("ccnl") or {}
    incoming_clock = parse_iso(execution.get("sourceAsOf"))
    current_clock = parse_iso(position.source_as_of)
    received_clock = parse_iso(execution.get("fetchedAt"))
    if ("currentPrice" in (execution.get("fields") or [])
            and (execution.get("transport") == "websocket" or execution.get("cadence") == "websocket")
            and not (execution.get("sourceTimestampState") == "provider-execution"
                     and incoming_clock and received_clock and incoming_clock <= received_clock)
            and current_clock and position.source_timestamp_state in {"provider", "exchange", "provider-timestamp", "provider-execution"}
            and selected_price_provenance(position)["dataQuality"] in {"actual", "live", "real"}):
        return True
    if incoming_clock and current_clock and incoming_clock < current_clock:
        return True
    freshness = str(position.freshness_status or "").strip().lower()
    account_quote_is_fresh = bool(position.real_time) or freshness in {"fresh", "realtime", "live"}
    if not account_quote_is_fresh:
        return False
    coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else {}
    ccnl = coverage.get("ccnl") if isinstance(coverage, dict) and isinstance(coverage.get("ccnl"), dict) else {}
    fields = {str(field) for field in ccnl.get("fields") or []}
    websocket_price = (
        str(ccnl.get("status") or "") == "available"
        and "currentPrice" in fields
        and (str(ccnl.get("cadence") or "") == "websocket" or str(ccnl.get("transport") or "") == "websocket")
        and ccnl.get("realTime") is not False
        and str(ccnl.get("freshnessStatus") or "").strip().lower() == "realtime"
    )
    return not websocket_price


def fresh_websocket_stage(payload: Dict[str, object], stage: str, max_age_seconds: int) -> bool:
    if not validated_websocket_stage(payload, stage):
        return False
    coverage = payload.get("marketSignalCoverage") if isinstance(payload.get("marketSignalCoverage"), dict) else {}
    item = coverage.get(stage) if isinstance(coverage, dict) and isinstance(coverage.get(stage), dict) else {}
    if not item or str(item.get("status") or "") != "available":
        return False
    if str(item.get("cadence") or "") != "websocket" and str(item.get("transport") or "") != "websocket":
        return False
    fetched_at = parse_iso(item.get("fetchedAt") or item.get("sourceAsOf") or payload.get("updatedAt"))
    if not fetched_at:
        return False
    return datetime.now(timezone.utc) - fetched_at <= timedelta(seconds=max(1, int(max_age_seconds or 1)))


def merge_fresh_websocket_stages(
    signal: Dict[str, object],
    cached: Dict[str, object],
    max_age_seconds: int,
) -> Dict[str, object]:
    if not signal or not cached:
        return signal
    merged = dict(signal)
    coverage = dict(merged.get("marketSignalCoverage") or {}) if isinstance(merged.get("marketSignalCoverage"), dict) else {}
    cached_coverage = cached.get("marketSignalCoverage") if isinstance(cached.get("marketSignalCoverage"), dict) else {}
    stage_keys = {
        "ccnl": ["currentPrice", "changeRate", "volume", "volumeRatio", "tradingValue", "tradeStrength", "buyVolume", "sellVolume"],
        "orderbook": ["orderbookBidVolume", "orderbookAskVolume", "bidAskImbalance"],
    }
    used = []
    for stage, keys in stage_keys.items():
        if not fresh_websocket_stage(cached, stage, max_age_seconds):
            continue
        for key in keys:
            value = (cached_coverage[stage].get("values") or {}).get(key)
            if value not in (None, ""):
                merged[key] = value
        if isinstance(cached_coverage.get(stage), dict):
            coverage[stage] = dict(cached_coverage.get(stage) or {})
        if stage == "ccnl" and (cached_coverage[stage].get("values") or {}).get("volumeRatio") is not None:
            coverage["volume"] = dict(cached_coverage.get("volume") or {})
        used.append(stage)
    if used:
        merged["marketSignalCoverage"] = coverage
        merged["quoteSource"] = append_source(merged.get("quoteSource"), "KIS WebSocket")
        merged["quoteStatus"] = "KIS 실시간 체결·호가 반영"
        merged["quoteMessage"] = append_message(
            merged.get("quoteMessage"),
            "신선한 KIS WebSocket 체결·호가를 REST 투자자 수급 참고값과 병합했습니다.",
        )
    return merged


def investor_stage_values_reliable(coverage: Dict[str, object]) -> bool:
    item = coverage.get("investor") if isinstance(coverage, dict) else {}
    if not isinstance(item, dict) or not item:
        return True
    status = str(item.get("status") or "").strip()
    latency_status = str(item.get("latencyStatus") or "").strip()
    if status in {"stale", "unknown", "unavailable", "missing", "empty", "error"}:
        return False
    measurement_type = str(item.get("measurementType") or "").strip()
    if measurement_type == "intraday-estimate":
        return (
            status == "available"
            and item.get("judgementEvidenceUsable") is not False
            and item.get("providerUpdateCurrent") is not False
        )
    if measurement_type == "daily-final":
        return status == "available" and item.get("judgementEvidenceUsable") is not False
    if item.get("aiUsableAsStrongEvidence") is False:
        return False
    if int(number(item.get("unchangedCount")) or 0) > 0:
        return False
    if item.get("realTime") is False or latency_status or str(item.get("cadence") or "") == "stale-repeat":
        return False
    return True


def investor_stage_values_usable_for_judgement(coverage: Dict[str, object]) -> bool:
    item = coverage.get("investor") if isinstance(coverage, dict) else {}
    if not isinstance(item, dict) or not item:
        return True
    status = str(item.get("status") or "").strip()
    if status in {"stale", "unknown", "unavailable", "missing", "empty", "error"}:
        return False
    if status == "available" and item.get("judgementEvidenceUsable") is not False:
        return True
    return investor_stage_values_reliable(coverage)


def remove_unreliable_investor_values(signal: Dict[str, object], strip_values: bool = False) -> Dict[str, object]:
    coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else {}
    investor = coverage.get("investor") if isinstance(coverage.get("investor"), dict) else {}
    if not investor or investor_stage_values_reliable(coverage):
        return signal
    if investor_stage_values_usable_for_judgement(coverage):
        reason = str(
            investor.get("latencyReason")
            or investor.get("reason")
            or INVESTOR_REST_REFERENCE_REASON
        )
        signal["quoteMessage"] = append_message(
            signal.get("quoteMessage"),
            "KIS 투자자별 수급은 실시간 체결 근거는 아니지만 판단 참고 근거로 반영했습니다. " + reason,
        )
        return signal
    if strip_values:
        for key in INVESTOR_SIGNAL_KEYS:
            signal.pop(key, None)
    reason = str(
        investor.get("latencyReason")
        or investor.get("staleReason")
        or investor.get("reason")
        or INVESTOR_DELAYED_REASON
    )
    signal["quoteMessage"] = append_message(
        signal.get("quoteMessage"),
        "KIS 투자자별 수급은 최신 실시간 값으로 확인되지 않아 수치 근거에서 제외했습니다. " + reason,
    )
    return signal


def comparable_stage_values(payload: Dict[str, object], keys: Iterable[str]) -> Dict[str, float]:
    return {
        key: number(payload.get(key))
        for key in keys
        if payload.get(key) not in (None, "") and number(payload.get(key)) is not None
    }


class KISAPIError(RuntimeError):
    def __init__(self, stage: str, error: Exception):
        self.stage = str(stage or "")
        self.original_error = root_api_error(error)
        self.http_status = int(getattr(error, "code", 0) or 0)
        if not self.http_status:
            self.http_status = int(getattr(self.original_error, "code", 0) or 0)
        self.message = "KIS " + self.stage + " 단계 실패 · " + http_error_text(self.original_error)
        super().__init__(self.message)


class KISMarketSignalProvider:
    def __init__(
        self,
        settings: Dict[str, str] = None,
        quote_cache=None,
        fetch_json: JsonFetcher = None,
        sleep: Callable[[float], None] = None,
        now_provider: Callable[[], datetime] = None,
    ):
        self.settings = settings or runtime_settings()
        self.quote_cache = quote_cache if quote_cache is not None else market_quote_cache(self.settings)
        self.fetch_json = fetch_json or kis_http_json
        self.sleep = sleep or time.sleep
        self.now_provider = now_provider or (lambda: datetime.now(timezone.utc))
        self.base_url = str(self.settings.get("kisBaseUrl") or "").rstrip("/")
        self.app_key = str(self.settings.get("kisAppKey") or "").strip()
        self.app_secret = str(self.settings.get("kisAppSecret") or "").strip()
        self.token = ""
        self.last_request_monotonic = 0.0
        self.consecutive_failures = 0
        self.circuit_open_until: Optional[datetime] = None
        self.fundamental_refresh_count = 0
        self.fundamental_consecutive_failures = 0
        self.fundamental_circuit_open_until: Optional[datetime] = None
        self.fundamental_failure_counts: Dict[str, int] = {}
        self.fundamental_circuit_open_by_stage: Dict[str, datetime] = {}
        self.diagnostics: Dict[str, object] = {
            "enabled": self.enabled(),
            "configured": self.configured(),
            "symbols": [],
            "live": 0,
            "cached": 0,
            "skipped": 0,
            "failures": [],
            "circuitOpen": False,
        }

    def diagnostics_payload(self) -> Dict[str, object]:
        return {"kis": dict(self.diagnostics)}

    def enabled(self) -> bool:
        value = str(self.settings.get("kisMarketSignalsEnabled") or "1").strip().lower()
        return value not in {"0", "false", "no", "off", "disabled"}

    def configured(self) -> bool:
        return bool(self.base_url and self.app_key and self.app_secret)

    def int_setting(self, key: str, fallback: int, minimum: int = 0, maximum: int = 100000) -> int:
        try:
            parsed = int(float(str(self.settings.get(key) or "").strip()))
        except ValueError:
            parsed = fallback
        return max(minimum, min(maximum, parsed))

    def float_setting(self, key: str, fallback: float, minimum: float = 0.0, maximum: float = 60.0) -> float:
        try:
            parsed = float(str(self.settings.get(key) or "").strip())
        except ValueError:
            parsed = fallback
        return max(minimum, min(maximum, parsed))

    def cache_minutes(self) -> int:
        return self.int_setting("kisMarketSignalCacheMinutes", 3, 1, 1440)

    def bool_setting(self, key: str, fallback: bool = False) -> bool:
        value = self.settings.get(key)
        if value in (None, ""):
            return fallback
        return str(value).strip().lower() not in {"0", "false", "no", "off", "disabled"}

    def prefer_live_during_market_hours(self) -> bool:
        return self.bool_setting("kisMarketSignalPreferLiveDuringMarketHours", True)

    def investor_realtime_enabled(self) -> bool:
        return self.bool_setting(
            "kisInvestorIntradayEstimateEnabled",
            self.bool_setting("kisInvestorRealtimeEnabled", True),
        )

    def investor_intraday_estimate_enabled(self) -> bool:
        return self.investor_realtime_enabled()

    def live_refresh_seconds(self) -> int:
        return self.int_setting("kisMarketSignalLiveRefreshSeconds", 60, 0, 3600)

    def fundamental_estimates_enabled(self) -> bool:
        return self.bool_setting("kisFundamentalEstimatesEnabled", self.fetch_json is kis_http_json)

    def fundamental_cache_hours(self) -> int:
        return self.int_setting("kisFundamentalCacheHours", 24, 1, 24 * 30)

    def fundamental_refresh_limit(self) -> int:
        return self.int_setting("kisFundamentalRefreshSymbolsPerCycle", 2, 0, 20)

    def fundamental_timeout_seconds(self) -> int:
        return self.int_setting("kisFundamentalTimeoutSeconds", 6, 2, 12)

    def unchanged_stale_count(self) -> int:
        return self.int_setting("kisMarketSignalUnchangedStaleCount", 3, 1, 20)

    def now(self) -> datetime:
        value = self.now_provider()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    def is_kr_regular_market_hours(self) -> bool:
        return bool(self.kr_market_session().get("regular"))

    def kr_market_session(self) -> Dict[str, object]:
        now = self.now().astimezone(KST)
        if now.weekday() >= 5:
            return {
                "key": "closed",
                "label": "휴장",
                "regular": False,
                "microstructureAvailable": False,
                "reason": "국장 휴장일이라 장중 수급 신호를 사용하지 않습니다.",
            }
        minutes = now.hour * 60 + now.minute
        if minutes < 9 * 60:
            return {
                "key": "pre_open",
                "label": "장 시작 전",
                "regular": False,
                "microstructureAvailable": False,
                "reason": "정규장 시작 전이라 외국인·기관·개인 수급과 체결강도는 오늘 장중 데이터로 쓰지 않습니다.",
            }
        if minutes <= 15 * 60 + 30:
            return {
                "key": "regular",
                "label": "정규장",
                "regular": True,
                "microstructureAvailable": True,
                "reason": "정규장 장중 데이터",
            }
        return {
            "key": "post_close",
            "label": "장 마감 후",
            "regular": False,
            "microstructureAvailable": True,
            "reason": "장 마감 후 확정 또는 최신 수급 데이터",
        }

    def market_microstructure_available(self) -> bool:
        return bool(self.kr_market_session().get("microstructureAvailable"))

    def max_symbols(self) -> int:
        return self.int_setting("kisMarketSignalMaxSymbols", 20, 1, 200)

    def request_gap_seconds(self) -> float:
        return self.float_setting("kisMarketSignalGapSeconds", 0.35, 0.0, 10.0)

    def retry_attempts(self) -> int:
        return self.int_setting("externalApiRetryAttempts", 2, 1, 5)

    def circuit_failure_threshold(self) -> int:
        return self.int_setting("externalApiCircuitFailures", 2, 1, 20)

    def circuit_cooldown_minutes(self) -> int:
        return self.int_setting("externalApiCircuitCooldownMinutes", 30, 1, 1440)

    def throttle(self) -> None:
        gap = self.request_gap_seconds()
        if not gap or not self.last_request_monotonic:
            return
        elapsed = time.monotonic() - self.last_request_monotonic
        if elapsed < gap:
            self.sleep(gap - elapsed)

    def record_success(self) -> None:
        self.consecutive_failures = 0

    def record_fundamental_success(self, stage: str) -> None:
        self.fundamental_failure_counts[str(stage or "fundamental")] = 0
        self.fundamental_circuit_open_by_stage.pop(str(stage or "fundamental"), None)
        self.fundamental_consecutive_failures = max(self.fundamental_failure_counts.values(), default=0)

    def record_fundamental_failure(self, stage: str, symbol: str, error: Exception) -> None:
        failures = self.diagnostics.get("fundamentalFailures")
        if not isinstance(failures, list):
            failures = []
            self.diagnostics["fundamentalFailures"] = failures
        failures.append({
            "stage": str(stage or ""),
            "symbol": str(symbol or ""),
            "message": http_error_text(error),
        })
        del failures[:-8]
        stage_key = str(stage or "fundamental")
        self.fundamental_failure_counts[stage_key] = self.fundamental_failure_counts.get(stage_key, 0) + 1
        self.fundamental_consecutive_failures = max(self.fundamental_failure_counts.values(), default=0)
        if self.fundamental_failure_counts[stage_key] >= self.circuit_failure_threshold():
            open_until = datetime.now(timezone.utc) + timedelta(minutes=self.circuit_cooldown_minutes())
            self.fundamental_circuit_open_by_stage[stage_key] = open_until
            self.fundamental_circuit_open_until = max(self.fundamental_circuit_open_by_stage.values())
            self.diagnostics["fundamentalCircuitOpen"] = True
            self.diagnostics["fundamentalCircuitOpenUntil"] = open_until.isoformat().replace("+00:00", "Z")
            self.diagnostics["fundamentalCircuitOpenStages"] = sorted(self.fundamental_circuit_open_by_stage)

    def fundamental_circuit_open(self, stage: str = "") -> bool:
        current = datetime.now(timezone.utc)
        self.fundamental_circuit_open_by_stage = {
            key: value
            for key, value in self.fundamental_circuit_open_by_stage.items()
            if value > current
        }
        self.fundamental_circuit_open_until = max(self.fundamental_circuit_open_by_stage.values(), default=None)
        self.diagnostics["fundamentalCircuitOpen"] = bool(self.fundamental_circuit_open_by_stage)
        self.diagnostics["fundamentalCircuitOpenStages"] = sorted(self.fundamental_circuit_open_by_stage)
        self.diagnostics["fundamentalCircuitOpenUntil"] = (
            self.fundamental_circuit_open_until.isoformat().replace("+00:00", "Z")
            if self.fundamental_circuit_open_until
            else ""
        )
        if stage:
            return str(stage) in self.fundamental_circuit_open_by_stage
        return bool(self.fundamental_circuit_open_by_stage)

    def record_failure(self, stage: str, symbol: str, error: Exception) -> None:
        failures = self.diagnostics.get("failures")
        if not isinstance(failures, list):
            failures = []
            self.diagnostics["failures"] = failures
        failures.append({
            "stage": str(stage or ""),
            "symbol": str(symbol or ""),
            "message": http_error_text(error),
        })
        del failures[:-8]
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.circuit_failure_threshold():
            self.circuit_open_until = datetime.now(timezone.utc) + timedelta(minutes=self.circuit_cooldown_minutes())
            self.diagnostics["circuitOpen"] = True
            self.diagnostics["circuitOpenUntil"] = self.circuit_open_until.isoformat().replace("+00:00", "Z")

    def latest_stage_failure(self, stage: str, symbol: str) -> Dict[str, object]:
        for item in reversed(self.diagnostics.get("failures") or []):
            if not isinstance(item, dict):
                continue
            if str(item.get("stage") or "") == str(stage or "") and str(item.get("symbol") or "") == str(symbol or ""):
                return dict(item)
        return {}

    def record_circuit_skip(self, stage: str, symbol: str) -> None:
        failures = self.diagnostics.get("failures")
        if not isinstance(failures, list):
            failures = []
            self.diagnostics["failures"] = failures
        failures.append({
            "stage": str(stage or ""),
            "symbol": str(symbol or ""),
            "message": http_error_text(self.circuit_open_error()),
        })
        del failures[:-8]
        self.diagnostics["circuitOpen"] = True
        if self.circuit_open_until:
            self.diagnostics["circuitOpenUntil"] = self.circuit_open_until.isoformat().replace("+00:00", "Z")

    def circuit_open(self) -> bool:
        return bool(self.circuit_open_until and self.circuit_open_until > datetime.now(timezone.utc))

    def circuit_open_error(self) -> ExternalCircuitOpen:
        opened_until = self.circuit_open_until.isoformat().replace("+00:00", "Z") if self.circuit_open_until else ""
        return ExternalCircuitOpen("circuit open until " + opened_until if opened_until else "circuit open")

    def request(
        self,
        stage: str,
        method: str,
        path: str,
        headers: Dict[str, str],
        body: Dict[str, object] = None,
        query: Dict[str, str] = None,
        timeout: int = 12,
        attempts: int = None,
        failure_domain: str = "market",
    ) -> Dict[str, object]:
        if failure_domain == "fundamental" and self.fundamental_circuit_open(stage):
            raise KISAPIError(stage, ExternalCircuitOpen("fundamental circuit open"))
        if failure_domain != "fundamental" and self.circuit_open():
            raise KISAPIError(stage, self.circuit_open_error())
        last_error: Exception = RuntimeError("unknown error")
        request_attempts = max(1, int(attempts or self.retry_attempts()))
        for attempt in range(request_attempts):
            try:
                self.throttle()
                try:
                    payload = self.fetch_json(method, self.base_url + path, headers, body, query, timeout)
                finally:
                    self.last_request_monotonic = time.monotonic()
                if not isinstance(payload, dict):
                    raise RuntimeError("KIS 응답 형식 오류")
                if str(payload.get("rt_cd") or "0") not in {"0", ""}:
                    raise RuntimeError(str(payload.get("msg_cd") or "") + " " + str(payload.get("msg1") or "").strip())
                if failure_domain == "fundamental":
                    self.record_fundamental_success(stage)
                else:
                    self.record_success()
                return payload
            except Exception as error:  # noqa: BLE001 - adapter normalizes vendor failures.
                last_error = error
                if attempt + 1 >= request_attempts or not retryable_http_error(error):
                    break
                self.sleep(0.45 * (attempt + 1))
        raise KISAPIError(stage, last_error)

    def token_headers(self) -> Dict[str, str]:
        return {"content-type": "application/json; charset=utf-8"}

    def auth_headers(self, tr_id: str) -> Dict[str, str]:
        return {
            "content-type": "application/json; charset=utf-8",
            "authorization": "Bearer " + self.token,
            "appkey": self.app_key,
            "appsecret": self.app_secret,
            "custtype": "P",
            "tr_id": tr_id,
        }

    def fetch_access_token(self) -> str:
        if self.token:
            return self.token
        payload = self.request(
            "token",
            "POST",
            "/oauth2/tokenP",
            self.token_headers(),
            body={
                "grant_type": "client_credentials",
                "appkey": self.app_key,
                "appsecret": self.app_secret,
            },
        )
        token = str(payload.get("access_token") or "").strip()
        if not token:
            raise RuntimeError("KIS access_token이 없습니다.")
        self.token = token
        return token

    def cached_signal(self, symbol: str) -> Dict[str, object]:
        try:
            payload = self.quote_cache.load(KIS_CACHE_PROVIDER, KIS_CACHE_ACCOUNT_ID, symbol)
            return {} if has_unvalidated_websocket_stage(payload or {}) else investor_amount_cache_contract(payload)
        except Exception:
            return {}

    def is_cache_fresh(self, payload: Dict[str, object]) -> bool:
        if not payload or payload.get("investorAmountRefreshRequired"):
            return False
        updated_at = parse_iso(payload.get("updatedAt"))
        if not updated_at:
            return False
        return self.now() - updated_at < timedelta(minutes=self.cache_minutes())

    def cache_age_seconds(self, payload: Dict[str, object]) -> Optional[float]:
        updated_at = parse_iso(payload.get("updatedAt") if payload else "")
        if not updated_at:
            return None
        return max(0.0, (self.now() - updated_at).total_seconds())

    def fundamental_cache_fresh(self, payload: Dict[str, object]) -> bool:
        fundamental = payload.get("fundamentalEstimates") if isinstance(payload, dict) and isinstance(payload.get("fundamentalEstimates"), dict) else {}
        if str(fundamental.get("normalizationVersion") or "") != KIS_FUNDAMENTAL_NORMALIZATION_VERSION:
            return False
        fetched_at = parse_iso(fundamental.get("fetchedAt"))
        return bool(fetched_at and self.now() - fetched_at < timedelta(hours=self.fundamental_cache_hours()))

    def is_signal_complete(self, payload: Dict[str, object]) -> bool:
        if not payload:
            return False
        coverage = payload.get("marketSignalCoverage")
        if isinstance(coverage, dict):
            has_detail = (
                coverage_has_fields(coverage, "ccnl", ["tradeStrength", "buyVolume", "sellVolume"])
                or coverage_has_fields(coverage, "orderbook", ["orderbookBidVolume", "orderbookAskVolume", "bidAskImbalance"])
            )
            has_investor = coverage_has_fields(coverage, "investor", INVESTOR_SIGNAL_KEYS)
            return has_detail and has_investor
        has_detail = any(key in payload and payload.get(key) not in (None, "") for key in DETAIL_SIGNAL_KEYS)
        has_investor = any(key in payload and payload.get(key) not in (None, "") for key in INVESTOR_SIGNAL_KEYS)
        return has_detail and has_investor

    def should_use_cached_signal(self, payload: Dict[str, object]) -> bool:
        if not self.is_cache_fresh(payload) or not self.is_signal_complete(payload):
            return False
        if not (self.configured() and self.prefer_live_during_market_hours() and self.is_kr_regular_market_hours()):
            return True
        if self.investor_realtime_enabled():
            return False
        age_seconds = self.cache_age_seconds(payload)
        return age_seconds is not None and age_seconds <= self.live_refresh_seconds()

    def signal_for_current_session(self, payload: Dict[str, object]) -> Dict[str, object]:
        signal = dict(payload or {})
        session = self.kr_market_session()
        signal["marketSession"] = str(session.get("key") or "")
        signal["marketSessionLabel"] = str(session.get("label") or "")
        coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else {}
        coverage = dict(coverage or {})
        if session.get("regular"):
            return signal
        if session.get("microstructureAvailable"):
            for stage in ["ccnl", "orderbook", "volume"]:
                item = coverage.get(stage) if isinstance(coverage.get(stage), dict) else {}
                if not item:
                    continue
                next_item = dict(item)
                next_item.update({
                    "marketSession": str(session.get("key") or "post_close"),
                    "marketSessionLabel": str(session.get("label") or "장 마감 후"),
                    "freshnessStatus": "last-close",
                    "cadence": "market-close-reference",
                    "latencyStatus": "market-closed-reference",
                    "latencyLabel": "장 마감 기준값",
                    "latencyReason": "정규장 종료 후의 체결·호가 값은 최근 장 마감 참고값입니다.",
                    "judgementEvidenceUsable": False,
                    "aiUsableAsStrongEvidence": False,
                })
                coverage[stage] = next_item
            coverage = apply_trade_strength_quality(
                signal,
                coverage,
                stale_repeat_count=self.unchanged_stale_count(),
            )
            signal["marketSignalCoverage"] = coverage
            return signal
        for key in MICROSTRUCTURE_SIGNAL_KEYS:
            signal.pop(key, None)
        for stage in ["ccnl", "investor", "orderbook", "volume"]:
            coverage[stage] = unavailable_stage_coverage(stage, session)
        signal["marketSignalCoverage"] = coverage
        signal["quoteStatus"] = "KIS 현재가 반영"
        signal["quoteMessage"] = str(session.get("reason") or "정규장 시작 전이라 장중 수급 신호를 제외했습니다.")
        return signal

    def mark_unchanged_stage_health(self, signal: Dict[str, object], previous: Dict[str, object] = None) -> Dict[str, object]:
        if not signal or not self.is_kr_regular_market_hours():
            return signal
        coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else {}
        previous = previous if isinstance(previous, dict) else {}
        previous_coverage = previous.get("marketSignalCoverage") if isinstance(previous.get("marketSignalCoverage"), dict) else {}
        if not isinstance(coverage, dict):
            return signal
        coverage = dict(coverage)
        stage_keys = {
            "price": ["currentPrice", "volume", "tradingValue"],
            # A stable ratio can still be a fresh observation when cumulative
            # executions advance. Include volume so only a fully frozen REST
            # payload is classified as unchanged.
            "ccnl": ["tradeStrength", "buyVolume", "sellVolume", "volume"],
            "investor": INVESTOR_SIGNAL_KEYS,
            "orderbook": ["orderbookBidVolume", "orderbookAskVolume", "bidAskImbalance"],
        }
        stale_threshold = self.unchanged_stale_count()
        stage_changes: Dict[str, bool] = {}
        for stage, keys in stage_keys.items():
            item = coverage.get(stage) if isinstance(coverage.get(stage), dict) else {}
            if str(item.get("status") or "") != "available":
                continue
            current_values = comparable_stage_values(signal, keys)
            previous_values = comparable_stage_values(previous, keys)
            if not current_values or not previous_values:
                continue
            comparable_keys = set(current_values).intersection(previous_values)
            if not comparable_keys:
                continue
            unchanged = all(abs(float(current_values[key]) - float(previous_values[key])) < 0.000001 for key in comparable_keys)
            stage_changes[stage] = not unchanged
            next_item = dict(item)
            if unchanged:
                previous_item = previous_coverage.get(stage) if isinstance(previous_coverage, dict) and isinstance(previous_coverage.get(stage), dict) else {}
                unchanged_count = int(previous_item.get("unchangedCount") or 0) + 1
                next_item["unchangedCount"] = unchanged_count
                next_item["unchangedFields"] = sorted(comparable_keys)
                next_item["reason"] = "장중 이전 조회와 같은 값 " + str(unchanged_count) + "회 연속"
                if stage == "investor":
                    if str(next_item.get("measurementType") or "") == "intraday-estimate":
                        next_fields = set(next_item.get("observedFields") or next_item.get("fields") or [])
                        estimate_scope = "외국인·기관" if "institutionNetVolume" in next_fields else "외국인"
                        next_item["judgementEvidenceUsable"] = True
                        next_item["freshnessStatus"] = (
                            "intraday-estimate"
                            if next_item.get("providerUpdateCurrent") is not False
                            else "estimate-update-pending"
                        )
                        next_item["latencyStatus"] = (
                            "scheduled-batch"
                            if next_item.get("providerUpdateCurrent") is not False
                            else "provider-update-pending"
                        )
                        next_item["latencyLabel"] = "KIS 장중 " + estimate_scope + " 추정 수급"
                        next_item["latencyReason"] = (
                            INVESTOR_ESTIMATE_REASON
                            if "institutionNetVolume" in next_fields
                            else "KIS 09:30 공식 추정 구간은 외국인 수급만 제공합니다. 기관은 10:00부터, 개인은 장 마감 후 확인합니다."
                        )
                        next_item["reason"] = (
                            "KIS 공식 추정 갱신 구간 "
                            + str(next_item.get("providerUpdateSlot") or "")
                            + " 이후 같은 가집계 값입니다. 다음 공식 갱신 전까지 정상입니다."
                        )
                    else:
                        next_item["aiUsableAsStrongEvidence"] = False
                        next_item["judgementEvidenceUsable"] = True
                        next_item["freshnessStatus"] = "reference-repeat"
                        next_item["latencyStatus"] = "unchanged-repeat"
                        next_item["latencyLabel"] = INVESTOR_DELAYED_LABEL
                        next_item["latencyReason"] = "KIS 투자자별 수급은 중요한 당일 누적 수급 근거입니다. 이전 조회와 같으면 장중 신규 변화 확인에는 쓰지 않지만 보유·매매 판단에는 반영합니다."
                if stage not in {"price", "investor"} and unchanged_count >= stale_threshold:
                    next_item["status"] = "stale"
                    next_item["staleReason"] = "장중 같은 " + stage + " 값이 " + str(unchanged_count) + "회 연속 반복되어 지연 가능성이 있습니다."
            else:
                next_item["unchangedCount"] = 0
            coverage[stage] = next_item
        coverage = apply_trade_strength_quality(
            signal,
            coverage,
            previous_coverage=previous_coverage,
            changed_since_previous=stage_changes.get("ccnl"),
            stale_repeat_count=stale_threshold,
        )
        signal["marketSignalCoverage"] = coverage
        included = []
        if coverage_has_fields(coverage, "price", ["currentPrice"]):
            included.append("현재가")
        if coverage_has_fields(coverage, "ccnl", ["tradeStrength"]):
            included.append("체결강도")
        if coverage_has_fields(coverage, "ccnl", ["buyVolume", "sellVolume"]):
            included.append("방향별 체결량")
        if coverage_has_fields(coverage, "investor", INVESTOR_SIGNAL_KEYS) and investor_stage_values_usable_for_judgement(coverage):
            investor_fields = set((coverage.get("investor") or {}).get("fields") or [])
            if {"foreignNetVolume", "institutionNetVolume", "individualNetVolume"}.issubset(investor_fields):
                included.append("투자자별 수급")
            elif {"foreignNetVolume", "institutionNetVolume"}.issubset(investor_fields):
                included.append("외국인·기관 추정 수급")
            elif "foreignNetVolume" in investor_fields:
                included.append("외국인 추정 수급")
        if coverage_has_fields(coverage, "orderbook", ["orderbookBidVolume", "orderbookAskVolume"]):
            included.append("호가 잔량")
        if included:
            included_text = ", ".join(included)
            signal["quoteStatus"] = "KIS " + included_text + " 반영"
            signal["quoteMessage"] = "KIS " + included_text + "을 모델링 데이터에 반영했습니다."
        return remove_unreliable_investor_values(signal)

    def save_signal(self, symbol: str, payload: Dict[str, object]) -> None:
        try:
            self.quote_cache.save(KIS_CACHE_PROVIDER, KIS_CACHE_ACCOUNT_ID, symbol, payload)
        except Exception:
            return

    def query(self, symbol: str) -> Dict[str, str]:
        return {
            "FID_COND_MRKT_DIV_CODE": "J",
            "FID_INPUT_ISCD": symbol,
        }

    def fetch_stage(
        self,
        symbol: str,
        stage: str,
        path: str,
        tr_id: str,
        query: Dict[str, str] = None,
    ):
        if self.circuit_open():
            self.record_circuit_skip(stage, symbol)
            return None
        try:
            payload = self.request(
                stage,
                "GET",
                path,
                self.auth_headers(tr_id),
                query=query or self.query(symbol),
            )
            for key in ["output", "output1", "output2"]:
                value = payload.get(key)
                if value not in (None, "", [], {}):
                    return value
            for key in ["output", "output1", "output2"]:
                if key in payload:
                    return payload.get(key)
            return None
        except KISAPIError as error:
            self.record_failure(stage, symbol, error)
            return None

    def fetch_full_stage(
        self,
        symbol: str,
        stage: str,
        path: str,
        tr_id: str,
        query: Dict[str, str],
    ) -> Dict[str, object]:
        if self.fundamental_circuit_open(stage):
            self.diagnostics["fundamentalCircuitOpen"] = True
            return {}
        try:
            return self.request(
                stage,
                "GET",
                path,
                self.auth_headers(tr_id),
                query=query,
                timeout=self.fundamental_timeout_seconds(),
                attempts=1,
                failure_domain="fundamental",
            )
        except KISAPIError as error:
            self.record_fundamental_failure(stage, symbol, error)
            return {}

    def fetch_fundamental_estimates(self, symbol: str) -> Dict[str, object]:
        if not self.fundamental_estimates_enabled():
            return {}
        fetched_at = self.now().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        estimate_payload = self.fetch_full_stage(
            symbol,
            "fundamental-estimate",
            ESTIMATE_PERFORM_PATH,
            ESTIMATE_PERFORM_TR_ID,
            {"SHT_CD": symbol},
        )
        end_date = self.now().astimezone(KST).strftime("%Y%m%d")
        start_date = (self.now().astimezone(KST) - timedelta(days=550)).strftime("%Y%m%d")
        opinion_payload = self.fetch_full_stage(
            symbol,
            "fundamental-opinion",
            INVEST_OPINION_PATH,
            INVEST_OPINION_TR_ID,
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_COND_SCR_DIV_CODE": "16633",
                "FID_INPUT_ISCD": symbol,
                "FID_INPUT_DATE_1": start_date,
                "FID_INPUT_DATE_2": end_date,
            },
        )
        estimate = normalize_estimate_perform(symbol, estimate_payload, fetched_at, self.now())
        opinion = normalize_investment_opinions(symbol, opinion_payload, fetched_at)
        if not estimate and not opinion:
            return {}
        return {
            **estimate,
            **opinion,
            "provider": "KIS Open API",
            "source": "estimate-perform + invest-opinion",
            "normalizationVersion": KIS_FUNDAMENTAL_NORMALIZATION_VERSION,
            "fetchedAt": fetched_at,
        }

    def fundamental_estimates_for_signal(self, symbol: str, cached: Dict[str, object]) -> Dict[str, object]:
        existing = cached.get("fundamentalEstimates") if isinstance(cached, dict) and isinstance(cached.get("fundamentalEstimates"), dict) else {}
        existing_is_usable = str(existing.get("normalizationVersion") or "") == KIS_FUNDAMENTAL_NORMALIZATION_VERSION
        fallback = dict(existing) if existing_is_usable else {}
        if self.fundamental_cache_fresh(cached):
            return fallback
        if not self.fundamental_estimates_enabled() or not self.configured():
            return fallback
        if self.fundamental_refresh_count >= self.fundamental_refresh_limit():
            return fallback
        self.fundamental_refresh_count += 1
        try:
            self.fetch_access_token()
        except Exception as error:  # noqa: BLE001 - optional fundamentals must not block quote delivery.
            self.record_fundamental_failure("fundamental-token", symbol, error)
            return fallback
        refreshed = self.fetch_fundamental_estimates(symbol)
        return refreshed or fallback

    def refresh_cached_fundamental_estimates(self, symbol: str, cached: Dict[str, object]) -> Dict[str, object]:
        if not cached or self.fundamental_cache_fresh(cached):
            return dict(cached or {})
        existing = cached.get("fundamentalEstimates") if isinstance(cached.get("fundamentalEstimates"), dict) else {}
        refreshed = self.fundamental_estimates_for_signal(symbol, cached)
        updated = dict(cached)
        if refreshed:
            updated["fundamentalEstimates"] = refreshed
        elif existing and str(existing.get("normalizationVersion") or "") != KIS_FUNDAMENTAL_NORMALIZATION_VERSION:
            # Never let a known-incompatible valuation payload reach models
            # while its bounded refresh is waiting or unavailable.
            updated.pop("fundamentalEstimates", None)
        if updated != cached:
            self.save_signal(symbol, updated)
            self.diagnostics["fundamentalCacheUpdated"] = int(self.diagnostics.get("fundamentalCacheUpdated") or 0) + 1
        return updated

    def reusable_intraday_investor_estimate(self, cached: Dict[str, object]) -> Dict[str, object]:
        if not cached or not self.is_kr_regular_market_hours():
            return {}
        coverage = cached.get("marketSignalCoverage") if isinstance(cached.get("marketSignalCoverage"), dict) else {}
        investor = coverage.get("investor") if isinstance(coverage.get("investor"), dict) else {}
        expected_code, _expected_slot = investor_estimate_slot(self.now())
        if (
            str(investor.get("status") or "") != "available"
            or str(investor.get("measurementType") or "") != "intraday-estimate"
            or str(investor.get("providerUpdateCode") or "") != expected_code
        ):
            return {}
        valid_until = parse_iso(investor.get("validUntil"))
        if valid_until and self.now() > valid_until:
            return {}
        fields = {str(field) for field in investor.get("fields") or []}
        values = {
            key: cached.get(key)
            for key in INVESTOR_SIGNAL_KEYS
            if key in fields and cached.get(key) not in (None, "")
        }
        if not values:
            return {}
        reusable_coverage = dict(investor)
        reusable_coverage["observedFields"] = sorted(fields)
        reusable_coverage["participantStatus"] = investor_participant_status(
            fields,
            str(investor.get("status") or "available"),
            "intraday-estimate",
            reusable_coverage,
        )
        return {"values": values, "coverage": reusable_coverage}

    def fetch_symbol_signal(self, symbol: str) -> Dict[str, object]:
        self.fetch_access_token()
        session = self.kr_market_session()
        microstructure_available = bool(session.get("microstructureAvailable"))
        cached_signal = self.cached_signal(symbol)
        price = self.fetch_stage(symbol, "price", PRICE_PATH, "FHKST01010100")
        ccnl = self.fetch_stage(symbol, "ccnl", CCNL_PATH, "FHKST01010300") if microstructure_available else None
        cached_investor_estimate = self.reusable_intraday_investor_estimate(cached_signal)
        investor_mode = ""
        if session.get("regular") and self.investor_intraday_estimate_enabled():
            investor_mode = "intraday-estimate"
            expected_estimate_code, _expected_estimate_slot = investor_estimate_slot(self.now())
            investor = (
                None
                if cached_investor_estimate or not expected_estimate_code
                else self.fetch_stage(
                    symbol,
                    "investor-estimate",
                    INVESTOR_ESTIMATE_PATH,
                    INVESTOR_ESTIMATE_TR_ID,
                    query={"MKSC_SHRN_ISCD": symbol},
                )
            )
        elif microstructure_available:
            investor_mode = "daily-final"
            investor = self.fetch_stage(symbol, "investor-final", INVESTOR_PATH, "FHKST01010900")
        else:
            investor = None
        orderbook = self.fetch_stage(symbol, "orderbook", ORDERBOOK_PATH, "FHKST01010200") if microstructure_available else None
        # Slow-moving fundamentals are bounded to a few symbols per collection
        # cycle and fetched only after latency-sensitive quote/flow stages.
        fundamental_estimates = self.fundamental_estimates_for_signal(symbol, cached_signal)

        signal: Dict[str, object] = {}
        coverage: Dict[str, object] = {}
        fetched_at = self.now().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if isinstance(price, dict):
            normalized_price = normalize_price(symbol, price)
            if not microstructure_available:
                normalized_price.pop("foreignNetVolume", None)
            merge_if_present(signal, normalized_price)
            price_as_of, price_as_of_state = stage_source_as_of("price", price, fetched_at)
            coverage["price"] = stage_coverage(
                "price",
                price,
                normalized_price,
                [
                    "currentPrice",
                    "changeRate",
                    "previousClose",
                    "volume",
                    "volumeRatio",
                    "tradingValue",
                    "foreignNetVolume",
                    "peRatio",
                    "forwardPE",
                    "pbr",
                    "reportedEPS",
                    "bps",
                ],
                fetched_at=fetched_at,
                source_as_of=price_as_of,
                source_timestamp_state=price_as_of_state,
                session=session,
                transport="rest",
                ai_usable_as_strong_evidence=True,
            )
            coverage["volume"] = {
                **coverage["price"], "provider": "KIS", "stage": "volume",
                "values": {"volumeRatio": normalized_price.get("volumeRatio")},
                "measurementScope": "session-cumulative", "ratioBasis": "previous-session-total",
                "numeratorVolume": normalized_price.get("volume"),
            }
        else:
            coverage["price"] = stage_coverage("price", price, {}, ["currentPrice"], fetched_at=fetched_at, session=session)
        if isinstance(ccnl, list):
            normalized_ccnl = normalize_ccnl(ccnl)
            merge_if_present(signal, {key: value for key, value in normalized_ccnl.items()
                                      if key not in {"currentPrice", "changeRate", "previousClose"}})
            ccnl_as_of, ccnl_as_of_state = stage_source_as_of("ccnl", ccnl, fetched_at)
            coverage["ccnl"] = stage_coverage("ccnl", ccnl, normalized_ccnl, ["tradeStrength", "buyVolume", "sellVolume"], fetched_at=fetched_at, source_as_of=ccnl_as_of, source_timestamp_state=ccnl_as_of_state, session=session, transport="rest", ai_usable_as_strong_evidence=True)
        else:
            coverage["ccnl"] = unavailable_stage_coverage("ccnl", session) if not microstructure_available else stage_coverage("ccnl", ccnl, {}, ["tradeStrength", "buyVolume", "sellVolume"], fetched_at=fetched_at, session=session)
        if cached_investor_estimate and investor_mode == "intraday-estimate":
            merge_if_present(signal, cached_investor_estimate.get("values") or {})
            coverage["investor"] = dict(cached_investor_estimate.get("coverage") or {})
        elif investor_mode == "intraday-estimate" and isinstance(investor, (list, dict)):
            investor_rows = investor if isinstance(investor, list) else [investor]
            normalized_investor, investor_metadata = investor_estimate_selection(investor_rows, self.now())
            merge_if_present(signal, normalized_investor)
            coverage["investor"] = stage_coverage(
                "investor",
                investor,
                normalized_investor,
                INVESTOR_SIGNAL_KEYS,
                fetched_at=fetched_at,
                source_as_of=str(investor_metadata.get("sourceAsOf") or ""),
                source_timestamp_state=str(investor_metadata.get("sourceTimestampState") or ""),
                session=session,
                transport="rest",
                ai_usable_as_strong_evidence=False,
                measurement_type="intraday-estimate",
                measurement_metadata=investor_metadata,
            )
            if not normalized_investor:
                coverage["investor"]["reason"] = "KIS 장중 외국인·기관 추정 수급의 현재 제공 구간이 아직 없습니다."
                coverage["investor"]["judgementEvidenceUsable"] = False
        elif investor_mode == "daily-final" and isinstance(investor, (list, dict)):
            investor_rows = investor if isinstance(investor, list) else [investor]
            normalized_investor = normalize_investor(investor_rows)
            investor_as_of, investor_as_of_state = stage_source_as_of("investor", investor, fetched_at)
            final_is_current = source_as_of_matches_kst_date(investor_as_of, self.now())
            merge_if_present(signal, normalized_investor if final_is_current else {})
            final_metadata = {
                "isEstimate": False,
                "validUntil": investor_final_valid_until(self.now()),
                "amountUnit": "KRW",
                "sourceAmountUnit": "million-KRW",
                "amountNormalizationVersion": "kis-investor-amount-krw-v1",
            }
            coverage["investor"] = stage_coverage(
                "investor",
                investor,
                normalized_investor if final_is_current else {},
                INVESTOR_SIGNAL_KEYS,
                fetched_at=fetched_at,
                source_as_of=investor_as_of,
                source_timestamp_state=investor_as_of_state,
                session=session,
                transport="rest",
                ai_usable_as_strong_evidence=final_is_current,
                measurement_type="daily-final",
                measurement_metadata=final_metadata,
            )
            if not final_is_current:
                coverage["investor"].update({
                    "status": "stale",
                    "freshnessStatus": "prior-close",
                    "judgementEvidenceUsable": False,
                    "aiUsableAsStrongEvidence": False,
                    "staleReason": "KIS 장 마감 투자자별 확정 수급의 영업일자가 오늘과 일치하지 않습니다.",
                    "participantStatus": {
                        "foreign": "stale",
                        "institution": "stale",
                        "individual": "stale",
                    },
                })
        elif investor_mode == "intraday-estimate":
            _normalized_investor, investor_metadata = investor_estimate_selection([], self.now())
            coverage["investor"] = stage_coverage(
                "investor",
                investor,
                {},
                INVESTOR_SIGNAL_KEYS,
                fetched_at=fetched_at,
                session=session,
                transport="rest",
                ai_usable_as_strong_evidence=False,
                measurement_type="intraday-estimate",
                measurement_metadata=investor_metadata,
            )
            failure = self.latest_stage_failure("investor-estimate", symbol)
            expected_code = str(investor_metadata.get("providerExpectedUpdateCode") or "")
            if failure:
                coverage["investor"].update({
                    "status": "error",
                    "judgementEvidenceUsable": False,
                    "participantStatus": {"foreign": "error", "institution": "error", "individual": "error"},
                    "reason": str(failure.get("message") or "KIS 투자자 수급 조회 실패"),
                })
            elif expected_code:
                coverage["investor"].update({
                    "judgementEvidenceUsable": False,
                    "freshnessStatus": "provider-update-pending",
                    "latencyStatus": "provider-update-pending",
                    "reason": "KIS 공식 추정 갱신 구간 응답을 기다리고 있습니다. 다음 수집 주기에 다시 확인합니다.",
                })
            else:
                coverage["investor"].update({
                    "judgementEvidenceUsable": False,
                    "reason": "KIS 장중 투자자 추정 수급은 첫 공식 갱신인 09:30 KST 이후 사용합니다.",
                })
        elif investor_mode == "daily-final":
            coverage["investor"] = stage_coverage(
                "investor",
                investor,
                {},
                INVESTOR_SIGNAL_KEYS,
                fetched_at=fetched_at,
                session=session,
                transport="rest",
                ai_usable_as_strong_evidence=False,
                measurement_type="daily-final",
            )
            failure = self.latest_stage_failure("investor-final", symbol)
            if failure:
                coverage["investor"].update({
                    "status": "error",
                    "judgementEvidenceUsable": False,
                    "participantStatus": {"foreign": "error", "institution": "error", "individual": "error"},
                    "reason": str(failure.get("message") or "KIS 장 마감 투자자 수급 조회 실패"),
                })
        else:
            coverage["investor"] = unavailable_stage_coverage("investor", session) if not microstructure_available else stage_coverage("investor", investor, {}, INVESTOR_SIGNAL_KEYS, fetched_at=fetched_at, session=session)
        if isinstance(orderbook, dict):
            normalized_orderbook = normalize_orderbook(orderbook)
            merge_if_present(signal, normalized_orderbook)
            orderbook_as_of, orderbook_as_of_state = stage_source_as_of("orderbook", orderbook, fetched_at)
            coverage["orderbook"] = stage_coverage(
                "orderbook",
                orderbook,
                normalized_orderbook,
                ["orderbookBidVolume", "orderbookAskVolume", "bidAskImbalance"],
                fetched_at=fetched_at,
                source_as_of=orderbook_as_of,
                source_timestamp_state=orderbook_as_of_state,
                session=session,
                transport="rest",
                ai_usable_as_strong_evidence=True,
            )
        else:
            coverage["orderbook"] = unavailable_stage_coverage("orderbook", session) if not microstructure_available else stage_coverage("orderbook", orderbook, {}, ["orderbookBidVolume", "orderbookAskVolume", "bidAskImbalance"], fetched_at=fetched_at, session=session)
        if not signal:
            raise RuntimeError("KIS 수급 응답 없음")

        info = known_stock(symbol)
        signal.setdefault("symbol", symbol)
        signal.setdefault("name", info["name"])
        signal.setdefault("market", "KR")
        signal.setdefault("currency", "KRW")
        signal["quoteSource"] = "KIS Open API"
        signal["marketSignalCoverage"] = coverage
        signal["marketSession"] = str(session.get("key") or "")
        signal["marketSessionLabel"] = str(session.get("label") or "")
        signal["dataQuality"] = "actual"
        signal["updatedAt"] = fetched_at
        if fundamental_estimates:
            signal["fundamentalEstimates"] = fundamental_estimates
        signal = merge_fresh_websocket_stages(signal, cached_signal, max(10, self.live_refresh_seconds() * 2))
        coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else coverage
        coverage = apply_trade_strength_quality(
            signal,
            coverage,
            stale_repeat_count=self.unchanged_stale_count(),
        )
        signal["marketSignalCoverage"] = coverage
        signal = remove_unreliable_investor_values(signal)
        coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else coverage
        included = []
        if coverage_has_fields(coverage, "price", ["currentPrice"]):
            included.append("현재가")
        if coverage_has_fields(coverage, "ccnl", ["tradeStrength"]):
            included.append("체결강도")
        if coverage_has_fields(coverage, "ccnl", ["buyVolume", "sellVolume"]):
            included.append("방향별 체결량")
        if coverage_has_fields(coverage, "investor", INVESTOR_SIGNAL_KEYS) and investor_stage_values_usable_for_judgement(coverage):
            investor_fields = set((coverage.get("investor") or {}).get("fields") or [])
            if {"foreignNetVolume", "institutionNetVolume", "individualNetVolume"}.issubset(investor_fields):
                included.append("투자자별 수급")
            elif {"foreignNetVolume", "institutionNetVolume"}.issubset(investor_fields):
                included.append("외국인·기관 추정 수급")
            elif "foreignNetVolume" in investor_fields:
                included.append("외국인 추정 수급")
        if coverage_has_fields(coverage, "orderbook", ["orderbookBidVolume", "orderbookAskVolume"]):
            included.append("호가 잔량")
        included_text = ", ".join(included) if included else "응답 데이터"
        if "KIS WebSocket" in str(signal.get("quoteSource") or ""):
            signal["quoteStatus"] = "KIS 실시간 체결·호가 반영"
            signal["quoteMessage"] = append_message(
                signal.get("quoteMessage"),
                "KIS " + included_text + "을 모델링 데이터에 반영했습니다.",
            )
        else:
            signal["quoteStatus"] = "KIS " + included_text + " 반영"
            signal["quoteMessage"] = "KIS " + included_text + "을 모델링 데이터에 반영했습니다."
        investor_coverage = coverage.get("investor") if isinstance(coverage.get("investor"), dict) else {}
        if str(investor_coverage.get("status") or "") == "available":
            measurement_type = str(investor_coverage.get("measurementType") or "")
            if measurement_type == "intraday-estimate":
                investor_fields = set(investor_coverage.get("observedFields") or investor_coverage.get("fields") or [])
                estimate_scope = "외국인·기관" if "institutionNetVolume" in investor_fields else "외국인"
                signal["quoteMessage"] = append_message(
                    signal.get("quoteMessage"),
                    estimate_scope + " 수급은 KIS 장중 추정 가집계이며 제공 기준 "
                    + str(investor_coverage.get("sourceAsOf") or "미확인")
                    + "입니다. 확정값은 장 종료 후 교체됩니다.",
                )
            elif measurement_type == "daily-final":
                signal["quoteMessage"] = append_message(
                    signal.get("quoteMessage"),
                    "외국인·기관·개인 수급은 KIS 장 마감 확정 집계이며 제공 기준 "
                    + str(investor_coverage.get("sourceAsOf") or "미확인")
                    + "입니다.",
                )
        if not microstructure_available:
            signal["quoteMessage"] = str(session.get("reason") or "") or signal["quoteMessage"]
        signal = remove_unreliable_investor_values(signal)
        return signal

    def symbols_for_positions(self, positions: Iterable[Position]) -> List[str]:
        symbols: List[str] = []
        for position in positions:
            if position.is_cash() or not is_kr_equity_symbol(position):
                continue
            symbol = clean_symbol(position.symbol)
            if symbol and symbol not in symbols:
                symbols.append(symbol)
        return symbols[:self.max_symbols()]

    def with_investor_diagnostics(
        self,
        signals: Dict[str, Dict[str, object]],
    ) -> Dict[str, Dict[str, object]]:
        rows = []
        for symbol in self.diagnostics.get("symbols") or []:
            signal = signals.get(symbol) if isinstance(signals.get(symbol), dict) else {}
            coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else {}
            investor = coverage.get("investor") if isinstance(coverage.get("investor"), dict) else {}
            rows.append({
                "symbol": symbol,
                "status": str(investor.get("status") or "missing"),
                "observedFields": list(investor.get("observedFields") or investor.get("fields") or []),
                "participantStatus": dict(investor.get("participantStatus") or {}) if isinstance(investor.get("participantStatus"), dict) else {},
                "measurementType": str(investor.get("measurementType") or ""),
                "sourceAsOf": str(investor.get("sourceAsOf") or ""),
                "fetchedAt": str(investor.get("fetchedAt") or ""),
                "nextProviderUpdateAt": str(investor.get("nextProviderUpdateAt") or ""),
                "providerUpdateSlot": str(investor.get("providerUpdateSlot") or ""),
                "dataQuality": str(signal.get("dataQuality") or ""),
            })
        available = len([row for row in rows if row["observedFields"]])
        complete = len([
            row for row in rows
            if {"foreignNetVolume", "institutionNetVolume", "individualNetVolume"}.issubset(set(row["observedFields"]))
        ])
        self.diagnostics["investorFlow"] = {
            "targetCount": len(rows),
            "availableCount": available,
            "completeCount": complete,
            "partialCount": max(0, available - complete),
            "missingCount": max(0, len(rows) - available),
            "symbols": rows,
        }
        return signals

    def signals_for_positions(self, positions: Iterable[Position]) -> Dict[str, Dict[str, object]]:
        position_list = list(positions)
        symbols = self.symbols_for_positions(position_list)
        self.fundamental_refresh_count = 0
        self.diagnostics["symbols"] = symbols
        if not self.enabled() or not symbols:
            self.diagnostics["skipped"] = len(symbols)
            self.diagnostics["investorFlow"] = {
                "targetCount": len(symbols),
                "availableCount": 0,
                "completeCount": 0,
                "partialCount": 0,
                "missingCount": len(symbols),
                "symbols": [],
            }
            return {}

        signals: Dict[str, Dict[str, object]] = {}
        stale_symbols: List[Tuple[str, Dict[str, object]]] = []
        for symbol in symbols:
            cached = self.cached_signal(symbol)
            if self.should_use_cached_signal(cached):
                # Quote freshness and slow-moving fundamental freshness have
                # separate lifecycles. Refresh the latter without re-fetching
                # every quote/flow endpoint.
                cached = self.refresh_cached_fundamental_estimates(symbol, cached)
                cached = self.signal_for_current_session(cached)
                cached["dataQuality"] = cached.get("dataQuality") or "cached"
                signals[symbol] = cached
                self.diagnostics["cached"] = int(self.diagnostics.get("cached") or 0) + 1
            else:
                if self.is_cache_fresh(cached) and cached:
                    if self.is_signal_complete(cached) and self.configured() and self.prefer_live_during_market_hours() and self.is_kr_regular_market_hours():
                        self.diagnostics["livePreferred"] = int(self.diagnostics.get("livePreferred") or 0) + 1
                    self.diagnostics["partialCached"] = int(self.diagnostics.get("partialCached") or 0) + 1
                stale_symbols.append((symbol, cached))

        if not stale_symbols or not self.configured():
            if stale_symbols and not self.configured():
                for symbol, cached in stale_symbols:
                    if cached:
                        cached = self.signal_for_current_session(cached)
                        cached["dataQuality"] = "cached"
                        signals[symbol] = cached
                        self.diagnostics["cached"] = int(self.diagnostics.get("cached") or 0) + 1
                    else:
                        self.diagnostics["skipped"] = int(self.diagnostics.get("skipped") or 0) + 1
            return self.with_investor_diagnostics(signals)

        for symbol, cached in stale_symbols:
            if self.circuit_open():
                self.record_circuit_skip("circuit", symbol)
                if cached:
                    cached = self.signal_for_current_session(cached)
                    cached["dataQuality"] = "cached"
                    signals[symbol] = cached
                    self.diagnostics["cached"] = int(self.diagnostics.get("cached") or 0) + 1
                else:
                    self.diagnostics["skipped"] = int(self.diagnostics.get("skipped") or 0) + 1
                continue
            try:
                signal = self.fetch_symbol_signal(symbol)
                signal = self.mark_unchanged_stage_health(signal, cached)
                signal = self.signal_for_current_session(signal)
                signals[symbol] = signal
                self.save_signal(symbol, signal)
                self.diagnostics["live"] = int(self.diagnostics.get("live") or 0) + 1
            except Exception as error:  # noqa: BLE001 - use cached signal if live KIS fails.
                self.record_failure("symbol", symbol, error)
                if cached:
                    cached = self.signal_for_current_session(cached)
                    cached["dataQuality"] = "cached"
                    signals[symbol] = cached
                    self.diagnostics["cached"] = int(self.diagnostics.get("cached") or 0) + 1
                else:
                    self.diagnostics["skipped"] = int(self.diagnostics.get("skipped") or 0) + 1
        return self.with_investor_diagnostics(signals)

    def enrich_collections(self, positions: List[Position], watchlist: List[Position]) -> Tuple[List[Position], List[Position]]:
        all_positions = list(positions or []) + list(watchlist or [])
        signals = self.signals_for_positions(all_positions)
        if not signals:
            return positions, watchlist
        return (
            [self.merge_position(item, signals.get(clean_symbol(item.symbol))) for item in positions],
            [self.merge_position(item, signals.get(clean_symbol(item.symbol))) for item in watchlist],
        )

    def attach_fundamentals_to_external_signals(
        self,
        external_signals: Dict[str, object],
        positions: Iterable[Position],
    ) -> Dict[str, object]:
        if not isinstance(external_signals, dict):
            external_signals = {}
        overviews = external_signals.setdefault("companyOverviews", {})
        earnings = external_signals.setdefault("earningsReports", {})
        statuses = external_signals.setdefault("statuses", [])
        if not isinstance(overviews, dict) or not isinstance(earnings, dict):
            return external_signals
        added = 0
        for symbol in self.symbols_for_positions(positions or []):
            signal = self.cached_signal(symbol)
            rows = kis_fundamental_external_rows(symbol, signal)
            overview = rows.get("companyOverview") if isinstance(rows.get("companyOverview"), dict) else {}
            report = rows.get("earningsReport") if isinstance(rows.get("earningsReport"), dict) else {}
            if overview:
                existing_overview = overviews.get(symbol) if isinstance(overviews.get(symbol), dict) else {}
                combined_overview = merge_company_overview_rows(existing_overview, overview)
                for field in ("earningsEstimates", "multipleObservations", "cycleData", "growthData"):
                    combined_overview[field] = merge_observation_rows(existing_overview.get(field), overview.get(field))
                overviews[symbol] = combined_overview
                added += 1
            if report:
                existing_report = earnings.get(symbol) if isinstance(earnings.get(symbol), dict) else {}
                combined_report = {**existing_report, **report}
                for field in ("earningsEstimates", "multipleObservations", "cycleData", "growthData"):
                    combined_report[field] = merge_observation_rows(existing_report.get(field), report.get(field))
                earnings[symbol] = combined_report
                added += 1
        if added and isinstance(statuses, list):
            statuses.append({
                "source": "KIS Open API",
                "ok": True,
                "message": "국내장 PER/EPS/PBR/BPS와 추정실적·투자의견을 본주 펀더멘털 신호로 반영했습니다.",
            })
        return external_signals

    def merge_position(self, position: Position, signal: Dict[str, object] = None) -> Position:
        if not signal or has_unvalidated_websocket_stage(signal):
            return position

        current_price = optional_number(signal, ["currentPrice", "lastPrice", "price"])
        volume = optional_number(signal, ["volume", "tradingVolume"])
        volume_ratio = optional_number(signal, ["volumeRatio", "relativeVolume"])
        trading_value = optional_number(signal, ["tradingValue", "tradeValue", "tradingAmount"])
        trade_strength = optional_number(signal, ["tradeStrength", "executionStrength"])
        buy_volume = optional_number(signal, ["buyVolume"])
        sell_volume = optional_number(signal, ["sellVolume"])
        orderbook_bid_volume = optional_number(signal, ["orderbookBidVolume"])
        orderbook_ask_volume = optional_number(signal, ["orderbookAskVolume"])
        bid_ask_imbalance = optional_number(signal, ["bidAskImbalance"])
        foreign_buy_volume = optional_number(signal, ["foreignBuyVolume"])
        foreign_sell_volume = optional_number(signal, ["foreignSellVolume"])
        foreign_net_volume = optional_number(signal, ["foreignNetVolume", "foreignNet"])
        foreign_net_amount = optional_number(signal, ["foreignNetAmount"])
        institution_buy_volume = optional_number(signal, ["institutionBuyVolume"])
        institution_sell_volume = optional_number(signal, ["institutionSellVolume"])
        institution_net_volume = optional_number(signal, ["institutionNetVolume", "institutionNet"])
        institution_net_amount = optional_number(signal, ["institutionNetAmount"])
        individual_buy_volume = optional_number(signal, ["individualBuyVolume"])
        individual_sell_volume = optional_number(signal, ["individualSellVolume"])
        individual_net_volume = optional_number(signal, ["individualNetVolume", "individualNet"])
        individual_net_amount = optional_number(signal, ["individualNetAmount"])
        foreign_net_volume = optional_investor_net_volume(foreign_net_volume, foreign_buy_volume, foreign_sell_volume)
        institution_net_volume = optional_investor_net_volume(institution_net_volume, institution_buy_volume, institution_sell_volume)
        individual_net_volume = optional_investor_net_volume(individual_net_volume, individual_buy_volume, individual_sell_volume)
        market_signal_coverage = signal.get("marketSignalCoverage") if isinstance(signal.get("marketSignalCoverage"), dict) else position.market_signal_coverage
        investor_values_reliable = investor_stage_values_usable_for_judgement(market_signal_coverage)
        investor_coverage = market_signal_coverage.get("investor") if isinstance(market_signal_coverage, dict) and isinstance(market_signal_coverage.get("investor"), dict) else {}
        investor_stage_available = str(investor_coverage.get("status") or "") == "available"
        investor_fields = {str(field) for field in investor_coverage.get("fields") or []}

        def merged_investor_value(field: str, incoming, existing):
            if not investor_values_reliable:
                return 0.0
            if investor_stage_available:
                return incoming if field in investor_fields and incoming is not None else 0.0
            return incoming if incoming is not None else existing

        preserve_fresh_quote = keep_fresh_position_quote(position, signal)
        market_signal_coverage = dict(market_signal_coverage or {})
        if preserve_fresh_quote or volume_ratio is None:
            market_signal_coverage["volume"] = dict((position.market_signal_coverage or {}).get("volume") or {})
        use_signal_price = bool(current_price and current_price > 0 and not preserve_fresh_quote)
        quote_clocks = {}
        if use_signal_price:
            incoming_coverage = signal.get("marketSignalCoverage") or {}
            price_stage = incoming_coverage.get("price") or {}
            execution_stage = incoming_coverage.get("ccnl") or {}
            if ("currentPrice" in (execution_stage.get("fields") or [])
                    and (execution_stage.get("transport") == "websocket" or execution_stage.get("cadence") == "websocket")):
                price_stage = execution_stage
            # The aggregate can also carry values from another REST/WS stage.
            # Only the stage which owns the selected price can prove its return.
            stage_values = price_stage.get("values") or {}
            same_quote = optional_number(stage_values, ["currentPrice"]) == current_price
            change_rate = optional_number(stage_values, ["changeRate"]) if same_quote else None
            previous_close = optional_number(stage_values, ["previousClose"]) if same_quote else None
            if (change_rate is not None and previous_close and previous_close > 0
                    and abs((current_price / previous_close - 1) * 100 - change_rate) > 0.015):
                change_rate = None
            # The chosen value and its provenance are one observation. Missing
            # incoming metadata must not inherit the previous provider's clock.
            quote_clocks = {
                "source_as_of": str(price_stage.get("sourceAsOf") or ""),
                "source_fetched_at": str(price_stage.get("fetchedAt") or ""),
                "source_timestamp_state": str(price_stage.get("sourceTimestampState") or "missing"),
                "freshness_status": str(price_stage.get("freshnessStatus") or "unknown"),
                "freshness_reason": str(price_stage.get("freshnessReason") or ""),
                "freshness_age_minutes": price_stage.get("ageMinutes"),
                "freshness_max_age_minutes": price_stage.get("maxAgeMinutes"),
                "latency_status": str(price_stage.get("latencyStatus") or ""),
                "latency_reason": str(price_stage.get("latencyReason") or ""),
                "market_session": str(price_stage.get("marketSession") or ""),
                "market_session_label": str(price_stage.get("marketSessionLabel") or ""),
                "source_transport": str(price_stage.get("transport") or ""),
                "real_time": price_stage.get("realTime") is True,
            }

        merged_price = current_price if use_signal_price else position.current_price
        market_value = position.market_value
        if not market_value and position.quantity and merged_price:
            market_value = position.quantity * merged_price

        data_quality = combine_quality(position.data_quality, signal.get("dataQuality"))
        if preserve_fresh_quote:
            # Preserve price-specific provenance without labelling unrelated
            # mixed REST evidence as actual data for the whole position.
            market_signal_coverage = dict(market_signal_coverage or {})
            market_signal_coverage["selectedPrice"] = selected_price_provenance(position)
        ma5_distance = pct_distance(merged_price, position.ma5) if merged_price and position.ma5 else position.ma5_distance
        ma20_distance = pct_distance(merged_price, position.ma20) if merged_price and position.ma20 else position.ma20_distance
        ma60_distance = pct_distance(merged_price, position.ma60) if merged_price and position.ma60 else position.ma60_distance
        quote_source = str(signal.get("quoteSource") or "KIS Open API") if use_signal_price else position.quote_source
        quote_status = position.quote_status if preserve_fresh_quote else str(signal.get("quoteStatus") or position.quote_status)
        quote_message = append_message(
            position.quote_message,
            "KIS 장 마감 기준 가격은 신선한 현재가를 덮어쓰지 않고 참고값으로 유지했습니다.",
        ) if preserve_fresh_quote else append_message(position.quote_message, str(signal.get("quoteMessage") or ""))
        updated_at = position.updated_at if preserve_fresh_quote else str(signal.get("updatedAt") or position.updated_at)

        return replace(
            position,
            symbol=clean_symbol(position.symbol) or position.symbol,
            name=preferred_instrument_name(position.symbol, position.name, signal.get("name")),
            market=str(signal.get("market") or position.market or "KR"),
            currency=str(signal.get("currency") or position.currency or "KRW"),
            current_price=merged_price,
            change_rate=change_rate if use_signal_price else position.change_rate,
            previous_close=(previous_close or 0) if use_signal_price else position.previous_close,
            return_1d=change_rate if use_signal_price else position.return_1d,
            price_change_source=("provider-quote" if change_rate is not None else "") if use_signal_price else position.price_change_source,
            price_change_basis=("provider-reported-change-rate" if change_rate is not None else "") if use_signal_price else position.price_change_basis,
            price_change_usable=bool(change_rate is not None and quote_clocks["source_as_of"]) if use_signal_price else position.price_change_usable,
            quote_source=quote_source,
            quote_status=quote_status,
            quote_message=quote_message,
            data_quality=data_quality or position.data_quality,
            market_signal_coverage=dict(market_signal_coverage or {}) if isinstance(market_signal_coverage, dict) else {},
            updated_at=updated_at,
            **quote_clocks,
            market_value=market_value,
            trade_strength=trade_strength if trade_strength is not None else position.trade_strength,
            trading_value=trading_value if trading_value is not None and not preserve_fresh_quote else position.trading_value,
            volume=volume if volume is not None and not preserve_fresh_quote else position.volume,
            volume_ratio=volume_ratio if volume_ratio is not None and not preserve_fresh_quote else position.volume_ratio,
            buy_volume=buy_volume if buy_volume is not None else position.buy_volume,
            sell_volume=sell_volume if sell_volume is not None else position.sell_volume,
            orderbook_bid_volume=orderbook_bid_volume if orderbook_bid_volume is not None else position.orderbook_bid_volume,
            orderbook_ask_volume=orderbook_ask_volume if orderbook_ask_volume is not None else position.orderbook_ask_volume,
            bid_ask_imbalance=bid_ask_imbalance if bid_ask_imbalance is not None else position.bid_ask_imbalance,
            foreign_buy_volume=merged_investor_value("foreignBuyVolume", foreign_buy_volume, position.foreign_buy_volume),
            foreign_sell_volume=merged_investor_value("foreignSellVolume", foreign_sell_volume, position.foreign_sell_volume),
            foreign_net_volume=merged_investor_value("foreignNetVolume", foreign_net_volume, position.foreign_net_volume),
            foreign_net_amount=merged_investor_value("foreignNetAmount", foreign_net_amount, position.foreign_net_amount),
            institution_buy_volume=merged_investor_value("institutionBuyVolume", institution_buy_volume, position.institution_buy_volume),
            institution_sell_volume=merged_investor_value("institutionSellVolume", institution_sell_volume, position.institution_sell_volume),
            institution_net_volume=merged_investor_value("institutionNetVolume", institution_net_volume, position.institution_net_volume),
            institution_net_amount=merged_investor_value("institutionNetAmount", institution_net_amount, position.institution_net_amount),
            individual_buy_volume=merged_investor_value("individualBuyVolume", individual_buy_volume, position.individual_buy_volume),
            individual_sell_volume=merged_investor_value("individualSellVolume", individual_sell_volume, position.individual_sell_volume),
            individual_net_volume=merged_investor_value("individualNetVolume", individual_net_volume, position.individual_net_volume),
            individual_net_amount=merged_investor_value("individualNetAmount", individual_net_amount, position.individual_net_amount),
            ma5_distance=ma5_distance,
            ma20_distance=ma20_distance,
            ma60_distance=ma60_distance,
        )


def _payload_rows(payload: Dict[str, object], key: str) -> List[Dict[str, object]]:
    value = payload.get(key) if isinstance(payload, dict) else None
    rows = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
    return [dict(item) for item in rows if isinstance(item, dict)]


def _compact_kis_date(value: object) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    if len(digits) >= 8:
        return digits[:4] + "-" + digits[4:6] + "-" + digits[6:8]
    if len(digits) >= 6:
        return digits[:4] + "-" + digits[4:6]
    return str(value or "").strip()


def _tenth(value: object) -> float:
    return round(number(value) / 10.0, 4)


def _optional_tenth(value: object):
    if value is None or str(value).strip() == "":
        return None
    return _tenth(value)


def normalize_estimate_perform(
    symbol: str,
    payload: Dict[str, object],
    fetched_at: str,
    now: datetime = None,
) -> Dict[str, object]:
    """Normalize KIS four-block estimate-perform response.

    KIS documents output2 as six income-statement rows and output3 as eight
    investment-metric rows.  output4 supplies the five fiscal-period columns.
    """

    if not isinstance(payload, dict):
        return {}
    metadata_rows = _payload_rows(payload, "output1")
    income_rows = _payload_rows(payload, "output2")
    metric_rows = _payload_rows(payload, "output3")
    date_rows = _payload_rows(payload, "output4")
    dates = [_compact_kis_date(item.get("dt")) for item in date_rows if item.get("dt")]
    if not dates or len(income_rows) < 6 or len(metric_rows) < 8:
        return {}
    current = now or datetime.now(timezone.utc)
    current_year = current.astimezone(KST).year
    fiscal_periods: List[Dict[str, object]] = []
    earnings_estimates: List[Dict[str, object]] = []
    multiple_observations: List[Dict[str, object]] = []
    cycle_data: List[Dict[str, object]] = []
    source_as_of = _compact_kis_date(metadata_rows[0].get("estdate")) if metadata_rows else ""
    for index, period in enumerate(dates[:5], start=1):
        field = "data" + str(index)
        year_digits = "".join(character for character in period if character.isdigit())[:4]
        period_year = int(year_digits) if year_digits.isdigit() else 0
        is_estimate = bool(period_year and period_year >= current_year)
        row = {
            "period": period,
            "isEstimate": is_estimate,
            "revenue": number(income_rows[0].get(field)),
            "revenueGrowthPct": _optional_tenth(income_rows[1].get(field)),
            "operatingIncome": number(income_rows[2].get(field)),
            "operatingIncomeGrowthPct": _optional_tenth(income_rows[3].get(field)),
            "netIncome": number(income_rows[4].get(field)),
            "netIncomeGrowthPct": _optional_tenth(income_rows[5].get(field)),
            "ebitda": number(metric_rows[0].get(field)),
            # KIS output3 fixed-point ratios and per-share values use one
            # implied decimal place (for example 101017 means KRW 10,101.7).
            "eps": _optional_tenth(metric_rows[1].get(field)),
            "epsGrowthPct": _optional_tenth(metric_rows[2].get(field)),
            "per": _optional_tenth(metric_rows[3].get(field)),
            "enterpriseToEbitda": _optional_tenth(metric_rows[4].get(field)),
            "returnOnEquityPct": _optional_tenth(metric_rows[5].get(field)),
            "debtRatioPct": _optional_tenth(metric_rows[6].get(field)),
            "interestCoverageRatio": _optional_tenth(metric_rows[7].get(field)),
        }
        fiscal_periods.append(row)
        if number(row["eps"]) > 0 and is_estimate:
            earnings_estimates.append({
                "observationId": "kis:estimate-perform:eps:" + period,
                "provider": "KIS Open API",
                "source": "estimate-perform.output3",
                "sourceType": "broker-estimate",
                "period": "fy1" if not earnings_estimates else "fy2" if len(earnings_estimates) == 1 else "annual",
                "fiscalPeriod": period,
                "asOf": source_as_of or fetched_at,
                "isEstimate": True,
                "base": row["eps"],
                "growthPct": row["epsGrowthPct"],
            })
        if number(row["per"]) > 0:
            multiple_observations.append({
                "observationId": "kis:estimate-perform:per:" + period,
                "issuer": clean_symbol(metadata_rows[0].get("sht_cd") if metadata_rows else symbol),
                "securityLine": clean_symbol(metadata_rows[0].get("sht_cd") if metadata_rows else symbol),
                "provider": "KIS Open API",
                "upstreamOrigin": "kis.estimate-perform.output3",
                "source": "estimate-perform.output3",
                "sourceType": "broker-estimate" if is_estimate else "broker-history",
                "basis": "current-market" if is_estimate else "historical",
                "multipleMetric": "per",
                "earningsHorizon": "fy1" if is_estimate else "annual",
                "accountingBasis": "provider-reported",
                "epsBasis": "unknown",
                "comparabilityState": "verified",
                "freshnessState": "current" if is_estimate else "historical-valid",
                "period": period,
                "asOf": source_as_of or fetched_at,
                "priceAsOf": source_as_of or fetched_at,
                "earningsAsOf": period,
                "value": row["per"],
            })
        cycle_data.append({
            "evidenceId": "kis:estimate-perform:cycle:" + period,
            "provider": "KIS Open API",
            "source": "estimate-perform.output2-output3",
            "asOf": source_as_of or fetched_at,
            "period": period,
            "isEstimate": is_estimate,
            "revenueGrowthPct": row["revenueGrowthPct"],
            "operatingIncomeGrowthPct": row["operatingIncomeGrowthPct"],
            "netIncomeGrowthPct": row["netIncomeGrowthPct"],
            "epsGrowthPct": row["epsGrowthPct"],
            "returnOnEquityPct": row["returnOnEquityPct"],
        })
    metadata = metadata_rows[0] if metadata_rows else {}
    return {
        "symbol": clean_symbol(metadata.get("sht_cd") or symbol),
        "name": str(metadata.get("item_kor_nm") or known_stock(symbol)["name"]),
        "estimateAuthor": str(metadata.get("name1") or ""),
        "estimateRecommendation": str(metadata.get("rcmd_name") or ""),
        "sourceAsOf": source_as_of,
        "fetchedAt": fetched_at,
        "normalizationVersion": KIS_FUNDAMENTAL_NORMALIZATION_VERSION,
        "fiscalPeriods": fiscal_periods,
        "earningsEstimates": earnings_estimates,
        "multipleObservations": multiple_observations,
        "cycleData": cycle_data,
    }


def normalize_investment_opinions(symbol: str, payload: Dict[str, object], fetched_at: str) -> Dict[str, object]:
    rows = _payload_rows(payload, "output")
    if not rows:
        return {}
    latest_by_firm: Dict[str, Dict[str, object]] = {}
    for row in sorted(rows, key=lambda item: str(item.get("stck_bsop_date") or ""), reverse=True):
        firm = str(row.get("mbcr_name") or "unknown").strip()
        target = number(row.get("hts_goal_prc"))
        if firm in latest_by_firm or target <= 0:
            continue
        latest_by_firm[firm] = {
            "provider": "KIS Open API",
            "source": "invest-opinion",
            "firm": firm,
            "opinion": str(row.get("invt_opnn") or ""),
            "previousOpinion": str(row.get("rgbf_invt_opnn") or ""),
            "targetPrice": target,
            "asOf": _compact_kis_date(row.get("stck_bsop_date")),
        }
    opinions = list(latest_by_firm.values())
    targets = sorted(number(item.get("targetPrice")) for item in opinions if number(item.get("targetPrice")) > 0)
    if not targets:
        return {}
    return {
        "symbol": symbol,
        "analystTargetPrice": round(sum(targets) / len(targets), 4),
        "analystTargetMedianPrice": round(median(targets), 4),
        "analystTargetLowPrice": round(min(targets), 4),
        "analystTargetHighPrice": round(max(targets), 4),
        "analystOpinionCount": len(targets),
        "investmentOpinions": opinions,
        "opinionAsOf": max((str(item.get("asOf") or "") for item in opinions), default=""),
        "fetchedAt": fetched_at,
    }


def normalize_price(symbol: str, payload: Dict[str, object]) -> Dict[str, object]:
    info = known_stock(symbol)
    current_price = number(payload.get("stck_prpr"))
    volume = number(payload.get("acml_vol"))
    trading_value = number(payload.get("acml_tr_pbmn"))
    if not trading_value and current_price and volume:
        trading_value = current_price * volume
    volume_ratio_raw = optional_number(payload, ["prdy_vrss_vol_rate"])
    signal = {
        "symbol": symbol,
        "name": str(payload.get("hts_kor_isnm") or info["name"]),
        "market": "KR",
        "currency": "KRW",
        "currentPrice": current_price,
        "changeRate": optional_number(payload, ["prdy_ctrt"]),
        "previousClose": optional_number(payload, ["stck_sdpr"]),
        "volume": volume,
        "volumeRatio": volume_ratio_raw / 100 if volume_ratio_raw is not None else None,
        "tradingValue": trading_value,
        "foreignNetVolume": optional_number(payload, ["frgn_ntby_qty"]),
    }
    pe_ratio = optional_number(payload, ["per", "PER"])
    forward_pe = optional_number(payload, ["forwardPE", "forward_pe", "fwd_per"])
    pbr = optional_number(payload, ["pbr", "PBR"])
    eps = optional_number(payload, ["eps", "EPS"])
    bps = optional_number(payload, ["bps", "BPS"])
    if pe_ratio is not None:
        signal["peRatio"] = pe_ratio
    if forward_pe is not None:
        signal["forwardPE"] = forward_pe
    if pbr is not None:
        signal["pbr"] = pbr
    if eps is not None:
        signal["reportedEPS"] = eps
    if bps is not None:
        signal["bps"] = bps
    if any(signal.get(key) not in (None, "") for key in ["peRatio", "forwardPE", "pbr", "reportedEPS", "bps"]):
        signal["fundamentalSource"] = "KIS Open API inquire-price"
    return signal


def kis_fundamental_external_rows(symbol: str, signal: Dict[str, object]) -> Dict[str, Dict[str, object]]:
    if not isinstance(signal, dict):
        return {}
    pe_ratio = number(signal.get("peRatio"))
    forward_pe = number(signal.get("forwardPE"))
    pbr = number(signal.get("pbr"))
    eps = number(signal.get("reportedEPS"))
    bps = number(signal.get("bps"))
    fundamental = signal.get("fundamentalEstimates") if isinstance(signal.get("fundamentalEstimates"), dict) else {}
    estimates = fundamental.get("earningsEstimates") if isinstance(fundamental.get("earningsEstimates"), list) else []
    fy1 = next((item for item in estimates if isinstance(item, dict) and item.get("period") == "fy1"), {})
    forward_eps = number(fy1.get("base"))
    if not any([pe_ratio, forward_pe, pbr, eps, bps, forward_eps, fundamental]):
        return {}
    name = str(signal.get("name") or known_stock(symbol)["name"])
    fetched_at = str(fundamental.get("fetchedAt") or signal.get("updatedAt") or utc_now_iso())
    overview = {
        "provider": "KIS Open API",
        "source": "KIS inquire-price",
        "sourceType": "broker-domestic-fundamentals",
        "symbol": symbol,
        "name": name,
        "market": "KR",
        "currency": "KRW",
        "currentPrice": number(signal.get("currentPrice")),
        "peRatio": pe_ratio,
        "forwardPE": forward_pe,
        "pbr": pbr,
        "bps": bps,
        "trailingEPS": eps,
        "forwardEPS": forward_eps,
        "epsPeriod": "annual" if eps else "",
        "latestQuarter": "",
        "fetchedAt": fetched_at,
        "earningsEstimates": estimates,
        "multipleObservations": list(fundamental.get("multipleObservations") or []),
        "cycleData": list(fundamental.get("cycleData") or []),
        "growthData": list(fundamental.get("cycleData") or []),
        "analystTargetPrice": number(fundamental.get("analystTargetPrice")),
        "analystTargetMedianPrice": number(fundamental.get("analystTargetMedianPrice")),
        "analystTargetLowPrice": number(fundamental.get("analystTargetLowPrice")),
        "analystTargetHighPrice": number(fundamental.get("analystTargetHighPrice")),
        "analystOpinionCount": number(fundamental.get("analystOpinionCount")),
        "fundamentalSourceAsOf": str(fundamental.get("sourceAsOf") or fundamental.get("opinionAsOf") or ""),
    }
    earnings = {
        "provider": "KIS Open API",
        "source": "KIS inquire-price",
        "sourceType": "broker-domestic-fundamentals",
        "symbol": symbol,
        "name": name,
        "market": "KR",
        "currency": "KRW",
        "fetchedAt": fetched_at,
        "forwardEPS": forward_eps,
        "earningsEstimates": estimates,
        "multipleObservations": list(fundamental.get("multipleObservations") or []),
        "cycleData": list(fundamental.get("cycleData") or []),
        "growthData": list(fundamental.get("cycleData") or []),
        "latestQuarter": {
            "reportedEPS": eps,
            "estimatedEPS": 0.0,
            "epsPeriod": "annual",
            "reportedDate": "",
            "fiscalDateEnding": "",
        },
        "latestAnnual": {
            "reportedEPS": eps,
            "estimatedEPS": 0.0,
            "epsPeriod": "annual",
            "reportedDate": "",
            "fiscalDateEnding": "",
        },
    }
    rows: Dict[str, Dict[str, object]] = {}
    if any(number(overview.get(key)) for key in ["currentPrice", "peRatio", "forwardPE", "pbr", "bps", "forwardEPS"]) or fundamental:
        rows["companyOverview"] = overview
    if eps or forward_eps:
        rows["earningsReport"] = earnings
    return rows


def normalize_ccnl(items: List[Dict[str, object]]) -> Dict[str, object]:
    if not items:
        return {}
    latest = items[0] if isinstance(items[0], dict) else {}
    signal: Dict[str, object] = {
        "tradeStrength": optional_number(latest, ["tday_rltv"]),
        "currentPrice": optional_number(latest, ["stck_prpr"]),
        "changeRate": optional_number(latest, ["prdy_ctrt"]),
    }
    aggregate_buy = optional_number(latest, [
        "total_shnu_qty",
        "shnu_cntg_smtn",
        "shnu_cntg_qty",
        "tday_shnu_vol",
        "tday_buy_vol",
    ])
    aggregate_sell = optional_number(latest, [
        "total_seln_qty",
        "seln_cntg_smtn",
        "seln_cntg_qty",
        "tday_seln_vol",
        "tday_sell_vol",
    ])
    if aggregate_buy is not None and aggregate_sell is not None:
        signal["buyVolume"] = aggregate_buy
        signal["sellVolume"] = aggregate_sell
        return signal
    buy_volume = 0.0
    sell_volume = 0.0
    has_buy = False
    has_sell = False
    for item in items:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("cntg_vol") or "").strip()
        value = abs(number(raw))
        if not value:
            continue
        if raw.startswith("-"):
            has_sell = True
            sell_volume += value
        else:
            has_buy = True
            buy_volume += value
    if has_buy and has_sell:
        signal["buyVolume"] = buy_volume
        signal["sellVolume"] = sell_volume
    return signal


def investor_amount_cache_contract(payload):
    """Do not reuse pre-unit-contract amounts when a provider refresh fails.

    This changes a copy used for new collection, never a historical receipt.
    Keep observed volumes and quotes; an old amount cannot acquire a unit merely
    because a new formatter is deployed.
    """
    if not isinstance(payload, dict):
        return {}
    keys = {"foreignNetAmount", "institutionNetAmount", "individualNetAmount"}
    coverage = payload.get("marketSignalCoverage") or {}
    investor = coverage.get("investor") or {}
    if (investor.get("amountUnit") == "KRW"
            and investor.get("amountNormalizationVersion") == "kis-investor-amount-krw-v1") or not any(k in payload for k in keys):
        return payload
    safe = {k: v for k, v in payload.items() if k not in keys}
    safe["investorAmountRefreshRequired"] = True
    stage = {**investor, "amountUnit": "unknown"}
    for field in ("fields", "observedFields", "nonZeroFields"):
        if isinstance(stage.get(field), list):
            stage[field] = [k for k in stage[field] if k not in keys]
    safe["marketSignalCoverage"] = {**coverage, "investor": stage}
    return safe


def normalize_investor(items: List[Dict[str, object]]) -> Dict[str, object]:
    if not items:
        return {}
    latest = {}
    for item in items:
        if isinstance(item, dict) and has_raw_value(item, INVESTOR_RAW_KEYS):
            latest = item
            break
    if not latest:
        latest = items[0] if isinstance(items[0], dict) else {}
    foreign_buy = optional_number(latest, ["frgn_shnu_vol"])
    foreign_sell = optional_number(latest, ["frgn_seln_vol"])
    foreign_net = optional_number(latest, ["frgn_ntby_qty"])
    def amount_krw(key):
        raw = latest.get(key)
        if raw in (None, "") or isinstance(raw, bool):
            return None
        try:
            amount = float(str(raw).replace(",", "")) * 1_000_000
            return amount if math.isfinite(amount) else None
        except (TypeError, ValueError, OverflowError):
            return None

    foreign_net_amount = amount_krw("frgn_ntby_tr_pbmn")
    institution_buy = optional_number(latest, ["orgn_shnu_vol"])
    institution_sell = optional_number(latest, ["orgn_seln_vol"])
    institution_net = optional_number(latest, ["orgn_ntby_qty"])
    institution_net_amount = amount_krw("orgn_ntby_tr_pbmn")
    individual_buy = optional_number(latest, ["prsn_shnu_vol"])
    individual_sell = optional_number(latest, ["prsn_seln_vol"])
    individual_net = optional_number(latest, ["prsn_ntby_qty"])
    individual_net_amount = amount_krw("prsn_ntby_tr_pbmn")
    return {
        "foreignBuyVolume": foreign_buy,
        "foreignSellVolume": foreign_sell,
        "foreignNetVolume": optional_investor_net_volume(foreign_net, foreign_buy, foreign_sell),
        # FHKST01010900 trade amounts are million KRW. Convert at ingestion;
        # shares are already shares, and intraday estimates provide no amounts.
        "foreignNetAmount": foreign_net_amount,
        "institutionBuyVolume": institution_buy,
        "institutionSellVolume": institution_sell,
        "institutionNetVolume": optional_investor_net_volume(institution_net, institution_buy, institution_sell),
        "institutionNetAmount": institution_net_amount,
        "individualBuyVolume": individual_buy,
        "individualSellVolume": individual_sell,
        "individualNetVolume": optional_investor_net_volume(individual_net, individual_buy, individual_sell),
        "individualNetAmount": individual_net_amount,
    }


def normalize_orderbook(payload: Dict[str, object]) -> Dict[str, object]:
    bid_volume = optional_number(payload, ["total_bidp_rsqn"])
    ask_volume = optional_number(payload, ["total_askp_rsqn"])
    base = number(bid_volume) + number(ask_volume)
    imbalance = ((number(bid_volume) - number(ask_volume)) / base) * 100 if base else None
    return {
        "orderbookBidVolume": bid_volume,
        "orderbookAskVolume": ask_volume,
        "bidAskImbalance": imbalance,
    }
