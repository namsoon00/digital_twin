from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
import hashlib
from threading import Lock, local
from typing import Dict, Iterable, List, Optional, Tuple
import uuid

from digital_twin.modules.notifications.public import NotificationAdmissionPolicy
from digital_twin.modules.read_models.contracts import investment_decision_key
from digital_twin.modules.notifications.domain.message_types import AI_OBSERVATION, AI_OBSERVATION_DIAGNOSTIC, HOLDING_TIMING, INVESTMENT_CALENDAR_REMINDER, INVESTMENT_INSIGHT, MARKET_OBSERVATION, MODEL_BUY, MODEL_SELL, NEWS_DIGEST, OPERATOR_REASONING_REPORT, WATCHLIST_BUY_CANDIDATE, WATCHLIST_ONTOLOGY_SIGNAL
from digital_twin.modules.notifications.domain.notification_rules import DEFAULT_NOTIFICATION_RULES, NotificationRuleConfig, default_notification_rule, notification_fingerprint, ontology_relation_delivery_metadata, notification_subject_group_key, notification_state_group_key
from digital_twin.modules.notifications.domain.notification.lifecycle import age_minutes_since
from digital_twin.modules.notifications.domain.context_observation_notifications import typedb_context_observation_contract
from digital_twin.modules.notifications.domain.relation_change import relation_change_evidence, relation_change_snapshot
from digital_twin.modules.notifications.domain.rule_delivery_comparison import rule_delivery_comparison
from digital_twin.modules.notifications.domain.notifications import NotificationJob
from digital_twin.modules.notifications.domain.delivery_recovery import (
    notification_failure_retry_at,
    terminal_delivery_recovery_decision,
)
from digital_twin.modules.notifications.domain.notification_feedback import normalize_notification_feedback
from digital_twin.modules.notifications.contracts import NotificationLifecycleEvent
from digital_twin.modules.notifications.domain.ontology_relation_delivery import suppressed_relation_context_is_comparable
from digital_twin.modules.notifications.domain.sent_article_filter import article_event_family_keys, article_filter_context_summary, collect_article_identity_keys_from_context, filter_sent_articles_from_context, suppressible_identity_key
from digital_twin.infrastructure.mysql_operational_connection import MySQLConnectionProxy, MySQLOperationalConnection, mysql_operation_timeout_seconds
from digital_twin.infrastructure.mysql_retention import sent_article_delivery_ledger_cutoff
from digital_twin.infrastructure.mysql_operational_helpers import _is_duplicate_key_error, _json_loads
from digital_twin.infrastructure.operational_common import MAX_NOTIFICATION_DELIVERY_ATTEMPTS, NOTIFICATION_HISTORY_LOOKBACK_LIMIT, json_dumps, notification_history_is_recent_in_flight, rule_from_row
from digital_twin.infrastructure.settings import utc_now
from .notification_payload import article_history_summary, compact_payload, expand_payload


NOTIFICATION_CLAIM_PAYLOAD_BYTES = 8 * 1024 * 1024


from .list_projection import PRESENTATION_PATHS as NOTIFICATION_LIST_PRESENTATION_PATHS, presentation_json


def notification_list_presentation_column() -> str:
    # Project identity and authored summary leaves, never the graph or AI body.
    fields = []
    for index, path in enumerate(NOTIFICATION_LIST_PRESENTATION_PATHS):
        values = [
            "NULLIF(presentation_read." + prefix + str(index) + ", 'null')"
            for prefix in ("direct_", "metadata_")
        ]
        fields.extend(["'" + path + "'", "COALESCE(" + ", ".join(values) + ")"])
    return "JSON_OBJECT(" + ", ".join(fields) + ") AS presentation_json"


def notification_list_presentation_join() -> str:
    # JSON_TABLE parses a large legacy payload once instead of once per leaf.
    fields = []
    for index, path in enumerate(NOTIFICATION_LIST_PRESENTATION_PATHS):
        for prefix, parent in (("direct_", "$.context."), ("metadata_", "$.context.metadata.")):
            fields.append(prefix + str(index) + " JSON PATH '" + parent + path + "' NULL ON EMPTY NULL ON ERROR")
    return " JOIN JSON_TABLE(notification_jobs.payload_json, '$' COLUMNS (" + ", ".join(fields) + ")) AS presentation_read ON TRUE"


from .research_threads import ResearchThreadStore
from .investment_conversations import InvestmentConversationStore
from .diagnostic_threads import DiagnosticThreadStore


from .price_metrics import PriceMetricsStore
from .rule_source_rechecks import RuleSourceRecheckStore


class MySQLNotificationJobStore(RuleSourceRecheckStore, PriceMetricsStore, DiagnosticThreadStore, InvestmentConversationStore, ResearchThreadStore, MySQLOperationalConnection):
    _article_delivery_ledger_backfill_lock = Lock()
    _article_delivery_ledger_backfill_ready = set()

    @contextmanager
    def delivery_subject_lock(self, account_id, symbol):
        """Serialize final receipt comparison and send across worker processes."""
        key = "insight-send:" + hashlib.sha256((str(account_id) + ":" + str(symbol).upper()).encode()).hexdigest()[:48]
        with self.delivery_named_lock(key) as acquired:
            yield acquired

    @contextmanager
    def delivery_named_lock(self, key):
        """Share one dedicated session for nested send locks, outside the data pool.

        GET_LOCK is session-scoped, not transaction-scoped. Returning its socket
        to the pool while sending could leak a lock to another borrower; keeping
        two pooled sockets instead starves the receipt transaction at pool size 2.
        The outer scope always closes this non-reconnecting session.
        """
        state = self._delivery_lock_state
        connection = getattr(state, "connection", None)
        outermost = connection is None
        if outermost:
            connection = state.connection = MySQLConnectionProxy(self.raw_connection())
            state.keys = set()
        if key in state.keys:
            # MySQL permits recursive GET_LOCK on one session, but a second
            # send in the same conversation must still wait for its receipt.
            yield False
            return
        acquired = False
        try:
            row = connection.execute("SELECT GET_LOCK(%s, 0) AS acquired", (key,)).fetchone()
            acquired = bool(row and row.get("acquired") == 1)
            if acquired:
                state.keys.add(key)
            yield acquired
        finally:
            try:
                if acquired:
                    state.keys.discard(key)
                    connection.execute("SELECT RELEASE_LOCK(%s)", (key,)).fetchone()
            finally:
                if outermost:
                    state.connection = None
                    connection.close()

    def __init__(self, settings: Dict[str, str] = None, admission_policy=None):
        self._delivery_lock_state = local()
        super().__init__(settings)
        self.admission_policy = admission_policy or NotificationAdmissionPolicy()
        skip_rule_seed = str(
            self.runtime_settings.get("_skipNotificationRuleDefaultsSeed") or ""
        ).strip().lower() in {"1", "true", "yes", "on"}
        if not skip_rule_seed:
            from digital_twin.infrastructure.mysql_operational import MySQLNotificationRuleStore

            MySQLNotificationRuleStore(self.runtime_settings)
        # Read-side stores are constructed by several HTTP projections. Do not
        # scan and rewrite historical article delivery rows on construction;
        # duplicate checks already merge the durable ledger with bounded live
        # history and opportunistically repair it inside their write boundary.

    def sent_article_delivery_ledger_backfill_key(self) -> Tuple[str, str, str, str]:
        return (
            str(self.mysql_config.get("database") or ""),
            str(self.mysql_config.get("unix_socket") or ""),
            str(self.mysql_config.get("host") or ""),
            str(self.mysql_config.get("port") or ""),
        )

    def ensure_sent_article_delivery_ledger_backfill(self) -> int:
        """Seed historical keys once per process without adding hot-path writes."""
        key = self.sent_article_delivery_ledger_backfill_key()
        with self._article_delivery_ledger_backfill_lock:
            if key in self._article_delivery_ledger_backfill_ready:
                return 0
            written = self.backfill_sent_article_delivery_ledger()
            self._article_delivery_ledger_backfill_ready.add(key)
            return written

    def notification_rule_defaults_exist(self) -> bool:
        message_types = list(DEFAULT_NOTIFICATION_RULES.keys())
        if not message_types:
            return True
        placeholders = ",".join(["%s"] * len(message_types))
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM notification_rules WHERE message_type IN (" + placeholders + ")",
                message_types,
            ).fetchone()
        return int(row["count"] if row else 0) >= len(message_types)

    def jobs(self) -> List[NotificationJob]:
        with self.connect() as connection:
            rows = connection.execute("SELECT text, payload_json FROM notification_jobs ORDER BY created_at, job_id").fetchall()
        return [self.job_from_row(row) for row in rows]

    def recent(self, limit: int = 40, message_type: str = "", status: str = "") -> List[NotificationJob]:
        jobs, _ = self.recent_page(limit=limit, message_type=message_type, status=status)
        return jobs

    def recent_for_symbol(
        self,
        symbol: str,
        account_id: str = "",
        limit: int = 100,
    ) -> List[NotificationJob]:
        """Load the bounded notification trace for one indexed instrument."""

        clean_symbol = str(symbol or "").upper().strip()[:64]
        if not clean_symbol:
            return []
        clauses = ["symbol = %s"]
        params: List[object] = [clean_symbol]
        if str(account_id or "").strip():
            clauses.append("account_id = %s")
            params.append(str(account_id).strip()[:191])
        params.append(max(1, min(200, int(limit or 100))))
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT text, payload_json FROM notification_jobs WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, job_id DESC LIMIT %s",
                params,
            ).fetchall()
        return [self.job_from_row(row) for row in rows or []]

    def recent_company_reports(self, symbol: str, account_id: str = "", limit: int = 40):
        """Report-only history cannot be displaced by other notification kinds."""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT text, payload_json FROM notification_jobs WHERE account_id = %s AND symbol = %s "
                "AND source_event_name = 'company_change_report.reconciled' ORDER BY updated_at DESC LIMIT %s",
                (account_id, symbol, max(1, min(200, int(limit)))),
            ).fetchall()
        return [self.job_from_row(row) for row in rows]

    def timeline_for_symbol(
        self,
        symbol: str,
        account_id: str = "",
        limit: int = 100,
    ) -> List[Dict[str, object]]:
        """Return notification timeline markers without hydrating full jobs.

        Current rows use the indexed symbol column. A bounded compatibility
        query covers historical rows whose symbol still exists only in the JSON
        context, avoiding a Python recursive scan of every notification body.
        """

        clean_symbol = str(symbol or "").upper().strip()[:64]
        safe_limit = max(1, min(200, int(limit or 100)))
        if not clean_symbol:
            return []

        def select_rows(connection, clauses, params, row_limit):
            return connection.execute(
                "SELECT job_id, account_id, message_type, source_event_name, symbol, "
                "api_source, data_quality, status, created_at, updated_at, text "
                "FROM notification_jobs WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, job_id DESC LIMIT %s",
                [*params, row_limit],
            ).fetchall()

        account = str(account_id or "").strip()[:191]
        with self.connect() as connection:
            indexed_clauses = ["symbol = %s"]
            indexed_params: List[object] = [clean_symbol]
            if account:
                indexed_clauses.append("account_id = %s")
                indexed_params.append(account)
            rows = list(select_rows(connection, indexed_clauses, indexed_params, safe_limit) or [])
            remaining = safe_limit - len(rows)
            if remaining > 0:
                legacy_clauses = [
                    "symbol = ''",
                    "UPPER(CASE WHEN JSON_VALID(payload_json) THEN COALESCE("
                    "JSON_UNQUOTE(JSON_EXTRACT(payload_json, '$.context.symbol')), "
                    "JSON_UNQUOTE(JSON_EXTRACT(payload_json, '$.context.rawSymbol')), ''"
                    ") ELSE '' END) = %s",
                ]
                legacy_params: List[object] = [clean_symbol]
                if account:
                    legacy_clauses.append("account_id = %s")
                    legacy_params.append(account)
                rows.extend(select_rows(connection, legacy_clauses, legacy_params, remaining) or [])

        payloads = [{
            "jobId": str(row.get("job_id") or ""),
            "accountId": str(row.get("account_id") or ""),
            "messageType": str(row.get("message_type") or "notification"),
            "sourceEventName": str(row.get("source_event_name") or ""),
            "symbol": str(row.get("symbol") or clean_symbol).upper(),
            "apiSource": str(row.get("api_source") or "notification_jobs"),
            "dataQuality": str(row.get("data_quality") or "actual"),
            "status": str(row.get("status") or "pending"),
            "createdAt": str(row.get("created_at") or ""),
            "updatedAt": str(row.get("updated_at") or ""),
            "text": str(row.get("text") or ""),
            "context": {"symbol": str(row.get("symbol") or clean_symbol).upper()},
        } for row in rows]
        return sorted(
            payloads,
            key=lambda item: (str(item.get("updatedAt") or item.get("createdAt") or ""), str(item.get("jobId") or "")),
            reverse=True,
        )[:safe_limit]

    def delivered_cadence_timestamps(
        self,
        cadence_keys: Iterable[str],
        *,
        account_symbols: Iterable[Tuple[str, str]] = None,
        delivered_since: str = "",
    ) -> Dict[str, str]:
        """Return cooldown clocks only for investment insights actually delivered."""

        keys = list(dict.fromkeys(
            str(value or "").strip()
            for value in cadence_keys or []
            if str(value or "").strip()
        ))[:100]
        if not keys:
            return {}
        cadence_path = "$.context.ontologyInsight.cadenceKey"
        placeholders = ",".join(["%s"] * len(keys))
        scopes = sorted({
            (str(account or "").strip()[:191], str(symbol or "").upper().strip()[:64])
            for account, symbol in account_symbols or []
        })
        scope_filter = ""
        scope_params = []
        if scopes and len(scopes) <= 100 and all(account and symbol for account, symbol in scopes):
            scope_filter = " AND (" + " OR ".join(
                "(j.account_id = %s AND j.symbol = %s)" for _ in scopes
            ) + ")"
            scope_params = [value for scope in scopes for value in scope]
        timeout_ms = mysql_operation_timeout_seconds(self.runtime_settings) * 1000
        # Apply the actual receipt clock before grouping or reading JSON.
        # Unbounded callers keep their historical-query contract; realtime
        # cadence supplies the longest currently applicable cooldown window.
        receipt_filter = " AND a.completed_at >= %s" if delivered_since else ""
        receipt_params = [str(delivered_since)] if delivered_since else []
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT /*+ MAX_EXECUTION_TIME(" + str(timeout_ms) + ") */ "
                """JSON_UNQUOTE(JSON_EXTRACT(delivered.payload_json, %s)) AS cadence_key,
                       MAX(delivered.delivered_at) AS delivered_at
                FROM (
                    SELECT j.job_id, MAX(j.payload_json) AS payload_json,
                           MAX(a.completed_at) AS delivered_at
                    FROM notification_jobs j
                    JOIN notification_delivery_attempts a ON a.job_id = j.job_id AND a.status = 'delivered'
                    WHERE j.message_type = %s
                """ + receipt_filter + scope_filter
                # Aggregate identical job payloads only after delivered-receipt
                # membership is known. The aggregate prevents MySQL from
                # pushing costly JSON inspection ahead of the receipt join.
                + " GROUP BY j.job_id) delivered "
                "WHERE JSON_UNQUOTE(JSON_EXTRACT(delivered.payload_json, %s)) IN ("
                + placeholders
                + ") GROUP BY cadence_key",
                [cadence_path, INVESTMENT_INSIGHT, *receipt_params, *scope_params, cadence_path, *keys],
            ).fetchall()
        return {
            str(row.get("cadence_key") or ""): str(row.get("delivered_at") or "")
            for row in rows or []
            if str(row.get("cadence_key") or "").strip()
            and str(row.get("delivered_at") or "").strip()
        }

    def active_or_delivered_holding_review_exists(
        self,
        account_id: str,
        symbol: str,
    ) -> bool:
        """Return whether the first TypeDB holding review is already underway.

        Suppressed and failed rows deliberately do not count. They are audit
        evidence, not proof that the user received the holding judgement.
        """

        account = str(account_id or "").strip()[:191]
        instrument = str(symbol or "").upper().strip()[:64]
        if not account or not instrument:
            return False
        role_paths = (
            "$.context.ontologyRelationContext.actionEnvelope.targetRole",
            "$.context.ontologyRelationContext.targetRole",
        )
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT 1 AS found
                FROM notification_jobs
                WHERE account_id = %s
                  AND symbol = %s
                  AND message_type = %s
                  AND status IN ('pending', 'processing', 'awaiting_ai', 'done', 'sent')
                  AND (
                    LOWER(COALESCE(JSON_UNQUOTE(JSON_EXTRACT(payload_json, %s)), '')) = 'holding'
                    OR LOWER(COALESCE(JSON_UNQUOTE(JSON_EXTRACT(payload_json, %s)), '')) = 'holding'
                  )
                LIMIT 1
                """,
                (account, instrument, INVESTMENT_INSIGHT, *role_paths),
            ).fetchone()
        return bool(row)

    def recent_page(
        self,
        limit: int = 40,
        offset: int = 0,
        message_type: str = "",
        status: str = "",
        query: str = "",
        scope: str = "all",
    ) -> Tuple[List[NotificationJob], int]:
        clauses, params = self._recent_filters(message_type, status, query, scope)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        page_size = max(1, min(100, int(limit or 40)))
        page_offset = max(0, int(offset or 0))
        with self.connect() as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) AS count FROM notification_jobs" + where,
                params,
            ).fetchone()
            rows = connection.execute(
                "SELECT text, payload_json FROM notification_jobs" + where + " ORDER BY updated_at DESC, job_id DESC LIMIT %s OFFSET %s",
                params + [page_size, page_offset],
            ).fetchall()
        return [self.job_from_row(row) for row in rows], int(total_row["count"] or 0) if total_row else 0

    def jobs_for_decision_episodes(self, episode_ids: Iterable[str], limit: int = 200) -> List[NotificationJob]:
        ids = list(dict.fromkeys(
            str(item or "").strip()
            for item in episode_ids or []
            if str(item or "").strip()
        ))
        if not ids:
            return []
        placeholders = ",".join(["%s"] * len(ids))
        params = ids + [max(1, min(1000, int(limit or 200)))]
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT text, payload_json FROM notification_jobs "
                "WHERE decision_episode_id IN (" + placeholders + ") "
                "ORDER BY updated_at DESC, job_id DESC LIMIT %s",
                params,
            ).fetchall()
        return [self.job_from_row(row) for row in rows or []]

    def job_summaries_for_decision_episodes(
        self,
        episode_ids: Iterable[str],
        limit: int = 200,
    ) -> List[Dict[str, object]]:
        """Return compact delivery linkage after large notification bodies expire."""

        ids = list(dict.fromkeys(
            str(item or "").strip()
            for item in episode_ids or []
            if str(item or "").strip()
        ))
        if not ids:
            return []
        placeholders = ",".join(["%s"] * len(ids))
        params = ids + [max(1, min(1000, int(limit or 200)))]
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT job_id, decision_episode_id, message_type, status, created_at, updated_at "
                "FROM decision_notification_receipts WHERE decision_episode_id IN (" + placeholders + ") "
                "ORDER BY updated_at DESC, job_id DESC LIMIT %s",
                params,
            ).fetchall()
        return [{
            "jobId": str(row.get("job_id") or ""),
            "decisionEpisodeId": str(row.get("decision_episode_id") or ""),
            "messageType": str(row.get("message_type") or ""),
            "status": str(row.get("status") or ""),
            "createdAt": str(row.get("created_at") or ""),
            "updatedAt": str(row.get("updated_at") or ""),
        } for row in rows or []]

    def recent_page_with_summary(
        self,
        limit: int = 40,
        offset: int = 0,
        message_type: str = "",
        status: str = "",
        query: str = "",
        scope: str = "all",
    ) -> Tuple[List[NotificationJob], int, Dict[str, int]]:
        """Read the visible ledger page and global status totals from one connection."""
        clauses, params = self._recent_filters(message_type, status, query, scope)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        page_size = max(1, min(100, int(limit or 40)))
        page_offset = max(0, int(offset or 0))
        with self.connect() as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) AS count FROM notification_jobs" + where,
                params,
            ).fetchone()
            rows = connection.execute(
                "SELECT text, payload_json FROM notification_jobs" + where + " ORDER BY updated_at DESC, job_id DESC LIMIT %s OFFSET %s",
                params + [page_size, page_offset],
            ).fetchall()
            summary_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM notification_jobs" + where + " GROUP BY status",
                params,
            ).fetchall()
        total = int(total_row["count"] or 0) if total_row else 0
        summary = {row["status"]: int(row["count"] or 0) for row in summary_rows}
        return [self.job_from_row(row) for row in rows], total, summary

    def recent_list_page_with_summary(
        self,
        limit: int = 40,
        offset: int = 0,
        message_type: str = "",
        status: str = "",
        query: str = "",
        scope: str = "all",
        recipient_id: str = "",
        inbox: str = "all",
        cursor_updated_at: str = "",
        cursor_job_id: str = "",
    ) -> Tuple[List[NotificationJob], int, Dict[str, int]]:
        """Read a ledger page without deserializing each immutable audit payload.

        Notification payloads intentionally retain the complete graph-backed
        reasoning trace.  A ledger needs only transport metadata and the saved
        message preview, so selecting ``payload_json`` here made opening the
        notification screen proportional to historical graph size.  The full
        payload remains available through :meth:`get` for the detail report.
        """
        clauses, params = self._recent_filters(
            message_type,
            status,
            query,
            scope,
            include_payload_query=False,
        )
        safe_recipient = str(recipient_id or "").strip()[:191]
        inbox_state = str(inbox or "all").strip().lower()
        join = ""
        if safe_recipient:
            join = (
                " LEFT JOIN notification_inbox_receipts AS receipt"
                " ON receipt.job_id = notification_jobs.job_id AND receipt.recipient_id = %s"
            )
            params = [safe_recipient] + params
            if inbox_state == "unread":
                clauses.append("COALESCE(receipt.read_at, '') = ''")
            elif inbox_state == "important":
                clauses.append("COALESCE(receipt.important, 0) = 1")
            elif inbox_state == "action":
                clauses.append("notification_jobs.status IN ('pending', 'awaiting_ai', 'processing', 'failed')")
                clauses.append("COALESCE(receipt.acknowledged_at, '') = ''")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        page_clauses = list(clauses)
        page_params = list(params)
        if str(cursor_updated_at or "").strip() and str(cursor_job_id or "").strip():
            page_clauses.append(
                "(notification_jobs.updated_at < %s OR "
                "(notification_jobs.updated_at = %s AND notification_jobs.job_id < %s))"
            )
            page_params.extend([cursor_updated_at, cursor_updated_at, cursor_job_id])
        page_where = (" WHERE " + " AND ".join(page_clauses)) if page_clauses else ""
        page_size = max(1, min(100, int(limit or 40)))
        page_offset = max(0, int(offset or 0))
        column_names = (
            "job_id", "account_id", "account_label", "message_type", "source_event_id",
            "source_event_name", "symbol", "decision_episode_id", "decision_key", "api_source",
            "data_quality", "is_mock", "status", "attempts", "created_at", "updated_at", "last_error", "text",
        )
        columns = ", ".join("notification_jobs." + name + " AS " + name for name in column_names)
        columns += ", notification_jobs.list_presentation_json AS presentation_json"
        if safe_recipient:
            columns += (
                ", receipt.read_at AS receipt_read_at"
                ", receipt.acknowledged_at AS receipt_acknowledged_at"
                ", receipt.important AS receipt_important"
                ", receipt.usefulness AS receipt_usefulness"
                ", receipt.feedback_reason AS receipt_feedback_reason"
                ", receipt.feedback_at AS receipt_feedback_at"
                ", receipt.updated_at AS receipt_updated_at"
            )
        with self.connect() as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) AS count FROM notification_jobs" + join + where,
                params,
            ).fetchone()
            rows = connection.execute(
                "SELECT " + columns + " FROM notification_jobs" + join + page_where
                + " ORDER BY notification_jobs.updated_at DESC, notification_jobs.job_id DESC LIMIT %s OFFSET %s",
                page_params + [page_size, 0 if cursor_updated_at else page_offset],
            ).fetchall()
            summary_rows = connection.execute(
                "SELECT notification_jobs.status, COUNT(*) AS count FROM notification_jobs" + join + where
                + " GROUP BY notification_jobs.status",
                params,
            ).fetchall()
        total = int(total_row["count"] or 0) if total_row else 0
        summary = {row["status"]: int(row["count"] or 0) for row in summary_rows}
        return [self.list_job_from_row(row) for row in rows], total, summary

    @staticmethod
    def _recent_filters(
        message_type: str = "",
        status: str = "",
        query: str = "",
        scope: str = "all",
        include_payload_query: bool = True,
    ) -> Tuple[List[str], List[object]]:
        clauses = []
        params = []
        normalized_scope = str(scope or "all").strip().lower()
        investment_types = (
            INVESTMENT_INSIGHT,
            NEWS_DIGEST,
            INVESTMENT_CALENDAR_REMINDER,
            MODEL_BUY,
            MODEL_SELL,
            WATCHLIST_BUY_CANDIDATE,
            WATCHLIST_ONTOLOGY_SIGNAL,
            HOLDING_TIMING,
        )
        if normalized_scope in {"investment", "operations"}:
            operator = "IN" if normalized_scope == "investment" else "NOT IN"
            placeholders = ",".join(["%s"] * len(investment_types))
            clauses.append("message_type " + operator + " (" + placeholders + ")")
            params.extend(investment_types)
        if str(message_type or "").strip():
            clauses.append("message_type = %s")
            params.append(str(message_type or "").strip())
        if str(status or "").strip():
            clauses.append("status = %s")
            params.append(str(status or "").strip())
        needle = str(query or "").strip()
        if needle:
            clauses.append(
                "(text LIKE %s OR source_event_name LIKE %s OR message_type LIKE %s)"
                if not include_payload_query
                else "(text LIKE %s OR payload_json LIKE %s OR message_type LIKE %s)"
            )
            like = "%" + needle[:120] + "%"
            params.extend([like, like, like])
        return clauses, params

    @staticmethod
    def notification_linkage(job: NotificationJob) -> Dict[str, object]:
        context = job.context if isinstance(job.context, dict) else {}
        episode = context.get("investmentDecisionEpisode") if isinstance(context.get("investmentDecisionEpisode"), dict) else {}
        relation = context.get("ontologyRelationContext") if isinstance(context.get("ontologyRelationContext"), dict) else {}
        symbol = str(context.get("symbol") or context.get("rawSymbol") or "").strip().upper()[:64]
        decision_episode_id = str(
            context.get("investmentDecisionEpisodeId")
            or context.get("decisionEpisodeId")
            or episode.get("episodeId")
            or relation.get("investmentDecisionEpisodeId")
            or ""
        ).strip()[:191]
        decision_key = str(context.get("decisionKey") or "").strip()[:191]
        if not decision_key and symbol and decision_episode_id:
            decision_key = investment_decision_key(job.account_id or "default", symbol, decision_episode_id)
        data_quality = str(context.get("dataQuality") or relation.get("dataQuality") or "actual").strip()[:32]
        return {
            "symbol": symbol,
            "decisionEpisodeId": decision_episode_id,
            "decisionKey": decision_key,
            "apiSource": str(context.get("apiSource") or context.get("quoteSource") or context.get("sourceApi") or "notification_jobs").strip()[:191],
            "dataQuality": data_quality,
            "isMock": bool(context.get("isMock")) or data_quality.lower() in {"mock", "demo"} or str(context.get("dataMode") or context.get("mode") or "").lower() in {"mock", "demo", "preview"},
        }

    def receipt_states(self, recipient_id: str, job_ids: List[str]) -> Dict[str, Dict[str, object]]:
        recipient = str(recipient_id or "local-owner").strip()[:191] or "local-owner"
        ids = [str(item or "").strip()[:191] for item in job_ids if str(item or "").strip()]
        if not ids:
            return {}
        placeholders = ",".join(["%s"] * len(ids))
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT job_id, read_at, acknowledged_at, important, usefulness, "
                "feedback_reason, feedback_at, updated_at "
                "FROM notification_inbox_receipts WHERE recipient_id = %s AND job_id IN (" + placeholders + ")",
                [recipient] + ids,
            ).fetchall()
        return {
            str(row.get("job_id") or ""): {
                "readAt": str(row.get("read_at") or ""),
                "acknowledgedAt": str(row.get("acknowledged_at") or ""),
                "important": bool(row.get("important")),
                "usefulness": str(row.get("usefulness") or ""),
                "feedbackReason": str(row.get("feedback_reason") or ""),
                "feedbackAt": str(row.get("feedback_at") or ""),
                "receiptUpdatedAt": str(row.get("updated_at") or ""),
            }
            for row in rows
        }

    def inbox_summary(self, recipient_id: str, scope: str = "investment") -> Dict[str, int]:
        recipient = str(recipient_id or "local-owner").strip()[:191] or "local-owner"
        clauses, params = self._recent_filters(scope=scope)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN COALESCE(receipt.read_at, '') = '' THEN 1 ELSE 0 END) AS unread, "
                "SUM(CASE WHEN COALESCE(receipt.important, 0) = 1 THEN 1 ELSE 0 END) AS important, "
                "SUM(CASE WHEN notification_jobs.status IN ('pending', 'awaiting_ai', 'processing', 'failed') "
                "AND COALESCE(receipt.acknowledged_at, '') = '' THEN 1 ELSE 0 END) AS action_required "
                "FROM notification_jobs LEFT JOIN notification_inbox_receipts AS receipt "
                "ON receipt.job_id = notification_jobs.job_id AND receipt.recipient_id = %s" + where,
                [recipient] + params,
            ).fetchone() or {}
        return {
            "total": int(row.get("total") or 0),
            "unread": int(row.get("unread") or 0),
            "important": int(row.get("important") or 0),
            "actionRequired": int(row.get("action_required") or 0),
        }

    def update_receipt(
        self,
        job_id: str,
        recipient_id: str,
        read: Optional[bool] = None,
        acknowledged: Optional[bool] = None,
        important: Optional[bool] = None,
        usefulness: Optional[str] = None,
        feedback_reason: Optional[str] = None,
    ) -> Dict[str, object]:
        job_key = str(job_id or "").strip()[:191]
        recipient = str(recipient_id or "local-owner").strip()[:191] or "local-owner"
        if not job_key:
            raise ValueError("Notification job id is required")
        existing = self.receipt_states(recipient, [job_key]).get(job_key, {})
        stamp = utc_now()
        read_at = str(existing.get("readAt") or "")
        acknowledged_at = str(existing.get("acknowledgedAt") or "")
        important_value = bool(existing.get("important"))
        usefulness_value = str(existing.get("usefulness") or "")
        feedback_reason_value = str(existing.get("feedbackReason") or "")
        feedback_at = str(existing.get("feedbackAt") or "")
        if read is not None:
            read_at = stamp if read else ""
        if acknowledged is not None:
            acknowledged_at = stamp if acknowledged else ""
            if acknowledged:
                read_at = read_at or stamp
        if important is not None:
            important_value = bool(important)
        if usefulness is not None:
            feedback = normalize_notification_feedback(usefulness, feedback_reason)
            usefulness_value = feedback["usefulness"]
            feedback_reason_value = feedback["reason"]
            feedback_at = stamp if usefulness_value else ""
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO notification_inbox_receipts "
                "(recipient_id, job_id, read_at, acknowledged_at, important, usefulness, "
                "feedback_reason, feedback_at, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE read_at = VALUES(read_at), acknowledged_at = VALUES(acknowledged_at), "
                "important = VALUES(important), usefulness = VALUES(usefulness), "
                "feedback_reason = VALUES(feedback_reason), feedback_at = VALUES(feedback_at), "
                "updated_at = VALUES(updated_at)",
                (
                    recipient,
                    job_key,
                    read_at,
                    acknowledged_at,
                    int(important_value),
                    usefulness_value,
                    feedback_reason_value,
                    feedback_at,
                    stamp,
                ),
            )
        return {
            "jobId": job_key,
            "recipientId": recipient,
            "readAt": read_at,
            "acknowledgedAt": acknowledged_at,
            "important": important_value,
            "usefulness": usefulness_value,
            "feedbackReason": feedback_reason_value,
            "feedbackAt": feedback_at,
            "receiptUpdatedAt": stamp,
        }

    def message_quality_summary(
        self,
        recipient_id: str = "local-owner",
        window_days: int = 90,
    ) -> Dict[str, object]:
        recipient = str(recipient_id or "local-owner").strip()[:191] or "local-owner"
        days = max(7, min(365, int(window_days or 90)))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT receipt.usefulness, receipt.feedback_reason, COUNT(*) AS count "
                "FROM notification_inbox_receipts AS receipt "
                "JOIN notification_jobs ON notification_jobs.job_id = receipt.job_id "
                "WHERE receipt.recipient_id = %s AND receipt.feedback_at >= %s "
                "AND receipt.usefulness IN ('helpful', 'not-helpful') "
                "AND notification_jobs.message_type IN (%s, %s, %s, %s, %s, %s, %s, %s) "
                "AND notification_jobs.status = 'done' "
                "GROUP BY receipt.usefulness, receipt.feedback_reason",
                (
                    recipient,
                    cutoff,
                    INVESTMENT_INSIGHT,
                    NEWS_DIGEST,
                    INVESTMENT_CALENDAR_REMINDER,
                    MODEL_BUY,
                    MODEL_SELL,
                    WATCHLIST_BUY_CANDIDATE,
                    WATCHLIST_ONTOLOGY_SIGNAL,
                    HOLDING_TIMING,
                ),
            ).fetchall()
        helpful = 0
        not_helpful = 0
        reason_counts: Dict[str, int] = {}
        for row in rows or []:
            count = int(row.get("count") or 0)
            usefulness = str(row.get("usefulness") or "")
            reason = str(row.get("feedback_reason") or "unspecified")
            if usefulness == "helpful":
                helpful += count
            elif usefulness == "not-helpful":
                not_helpful += count
            reason_counts[reason] = reason_counts.get(reason, 0) + count
        sample_count = helpful + not_helpful
        return {
            "version": "notification-message-quality-v1",
            "status": "measured" if sample_count else "warming-up",
            "windowDays": days,
            "sampleCount": sample_count,
            "helpfulCount": helpful,
            "notHelpfulCount": not_helpful,
            "helpfulPct": round((helpful / sample_count) * 100, 2) if sample_count else 0.0,
            "reasonCounts": [
                {"reason": reason, "count": count}
                for reason, count in sorted(
                    reason_counts.items(),
                    key=lambda item: (-item[1], item[0]),
                )
            ],
            "basis": "explicit-owner-feedback",
        }

    def negative_feedback_evidence(
        self,
        recipient_id: str,
        reason: str,
        limit: int = 20,
    ) -> List[Dict[str, object]]:
        recipient = str(recipient_id or "local-owner").strip()[:191] or "local-owner"
        normalized_reason = str(reason or "unspecified").strip().lower()[:64]
        maximum = max(1, min(100, int(limit or 20)))
        try:
            window_days = int(float(str(
                self.runtime_settings.get("investmentMessageQualityWindowDays") or 90
            )))
        except (TypeError, ValueError):
            window_days = 90
        window_days = max(7, min(365, window_days))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat().replace("+00:00", "Z")
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT notification_jobs.job_id, notification_jobs.decision_episode_id, "
                "notification_jobs.message_type, notification_jobs.symbol, receipt.feedback_at "
                "FROM notification_inbox_receipts AS receipt "
                "JOIN notification_jobs ON notification_jobs.job_id = receipt.job_id "
                "WHERE receipt.recipient_id = %s AND receipt.usefulness = 'not-helpful' "
                "AND receipt.feedback_reason = %s AND receipt.feedback_at >= %s "
                "AND notification_jobs.status = 'done' "
                "ORDER BY receipt.feedback_at DESC, notification_jobs.job_id DESC LIMIT %s",
                (recipient, normalized_reason, cutoff, maximum),
            ).fetchall()
        return [
            {
                "jobId": str(row.get("job_id") or ""),
                "decisionEpisodeId": str(row.get("decision_episode_id") or ""),
                "messageType": str(row.get("message_type") or ""),
                "symbol": str(row.get("symbol") or ""),
                "feedbackAt": str(row.get("feedback_at") or ""),
            }
            for row in rows or []
        ]

    def mark_all_read(self, recipient_id: str, scope: str = "investment") -> int:
        recipient = str(recipient_id or "local-owner").strip()[:191] or "local-owner"
        clauses, params = self._recent_filters(scope=scope)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        stamp = utc_now()
        with self.connect() as connection:
            cursor = connection.execute(
                "INSERT INTO notification_inbox_receipts "
                "(recipient_id, job_id, read_at, acknowledged_at, important, updated_at) "
                "SELECT %s, notification_jobs.job_id, %s, '', 0, %s FROM notification_jobs" + where + " "
                "ON DUPLICATE KEY UPDATE read_at = VALUES(read_at), updated_at = VALUES(updated_at)",
                [recipient, stamp, stamp] + params,
            )
        return max(0, int(cursor.rowcount or 0))

    def get(self, job_id: str) -> Optional[NotificationJob]:
        target = str(job_id or "").strip()
        if not target:
            return None
        with self.connect() as connection:
            row = connection.execute(
                "SELECT text, payload_json FROM notification_jobs WHERE job_id = %s",
                (target,),
            ).fetchone()
            if not row:
                from digital_twin.infrastructure.mysql_history_archive import read_archived_row
                row = read_archived_row(connection, "notification_jobs", {"job_id": target})
        return self.job_from_row(row) if row else None

    def record_lifecycle_with_connection(
        self,
        connection,
        job: NotificationJob,
        stage: str,
        outcome: str,
        reason: str = "",
        metadata: Dict[str, object] = None,
    ) -> Dict[str, object]:
        details = {
            "messageType": str(job.message_type or ""),
            "status": str(job.status or ""),
            "attempts": int(job.attempts or 0),
            **dict(metadata or {}),
        }
        if stage in {"delivered", "failed", "suppressed"}:
            context = dict(job.context or {})
            details["finalDelivery"] = {
                "state": stage,
                "reasonCode": str(context.get("deliverySuppressionReason") or "unspecified-policy") if stage == "suppressed" else stage,
                "subjectCaseId": str(context.get("investmentSubjectDecisionCaseId") or ""),
                "aiRequestId": str((context.get("notificationAiQueue") or {}).get("requestId") or ""),
                "deliveryAttemptId": str(context.get("deliveryAttemptId") or ""),
            }
        event = NotificationLifecycleEvent(
            job_id=str(job.job_id or ""),
            stage=str(stage or ""),
            outcome=str(outcome or ""),
            reason=str(reason or "")[:2000],
            metadata=details,
        )
        payload = event.to_dict()
        connection.execute(
            "INSERT INTO notification_lifecycle_events "
            "(event_id, job_id, stage, outcome, reason, metadata_json, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                payload["eventId"],
                payload["jobId"],
                payload["stage"],
                payload["outcome"],
                payload["reason"],
                json_dumps(payload["metadata"]),
                payload["createdAt"],
            ),
        )
        return payload

    def record_lifecycle(
        self,
        job: NotificationJob,
        stage: str,
        outcome: str,
        reason: str = "",
        metadata: Dict[str, object] = None,
    ) -> Dict[str, object]:
        with self.transaction() as connection:
            return self.record_lifecycle_with_connection(
                connection,
                job,
                stage,
                outcome,
                reason,
                metadata,
            )

    def lifecycle_for_job(self, job_id: str) -> List[Dict[str, object]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT event_id, job_id, stage, outcome, reason, metadata_json, created_at "
                "FROM notification_lifecycle_events WHERE job_id = %s "
                "ORDER BY created_at, event_id",
                (str(job_id or "")[:191],),
            ).fetchall()
        return [
            {
                "eventId": str(row.get("event_id") or ""),
                "jobId": str(row.get("job_id") or ""),
                "stage": str(row.get("stage") or ""),
                "outcome": str(row.get("outcome") or ""),
                "reason": str(row.get("reason") or ""),
                "metadata": _json_loads(row.get("metadata_json"), {}),
                "createdAt": str(row.get("created_at") or ""),
            }
            for row in rows
        ]

    def start_delivery_attempt(
        self,
        job: NotificationJob,
        channel: str,
        audience: str,
        metadata: Dict[str, object] = None,
    ) -> str:
        attempt_id = uuid.uuid4().hex
        stamp = utc_now()
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO notification_delivery_attempts "
                "(attempt_id, job_id, channel, audience, provider, status, reason, metadata_json, started_at, completed_at) "
                "VALUES (%s, %s, %s, %s, '', 'started', '', %s, %s, '')",
                (
                    attempt_id,
                    str(job.job_id or "")[:191],
                    str(channel or "")[:64],
                    str(audience or "")[:64],
                    json_dumps(dict(metadata or {})),
                    stamp,
                ),
            )
            self.record_lifecycle_with_connection(
                connection,
                job,
                "dispatching",
                "started",
                metadata={"attemptId": attempt_id, "channel": channel, "audience": audience},
            )
        return attempt_id

    def complete_delivery_attempt(
        self,
        job: NotificationJob,
        attempt_id: str,
        delivered: bool,
        provider: str = "",
        reason: str = "",
        metadata: Dict[str, object] = None,
    ) -> None:
        stamp = utc_now()
        status = "delivered" if delivered else "failed"
        open_attempt = " AND status = 'started'" if job.message_type == MARKET_OBSERVATION else ""
        with self.transaction() as connection:
            connection.execute(
                "UPDATE notification_delivery_attempts SET provider = %s, status = %s, reason = %s, "
                "metadata_json = %s, completed_at = %s WHERE attempt_id = %s AND job_id = %s" + open_attempt,
                (
                    str(provider or "")[:191],
                    status,
                    str(reason or "")[:2000],
                    json_dumps(dict(metadata or {})),
                    stamp,
                    str(attempt_id or "")[:191],
                    str(job.job_id or "")[:191],
                ),
            )

    def owns_market_delivery_claim(self, job: NotificationJob) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT attempts FROM notification_jobs WHERE job_id = %s AND status = 'processing' "
                "AND account_id = %s AND message_type = %s",
                (job.job_id, job.account_id, MARKET_OBSERVATION),
            ).fetchone()
        return bool(row and row["attempts"] == job.attempts)

    def verified_market_delivery_receipt(self, job: NotificationJob):
        """Recover a committed account receipt without rendering or sending again."""
        if job.message_type != MARKET_OBSERVATION:
            return None
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT attempt_id, provider, completed_at, metadata_json FROM notification_delivery_attempts "
                "WHERE job_id = %s AND status = 'delivered' AND channel = 'accountNotification' "
                "AND audience = 'account' AND completed_at <> '' ORDER BY completed_at, attempt_id",
                (job.job_id,),
            ).fetchall()
        for row in rows:
            metadata = _json_loads(row.get("metadata_json"), {})
            message = metadata.get("renderedMessage")
            if (metadata.get("receiptVerified") is True and metadata.get("accountId") == job.account_id
                    and metadata.get("messageType") == MARKET_OBSERVATION and isinstance(message, str) and message
                    and metadata.get("messageSha256") == hashlib.sha256(message.encode("utf-8")).hexdigest()):
                return {"attemptId": row["attempt_id"], "provider": row["provider"], "completedAt": row["completed_at"],
                        "message": message, "detail": metadata.get("priceCurrentDetailText")}
        return None

    def delivery_attempts_for_job(self, job_id: str) -> List[Dict[str, object]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT attempt_id, job_id, channel, audience, provider, status, reason, metadata_json, "
                "started_at, completed_at FROM notification_delivery_attempts WHERE job_id = %s "
                "ORDER BY started_at, attempt_id",
                (str(job_id or "")[:191],),
            ).fetchall()
        return [
            {
                "attemptId": str(row.get("attempt_id") or ""),
                "jobId": str(row.get("job_id") or ""),
                "channel": str(row.get("channel") or ""),
                "audience": str(row.get("audience") or ""),
                "provider": str(row.get("provider") or ""),
                "status": str(row.get("status") or ""),
                "reason": str(row.get("reason") or ""),
                "metadata": _json_loads(row.get("metadata_json"), {}),
                "startedAt": str(row.get("started_at") or ""),
                "completedAt": str(row.get("completed_at") or ""),
            }
            for row in rows
        ]

    @staticmethod
    def compact_job_payload(job: NotificationJob) -> Dict[str, object]:
        """Keep the message body in its indexed column only.

        Older rows contain ``text`` in both columns. ``job_from_row`` accepts
        both layouts so rows migrate naturally on their next state update.
        """
        payload = job.to_dict()
        payload.pop("text", None)
        if job.message_type in {NEWS_DIGEST, INVESTMENT_INSIGHT}:
            payload["articleIdentitySummary"] = article_history_summary(payload["context"])
        return compact_payload(payload)

    @staticmethod
    def job_from_row(row) -> NotificationJob:
        payload = expand_payload(_json_loads(row.get("payload_json"), {}))
        if not payload.get("text"):
            payload["text"] = str(row.get("text") or "")
        return NotificationJob.from_dict(payload)

    @staticmethod
    def list_job_from_row(row) -> NotificationJob:
        """Build the small read model used by the outbox list.

        Only persisted classification leaves are included. The complete
        immutable context is still loaded exclusively for a selected detail.
        """
        context = {
            "symbol": str(row.get("symbol") or ""),
            "investmentDecisionEpisodeId": str(row.get("decision_episode_id") or ""),
            "decisionKey": str(row.get("decision_key") or ""),
            "apiSource": str(row.get("api_source") or "notification_jobs"),
            "dataQuality": str(row.get("data_quality") or "actual"),
            "isMock": bool(row.get("is_mock")),
            "_notificationListProjection": True,
        }
        presentation = _json_loads(row.get("presentation_json"), {})
        for path in NOTIFICATION_LIST_PRESENTATION_PATHS:
            value = presentation.get(path)
            if value in (None, "", {}, []):
                continue
            parts = path.split(".")
            target = context
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            target[parts[-1]] = value
        if any(
            key in row
            for key in (
                "receipt_read_at",
                "receipt_acknowledged_at",
                "receipt_important",
                "receipt_usefulness",
                "receipt_feedback_reason",
                "receipt_feedback_at",
                "receipt_updated_at",
            )
        ):
            context["notificationReceipt"] = {
                "readAt": str(row.get("receipt_read_at") or ""),
                "acknowledgedAt": str(row.get("receipt_acknowledged_at") or ""),
                "important": bool(row.get("receipt_important")),
                "usefulness": str(row.get("receipt_usefulness") or ""),
                "feedbackReason": str(row.get("receipt_feedback_reason") or ""),
                "feedbackAt": str(row.get("receipt_feedback_at") or ""),
                "receiptUpdatedAt": str(row.get("receipt_updated_at") or ""),
            }
        return NotificationJob(
            job_id=str(row.get("job_id") or ""),
            account_id=str(row.get("account_id") or ""),
            account_label=str(row.get("account_label") or ""),
            message_type=str(row.get("message_type") or "notification"),
            text=str(row.get("text") or ""),
            context=context,
            status=str(row.get("status") or "pending"),
            attempts=int(row.get("attempts") or 0),
            created_at=str(row.get("created_at") or ""),
            updated_at=str(row.get("updated_at") or ""),
            last_error=str(row.get("last_error") or ""),
            source_event_id=str(row.get("source_event_id") or ""),
            source_event_name=str(row.get("source_event_name") or ""),
        )

    def upsert_job_with_connection(self, connection, job: NotificationJob) -> None:
        payload = self.compact_job_payload(job)
        dedupe_value = str(job.dedupe_key or "").strip()[:191] or None
        linkage = self.notification_linkage(job)
        cursor = connection.execute(
            """
            UPDATE notification_jobs
            SET account_id = %s,
                account_label = %s,
                message_type = %s,
                source_event_id = %s,
                source_event_name = %s,
                symbol = %s,
                decision_episode_id = %s,
                decision_key = %s,
                api_source = %s,
                data_quality = %s,
                is_mock = %s,
                dedupe_key = %s,
                status = %s,
                attempts = %s,
                created_at = %s,
                updated_at = %s,
                last_error = %s,
                text = %s,
                payload_json = %s,
                list_presentation_json = %s
            WHERE job_id = %s
            """,
            (
                job.account_id,
                job.account_label,
                job.message_type,
                job.source_event_id,
                job.source_event_name,
                linkage["symbol"],
                linkage["decisionEpisodeId"],
                linkage["decisionKey"],
                linkage["apiSource"],
                linkage["dataQuality"],
                int(linkage["isMock"]),
                dedupe_value,
                job.status,
                job.attempts,
                job.created_at,
                job.updated_at,
                job.last_error,
                job.text,
                json_dumps(payload),
                presentation_json(job.context),
                job.job_id,
            ),
        )
        if not cursor.rowcount:
            connection.execute(
                """
                INSERT INTO notification_jobs (
                    job_id, account_id, account_label, message_type, source_event_id, source_event_name,
                    symbol, decision_episode_id, decision_key, api_source, data_quality, is_mock, dedupe_key, status, attempts,
                    created_at, updated_at, last_error, text, payload_json, list_presentation_json
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    job.job_id,
                    job.account_id,
                    job.account_label,
                    job.message_type,
                    job.source_event_id,
                    job.source_event_name,
                    linkage["symbol"],
                    linkage["decisionEpisodeId"],
                    linkage["decisionKey"],
                    linkage["apiSource"],
                    linkage["dataQuality"],
                    int(linkage["isMock"]),
                    dedupe_value,
                    job.status,
                    job.attempts,
                    job.created_at,
                    job.updated_at,
                    job.last_error,
                    job.text,
                    json_dumps(payload),
                    presentation_json(job.context),
                ),
            )
        decision_episode_id = str(linkage.get("decisionEpisodeId") or "").strip()[:191]
        if decision_episode_id:
            connection.execute(
                """
                INSERT INTO decision_notification_receipts (
                    job_id, decision_episode_id, decision_key, account_id, symbol,
                    message_type, status, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    decision_episode_id = VALUES(decision_episode_id),
                    decision_key = VALUES(decision_key),
                    account_id = VALUES(account_id),
                    symbol = VALUES(symbol),
                    message_type = VALUES(message_type),
                    status = VALUES(status),
                    updated_at = VALUES(updated_at)
                """,
                (
                    job.job_id,
                    decision_episode_id,
                    str(linkage.get("decisionKey") or "")[:191],
                    str(job.account_id or "")[:191],
                    str(linkage.get("symbol") or "")[:64],
                    str(job.message_type or "notification")[:191],
                    str(job.status or "pending")[:32],
                    str(job.created_at or ""),
                    str(job.updated_at or job.created_at or ""),
                ),
            )

    def upsert_job(self, job: NotificationJob) -> None:
        with self.transaction() as connection:
            self.upsert_job_with_connection(connection, job)

    def rule_for_connection(self, connection, message_type: str) -> NotificationRuleConfig:
        key = str(message_type or "notification").strip() or "notification"
        row = connection.execute("SELECT * FROM notification_rules WHERE message_type = %s", (key,)).fetchone()
        return rule_from_row(row) if row else default_notification_rule(key)

    def similar_history_for_rule(self, job: NotificationJob, rule: NotificationRuleConfig, fingerprint: str):
        with self.connect() as connection:
            return self.similar_history_with_connection(connection, job, rule, fingerprint)

    def sent_article_filter_enabled(self) -> bool:
        value = self.runtime_settings.get("sentArticleFilterEnabled", self.runtime_settings.get("newsSentArticleFilterEnabled"))
        if value in (None, ""):
            return True
        return str(value).strip().lower() not in {"0", "false", "no", "off", "disabled"}

    def sent_article_history_limit(self) -> int:
        try:
            return max(20, min(300, int(self.runtime_settings.get("sentArticleFilterHistoryLimit") or 120)))
        except (TypeError, ValueError):
            return 120

    def sent_article_delivery_ledger_key_limit(self) -> int:
        return max(100, min(1000, self.sent_article_history_limit() * 8))

    def sent_article_delivery_ledger_keys_with_connection(self, connection, account_id: str = "") -> set:
        """Read compact, durable article identities without retaining alert payloads."""
        if not self.sent_article_filter_enabled():
            return set()
        rows = connection.execute(
            """
            SELECT identity_key
            FROM notification_article_delivery_ledger
            WHERE account_id = %s
              AND delivered_at >= CAST(%s AS CHAR CHARACTER SET utf8mb4) COLLATE utf8mb4_unicode_ci
            ORDER BY delivered_at DESC, identity_key DESC
            LIMIT %s
            """,
            (
                str(account_id or "").strip()[:191],
                sent_article_delivery_ledger_cutoff(self.runtime_settings),
                self.sent_article_delivery_ledger_key_limit(),
            ),
        ).fetchall()
        return {
            str(row["identity_key"] or "").strip()
            for row in rows
            if suppressible_identity_key(row["identity_key"])
        }

    def record_article_delivery_context_with_connection(
        self,
        connection,
        account_id: str,
        message_type: str,
        context: Dict[str, object],
        source_job_id: str = "",
        delivered_at: str = "",
        identity_keys=None,
    ) -> int:
        """Persist only article identity keys once delivery succeeds.

        Full notification payloads are intentionally retained for a very short
        operator window. This compact ledger is the independent duplicate
        memory needed after those payloads are removed for disk control.
        """
        probe = NotificationJob(
            job_id=str(source_job_id or ""),
            account_id=str(account_id or ""),
            account_label="",
            message_type=str(message_type or ""),
            text="",
            context=dict(context or {}),
        )
        if not self.sent_article_filter_enabled() or not self.article_driven_job(probe):
            return 0
        keys = sorted({
            str(key or "").strip()[:191]
            for key in (collect_article_identity_keys_from_context(probe.context, max_depth=7, max_nodes=600, max_keys=800)
                        if identity_keys is None else identity_keys)
            if str(key or "").strip()
        })[: self.sent_article_delivery_ledger_key_limit()]
        if not keys:
            return 0
        stamp = str(delivered_at or utc_now()).strip() or utc_now()
        safe_account_id = str(account_id or "").strip()[:191]
        safe_job_id = str(source_job_id or "").strip()[:191]
        safe_message_type = str(message_type or "").strip()[:191]
        for identity_key in keys:
            connection.execute(
                """
                INSERT INTO notification_article_delivery_ledger (
                    account_id, identity_key, delivered_at, updated_at, source_job_id, message_type
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    delivered_at = VALUES(delivered_at),
                    updated_at = VALUES(updated_at),
                    source_job_id = VALUES(source_job_id),
                    message_type = VALUES(message_type)
                """,
                (safe_account_id, identity_key, stamp, stamp, safe_job_id, safe_message_type),
            )
        return len(keys)

    def record_article_delivery_with_connection(self, connection, job: NotificationJob) -> int:
        return self.record_article_delivery_context_with_connection(
            connection,
            job.account_id,
            job.message_type,
            job.context or {},
            source_job_id=job.job_id,
            delivered_at=job.updated_at or job.created_at,
        )

    def backfill_sent_article_delivery_ledger(self) -> int:
        """Seed the durable ledger from the bounded live delivery history."""
        if not self.sent_article_filter_enabled():
            return 0
        with self.transaction() as connection:
            rows = connection.execute(
                """
                SELECT job_id, account_id, message_type, updated_at, created_at,
                       JSON_EXTRACT(payload_json, '$.articleIdentitySummary') AS article_summary
                FROM notification_jobs
                WHERE status IN ('done', 'sent')
                  AND message_type IN (%s, %s)
                ORDER BY updated_at DESC, job_id DESC
                LIMIT %s
                """,
                (NEWS_DIGEST, INVESTMENT_INSIGHT, self.sent_article_delivery_ledger_key_limit()),
            ).fetchall()
            written = 0
            for row in rows:
                context, keys = self.article_history_row_with_connection(connection, row)
                written += self.record_article_delivery_context_with_connection(
                    connection,
                    row["account_id"],
                    row["message_type"],
                    context,
                    source_job_id=row["job_id"],
                    delivered_at=row["updated_at"] or row["created_at"],
                    identity_keys=keys,
                )
            return written

    def sent_article_identity_keys(self, account_id: str = "", limit: int = 0) -> set:
        """Expose the durable duplicate-filter surface to news ingestion."""
        if not self.sent_article_filter_enabled():
            return set()
        probe = NotificationJob.create(
            "",
            account_id=str(account_id or ""),
            message_type=NEWS_DIGEST,
        )
        with self.transaction() as connection:
            return self.sent_article_history_keys_with_connection(connection, probe)

    def remove_weak_article_delivery_identities(self, dry_run: bool = True) -> Dict[str, object]:
        with self.transaction() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM notification_article_delivery_ledger
                WHERE identity_key LIKE 'takeaway:%%' OR identity_key LIKE 'title:%%'
                """
            ).fetchone() or {}
            count = int(row.get("count") or 0)
            deleted = 0
            if count and not dry_run:
                cursor = connection.execute(
                    """
                    DELETE FROM notification_article_delivery_ledger
                    WHERE identity_key LIKE 'takeaway:%%' OR identity_key LIKE 'title:%%'
                    """
                )
                deleted = max(0, int(getattr(cursor, "rowcount", 0) or 0))
        return {
            "dryRun": bool(dry_run),
            "weakIdentityCount": count,
            "deletedCount": deleted,
        }

    def backfill_news_event_family_delivery_identities(
        self,
        evidence_store,
        limit: int = 300,
        dry_run: bool = True,
    ) -> Dict[str, object]:
        jobs = self.recent(
            limit=max(1, min(500, int(limit or 300))),
            message_type=NEWS_DIGEST,
            status="done",
        )
        candidates = []
        for job in jobs or []:
            context = job.context if isinstance(job.context, dict) else {}
            digest = context.get("newsDigest") if isinstance(context.get("newsDigest"), dict) else {}
            evidence_id = str(digest.get("primaryEvidenceId") or "").strip()
            item = evidence_store.get(evidence_id) if evidence_id else None
            if not item or not callable(getattr(item, "to_dict", None)):
                continue
            for identity_key in sorted(article_event_family_keys(item.to_dict())):
                candidates.append((job, identity_key))

        inserted = 0
        if candidates and not dry_run:
            with self.transaction() as connection:
                for job, identity_key in candidates:
                    stamp = str(job.updated_at or job.created_at or utc_now()).strip() or utc_now()
                    cursor = connection.execute(
                        """
                        INSERT IGNORE INTO notification_article_delivery_ledger (
                            account_id, identity_key, delivered_at, updated_at, source_job_id, message_type
                        ) VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            str(job.account_id or "")[:191],
                            identity_key[:191],
                            stamp,
                            stamp,
                            str(job.job_id or "")[:191],
                            NEWS_DIGEST,
                        ),
                    )
                    inserted += max(0, int(getattr(cursor, "rowcount", 0) or 0))
        return {
            "dryRun": bool(dry_run),
            "scannedJobCount": len(jobs or []),
            "candidateKeyCount": len(candidates),
            "insertedKeyCount": inserted,
        }

    def record_news_notification_admission(self, payload: Dict[str, object]) -> str:
        values = dict(payload or {})
        identity = "|".join([
            str(values.get("accountId") or ""),
            str(values.get("evidenceId") or ""),
            str(values.get("policyVersion") or ""),
        ])
        head_id = "news-admission-head:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
        stamp = utc_now()
        decision = str(values.get("decision") or "suppressed")[:32]
        reason_code = str(values.get("reasonCode") or "")[:96]
        matched_keys_json = json_dumps(sorted({str(key or "") for key in values.get("matchedIdentityKeys") or [] if str(key or "")}))
        source_event_id = str(values.get("sourceEventId") or "")[:191]
        notification_job_id = str(values.get("notificationJobId") or "")[:191]
        with self.transaction() as connection:
            previous = connection.execute(
                "SELECT * FROM news_notification_admission_heads WHERE admission_head_id = %s FOR UPDATE",
                (head_id,),
            ).fetchone()
            previous_decision = str((previous or {}).get("decision") or "")
            previous_reason = str((previous or {}).get("reason_code") or "")
            previous_keys = str((previous or {}).get("matched_identity_keys_json") or "[]")
            previous_job = str((previous or {}).get("notification_job_id") or "")
            effective_job = notification_job_id
            if (
                previous
                and not effective_job
                and previous_decision == decision
                and previous_reason == reason_code
            ):
                effective_job = previous_job
            transitioned = not previous or (
                previous_decision,
                previous_reason,
                previous_keys,
                previous_job,
            ) != (
                decision,
                reason_code,
                matched_keys_json,
                effective_job,
            )
            if not previous:
                connection.execute(
                    """
                    INSERT INTO news_notification_admission_heads (
                        admission_head_id, account_id, evidence_id, symbol,
                        source_revision, enrichment_revision, policy_version,
                        decision, reason_code, matched_identity_keys_json,
                        source_event_id, notification_job_id, observation_count,
                        first_observed_at, last_observed_at, last_transition_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s)
                    """,
                    (
                        head_id,
                        str(values.get("accountId") or "")[:191],
                        str(values.get("evidenceId") or "")[:191],
                        str(values.get("symbol") or "")[:64],
                        str(values.get("sourceRevision") or "")[:191],
                        str(values.get("enrichmentRevision") or "")[:191],
                        str(values.get("policyVersion") or "")[:191],
                        decision,
                        reason_code,
                        matched_keys_json,
                        source_event_id,
                        effective_job,
                        stamp,
                        stamp,
                        stamp,
                    ),
                )
            else:
                connection.execute(
                    """
                    UPDATE news_notification_admission_heads
                    SET source_revision = %s, enrichment_revision = %s,
                        decision = %s, reason_code = %s,
                        matched_identity_keys_json = %s,
                        source_event_id = %s, notification_job_id = %s,
                        observation_count = observation_count + 1,
                        last_observed_at = %s,
                        last_transition_at = CASE WHEN %s THEN %s ELSE last_transition_at END
                    WHERE admission_head_id = %s
                    """,
                    (
                        str(values.get("sourceRevision") or "")[:191],
                        str(values.get("enrichmentRevision") or "")[:191],
                        decision,
                        reason_code,
                        matched_keys_json,
                        source_event_id,
                        effective_job,
                        stamp,
                        int(transitioned),
                        stamp,
                        head_id,
                    ),
                )
            if transitioned:
                admission_id = "news-admission:" + uuid.uuid4().hex
                connection.execute(
                    """
                    INSERT INTO news_notification_admissions (
                        admission_id, account_id, evidence_id, symbol,
                        source_revision, enrichment_revision, policy_version,
                        decision, reason_code, matched_identity_keys_json,
                        source_event_id, notification_job_id, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        admission_id,
                        str(values.get("accountId") or "")[:191],
                        str(values.get("evidenceId") or "")[:191],
                        str(values.get("symbol") or "")[:64],
                        str(values.get("sourceRevision") or "")[:191],
                        str(values.get("enrichmentRevision") or "")[:191],
                        str(values.get("policyVersion") or "")[:191],
                        decision,
                        reason_code,
                        matched_keys_json,
                        source_event_id,
                        effective_job,
                        stamp,
                        stamp,
                    ),
                )
        return head_id

    def news_notification_admission_status(self) -> Dict[str, object]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT decision, reason_code, COUNT(*) AS count, MAX(last_observed_at) AS latest_updated_at
                FROM news_notification_admission_heads
                GROUP BY decision, reason_code
                """
            ).fetchall()
            history = connection.execute(
                "SELECT COUNT(*) AS count, MAX(updated_at) AS latest_updated_at FROM news_notification_admissions"
            ).fetchone() or {}
        return {
            "decisions": [
                {
                    "decision": str(row.get("decision") or ""),
                    "reasonCode": str(row.get("reason_code") or ""),
                    "count": int(row.get("count") or 0),
                    "latestUpdatedAt": str(row.get("latest_updated_at") or ""),
                }
                for row in rows or []
            ],
            "headCount": sum(int(row.get("count") or 0) for row in rows or []),
            "transitionCount": int(history.get("count") or 0),
            "latestTransitionAt": str(history.get("latest_updated_at") or ""),
        }

    def repair_news_notification_admissions(self, dry_run: bool = True) -> Dict[str, object]:
        """Collapse replay observations into one head and meaningful transitions."""

        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM news_notification_admissions ORDER BY created_at, admission_id FOR UPDATE"
            ).fetchall()
            existing_heads = connection.execute(
                "SELECT * FROM news_notification_admission_heads FOR UPDATE"
            ).fetchall()
            grouped: Dict[Tuple[str, ...], List[Dict[str, object]]] = {}
            for raw in rows or []:
                row = dict(raw or {})
                key = (
                    str(row.get("account_id") or ""),
                    str(row.get("evidence_id") or ""),
                    str(row.get("policy_version") or ""),
                )
                grouped.setdefault(key, []).append(row)
            existing_by_key: Dict[Tuple[str, ...], List[Dict[str, object]]] = {}
            for raw in existing_heads or []:
                row = dict(raw or {})
                key = (
                    str(row.get("account_id") or ""),
                    str(row.get("evidence_id") or ""),
                    str(row.get("policy_version") or ""),
                )
                existing_by_key.setdefault(key, []).append(row)
            transition_groups: Dict[Tuple[str, ...], List[Dict[str, object]]] = {}
            for key, group_rows in grouped.items():
                previous_state = None
                for row in group_rows:
                    state = (
                        str(row.get("decision") or ""),
                        str(row.get("reason_code") or ""),
                        str(row.get("matched_identity_keys_json") or "[]"),
                        str(row.get("notification_job_id") or ""),
                    )
                    if state != previous_state:
                        transition_groups.setdefault(key, []).append(row)
                        previous_state = state
            transitions = [
                row
                for key in grouped
                for row in transition_groups.get(key, [])
            ]
            logical_keys = list(dict.fromkeys([*grouped.keys(), *existing_by_key.keys()]))
            result = {
                "dryRun": bool(dry_run),
                "observationCount": len(rows or []),
                "headCount": len(logical_keys),
                "transitionCount": len(transitions),
                "removedReplayObservationCount": max(0, len(rows or []) - len(transitions)),
            }
            if dry_run:
                return result
            connection.execute("DELETE FROM news_notification_admission_heads")
            connection.execute("DELETE FROM news_notification_admissions")
            for key in logical_keys:
                group_rows = grouped.get(key, [])
                head_rows = existing_by_key.get(key, [])
                latest_history = group_rows[-1] if group_rows else {}
                latest_head = max(
                    head_rows,
                    default={},
                    key=lambda row: str(row.get("last_observed_at") or ""),
                )
                history_at = str(latest_history.get("updated_at") or latest_history.get("created_at") or "")
                head_at = str(latest_head.get("last_observed_at") or "")
                latest = latest_head if head_at >= history_at else latest_history
                first_candidates = [
                    str(row.get("created_at") or "") for row in group_rows[:1]
                ] + [
                    str(row.get("first_observed_at") or "") for row in head_rows
                ]
                first_at = min((value for value in first_candidates if value), default=utc_now())
                last_at = max(history_at, head_at, first_at)
                transition_rows = transition_groups.get(key, [])
                transition_at = str(
                    (transition_rows[-1] if transition_rows else {}).get("updated_at")
                    or (transition_rows[-1] if transition_rows else {}).get("created_at")
                    or ""
                )
                existing_transition_at = max(
                    (str(row.get("last_transition_at") or "") for row in head_rows),
                    default="",
                )
                last_transition_at = max(transition_at, existing_transition_at, first_at)
                observation_count = max(
                    len(group_rows),
                    sum(int(row.get("observation_count") or 0) for row in head_rows),
                    1,
                )
                head_identity = "|".join(key)
                head_id = "news-admission-head:" + hashlib.sha256(head_identity.encode("utf-8")).hexdigest()[:32]
                connection.execute(
                    """
                    INSERT INTO news_notification_admission_heads (
                        admission_head_id, account_id, evidence_id, symbol,
                        source_revision, enrichment_revision, policy_version,
                        decision, reason_code, matched_identity_keys_json,
                        source_event_id, notification_job_id, observation_count,
                        first_observed_at, last_observed_at, last_transition_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        head_id,
                        key[0],
                        key[1],
                        str(latest.get("symbol") or "")[:64],
                        str(latest.get("source_revision") or "")[:191],
                        str(latest.get("enrichment_revision") or "")[:191],
                        key[2],
                        str(latest.get("decision") or "suppressed")[:32],
                        str(latest.get("reason_code") or "")[:96],
                        str(latest.get("matched_identity_keys_json") or "[]"),
                        str(latest.get("source_event_id") or "")[:191],
                        str(latest.get("notification_job_id") or "")[:191],
                        observation_count,
                        first_at,
                        last_at,
                        last_transition_at,
                    ),
                )
            for row in transitions:
                connection.execute(
                    """
                    INSERT INTO news_notification_admissions (
                        admission_id, account_id, evidence_id, symbol,
                        source_revision, enrichment_revision, policy_version,
                        decision, reason_code, matched_identity_keys_json,
                        source_event_id, notification_job_id, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        str(row.get("admission_id") or "news-admission:" + uuid.uuid4().hex),
                        str(row.get("account_id") or "")[:191],
                        str(row.get("evidence_id") or "")[:191],
                        str(row.get("symbol") or "")[:64],
                        str(row.get("source_revision") or "")[:191],
                        str(row.get("enrichment_revision") or "")[:191],
                        str(row.get("policy_version") or "")[:191],
                        str(row.get("decision") or "suppressed")[:32],
                        str(row.get("reason_code") or "")[:96],
                        str(row.get("matched_identity_keys_json") or "[]"),
                        str(row.get("source_event_id") or "")[:191],
                        str(row.get("notification_job_id") or "")[:191],
                        str(row.get("created_at") or utc_now()),
                        str(row.get("updated_at") or row.get("created_at") or utc_now()),
                    ),
                )
            return result

    @staticmethod
    def article_history_row_with_connection(connection, row):
        summary = _json_loads(row.get("article_summary"), {})
        if isinstance(summary, dict) and summary.get("version") == 1 and isinstance(summary.get("keys"), list):
            return dict(summary.get("context") or {}), set(summary["keys"])
        # Legacy rows remain readable without collecting hundreds of full
        # graphs in a buffered MySQL result. One selected payload at a time.
        stored = connection.execute("SELECT payload_json FROM notification_jobs WHERE job_id=%s", (row["job_id"],)).fetchone()
        payload = expand_payload(_json_loads((stored or {}).get("payload_json"), {}))
        context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        return context, collect_article_identity_keys_from_context(context, max_depth=7, max_nodes=600, max_keys=800)

    def sent_article_history_keys_with_connection(self, connection, job: NotificationJob):
        if not self.sent_article_filter_enabled():
            return set()
        account_id = str(job.account_id or "").strip()
        keys = self.sent_article_delivery_ledger_keys_with_connection(connection, account_id)
        clauses = ["status IN ('done', 'pending', 'processing', 'awaiting_ai')", "message_type IN (%s, %s)"]
        params: List[object] = [NEWS_DIGEST, INVESTMENT_INSIGHT]
        if account_id:
            clauses.append("account_id = %s")
            params.append(account_id)
        params.append(self.sent_article_history_limit())
        rows = connection.execute(
            """
            SELECT job_id, status, account_id, message_type, updated_at, created_at,
                   JSON_EXTRACT(payload_json, '$.articleIdentitySummary') AS article_summary
            FROM notification_jobs
            WHERE """ + " AND ".join(clauses) + """
            ORDER BY created_at DESC, job_id DESC
            LIMIT %s
            """,
            params,
        ).fetchall()
        for row in rows:
            if str(row["job_id"] or "") == job.job_id:
                continue
            context, previous_keys = self.article_history_row_with_connection(connection, row)
            keys.update(previous_keys)
            if str(row["status"] or "") in {"done", "sent"} and previous_keys:
                self.record_article_delivery_context_with_connection(
                    connection,
                    row["account_id"],
                    row["message_type"],
                    context,
                    source_job_id=row["job_id"],
                    delivered_at=row["updated_at"] or row["created_at"],
                    identity_keys=previous_keys,
                )
            if len(keys) >= 800:
                break
        return keys

    def article_signal_tokens(self, value) -> List[str]:
        if isinstance(value, dict):
            tokens: List[str] = []
            for key in ("type", "kind", "name", "messageType", "signalType", "sourceSignalType"):
                if key in value:
                    tokens.extend(self.article_signal_tokens(value.get(key)))
            return tokens
        if isinstance(value, (list, tuple, set)):
            tokens = []
            for item in value:
                tokens.extend(self.article_signal_tokens(item))
            return tokens
        text = str(value or "").strip().casefold()
        return [text] if text else []

    def article_driven_job(self, job: NotificationJob) -> bool:
        if str(job.message_type or "") == NEWS_DIGEST:
            return True
        if str(job.message_type or "") != INVESTMENT_INSIGHT:
            return False
        context = job.context or {}
        insight = context.get("ontologyInsight") if isinstance(context.get("ontologyInsight"), dict) else {}
        values = [
            context.get("dispatchInsightType"),
            context.get("signalType"),
            context.get("sourceSignalType"),
            context.get("sourceSignalTypes"),
            insight.get("dispatchInsightType"),
            insight.get("signalType"),
            insight.get("sourceSignalType"),
            insight.get("sourceSignalTypes"),
        ]
        tokens = []
        for value in values:
            tokens.extend(self.article_signal_tokens(value))
        blob = " ".join(tokens)
        article_markers = [
            "article",
            "dart",
            "disclosure",
            "feed",
            "filing",
            "news",
            "research",
            "rss",
            "sec",
        ]
        return any(marker in blob for marker in article_markers)

    def apply_sent_article_filter_with_connection(self, connection, job: NotificationJob) -> bool:
        # These messages render a frozen, independently checked result. Removing
        # an already delivered article also removes limitation/counter-evidence
        # references and invalidates the reviewed body. Central observation
        # novelty is checked against successful receipts by its delivery guard.
        if str(job.message_type or "") in {OPERATOR_REASONING_REPORT, AI_OBSERVATION, AI_OBSERVATION_DIAGNOSTIC, "aiReport"}:
            return False
        if not self.sent_article_filter_enabled():
            return False
        current_keys = collect_article_identity_keys_from_context(job.context or {})
        if not current_keys:
            return False
        sent_keys = self.sent_article_history_keys_with_connection(connection, job)
        matched_keys = current_keys.intersection(sent_keys)
        if not matched_keys:
            return False
        result = filter_sent_articles_from_context(job.context or {}, sent_keys)
        context = dict(result.context or {})
        context["sentArticleFilter"] = article_filter_context_summary(result, matched_keys)
        job.context = context
        if self.article_driven_job(job) and result.after_count <= 0:
            job.status = "suppressed"
            job.updated_at = utc_now()
            job.last_error = "이미 발송한 기사 또는 같은 제목의 기사만 남아 다시 판단하지 않았습니다."
            job.context["deliverySuppressionReason"] = "sent_article_repeat"
            self.upsert_job_with_connection(connection, job)
            return True
        return False

    def delivery_history_with_connection(self, connection, job, cutoff_text, *, fingerprint="", subject_group="", include_suppressed=False, delivered_only=False):
        """Scope before LIMIT and use transport completion, never enqueue time.

        Historical jobs without cached identity retain the bounded compatibility
        comparison below. New jobs persist these keys at the admission boundary.
        """
        clauses = ["message_type = %s", "account_id = %s", "job_id <> %s", "updated_at >= %s"]
        params = [job.message_type, job.account_id, job.job_id, cutoff_text]
        symbol = self.notification_linkage(job)["symbol"]
        if symbol:
            clauses.append("symbol = %s")
            params.append(symbol)
        def leaf(name):
            return "COALESCE(JSON_UNQUOTE(JSON_EXTRACT(payload_json, '$.context." + name + "')), '')"
        if subject_group:
            clauses.append("(" + leaf("deliverySubjectGroupKey") + " IN ('', %s))")
            params.append(subject_group)
        elif fingerprint:
            stored_fingerprint = "COALESCE(NULLIF(" + leaf("deliveryFingerprint") + ", ''), " + leaf("honeyFingerprint") + ")"
            identity = [stored_fingerprint + " IN ('', %s)"]
            params.append(fingerprint)
            state_key = notification_state_group_key(job)
            if state_key:
                identity.extend([leaf("deliveryStateGroupKey") + " = %s", leaf("honeyStateGroupKey") + " = %s"])
                params.extend([state_key, state_key])
            clauses.append("(" + " OR ".join(identity) + ")")
        statuses = "'done', 'processing', 'failed'" if delivered_only else "'pending', 'processing', 'awaiting_ai', 'done', 'failed'" + (", 'suppressed'" if include_suppressed else "")
        clauses.append("status IN (" + statuses + ")")
        clock_filter = "delivered_at >= %s" if delivered_only else "(delivered_at >= %s OR (status <> 'done' AND created_at >= %s))"
        clock_params = [cutoff_text] if delivered_only else [cutoff_text, cutoff_text]
        heads = connection.execute(
            "SELECT job_id, created_at, updated_at, delivered_at, "
            "CASE WHEN delivered_at IS NOT NULL AND delivered_at <> '' THEN 'done' ELSE status END AS status "
            "FROM (SELECT job_id, created_at, updated_at, status, "
            "(SELECT MAX(a.completed_at) FROM notification_delivery_attempts a "
            "WHERE a.job_id = notification_jobs.job_id AND a.status = 'delivered') AS delivered_at "
            "FROM notification_jobs WHERE " + " AND ".join(clauses) + ") history "
            "WHERE " + clock_filter + " "
            "ORDER BY COALESCE(NULLIF(delivered_at, ''), created_at) DESC LIMIT %s",
            (*params, *clock_params, NOTIFICATION_HISTORY_LOOKBACK_LIMIT),
        ).fetchall()
        # A subject can have many multi-megabyte proof packets. Keep only the
        # identity/receipt inventory resident, and decode one body at a time.
        # Callers must consume this iterator while their connection is open.
        for head in heads:
            body = connection.execute("SELECT text,payload_json FROM notification_jobs WHERE job_id=%s",
                                      (head["job_id"],)).fetchone()
            if body:
                yield {**body, **head}

    def recheck_delivery_cadence(self, job):
        """Last receipt check while the workflow holds the subject send lock."""
        with self.connect() as connection:
            if typedb_context_observation_contract(job.context or {}):
                baseline = self.relation_delivery_snapshot_with_connection(connection, job)
                job.context.pop("ruleNotificationReceiptBaseline", None)
                comparison = rule_delivery_comparison(job.context, baseline, stage="dispatch-receipt-lock")
                job.context.update(comparison)
                packet = comparison["relationChangeEvidence"]
                if not packet["eligible"]:
                    return {"allowed": False, "suppressionReason": packet.get("nonDeliveryReasonCode") or "unchanged_rulebox_relation", "reason": packet["reason"]}
                from digital_twin.modules.notifications.domain.rule_notice_delivery_value import has_receipt_correction
                if has_receipt_correction(packet):
                    return {"allowed": True, "tier": "correction", "minutes": 0,
                            "reason": "실제 전달한 판단의 약화·철회는 반복 알림 간격을 적용하지 않습니다."}
            rule = self.rule_for_connection(connection, job.message_type)
            if not rule.enabled or not rule.state_cooldown_enabled:
                return {"allowed": True, "reason": "repeat-policy-disabled"}
            tier = str((job.context or {}).get("deliveryCadenceTier") or "material")
            minutes = {"immediate": rule.immediate_cooldown_minutes,
                       "material": rule.material_cooldown_minutes,
                       "summary": rule.state_cooldown_minutes}.get(tier, rule.material_cooldown_minutes)
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=max(0, minutes) + 1)).isoformat().replace("+00:00", "Z")
            group = notification_subject_group_key(job)
            rows = self.delivery_history_with_connection(connection, job, cutoff,
                subject_group=group, fingerprint=notification_fingerprint(job, rule), delivered_only=True)
            last_sent = ""
            for row in rows:
                previous = self.job_from_row(row)
                if group and notification_subject_group_key(previous) != group:
                    continue
                if not group and notification_fingerprint(previous, rule) != notification_fingerprint(job, rule):
                    continue
                last_sent = str(row.get("delivered_at") or "")
                if last_sent:
                    break
        allowed = not last_sent or minutes <= 0 or age_minutes_since(last_sent) >= minutes
        return {"allowed": allowed, "tier": tier, "minutes": minutes, "lastDeliveredAt": last_sent,
                "reason": "발송 직전 성공 영수증 기준 최소 간격 " + str(minutes) + "분 " + ("충족" if allowed else "미충족")}

    def similar_history_with_connection(
        self,
        connection,
        job: NotificationJob,
        rule: NotificationRuleConfig,
        fingerprint: str,
    ):
        if not rule.similarity_enabled or not int(rule.similarity_window_minutes or 0) or not fingerprint:
            similarity_minutes = 0
        else:
            similarity_minutes = int(rule.similarity_window_minutes or 0)
        state_minutes = (
            max(
                int(rule.immediate_cooldown_minutes or 0),
                int(rule.material_cooldown_minutes or 0),
                int(rule.state_cooldown_minutes or 0),
            )
            + 60
            if rule.state_cooldown_enabled
            else 0
        )
        history_minutes = max(similarity_minutes, state_minutes)
        if not history_minutes or not fingerprint:
            return 0, {}, ""
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=history_minutes)
        cutoff_text = cutoff.isoformat().replace("+00:00", "Z")
        rows = self.delivery_history_with_connection(connection, job, cutoff_text, fingerprint=fingerprint)
        count = 0
        most_recent_context: Dict[str, object] = {}
        most_recent_at = ""
        state_group_key = notification_state_group_key(job)
        for row in rows:
            previous = self.job_from_row(row)
            if previous.job_id == job.job_id or previous.account_id != job.account_id:
                continue
            previous_context = previous.context or {}
            previous_fingerprint = str(
                previous_context.get("deliveryFingerprint")
                or previous_context.get("honeyFingerprint")
                or notification_fingerprint(previous, rule)
            )
            previous_state_group_key = str(
                previous_context.get("deliveryStateGroupKey")
                or previous_context.get("honeyStateGroupKey")
                or notification_state_group_key(previous)
            )
            if previous_fingerprint != fingerprint and (not state_group_key or previous_state_group_key != state_group_key):
                continue
            status = str(row["status"] or "").strip()
            if status == "done" and not row.get("delivered_at"):
                continue
            if status != "done" and not notification_history_is_recent_in_flight(row):
                continue
            count += 1
            if not most_recent_context:
                most_recent_context = dict(previous_context)
            if status == "done" and not most_recent_at:
                most_recent_at = str(row["delivered_at"])
        return count, most_recent_context, most_recent_at

    def relation_predecessor_with_connection(
        self,
        connection,
        job: NotificationJob,
        rule: NotificationRuleConfig,
    ) -> Dict[str, object]:
        """Find the prior same-subject graph context for an explainable diff.

        The normal cooldown lookup intentionally treats a changed semantic
        graph fingerprint as a new state. This companion read keeps the most
        recent comparable context solely to explain *why* that new state is
        allowed through; it never changes TypeDB judgement or delivery gates.
        """

        metadata = ontology_relation_delivery_metadata(job.context or {})
        if not metadata.get("fingerprint"):
            return {}
        history_minutes = max(
            60,
            int(rule.similarity_window_minutes or 0),
            max(
                int(rule.immediate_cooldown_minutes or 0),
                int(rule.material_cooldown_minutes or 0),
                int(rule.state_cooldown_minutes or 0),
            ) + 60 if rule.state_cooldown_enabled else 0,
        )
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=history_minutes)
        cutoff_text = cutoff.isoformat().replace("+00:00", "Z")
        current_group = notification_subject_group_key(job)
        if not current_group:
            return {}
        rows = self.delivery_history_with_connection(
            connection, job, cutoff_text, subject_group=current_group, include_suppressed=True,
        )
        selected_context: Dict[str, object] = {}
        selected_at = ""
        selected_status = ""
        selected_fingerprint = ""
        cooldown_boundary_at = ""
        cooldown_boundary_status = ""
        baseline_observed_at = ""
        current_fingerprint = str(metadata.get("fingerprint") or "").strip()
        for row in rows:
            previous = self.job_from_row(row)
            if previous.job_id == job.job_id:
                continue
            if notification_subject_group_key(previous) != current_group:
                continue
            status = str(row["status"] or "").strip()
            if status == "done" and not row.get("delivered_at"):
                continue
            context = dict(previous.context or {})
            if status == "suppressed":
                if not suppressed_relation_context_is_comparable(context):
                    continue
            elif status != "done" and not notification_history_is_recent_in_flight(row):
                continue
            created_at = str(row["created_at"] or previous.created_at or "")
            previous_fingerprint = str(
                context.get("ontologyRelationFingerprint")
                or (context.get("ontologyRelationDelivery") or {}).get("fingerprint")
                or ontology_relation_delivery_metadata(context).get("fingerprint")
                or ""
            ).strip()
            carried_baseline_fingerprint = str(context.get("_relationBaselineFingerprint") or "").strip()
            carried_baseline_at = str(context.get("_relationBaselineObservedAt") or "").strip()
            if (
                carried_baseline_at
                and carried_baseline_fingerprint == current_fingerprint
                and not baseline_observed_at
            ):
                baseline_observed_at = carried_baseline_at
            if (
                str(context.get("deliverySuppressionReason") or "") == "initial_graph_baseline"
                and previous_fingerprint == current_fingerprint
            ):
                baseline_observed_at = created_at
            if status == "done" and not cooldown_boundary_at:
                # Suppressed candidates remain useful for semantic diffs, but
                # only a successfully delivered job may start cooldown.
                cooldown_boundary_at = str(row["delivered_at"])
                cooldown_boundary_status = status
            if not selected_context:
                selected_context = context
                selected_at = created_at
                selected_status = status
                selected_fingerprint = previous_fingerprint
        if not selected_context:
            return {}
        selected_context["_relationPredecessorObservedAt"] = selected_at
        selected_context["_relationPredecessorStatus"] = selected_status
        if cooldown_boundary_at:
            selected_context["_relationPredecessorSentAt"] = cooldown_boundary_at
            selected_context["_relationPredecessorSentStatus"] = cooldown_boundary_status
        if baseline_observed_at and selected_fingerprint == current_fingerprint:
            selected_context["_relationBaselineObservedAt"] = baseline_observed_at
            selected_context["_relationBaselineFingerprint"] = current_fingerprint
        return selected_context

    def rule_policy_receipt_baseline(self, account_id, symbol, world_id):
        """Read the same scoped successful receipt used at admission and send."""
        with self.connect() as connection:
            return self.rule_receipt_with_connection(connection, account_id, symbol, world_id)

    def entry_wait_receipt_baseline(self, account_id, symbol, world_id):
        """Only scoped investment receipts can advance a waiting condition."""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT job_id, completed_at, JSON_EXTRACT(metadata_json, '$.relationChangeSnapshot') AS snapshot "
                "FROM notification_delivery_attempts WHERE receipt_message_type=%s AND receipt_account_id=%s "
                "AND receipt_subject_symbol=%s AND status='delivered' "
                "AND JSON_UNQUOTE(JSON_EXTRACT(metadata_json, '$.relationChangeSnapshot.worldId'))=%s "
                "ORDER BY completed_at DESC, attempt_id DESC LIMIT 1",
                (INVESTMENT_INSIGHT, account_id, symbol, world_id),
            ).fetchone()
        baseline = _json_loads(row.get("snapshot"), {}) if row else {}
        if baseline and all(baseline.get(k) == v for k, v in
                            (("accountId", account_id), ("symbol", symbol), ("worldId", world_id))):
            return {**baseline, "deliveredAt": str(row["completed_at"]), "receiptJobId": str(row["job_id"])}
        return {}

    def rule_receipt_with_connection(self, connection, account_id, symbol, world_id, exclude_job_id=""):
        if not all((account_id, symbol, world_id)):
            return {}
        row = connection.execute(
            "SELECT job_id, completed_at, JSON_EXTRACT(metadata_json, '$.relationChangeSnapshot') AS snapshot "
            "FROM notification_delivery_attempts WHERE status='delivered' AND job_id != %s "
            "AND JSON_UNQUOTE(JSON_EXTRACT(metadata_json, '$.accountId'))=%s "
            "AND JSON_UNQUOTE(JSON_EXTRACT(metadata_json, '$.relationChangeSnapshot.symbol'))=%s "
            "AND JSON_UNQUOTE(JSON_EXTRACT(metadata_json, '$.relationChangeSnapshot.worldId'))=%s "
            "ORDER BY completed_at DESC, attempt_id DESC LIMIT 1",
            (exclude_job_id, account_id, symbol, world_id)).fetchone()
        baseline = _json_loads(row.get('snapshot'), {}) if row else {}
        if baseline and all(baseline.get(k) == v for k, v in
                            (('accountId', account_id), ('symbol', symbol), ('worldId', world_id))):
            return {**baseline, 'deliveredAt': str(row['completed_at']), 'receiptJobId': str(row['job_id'])}
        return {}

    def relation_delivery_snapshot_with_connection(self, connection, job):
        """Successful receipt scoped to account and subject, surviving job retention."""
        if typedb_context_observation_contract(job.context or {}):
            current = relation_change_snapshot(job.context)
            return self.rule_receipt_with_connection(connection, job.account_id,
                current.get("symbol"), current.get("worldId"), job.job_id)
        row = connection.execute(
            "SELECT job_id, completed_at, JSON_EXTRACT(metadata_json, '$.relationChangeSnapshot') AS snapshot, "
            "JSON_UNQUOTE(JSON_EXTRACT(metadata_json, '$.notificationConversation.worldId')) AS world_id "
            "FROM notification_delivery_attempts WHERE status='delivered' AND job_id != %s "
            "AND JSON_UNQUOTE(JSON_EXTRACT(metadata_json, '$.accountId')) = %s "
            "AND JSON_UNQUOTE(JSON_EXTRACT(metadata_json, '$.relationChangeSubjectKey')) = %s "
            "AND JSON_CONTAINS_PATH(metadata_json, 'one', '$.relationChangeSnapshot') "
            "ORDER BY completed_at DESC, attempt_id DESC LIMIT 1",
            (job.job_id, job.account_id, notification_subject_group_key(job)),
        ).fetchone()
        baseline = _json_loads(row.get("snapshot"), {}) if row else {}
        if baseline:
            baseline["deliveredAt"] = str(row["completed_at"])
            baseline["receiptJobId"] = str(row["job_id"])
            baseline["accountId"] = job.account_id
            if not baseline.get("worldId") and row.get("world_id"):
                baseline["worldId"] = str(row["world_id"])
        return baseline

    def evaluate_job_with_connection(self, connection, job: NotificationJob):
        policy = getattr(self, "admission_policy", None) or NotificationAdmissionPolicy()
        rule = self.rule_for_connection(connection, job.message_type)
        decision = policy.prepare(job, rule)
        if typedb_context_observation_contract(job.context or {}):
            job.context["_relationDeliveredSnapshot"] = self.relation_delivery_snapshot_with_connection(connection, job)
        recent_count, previous_context, last_sent_at = self.similar_history_with_connection(
            connection,
            job,
            rule,
            decision.fingerprint,
        )
        relation_previous_context = self.relation_predecessor_with_connection(connection, job, rule)
        return policy.evaluate(
            job,
            rule,
            decision,
            recent_count=recent_count,
            previous_context=previous_context,
            last_sent_at=last_sent_at,
            relation_previous_context=relation_previous_context,
        )

    def enqueue_with_connection(
        self,
        connection,
        job: NotificationJob,
        *,
        persist_suppressed: bool = True,
    ) -> bool:
        from digital_twin.modules.notifications.public import NotificationIngressService

        from digital_twin.modules.ai_orchestration.contracts import legacy_route_retired, RETIRED_REASON
        from digital_twin.modules.notifications.domain.typedb_publication import independent_typedb_publication
        if job.message_type == "investmentInsight" and legacy_route_retired(self.runtime_settings) and not independent_typedb_publication(job.context, account_id=job.account_id):
            job.status, job.last_error = "suppressed", RETIRED_REASON
            job.context["deliverySuppressionReason"] = "legacy-investment-route-retired"
            if persist_suppressed and not connection.execute("SELECT job_id FROM notification_jobs WHERE job_id=%s", (job.job_id,)).fetchone():
                self.upsert_job_with_connection(connection, job)
                self.record_lifecycle_with_connection(connection, job, "suppressed", "suppressed", RETIRED_REASON)
            return False
        NotificationIngressService.prepare_job(job)
        if not job.text.strip():
            job.last_error = "empty notification content"
            job.context["deliverySuppressionReason"] = "empty_body"
            return False
        existing = connection.execute("SELECT job_id FROM notification_jobs WHERE job_id = %s", (job.job_id,)).fetchone()
        if existing:
            job.last_error = "동일한 알림 작업이 이미 등록되어 중복 발송하지 않습니다."
            job.context["deliverySuppressionReason"] = "duplicate_notification_job"
            return False
        dedupe_value = str(job.dedupe_key or "").strip()[:191]
        if dedupe_value:
            existing = connection.execute(
                "SELECT job_id FROM notification_jobs WHERE dedupe_key = %s",
                (dedupe_value,),
            ).fetchone()
            if existing:
                job.last_error = "동일한 발송 기준의 알림이 이미 등록되어 중복 발송하지 않습니다."
                job.context["deliverySuppressionReason"] = "duplicate_notification_key"
                return False

        if self.apply_sent_article_filter_with_connection(connection, job):
            self.record_lifecycle_with_connection(connection, job, "received", "accepted")
            self.record_lifecycle_with_connection(
                connection,
                job,
                "eligibility_checked",
                "suppressed",
                job.last_error,
                {"suppressionReason": str((job.context or {}).get("deliverySuppressionReason") or "")},
            )
            return False

        decision = self.evaluate_job_with_connection(connection, job)
        policy = getattr(self, "admission_policy", None) or NotificationAdmissionPolicy()
        outcome = policy.apply_result(job, decision, self.runtime_settings)
        if not outcome.accepted and not persist_suppressed:
            return False
        if job.status == "suppressed":
            job.updated_at = utc_now()
            self.register_rule_recheck(connection, job)
        try:
            self.upsert_job_with_connection(connection, job)
        except Exception as error:
            if _is_duplicate_key_error(error):
                job.last_error = "동일한 알림이 먼저 등록되어 중복 발송하지 않습니다."
                job.context["deliverySuppressionReason"] = "duplicate_notification_key"
                return False
            raise
        self.record_lifecycle_with_connection(connection, job, "received", "accepted")
        self.record_lifecycle_with_connection(
            connection,
            job,
            "eligibility_checked",
            "accepted" if outcome.accepted else "suppressed",
            outcome.reason,
            {"suppressionReason": str((job.context or {}).get("deliverySuppressionReason") or "")},
        )
        if outcome.accepted:
            self.register_investment_conversation(connection, job)
            if job.context.get("notificationConversation"):
                self.upsert_job_with_connection(connection, job)
            self.register_research_thread(connection, job)
        return bool(outcome.accepted)

    def enqueue_research_followup_with_connection(self, connection, event):
        from .research_followup_batch import enqueue_followup_batch
        return enqueue_followup_batch(self, connection, event)

    def enqueue(self, job: NotificationJob) -> bool:
        with self.transaction() as connection:
            accepted = self.enqueue_with_connection(connection, job)
        if accepted:
            self.delivery_wakeup().notify()
        return accepted

    def delivery_wakeup(self):
        from .notification.wakeup import NotificationWakeSignal
        return NotificationWakeSignal(self.runtime_settings)

    def enqueue_request(self, request) -> bool:
        from digital_twin.modules.notifications.public import NotificationIngressService

        return self.enqueue(NotificationIngressService.job_from_request(request))

    def pending(self, limit: int = 10) -> List[NotificationJob]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT text, payload_json FROM notification_jobs
                WHERE status IN ('pending', 'failed')
                ORDER BY created_at, job_id
                LIMIT %s
                """,
                (int(limit or 10),),
            ).fetchall()
        return [self.job_from_row(row) for row in rows]

    def claim_pending(
        self,
        limit: int = 10,
        stale_after_minutes: int = 2,
        include_message_types: Tuple[str, ...] = (),
        exclude_message_types: Tuple[str, ...] = (),
    ) -> List[NotificationJob]:
        stamp = utc_now()
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=max(1, int(stale_after_minutes or 2)))).isoformat().replace("+00:00", "Z")
        requested = max(1, int(limit or 10))
        included = tuple(dict.fromkeys(str(item).strip() for item in include_message_types or () if str(item).strip()))
        excluded = tuple(dict.fromkeys(str(item).strip() for item in exclude_message_types or () if str(item).strip()))
        lane_clauses: List[str] = []
        lane_params: List[object] = []
        if included:
            lane_clauses.append("message_type IN (" + ",".join(["%s"] * len(included)) + ")")
            lane_params.extend(included)
        if excluded:
            lane_clauses.append("message_type NOT IN (" + ",".join(["%s"] * len(excluded)) + ")")
            lane_params.extend(excluded)
        lane_sql = (" AND " + " AND ".join(lane_clauses)) if lane_clauses else ""
        claimed: List[NotificationJob] = []
        with self.transaction() as connection:
            self.reconcile_terminal_failures_with_connection(connection, stamp, limit=50)
            query_specs = [
                (
                    """
                    SELECT job_id, COALESCE(NULLIF(retry_at, ''), created_at) AS ready_at,
                           OCTET_LENGTH(payload_json) + OCTET_LENGTH(text) AS payload_bytes FROM notification_jobs
                    WHERE status = 'pending'
                      AND (retry_at = '' OR retry_at <= %s)
                    """ + lane_sql + """
                    ORDER BY ready_at, job_id
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                    """,
                    (stamp, *lane_params),
                ),
                (
                    """
                    SELECT job_id, COALESCE(NULLIF(retry_at, ''), created_at) AS ready_at,
                           OCTET_LENGTH(payload_json) + OCTET_LENGTH(text) AS payload_bytes FROM notification_jobs
                    WHERE status = 'processing'
                      AND COALESCE(NULLIF(processing_started_at, ''), NULLIF(updated_at, ''), created_at) <= %s
                    """ + lane_sql + """
                    ORDER BY ready_at, job_id
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                    """,
                    (cutoff, *lane_params),
                ),
                (
                    """
                    SELECT job_id, COALESCE(NULLIF(retry_at, ''), created_at) AS ready_at,
                           OCTET_LENGTH(payload_json) + OCTET_LENGTH(text) AS payload_bytes FROM notification_jobs
                    WHERE status = 'failed' AND attempts < %s
                      AND (retry_at = '' OR retry_at <= %s)
                    """ + lane_sql + """
                    ORDER BY ready_at, job_id
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                    """,
                    (MAX_NOTIFICATION_DELIVERY_ATTEMPTS, stamp, *lane_params),
                ),
            ]
            # Lock bounded heads from each eligible lane, then merge by readiness.
            # A continuous stream of new jobs cannot starve due transport retries.
            candidates = []
            for sql, params in query_specs:
                candidates.extend(connection.execute(sql, tuple(params) + (requested,)).fetchall())
            candidates.sort(key=lambda row: (str(row.get("ready_at") or ""), str(row.get("job_id") or "")))
            claimed_bytes = 0
            for row in candidates[:requested]:
                size = int(row.get("payload_bytes") or 0)
                # Bound simultaneous frozen packets, not evidence per message.
                # One oversized head still progresses intact on its own turn.
                if claimed and claimed_bytes + size > NOTIFICATION_CLAIM_PAYLOAD_BYTES:
                    break
                # The locked lane heads contain IDs only. Large frozen graph
                # packets are loaded for selected jobs, never all three lanes.
                row = connection.execute("SELECT text,payload_json FROM notification_jobs WHERE job_id=%s",
                                         (row["job_id"],)).fetchone()
                job = self.job_from_row(row)
                if not job.job_id:
                    continue
                job.status = "processing"
                job.attempts += 1
                job.updated_at = stamp
                job.last_error = ""
                payload = self.compact_job_payload(job)
                cursor = connection.execute(
                    """
                    UPDATE notification_jobs
                    SET status = %s, attempts = %s, updated_at = %s, last_error = %s,
                        processing_started_at = %s, retry_at = '', payload_json = %s
                    WHERE job_id = %s
                      AND (
                        status = 'pending'
                        OR (status = 'failed' AND attempts < %s)
                        OR (
                          status = 'processing'
                          AND COALESCE(NULLIF(processing_started_at, ''), NULLIF(updated_at, ''), created_at) <= %s
                        )
                      )
                    """,
                    (
                        job.status,
                        job.attempts,
                        job.updated_at,
                        job.last_error,
                        stamp,
                        json_dumps(payload),
                        job.job_id,
                        MAX_NOTIFICATION_DELIVERY_ATTEMPTS,
                        cutoff,
                    ),
                )
                if cursor.rowcount:
                    claimed_bytes += size
                    self.record_lifecycle_with_connection(
                        connection,
                        job,
                        "eligibility_checked",
                        "claimed",
                    )
                    claimed.append(job)
        return claimed

    def update(self, updated: NotificationJob) -> None:
        self.upsert_job(updated)

    def save_delivery_progress(self, job: NotificationJob) -> None:
        job.updated_at = utc_now()
        with self.transaction() as connection:
            self.upsert_job_with_connection(connection, job)
            # A long split message is active work, not an abandoned claim.
            connection.execute(
                "UPDATE notification_jobs SET processing_started_at = %s WHERE job_id = %s AND status = 'processing'",
                (job.updated_at, job.job_id),
            )

    def mark_processing(self, job: NotificationJob) -> NotificationJob:
        job.status = "processing"
        job.attempts += 1
        job.updated_at = utc_now()
        with self.transaction() as connection:
            self.upsert_job_with_connection(connection, job)
            connection.execute(
                "UPDATE notification_jobs SET processing_started_at = %s WHERE job_id = %s",
                (job.updated_at, job.job_id),
            )
            self.record_lifecycle_with_connection(connection, job, "eligibility_checked", "claimed")
        return job

    def mark_done(self, job: NotificationJob) -> None:
        job.status = "done"
        job.last_error = ""
        job.updated_at = utc_now()
        with self.transaction() as connection:
            self.upsert_job_with_connection(connection, job)
            self.record_article_delivery_with_connection(connection, job)
            self.record_lifecycle_with_connection(connection, job, "delivered", "done")

    def mark_failed(self, job: NotificationJob, error: str) -> None:
        job.status = "failed"
        job.last_error = error
        job.updated_at = utc_now()
        retry_at = notification_failure_retry_at(error, job.attempts,
            retry_after_seconds=int((job.context or {}).get("deliveryRetryAfterSeconds") or 0))
        with self.transaction() as connection:
            self.upsert_job_with_connection(connection, job)
            connection.execute(
                "UPDATE notification_jobs SET retry_at = %s, processing_started_at = '' WHERE job_id = %s",
                (retry_at, job.job_id),
            )
            self.record_lifecycle_with_connection(
                connection,
                job,
                "failed",
                "retryable" if job.attempts < MAX_NOTIFICATION_DELIVERY_ATTEMPTS else "terminal",
                error,
                {"retryAt": retry_at},
            )

    def reconcile_terminal_failures_with_connection(
        self,
        connection,
        stamp: str,
        *,
        limit: int = 50,
    ) -> Dict[str, int]:
        rows = connection.execute(
            """
            SELECT job_id FROM notification_jobs
            WHERE status = 'failed' AND attempts >= %s
            ORDER BY updated_at, job_id
            LIMIT %s FOR UPDATE SKIP LOCKED
            """,
            (MAX_NOTIFICATION_DELIVERY_ATTEMPTS, max(1, min(200, int(limit or 50)))),
        ).fetchall()
        summary = {"retried": 0, "superseded": 0, "retained": 0}
        now = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        for row in rows or []:
            row = connection.execute("SELECT text,payload_json FROM notification_jobs WHERE job_id=%s",
                                     (row["job_id"],)).fetchone()
            job = self.job_from_row(row)
            decision = terminal_delivery_recovery_decision(job.to_dict(), now=now)
            action = str(decision.get("action") or "retain-failed")
            if action == "retry":
                context = dict(job.context or {})
                recovery = dict(context.get("deliveryRecovery") or {})
                recovery.update({
                    "version": decision.get("version"),
                    "count": int(decision.get("recoveryCount") or 0) + 1,
                    "reasonCode": decision.get("reasonCode"),
                    "recoveredAt": stamp,
                })
                context["deliveryRecovery"] = recovery
                job.context = context
                job.status = "pending"
                job.attempts = 0
                job.last_error = ""
                job.updated_at = stamp
                self.upsert_job_with_connection(connection, job)
                connection.execute(
                    "UPDATE notification_jobs SET retry_at = %s, processing_started_at = '' WHERE job_id = %s",
                    (str(decision.get("retryAt") or stamp), job.job_id),
                )
                self.record_lifecycle_with_connection(
                    connection, job, "recovered", "pending", metadata=decision
                )
                summary["retried"] += 1
            elif action == "supersede":
                job.status = "superseded"
                job.last_error = "복구 시점에 알림의 유효시간이 지나 재발송하지 않았습니다."
                job.updated_at = stamp
                self.upsert_job_with_connection(connection, job)
                connection.execute(
                    "UPDATE notification_jobs SET retry_at = '', processing_started_at = '' WHERE job_id = %s",
                    (job.job_id,),
                )
                self.record_lifecycle_with_connection(
                    connection, job, "superseded", "expired", job.last_error, decision
                )
                summary["superseded"] += 1
            else:
                summary["retained"] += 1
        return summary

    def reconcile_terminal_failures(self, limit: int = 50) -> Dict[str, int]:
        stamp = utc_now()
        with self.transaction() as connection:
            return self.reconcile_terminal_failures_with_connection(
                connection,
                stamp,
                limit=limit,
            )

    def mark_suppressed(self, job: NotificationJob, reason: str) -> None:
        job.status = "suppressed"
        job.last_error = str(reason or "알림 정책으로 발송하지 않았습니다.")
        job.updated_at = utc_now()
        with self.transaction() as connection:
            self.register_rule_recheck(connection, job)
            self.upsert_job_with_connection(connection, job)
            self.record_lifecycle_with_connection(connection, job, "suppressed", "suppressed", job.last_error)

    def summary(self) -> Dict[str, object]:
        try:
            active_window_minutes = max(5, min(24 * 60, int(float(
                self.runtime_settings.get("operationalActiveFailureWindowMinutes") or 60
            ))))
        except (TypeError, ValueError):
            active_window_minutes = 60
        active_cutoff = (
            datetime.now(timezone.utc) - timedelta(minutes=active_window_minutes)
        ).isoformat().replace("+00:00", "Z")
        with self.connect() as connection:
            rows = connection.execute("SELECT status, COUNT(*) AS count FROM notification_jobs GROUP BY status").fetchall()
            active_failure_row = connection.execute(
                "SELECT COUNT(*) AS count, MIN(updated_at) AS oldest_at "
                "FROM notification_jobs WHERE status = 'failed' AND updated_at >= %s",
                (active_cutoff,),
            ).fetchone()
            suppression_rows = connection.execute(
                "SELECT CASE "
                "WHEN last_error LIKE '%%행동 범위가 같아%%' OR last_error LIKE '%%평소 상태가 그대로%%' "
                "OR last_error LIKE '%%새 변화 없이%%' THEN 'unchanged_decision' "
                "WHEN last_error LIKE '%%기준선으로 저장%%' THEN 'baseline' "
                "WHEN last_error LIKE '%%같은 내용이%%' OR last_error LIKE '%%이미 발송한 기사%%' "
                "OR last_error LIKE '%%중복%%' THEN 'duplicate_or_cooldown' "
                "WHEN last_error LIKE '%%자료가 부족%%' OR last_error LIKE '%%근거가 없어%%' "
                "OR last_error LIKE '%%검증이 차단%%' THEN 'data_guard' "
                "ELSE 'other_policy' END AS category, COUNT(*) AS count "
                "FROM notification_jobs WHERE status = 'suppressed' GROUP BY category"
            ).fetchall()
        result = {row["status"]: int(row["count"] or 0) for row in rows}
        suppression_categories = {
            str(row.get("category") or "other_policy"): int(row.get("count") or 0)
            for row in suppression_rows or []
        }
        try:
            price_delivery = self.price_observation_metrics()
        except Exception as error:  # A metrics read failure is not a delivery failure.
            price_delivery = {"status": "unavailable", "errorType": type(error).__name__}
        result.update({
            "actionable_failed": int((active_failure_row or {}).get("count") or 0),
            "historical_failed": int(result.get("failed") or 0),
            "active_failure_window_minutes": active_window_minutes,
            "oldest_actionable_failure_at": str(
                (active_failure_row or {}).get("oldest_at") or ""
            ),
            "intentional_suppressed": int(result.get("suppressed") or 0),
            "suppression_categories": suppression_categories,
            "price_observation_delivery": price_delivery,
        })
        return result
