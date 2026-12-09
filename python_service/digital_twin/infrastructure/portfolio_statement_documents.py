"""Bounded, exact retained SEC statement documents for portfolio capture."""
import json
import re

from digital_twin.infrastructure.external_api.mysql_stores import MySQLExternalDataStore
from digital_twin.infrastructure.external_api.adapters.sec import STATEMENT_DOCUMENT_VERSION
from digital_twin.infrastructure.mysql_operational_connection import MySQLOperationalConnection
from digital_twin.infrastructure.sec_report_passages import REPORT_FORMS


class PortfolioStatementDocuments(MySQLOperationalConnection):
    def capture(self, symbol, signals):
        """Read financial source facts without changing the account snapshot."""
        store = MySQLExternalDataStore(self.runtime_settings)
        if symbol.isdigit():
            row = store.current_fact("opendart.xbrl_facts", symbol)
            document = row.get("payload", {}).get("dartXbrlFacts", {}).get(symbol)
            if not document:
                return signals, []
            lineage = {key: row.get(key) for key in ("datasetId", "subjectKey", "revisionId", "revisionPersistence", "fetchedAt")}
            lineage["providerRevision"] = row.get("sourceRevision")
            return {**signals, "dartXbrlFacts": {symbol: document}, "externalDataLineage": {
                **(signals.get("externalDataLineage") or {}), "opendart.xbrl_facts:" + symbol: lineage}}, []
        row = store.current_fact("sec.submissions", symbol)
        snapshot = (signals.get("secFilings") or {}).get(symbol, {})
        filings = row.get("payload", {}).get("secFilings", {}).get(symbol, {})
        supported = {**snapshot, **filings}
        return {**signals, "secFilings": {symbol: supported}}, self.read(symbol, [
            *(supported.get("reportFilings") or []), supported.get("latestFiling"),
            *(supported.get("recentFilings") or []),
        ])

    def read(self, symbol, filings):
        identities = list(dict.fromkeys(str(item.get("accessionNumber") or "") for item in filings
            if isinstance(item, dict) and item.get("form") in REPORT_FORMS
            and re.fullmatch(r"\d{10}-\d{2}-\d{6}", str(item.get("accessionNumber") or ""))))[:16]
        if not identities:
            return []
        result = []
        with self.connect() as connection:
            for accession in identities:
                row = connection.execute(
                    "SELECT revision_id, fetched_at, payload_json FROM external_fact_revision "
                    "WHERE dataset_id='sec.document' AND subject_key=%s AND source_revision LIKE %s "
                    "AND JSON_UNQUOTE(JSON_EXTRACT(quality_json,'$.documentTextVersion'))=%s "
                    "ORDER BY fetched_at DESC,revision_id DESC LIMIT 1",
                    (symbol, accession + ":%", STATEMENT_DOCUMENT_VERSION)).fetchone()
                if not row:
                    continue
                stored = json.loads(row["payload_json"])
                document = stored.get("secFilings", {}).get(symbol, {}).get("latestFiling", {})
                if document.get("accessionNumber") != accession:
                    continue
                result.append({**document, "statementSourceFetchedAt": row["fetched_at"],
                               "officialDocumentFactRevision": row["revision_id"]})
        return result
