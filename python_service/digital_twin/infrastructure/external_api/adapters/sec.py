import hashlib
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List

from digital_twin.modules.market_data.public import CollectionJob, CollectionPartition, DatasetDescriptor, ExternalSubject, FollowupCollectionRequest, SourceObservation, bounded_int
from digital_twin.modules.news_intelligence.domain.disclosure_quality import assess_disclosure_document
from ...external_signal_provider_sec import DEFAULT_SEC_COMPANY_CIKS, sec_document_text
from ...external_signal_utils import symbol_assignments
from ...sec_report_passages import REPORT_FORMS, REPORT_TEXT_VERSION, report_passages
from ...sec_statement_facts import sec_statement_facts
from digital_twin.modules.market_data.contracts import ExternalCallDeferred
from .base import empty_signals, equity_partitions, legacy_provider, observation, position_for, require_payload, source_as_of


STATEMENT_DOCUMENT_VERSION = REPORT_TEXT_VERSION + ":statement-v2"


def is_us_equity(subject: ExternalSubject) -> bool:
    symbol = str(subject.symbol or "").upper().strip()
    return bool(symbol and not symbol.isdigit() and (
        subject.market in {"US", "NASDAQ", "NYSE", "AMEX"} or subject.currency == "USD"
    ))


def sec_collectable_subjects(
    descriptor: DatasetDescriptor,
    subjects: Iterable[ExternalSubject],
    settings: Dict[str, object],
) -> List[CollectionPartition]:
    provider = legacy_provider(settings, externalSecEnabled="1")
    mapped = {
        provider.sec_symbol_key(symbol)
        for symbol, cik in {
            **DEFAULT_SEC_COMPANY_CIKS,
            **symbol_assignments(settings.get("externalSecCompanyCiks") or ""),
        }.items()
        if provider.normalize_cik(cik)
    }
    ticker_lookup_enabled = provider.sec_ticker_lookup_configured()
    return equity_partitions(
        descriptor,
        subjects,
        lambda subject: is_us_equity(subject)
        and (provider.sec_symbol_key(subject.symbol) in mapped or ticker_lookup_enabled),
    )


class SecSubmissionsAdapter:
    descriptor = DatasetDescriptor(
        dataset_id="sec.submissions",
        provider_id="sec-edgar",
        capability="incremental-document",
        cadence_seconds=900,
        freshness_seconds=3600,
        priority=80,
        rate_limit_seconds=1,
        enabled_setting="externalSecEnabled",
        cadence_setting="externalDataSecSubmissionsCadenceSeconds",
        freshness_setting="externalDataSecSubmissionsFreshnessSeconds",
        max_partitions_setting="externalDataSecMaxSymbols",
        max_partitions=100,
        revision_mode="immutable",
        materiality_policy="source-revision",
    )

    def partitions(self, subjects: Iterable[ExternalSubject], settings: Dict[str, object]) -> List[CollectionPartition]:
        return sec_collectable_subjects(self.descriptor, subjects, settings)

    def fetch(self, job: CollectionJob, settings: Dict[str, object]):
        provider = legacy_provider(
            settings,
            externalSecEnabled="1",
            externalSecMaxSymbols="1",
        )
        signals = empty_signals()
        provider.add_sec_edgar(
            signals,
            [position_for(job.subject)],
            include_facts=False,
            include_document=False,
        )
        row = require_payload(signals, "secFilings", job.subject.symbol)
        latest = row.get("latestFiling") if isinstance(row.get("latestFiling"), dict) else {}
        revision = str(latest.get("accessionNumber") or "")
        as_of = source_as_of(row, signals.get("fetchedAt"))
        return observation(
            self.descriptor,
            job.subject.symbol,
            {"secFilings": {job.subject.symbol: row}},
            preferred_revision=revision,
            preferred_source_as_of=as_of,
            watermark={"accessionNumber": revision},
        )

    def followup_requests(
        self,
        observation: SourceObservation,
        settings: Dict[str, object],
    ) -> List[FollowupCollectionRequest]:
        provider = legacy_provider(settings, externalSecEnabled="1")
        if not provider.sec_document_access_configured():
            return []
        symbol = str(observation.subject_key or "").upper().strip()
        group = observation.payload.get("secFilings") if isinstance(observation.payload, dict) else {}
        row = group.get(symbol) if isinstance(group, dict) and isinstance(group.get(symbol), dict) else {}
        latest = row.get("latestFiling") if isinstance(row.get("latestFiling"), dict) else {}
        reports = row.get("reportFilings") if isinstance(row.get("reportFilings"), list) else []
        candidates = [*reports, latest, *(row.get("recentFilings") if isinstance(row.get("recentFilings"), list) else [])]
        limit = bounded_int(settings.get("externalSecDocumentMaxPerSymbol"), 3, 1, 10)
        requests = []
        seen = set()
        for item in candidates:
            if not isinstance(item, dict):
                continue
            accession = str(item.get("accessionNumber") or "").strip()
            url = str(item.get("url") or "").strip()
            if not accession or not url or accession in seen:
                continue
            seen.add(accession)
            requests.append(FollowupCollectionRequest(
                dataset_id="sec.document",
                partition_key=symbol + ":" + accession + (":" + STATEMENT_DOCUMENT_VERSION if item.get("form") in REPORT_FORMS else ":body-v1"),
                subject=ExternalSubject(
                    subject_key=symbol,
                    symbol=symbol,
                    name=str(row.get("companyName") or symbol),
                    market="US",
                    currency="USD",
                    source="sec-submissions",
                ),
                watermark={
                    "accessionNumber": accession,
                    "cik": str(row.get("cik") or ""),
                    "companyName": str(row.get("companyName") or symbol),
                    "metadata": dict(item),
                    "documentTextVersion": STATEMENT_DOCUMENT_VERSION if item.get("form") in REPORT_FORMS else "body-v1",
                },
                priority=72 if not requests else 68,
            ))
            if len(requests) >= limit:
                break
        return requests


class SecDocumentAdapter:
    descriptor = DatasetDescriptor(
        dataset_id="sec.document",
        provider_id="sec-edgar",
        capability="official-document-body",
        cadence_seconds=86400,
        freshness_seconds=90 * 86400,
        priority=72,
        rate_limit_seconds=1,
        enabled_setting="externalSecDocumentTextEnabled",
        max_partitions=1000,
        revision_mode="immutable",
        materiality_policy="document-hash",
        partition_strategy="followup",
        completion_mode="once",
    )

    def partitions(self, _subjects: Iterable[ExternalSubject], _settings: Dict[str, object]) -> List[CollectionPartition]:
        return []

    def fetch(self, job: CollectionJob, settings: Dict[str, object]):
        provider = legacy_provider(settings, externalSecEnabled="1")
        metadata = dict(job.watermark.get("metadata") or {})
        accession = str(job.watermark.get("accessionNumber") or metadata.get("accessionNumber") or "").strip()
        url = str(metadata.get("url") or "").strip()
        if not provider.sec_document_access_configured():
            retry_at = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
            raise ExternalCallDeferred("SEC contact email is not configured", retry_at, "configuration-required")
        if not accession or not url:
            raise ValueError("SEC document identity is incomplete: accession number or URL missing")
        raw = provider.guarded_call(
            "SEC EDGAR",
            "filing-document:" + job.subject.symbol + ":" + accession,
            lambda: provider.fetch_text(url, provider.sec_document_headers()),
        )
        text = sec_document_text(
            raw,
            bounded_int(settings.get("externalSecDocumentTextMaxChars"), 6000, 500, 20000),
        )
        passages = report_passages(raw, provider.sec_document_text_max_chars()) if metadata.get("form") in REPORT_FORMS else []
        if passages:
            text = "\n\n".join(passage["quote"] for passage in passages)
        # SEC block/error pages are not filing evidence, even if they are long.
        rejected = any(marker in str(raw).lower() for marker in ("undeclared automated tool", "request rate threshold exceeded", "access denied"))
        assessment = assess_disclosure_document(text, "unavailable" if rejected else "body")
        statements = sec_statement_facts(raw, job.watermark.get("cik")) if (
            assessment.document_verified and metadata.get("form") in REPORT_FORMS) else []
        metadata.update({
            "accessionNumber": accession,
            "url": url,
            "documentText": assessment.document_text,
            "documentTextPreview": assessment.document_text[:700],
            "documentTextQuality": "body" if assessment.document_verified else "insufficient",
            "documentTextStatus": assessment.state,
            "documentTextVersion": STATEMENT_DOCUMENT_VERSION if metadata.get("form") in REPORT_FORMS else REPORT_TEXT_VERSION,
            "documentTextScope": "selected-passages" if passages else "prefix-only",
            "documentPassages": passages if assessment.document_verified else [],
            "documentHash": hashlib.sha256(str(raw).encode()).hexdigest(),
            "verifiedStatementMetrics": statements,
        })
        row = {
            "provider": "SEC EDGAR",
            "symbol": job.subject.symbol,
            "cik": str(job.watermark.get("cik") or ""),
            "companyName": str(job.watermark.get("companyName") or job.subject.name or job.subject.symbol),
            "latestFiling": metadata,
            "recentFilings": [metadata],
        }
        digest = hashlib.sha256(assessment.document_text.encode("utf-8")).hexdigest()
        return observation(
            self.descriptor,
            job.subject.symbol,
            {"secFilings": {job.subject.symbol: row}},
            preferred_revision=accession + ":" + metadata["documentHash"] if statements else accession + ":" + digest,
            preferred_source_as_of=str(metadata.get("filingDate") or metadata.get("reportDate") or ""),
            watermark={"accessionNumber": accession, "documentHash": digest},
            quality={
                "dataUsable": bool(assessment.document_verified),
                "provider": "sec-edgar",
                "documentState": assessment.state,
                "documentTextVersion": STATEMENT_DOCUMENT_VERSION if metadata.get("form") in REPORT_FORMS else REPORT_TEXT_VERSION,
            },
        )


class SecCompanyFactsAdapter:
    descriptor = DatasetDescriptor(
        dataset_id="sec.company_facts",
        provider_id="sec-edgar",
        capability="polling-snapshot",
        cadence_seconds=21600,
        freshness_seconds=86400,
        priority=45,
        rate_limit_seconds=1,
        enabled_setting="externalSecEnabled",
        cadence_setting="externalDataSecFactsCadenceSeconds",
        freshness_setting="externalDataSecFactsFreshnessSeconds",
        max_partitions_setting="externalDataSecMaxSymbols",
        max_partitions=100,
        revision_mode="changes",
        materiality_policy="source-revision",
    )

    def partitions(self, subjects: Iterable[ExternalSubject], settings: Dict[str, object]) -> List[CollectionPartition]:
        return sec_collectable_subjects(self.descriptor, subjects, settings)

    def fetch(self, job: CollectionJob, settings: Dict[str, object]):
        provider = legacy_provider(
            settings,
            externalSecEnabled="1",
            externalSecMaxSymbols="1",
        )
        signals = empty_signals()
        provider.add_sec_edgar(
            signals,
            [position_for(job.subject)],
            include_facts=True,
            include_document=False,
        )
        row = require_payload(signals, "secFilings", job.subject.symbol)
        facts = row.get("facts") if isinstance(row.get("facts"), dict) else {}
        as_of = source_as_of(facts, source_as_of(row, signals.get("fetchedAt")))
        return observation(
            self.descriptor,
            job.subject.symbol,
            {"secFilings": {job.subject.symbol: row}},
            preferred_source_as_of=as_of,
            watermark={"sourceAsOf": as_of},
        )
