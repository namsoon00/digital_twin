"""Bounded OpenDART XBRL extraction of source-dated financial candidates."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import io
import re
from typing import Dict, List, Mapping
from xml.etree import ElementTree
import zipfile

from digital_twin.modules.news_intelligence.domain.statement_period import DART_STATEMENT_TAGS

XBRL_INSTANCE_VERSION = "opendart-xbrl-candidate-facts-v3-statement-period"
STATEMENT_PARTITION_VERSION = "xbrl-v2:statement-period-v2"
XBRL_INSTANCE_NAMESPACE = "http://www.xbrl.org/2003/instance"
XBRL_DIMENSION_NAMESPACE = "http://xbrl.org/2006/xbrldi"
XSI_NAMESPACE = "http://www.w3.org/2001/XMLSchema-instance"
MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
MAX_INSTANCE_BYTES = 20 * 1024 * 1024
MAX_CANDIDATE_FACTS = 500
CASH_FLOW_TAGS = {"CashFlowsFromUsedInOperatingActivities", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"}

DCF_TAG_PATTERNS = tuple(re.compile(value, re.IGNORECASE) for value in (
    r"interestexpense",
    r"depreciation",
    r"amortisation",
    r"amortization",
    r"sharebased",
    r"weightedaverageshares",
    r"dilutedearnings",
    r"adjustmentsfordecreaseincrease",
    r"adjustmentsforincreasedecrease",
    r"^cashflowsfromusedinoperatingactivities$",
    r"^purchaseofpropertyplantandequipmentclassifiedasinvestingactivities$",
))


def _local_name(value: object) -> str:
    return str(value or "").rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def _annual_duration(start: str, end: str) -> bool:
    try:
        days = (date.fromisoformat(end) - date.fromisoformat(start)).days
    except (TypeError, ValueError):
        return False
    return 270 <= days <= 430


def _number(value: object):
    text = str(value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        return None
    if not parsed.is_finite():
        return None
    return int(parsed) if parsed == parsed.to_integral_value() else float(parsed)


def _contexts(root) -> Dict[str, Dict[str, object]]:
    xbrli = "{" + XBRL_INSTANCE_NAMESPACE + "}"
    xbrldi = "{" + XBRL_DIMENSION_NAMESPACE + "}"
    result = {}
    for context in root.findall(xbrli + "context"):
        context_id = str(context.attrib.get("id") or "").strip()
        if not context_id:
            continue
        start = context.find(".//" + xbrli + "startDate")
        end = context.find(".//" + xbrli + "endDate")
        instant = context.find(".//" + xbrli + "instant")
        dimensions = [
            {
                "axis": str(item.attrib.get("dimension") or ""),
                "member": str(item.text or "").strip(),
            }
            for item in context.findall(".//" + xbrldi + "explicitMember")
            if str(item.text or "").strip()
        ]
        result[context_id] = {
            "start": str(start.text or "").strip() if start is not None else "",
            "end": str(end.text or "").strip() if end is not None else (
                str(instant.text or "").strip() if instant is not None else ""
            ),
            "dimensions": dimensions,
            "typedDimensions": context.find(".//" + xbrldi + "typedMember") is not None,
            "instant": instant is not None and start is None and end is None,
        }
    return result


def _units(root) -> Dict[str, List[str]]:
    xbrli = "{" + XBRL_INSTANCE_NAMESPACE + "}"
    result = {}
    for unit in root.findall(xbrli + "unit"):
        unit_id = str(unit.attrib.get("id") or "").strip()
        if not unit_id:
            continue
        result[unit_id] = [
            str(item.text or "").strip()
            for item in unit.findall(".//" + xbrli + "measure")
            if str(item.text or "").strip()
        ]
    return result


def opendart_xbrl_error_response(raw: object) -> Dict[str, str]:
    data = bytes(raw or b"")
    if not data or zipfile.is_zipfile(io.BytesIO(data)):
        return {}
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return {}
    status = str(root.findtext("status") or "").strip()
    message = str(root.findtext("message") or "").strip()
    return {key: value for key, value in {"status": status, "message": message}.items() if value}


def _statement_fact(element, context, measures, report_code):
    tag = _local_name(element.tag)
    namespace = str(element.tag).split("}", 1)[0]
    if tag not in DART_STATEMENT_TAGS or not (
            namespace.startswith("{http://xbrl.ifrs.org/taxonomy/")
            or (tag == "OperatingIncomeLoss" and re.match(r"\{https?://(?:www\.)?dart\.fss\.or\.kr/", namespace))):
        return None
    if (context["typedDimensions"] or len(measures) != 1
            or not re.fullmatch(r"iso4217:[A-Z]{3}", measures[0])):
        return None
    members = [_local_name(item["member"]) for item in context["dimensions"]]
    scopes = {"ConsolidatedMember": "consolidated", "SeparateMember": "separate"}
    declared = [scopes[member] for member in members if member in scopes]
    if len(declared) != 1 or any(member not in {*scopes, "ReportedAmountMember"} for member in members):
        return None
    start, end = context["start"], context["end"]
    try:
        span = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 if start else 0
    except ValueError:
        return None
    if context["instant"] and tag in {"Assets", "Liabilities", "Equity"}:
        basis = "instant"
    elif report_code == "11011" and 350 <= span <= 385:
        basis = "annual"
    elif report_code != "11011" and 75 <= span <= 300:
        basis = "quarterly" if span <= 105 and tag not in CASH_FLOW_TAGS else "year-to-date"
    else:
        return None
    value = _number(element.text)
    if value is None:
        return None
    currency = measures[0].split(":")[1]
    return {"sourceMetric": tag, "periodStart": start, "periodEnd": end, "durationBasis": basis,
            "scope": declared[0], "currency": currency, "unit": currency, "accountingStandard": "K-IFRS",
            "value": value, "contextId": element.attrib["contextRef"]}


def parse_opendart_xbrl_archive(
    raw: object,
    *,
    receipt_no: str,
    symbol: str,
    business_year: str = "",
    report_code: str = "11011",
) -> Dict[str, object]:
    """Extract bounded numeric candidates from one official XBRL archive.

    The parser keeps transport parsing separate from metric selection. It only
    admits consolidated duration contexts and retains their exact XBRL
    tag, dimensions, unit and report identity for domain normalization.
    """

    data = bytes(raw or b"")
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("OpenDART XBRL archive is empty or exceeds the bounded size")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise ValueError("OpenDART XBRL response is not a ZIP archive")
    archive_hash = hashlib.sha256(data).hexdigest()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        candidates = [
            info for info in archive.infolist()
            if not info.is_dir() and info.filename.lower().endswith(".xbrl")
            and 0 < info.file_size <= MAX_INSTANCE_BYTES
        ]
        if not candidates:
            raise ValueError("OpenDART XBRL archive has no bounded instance document")
        instance = max(candidates, key=lambda item: item.file_size)
        instance_raw = archive.read(instance)
    try:
        root = ElementTree.fromstring(instance_raw)
    except ElementTree.ParseError as error:
        raise ValueError("OpenDART XBRL instance is malformed") from error

    contexts = _contexts(root)
    units = _units(root)
    facts, statement_facts, seen_statements = [], [], set()
    duplicate_guard = set()
    for element in sorted(root.iter(), key=lambda item: _local_name(item.tag) not in CASH_FLOW_TAGS):
        context_id = str(element.attrib.get("contextRef") or "").strip()
        unit_id = str(element.attrib.get("unitRef") or "").strip()
        context = contexts.get(context_id)
        if not context or not unit_id:
            continue
        if str(element.attrib.get("{" + XSI_NAMESPACE + "}nil") or "").lower() == "true":
            continue
        if len(statement_facts) <= MAX_CANDIDATE_FACTS:
            statement = _statement_fact(element, context, units.get(unit_id) or [], report_code)
            if statement:
                identity = tuple(statement.values())
                if identity not in seen_statements:
                    seen_statements.add(identity)
                    statement_facts.append(statement)
        if len(facts) >= MAX_CANDIDATE_FACTS:
            continue
        start, end = str(context.get("start") or ""), str(context.get("end") or "")
        try:
            duration = (date.fromisoformat(end) - date.fromisoformat(start)).days
        except (TypeError, ValueError):
            continue
        if not (_annual_duration(start, end) if report_code == "11011" else 60 <= duration <= 300):
            continue
        dimensions = context.get("dimensions") if isinstance(context.get("dimensions"), list) else []
        members = [_local_name(item.get("member")) for item in dimensions if isinstance(item, Mapping)]
        if "ConsolidatedMember" not in members:
            continue
        tag = _local_name(element.tag)
        if tag in CASH_FLOW_TAGS and any(member not in {"ConsolidatedMember", "ReportedAmountMember"} for member in members):
            continue  # Segment totals cannot corroborate a company-wide API amount.
        if not any(pattern.search(tag) for pattern in DCF_TAG_PATTERNS):
            continue
        value = _number(element.text)
        if value is None:
            continue
        row = {
            "tag": tag,
            "namespace": str(element.tag).split("}", 1)[0].lstrip("{") if "}" in str(element.tag) else "",
            "value": value,
            "unitId": unit_id,
            "unitMeasures": list(units.get(unit_id) or []),
            "decimals": str(element.attrib.get("decimals") or ""),
            "contextId": context_id,
            "periodStart": start,
            "periodEnd": end,
            "dimensions": [dict(item) for item in dimensions if isinstance(item, Mapping)],
        }
        identity = (
            row["tag"], row["value"], row["unitId"], row["contextId"],
        )
        if identity in duplicate_guard:
            continue
        duplicate_guard.add(identity)
        facts.append(row)

    periods = sorted({str(item.get("periodEnd") or "") for item in facts if item.get("periodEnd")})
    return {
        "schemaVersion": XBRL_INSTANCE_VERSION,
        "provider": "OpenDART XBRL",
        "symbol": str(symbol or "").upper().strip(),
        "receiptNo": str(receipt_no or "").strip(),
        "businessYear": str(business_year or "").strip(),
        "reportCode": report_code,
        "archiveHash": archive_hash,
        "instanceFile": instance.filename,
        "instanceHash": hashlib.sha256(instance_raw).hexdigest(),
        "periods": periods,
        "candidateFacts": facts,
        "candidateFactCount": len(facts),
        "statementFacts": statement_facts if len(statement_facts) <= MAX_CANDIDATE_FACTS else [],
        "sourceUrl": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + str(receipt_no or "").strip(),
    }
