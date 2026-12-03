import html
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List
from zoneinfo import ZoneInfo

from digital_twin.shared_kernel.events import DomainEvent
from digital_twin.modules.investment_calendar.domain.events import investment_calendar_event_removed_event, investment_calendar_event_saved_event, investment_calendar_reminder_due_event
from digital_twin.modules.reasoning.contracts import ontology_reasoning_requested_event
from digital_twin.modules.investment_calendar.domain.investment_calendar import DEFAULT_EVENT_TIMEZONE, EVENT_TYPE_LABELS, InvestmentCalendarEvent, InvestmentCalendarReminder, due_reminders_for_event, event_materiality_level, event_type_label, parse_utc, source_backed_event_id, utc_iso
from digital_twin.modules.decisions.contracts import event_strategy_guidance, merge_strategy_context, strategy_message_lines
from digital_twin.modules.reasoning.contracts import investment_calendar_source_fact
from digital_twin.modules.notifications.contracts import INVESTMENT_CALENDAR_REMINDER
from digital_twin.modules.notifications.contracts import NotificationJob
from digital_twin.modules.portfolio.contracts import utc_now_iso
from digital_twin.modules.read_models.public import enrich_symbol_display_records


DISABLED_VALUES = {"0", "false", "no", "off", "disabled"}
DEFAULT_VISIBLE_EVENT_STATUSES = {"active", "tentative"}


def unique_calendar_events(events: Iterable[InvestmentCalendarEvent]) -> List[InvestmentCalendarEvent]:
    """Collapse legacy replay rows only when their provider identity matches."""

    selected: Dict[str, InvestmentCalendarEvent] = {}
    for event in events or []:
        identity = source_backed_event_id(event.to_dict(), event.event_type, event.symbols) or event.event_id
        current = selected.get(identity)
        if not current or (event.updated_at, event.created_at, event.event_id) > (
            current.updated_at,
            current.created_at,
            current.event_id,
        ):
            selected[identity] = event
    return sorted(
        selected.values(),
        key=lambda event: (event.starts_at, -int(event.importance or 0), event.event_id),
    )


def truthy(value: object, default: bool = True) -> bool:
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return default
    return text not in DISABLED_VALUES


def int_setting(settings: Dict[str, object], key: str, fallback: int, lower: int = 1, upper: int = 100000) -> int:
    try:
        parsed = int(float(str((settings or {}).get(key) or "").strip()))
    except ValueError:
        parsed = fallback
    return max(lower, min(upper, parsed))


def clean_text(value: object, limit: int = 500) -> str:
    return " ".join(str(value or "").split()).strip()[:limit].rstrip()


def publish_event(publisher, event: DomainEvent) -> DomainEvent:
    if not publisher:
        return event
    if hasattr(publisher, "publish"):
        publisher.publish(event)
    else:
        publisher.handle(event)
    return event


def kst_text(value: object, timezone_name: str = DEFAULT_EVENT_TIMEZONE) -> str:
    parsed = parse_utc(value)
    if not parsed:
        return clean_text(value)
    zone = ZoneInfo(timezone_name or DEFAULT_EVENT_TIMEZONE)
    return parsed.astimezone(zone).strftime("%Y-%m-%d %H:%M ") + str(timezone_name or DEFAULT_EVENT_TIMEZONE)


def offset_text(offset_minutes: int) -> str:
    minutes = int(offset_minutes or 0)
    if minutes <= 0:
        return "시작 시각"
    if minutes % 1440 == 0:
        return "D-" + str(minutes // 1440)
    if minutes % 60 == 0:
        return "H-" + str(minutes // 60)
    return str(minutes) + "분 전"


def severity_for_importance(importance: int) -> str:
    value = int(importance or 0)
    if value >= 85:
        return "ALERT"
    if value >= 60:
        return "WATCH"
    return "INFO"


def html_line(label: str, value: object) -> str:
    text = clean_text(value, 1000)
    if not text:
        return ""
    return "• <b>" + html.escape(label, quote=False) + "</b>: " + html.escape(text, quote=False)


def macro_reminder_lines(reminder: InvestmentCalendarReminder) -> List[str]:
    event = reminder.event
    payload = event.payload or {}
    state = payload.get("timeState")
    fred_bls = (payload.get("dateSource") == "fred-release-dates-from-source"
                and payload.get("underlyingSourceProvider") == "BLS")
    local = kst_text(event.starts_at, event.timezone)
    korean = kst_text(event.starts_at, "Asia/Seoul").replace(" Asia/Seoul", " KST")
    offset = offset_text(reminder.offset_minutes) if reminder.offset_minutes else "일정 안내"
    lines = [html_line("일정 알림", event.title + " · " + offset)]
    if event.all_day or state == "dateOnly":
        lines.append(html_line("일정일 (현지 기준)", local.split()[0]))
    elif state in {"operationalDefault", "estimatedDefault"}:
        lines.append(html_line("발표 시각 미확인", korean + (" 예상" if fred_bls else " (알림 계산용 시각)")))
    else:
        lines.append(html_line("발표 예정" if state in {"official", "sourceProvided"} else "등록된 일정", korean))
    if fred_bls and state == "operationalDefault":
        lines.append("발표일은 FRED에서 확인했습니다. 미국 노동통계국(BLS)의 공식 발표 시각은 직접 확인하지 못해 통상 발표 시각을 표시합니다.")
    elif event.notes:
        lines.append(html_line("참고", event.notes))
    checks = {
        "employment": "고용 지표가 시장 예상과 얼마나 달랐는지 확인하세요.",
        "cpi": "소비자물가 상승률이 시장 예상과 얼마나 달랐는지 확인하세요.",
    }
    check = ("금리 결정과 중앙은행의 설명을 확인하세요." if event.event_type == "centralBank"
             else checks.get(payload.get("indicator"), "발표된 수치를 시장 예상과 비교하세요."))
    return [*lines, html_line("발표 후 확인", check), "일정 안내이며 매수·매도 신호가 아닙니다."]


def unique_delivery_accounts(accounts: Iterable[object]) -> List[object]:
    selected = []
    seen = set()
    for account in accounts or []:
        key = (
            str(getattr(account, "notify_provider", "") or "").lower(),
            getattr(account, "telegram_bot_token", "") or "",
            getattr(account, "telegram_chat_id", "") or "",
        )
        if not key[1] and not key[2]:
            key = ("account", getattr(account, "account_id", "") or "")
        if key in seen:
            continue
        seen.add(key)
        selected.append(account)
    return selected


class InvestmentCalendarService:
    def __init__(
        self,
        repository,
        account_repository=None,
        notification_queue=None,
        settings: Dict[str, object] = None,
        event_publisher=None,
        symbol_repository=None,
        reasoning_source_fact_store=None,
        release_reader=None,
        candidate_reader=None,
        sync_status_reader=None,
    ):
        self.repository = repository
        self.account_repository = account_repository
        self.notification_queue = notification_queue
        self.settings = dict(settings or {})
        self.event_publisher = event_publisher
        self.symbol_repository = symbol_repository
        self.reasoning_source_fact_store = reasoning_source_fact_store
        self.release_reader = release_reader
        self.candidate_reader = candidate_reader
        self.sync_status_reader = sync_status_reader

    def enabled(self) -> bool:
        return truthy(self.settings.get("investmentCalendarEnabled"), True)

    def reminder_lookback_minutes(self) -> int:
        return int_setting(self.settings, "investmentCalendarReminderLookbackMinutes", 180, 1, 1440)

    def default_window_days(self) -> int:
        return int_setting(self.settings, "investmentCalendarDefaultWindowDays", 45, 1, 366)

    def get_event(self, event_id):
        from digital_twin.modules.investment_calendar.domain.release_information import calendar_release_information
        if str(event_id).startswith("candidate:") and self.candidate_reader:
            from digital_twin.modules.investment_calendar.domain.earnings_schedule_projection import candidate_calendar_row
            candidate = self.candidate_reader.get(str(event_id).removeprefix("candidate:"))
            row = candidate_calendar_row(candidate) if candidate else None
            return enrich_symbol_display_records([row], self.symbol_repository)[0] if row else None
        event = self.repository.get(event_id)
        if not event:
            return None
        row = enrich_symbol_display_records([event.to_dict()], self.symbol_repository)[0]
        try:
            snapshot = self.release_reader() if self.release_reader else {}
        except Exception:
            snapshot = {"error": "공식 결과 저장소 조회 실패"}
        row["releaseInformation"] = calendar_release_information(row, snapshot,
            enabled=truthy(self.settings.get("externalOfficialReleaseEnabled"), True) and truthy(self.settings.get("externalDataPlatformEnabled"), True))
        return row

    def list_events(self, query: Dict[str, object] = None) -> Dict[str, object]:
        query = query if isinstance(query, dict) else {}
        now = datetime.now(timezone.utc)
        from_at = clean_text(query.get("from") or query.get("fromAt") or "")
        to_at = clean_text(query.get("to") or query.get("toAt") or "")
        if not from_at:
            # The operational calendar opens on future work.  Historical
            # events remain reachable through an explicit date range rather
            # than appearing as active work by default.
            from_at = utc_iso(now)
        if not to_at:
            to_at = utc_iso(now + timedelta(days=self.default_window_days()))
        limit = int_setting(query, "limit", 200, 1, 500)
        requested_status = clean_text(query.get("status") or "")
        include_inactive = truthy(query.get("includeInactive"), False)
        events = self.repository.list(
            from_at=from_at,
            to_at=to_at,
            status=requested_status,
            symbol=clean_text(query.get("symbol") or "").upper(),
            event_type=clean_text(query.get("eventType") or query.get("event_type") or ""),
            limit=limit if requested_status or include_inactive else 500,
        )
        if not requested_status and not include_inactive:
            events = [event for event in events if event.status in DEFAULT_VISIBLE_EVENT_STATUSES]
        events = unique_calendar_events(events)
        official_rows = [event.to_dict() for event in events]
        events = events[:limit]
        summary = dict(self.repository.summary() or {})
        summary["storedTotal"] = int(summary.get("total") or 0)
        summary["storedByType"] = list(summary.get("byType") or [])
        event_rows = enrich_symbol_display_records(
            [event.to_dict() for event in events],
            self.symbol_repository,
        )
        from digital_twin.modules.investment_calendar.domain.release_information import calendar_release_information

        release_snapshot = {}
        if self.release_reader and events:
            try:
                release_snapshot = self.release_reader()
            except Exception:  # Read failures are not evidence that a release did not occur.
                release_snapshot = {"error": "공식 결과 저장소 조회 실패"}
        for row in event_rows:
            row["releaseInformation"] = calendar_release_information(
                row, release_snapshot, now,
                enabled=truthy(self.settings.get("externalOfficialReleaseEnabled"), True)
                and truthy(self.settings.get("externalDataPlatformEnabled"), True),
            )
        candidate_error = ""
        if truthy(query.get("includeCandidates"), False) and self.candidate_reader and requested_status in {"", "tentative"}:
            from digital_twin.modules.investment_calendar.domain.earnings_schedule_projection import earnings_candidate_projection
            try:
                candidates = self.candidate_reader.list(status="pending", limit=500)
                candidate_rows = earnings_candidate_projection(
                    candidates, official_rows, from_at=from_at, to_at=to_at,
                    symbol=clean_text(query.get("symbol")).upper(),
                    event_type=clean_text(query.get("eventType") or query.get("event_type")), now=now,
                )
                event_rows.extend(enrich_symbol_display_records(candidate_rows, self.symbol_repository))
                event_rows.sort(key=lambda row: (row["startsAt"], -int(row.get("importance") or 0), row["eventId"]))
                event_rows = event_rows[:limit]
            except Exception:
                candidate_error = "미확정 일정 조회 실패"
        summary["total"] = len(event_rows)
        summary["unconfirmed"] = sum(bool((row.get("payload") or {}).get("candidatePresentation")) for row in event_rows)
        visible_by_type = {}
        for row in event_rows:
            visible_by_type[row["eventType"]] = visible_by_type.get(row["eventType"], 0) + 1
        summary["byType"] = [{"eventType": key, "count": value} for key, value in sorted(visible_by_type.items(), key=lambda item: (-item[1], item[0]))]
        upcoming_rows = [row for row in event_rows if parse_utc(row["startsAt"]) and parse_utc(row["startsAt"]) >= now]
        summary["upcoming"] = len(upcoming_rows)
        summary["nextStartsAt"] = upcoming_rows[0]["startsAt"] if upcoming_rows else ""
        collection = {}
        if self.sync_status_reader:
            try:
                checkpoint = dict(self.sync_status_reader() or {})
                last = checkpoint.get("lastResult") or {}
                collection = {
                    "enabled": truthy(self.settings.get("investmentCalendarOfficialMacroSyncEnabled"), True),
                    "intervalHours": int_setting(self.settings, "investmentCalendarOfficialMacroSyncIntervalHours", 12, 1, 168),
                    "lastRunAt": checkpoint.get("lastRunAt"),
                    "lastResult": {
                        "status": last.get("status"),
                        "sources": [{key: source.get(key) for key in ("source", "status", "fetchedCount", "savedCount",
                                     "coverageState", "upcomingCount", "dateOnlyCount", "lastAttemptAt", "lastSuccessAt", "nextAttemptAt")}
                                    for source in last.get("sources") or []],
                        "unsupportedSymbols": list(last.get("unsupportedSymbols") or []),
                        "targetSymbols": list(last.get("targetSymbols") or []),
                    },
                }
            except Exception:
                collection = {"status": "unavailable"}
        return {
            "generatedAt": utc_now_iso(),
            "events": event_rows,
            "summary": summary,
            "eventTypes": [{"type": key, "label": label} for key, label in EVENT_TYPE_LABELS.items()],
            "from": from_at,
            "to": to_at,
            "limit": limit,
            "candidateError": candidate_error,
            "officialCollection": collection,
        }

    def save_event(self, payload: Dict[str, object]) -> Dict[str, object]:
        event = InvestmentCalendarEvent.from_payload(payload if isinstance(payload, dict) else {})
        saved = self.repository.upsert(event)
        source_event = investment_calendar_event_saved_event(saved)
        source_fact = investment_calendar_source_fact(saved, source_event)
        append_result = {"inserted": True, "fact": source_fact}
        if self.reasoning_source_fact_store and hasattr(self.reasoning_source_fact_store, "append"):
            append_result = self.reasoning_source_fact_store.append(source_fact)
        publish_event(self.event_publisher, source_event)
        # Provider syncs frequently rewrite the current-state calendar row.
        # Only a new semantic revision creates ontology work.
        reasoning_requested = bool(
            saved.symbols
            and bool(append_result.get("inserted", True))
            and (
                saved.reasoning_eligible()
                or saved.status in {"deleted", "superseded", "rejected"}
            )
        )
        if reasoning_requested:
            publish_event(self.event_publisher, ontology_reasoning_requested_event(
                source_event,
                "investment-calendar-update",
                saved.symbols,
                changed_count=len(saved.symbols),
                observed_count=1,
                fact_types=[source_fact.fact_type],
                reason="투자 캘린더의 종목 연결 이벤트를 온톨로지 ABox 사실로 반영하고 관련 규칙 추론을 갱신합니다.",
                materiality_assessments=[{
                    "eventId": saved.event_id,
                    "eventType": saved.event_type,
                    "importance": saved.importance,
                    "materialityLevel": event_materiality_level(saved.importance),
                    "passed": saved.importance >= 70,
                }],
                fact_revisions_by_symbol={symbol: source_fact.revision for symbol in saved.symbols},
                changed_fields_by_symbol={
                    symbol: ["external.investmentCalendarEvent"] for symbol in saved.symbols
                },
                source_facts=[source_fact.request_payload()],
            ))
        return {
            "event": saved.to_dict(),
            "eventId": source_event.event_id,
            "reasoningFactId": source_fact.fact_id,
            "reasoningRevision": source_fact.revision,
            "reasoningRequested": reasoning_requested,
        }

    def reconcile_unverified_events(self, official_event) -> Dict[str, object]:
        """Supersede nearby automatic estimates after an official schedule lands."""
        if not official_event or not getattr(official_event, "symbols", None):
            return {"supersededCount": 0, "eventIds": []}
        starts_at = parse_utc(getattr(official_event, "starts_at", ""))
        if not starts_at or not hasattr(self.repository, "list"):
            return {"supersededCount": 0, "eventIds": []}
        window_start = utc_iso(starts_at - timedelta(days=14))
        window_end = utc_iso(starts_at + timedelta(days=14))
        seen = set()
        candidates = []
        for symbol in official_event.symbols:
            for candidate in self.repository.list(
                from_at=window_start,
                to_at=window_end,
                symbol=symbol,
                event_type=official_event.event_type,
                limit=500,
            ):
                if candidate.event_id not in seen:
                    seen.add(candidate.event_id)
                    candidates.append(candidate)
        superseded = []
        for candidate in candidates:
            payload = candidate.payload if isinstance(candidate.payload, dict) else {}
            if (
                candidate.event_id == official_event.event_id
                or candidate.status not in {"active", "tentative", "needsReview", "candidateOnly"}
                or not payload.get("autoDetected")
                or payload.get("officialSource")
            ):
                continue
            candidate_starts_at = candidate.starts_datetime()
            if not candidate_starts_at or abs((candidate_starts_at - starts_at).total_seconds()) > 14 * 86400:
                continue
            replacement = candidate.to_dict()
            replacement_payload = replacement.get("payload") if isinstance(replacement.get("payload"), dict) else {}
            replacement_payload.update({
                "scheduleState": "superseded",
                "reminderEnabled": False,
                "replacedByEventId": official_event.event_id,
                "replacedBySource": official_event.source,
                "replacedAt": utc_now_iso(),
            })
            replacement.update({
                "status": "superseded",
                "reminderOffsetsMinutes": [],
                "payload": replacement_payload,
            })
            self.save_event(replacement)
            superseded.append(candidate.event_id)
        return {"supersededCount": len(superseded), "eventIds": superseded}

    @staticmethod
    def structured_automatic_event(payload: Dict[str, object], source: object = "") -> bool:
        detector = str((payload or {}).get("detector") or "").strip()
        parser = str((payload or {}).get("sourceParser") or "").strip()
        date_source = str((payload or {}).get("dateSource") or "").strip()
        return bool(
            date_source.startswith("calendar.")
            or detector == "structured-calendar-source-v1"
            or str(source or "").strip().casefold() == "yfinance"
            or str((payload or {}).get("structuredEventType") or "").strip()
            or parser in {"sec-edgar", "dart", "krx-kind", "exchange", "issuer-ir"}
        )

    def reconcile_automatic_event_states(self) -> Dict[str, object]:
        """Separate confirmed schedules, review candidates, and invalid noise."""
        if not hasattr(self.repository, "list"):
            return {"quarantinedCount": 0, "candidateOnlyCount": 0, "rejectedCount": 0, "eventIds": []}
        now = datetime.now(timezone.utc)
        candidates = self.repository.list(
            # Cover retained history as well as the next planning window. A
            # short lookback leaves legacy active estimates visible after they
            # have become past events, which makes the calendar misleading.
            from_at=utc_iso(now - timedelta(days=366)),
            to_at=utc_iso(now + timedelta(days=366)),
            limit=1000,
        )
        changed = []
        candidate_only = 0
        rejected = 0
        for candidate in candidates:
            payload = candidate.payload if isinstance(candidate.payload, dict) else {}
            if not truthy(payload.get("autoDetected"), False):
                continue
            if candidate.status in {"superseded", "rejected", "deleted"}:
                continue
            official = truthy(payload.get("officialSource"), False)
            review_required = truthy(payload.get("reviewRequired"), False)
            schedule_state = str(payload.get("scheduleState") or "").strip()
            structured = self.structured_automatic_event(payload, candidate.source)
            confirmed_date_only = bool(
                candidate.all_day
                and official
                and structured
                and not review_required
                and schedule_state in {"confirmed", "dateConfirmed"}
            )
            if candidate.reminder_eligible() or confirmed_date_only:
                continue
            desired_status = "candidateOnly" if structured else "rejected"
            if (
                candidate.status == desired_status
                and not candidate.reminder_offsets_minutes
                and truthy(payload.get("reviewRequired"), True)
            ):
                continue
            replacement = candidate.to_dict()
            replacement_payload = replacement.get("payload") if isinstance(replacement.get("payload"), dict) else {}
            date_source = str(replacement_payload.get("dateSource") or "").strip().lower()
            replacement_payload.update({
                "scheduleState": "estimated" if structured else "invalid",
                "reviewRequired": True,
                "reviewReason": (
                    replacement_payload.get("reviewReason")
                    or ("officialSourceRequired" if structured else "notStructuredSchedule")
                ),
                "needsSourceRefresh": structured,
                "reminderEnabled": False,
                "quarantinedAt": utc_now_iso(),
            })
            replacement.update({
                "status": desired_status,
                "allDay": bool(candidate.all_day or date_source.startswith("calendar.")),
                "reminderOffsetsMinutes": [],
                "payload": replacement_payload,
            })
            self.save_event(replacement)
            changed.append(candidate.event_id)
            if desired_status == "candidateOnly":
                candidate_only += 1
            else:
                rejected += 1
        return {
            "quarantinedCount": len(changed),
            "candidateOnlyCount": candidate_only,
            "rejectedCount": rejected,
            "eventIds": changed,
        }

    def quarantine_unverified_automatic_events(self) -> Dict[str, object]:
        """Backward-compatible alias for the full automatic event repair."""
        return self.reconcile_automatic_event_states()

    def delete_event(self, event_id: str) -> Dict[str, object]:
        normalized = clean_text(event_id, 191)
        if not normalized:
            raise ValueError("eventId는 필요합니다.")
        existing = self.repository.get(normalized) if hasattr(self.repository, "get") else None
        removed = False
        reasoning_requested = False
        if existing:
            replacement = existing.to_dict()
            replacement["status"] = "deleted"
            replacement["reminderOffsetsMinutes"] = []
            replacement_payload = dict(replacement.get("payload") or {})
            replacement_payload.update({"scheduleState": "deleted", "reminderEnabled": False})
            replacement["payload"] = replacement_payload
            result = self.save_event(replacement)
            removed = True
            reasoning_requested = bool(result.get("reasoningRequested"))
        else:
            removed = self.repository.delete(normalized)
        event = publish_event(self.event_publisher, investment_calendar_event_removed_event(normalized))
        return {
            "removed": bool(removed), "eventId": normalized,
            "domainEventId": event.event_id, "reasoningRequested": reasoning_requested,
        }

    def due_reminders(self, now_at: datetime = None) -> List[InvestmentCalendarReminder]:
        now_at = now_at or datetime.now(timezone.utc)
        lookback = self.reminder_lookback_minutes()
        candidates = self.repository.reminder_candidates(now_at=utc_iso(now_at), lookback_minutes=lookback)
        reminders: List[InvestmentCalendarReminder] = []
        for event in unique_calendar_events(candidates):
            reminders.extend(due_reminders_for_event(event, now_at=now_at, lookback_minutes=lookback))
        return reminders

    def accounts_for_event(self, event: InvestmentCalendarEvent) -> List[object]:
        if not self.account_repository:
            return [None]
        accounts = list(self.account_repository.load_all() if hasattr(self.account_repository, "load_all") else self.account_repository.load())
        if event.account_ids:
            selected = [account for account in accounts if getattr(account, "account_id", "") in event.account_ids]
            return selected or [None]
        selected = unique_delivery_accounts([account for account in accounts if getattr(account, "enabled", True)])
        return selected or [None]

    def reminder_context(self, reminder: InvestmentCalendarReminder, account=None) -> Dict[str, object]:
        event = reminder.event
        symbol = event.symbols[0] if event.symbols else ""
        guidance = event_strategy_guidance(event.event_type, event.symbols, event.markets, account=account)
        signals = []
        if event.importance >= 70:
            signals.append("important")
        if event.event_type in {"earnings", "macro", "centralBank", "disclosure", "portfolioReview"}:
            signals.append("actionable")
        if event.symbols or event.markets:
            signals.append("confirmingData")
        context = {
            "messageType": INVESTMENT_CALENDAR_REMINDER,
            "title": "투자 캘린더: " + event.title,
            "body": self.reminder_message(reminder, account),
            "severity": severity_for_importance(event.importance),
            "symbol": symbol,
            "rawSymbol": symbol,
            "symbols": list(event.symbols or []),
            "markets": list(event.markets or []),
            "eventId": event.event_id,
            "eventType": event.event_type,
            "eventTypeLabel": event_type_label(event.event_type),
            "startsAt": event.starts_at,
            "startsAtText": kst_text(event.starts_at, event.timezone),
            "dueAt": reminder.due_at,
            "dueAtText": kst_text(reminder.due_at, event.timezone),
            "reminderOffsetMinutes": reminder.offset_minutes,
            "reminderOffsetText": offset_text(reminder.offset_minutes),
            "importance": event.importance,
            "materialityLevel": event_materiality_level(event.importance),
            "source": event.source,
            "sourceUrl": event.source_url,
            "notes": event.notes,
            "investmentImpact": guidance["impact"],
            "watchItems": list(guidance["watchItems"]),
            "notificationSignals": signals,
            "investmentCalendar": reminder.to_dict(),
            "investmentCalendarGuidance": guidance,
            "accountId": getattr(account, "account_id", "") if account else "",
            "accountLabel": getattr(account, "label", "") if account else "",
        }
        return merge_strategy_context(context, account)

    def reminder_message(self, reminder: InvestmentCalendarReminder, account=None) -> str:
        event = reminder.event
        if event.event_type in {"macro", "centralBank"}:
            lines = macro_reminder_lines(reminder)
            if event.source_url:
                lines.append('• <b>출처</b>: <a href="' + html.escape(event.source_url, quote=True)
                             + '">' + html.escape(event.source or "일정 보기") + '</a>')
            return "\n".join(lines)
        event_payload = event.payload if isinstance(event.payload, dict) else {}
        guidance = event_strategy_guidance(event.event_type, event.symbols, event.markets, account=account)
        lines = [
            "<b>투자 캘린더 알림</b>",
            html_line("이벤트", event.title),
            html_line("유형", event_type_label(event.event_type)),
            html_line(
                "일정일·알림 기준"
                if event_payload.get("timeState") == "operationalDefault"
                else "일정",
                kst_text(event.starts_at, event.timezone),
            ),
            html_line("알림", offset_text(reminder.offset_minutes)),
            html_line("대상", guidance["target"]),
            html_line("중요도", str(event.importance) + "점"),
            html_line("투자 영향", guidance["impact"]),
            html_line("확인할 것", " / ".join(guidance["watchItems"])),
        ]
        if account:
            lines.append(html_line("계정", getattr(account, "label", "") or getattr(account, "account_id", "")))
            lines.extend(html.escape(line, quote=False) for line in strategy_message_lines(merge_strategy_context({}, account)))
        if event.notes:
            lines.append(html_line("메모", event.notes))
        if event.source_url:
            url = html.escape(event.source_url, quote=True)
            lines.append('• <b>출처</b>: <a href="' + url + '">열기</a>')
        return "\n".join(line for line in lines if line)

    def enqueue_due_reminders(self, now_at: datetime = None) -> Dict[str, object]:
        if not self.enabled():
            return {"status": "disabled", "dueCount": 0, "queuedCount": 0}
        reminders = self.due_reminders(now_at)
        if not reminders:
            return {"status": "idle", "dueCount": 0, "queuedCount": 0}
        source_event = publish_event(self.event_publisher, investment_calendar_reminder_due_event(reminders))
        queued = 0
        suppressed = 0
        for reminder in reminders:
            for account in self.accounts_for_event(reminder.event):
                context = self.reminder_context(reminder, account)
                job = NotificationJob.create(
                    context["body"],
                    account_id=context["accountId"],
                    account_label=context["accountLabel"],
                    message_type=INVESTMENT_CALENDAR_REMINDER,
                    source_event_id=source_event.event_id,
                    source_event_name=source_event.name,
                    dedupe_key=":".join([
                        reminder.reminder_key,
                        context["accountId"] or "global",
                    ]),
                    context=context,
                )
                if self.notification_queue and self.notification_queue.enqueue(job):
                    queued += 1
                else:
                    suppressed += 1
        return {
            "status": "ok",
            "dueCount": len(reminders),
            "queuedCount": queued,
            "suppressedCount": suppressed,
            "eventIds": sorted(set(reminder.event.event_id for reminder in reminders)),
        }

    def status(self) -> Dict[str, object]:
        return {
            "enabled": self.enabled(),
            "summary": self.repository.summary(),
            "dueCount": len(self.due_reminders()),
            "reminderLookbackMinutes": self.reminder_lookback_minutes(),
        }


class InvestmentCalendarRunner:
    def __init__(self, service: InvestmentCalendarService, official_sync_service=None, discovery_service=None, information_followups=None):
        self.service = service
        self.official_sync_service = official_sync_service
        self.discovery_service = discovery_service
        self.information_followups = information_followups

    def run_once(self) -> Dict[str, object]:
        followups = {}
        if self.information_followups:
            try:
                followups = self.information_followups.run_once()
            except Exception as error:
                followups = {"status": "error", "reason": str(error)[:240]}
        sync_result = {}
        if self.official_sync_service:
            sync_result = self.official_sync_service.run_due()
        discovery_result = {}
        if self.discovery_service:
            discovery_result = self.discovery_service.run_due()
        result = self.service.enqueue_due_reminders()
        if followups:
            result["informationFollowups"] = followups
        if sync_result and sync_result.get("status") != "not-due":
            result["officialCalendarSync"] = sync_result
        if discovery_result and discovery_result.get("status") != "not-due":
            result["calendarDiscovery"] = discovery_result
        return result

    def status(self) -> Dict[str, object]:
        result = self.service.status()
        if self.information_followups:
            result["informationFollowups"] = self.information_followups.status()
        if self.official_sync_service:
            result["officialCalendarSync"] = self.official_sync_service.status()
        if self.discovery_service:
            result["calendarDiscovery"] = self.discovery_service.status()
        return result
