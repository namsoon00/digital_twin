"""Channel selection and delivery isolated from workflow orchestration."""

from typing import Callable, Dict
from copy import deepcopy
import hashlib
from contextlib import nullcontext

from digital_twin.modules.notifications.domain.message_types import AI_CUSTOMER_DELIVERY_MESSAGE_TYPES, AI_RESEARCH_DELIVERY_MESSAGE_TYPES, AI_OBSERVATION_DIAGNOSTIC, ONTOLOGY_REASONING_QUEUE, is_operations_delivery_message_type
from digital_twin.modules.notifications.domain.investment_notice_signal import apply_investment_notice_signal
from digital_twin.modules.notifications.domain.notifications import NotificationJob
from digital_twin.modules.notifications.domain.relation_follow_up import delivery_snapshot
from digital_twin.modules.notifications.domain.delivery_suppression import NotificationDeliverySuppressed
from digital_twin.modules.notifications.domain.investment_conversation import relation_parent_job_id
from digital_twin.modules.notifications.domain.delivered_insight_context import subject as delivered_subject
from digital_twin.modules.outcomes.contracts import notification_timing_contract


class NotificationDispatchService:
    def __init__(
        self,
        queue,
        notifier_factory: Callable,
        operations_notifier_factory: Callable = None,
        delivery_guard: Callable = None,
        ai_research_notifier_factory: Callable = None,
    ):
        self.queue = queue
        self.notifier_factory = notifier_factory
        self.operations_notifier_factory = operations_notifier_factory
        self.delivery_guard = delivery_guard
        self.ai_research_notifier_factory = ai_research_notifier_factory

    def deliver(self, job: NotificationJob, accounts: Dict[str, object], message: str) -> None:
        with self.delivery_guard(job, message) if self.delivery_guard else nullcontext():
            self._deliver(job, accounts, message)

    def _deliver(self, job: NotificationJob, accounts: Dict[str, object], message: str) -> None:
        operations_delivery = is_operations_delivery_message_type(job.message_type)
        if not operations_delivery and (job.account_id or job.message_type in AI_CUSTOMER_DELIVERY_MESSAGE_TYPES) and job.account_id not in accounts:
            raise RuntimeError("알림 수신 계정을 찾을 수 없어 다른 계정으로 대체 발송하지 않았습니다.")
        account = None if job.message_type in {AI_OBSERVATION_DIAGNOSTIC, "aiActivity"} else accounts.get(job.account_id)
        # Customer conclusions use the account's sender even when legacy research
        # subscriptions or an injected factory still include their message types.
        notifier = (self.ai_research_notifier_factory(job.message_type, account)
                    if self.ai_research_notifier_factory and job.message_type in AI_RESEARCH_DELIVERY_MESSAGE_TYPES else None)
        dedicated_research = notifier is not None
        if job.message_type == "aiActivity" and not dedicated_research:
            raise RuntimeError("AI 알림 전용 봇이 없어 다른 채널로 대체 발송하지 않았습니다.")
        if notifier is None and operations_delivery:
            if job.message_type in {ONTOLOGY_REASONING_QUEUE, AI_OBSERVATION_DIAGNOSTIC} and not self.operations_notifier_factory:
                raise RuntimeError("운영 알림 전송기가 구성되지 않아 계정 채널로 대체 발송하지 않았습니다.")
            factory = self.operations_notifier_factory or self.notifier_factory
        elif notifier is None:
            factory = self.notifier_factory
        audience = "operations" if operations_delivery else "account"
        channel = "operationsTelegram" if operations_delivery else "accountNotification"
        context = dict(job.context or {})
        # Unverified drafts must never fall back to an account's destination.
        if notifier is None:
            notifier = factory(account)
        context["deliveryRoute"] = "ai-research" if dedicated_research else "operations" if operations_delivery else "account"
        research = job.message_type == "researchProgress"
        diagnostic = job.message_type == AI_OBSERVATION_DIAGNOSTIC and bool(context.get("aiDiagnosticProgress"))
        investment = ((context.get("notificationConversation") or {}).get("version") == "investment-conversation-v1"
                      and not context.get("notificationReplayPreserveOriginal"))
        threaded = (research or investment or diagnostic) and getattr(notifier, "supports_research_replies", False) is True
        if diagnostic and not threaded:
            raise NotificationDeliverySuppressed("원본 초안에 답글로 연결할 수 있는 전송기가 필요합니다.")
        changes = (context.get("relationChangeEvidence") or {}).get("transitions") or []
        if (job.message_type == "investmentInsight" and changes
                and all(row.get("changeCategory") == "data-availability" for row in changes)
                and not ((context.get("transportDelivery") or {}).get("checkpoint") or {}).get("messageIds")
                and not context.get("notificationReplayPreserveOriginal")
                and (not threaded or not relation_parent_job_id(job))):
            raise NotificationDeliverySuppressed("원본 알림에 답글로 연결할 수 없어 자료 안내는 웹 이력에 남깁니다.")
        thread = getattr(self.queue, "diagnostic_delivery_thread" if diagnostic else "research_delivery_thread" if research else "investment_delivery_thread", None)
        with thread(job, notifier.destination_fingerprint) if threaded else nullcontext() as reply_id:
            self._send(job, notifier, message, audience, channel, context, reply_id, threaded)

    def _send(self, job, notifier, message, audience, channel, context, reply_id, threaded):
        resumable = getattr(notifier, "supports_delivery_checkpoints", False) is True
        persist_progress = getattr(self.queue, "save_delivery_progress", None) or getattr(self.queue, "update", None)
        progress = dict(context.get("transportDelivery") or {})
        quality = context.get("finalRuleEvidenceQuality") or {}
        if not progress.get("message") and not context.get("notificationReplayPreserveOriginal"):
            packet = context.get("relationChangeEvidence") or {}
            if ((context.get("ruleEvidenceRequired") or packet.get("customerEvents"))
                    and quality.get("textSha256") != hashlib.sha256(message.encode()).hexdigest()):
                from .final_rule_evidence import ensure_final_rule_evidence
                message = ensure_final_rule_evidence(message, context, job.account_id)
            message = apply_investment_notice_signal(message, job.message_type, context, job.account_id)
            if context.get("finalRuleEvidenceQuality"):
                context["finalRuleEvidenceQuality"]["textSha256"] = hashlib.sha256(message.encode()).hexdigest()
            job.text = message
        if resumable:
            # Freeze the exact artifact before the first external side effect.
            # Later render-time clocks or enrichment cannot change chunk offsets.
            message = str(progress.get("message") or message)
            progress["message"] = message
            if context.get("aiControlRenderedAt"):
                progress["aiControlRenderedAt"] = context["aiControlRenderedAt"]
            if progress.get("relationChangeEvidence"):
                context["relationChangeEvidence"] = deepcopy(progress["relationChangeEvidence"])
            elif context.get("relationChangeEvidence"):
                progress["relationChangeEvidence"] = deepcopy(context["relationChangeEvidence"])
            context["transportDelivery"] = progress
        context.pop("deliveryRetryAfterSeconds", None)
        context["deliveryAudience"] = audience
        context["deliveryChannel"] = channel
        job.context = context
        if resumable:
            persist_progress(job)
        attempt_id = ""
        message_bytes = str(message or "").encode("utf-8")
        rendered_audit = {"messageBytes": len(message_bytes),
            "deliveryRoute": context.get("deliveryRoute", ""),
            "accountId": job.account_id, "messageType": job.message_type,
            "messageSha256": hashlib.sha256(message_bytes).hexdigest(),
            "renderedMessage": str(message or "") if len(message_bytes) <= 65536 else "",
            "renderedMessageStatus": "complete" if len(message_bytes) <= 65536 else "oversize-hash-only",
            "inferenceGenerationId": context.get("inferenceGenerationId") or "",
            "deliveryBaseline": context.get("investmentInsightDeliveryHistory") or {}}
        if context.get("notificationConversation"):
            rendered_audit["notificationConversation"] = context["notificationConversation"]
        if context.get("finalRuleEvidenceQuality"):
            rendered_audit["finalRuleEvidenceQuality"] = dict(context["finalRuleEvidenceQuality"])
        if delivered_subject(job):
            rendered_audit["notificationSubject"] = delivered_subject(job)
        relation_change = context.get("relationChangeEvidence") or {}
        if context.get("aiControlDeliverySnapshot"):
            rendered_audit["aiControlObservation"] = context["aiControlDeliverySnapshot"]
        if job.message_type == AI_OBSERVATION_DIAGNOSTIC:
            diagnostic = context.get("aiObservationDiagnostic") or {}
            rendered_audit["aiObservationDiagnostic"] = {
                key: diagnostic.get(key) for key in ("version", "taskId", "symbol", "reasons", "executionInputId")}
            if context.get("aiDiagnosticProgress"):
                rendered_audit["aiDiagnosticProgress"] = context["aiDiagnosticProgress"]
        if job.message_type == "aiActivity":
            activity = context.get("aiActivity") or {}
            rendered_audit["aiActivity"] = {key: activity.get(key) for key in ("version", "eventId", "stage", "at", "taskId")}
        if job.message_type == "aiReport":
            rendered_audit["aiPortfolioReport"] = {key: context["aiPortfolioReport"][key]
                for key in ("version", "reportId", "reportHash", "summaryHash")}
        if relation_change.get("version") and relation_change.get("current"):
            # The receipt outlives the large job payload. Preserve the exact
            # last-delivered facts for the next customer comparison.
            rendered_audit["relationChangeSnapshot"] = delivery_snapshot(relation_change, job.job_id, job.account_id)
            rendered_audit["relationChangeSubjectKey"] = context.get("deliverySubjectGroupKey") or ""
            if not context.get("notificationReplayPreserveOriginal"):
                timing = notification_timing_contract(relation_change)
                if timing:
                    rendered_audit["notificationTiming"] = timing
        if hasattr(self.queue, "start_delivery_attempt"):
            attempt_id = self.queue.start_delivery_attempt(
                job,
                channel,
                audience,
                rendered_audit,
            )
        def save_checkpoint(checkpoint):
            current = dict(job.context or {})
            current["transportDelivery"] = {**progress, "message": message, "checkpoint": checkpoint}
            job.context = current
            if threaded:
                save = (self.queue.save_diagnostic_delivery_progress if current.get("aiDiagnosticProgress")
                        else self.queue.save_research_delivery_progress if job.message_type == "researchProgress"
                        else self.queue.save_investment_delivery_progress)
                save(job, notifier.destination_fingerprint, checkpoint)
            else:
                persist_progress(job)

        try:
            document = (context.get("aiPortfolioReport") or {}).get("document") if job.message_type == "aiReport" else None
            if document:
                send_report = getattr(notifier, "send_report_resumable", None)
                if not callable(send_report):
                    raise RuntimeError("고객 알림 채널이 보고서 전문 첨부를 지원하지 않습니다.")
                delivery = send_report(message, document, checkpoint=progress.get("checkpoint"), on_checkpoint=save_checkpoint)
            else:
                delivery = (
                    notifier.send_resumable(message, checkpoint=progress.get("checkpoint"), on_checkpoint=save_checkpoint,
                        **({"reply_to_message_id": reply_id} if threaded else {}))
                    if resumable else notifier.send(message)
                )
        except Exception as error:
            if attempt_id and hasattr(self.queue, "complete_delivery_attempt"):
                self.queue.complete_delivery_attempt(job, attempt_id, False, reason=str(error), metadata=rendered_audit)
            raise
        provider = str(getattr(delivery, "label", "") or "")
        reason = str(getattr(delivery, "reason", "") or "")
        receipt_metadata = dict(getattr(delivery, "metadata", {}) or {})
        receipt_metadata.update(rendered_audit)
        context = dict(job.context or {})
        context["deliveryProvider"] = provider
        context["deliveryRetryAfterSeconds"] = receipt_metadata.get("retryAfterSeconds") or 0
        if reason:
            context["deliveryNote"] = reason
        if attempt_id:
            context["deliveryAttemptId"] = attempt_id
        job.context = context
        delivered = bool(getattr(delivery, "delivered", False))
        if attempt_id and hasattr(self.queue, "complete_delivery_attempt"):
            self.queue.complete_delivery_attempt(
                job,
                attempt_id,
                delivered,
                provider=provider,
                reason=reason,
                metadata=receipt_metadata,
            )
        if not delivered:
            raise RuntimeError(reason or "notification delivery failed")
