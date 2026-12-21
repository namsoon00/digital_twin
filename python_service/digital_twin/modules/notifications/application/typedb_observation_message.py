"""Customer message owned by deterministic TypeDB observation publication."""

from __future__ import annotations

import html
import re
from dataclasses import replace
from typing import Dict, Iterable, List, Mapping

from digital_twin.modules.notifications.domain.alert_formatting import compact_multiple, compact_number, price_money, signed_pct, trade_strength_label
from digital_twin.modules.notifications.domain.context_observation_notifications import context_observation_evidence_presentation, typedb_context_observation_contract
from digital_twin.modules.read_models.contracts import CustomerInvestmentDocument, CustomerInvestmentSection, customer_follow_up_condition_clause, customer_investment_document_quality, normalized_customer_investment_document
from digital_twin.modules.read_models.contracts import customer_evidence_rows, customer_safe_text
from digital_twin.modules.decisions.contracts import relation_context_value
from digital_twin.modules.decisions.contracts import relation_facts
from digital_twin.modules.decisions.contracts import NotificationAIValidatedResponse
from digital_twin.modules.decisions.contracts import reference_date
from digital_twin.modules.notifications.domain.notification_delivery_explanation import customer_delivery_explanation_lines
from digital_twin.modules.notifications.application.customer_investment_message import render_customer_investment_document
from digital_twin.modules.notifications.domain.financial_evidence_presentation import financial_evidence_rows, financial_evidence_links, financial_evidence_title
from digital_twin.modules.notifications.domain.notification_transparency import ai_fallback_disclosure, news_exclusion_disclosure


FIELD_LABELS = {
    "currentPrice": "현재가",
    "profitLossRate": "수익률",
    "priceChangeRate": "가격 변화율",
    "ma5Distance": "5일선 차이",
    "ma20Distance": "20일선 차이",
    "ma60Distance": "60일선 차이",
    "volumeRatio": "평균 대비 거래량",
    "timeAdjustedVolumeRatio": "장 진행률 보정 거래량",
    "tradeStrength": "체결강도",
    "foreignNetVolume": "외국인 순매수",
    "institutionNetVolume": "기관 순매수",
    "usdKrw": "원·달러 환율",
    "us10yYield": "미국 10년 금리",
    "krBaseRate": "한국 기준금리",
    "beta": "시장 민감도(베타)",
    "correlation": "시장 상관계수",
}

CRYPTO_DISPLAY_NAMES = {
    "BTC": "비트코인",
    "ETH": "이더리움",
}

TRIGGER_REASON_LABELS = {
    "price-move": "가격이 직전 확인 기준보다 의미 있게 변해 관계를 다시 계산했습니다.",
    "price-move-immediate": "가격이 단시간에 크게 변해 관계를 즉시 다시 계산했습니다.",
    "ma20-cross": "현재가가 20일선을 통과해 추세 관계를 다시 계산했습니다.",
    "ma60-cross": "현재가가 60일선을 통과해 추세 관계를 다시 계산했습니다.",
    "ma20-distance": "20일선과의 차이가 관찰 기준을 넘어 추세 관계를 다시 계산했습니다.",
    "ma20-distance-cleared": "20일선과의 차이가 관찰 기준 안으로 돌아와 추세 관계를 다시 계산했습니다.",
    "ma20-distance-widened": "20일선과의 차이가 더 벌어져 추세 관계를 다시 계산했습니다.",
    "ma60-distance": "60일선과의 차이가 관찰 기준을 넘어 추세 관계를 다시 계산했습니다.",
    "ma60-distance-cleared": "60일선과의 차이가 관찰 기준 안으로 돌아와 추세 관계를 다시 계산했습니다.",
    "ma60-distance-widened": "60일선과의 차이가 더 벌어져 추세 관계를 다시 계산했습니다.",
    "volume-confirmation": "평균 대비 거래량이 확인 기준을 넘어 거래 관계를 다시 계산했습니다.",
    "volume-confirmation-cleared": "평균 대비 거래량이 확인 기준 아래로 돌아와 거래 관계를 다시 계산했습니다.",
    "trade-pressure": "체결강도가 매수·매도 압력 기준을 넘어 거래 관계를 다시 계산했습니다.",
    "trade-pressure-cleared": "체결강도가 중립 범위로 돌아와 거래 관계를 다시 계산했습니다.",
    "trade-pressure-direction-changed": "체결강도의 매수·매도 방향이 바뀌어 거래 관계를 다시 계산했습니다.",
    "orderbook-imbalance": "호가 잔량 차이가 관찰 기준을 넘어 수급 관계를 다시 계산했습니다.",
    "orderbook-imbalance-cleared": "호가 잔량 차이가 관찰 기준 안으로 돌아와 수급 관계를 다시 계산했습니다.",
    "orderbook-direction-changed": "호가 잔량의 매수·매도 방향이 바뀌어 수급 관계를 다시 계산했습니다.",
    "foreign-flow-direction": "외국인 수급 방향이 바뀌어 수급 관계를 다시 계산했습니다.",
    "foreign-flow-pressure": "외국인 수급이 관찰 기준을 넘어 수급 관계를 다시 계산했습니다.",
    "foreign-flow-pressure-cleared": "외국인 수급이 중립 범위로 돌아와 수급 관계를 다시 계산했습니다.",
    "institution-flow-direction": "기관 수급 방향이 바뀌어 수급 관계를 다시 계산했습니다.",
    "institution-flow-pressure": "기관 수급이 관찰 기준을 넘어 수급 관계를 다시 계산했습니다.",
    "institution-flow-pressure-cleared": "기관 수급이 중립 범위로 돌아와 수급 관계를 다시 계산했습니다.",
    "source-validity-state-change": "원천 데이터의 사용 가능 상태가 바뀌어 관계를 다시 계산했습니다.",
}

TRIGGER_FIELD_ALIASES = {
    "current_price": "currentPrice",
    "change_rate": "priceChangeRate",
    "ma5_distance": "ma5Distance",
    "ma20_distance": "ma20Distance",
    "ma60_distance": "ma60Distance",
    "volume_ratio": "volumeRatio",
    "trade_strength": "tradeStrength",
    "foreign_net_volume": "foreignNetVolume",
    "institution_net_volume": "institutionNetVolume",
}


def _mapping(value: object) -> Dict[str, object]:
    return dict(value or {}) if isinstance(value, Mapping) else {}


def _number(value: object):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _decimal(value: object, digits: int = 1) -> str:
    number = _number(value)
    if number is None:
        return ""
    return (("%." + str(digits) + "f") % number).rstrip("0").rstrip(".")


def _text(value: object) -> str:
    return customer_safe_text(value)


def _key(value: object) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", _text(value).casefold())


def _topic(value: object) -> str:
    text = _text(value)
    for character in reversed(text):
        if "가" <= character <= "힣":
            return text + ("은" if (ord(character) - 0xAC00) % 28 else "는")
    return text + "는"


def _unique(values: Iterable[object], limit: int) -> List[str]:
    rows: List[str] = []
    keys: List[str] = []
    for value in values or []:
        text = _text(value)
        key = _key(text)
        if not text or not key:
            continue
        if any(key == prior or (len(key) >= 24 and (key in prior or prior in key)) for prior in keys):
            continue
        rows.append(text)
        keys.append(key)
        if len(rows) >= max(1, int(limit or 1)):
            break
    return rows


def _bullet(value: object) -> str:
    text = _text(value)
    return "• " + html.escape(text, quote=False) if text else ""


def _target_name(value: object) -> str:
    text = str(value or "").strip()
    for separator in ("/", "|"):
        if separator in text:
            text = text.split(separator, 1)[0].strip()
            break
    return text[:24].rstrip()


def _rule_relation_label(context: Dict[str, object], rule_id: str) -> str:
    labels: List[str] = []
    for item in _inference_candidates(context):
        if _rule_id(item) != rule_id:
            continue
        label = _text(item.get("label") or item.get("decisionLabel"))
        if not label or label in {"관계 변화 관찰", "지금 볼 이유", "신호 충돌", "추론 타임라인"}:
            continue
        if "→" in label:
            label = label.split("→", 1)[1]
        label = label.split(" · ", 1)[0].strip()
        label = label.replace("리스크", "위험").replace("모델 신호", "")
        label = re.sub(r"\s*(?:점검|추론|후보)\s*$", "", label).strip()
        if label and label not in labels:
            labels.append(label)
    preferred = [
        label for label in labels
        if any(token in label for token in ("위험", "회복", "희석", "수급", "가치", "추세"))
    ]
    return min(preferred or labels, key=len) if (preferred or labels) else ""


def _lifecycle_relation_rows(context: Dict[str, object]) -> List[str]:
    lifecycle = _mapping(context.get("relationLifecycleTransition"))
    transitions = [
        _mapping(item) for item in lifecycle.get("transitions") or []
        if isinstance(item, Mapping) and item.get("materialChange") is not False
    ]
    rows: List[str] = []
    for transition in transitions:
        record = _mapping(transition.get("record"))
        snapshot = _mapping(record.get("snapshot"))
        rule_ids = snapshot.get("sourceRuleIds") or transition.get("sourceRuleIds") or []
        state = str(transition.get("currentState") or "").strip().lower()
        ending = {
            "strengthened": "쪽 근거가 강해졌습니다.",
            "weakened": "쪽 근거가 약해졌습니다.",
            "invalidated": "신호가 더 이상 확인되지 않습니다.",
            "expired": "신호의 확인 기간이 끝났습니다.",
            "maintained": "신호가 유지됐습니다.",
            "observed": "신호가 새로 확인됐습니다.",
        }.get(state, "신호 상태가 바뀌었습니다.")
        for rule_id in rule_ids:
            label = _rule_relation_label(context, str(rule_id or "").strip())
            if label:
                rows.append(label + " " + ending)
    return _unique(rows, 3)


def _relation_rows(context: Dict[str, object], observation: Dict[str, object]) -> List[str]:
    presentation = context_observation_evidence_presentation(context)
    lifecycle = _mapping(observation.get("relationLifecycleTransition")) or _mapping(
        context.get("relationLifecycleTransition")
    )
    title = _text(presentation.get("title"))
    summary = _text(presentation.get("summary"))
    source_label = "기업 IR 원문" if _text(presentation.get("kind")).lower() == "issuer-ir" else "공시 원문"
    rows: List[str] = []
    if title:
        rows.append(source_label + " ‘" + title + "’이 종목 관계에 새로 연결됐습니다.")
    if summary:
        rows.append(summary)
    lifecycle_rows = _lifecycle_relation_rows(context)
    if lifecycle_rows:
        rows.extend(lifecycle_rows)
        return _unique(rows, 3)
    change_label = _text(lifecycle.get("changeLabel"))
    if change_label and not title:
        if not re.search(r"(?:습니다|됩니다|됐습니다|확인)$", change_label):
            change_label += " 관계가 새로 확인됐습니다."
        rows.append(change_label)
    reason = _text(lifecycle.get("reason"))
    if reason and "추론 세대" not in reason:
        rows.append(reason)
    return _unique(rows, 2)


def _trigger_value(field: str, value: object, context: Dict[str, object]) -> str:
    number = _number(value)
    if number is None:
        return _text(value)
    if field == "currentPrice":
        return _threshold_text(field, number, context)
    if field in {
        "profitLossRate", "priceChangeRate", "priceChangePct",
        "ma5Distance", "ma20Distance", "ma60Distance",
    }:
        return signed_pct(number)
    if field in {"volumeRatio", "timeAdjustedVolumeRatio"}:
        return _decimal(number, 2) + "배"
    if field == "tradeStrength":
        return _decimal(number, 1)
    if field in {"foreignNetVolume", "institutionNetVolume"}:
        return ("순매수 " if number >= 0 else "순매도 ") + compact_number(abs(number)) + "주"
    return _threshold_text(field, number, context)


def _signal_transition_rows(trigger: Dict[str, object]) -> List[str]:
    facts = _mapping(trigger.get("facts"))
    rows: List[str] = []
    for raw in facts.get("confirmedSignalTransitions") or []:
        item = _mapping(raw)
        signal_id = str(item.get("signalId") or "").strip().lower()
        observed = _number(item.get("observedValue"))
        target_state = str(item.get("toState") or "").strip().lower()
        if signal_id == "price" and observed is not None:
            rows.append(
                "가격이 직전 확인 기준보다 " + signed_pct(observed)
                + " 변해 가격 관계를 다시 계산했습니다."
            )
        elif signal_id.startswith("ma20") and observed is not None:
            rows.append(
                "20일선과의 차이가 " + signed_pct(observed)
                + "로 바뀌어 추세 관계를 다시 계산했습니다."
            )
        elif signal_id.startswith("ma60") and observed is not None:
            rows.append(
                "60일선과의 차이가 " + signed_pct(observed)
                + "로 바뀌어 추세 관계를 다시 계산했습니다."
            )
        elif signal_id == "volume" and observed is not None:
            rows.append(
                "평균 대비 거래량이 " + _decimal(observed, 2)
                + "배로 바뀌어 거래 관계를 다시 계산했습니다."
            )
        elif signal_id == "trade-strength" and observed is not None:
            rows.append(
                "체결강도가 " + _decimal(observed + 100, 1)
                + "로 바뀌어 거래 관계를 다시 계산했습니다."
            )
        elif signal_id == "orderbook" and observed is not None:
            rows.append(
                "호가 잔량 불균형이 " + signed_pct(observed)
                + "로 바뀌어 수급 관계를 다시 계산했습니다."
            )
        elif signal_id.startswith("foreign-flow"):
            direction = {
                "positive": "순매수",
                "negative": "순매도",
                "neutral": "중립",
            }.get(target_state, "새로운")
            rows.append(
                "외국인 수급이 " + direction
                + " 방향으로 바뀌어 수급 관계를 다시 계산했습니다."
            )
        elif signal_id.startswith("institution-flow"):
            direction = {
                "positive": "순매수",
                "negative": "순매도",
                "neutral": "중립",
            }.get(target_state, "새로운")
            rows.append(
                "기관 수급이 " + direction
                + " 방향으로 바뀌어 수급 관계를 다시 계산했습니다."
            )
    return _unique(rows, 2)


def _trigger_reason_text(value: object) -> str:
    text = _text(value)
    code = text.rsplit(":", 1)[-1].strip().lower()
    if code == "verified-observation-followup":
        return "이전에 관찰한 자료를 다시 점검했습니다. 새 투자 조건의 성립은 확인되지 않았습니다."
    translated = TRIGGER_REASON_LABELS.get(code, TRIGGER_REASON_LABELS.get(text.lower()))
    if translated:
        return translated
    return "" if re.fullmatch(r"[A-Za-z0-9_.:-]+", text) else text


def reasoning_trigger_rows(context: Dict[str, object], *, include_delivery_explanation: bool = True) -> List[str]:
    trigger = _mapping(context.get("reasoningDeliveryTrigger")) or _mapping(
        _mapping(context.get("metadata")).get("reasoningDeliveryTrigger")
    )
    facts = _mapping(trigger.get("facts"))
    rows: List[str] = []
    signal_rows = _signal_transition_rows(trigger)
    crypto_transitions = facts.get("cryptoTransitions")
    has_structured_crypto_transition = False
    if isinstance(crypto_transitions, list):
        transition_labels = {
            "threshold-crossed": "처음 기준에 진입했습니다.",
            "direction-changed": "직전 관찰과 상승·하락 방향이 바뀌었습니다.",
            "severity-escalated": "직전보다 큰 변동 구간으로 확대됐습니다.",
        }
        for raw in crypto_transitions:
            item = _mapping(raw)
            symbol = str(item.get("symbol") or "").strip().upper()
            change = _number(item.get("changePct"))
            threshold = _number(item.get("thresholdPct"))
            horizon = {
                "24h": "24시간",
                "7d": "7일",
            }.get(str(item.get("horizon") or "").strip(), _text(item.get("horizon")))
            direction = "상승" if str(item.get("direction") or "").lower() == "up" else "하락"
            if symbol not in CRYPTO_DISPLAY_NAMES or change is None or threshold is None or not horizon:
                continue
            has_structured_crypto_transition = True
            rows.append(
                CRYPTO_DISPLAY_NAMES[symbol]
                + " " + horizon + " 변동률이 " + signed_pct(change)
                + "로 " + direction + " 알림 기준 " + signed_pct(abs(threshold) if direction == "상승" else -abs(threshold))
                + "에 도달해 "
                + transition_labels.get(
                    str(item.get("transition") or ""),
                    "관찰 구간이 바뀌었습니다.",
                )
            )
    if signal_rows and not has_structured_crypto_transition:
        rows.extend(signal_rows)
    if not rows:
        rows.extend(_trigger_reason_text(item) for item in trigger.get("reasons") or [])
    if include_delivery_explanation and not has_structured_crypto_transition and not signal_rows:
        rows.extend(
            _trigger_reason_text(item)
            for item in customer_delivery_explanation_lines(context)
        )
    changed_fields = [
        TRIGGER_FIELD_ALIASES.get(
            str(item or "").strip(), str(item or "").strip()
        )
        for item in trigger.get("changedFields") or []
        if TRIGGER_FIELD_ALIASES.get(
            str(item or "").strip(), str(item or "").strip()
        ) in FIELD_LABELS
    ]
    changed = []
    for field in changed_fields:
        value = facts.get(field)
        if value in (None, ""):
            value = relation_facts(context).get(field)
        if value in (None, ""):
            continue
        changed.append(FIELD_LABELS[field] + " " + _trigger_value(field, value, context))
    if changed and not signal_rows:
        rows.insert(
            0,
            "새 관측값은 " + " · ".join(changed[:3])
            + "입니다. 이 변화로 관계를 다시 계산했습니다.",
        )

    matched_conditions = (
        []
        if has_structured_crypto_transition or signal_rows
        else trigger.get("matchedConditions") or []
    )
    for raw in matched_conditions:
        if isinstance(raw, Mapping):
            field = str(raw.get("field") or "").strip()
            observed = raw.get("observedValue")
            if field in FIELD_LABELS and observed not in (None, ""):
                rows.append(
                    "성립 조건: " + FIELD_LABELS[field] + " "
                    + _trigger_value(field, observed, context)
                )
            continue
        condition = _trigger_reason_text(raw)
        if condition and not re.search(r"[_=:{}\[\]]", condition):
            rows.append("성립 조건: " + condition)
    return _unique(rows, 2)


def _inference_candidates(context: Dict[str, object]) -> List[Dict[str, object]]:
    relation = relation_context_value(context)
    graph = _mapping(relation.get("graphStoreInference"))
    return [
        _mapping(item)
        for item in [
            *list(relation.get("activeRules") or []),
            *list(relation.get("matchedRules") or []),
            *list(graph.get("traces") or []),
            *list(graph.get("relations") or []),
        ]
        if isinstance(item, Mapping)
    ]


def _notification_intent_rule_ids(context: Dict[str, object]) -> List[str]:
    dispatch = _mapping(context.get("inferenceDispatchDecision"))
    semantic = _mapping(_mapping(dispatch.get("details")).get("semanticDeliveryDecision"))
    rows: List[str] = []
    for value in semantic.get("notificationIntentRuleIds") or []:
        rule_id = str(value or "").strip()
        if rule_id and rule_id not in rows:
            rows.append(rule_id)
        if len(rows) >= 4:
            break
    return rows


def _rule_id(item: Dict[str, object]) -> str:
    return str(
        item.get("ruleId") or item.get("rule_id") or item.get("sourceRuleId") or ""
    ).strip()


def _notification_intent_label(context: Dict[str, object]) -> str:
    rule_ids = set(_notification_intent_rule_ids(context))
    if not rule_ids:
        return ""
    target_name = _target_name(context.get("displayTarget") or context.get("target"))
    candidates = []
    for item in _inference_candidates(context):
        if _rule_id(item) not in rule_ids:
            continue
        label = _text(item.get("label") or item.get("decisionLabel"))
        if target_name and label.startswith(target_name + " · "):
            label = label[len(target_name + " · "):]
        label = re.split(r"\s*(?:→|->)\s*", label, maxsplit=1)[0].strip()
        if label and label not in {"관계 변화 관찰", "지금 볼 이유", "신호 충돌", "추론 타임라인"}:
            candidates.append((not bool(item.get("matchedConditions")), len(label), label))
    return min(candidates)[2] if candidates else ""


def _rule_summary_rows(
    context: Dict[str, object], observation: Dict[str, object]
) -> List[str]:
    """Explain rule diversity without presenting reference-only rows as decisions."""

    stage_relations = [
        _mapping(item)
        for item in observation.get("relations") or []
        if isinstance(item, Mapping)
    ]
    if stage_relations:
        grouped: Dict[str, List[str]] = {
            "positive": [],
            "caution": [],
            "other": [],
        }
        for relation_row in stage_relations:
            label = _text(relation_row.get("label"))
            if not label:
                continue
            effect = str(relation_row.get("decisionEffect") or "").strip().lower()
            evidence_role = str(relation_row.get("evidenceRole") or "").strip().lower()
            group = (
                "positive"
                if effect == "support" and evidence_role not in {"risk", "counter", "blocking"}
                else "caution"
                if effect in {"block", "constrain", "defer"}
                or evidence_role in {"risk", "counter", "blocking"}
                else "other"
            )
            if label not in grouped[group]:
                grouped[group].append(label)
        rows = []
        for key, prefix in (
            ("positive", "긍정 근거"),
            ("caution", "주의 근거"),
            ("other", "확인된 관계"),
        ):
            labels = grouped[key]
            if labels:
                rows.append(prefix + ": " + ", ".join(labels[:3]))
        return rows[:3]

    relation = relation_context_value(context)
    selected_rule_id = str(observation.get("selectedRuleId") or "").strip()
    active_labels: List[str] = []
    for raw in relation.get("activeRules") or []:
        item = _mapping(raw)
        if item.get("reference_only") is True:
            continue
        label = _text(item.get("label") or item.get("decisionLabel"))
        if not label or _rule_id(item) == selected_rule_id:
            continue
        if label not in active_labels:
            active_labels.append(label)
    reference_labels: List[str] = []
    for raw in relation.get("referenceRules") or []:
        item = _mapping(raw)
        evidence_state = _mapping(item.get("evidenceState"))
        if not item.get("reference_only") and evidence_state.get("inferenceEligibilityStatus") != "reference-only":
            continue
        label = _text(item.get("label") or item.get("decisionLabel"))
        if label and label not in reference_labels:
            reference_labels.append(label)
    rows: List[str] = []
    selected_label = _text(observation.get("selectedRuleLabel"))
    if selected_label:
        rows.append("대표 관계: " + selected_label)
    if active_labels:
        shown = active_labels[:3]
        suffix = " 외 " + str(len(active_labels) - len(shown)) + "개" if len(active_labels) > len(shown) else ""
        rows.append("함께 성립: " + ", ".join(shown) + suffix)
    if reference_labels:
        shown = reference_labels[:2]
        suffix = " 외 " + str(len(reference_labels) - len(shown)) + "개" if len(reference_labels) > len(shown) else ""
        rows.append(
            "판단에서 제외: " + ", ".join(shown) + suffix
            + "는 자료가 오래됐거나 판단에 사용할 수 없어 참고로만 남겼습니다."
        )
    return rows[:3]


def _resolved_expected_value(value: object, facts: Dict[str, object]) -> object:
    expected = _mapping(value)
    if not expected:
        return value
    field = str(expected.get("field") or "").strip()
    if field and facts.get(field) not in (None, ""):
        return facts.get(field)
    return expected.get("default")


def _selected_rule_condition_rows(
    context: Dict[str, object],
    observation: Dict[str, object],
    selected_rule_ids: Iterable[object] = (),
) -> List[str]:
    selected_ids = {
        str(item or "").strip() for item in selected_rule_ids or [] if str(item or "").strip()
    }
    if not selected_ids:
        selected_ids = {str(observation.get("selectedRuleId") or "").strip()}
    selected_ids.discard("")
    candidates = _inference_candidates(context)
    facts = relation_facts(context)
    rows: List[str] = []
    seen_fields = set()
    for raw in candidates:
        item = _mapping(raw)
        rule_id = _rule_id(item)
        if selected_ids and rule_id not in selected_ids:
            continue
        conditions = [
            *list(item.get("matchedConditions") or []),
            *list(item.get("conditionMatches") or []),
        ]
        for raw_condition in conditions:
            condition = _mapping(raw_condition)
            shape = _mapping(condition.get("ruleConditionShape"))
            field = str(condition.get("field") or shape.get("field") or "").strip()
            observed = condition.get("observedValue")
            if observed in (None, "") and field:
                observed = facts.get(field)
            target_properties = _mapping(
                condition.get("matchedTargetProperties") or condition.get("targetProperties")
            )
            if field in FIELD_LABELS and observed not in (None, ""):
                field_values = [(field, observed)]
            else:
                field_values = [
                    (key, target_properties.get(key))
                    for key in ("beta", "correlation")
                    if target_properties.get(key) not in (None, "")
                ]
            for current_field, current_value in field_values:
                if current_field in seen_fields:
                    continue
                seen_fields.add(current_field)
                row = _topic(FIELD_LABELS[current_field]) + " " + _trigger_value(
                    current_field, current_value, context
                )
                operator = str(
                    condition.get("operator") or shape.get("operator") or ""
                ).strip()
                expected = condition.get("expectedValue")
                if expected in (None, ""):
                    expected = shape.get("value")
                expected = _resolved_expected_value(expected, facts)
                target_filters = _mapping(shape.get("targetPropertyFilters"))
                filter_rule = _mapping(target_filters.get(current_field))
                if filter_rule:
                    operator = str(filter_rule.get("operator") or operator).strip()
                    expected = filter_rule.get("value")
                    expected = _resolved_expected_value(expected, facts)
                if operator in {">", ">=", "<", "<=", "==", "!="} and expected not in (None, ""):
                    comparison = {
                        ">": "초과", ">=": "이상", "<": "미만", "<=": "이하",
                        "==": "일치", "!=": "불일치",
                    }[operator]
                    row += "이며, 성립 기준은 " + _trigger_value(
                        current_field, expected, context
                    ) + " " + comparison + "입니다."
                else:
                    row += "입니다."
                rows.append(row)
                if len(rows) >= 3:
                    return rows
    return rows


def _trend_row(facts: Dict[str, object]) -> str:
    values = []
    for field, label in (
        ("ma5Distance", "5일선"),
        ("ma20Distance", "20일선"),
        ("ma60Distance", "60일선"),
    ):
        distance = _number(facts.get(field))
        if distance is None:
            continue
        values.append(
            label + "보다 " + _decimal(abs(distance), 1) + "% "
            + ("높음" if distance >= 0 else "낮음")
        )
    return "가격 흐름: " + ", ".join(values) if values else ""


def _investor_row(facts: Dict[str, object]) -> str:
    rows = []
    for field, name in (
        ("foreignNetVolume", "외국인"),
        ("institutionNetVolume", "기관"),
    ):
        value = _number(facts.get(field))
        if value is None:
            continue
        rows.append(
            name + (" 순매수 " if value >= 0 else " 순매도 ")
            + compact_number(abs(value)) + "주"
        )
    return "투자자 수급: " + " · ".join(rows) if rows else ""


def _market_signal_stage(facts: Dict[str, object], stage: str) -> Dict[str, object]:
    coverage = facts.get("marketSignalCoverage") if isinstance(facts.get("marketSignalCoverage"), Mapping) else {}
    payload = coverage.get(stage) if isinstance(coverage.get(stage), Mapping) else {}
    return dict(payload or {})


def _trade_strength_presentation(facts: Dict[str, object]) -> Dict[str, object]:
    stage = _market_signal_stage(facts, "ccnl")
    if not stage:
        return {"visible": True, "basis": "", "reason": ""}
    status = str(stage.get("status") or "").strip().lower()
    usable = status in {"available", "partial", "proxy"} and stage.get("judgementEvidenceUsable") is not False
    quality = str(stage.get("tradeStrengthQualityState") or "").strip().lower()
    basis = ""
    if quality == "confirmed-live":
        basis = "정규장 실시간 원값"
    elif quality in {"confirmed-polled-change", "confirmed-provider-time"}:
        basis = "정규장 누적 원값"
    reason = str(stage.get("tradeStrengthQualityReason") or stage.get("reason") or "").strip()
    return {"visible": usable, "basis": basis, "reason": reason}


def _flow_rows(context: Dict[str, object], limit: int) -> List[str]:
    facts = relation_facts(context)
    relation = relation_context_value(context)
    subject = _mapping(relation.get("subject"))
    market = str(facts.get("market") or subject.get("market") or context.get("market") or "").upper()
    currency = str(facts.get("currency") or ("USD" if market == "US" else "KRW"))
    rows: List[str] = []
    current_price = _number(facts.get("currentPrice"))
    if current_price and current_price > 0:
        rows.append("현재가 " + price_money(current_price, currency))
    if market == "CRYPTO":
        trigger = _mapping(context.get("reasoningDeliveryTrigger")) or _mapping(
            _mapping(context.get("metadata")).get("reasoningDeliveryTrigger")
        )
        transition_facts = _mapping(trigger.get("facts"))
        for raw in transition_facts.get("cryptoTransitions") or []:
            item = _mapping(raw)
            change = _number(item.get("changePct"))
            threshold = _number(item.get("thresholdPct"))
            horizon = {
                "24h": "24시간",
                "7d": "7일",
            }.get(str(item.get("horizon") or "").strip(), "")
            if change is None or not horizon:
                continue
            row = horizon + " 변동 " + signed_pct(change)
            if threshold is not None:
                row += " · 알림 기준 " + signed_pct(abs(threshold) if change >= 0 else -abs(threshold))
            rows.append(row)
        return _unique(rows, limit)
    pnl = _number(facts.get("profitLossRate"))
    quantity = _number(facts.get("quantity"))
    is_holding = (quantity is not None and quantity > 0) or (
        quantity is None and facts.get("isHolding") is True
    )
    if pnl is not None and is_holding:
        rows.append("수익률 " + signed_pct(pnl))
    rows.append(_trend_row(facts))
    volume = _number(facts.get("volume"))
    volume_ratio = _number(facts.get("volumeRatio"))
    if volume and volume > 0:
        volume_text = "거래량 " + compact_number(volume)
        if volume_ratio and volume_ratio > 0:
            volume_text += " · 평균 대비 " + compact_multiple(volume_ratio)
        rows.append(volume_text)
    rows.append(_investor_row(facts))
    strength = _number(facts.get("tradeStrength"))
    strength_presentation = _trade_strength_presentation(facts)
    if strength and strength > 0 and strength_presentation["visible"]:
        label = trade_strength_label(strength)
        strength_row = (
            "체결 흐름: 체결강도 " + _decimal(strength, 1)
            + ((" (" + label + ")") if label else "")
        )
        if strength_presentation["basis"]:
            strength_row += " · " + str(strength_presentation["basis"])
        rows.append(strength_row)
    elif strength and strength > 0 and strength_presentation["reason"]:
        rows.append("체결 흐름: " + str(strength_presentation["reason"]))
    return _unique(rows, limit)


def _threshold_text(field: str, value: object, context: Dict[str, object]) -> str:
    number = _number(value)
    if number is None:
        return _text(value)
    facts = relation_facts(context)
    if field == "currentPrice":
        relation = relation_context_value(context)
        subject = _mapping(relation.get("subject"))
        market = str(facts.get("market") or subject.get("market") or "").upper()
        return price_money(number, str(facts.get("currency") or ("USD" if market == "US" else "KRW")))
    if field in {"priceChangeRate", "ma5Distance", "ma20Distance", "ma60Distance", "us10yYield", "krBaseRate"}:
        return _decimal(number, 2) + "%"
    if field in {"volumeRatio", "timeAdjustedVolumeRatio"}:
        return _decimal(number, 2) + "배"
    if field in {"foreignNetVolume", "institutionNetVolume"}:
        return compact_number(number) + "주"
    if field == "usdKrw":
        return format(round(number, 2), ",").rstrip("0").rstrip(".") + "원"
    return _decimal(number, 2)


def _follow_up_rows(context: Dict[str, object]) -> List[str]:
    from digital_twin.modules.outcomes.contracts import registered_conditions_for_message
    continuity = _mapping(context.get("decisionContinuityPacket"))
    rows = []
    for item in registered_conditions_for_message(context, continuity.get("followUpConditions")):
        condition = _mapping(item)
        status = str(condition.get("status") or "pending").strip().lower()
        if status in {"superseded", "canceled", "expired", "unobservable", "legacy-unverified"}:
            continue
        field = str(condition.get("field") or "").strip()
        operator = str(condition.get("operator") or "").strip()
        if not field or operator not in {">", ">=", "<", "<=", "==", "!="}:
            continue
        threshold = condition.get("threshold")
        if threshold in (None, ""):
            continue
        purpose = {
            "strengthen": "현재 해석을 더 뒷받침",
            "weaken": "현재 해석을 약하게 봄",
            "invalidate": "현재 해석을 취소",
            "switch": "다른 대응을 다시 비교",
        }.get(str(condition.get("purpose") or "").lower(), "다시 판단")
        label = _text(condition.get("label")) or FIELD_LABELS.get(field, "확인 지표")
        outcome = _text(condition.get("onSatisfied"))
        facts = relation_facts(context)
        market = str(facts.get("market") or "").upper()
        clause = customer_follow_up_condition_clause(
            field,
            operator,
            threshold,
            current=condition.get("currentValue"),
            currency=str(facts.get("currency") or ("USD" if market == "US" else "KRW")),
            label=label,
        )
        if not clause:
            continue
        verified = condition.get("transitionVerified") is True
        prefix = "조건 도달 확인" if status in {"satisfied", "invalidated"} and verified else "자동 추적 중"
        row = prefix + " · " + clause + " → " + purpose
        if outcome:
            row += " → " + outcome
        measured = []
        for key, title in (("trackingBaselineValue", "시작"), ("previousValue", "직전 관측"), ("currentValue", "최근 관측")):
            if _number(condition.get(key)) is not None:
                measured.append(title + " " + _threshold_text(field, condition[key], context))
        if measured:
            row = row.rstrip(". ") + ". " + " → ".join(measured)
        from digital_twin.modules.notifications.domain.observation_market_snapshot import clock
        if condition.get("lastSourceAsOf"):
            row += " · 관측 기준 " + clock(condition["lastSourceAsOf"])
        policy = _mapping(condition.get("observationPolicy"))
        required = _number(policy.get("requiredConfirmations"))
        if required is not None and required > 0:
            row += " · 연속 확인 " + str(int(condition.get("confirmationCount") or 0)) + "/" + str(int(required)) + "회"
        if condition.get("observationStatus") == "waiting-fresh-source":
            row += " · 새 원자료 대기"
        elif not measured:
            row += " · 추적 수치 아직 미확인"
        rows.append(row)
    return _unique(rows, 4)


def typedb_observation_telegram_message(
    context: Dict[str, object],
    response: NotificationAIValidatedResponse = None,
    detail_level: str = "concise",
) -> str:
    """Render relation facts only; AI investment judgement uses another module."""

    from digital_twin.modules.notifications.domain.notification.presentation import context_value, material_relation_change, notification_kind

    observation = typedb_context_observation_contract(context)
    target = str(context.get("displayTarget") or context.get("target") or "").strip()
    stage_relations = [
        _mapping(item)
        for item in observation.get("relations") or []
        if isinstance(item, Mapping)
    ]
    relation_label = _text(
        observation.get("selectedRuleLabel")
        or (stage_relations[0].get("label") if stage_relations else "")
        or "중요한 변화"
    )
    label = _notification_intent_label(context) or relation_label
    symbol = str(observation.get("symbol") or context.get("symbol") or "").strip().upper()
    target_name = CRYPTO_DISPLAY_NAMES.get(symbol) or _target_name(target)
    kind = notification_kind("investmentInsight", context)
    headline = kind.icon + " " + ((target_name + " · ") if target_name else "") + kind.label
    presentation = context_observation_evidence_presentation(context)
    projected_rows = customer_evidence_rows(
        context, include_limitations=False, limit=4
    )
    limitation_rows = [
        item for item in projected_rows
        if any(token in item for token in ("부족", "미확인", "확인되지", "신선도", "제외"))
    ]
    relation_ids = list(observation.get("relationIds") or [])
    evidence_rows = _unique([
        *_selected_rule_condition_rows(context, observation, relation_ids),
        *[item for item in projected_rows if item not in limitation_rows],
        *list(presentation.get("confirmedFacts") or []),
    ], 3)
    notification_intent_rule_ids = _notification_intent_rule_ids(context)
    notification_condition_rows = (
        _selected_rule_condition_rows(
            context,
            observation,
            notification_intent_rule_ids,
        )
        if notification_intent_rule_ids
        else []
    )
    trigger_rows = reasoning_trigger_rows(context)
    flow_rows = _flow_rows(context, 3 if detail_level == "concise" else 5)
    follow_up_rows = _follow_up_rows(context)
    relation_diff = _mapping(context_value(context, "ontologyRelationDiff"))
    relation_unchanged_rows: List[str] = []
    if relation_diff and not material_relation_change(context):
        relation_unchanged_rows = [
            (
                "관계 맥락의 일부는 달라졌지만 투자 행동을 바꿀 정도는 아닙니다."
                if relation_diff.get("changed")
                else "관계 유지: 관계 근거와 투자 행동 범위가 이전 확인과 같습니다."
            )
        ]
    rule_summary_rows = _rule_summary_rows(context, observation)
    relation_rows = (
        [] if relation_unchanged_rows
        else _relation_rows(context, observation)
    )
    lead = (
        trigger_rows[0]
        if trigger_rows
        else label + "이 확인됐습니다."
        if label
        else relation_rows[0] if relation_rows
        else "가격·수급·뉴스를 연결해 볼 중요한 변화가 확인됐습니다."
    )
    detail_url = str(context.get("notificationDetailUrl") or "").strip()
    reference = (response.reference_date if response else "") or reference_date(context)
    sent = str(context.get("sentTime") or "").strip()
    delivery_profile = _mapping(context.get("messageDeliveryProfile"))
    level = str(
        delivery_profile.get("level")
        or context.get("messageDeliveryLevel")
        or "beginner"
    ).strip()
    ai_fallback = ai_fallback_disclosure(context)
    news_exclusion = news_exclusion_disclosure(context)
    context["notificationTransparency"] = {
        "aiFallback": ai_fallback,
        "newsExclusion": news_exclusion,
    }
    relation_packet = _mapping(context.get("relationChangeEvidence"))
    relation_sections = None
    compact_follow_up = False
    policy_notice = False
    if relation_packet.get("version") == "relation-change-evidence-v1":
        from digital_twin.modules.notifications.domain.relation_change import relation_change_summary
        from digital_twin.modules.notifications.domain.relation_change_presentation import PRESENTATION_VERSION
        summary = relation_change_summary(relation_packet)
        lead = summary["lead"]
        if summary.get("title"):
            headline = "🔗 " + summary["title"] + (" · " + target_name if target_name else "")
        compact_follow_up = bool(summary.get("compactFollowUp"))
        relation_sections = list(summary["sections"])
        policy_notice = any(key == "policy-context" for key, _, _ in relation_sections)
        if not summary.get("compactFollowUp"):
            relation_sections.insert(-1, ("financial-evidence", "재무 참고 · 보고 기간 기준", financial_evidence_rows(context, include_context=True)))
            relation_sections.insert(-1, ("tracking", "자동으로 확인 중인 조건", follow_up_rows))
        # These sentences are already authored in readable Korean. Repeated
        # beginner substitutions used to obscure hypothesis and rule semantics.
        level = "intermediate"
        context["relationChangePresentationVersion"] = PRESENTATION_VERSION
        transitions = relation_packet.get("transitions") or []
        if transitions and all(row.get("changeCategory") == "reassessment" for row in transitions):
            headline = "🔎 분석 재평가"
    document = CustomerInvestmentDocument(
        role="typedb-observation",
        headline=headline,
        target=target,
        role_label="앞선 알림의 근거를 계속 확인할 수 있는지 안내합니다." if kind.key == "data-status" else "관리 기준의 적용 변화와 필요한 대응 점검을 안내합니다." if policy_notice else "가설과 규칙, 실제 측정값을 함께 확인하는 관계 변화 알림입니다." if relation_sections else "관계 분석 결과 · 관계가 바뀌었는지와 기존 근거가 유지됐는지를 구분해 보여드립니다.",
        lead=lead,
        sections=tuple(
            CustomerInvestmentSection(key, title, tuple(rows))
            for key, title, rows in (relation_sections or (
                ("change", "무엇이 달라졌나요", [*trigger_rows, *relation_rows]),
                ("relation-status", "관계 판단", relation_unchanged_rows),
                (
                    "rules",
                    "확인된 관계" if stage_relations else "사용된 규칙",
                    rule_summary_rows,
                ),
                ("importance", "왜 중요한가요", [*notification_condition_rows, *evidence_rows]),
                ("financial-evidence", financial_evidence_title(context), financial_evidence_rows(context)),
                ("tracking", "시스템이 추적 중", follow_up_rows),
                (
                    "next-update",
                    "다음 알림",
                    [
                        "추적 조건에 도달하면 최신 가격·수급·뉴스를 다시 연결해 결과를 알려드립니다."
                    ] if follow_up_rows else [
                        "새로운 근거 변화가 확인되면 발송 간격을 확인해 알려드립니다. AI 관찰은 별도로 진행됩니다."
                    ],
                ),
                ("current", "현재 상황", flow_rows),
                ("limitations", "자료 참고", limitation_rows[:1]),
                (
                    "analysis-source",
                    "AI 사용 상태",
                    [ai_fallback.get("userMessage")] if ai_fallback.get("used") else [],
                ),
                (
                    "excluded-evidence",
                    "뉴스·공시 제외 사유",
                    [news_exclusion.get("summary"), *news_exclusion.get("rows", [])]
                    if news_exclusion.get("excludedCount") or news_exclusion.get("omittedForBudgetCount")
                    else [],
                ),
            ))
            if rows
        ),
        detail_url=detail_url,
        links=() if compact_follow_up else financial_evidence_links(context),
        reference_at=str(reference or ""),
        sent_at=sent,
        notification_number=str(context.get("notificationNumber") or ""),
        language_level=level,
    )
    normalized = normalized_customer_investment_document(document)
    if relation_sections and not compact_follow_up and kind.key != "data-status":
        from digital_twin.modules.notifications.domain.rulebox_notification_summary import compact_rulebox_summary
        summary_packet = relation_packet
        if not ((relation_packet.get("current") or {}).get("decisionBrief") or {}).get("judgment"):
            from digital_twin.modules.decisions.contracts import rulebox_decision_brief
            brief = rulebox_decision_brief(context)
            current = relation_packet.get("current") or {}
            if brief and all(brief.get(k) == current.get(k) for k in ("accountId", "symbol", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId")):
                summary_packet = {**relation_packet, "current": {**current, "decisionBrief": brief}}
        from digital_twin.modules.notifications.domain.rule_notice_check_title import rule_notice_headline
        from digital_twin.modules.notifications.domain.investment_notice_perspective import investment_perspective
        base_compact = compact_rulebox_summary(summary_packet)
        compact = investment_perspective(base_compact, summary_packet)

        def compact_document_for(view):
            headline = rule_notice_headline(view["checkTitle"], target_name) if view.get("checkTitle") else ""
            return normalized_customer_investment_document(replace(
                document, layout="compact-rulebox-v1", role_label="", target="", lead=view["lead"], links=(),
                headline=headline or document.headline,
                sections=tuple(CustomerInvestmentSection(key, title, tuple(rows)) for key, title, rows in view["sections"]),
            ))

        compact_document = compact_document_for(compact)
        if compact is not base_compact and customer_investment_document_quality(compact_document)["status"] != "passed":
            # Never discard required rule evidence to fit a synthesized lead.
            compact = base_compact
            compact_document = compact_document_for(compact)
        check_headline = (rule_notice_headline(compact["checkTitle"], target_name)
                          if compact.get("checkTitle") else "")
        if compact.get("decisionChange"):
            normalized = replace(normalized, headline="🔗 " + compact["title"] + (" · " + target_name if target_name else ""),
                                 lead=compact["lead"])
        if check_headline:
            normalized = replace(normalized, headline=check_headline)
        if compact.get("ruleChecks"):
            from digital_twin.modules.notifications.domain.relation_notice_focus import plain_change_state
            story = compact["ruleDecisionStory"]
            rows = tuple(CustomerInvestmentSection(
                "rule-detail-" + str(i), rule["title"],
                tuple(filter(None, (plain_change_state(rule["state"]), rule["role"], rule["meaning"])))
                + tuple(rule["values"] or ["이번 판정의 비교 수치가 확인되지 않았습니다."])
                + tuple("다음 확인 · " + check for check in rule["checks"])
                + ("과거 성과 · " + rule["performance"],),
            ) for i, rule in enumerate(compact["ruleChecks"], 1))
            # Rule-specific outcomes are already explained with their own witness.
            entry_wait_rows = tuple(CustomerInvestmentSection(key, title, tuple(values))
                                    for key, title, values in compact["sections"] if key == "entry-wait-change")
            normalized = normalized_customer_investment_document(replace(normalized, lead=compact["lead"], sections=(
                CustomerInvestmentSection("rule-story-reason", "이번 알림이 온 이유", (story["reason"],)),
                *entry_wait_rows, *rows, CustomerInvestmentSection("rule-story-next", "종합 판단을 다시 볼 조건", tuple(story["nextChecks"])),
                *(section for section in normalized.sections if section.key not in {"decision-qualification", "entry-wait-change"}),
            )))
        elif compact.get("qualificationDetails"):
            normalized = normalized_customer_investment_document(replace(normalized, sections=(
                *normalized.sections,
                CustomerInvestmentSection("decision-qualification", "과거 검증 결과", tuple(compact["qualificationDetails"])),
            )))
        context["customerInvestmentDetailDocument"] = normalized.to_dict()
        context["customerInvestmentDetailText"] = render_customer_investment_document(normalized)
        context["customerInvestmentDetailDocumentQuality"] = customer_investment_document_quality(normalized)
        context["ruleboxNotificationSummary"] = compact
        normalized = compact_document
    context["customerInvestmentDocument"] = normalized.to_dict()
    context["customerInvestmentDocumentQuality"] = customer_investment_document_quality(
        normalized, required_sections=("notification-purpose", "decision-impact", "next-check-contract")
        if relation_packet.get("customerEvents") and not (context.get("ruleboxNotificationSummary") or {}).get("ruleChecks") else (),
    )
    return render_customer_investment_document(normalized)
