"""Version-neutral contracts for independently executable reasoning engines."""

import hashlib
import json
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Mapping, Tuple

from digital_twin.modules.reasoning.domain.event_types import MAX_REASONING_SOURCE_FACTS_PER_EVENT, ONTOLOGY_REASONING_REQUESTED
from digital_twin.shared_kernel.events import DomainEvent
from digital_twin.modules.reasoning.domain.fact_changes import FACT_CHANGE_CONTRACT_VERSION, fact_change_contract
from digital_twin.modules.reasoning.domain.ontology_execution_units import revision_vector_for_change
from digital_twin.modules.reasoning.domain.semantic_fact_plane import semantic_change_set
from digital_twin.modules.reasoning.domain.reasoning_comparison_identity import PAIRED_VALIDATION_INPUT_VERSION
from digital_twin.modules.reasoning.domain.ontology_reasoning_queue import event_fact_types_for_symbol, work_class_for_fact_types


INDEPENDENT_REASONING_REQUEST_VERSION = "independent-reasoning-request-v2"
INDEPENDENT_REASONING_RESULT_VERSION = "independent-reasoning-result-v5"

VERIFIED_PROJECTION_STATUSES = {
    "ok", "partial", "unchanged-material-facts",
    "unchanged-material-facts-reasoning-retry", "reused-shared-account-inference",
}


def _texts(values: object, uppercase: bool = False) -> Tuple[str, ...]:
    if isinstance(values, str):
        values = [values]
    if isinstance(values, Mapping) or values is None:
        return ()
    try:
        values = list(values)
    except TypeError:
        return ()
    cleaned = []
    for value in values:
        text = str(value or "").strip()
        if uppercase:
            text = text.upper()
        if text and text not in cleaned:
            cleaned.append(text)
    return tuple(sorted(cleaned))


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _hash(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def canonical_fact_change_contract(payload: Mapping[str, object]) -> Dict[str, object]:
    """Rebuild routing provenance from immutable source-event facts.

    Dependency identities are a versioned domain contract, not an investment
    conclusion. Recomputing them lets a replayed source event pick up a fixed
    routing contract without mutating its facts, timestamps, or revisions.
    """
    values = dict(payload or {})
    stored = values.get("factChangeContract")
    stored_contract = dict(stored or {}) if isinstance(stored, Mapping) else {}
    fact_types = list(_texts(values.get("factTypes") or []))
    raw_by_symbol = values.get("factTypesBySymbol")
    raw_fields = values.get("changedFieldsBySymbol")
    by_symbol = dict(raw_by_symbol or {}) if isinstance(raw_by_symbol, Mapping) else {}
    fields = dict(raw_fields or {}) if isinstance(raw_fields, Mapping) else {}
    if not fact_types and not by_symbol:
        return stored_contract
    changed_tokens = {
        "".join(character for character in str(field or "").lower() if character.isalnum())
        for changed in fields.values()
        for field in (changed or [])
    }
    stored_dependency_keys = set(_texts(stored_contract.get("dependencyKeys") or []))
    current_contract = fact_change_contract(fact_types, by_symbol, fields)
    stored_unclassified = set(_texts(stored_contract.get("unclassifiedFactTypes") or []))
    stored_unclassified_by_symbol = stored_contract.get("unclassifiedFactTypesBySymbol")
    stored_unclassified_by_symbol = (
        dict(stored_unclassified_by_symbol)
        if isinstance(stored_unclassified_by_symbol, Mapping)
        else {}
    )
    for values_by_symbol in stored_unclassified_by_symbol.values():
        stored_unclassified.update(_texts(values_by_symbol or []))
    current_unclassified = set(_texts(current_contract.get("unclassifiedFactTypes") or []))
    current_unclassified_by_symbol = current_contract.get("unclassifiedFactTypesBySymbol")
    current_unclassified_by_symbol = (
        dict(current_unclassified_by_symbol)
        if isinstance(current_unclassified_by_symbol, Mapping)
        else {}
    )
    for values_by_symbol in current_unclassified_by_symbol.values():
        current_unclassified.update(_texts(values_by_symbol or []))
    newly_classified_fact_type = bool(stored_unclassified - current_unclassified)
    requires_domain_routing_upgrade = bool(
        {"externalcryptomarkets", "cryptomarkettransition"} & changed_tokens
        or "kind:stock:field:cryptomarkets" in stored_dependency_keys
        or newly_classified_fact_type
    )
    if (
        stored_contract
        and str(stored_contract.get("version") or "") == FACT_CHANGE_CONTRACT_VERSION
        and not requires_domain_routing_upgrade
    ):
        return stored_contract
    if stored_contract and not requires_domain_routing_upgrade:
        # Older providers may carry an explicit authoritative contract for a
        # transport name that the current generic classifier does not know.
        # Preserve it unless a declared migration applies.
        return stored_contract
    return current_contract


def _event(value: object) -> DomainEvent:
    if isinstance(value, DomainEvent):
        return value
    if isinstance(value, Mapping):
        return DomainEvent.from_dict(dict(value))
    raise TypeError("Reasoning input must be a DomainEvent or mapping")


def reasoning_event_scope(event: object) -> Dict[str, object]:
    source = _event(event)
    payload = dict(source.payload or {})
    symbols = _texts(
        payload.get("affectedSymbols")
        or payload.get("symbols")
        or payload.get("targetSymbols")
        or [],
        uppercase=True,
    )
    account_ids = _texts(
        payload.get("accountIds")
        or ([payload.get("accountId")] if payload.get("accountId") else [])
    )
    fact_types = _texts(payload.get("factTypes") or [])
    trigger = str(payload.get("trigger") or source.aggregate_id or source.name).strip()
    subject_kind = str(payload.get("subjectKind") or "").upper().strip()
    subject_id = str(payload.get("subjectId") or "").strip()
    work_class = str(payload.get("workClass") or "").upper().strip()
    effective_symbols = symbols
    if not effective_symbols and subject_kind in {"SECURITY", "COMPANY"} and subject_id:
        effective_symbols = (subject_id.upper(),)
    supersedable = bool(
        source.name == ONTOLOGY_REASONING_REQUESTED
        and not bool(payload.get("candidateValidationReplay"))
        and work_class not in {"DIRECT", "RESEARCH", "GOVERNANCE"}
        and str(payload.get("importanceGate") or "").lower() != "non-fungible"
    )
    material = {
        "accounts": account_ids or ("market",),
        "symbols": effective_symbols,
        "factTypes": fact_types,
        "trigger": trigger,
        "subjectKind": subject_kind,
        "subjectId": subject_id,
        "workClass": work_class,
    }
    return {
        "scopeId": "reasoning-scope:" + _hash(material)[:24],
        "accountIds": list(account_ids),
        "symbols": list(effective_symbols),
        "factTypes": list(fact_types),
        "trigger": trigger,
        "subjectKind": subject_kind,
        "subjectId": subject_id,
        "workClass": work_class,
        "supersedable": supersedable,
    }


def _filter_symbol_maps(value: object, symbols: Tuple[str, ...]) -> object:
    """Keep symbol-indexed facts aligned with a bounded reasoning shard."""

    if isinstance(value, list):
        return [_filter_symbol_maps(item, symbols) for item in value]
    if not isinstance(value, Mapping):
        return deepcopy(value)
    allowed = set(symbols)
    filtered = {}
    for key, item in value.items():
        text_key = str(key or "")
        if text_key.endswith("BySymbol") and isinstance(item, Mapping):
            filtered[text_key] = {
                str(symbol): _filter_symbol_maps(symbol_value, symbols)
                for symbol, symbol_value in item.items()
                if str(symbol or "").upper().strip() in allowed
            }
            continue
        filtered[text_key] = _filter_symbol_maps(item, symbols)
    return filtered


def _source_fact_symbols(
    source_fact: Mapping[str, object],
    event_symbols: Iterable[str],
) -> set:
    event_scope = {
        str(symbol or "").upper().strip()
        for symbol in event_symbols or []
        if str(symbol or "").strip()
    }
    payload = (
        source_fact.get("payload")
        if isinstance(source_fact.get("payload"), Mapping)
        else {}
    )
    candidates = {
        str(value or "").upper().strip()
        for value in [
            payload.get("symbol"),
            payload.get("ticker"),
            payload.get("subjectSymbol"),
            source_fact.get("symbol"),
        ]
        if str(value or "").strip()
    }
    candidates.update(
        str(value or "").upper().strip()
        for value in source_fact.get("subjectIds") or []
        if str(value or "").strip()
    )
    return candidates.intersection(event_scope)


def _filter_shard_source_facts(
    values: object,
    shard_symbols: Tuple[str, ...],
    event_symbols: Tuple[str, ...],
) -> List[object]:
    allowed = set(shard_symbols)
    rows = []
    for value in values or []:
        if not isinstance(value, Mapping):
            continue
        owned_symbols = _source_fact_symbols(value, event_symbols)
        # Facts with no event-symbol ownership are shared premises. Preserve
        # them in every shard; symbol-owned facts stay with their own shard.
        if not owned_symbols or owned_symbols.intersection(allowed):
            rows.append(deepcopy(dict(value)))
    return rows


def shard_reasoning_event(event: object, max_symbols: int) -> Tuple[DomainEvent, ...]:
    """Split one source event without changing its point-in-time boundary.

    The first shard retains the durable source event id so ingress-repair
    anti-joins still recognize the original event. Remaining shard ids are
    deterministic, making retries idempotent.
    """

    source = _event(event)
    symbols = tuple(reasoning_event_scope(source).get("symbols") or ())
    limit = max(1, int(max_symbols or 1))
    if len(symbols) <= limit:
        return (source,)
    chunks = tuple(
        tuple(symbols[index:index + limit])
        for index in range(0, len(symbols), limit)
    )
    shards: List[DomainEvent] = []
    for index, chunk in enumerate(chunks):
        payload = _filter_symbol_maps(source.payload, chunk)
        if "sourceFacts" in source.payload:
            payload["sourceFacts"] = _filter_shard_source_facts(
                (source.payload or {}).get("sourceFacts") or [],
                chunk,
                symbols,
            )
        snapshot_boundary = (
            payload.get("verifiedSourceSnapshot")
            if isinstance(payload.get("verifiedSourceSnapshot"), Mapping)
            else None
        )
        original_boundary = (
            (source.payload or {}).get("verifiedSourceSnapshot")
            if isinstance((source.payload or {}).get("verifiedSourceSnapshot"), Mapping)
            else None
        )
        if snapshot_boundary is not None and original_boundary is not None:
            captured_count = len(payload.get("sourceFacts") or [])
            snapshot_boundary = dict(snapshot_boundary)
            snapshot_boundary["capturedSourceFactCount"] = captured_count
            if original_boundary.get("sourceFactCoverageComplete") is True:
                snapshot_boundary["expectedSourceFactCount"] = captured_count
                snapshot_boundary["sourceFactCoverageComplete"] = True
            elif original_boundary.get("sourceFactCoverageComplete") is False:
                snapshot_boundary["sourceFactCoverageComplete"] = False
                snapshot_boundary["sourceFactCoverageInheritedIncomplete"] = True
            payload["verifiedSourceSnapshot"] = snapshot_boundary
            # Durable ingress can recover the source boundary from either
            # representation. Keep a same-account alias at the shard's
            # actual coverage rather than restoring the parent fact count.
            if "verifiedSourceSnapshots" in payload:
                payload["verifiedSourceSnapshots"] = [
                    {**value, **{
                        key: snapshot_boundary[key]
                        for key in ("capturedSourceFactCount", "expectedSourceFactCount", "sourceFactCoverageComplete", "sourceFactCoverageInheritedIncomplete")
                        if key in snapshot_boundary
                    }}
                    if isinstance(value, Mapping)
                    and all(value.get(key) == snapshot_boundary.get(key) for key in ("accountId", "snapshotId", "generatedAt"))
                    and value.get("sourceFactCoverageComplete") is not False
                    else value
                    for value in payload.get("verifiedSourceSnapshots") or []
                ]
        for key in ("affectedSymbols", "symbols", "targetSymbols"):
            if key in payload:
                payload[key] = list(chunk)
        payload["reasoningShard"] = {
            "contractVersion": "reasoning-event-shard-v1",
            "parentEventId": source.event_id,
            "shardIndex": index,
            "shardCount": len(chunks),
            "symbols": list(chunk),
        }
        shard_event_id = source.event_id
        if index:
            identity = _hash({"parentEventId": source.event_id, "symbols": chunk})
            shard_event_id = "reasoning-shard:" + identity[:48]
        shards.append(DomainEvent(
            name=source.name,
            aggregate_id=source.aggregate_id,
            schema_version=source.schema_version,
            payload=payload,
            occurred_at=source.occurred_at,
            event_id=shard_event_id,
            correlation_id=source.correlation_id,
        ))
    return tuple(shards)


def reasoning_queue_slot_key(event: object, reasoning_lane: str) -> str:
    """Return the stable latest-state queue slot for a supersedable event.

    A reasoning scope includes changed fact families, so it is intentionally
    different for every kind of change. The execution queue instead needs one
    stable slot per account, symbol and lane. Pending changes in that slot are
    merged before the newest verified source snapshot is evaluated.
    """

    scope = reasoning_event_scope(event)
    source = _event(event)
    payload = source.payload or {}
    boundary = payload.get('verifiedSourceSnapshot') or {}
    contract = canonical_fact_change_contract(payload)
    # A verified complete monitor packet owns both current price and current
    # portfolio state. Pending deltas for that exact account/subject need one
    # latest-state execution, even when their arrival lanes differ. Durable
    # research, filings, validation replays and unverified packets stay apart.
    current_state = bool(scope.get('supersedable') and scope.get('symbols')
        and len(scope.get('accountIds') or []) == 1
        and payload.get('trigger') == 'verified-monitor-snapshot'
        and scope.get('workClass') in {'', 'MARKET', 'PORTFOLIO'}
        and not payload.get('fullReconciliation') and not payload.get('validationPair')
        and contract.get('status') == 'ready' and not contract.get('unclassifiedFactTypes')
        and bool(contract.get('scopeFamilies')) and set(contract['scopeFamilies']) <= {
            'market', 'flow', 'temporal', 'portfolio', 'position', 'exposure'}
        and isinstance(boundary, Mapping) and boundary.get('snapshotId') and boundary.get('generatedAt')
        and boundary.get('sourceFactCoverageComplete') is True
        and boundary.get('accountId') == scope['accountIds'][0]
        and all(event_fact_types_for_symbol(source, symbol) and work_class_for_fact_types(
            event_fact_types_for_symbol(source, symbol), trigger=payload.get('trigger')) in {'MARKET', 'PORTFOLIO'}
            for symbol in scope['symbols']))
    material = {
        "accounts": list(scope.get("accountIds") or []) or ["market"],
        "symbols": list(scope.get("symbols") or []) or ["global"],
        "lane": 'VERIFIED_CURRENT_STATE' if current_state else str(reasoning_lane or "CONTEXT").upper().strip() or "CONTEXT",
    }
    return "reasoning-slot:" + _hash(material)[:32]


def _merged_texts(events: Iterable[DomainEvent], key: str) -> List[str]:
    return list(_texts(
        value
        for event in events
        for value in (event.payload or {}).get(key) or []
    ))


def _merge_symbol_text_maps(events: Iterable[DomainEvent], key: str) -> Dict[str, List[str]]:
    merged: Dict[str, set] = {}
    for event in events:
        values = (event.payload or {}).get(key)
        if not isinstance(values, Mapping):
            continue
        for symbol, items in values.items():
            clean_symbol = str(symbol or "").upper().strip()
            if clean_symbol:
                merged.setdefault(clean_symbol, set()).update(_texts(items))
    return {
        symbol: sorted(items)
        for symbol, items in sorted(merged.items())
        if items
    }


def _event_recency(event: DomainEvent) -> Tuple[str, str, str]:
    payload = dict(event.payload or {})
    boundaries = [
        dict(value)
        for value in payload.get("verifiedSourceSnapshots") or []
        if isinstance(value, Mapping)
    ]
    singular = payload.get("verifiedSourceSnapshot")
    if isinstance(singular, Mapping):
        boundaries.append(dict(singular))
    boundary_at = max(
        [str(value.get("generatedAt") or "") for value in boundaries] or [""]
    )
    observed_at = str(payload.get("sourceObservedAt") or payload.get("sourceAsOf") or "")
    # Arrival/retry time cannot make an older immutable source the newest
    # world. Only unbound legacy events use their observation/arrival clock.
    return boundary_at or max(observed_at, str(event.occurred_at or "")), str(event.occurred_at or ""), str(event.event_id or "")


def merge_reasoning_events(events: Iterable[object]) -> DomainEvent:
    """Losslessly coalesce pending deltas onto the newest source boundary.

    The verified snapshot is a complete point-in-time world. Older pending
    events therefore do not need their old snapshots, but their changed fact
    families and dependency keys must survive so impact routing cannot miss a
    rule. Non-fungible events are never passed to this function by the queue.
    """

    source_events = tuple(_event(value) for value in events or [])
    if not source_events:
        raise ValueError("At least one reasoning event is required for coalescing")
    ordered = tuple(sorted(source_events, key=_event_recency))
    newest = ordered[-1]
    payload = deepcopy(newest.payload or {})

    for key in ("factTypes", "affectedSymbols", "symbols", "targetSymbols"):
        values = _merged_texts(ordered, key)
        if values:
            payload[key] = [value.upper() for value in values] if key != "factTypes" else values
    for key in ("factTypesBySymbol", "changedFieldsBySymbol"):
        values = _merge_symbol_text_maps(ordered, key)
        if values:
            payload[key] = values

    contracts = []
    for event in ordered:
        contract = canonical_fact_change_contract(event.payload or {})
        if contract:
            contracts.append(contract)
    if contracts:
        merged_contract = deepcopy(contracts[-1])
        merged_contract["version"] = FACT_CHANGE_CONTRACT_VERSION
        merged_contract["status"] = (
            "ready" if len(contracts) == len(ordered)
            and all(str(value.get("status") or "") == "ready" for value in contracts)
            else "incomplete"
        )
        for key in ("factTypes", "scopeFamilies", "dependencyKeys", "unclassifiedFactTypes"):
            merged_contract[key] = sorted({
                item
                for contract in contracts
                for item in _texts(contract.get(key) or [])
            })
        for key in (
            "scopeFamiliesBySymbol",
            "dependencyKeysBySymbol",
            "unclassifiedFactTypesBySymbol",
        ):
            merged: Dict[str, set] = {}
            for contract in contracts:
                for symbol, items in dict(contract.get(key) or {}).items():
                    clean_symbol = str(symbol or "").upper().strip()
                    if clean_symbol:
                        merged.setdefault(clean_symbol, set()).update(_texts(items))
            merged_contract[key] = {
                symbol: sorted(items) for symbol, items in sorted(merged.items()) if items
            }
        merged_contract["dependencyKeysComplete"] = bool(contracts) and all(
            bool(value.get("dependencyKeysComplete")) for value in contracts
        )
        completeness: Dict[str, List[bool]] = {}
        for contract in contracts:
            for symbol, value in dict(contract.get("dependencyKeysCompleteBySymbol") or {}).items():
                completeness.setdefault(str(symbol or "").upper().strip(), []).append(bool(value))
        merged_contract["dependencyKeysCompleteBySymbol"] = {
            symbol: all(values)
            for symbol, values in sorted(completeness.items())
            if symbol
        }
        payload["factChangeContract"] = merged_contract

    # Revision maps represent the latest known revision for each symbol/key.
    for key in ("factRevisionsBySymbol", "revisionVectorsBySymbol"):
        merged = {}
        for event in ordered:
            values = (event.payload or {}).get(key)
            if isinstance(values, Mapping):
                merged.update(deepcopy(dict(values)))
        if merged:
            payload[key] = merged

    assessments = []
    seen_assessments = set()
    for event in reversed(ordered):
        for item in (event.payload or {}).get("materialityAssessments") or []:
            identity = _canonical_json(item)
            if identity not in seen_assessments:
                assessments.append(deepcopy(item))
                seen_assessments.add(identity)
    if assessments:
        payload["materialityAssessments"] = assessments[:100]

    # Keep a pending boundary's scheduling priority when a newer source
    # replaces its snapshot. The latest facts still own the actual verdict.
    boundary_symbols = set()
    for event in ordered:
        original = event.payload or {}
        symbols = set(original.get("symbols") or [])
        boundary_symbols.update(symbols.intersection(original.get("pendingRuleBoundarySymbols") or []))
        boundary = original.get("verifiedSourceSnapshot") or {}
        if isinstance(boundary, Mapping) and boundary.get("ruleBoundaryReleaseId"):
            boundary_symbols.update(symbols.intersection(boundary.get("ruleBoundaryCrossings") or {}))
    if boundary_symbols:
        payload["pendingRuleBoundarySymbols"] = sorted(boundary_symbols)

    payload["coalescedReasoningChanges"] = {
        "contractVersion": "reasoning-change-coalescing-v1",
        "eventCount": len(ordered),
        "sourceEventIds": [str(event.event_id or "") for event in ordered],
        "oldestObservedAt": min(
            str((event.payload or {}).get("sourceObservedAt") or event.occurred_at or "")
            for event in ordered
        ),
        "newestObservedAt": max(
            str((event.payload or {}).get("sourceObservedAt") or event.occurred_at or "")
            for event in ordered
        ),
    }
    return DomainEvent(
        name=newest.name,
        aggregate_id=newest.aggregate_id,
        schema_version=newest.schema_version,
        payload=payload,
        occurred_at=newest.occurred_at,
        event_id=newest.event_id,
        correlation_id=newest.correlation_id,
    )


@dataclass(frozen=True)
class IndependentReasoningRequest:
    request_id: str
    deployment_id: str
    source_event_ids: Tuple[str, ...]
    source_events: Tuple[Dict[str, object], ...]
    account_ids: Tuple[str, ...]
    symbols: Tuple[str, ...]
    fact_types: Tuple[str, ...]
    trigger: str
    source_observed_at: str
    requested_at: str
    scope_id: str
    input_fingerprint: str
    release_manifest: Dict[str, object] = field(default_factory=dict)
    context: Dict[str, object] = field(default_factory=dict)
    supersedable: bool = False
    contract_version: str = INDEPENDENT_REASONING_REQUEST_VERSION

    def to_dict(self) -> Dict[str, object]:
        payload = asdict(self)
        for key in ["source_event_ids", "source_events", "account_ids", "symbols", "fact_types"]:
            payload[key] = list(payload[key])
        return payload


@dataclass(frozen=True)
class IndependentReasoningResult:
    request_id: str
    deployment_id: str
    status: str
    started_at: str
    completed_at: str
    duration_ms: int
    account_ids: Tuple[str, ...] = ()
    symbols: Tuple[str, ...] = ()
    evaluated_symbols: Tuple[str, ...] = ()
    not_evaluated_symbols: Tuple[str, ...] = ()
    source_abox_snapshot_ids: Tuple[str, ...] = ()
    inference_generation_ids: Tuple[str, ...] = ()
    projection_results: Dict[str, object] = field(default_factory=dict)
    candidate_events: Tuple[Dict[str, object], ...] = ()
    decision_syntheses: Tuple[Dict[str, object], ...] = ()
    delivery_events: Tuple[Dict[str, object], ...] = ()
    delivery_authorized: bool = False
    ai_handoff_status: str = "not-requested"
    insight_dispatch_status: str = "not-requested"
    insight_dispatch_routes: Dict[str, int] = field(default_factory=dict)
    insight_dispatch_outcomes: Tuple[Dict[str, object], ...] = ()
    trace_complete: bool = False
    retryable: bool = False
    retry_after_seconds: int = 0
    reason: str = ""
    reason_code: str = ""
    stage_durations_ms: Dict[str, int] = field(default_factory=dict)
    reasoning_case_id: str = ""
    reasoning_case_stage: str = ""
    reasoning_lane: str = ""
    release_fingerprint: str = ""
    validation_cohort_id: str = ""
    shared_inference: Dict[str, object] = field(default_factory=dict)
    contract_version: str = INDEPENDENT_REASONING_RESULT_VERSION

    def to_dict(self) -> Dict[str, object]:
        payload = asdict(self)
        for key in [
            "account_ids",
            "symbols",
            "evaluated_symbols",
            "not_evaluated_symbols",
            "source_abox_snapshot_ids",
            "inference_generation_ids",
            "candidate_events",
            "decision_syntheses",
            "delivery_events",
            "insight_dispatch_outcomes",
        ]:
            payload[key] = list(payload[key])
        return payload


def independent_reasoning_request(
    deployment_id: str,
    source_events: Iterable[object],
    release_manifest: Mapping[str, object] = None,
) -> IndependentReasoningRequest:
    events = tuple(_event(item) for item in source_events or [])
    if not events:
        raise ValueError("An independent reasoning request requires at least one source event")
    scopes = [reasoning_event_scope(event) for event in events]
    account_ids = _texts(
        account_id
        for scope in scopes
        for account_id in scope.get("accountIds") or []
    )
    symbols = _texts(
        (
            symbol
            for scope in scopes
            for symbol in scope.get("symbols") or []
        ),
        uppercase=True,
    )
    fact_types = _texts(
        fact_type
        for scope in scopes
        for fact_type in scope.get("factTypes") or []
    )
    event_payloads = tuple(event.to_dict() for event in events)
    release = dict(release_manifest or {})
    source_observed_at = max(
        str(
            (event.payload or {}).get("sourceObservedAt")
            or (event.payload or {}).get("sourceAsOf")
            or event.occurred_at
            or ""
        )
        for event in events
    )
    requested_at = max(str(event.occurred_at or "") for event in events)
    scope_material = {
        "accounts": account_ids or ("market",),
        "symbols": symbols,
        "factTypes": fact_types,
        "sourceScopes": sorted(str(scope.get("scopeId") or "") for scope in scopes),
    }
    scope_id = "reasoning-scope:" + _hash(scope_material)[:24]
    input_material = {
        "contractVersion": INDEPENDENT_REASONING_REQUEST_VERSION,
        "deploymentId": str(deployment_id or ""),
        "events": event_payloads,
        "release": release,
        "scopeId": scope_id,
    }
    fingerprint = _hash(input_material)
    requested_scope_families = set()
    requested_scope_families_by_symbol = {}
    requested_dependency_keys = set()
    requested_dependency_keys_by_symbol = {}
    changed_fields_by_symbol = {}
    fact_revisions_by_symbol = {}
    revision_vectors_by_symbol = {}
    fact_change_contracts = []
    source_facts = []
    source_fact_coverage_declared = False
    source_fact_coverage_complete = True
    source_fact_expected_count = 0
    source_fact_truncated = False
    authoritative_fact_boundary = True
    authoritative_dependency_boundary = True
    for event, scope in zip(events, scopes):
        payload = dict(event.payload or {})
        boundary = (
            payload.get("verifiedSourceSnapshot")
            if isinstance(payload.get("verifiedSourceSnapshot"), Mapping)
            else {}
        )
        if "sourceFactCoverageComplete" in boundary:
            source_fact_coverage_declared = True
            source_fact_coverage_complete = bool(
                source_fact_coverage_complete
                and boundary.get("sourceFactCoverageComplete") is True
            )
            source_fact_expected_count += int(
                boundary.get("expectedSourceFactCount") or 0
            )
        for source_fact in payload.get("sourceFacts") or []:
            if not isinstance(source_fact, Mapping):
                continue
            fact_id = str(source_fact.get("factId") or "").strip()
            if len(source_facts) >= MAX_REASONING_SOURCE_FACTS_PER_EVENT:
                source_fact_truncated = True
                break
            if fact_id and not any(str(item.get("factId") or "") == fact_id for item in source_facts):
                source_facts.append(dict(source_fact))
        contract = canonical_fact_change_contract(payload)
        if not isinstance(contract, Mapping):
            authoritative_fact_boundary = False
            authoritative_dependency_boundary = False
            continue
        status = str(contract.get("status") or "").strip()
        unclassified = _texts(contract.get("unclassifiedFactTypes") or [])
        unclassified_by_symbol = {
            str(symbol or "").upper().strip(): list(_texts(values))
            for symbol, values in dict(
                contract.get("unclassifiedFactTypesBySymbol") or {}
            ).items()
            if str(symbol or "").strip() and _texts(values)
        }
        if status != "ready" or unclassified or unclassified_by_symbol:
            authoritative_fact_boundary = False
        families = set(_texts(contract.get("scopeFamilies") or []))
        requested_scope_families.update(families)
        dependency_keys = set(_texts(contract.get("dependencyKeys") or []))
        requested_dependency_keys.update(dependency_keys)
        dependency_keys_complete = bool(contract.get("dependencyKeysComplete"))
        if not dependency_keys_complete:
            authoritative_dependency_boundary = False
        contract_by_symbol = {
            str(symbol or "").upper().strip(): set(_texts(values))
            for symbol, values in dict(
                contract.get("scopeFamiliesBySymbol") or {}
            ).items()
            if str(symbol or "").strip() and _texts(values)
        }
        dependency_keys_by_symbol = {
            str(symbol or "").upper().strip(): set(_texts(values))
            for symbol, values in dict(
                contract.get("dependencyKeysBySymbol") or {}
            ).items()
            if str(symbol or "").strip() and _texts(values)
        }
        dependency_completeness_by_symbol = {
            str(symbol or "").upper().strip(): bool(value)
            for symbol, value in dict(
                contract.get("dependencyKeysCompleteBySymbol") or {}
            ).items()
            if str(symbol or "").strip()
        }
        event_symbols = [
            str(symbol or "").upper().strip()
            for symbol in scope.get("symbols") or []
            if str(symbol or "").strip()
        ]
        for symbol in event_symbols:
            requested_scope_families_by_symbol.setdefault(symbol, set()).update(
                contract_by_symbol.get(symbol) or families
            )
            requested_dependency_keys_by_symbol.setdefault(symbol, set()).update(
                dependency_keys_by_symbol.get(symbol) or dependency_keys
            )
            if not dependency_completeness_by_symbol.get(
                symbol,
                dependency_keys_complete,
            ):
                authoritative_dependency_boundary = False
        for symbol, values in contract_by_symbol.items():
            requested_scope_families_by_symbol.setdefault(symbol, set()).update(values)
        for symbol, values in dependency_keys_by_symbol.items():
            requested_dependency_keys_by_symbol.setdefault(symbol, set()).update(values)
        for symbol, values in dict(payload.get("changedFieldsBySymbol") or {}).items():
            clean_symbol = str(symbol or "").upper().strip()
            if clean_symbol:
                changed_fields_by_symbol.setdefault(clean_symbol, set()).update(
                    _texts(values)
                )
        subject_fields = _texts(payload.get("subjectChangedFields") or [])
        if subject_fields and len(event_symbols) == 1:
            changed_fields_by_symbol.setdefault(event_symbols[0], set()).update(
                subject_fields
            )
        for symbol, revision in dict(payload.get("factRevisionsBySymbol") or {}).items():
            clean_symbol = str(symbol or "").upper().strip()
            clean_revision = str(revision or "").strip()
            if clean_symbol and clean_revision:
                fact_revisions_by_symbol[clean_symbol] = clean_revision
        for symbol, vector in dict(payload.get("revisionVectorsBySymbol") or {}).items():
            clean_symbol = str(symbol or "").upper().strip()
            if clean_symbol and isinstance(vector, Mapping):
                revision_vectors_by_symbol.setdefault(clean_symbol, {}).update({
                    str(key or "").strip(): str(value or "").strip()
                    for key, value in vector.items()
                    if str(key or "").strip() and str(value or "").strip()
                })
        raw_event_revisions = {
            str(symbol or "").upper().strip(): str(revision or "").strip()
            for symbol, revision in dict(
                payload.get("factRevisionsBySymbol") or {}
            ).items()
            if str(symbol or "").strip() and str(revision or "").strip()
        }
        for symbol in event_symbols:
            synthesized_vector = revision_vector_for_change(
                raw_event_revisions.get(symbol),
                contract_by_symbol.get(symbol) or families,
                (payload.get("changedFieldsBySymbol") or {}).get(symbol) or [],
            )
            current_vector = revision_vectors_by_symbol.setdefault(symbol, {})
            for key, value in synthesized_vector.items():
                current_vector.setdefault(key, value)
        fact_change_contracts.append({
            "requestEventId": str(event.event_id or ""),
            "version": str(contract.get("version") or ""),
            "status": status,
            "scopeFamilies": sorted(families),
            "scopeFamiliesBySymbol": {
                symbol: sorted(values)
                for symbol, values in sorted(contract_by_symbol.items())
            },
            "dependencyKeys": sorted(dependency_keys),
            "dependencyKeysBySymbol": {
                symbol: sorted(values)
                for symbol, values in sorted(dependency_keys_by_symbol.items())
            },
            "dependencyKeysComplete": dependency_keys_complete,
            "dependencyKeysCompleteBySymbol": dependency_completeness_by_symbol,
            "unclassifiedFactTypes": list(unclassified),
            "unclassifiedFactTypesBySymbol": unclassified_by_symbol,
        })
    if len(fact_change_contracts) != len(events):
        authoritative_fact_boundary = False
        authoritative_dependency_boundary = False
    context = {
        "validationOnly": any(bool((event.payload or {}).get("candidateValidationReplay")) for event in events),
        "sourceEventIds": [event.event_id for event in events],
        "accountIds": list(account_ids),
        "targetSymbols": list(symbols),
        "factTypes": list(fact_types),
        "sourceObservedAt": source_observed_at,
        "triggers": sorted({str(scope.get("trigger") or "") for scope in scopes}),
        "subjectKinds": sorted({str(scope.get("subjectKind") or "") for scope in scopes if scope.get("subjectKind")}),
        "subjectIds": sorted({str(scope.get("subjectId") or "") for scope in scopes if scope.get("subjectId")}),
        "workClasses": sorted({str(scope.get("workClass") or "") for scope in scopes if scope.get("workClass")}),
        "requestedScopeFamilies": sorted(requested_scope_families),
        "requestedScopeFamiliesBySymbol": {
            symbol: sorted(values)
            for symbol, values in sorted(requested_scope_families_by_symbol.items())
        },
        "requestedDependencyKeys": sorted(requested_dependency_keys),
        "requestedDependencyKeysBySymbol": {
            symbol: sorted(values)
            for symbol, values in sorted(requested_dependency_keys_by_symbol.items())
        },
        "changedFieldsBySymbol": {
            symbol: sorted(values)
            for symbol, values in sorted(changed_fields_by_symbol.items())
        },
        "factRevisionsBySymbol": fact_revisions_by_symbol,
        "revisionVectorsBySymbol": revision_vectors_by_symbol,
        "factChangeContracts": fact_change_contracts,
        "sourceFacts": source_facts,
        "sourceFactCoverage": {
            "declared": source_fact_coverage_declared,
            "complete": bool(
                not source_fact_truncated
                and (
                    source_fact_coverage_complete
                    if source_fact_coverage_declared
                    else True
                )
            ),
            "expectedCount": source_fact_expected_count,
            "capturedCount": len(source_facts),
            "truncated": source_fact_truncated,
        },
        "eventFactBoundaryAuthoritative": authoritative_fact_boundary,
        "eventDependencyBoundaryAuthoritative": authoritative_dependency_boundary,
        "verifiedSourceSnapshots": [
            boundary
            for event in events
            for boundary in (
                [dict((event.payload or {}).get("verifiedSourceSnapshot") or {})]
                + [
                    dict(value)
                    for value in (event.payload or {}).get("verifiedSourceSnapshots") or []
                    if isinstance(value, Mapping)
                ]
            )
            if boundary and str(boundary.get("snapshotId") or boundary.get("generatedAt") or "").strip()
        ],
        "reasoningEngineDeploymentId": str(deployment_id or ""),
        "reasoningEngineReleaseManifest": release,
        "reasoningRequestFingerprint": fingerprint,
        "reasoningRequestContractVersion": INDEPENDENT_REASONING_REQUEST_VERSION,
    }
    complete_dependency_validation = bool(events) and all(
        (event.payload or {}).get("candidateValidationReplay") is True
        and dict((event.payload or {}).get("validationPair") or {}).get("inputMode") == PAIRED_VALIDATION_INPUT_VERSION
        and dict((event.payload or {}).get("verifiedSourceSnapshot") or {}).get("snapshotId")
        and dict((event.payload or {}).get("verifiedSourceSnapshot") or {}).get("sourceFactCoverageComplete") is True
        for event in events
    )
    if complete_dependency_validation:
        from .validation_portfolio_input import read_validation_portfolio_input, read_validation_runtime_input
        packets = {}
        runtime_packets = {}
        for event in events:
            payload = event.payload or {}
            boundary = payload["verifiedSourceSnapshot"]
            packet = dict(payload.get("validationPortfolioContext") or {})
            account_id = str(boundary.get("accountId") or "")
            read_validation_portfolio_input(
                packet, account_id, boundary["snapshotId"], boundary["generatedAt"],
            )
            if packet.get("sha256") != payload["validationPair"].get("portfolioContextHash"):
                raise ValueError("Validation portfolio input fingerprint mismatch")
            if account_id in packets and packets[account_id] != packet:
                raise ValueError("Validation batch mixes different portfolio inputs")
            packets[account_id] = packet
            runtime_packet = payload.get("validationRuntimeContext")
            runtime_hash = payload["validationPair"].get("runtimeContextHash")
            if runtime_packet or runtime_hash:
                read_validation_runtime_input(runtime_packet or {}, account_id, boundary["snapshotId"],
                                              boundary["generatedAt"], payload["validationPair"].get("symbols") or [])
                if runtime_packet.get("sha256") != runtime_hash:
                    raise ValueError("Validation runtime input fingerprint mismatch")
                if account_id in runtime_packets and runtime_packets[account_id] != runtime_packet:
                    raise ValueError("Validation batch mixes different runtime inputs")
                runtime_packets[account_id] = runtime_packet
        context["validationPortfolioContexts"] = packets
        if runtime_packets:
            if set(runtime_packets) != set(packets):
                raise ValueError("Validation batch mixes frozen and independent runtime inputs")
            context["validationRuntimeContexts"] = runtime_packets
        # A bounded comparison prepares current dependency facts, rather than
        # claiming ownership of one market event's narrow field slots. Keep
        # original source facts/revisions as audit and native subjects bounded.
        context["validationInputMode"] = PAIRED_VALIDATION_INPUT_VERSION
        for key in ("requestedScopeFamilies", "requestedDependencyKeys"):
            context[key] = []
        for key in ("requestedScopeFamiliesBySymbol", "requestedDependencyKeysBySymbol", "changedFieldsBySymbol"):
            context[key] = {}
        context["eventFactBoundaryAuthoritative"] = False
        context["eventDependencyBoundaryAuthoritative"] = False
        authoritative_fact_boundary = False
        authoritative_dependency_boundary = False
    change_set = semantic_change_set(
        source_events=event_payloads,
        source_event_ids=[event.event_id for event in events],
        account_ids=account_ids,
        symbols=symbols,
        fact_types=fact_types,
        observed_at=source_observed_at,
        requested_at=requested_at,
        scope_families_by_symbol=context["requestedScopeFamiliesBySymbol"],
        dependency_keys_by_symbol=context["requestedDependencyKeysBySymbol"],
        changed_fields_by_symbol=context["changedFieldsBySymbol"],
        revision_vectors_by_symbol=context["revisionVectorsBySymbol"],
        authoritative_fact_boundary=authoritative_fact_boundary,
        authoritative_dependency_boundary=authoritative_dependency_boundary,
    )
    context["semanticChangeSet"] = change_set.to_dict()
    return IndependentReasoningRequest(
        request_id="reasoning-request:" + fingerprint[:32],
        deployment_id=str(deployment_id or ""),
        source_event_ids=tuple(event.event_id for event in events),
        source_events=event_payloads,
        account_ids=account_ids,
        symbols=symbols,
        fact_types=fact_types,
        trigger=",".join(context["triggers"]),
        source_observed_at=source_observed_at,
        requested_at=requested_at,
        scope_id=scope_id,
        input_fingerprint=fingerprint,
        release_manifest=release,
        context=context,
        supersedable=all(bool(scope.get("supersedable")) for scope in scopes),
    )
