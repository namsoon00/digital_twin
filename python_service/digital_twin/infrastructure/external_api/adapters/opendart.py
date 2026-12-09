import hashlib
import io
import re
import urllib.parse
import zipfile
from typing import Callable, Dict, Iterable, List

from digital_twin.modules.market_data.public import CollectionJob, CollectionPartition, DatasetDescriptor, ExternalSubject, FollowupCollectionRequest, SourceObservation, bounded_int
from digital_twin.modules.market_data.contracts import ExternalCallDeferred
from digital_twin.modules.news_intelligence.contracts import assess_disclosure_document
from digital_twin.modules.news_intelligence.domain.disclosure_taxonomy import classify_disclosure
from ...external_signal_utils import (
    dart_document_error_response,
    dart_document_permanently_unavailable,
    dart_document_text,
    symbol_assignments,
)
from .base import empty_signals, equity_partitions, legacy_provider, observation, position_for, require_payload, source_as_of
from ..opendart_xbrl import STATEMENT_PARTITION_VERSION, opendart_xbrl_error_response, parse_opendart_xbrl_archive


def is_korean_equity(subject: ExternalSubject) -> bool:
    symbol = str(subject.symbol or "").strip()
    return symbol.isdigit() and len(symbol) == 6


def dart_correction_target(title, text, receipt):
    if not re.match(r"^\[(?:기재|첨부)?정정\]", title):
        return ""
    matches = set(re.findall(r"(?:정정\s*대상\s*공시|원본\s*공시)\s*(?:접수\s*번호|문서\s*번호)\s*[:：]?\s*(\d{14})(?!\d)", text))
    return next(iter(matches)) if len(matches) == 1 and receipt not in matches else ""


def successful_empty_disclosure_result(signals: Dict[str, object], symbol: str) -> Dict[str, object]:
    normalized = str(symbol or "").upper().strip()
    return next((
        item
        for item in signals.get("statuses") or []
        if isinstance(item, dict)
        and str(item.get("source") or "") == "OpenDART"
        and bool(item.get("ok"))
        and bool(item.get("emptyResult"))
        and str(item.get("target") or "").upper().strip() == normalized
    ), {})


class OpenDartCorpCodeResolver:
    def __init__(self, lookup: Callable[[], Dict[str, str]] = None):
        self.lookup = lookup
        self.cached: Dict[str, str] = {}
        self.loaded = False

    def assignments(self) -> Dict[str, str]:
        if not self.loaded:
            self.loaded = True
            recovered = self.lookup() if callable(self.lookup) else {}
            self.cached.update({
                str(symbol or "").zfill(6): str(code or "").zfill(8)
                for symbol, code in dict(recovered or {}).items()
                if str(symbol or "").strip() and str(code or "").strip()
            })
        return dict(self.cached)

    def settings_for(self, job: CollectionJob, settings: Dict[str, object]) -> Dict[str, object]:
        configured = dict(settings or {})
        assignments = symbol_assignments(configured.get("externalDartCorpCodes") or "")
        symbol = str(job.subject.symbol or job.partition_key or "").upper().strip()
        code = str(
            job.watermark.get("corpCode")
            or assignments.get(symbol)
            or self.assignments().get(symbol)
            or ""
        ).strip()
        if code:
            assignments[symbol] = code.zfill(8)
            configured["externalDartCorpCodes"] = "\n".join(
                key + "=" + str(value)
                for key, value in sorted(assignments.items())
            )
        return configured

    def remember(self, symbol: str, row: Dict[str, object]) -> str:
        normalized = str(symbol or "").upper().strip()
        code = str((row or {}).get("corpCode") or "").strip()
        if normalized and code:
            self.cached[normalized] = code.zfill(8)
        return code.zfill(8) if code else ""


class OpenDartDisclosureAdapter:
    descriptor = DatasetDescriptor(
        dataset_id="opendart.disclosures",
        provider_id="opendart",
        capability="incremental-document",
        cadence_seconds=600,
        freshness_seconds=1800,
        priority=85,
        rate_limit_seconds=1,
        enabled_setting="externalDartEnabled",
        cadence_setting="externalDataDartDisclosuresCadenceSeconds",
        freshness_setting="externalDataDartDisclosuresFreshnessSeconds",
        max_partitions_setting="externalDataDartMaxSymbols",
        max_partitions=100,
        revision_mode="immutable",
        materiality_policy="source-revision",
    )

    def __init__(self, corp_code_lookup: Callable[[], Dict[str, str]] = None):
        self.corp_codes = OpenDartCorpCodeResolver(corp_code_lookup)

    def partitions(self, subjects: Iterable[ExternalSubject], settings: Dict[str, object]) -> List[CollectionPartition]:
        if not str(settings.get("opendartApiKey") or "").strip():
            return []
        return equity_partitions(self.descriptor, subjects, is_korean_equity)

    def fetch(self, job: CollectionJob, settings: Dict[str, object]):
        configured = self.corp_codes.settings_for(job, settings)
        provider = legacy_provider(
            configured,
            externalDartEnabled="1",
            externalDartMaxSymbols="1",
        )
        signals = empty_signals()
        provider.add_opendart(
            signals,
            [position_for(job.subject)],
            include_fundamentals=False,
            include_document=False,
        )
        group = signals.get("dartDisclosures") if isinstance(signals.get("dartDisclosures"), dict) else {}
        row = group.get(job.subject.symbol) if isinstance(group.get(job.subject.symbol), dict) else {}
        empty_result = successful_empty_disclosure_result(signals, job.subject.symbol)
        if not row and empty_result:
            corp_code = self.corp_codes.remember(job.subject.symbol, empty_result)
            return observation(
                self.descriptor,
                job.subject.symbol,
                {"dartDisclosures": {}},
                preferred_revision="no-disclosures",
                preferred_source_as_of=str(signals.get("fetchedAt") or ""),
                watermark={"emptyResult": True, "corpCode": corp_code},
                quality={
                    "dataUsable": True,
                    "provider": "opendart",
                    "emptyResult": True,
                },
                empty_result=True,
                retain_previous=True,
            )
        if not row:
            row = require_payload(signals, "dartDisclosures", job.subject.symbol)
        corp_code = self.corp_codes.remember(job.subject.symbol, row)
        for item in row.get("items") if isinstance(row.get("items"), list) else []:
            if isinstance(item, dict):
                item.update(classify_disclosure(item.get("reportName"), item.get("reportName"), "OpenDART"))
        receipt = str(row.get("receiptNo") or "")
        as_of = source_as_of(row, signals.get("fetchedAt"))
        return observation(
            self.descriptor,
            job.subject.symbol,
            {"dartDisclosures": {job.subject.symbol: row}},
            preferred_revision=receipt,
            preferred_source_as_of=as_of,
            watermark={"receiptNo": receipt, "corpCode": corp_code},
        )

    def followup_requests(
        self,
        observation: SourceObservation,
        settings: Dict[str, object],
    ) -> List[FollowupCollectionRequest]:
        symbol = str(observation.subject_key or "").upper().strip()
        group = observation.payload.get("dartDisclosures") if isinstance(observation.payload, dict) else {}
        row = group.get(symbol) if isinstance(group, dict) and isinstance(group.get(symbol), dict) else {}
        items = [item for item in row.get("items") or [] if isinstance(item, dict)]
        prioritized = [
            item for index, item in enumerate(items)
            if index == 0 or str(item.get("materialityState") or "") in {"notable", "material"}
        ]
        limit = bounded_int(settings.get("externalDartDocumentMaxPerSymbol"), 3, 1, 5)
        requests = []
        for item in prioritized[:limit]:
            receipt = str(item.get("receiptNo") or "").strip()
            if not receipt:
                continue
            requests.append(FollowupCollectionRequest(
                dataset_id="opendart.document",
                partition_key=symbol + ":" + receipt + ":body-v1",
                subject=ExternalSubject(
                    subject_key=symbol,
                    symbol=symbol,
                    name=str(item.get("corpName") or row.get("corpName") or symbol),
                    market="KR",
                    currency="KRW",
                    source="opendart-disclosure",
                ),
                watermark={"receiptNo": receipt, "metadata": dict(item)},
                priority=75 if item is prioritized[0] else 70,
            ))
        return requests


class OpenDartDocumentAdapter:
    descriptor = DatasetDescriptor(
        dataset_id="opendart.document",
        provider_id="opendart",
        capability="official-document-body",
        cadence_seconds=86400,
        freshness_seconds=90 * 86400,
        priority=75,
        rate_limit_seconds=1,
        enabled_setting="externalDartDocumentTextEnabled",
        max_partitions=1000,
        revision_mode="immutable",
        materiality_policy="document-hash",
        partition_strategy="followup",
        completion_mode="once",
    )

    def partitions(self, _subjects: Iterable[ExternalSubject], _settings: Dict[str, object]) -> List[CollectionPartition]:
        return []

    def fetch(self, job: CollectionJob, settings: Dict[str, object]):
        api_key = str(settings.get("opendartApiKey") or "").strip()
        receipt = str(job.watermark.get("receiptNo") or "").strip()
        if not api_key or not receipt:
            raise RuntimeError("OpenDART document job is missing API key or receipt number")
        provider = legacy_provider(settings, externalDartEnabled="1")
        url = "https://opendart.fss.or.kr/api/document.xml?" + urllib.parse.urlencode({
            "crtfc_key": api_key,
            "rcept_no": receipt,
        })
        raw = provider.guarded_call(
            "OpenDART",
            "document:" + job.subject.symbol + ":" + receipt,
            lambda: provider.fetch_bytes(url, {"Accept": "application/zip,application/xml"}),
        )
        metadata = dict(job.watermark.get("metadata") or {})
        if dart_document_permanently_unavailable(raw):
            return observation(
                self.descriptor,
                job.subject.symbol,
                {},
                preferred_revision=receipt + ":official-file-unavailable",
                preferred_source_as_of=str(metadata.get("receiptDate") or ""),
                watermark={
                    "receiptNo": receipt,
                    "terminalUnavailable": True,
                    "unavailableReason": "official-file-not-found",
                },
                quality={
                    "dataUsable": False,
                    "provider": "opendart",
                    "documentState": "document-unavailable",
                    "terminalUnavailable": True,
                },
                empty_result=True,
                retain_previous=True,
            )
        error = dart_document_error_response(raw)
        if error:
            if error["status"] == "800":
                raise ExternalCallDeferred(
                    "OpenDART 공시 본문 API 점검(800)으로 수집 대기 중입니다. 30분 후 재확인합니다.",
                    reason="service-maintenance",
                )
            raise RuntimeError("OpenDART document API error " + error["status"] + ": " + error["reason"])
        # A successful HTTP response may be the website's HTML error page.
        # Only the document archive can establish collection success; never
        # retain echoed vendor content in operational errors.
        if not zipfile.is_zipfile(io.BytesIO(bytes(raw or b""))):
            # The observed /error.html redirect is an unavailable endpoint,
            # not an official missing-file (014) response or a completed job.
            data = bytes(raw or b"")
            if len(data) <= 65536 and re.search(br"<html\b", data, re.IGNORECASE):
                page = dart_document_text(data, 20000)
                if re.search(r"요청하신\s*인터넷\s*주소\s*\(URL\)\s*을\s*찾을\s*수\s*없습니다", page, re.IGNORECASE):
                    raise ExternalCallDeferred(
                        "OpenDART 공시 본문 API가 원문 대신 주소 오류 페이지를 반환해 수집 대기 중입니다. 30분 후 재확인합니다.",
                        reason="source-unavailable",
                    )
            raise RuntimeError("OpenDART document API invalid response: expected-document-archive")
        text = dart_document_text(raw, bounded_int(settings.get("externalDartDocumentTextMaxChars"), 6000, 500, 20000))
        assessment = assess_disclosure_document(text, "body")
        if not assessment.document_verified:
            raise RuntimeError("OpenDART document API invalid response: unverified-document-body")
        metadata.update({
            "provider": "OpenDART",
            "receiptNo": receipt,
            "documentText": assessment.document_text,
            "documentTextPreview": assessment.document_text[:700],
            "documentTextQuality": "body" if assessment.document_verified else "insufficient",
            "documentState": assessment.state,
        })
        if target := dart_correction_target(str(metadata.get("reportName") or ""), assessment.document_text, receipt):
            metadata["correctsSourceDocumentId"] = target
        row = {
            "provider": "OpenDART",
            "corpName": str(metadata.get("corpName") or job.subject.name or job.subject.symbol),
            "reportName": str(metadata.get("reportName") or "OpenDART 공시"),
            "receiptNo": receipt,
            "receiptDate": str(metadata.get("receiptDate") or ""),
            "items": [metadata],
            "documentText": assessment.document_text,
            "documentTextPreview": assessment.document_text[:700],
            "documentTextQuality": "body" if assessment.document_verified else "insufficient",
            "documentState": assessment.state,
        }
        digest = hashlib.sha256(assessment.document_text.encode("utf-8")).hexdigest()
        return observation(
            self.descriptor,
            job.subject.symbol,
            {"dartDisclosures": {job.subject.symbol: row}},
            preferred_revision=receipt + ":" + digest,
            preferred_source_as_of=str(metadata.get("receiptDate") or ""),
            watermark={"receiptNo": receipt, "documentHash": digest},
            quality={
                "dataUsable": bool(assessment.document_verified),
                "provider": "opendart",
                "documentState": assessment.state,
            },
        )


class OpenDartXbrlFactsAdapter:
    descriptor = DatasetDescriptor(
        dataset_id="opendart.xbrl_facts",
        provider_id="opendart",
        capability="official-xbrl-financial-facts",
        cadence_seconds=365 * 86400,
        freshness_seconds=540 * 86400,
        priority=78,
        rate_limit_seconds=1,
        enabled_setting="externalDartCompanyFundamentalsEnabled",
        max_partitions=1000,
        revision_mode="immutable",
        materiality_policy="document-hash",
        partition_strategy="followup",
        completion_mode="once",
    )

    def partitions(self, _subjects: Iterable[ExternalSubject], _settings: Dict[str, object]) -> List[CollectionPartition]:
        return []

    def fetch(self, job: CollectionJob, settings: Dict[str, object]):
        api_key = str(settings.get("opendartApiKey") or "").strip()
        receipt = str(job.watermark.get("receiptNo") or "").strip()
        business_year = str(job.watermark.get("businessYear") or "").strip()
        if not api_key or not receipt:
            raise RuntimeError("OpenDART XBRL job is missing API key or receipt number")
        provider = legacy_provider(settings, externalDartEnabled="1")
        if job.watermark.get("reports"):
            from ..opendart_xbrl_collection import collect_xbrl_reports
            parsed = collect_xbrl_reports(provider, api_key, job.subject.symbol, job.watermark["reports"])
            usable = bool(parsed["candidateFactCount"] or parsed["statementFactCount"])
            return observation(self.descriptor, job.subject.symbol,
                {"dartXbrlFacts": {job.subject.symbol: parsed}} if usable else {},
                preferred_revision=receipt + ":" + STATEMENT_PARTITION_VERSION + ":" + parsed["archiveHash"],
                preferred_source_as_of=str(job.watermark.get("receiptDate") or ""),
                watermark={**job.watermark, "terminalUnavailable": not usable,
                           "candidateFactCount": parsed["candidateFactCount"]},
                quality={"dataUsable": usable, "provider": "opendart",
                         "documentState": "xbrl-parsed" if usable else "xbrl-unavailable",
                         "unavailableReports": parsed["unavailableReports"]},
                empty_result=not usable, retain_previous=not usable)
        url = "https://opendart.fss.or.kr/api/fnlttXbrl.xml?" + urllib.parse.urlencode({
            "crtfc_key": api_key,
            "rcept_no": receipt,
        })
        raw = provider.guarded_call(
            "OpenDART",
            "xbrl:" + job.subject.symbol + ":" + receipt,
            lambda: provider.fetch_bytes(url, {"Accept": "application/zip,application/xml"}),
        )
        error = opendart_xbrl_error_response(raw)
        if error:
            if error.get("status") in {"013", "014"}:
                return observation(
                    self.descriptor,
                    job.subject.symbol,
                    {},
                    preferred_revision=receipt + ":official-xbrl-unavailable",
                    preferred_source_as_of=str(job.watermark.get("receiptDate") or ""),
                    watermark={
                        "receiptNo": receipt,
                        "terminalUnavailable": True,
                        "unavailableReason": "official-xbrl-not-found",
                    },
                    quality={
                        "dataUsable": False,
                        "provider": "opendart",
                        "documentState": "xbrl-unavailable",
                        "terminalUnavailable": True,
                    },
                    empty_result=True,
                    retain_previous=True,
                )
            raise RuntimeError("OpenDART XBRL " + str(error.get("status") or "error") + " " + str(error.get("message") or ""))
        parsed = parse_opendart_xbrl_archive(
            raw,
            receipt_no=receipt,
            symbol=job.subject.symbol,
            business_year=business_year,
        )
        archive_hash = str(parsed.get("archiveHash") or "")
        source_as_of_value = str(job.watermark.get("receiptDate") or "")
        return observation(
            self.descriptor,
            job.subject.symbol,
            {"dartXbrlFacts": {job.subject.symbol: parsed}},
            preferred_revision=receipt + ":" + archive_hash,
            preferred_source_as_of=source_as_of_value,
            watermark={
                "receiptNo": receipt,
                "businessYear": business_year,
                "archiveHash": archive_hash,
                "candidateFactCount": int(parsed.get("candidateFactCount") or 0),
            },
            quality={
                "dataUsable": bool(parsed.get("candidateFacts")),
                "provider": "opendart",
                "documentState": "xbrl-parsed" if parsed.get("candidateFacts") else "xbrl-no-dcf-candidates",
            },
        )


class OpenDartCompanyFactsAdapter:
    descriptor = DatasetDescriptor(
        dataset_id="opendart.company_facts",
        provider_id="opendart",
        capability="polling-snapshot",
        cadence_seconds=86400,
        freshness_seconds=172800,
        priority=40,
        rate_limit_seconds=1,
        enabled_setting="externalDartCompanyFundamentalsEnabled",
        cadence_setting="externalDataDartFactsCadenceSeconds",
        freshness_setting="externalDataDartFactsFreshnessSeconds",
        max_partitions_setting="externalDataDartMaxSymbols",
        max_partitions=100,
        revision_mode="changes",
        materiality_policy="source-revision",
    )

    def __init__(self, corp_code_lookup: Callable[[], Dict[str, str]] = None):
        self.corp_codes = OpenDartCorpCodeResolver(corp_code_lookup)

    def partitions(self, subjects: Iterable[ExternalSubject], settings: Dict[str, object]) -> List[CollectionPartition]:
        if not str(settings.get("opendartApiKey") or "").strip():
            return []
        return equity_partitions(self.descriptor, subjects, is_korean_equity)

    def fetch(self, job: CollectionJob, settings: Dict[str, object]):
        configured = self.corp_codes.settings_for(job, settings)
        provider = legacy_provider(
            configured,
            externalDartEnabled="1",
            externalDartCompanyFundamentalsEnabled="1",
            externalDartMaxSymbols="1",
        )
        signals = empty_signals()
        provider.add_opendart(
            signals,
            [position_for(job.subject)],
            include_fundamentals=True,
            include_document=False,
        )
        group = signals.get("dartDisclosures") if isinstance(signals.get("dartDisclosures"), dict) else {}
        row = group.get(job.subject.symbol) if isinstance(group.get(job.subject.symbol), dict) else {}
        empty_result = successful_empty_disclosure_result(signals, job.subject.symbol)
        if not row and empty_result:
            corp_code = self.corp_codes.remember(job.subject.symbol, empty_result)
            return observation(
                self.descriptor,
                job.subject.symbol,
                {"dartDisclosures": {}},
                preferred_revision="no-company-facts",
                preferred_source_as_of=str(signals.get("fetchedAt") or ""),
                watermark={"emptyResult": True, "corpCode": corp_code},
                quality={
                    "dataUsable": True,
                    "provider": "opendart",
                    "emptyResult": True,
                    "reason": "no-disclosures-in-lookback",
                },
                empty_result=True,
                retain_previous=True,
            )
        if not row:
            row = require_payload(signals, "dartDisclosures", job.subject.symbol)
        corp_code = self.corp_codes.remember(job.subject.symbol, row)
        basis = row.get("financialStatementBasis") if isinstance(row.get("financialStatementBasis"), dict) else {}
        bases = row.get("financialStatementBases") if isinstance(row.get("financialStatementBases"), list) else [basis]
        basis_revision = "|".join(sorted(
            str(item.get("businessYear") or "") + ":" + str(item.get("reportCode") or "")
            for item in bases if isinstance(item, dict)
        ))
        statement_receipts = "|".join(sorted({
            str(item.get("rcept_no") or "")
            for item in row.get("financialStatements") or [] if isinstance(item, dict) and item.get("rcept_no")
        }))
        revision_material = ":".join([
            str(basis.get("businessYear") or ""),
            str(basis.get("reportCode") or ""),
            str(row.get("receiptNo") or ""),
            basis_revision,
            statement_receipts,
        ]).strip(":")
        revision = revision_material + ":" + hashlib.sha256(revision_material.encode("utf-8")).hexdigest()[:16]
        as_of = source_as_of(row, signals.get("fetchedAt"))
        return observation(
            self.descriptor,
            job.subject.symbol,
            {"dartDisclosures": {job.subject.symbol: row}},
            preferred_revision=revision,
            preferred_source_as_of=as_of,
            watermark={"financialStatementRevision": revision, "corpCode": corp_code},
        )

    def followup_requests(
        self,
        source_observation: SourceObservation,
        _settings: Dict[str, object],
    ) -> List[FollowupCollectionRequest]:
        symbol = str(source_observation.subject_key or "").upper().strip()
        group = source_observation.payload.get("dartDisclosures") if isinstance(source_observation.payload, dict) else {}
        row = group.get(symbol) if isinstance(group, dict) and isinstance(group.get(symbol), dict) else {}
        receipts = {}
        for statement in row.get("financialStatements") or []:
            if not isinstance(statement, dict) or str(statement.get("reprt_code") or "") not in {"11011", "11012", "11013", "11014"}:
                continue
            receipt = str(statement.get("rcept_no") or "").strip()
            if not receipt:
                continue
            receipts[receipt] = {"receiptNo": receipt,
                                 "businessYear": str(statement.get("bsns_year") or "").strip(),
                                 "reportCode": str(statement.get("reprt_code") or "")}
        reports = [receipts[key] for key in sorted(receipts, reverse=True)[:2]]
        return [
            FollowupCollectionRequest(
                dataset_id="opendart.xbrl_facts",
                partition_key=symbol + ":" + receipt + ":" + STATEMENT_PARTITION_VERSION + ":" + hashlib.sha256(
                    "|".join(item["receiptNo"] for item in reports).encode()).hexdigest()[:12],
                subject=ExternalSubject(
                    subject_key=symbol,
                    symbol=symbol,
                    name=str(row.get("corpName") or source_observation.subject_key or symbol),
                    market="KR",
                    currency="KRW",
                    source="opendart-company-facts",
                ),
                watermark={
                    "receiptNo": receipt,
                    "receiptDate": receipt[:8],
                    "businessYear": reports[0]["businessYear"],
                    "reports": reports,
                    "corpCode": str(row.get("corpCode") or ""),
                },
                priority=78,
            )
            for receipt in sorted(receipts, reverse=True)[:1]
        ]
