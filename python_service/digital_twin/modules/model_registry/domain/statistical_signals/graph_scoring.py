"""Evaluate market-scoped hypothesis contracts over one immutable ABox.

The scorer owns empirical market conditions. Account position, mandate and
execution constraints remain in TypeDB, where a compact contract-specific
model evidence node is joined with those private facts.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Dict, Iterable, List, Mapping, Sequence, Tuple

from digital_twin.modules.model_registry.domain.hypothesis_catalog import hypothesis_family_definition
from digital_twin.modules.model_registry.domain.hypothesis_scoping import condition_scope_profile
from digital_twin.modules.reasoning.contracts import OntologyEntity, OntologyRelation, PortfolioOntology
from digital_twin.modules.model_registry.domain.ontology_rulebox_contracts import GraphInferenceRule, GraphRuleCondition
from digital_twin.modules.model_registry.domain.rule_claim_contract import ENTRY_WAIT_RULE_ID
from digital_twin.modules.market_data.contracts import TemporalFeatureSnapshot
from digital_twin.modules.model_registry.domain.statistical_signals.contracts import ModelHypothesisAssessment, ModelSignal, ModelSignalSnapshot, SignalEligibility
from digital_twin.modules.model_registry.domain.statistical_signals.registry import CURRENT_FLOW_SIGNAL_RELEASE_ID, DEFAULT_FLOW_SIGNAL_RELEASE_ID, DEFAULT_PRICE_SIGNAL_RELEASE_ID, default_statistical_model_registry, model_release, signal_hypothesis_family
from digital_twin.modules.model_registry.domain.statistical_signals.rule_contracts import rule_statistical_signal_contract
from digital_twin.modules.model_registry.domain.statistical_signals.measurements import condition_measurements, measurement_packet


MODEL_HYPOTHESIS_EVIDENCE_FIELDS = (
    "windowKey", "symbol", "observedAt", "startAt", "endAt", "sampleCount",
    "hasSufficientHistory", "validObservationRatio", "staleObservationCount",
    "pricePathFeatureVersion", "rawPriceObservationCount", "pricePathSampleCount", "excludedPriceObservationCount",
    "excludedPriceObservationReasons", "latestObservationUsable", "latestRawObservedAt", "maximumPriceGapMinutes",
    "startPrice", "currentPrice", "priceChangePct", "recentPriceChangePct",
    "drawdownFromPeakPct", "reboundFromTroughPct", "priceVelocityChangePct",
    "volumeRatioEnd", "tradeStrengthEnd", "bidAskImbalanceEnd", "riskEventCount",
    "supportEventCount", "currency", "provider",
)
MODEL_HYPOTHESIS_SCORER_VERSION = "abox-hypothesis-contract-scorer-v7-exact-measurements"


def _number(value: object):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _expected(value: object) -> object:
    if isinstance(value, Mapping):
        if value.get("field"):
            raise ValueError("field-relative policy belongs in TypeDB")
        if value.get("default") not in (None, "", [], {}):
            return value.get("default")
        if value.get("value") not in (None, "", [], {}):
            return value.get("value")
        return ""
    return value


def _equal(actual: object, expected: object) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return str(actual).strip().lower() == str(expected).strip().lower()
    actual_number = _number(actual)
    expected_number = _number(expected)
    if actual_number is not None and expected_number is not None:
        return actual_number == expected_number
    return actual == expected or str(actual) == str(expected)


def _value_matches(actual: object, operator: object, expected: object):
    """Return True, False or None when the value is unavailable."""

    if actual in (None, ""):
        # The scorer receives a complete immutable ABox projection. A missing
        # subject attribute is therefore a proven non-match, which also lets a
        # negated condition correctly establish absence.
        return False
    op = str(operator or "==").strip().lower()
    if op in {"exists", "present"}:
        return True
    if isinstance(expected, Mapping) and expected.get("field"):
        return None
    expected = _expected(expected)
    if expected in (None, "", [], {}):
        return True
    if isinstance(expected, (list, tuple, set)):
        outcomes = [_value_matches(actual, "==", item) for item in expected]
        if any(item is True for item in outcomes):
            return True
        return False if outcomes and all(item is False for item in outcomes) else None
    if isinstance(actual, (list, tuple, set)):
        outcomes = [_value_matches(item, op, expected) for item in actual]
        if any(item is True for item in outcomes):
            return True
        return False if outcomes and all(item is False for item in outcomes) else None
    if op in {"==", "eq", "in"}:
        return _equal(actual, expected)
    if op in {"!=", "ne"}:
        return not _equal(actual, expected)
    if op in {">", "gt", ">=", "gte", "<", "lt", "<=", "lte"}:
        actual_number = _number(actual)
        expected_number = _number(expected)
        if actual_number is None or expected_number is None:
            return None
        if op in {">", "gt"}:
            return actual_number > expected_number
        if op in {">=", "gte"}:
            return actual_number >= expected_number
        if op in {"<", "lt"}:
            return actual_number < expected_number
        return actual_number <= expected_number
    return None


def _filter_parts(key: object, expected: object) -> Tuple[str, str, object]:
    field = str(key or "")
    operator = "=="
    if field == "minValue":
        field, operator = "value", ">="
    elif field == "maxValue":
        field, operator = "value", "<="
    elif field.startswith("min") and len(field) > 3:
        field, operator = field[3].lower() + field[4:], ">="
    elif field.startswith("max") and len(field) > 3:
        field, operator = field[3].lower() + field[4:], "<="
    if isinstance(expected, Mapping) and expected.get("operator"):
        operator = str(expected.get("operator") or operator)
    return field, operator, expected


def _filters_match(properties: Mapping[str, object], filters: Mapping[str, object]):
    values = dict(properties or {})
    nested = values.get("properties")
    if isinstance(nested, Mapping):
        values.update(dict(nested))
    unknown = False
    for key, expected in dict(filters or {}).items():
        field, operator, raw_expected = _filter_parts(key, expected)
        verdict = _value_matches(values.get(field), operator, raw_expected)
        if verdict is False:
            return False
        if verdict is None:
            unknown = True
    return None if unknown else True


_MEASURED_OPERATORS = {">", ">=", "<", "<="}
_COVERAGE_PREDICATES = {"coverageRatio", "validObservationRatio", "staleObservationCount"}


def _numeric_failure(properties, filters):
    """Keep a failed numeric row only when its scope and quality predicates pass."""
    failed = False
    for key, expected in filters.items():
        field, operator, expected = _filter_parts(key, expected)
        outcome = _value_matches(properties.get(field), operator, expected)
        if outcome is True:
            continue
        if outcome is None or operator not in _MEASURED_OPERATORS or field in _COVERAGE_PREDICATES:
            return False
        failed = True
    return failed


def _relation_matches(
    subject: OntologyEntity,
    condition: GraphRuleCondition,
    entities: Mapping[str, OntologyEntity],
    relation_index: Mapping[Tuple[str, str, str], Sequence[OntologyRelation]],
    *,
    retain_failed_levels=False,
):
    relation_type = str(condition.relation_type or "").upper().strip()
    if not relation_type:
        return None, []
    direction = str(condition.direction or "out").lower()
    unknown = False
    failed_candidates = []
    for relation in sorted(relation_index.get((subject.entity_id, direction, relation_type), ()),
                           key=lambda row: (row.source, row.relation_type, row.target)):
        if direction == "in":
            target_id = relation.source
        else:
            target_id = relation.target
        target = entities.get(str(target_id or ""))
        if target is None:
            unknown = True
            continue
        if condition.target_kind and target.kind != condition.target_kind:
            continue
        # Data sufficiency predicates qualify a measurement; failing them is
        # unknown evidence, not a falsified market premise. First select the
        # authored window so an unrelated empty window cannot mask a non-match.
        filters = condition.target_property_filters or {}
        if target.kind == "temporal-window":
            if "windowKey" in filters and not _value_matches((target.properties or {}).get("windowKey"), "==", filters["windowKey"]):
                continue
            quality = {key: value for key, value in filters.items() if key in {
                "hasSufficientHistory", "coverageRatio", "validObservationRatio", "staleObservationCount",
                "pricePathFeatureVersion", "latestObservationUsable"}}
            if quality and _filters_match(target.properties or {}, quality) is not True:
                unknown = True
                continue
        if (target.kind == "relative-performance-observation"
                and filters.get("dataState") == "sufficient"
                and ((target.properties or {}).get("dataState") != "sufficient"
                     or (target.properties or {}).get("judgementEvidenceUsable") is False)):
            unknown = True
            continue
        target_verdict = _filters_match(
            target.properties or {},
            condition.target_property_filters or {},
        )
        relation_properties = dict(relation.properties or {})
        relation_properties.setdefault("weight", relation.weight)
        relation_verdict = _filters_match(
            relation_properties,
            condition.relation_property_filters or {},
        )
        evidence_id = "|".join((relation.source, relation.relation_type, relation.target))
        if target_verdict is False or relation_verdict is False:
            if (target_verdict is False and relation_verdict is True
                    and _numeric_failure(target.properties or {}, filters)):
                failed_candidates.append(evidence_id)
            continue
        if target_verdict is None or relation_verdict is None:
            unknown = True
            continue
        return True, [evidence_id]
    return (None if unknown else False), failed_candidates if not unknown and (
        retain_failed_levels or len(failed_candidates) == 1) else []


def _graph_match_index(graph: PortfolioOntology) -> Dict[str, object]:
    entities = {item.entity_id: item for item in graph.entities}
    relations: Dict[Tuple[str, str, str], List[OntologyRelation]] = defaultdict(list)
    for relation in graph.relations:
        relation_type = str(relation.relation_type or "").upper().strip()
        if not relation_type:
            continue
        relations[(relation.source, "out", relation_type)].append(relation)
        relations[(relation.target, "in", relation_type)].append(relation)
    return {"entities": entities, "relations": relations}


def evaluate_market_hypothesis_contract(
    graph: PortfolioOntology,
    subject: OntologyEntity,
    rule: GraphInferenceRule,
    match_index: Mapping[str, object] = None,
    market_conditions: Sequence[GraphRuleCondition] = None,
) -> Dict[str, object]:
    """Evaluate only the market-owned portion of one predictive rule."""

    index = match_index if match_index is not None else _graph_match_index(graph)
    entities = index.get("entities") or {}
    relation_index = index.get("relations") or {}
    properties = dict(subject.properties or {})
    properties.setdefault("symbol", str(properties.get("symbol") or "").upper())
    if market_conditions is None:
        market_conditions = tuple(
            condition
            for condition_index, condition in enumerate(rule.conditions or [])
            if str(
                condition_scope_profile(
                    condition.to_dict(),
                    condition_index,
                ).get("scope")
                or ""
            )
            == "market"
        )

    matched_ids: List[str] = []
    evidence_ids: List[str] = []
    unknown_ids: List[str] = []
    required_failures: List[str] = []
    any_matches: Dict[str, Tuple[str, List[str]]] = {}
    measurements_by_condition = {}
    failed_measurements = {}

    def verdict(condition: GraphRuleCondition):
        if condition.kind == "subject_property":
            return (
                _value_matches(
                    properties.get(condition.field),
                    condition.operator,
                    condition.value,
                ),
                [subject.entity_id + "#" + str(condition.field or "property")],
            )
        if condition.kind == "relation":
            return _relation_matches(subject, condition, entities, relation_index,
                retain_failed_levels=(rule.rule_id == ENTRY_WAIT_RULE_ID
                                      and condition.condition_id == "level-retest"))
        return None, []

    for condition in market_conditions:
        role = str(condition.role or "required").strip().lower()
        outcome, evidence = verdict(condition)
        condition_id = str(condition.condition_id or "condition")
        if outcome is True:
            measurements_by_condition[condition_id] = condition_measurements(
                subject, condition, evidence, index, _filter_parts)
        if role in {"any", "optional"}:
            if outcome is True:
                group = str(condition.evidence_group_key or condition_id)
                any_matches.setdefault(group, (condition_id, evidence))
            elif outcome is None:
                unknown_ids.append(condition_id)
            continue
        if role in {"not", "negative", "exclude"}:
            if outcome is True:
                required_failures.append("not:" + condition_id)
            elif outcome is None:
                unknown_ids.append(condition_id)
            else:
                matched_ids.append(condition_id)
            continue
        if outcome is True:
            matched_ids.append(condition_id)
            evidence_ids.extend(evidence)
        elif outcome is None:
            unknown_ids.append(condition_id)
        else:
            required_failures.append(condition_id)
            if evidence and (condition.kind == "relation" or condition.operator in _MEASURED_OPERATORS):
                failed_measurements[condition_id] = condition_measurements(
                    subject, condition, evidence, index, _filter_parts)

    minimum = max(1, int(rule.any_condition_min_count or 1))
    any_conditions = [
        item for item in market_conditions
        if str(item.role or "required").strip().lower() in {"any", "optional"}
    ]
    if any_conditions and len(any_matches) < minimum:
        required_failures.append("any-group:" + rule.rule_id)
    for condition_id, evidence in any_matches.values():
        matched_ids.append(condition_id)
        evidence_ids.extend(evidence)

    known_count = max(0, len(market_conditions) - len(set(unknown_ids)))
    coverage = known_count / max(1.0, float(len(market_conditions)))
    status = (
        "incomplete" if unknown_ids
        else "unmatched" if required_failures
        else "matched"
    )
    measurements = [row for cid in sorted(set(matched_ids))
                    for row in measurements_by_condition.get(cid, [])]
    return {
        "status": status,
        "ruleId": rule.rule_id,
        "marketConditionCount": len(market_conditions),
        "matchedConditionIds": sorted(set(matched_ids)),
        "unknownConditionIds": sorted(set(unknown_ids)),
        "failedConditionIds": sorted(set(required_failures)),
        "evidenceIds": sorted(set(evidence_ids))[:64],
        "sourceMeasurements": measurements,
        "unmatchedMeasurements": (measurements + [row for cid in sorted(failed_measurements)
                                                 for row in failed_measurements[cid]]
                                  if status == "unmatched" and failed_measurements else []),
        "coverageRatio": round(coverage, 8),
        "scorerVersion": MODEL_HYPOTHESIS_SCORER_VERSION,
    }


def _contract_eligibility(
    release,
    rows: Sequence[Mapping[str, object]],
    family_feature_snapshot_available: bool = True,
) -> SignalEligibility:
    coverage = min((float(item.get("coverageRatio") or 0) for item in rows), default=0.0)
    reasons = []
    if not rows:
        reasons.append("no-matched-hypothesis-contract")
    if not family_feature_snapshot_available:
        reasons.append("family-feature-snapshot-unavailable")
    if coverage < float(release.minimum_coverage_ratio or 0):
        reasons.append("minimum-contract-coverage-not-met")
    if release.status != "production":
        reasons.append("model-release-not-production")
    if release.validation_status not in {"calibrated", "validated-deterministic"}:
        reasons.append("model-release-validation-incomplete")
    if release.decision_eligibility not in {"eligible", "conditional"}:
        reasons.append("model-release-not-decision-eligible")
    return SignalEligibility.create(
        "ineligible" if reasons else "conditional",
        reasons,
        data_quality="insufficient" if reasons else "sufficient",
        validation_status=release.validation_status,
        decision_eligibility=release.decision_eligibility,
    )


def _copy_eligibility(eligibility: SignalEligibility) -> SignalEligibility:
    return SignalEligibility.create(
        eligibility.status,
        eligibility.reasons,
        data_quality=eligibility.data_quality,
        validation_status=eligibility.validation_status,
        decision_eligibility=eligibility.decision_eligibility,
    )


def score_graph_hypothesis_contracts(
    graph: PortfolioOntology,
    feature_snapshot: TemporalFeatureSnapshot,
    rules: Iterable[GraphInferenceRule],
    baseline_snapshots: Iterable[ModelSignalSnapshot] = (),
) -> Tuple[ModelSignalSnapshot, ...]:
    """Return release snapshots with exact matched hypothesis identities."""

    baseline = {
        (item.model_release_id, signal.subject_id, signal.signal_type): signal
        for item in baseline_snapshots or []
        for signal in item.signals
    }
    baseline_release_subjects = {
        (item.model_release_id, signal.subject_id)
        for item in baseline_snapshots or []
        for signal in item.signals
    }
    grouped: Dict[Tuple[str, str, str], List[Dict[str, object]]] = defaultdict(list)
    assessments_by_release: Dict[str, List[ModelHypothesisAssessment]] = defaultdict(list)
    stock_entities = [item for item in graph.entities if item.kind == "stock"]
    match_index = _graph_match_index(graph)
    predictive_contracts = []
    for rule in rules or []:
        if (
            not rule.enabled
            or rule.resolved_knowledge_basis.rule_kind != "predictive-hypothesis"
        ):
            continue
        contract = rule_statistical_signal_contract(rule)
        signal_types = list(contract.get("signalTypes") or [])
        release_ids = list(contract.get("releaseIds") or [])
        if not signal_types or not release_ids:
            continue
        market_conditions = tuple(
            condition
            for condition_index, condition in enumerate(rule.conditions or [])
            if str(
                condition_scope_profile(
                    condition.to_dict(),
                    condition_index,
                ).get("scope")
                or ""
            )
            == "market"
        )
        predictive_contracts.append((
            rule,
            str(release_ids[0]),
            str(signal_types[0]),
            market_conditions,
        ))
    for rule, release_id, signal_type, market_conditions in predictive_contracts:
        release = model_release(release_id)
        family_id = signal_hypothesis_family(signal_type)
        for subject in stock_entities:
            symbol = str((subject.properties or {}).get("symbol") or "").upper().strip()
            if not symbol:
                continue
            source_clock = None
            if release_id == CURRENT_FLOW_SIGNAL_RELEASE_ID:
                from .current_flow_evidence import current_flow_source_clock
                source_clock = current_flow_source_clock(subject, market_conditions, match_index, feature_snapshot.as_of)
            result = evaluate_market_hypothesis_contract(
                graph,
                subject,
                rule,
                match_index=match_index,
                market_conditions=market_conditions,
            )
            if source_clock is not None:
                result["sourceClock"] = source_clock
                if source_clock["reasons"]:
                    result.update(status="incomplete", coverageRatio=0,
                                  unknownConditionIds=source_clock["reasons"], failedConditionIds=[],
                                  matchedConditionIds=[], evidenceIds=[], sourceMeasurements=[])
            result_status = str(result.get("status") or "incomplete")
            assessment_status = {
                "matched": "supported",
                "unmatched": "not-supported",
                "incomplete": "untested",
            }.get(result_status, "untested")
            unmatched_rows = result.get("unmatchedMeasurements") or []
            if source_clock and source_clock.get("validUntil"):
                for row in unmatched_rows:
                    row["provenance"]["assessmentValidUntil"] = source_clock["validUntil"]
            family_features_available = bool(
                release_id not in {
                    DEFAULT_PRICE_SIGNAL_RELEASE_ID,
                    DEFAULT_FLOW_SIGNAL_RELEASE_ID,
                }
                or (release_id, symbol) in baseline_release_subjects
            )
            decision_eligibility = (
                release.decision_eligibility
                if assessment_status == "supported"
                and family_features_available
                and float(result.get("coverageRatio") or 0)
                >= float(release.minimum_coverage_ratio or 0)
                and release.status == "production"
                else "reference-only"
            )
            assessments_by_release[release_id].append(
                ModelHypothesisAssessment.create(
                    hypothesis_contract_id=rule.rule_id,
                    hypothesis_family_id=family_id,
                    model_release_id=release_id,
                    signal_type=signal_type,
                    subject_id=symbol,
                    status=assessment_status,
                    observed_at=feature_snapshot.as_of,
                    knowledge_cutoff_at=feature_snapshot.as_of,
                    source_feature_snapshot_id=feature_snapshot.snapshot_id,
                    coverage_ratio=result.get("coverageRatio"),
                    matched_condition_ids=result.get("matchedConditionIds") or [],
                    failed_condition_ids=result.get("failedConditionIds") or [],
                    unknown_condition_ids=result.get("unknownConditionIds") or [],
                    evidence_ids=result.get("evidenceIds") or [],
                    decision_eligibility=decision_eligibility,
                    scorer_version=result.get("scorerVersion"),
                    unmatched_measurements=measurement_packet(
                        rule.rule_id, symbol, release_id, feature_snapshot.snapshot_id,
                        feature_snapshot.as_of, unmatched_rows,
                    ) if assessment_status == "not-supported" and unmatched_rows else None,
                )
            )
            if result.get("status") == "matched":
                grouped[(release_id, symbol, signal_type)].append(result)

    signals_by_release: Dict[str, List[ModelSignal]] = defaultdict(list)
    for key, rows in sorted(grouped.items()):
        release_id, symbol, signal_type = key
        release = model_release(release_id)
        base = baseline.get(key)
        requires_family_features = release_id in {
            DEFAULT_PRICE_SIGNAL_RELEASE_ID,
            DEFAULT_FLOW_SIGNAL_RELEASE_ID,
        }
        eligibility = (
            _copy_eligibility(base.eligibility)
            if base
            else _contract_eligibility(
                release,
                rows,
                family_feature_snapshot_available=(
                    not requires_family_features
                    or (release_id, symbol) in baseline_release_subjects
                ),
            )
        )
        contract_ids = tuple(sorted({str(item.get("ruleId") or "") for item in rows if item.get("ruleId")}))
        coverage = min((float(item.get("coverageRatio") or 0) for item in rows), default=0.0)
        family_id = signal_hypothesis_family(signal_type)
        family = hypothesis_family_definition(family_id)
        evidence_ids = sorted({
            str(evidence_id)
            for item in rows
            for evidence_id in item.get("evidenceIds") or []
            if str(evidence_id or "")
        })[:64]
        contract_features = {
            "scorerVersion": MODEL_HYPOTHESIS_SCORER_VERSION,
            "contractMatched": True,
            "hypothesisContractCount": len(contract_ids),
            "hypothesisContractIds": list(contract_ids),
            "contractMatches": [
                {
                    "ruleId": item.get("ruleId"),
                    **({"sourceValidity": {k: item["sourceClock"][k] for k in
                       ("observedAt", "sourceAgeSeconds", "maxAgeMinutes", "validUntil")}}
                       if item.get("sourceClock") else {}),
                    "marketConditionCount": item.get("marketConditionCount"),
                    "matchedConditionIds": list(item.get("matchedConditionIds") or [])[:24],
                    "evidenceIds": list(item.get("evidenceIds") or [])[:24],
                    "coverageRatio": item.get("coverageRatio"),
                    "sourceMeasurements": measurement_packet(
                        item["ruleId"], symbol, release_id, feature_snapshot.snapshot_id,
                        feature_snapshot.as_of, item.get("sourceMeasurements") or []),
                }
                for item in rows[:24]
            ],
            "evidenceIds": evidence_ids,
            "measurementBasis": "measured-features" if base else "condition-coverage",
            "empiricalSampleCount": base.sample_count if base else 0,
            "conditionEvidenceCount": len(evidence_ids),
        }
        source_windows = []
        for evidence_id in evidence_ids:
            parts = evidence_id.split("|")
            if len(parts) != 3 or parts[1] != "HAS_TEMPORAL_WINDOW":
                continue
            entity = match_index["entities"].get(parts[2])
            if entity is None:
                continue
            properties = dict(entity.properties or {})
            source_windows.append({
                **{field: properties[field] for field in MODEL_HYPOTHESIS_EVIDENCE_FIELDS if field in properties},
                "evidenceId": evidence_id, "sourceFeatureSnapshotId": feature_snapshot.snapshot_id,
                "symbol": symbol, "knowledgeCutoffAt": feature_snapshot.as_of,
            })
        contract_features["sourceTemporalWindows"] = source_windows[:8]
        if base:
            contract_features["familyScore"] = base.score
            contract_features["familyConfidence"] = base.confidence
            contract_features["familyInputFeatures"] = dict(base.input_features or {})
        clocks = [r["sourceClock"] for r in rows if r.get("sourceClock")]
        clock = max(clocks, key=lambda c: c["sourceAgeSeconds"]) if clocks else {}
        if clocks:
            contract_features["measurementBasis"] = "current-source-observation"
            contract_features["independentSourceSampleCount"] = 1
        signal_score = base.score if base else coverage
        signal_confidence = min(
            1.0,
            coverage * (base.confidence if base else 1.0),
        )
        signals_by_release[release_id].append(ModelSignal.create(
            signal_type=signal_type,
            signal_family=release.model_family,
            subject_id=symbol,
            horizon=base.horizon if base else (family.default_horizon if family else "CURRENT"),
            polarity="risk" if signal_type.endswith("risk") else "support",
            # Contract satisfaction and empirical signal strength are separate
            # dimensions. TypeDB receives both and may promote only a strong,
            # eligible match instead of treating every exact match as 1.0.
            score=signal_score,
            confidence=signal_confidence,
            observed_at=base.observed_at if base else clock.get("observedAt", feature_snapshot.as_of),
            source_feature_snapshot_id=feature_snapshot.snapshot_id,
            feature_set_version=feature_snapshot.feature_set_version,
            model_release_id=release_id,
            sample_count=base.sample_count if base else 0,
            coverage_ratio=min(coverage, base.coverage_ratio) if base else coverage,
            eligibility=eligibility,
            input_features=contract_features,
            contract_matched=True,
            market_session=base.market_session if base else clock.get("marketSession", ""),
            source_age_seconds=base.source_age_seconds if base else clock.get("sourceAgeSeconds"),
            freshness_compatible=base.freshness_compatible if base else True,
            probability=base.probability if base else None,
            probability_lower=base.probability_lower if base else None,
            probability_upper=base.probability_upper if base else None,
            hypothesis_family_id=family_id,
            hypothesis_contract_ids=contract_ids,
            outcome_metric=family.outcome_metric if family else "",
            knowledge_cutoff_at=feature_snapshot.as_of,
            uncertainty_status=base.uncertainty_status if base else "condition-only-not-empirically-validated",
        ))

    # Preserve price/flow diagnostics even when no exact hypothesis contract
    # matched. They remain visible reference signals but cannot satisfy a
    # TypeDB rule because no contract evidence node is projected for them.
    for base in baseline.values():
        key = (base.model_release_id, base.subject_id, base.signal_type)
        if key not in grouped:
            signals_by_release[base.model_release_id].append(base)

    snapshots = []
    subjects = feature_snapshot.symbols or tuple(sorted({
        str((item.properties or {}).get("symbol") or "").upper().strip()
        for item in stock_entities
        if str((item.properties or {}).get("symbol") or "").strip()
    }))
    for release in default_statistical_model_registry():
        snapshots.append(ModelSignalSnapshot.create(
            account_id=feature_snapshot.account_id,
            as_of=feature_snapshot.as_of,
            source_feature_snapshot_id=feature_snapshot.snapshot_id,
            feature_set_version=feature_snapshot.feature_set_version,
            model_release_id=release.release_id,
            signals=signals_by_release.get(release.release_id) or [],
            subjects=subjects,
            assessments=assessments_by_release.get(release.release_id) or [],
        ))
    return tuple(snapshots)
