"""Customer notification kinds, independent of legacy queue policy keys."""

from dataclasses import dataclass
from typing import Mapping


PRESENTATION_VERSION = "notification-presentation-v4"


@dataclass(frozen=True)
class NotificationKind:
    key: str
    label: str
    icon: str


NOTIFICATION_KINDS = {
    item.key: item for item in (
        NotificationKind("price-change", "시세 변화", "📊"),
        NotificationKind("relation-change", "관계 변화", "🔗"),
        NotificationKind("data-status", "자료 상태", "🗂️"),
        NotificationKind("ai-interpretation", "AI 해석", "🧠"),
        NotificationKind("investment-decision", "투자 판단", "🧭"),
        NotificationKind("news", "뉴스·공시", "📰"),
        NotificationKind("account-change", "계좌 변화", "💼"),
        NotificationKind("holdings", "보유 현황", "📋"),
        NotificationKind("calendar", "투자 일정", "🗓️"),
        NotificationKind("operations", "운영 상태", "⚙️"),
        NotificationKind("report", "개발·검토 보고", "📦"),
        NotificationKind("research-progress", "연구 진행", "🔬"),
        NotificationKind("company-change-report", "기업 보고서", "📑"),
        NotificationKind("ai-report", "AI 보고서", "🤖"),
        NotificationKind("paper-study-report", "모의투자 리포트", "🧪"),
        NotificationKind("notice", "알림", "🔔"),
    )
}

LEGACY_KINDS = {
    "aiReport": "ai-report",
    "paperStudyReport": "paper-study-report",
    "researchProgress": "research-progress",
    "aiObservation": "ai-interpretation",
    "aiObservationDiagnostic": "report",
    "marketObservation": "price-change",
    "newsDigest": "news",
    "informationUpdate": "news",
    "externalDartDisclosure": "news",
    "portfolioActivityObservation": "account-change",
    "portfolioHoldingsSnapshot": "holdings",
    "investmentCalendarReminder": "calendar",
    "ontologyInferenceMissing": "operations",
    "ontologyReasoningQueue": "operations",
    "investmentAlertCoverage": "operations",
    "operationalStorageCapacity": "operations",
    "monitorHeartbeat": "operations",
    "monitorConnection": "operations",
    "externalDataConnection": "operations",
    "modelReview": "report",
    "workHandoff": "report",
    "operatorReasoningReport": "report",
    "ontologyLabExperiment": "report",
}

DEFAULT_POLICY_TYPES = {
    "ai-report": "aiReport",
    "paper-study-report": "paperStudyReport",
    "research-progress": "researchProgress",
    "price-change": "marketObservation", "relation-change": "investmentInsight", "data-status": "investmentInsight",
    "ai-interpretation": "investmentInsight", "investment-decision": "investmentInsight",
    "news": "newsDigest", "account-change": "portfolioActivityObservation",
    "holdings": "portfolioHoldingsSnapshot", "calendar": "investmentCalendarReminder",
    "operations": "notification", "report": "workHandoff", "notice": "notification",
    "company-change-report": "informationUpdate",
}


def mapping(value: object) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def context_value(context: Mapping, key: str):
    value = context.get(key)
    return value if value not in (None, "", {}, []) else mapping(context.get("metadata")).get(key)


def material_relation_change(context: Mapping) -> bool:
    """Return true only for a customer-relevant semantic relation transition."""

    values = mapping(context)
    diff = mapping(context_value(values, "ontologyRelationDiff"))
    transition = mapping(context_value(values, "relationLifecycleTransition"))
    decision_transition = mapping(diff.get("decisionTransition"))
    nested_lifecycle = mapping(decision_transition.get("relationLifecycleTransition"))
    return bool(
        transition.get("material")
        or nested_lifecycle.get("material")
        or decision_transition.get("material")
        or diff.get("material")
        or (
            diff.get("changed")
            and (
                diff.get("changeClass") == "material"
                or bool(diff.get("materialComponents"))
            )
        )
    )


def notification_kind(message_type: str, context: Mapping = None) -> NotificationKind:
    """Read upstream authority; neither choose an action nor admit delivery."""

    values = mapping(context)
    content = mapping(values.get("notificationContent"))
    requested = str(content.get("kind") or "").strip()
    writer = mapping(context_value(values, "notificationWriterProvenance"))
    ai_authored = writer.get("aiAuthored") is True
    response = (
        mapping(context_value(values, "notificationAiValidatedResponse"))
        or mapping(context_value(values, "validatedDecisionResponse"))
        or mapping(context_value(values, "notificationInferenceResponse"))
    )
    publication = mapping(context_value(values, "decisionPublication"))
    mode = str(context_value(values, "notificationDecisionMode") or "")
    action = str(response.get("action") or "").upper()
    narrative_only = (
        requested == "ai-interpretation"
        or mode in {"typedb-context-observation", "typedb-review-observation", "context-narrative"}
        or str(writer.get("writerRole") or "") in {"narrative-only", "context-narrative"}
        or str(publication.get("outcomeKind") or "").upper() in {"OBSERVATION", "REVIEW_ONLY", "ABSTAIN"}
        or action == "NO_ACTION"
    )
    if message_type == "investmentInsight" or requested in {"investment-decision", "ai-interpretation"}:
        if not narrative_only and action in {"BUY", "ADD", "HOLD", "WATCH", "TRIM", "SELL", "AVOID"}:
            return NOTIFICATION_KINDS["investment-decision"]
        if ai_authored:
            return NOTIFICATION_KINDS["ai-interpretation"]
        packet = mapping(values.get("relationChangeEvidence"))
        changes = packet.get("transitions") or []
        if changes and all(mapping(row).get("changeCategory") == "data-availability" for row in changes):
            from digital_twin.modules.notifications.domain.relation_follow_up_presentation import data_follow_up_label
            return NotificationKind("data-status", data_follow_up_label(changes), "↪")
        events = packet.get("customerEvents") or []
        if (mapping(packet.get("current")).get("proofIdentityVerified") and events
                and all(mapping(row).get("eligible") is True and mapping(row).get("purpose")
                        in {"management-policy", "execution-constraint"} for row in events)):
            # Keep the existing queue/transport kind while retaining the
            # admitted event's purpose through the final heading decorator.
            label = "관리 기준 점검" if any(row.get("purpose") == "management-policy" for row in events) else "거래 제약 확인"
            return NotificationKind("relation-change", label, "🔗")
        rules = mapping(context_value(values, "ontologyRelationContext"))
        if not rules and not mode and requested != "relation-change":
            return NOTIFICATION_KINDS["notice"]
        # A price trigger does not turn a relation analysis into a raw quote
        # alert. The body describes whether those relations changed or held.
        return NOTIFICATION_KINDS["relation-change"]
    if requested:
        return NOTIFICATION_KINDS.get(requested, NOTIFICATION_KINDS["notice"])
    return NOTIFICATION_KINDS[LEGACY_KINDS.get(message_type, "notice")]


def presentation_metadata(message_type: str, context: Mapping = None) -> dict:
    values = mapping(context)
    content = mapping(values.get("notificationContent"))
    kind = notification_kind(message_type, values)
    subject = content.get("subject") or context_value(values, "notificationSubject")
    if isinstance(subject, Mapping):
        subject = subject.get("name") or subject.get("symbol") or ""
    subject = str(
        subject or context_value(values, "symbolDisplayName")
        or context_value(values, "displayTarget") or context_value(values, "target")
        or context_value(values, "rawSymbol") or context_value(values, "symbol") or ""
    ).strip()
    if "/" in subject:
        subject = subject.split("/", 1)[0].strip()
    return {
        "version": PRESENTATION_VERSION,
        "kind": kind.key,
        "label": kind.label,
        "icon": kind.icon,
        "subject": subject,
        "policyMessageType": str(message_type or "notification"),
    }
