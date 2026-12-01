"""Immutable statistical-signal packets at the ontology input boundary."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
from typing import Dict, Iterable, Mapping, Optional, Tuple


MODEL_SIGNAL_CONTRACT_VERSION = "statistical-model-signal-v4"
MODEL_SIGNAL_BUNDLE_CONTRACT_VERSION = "statistical-model-signal-bundle-v4"
SIGNAL_ELIGIBILITY_CONTRACT_VERSION = "statistical-signal-eligibility-v1"
MODEL_HYPOTHESIS_ASSESSMENT_CONTRACT_VERSION = "model-hypothesis-assessment-v1"


def signal_strength_floor(band):
    return {"strong": 0.70, "moderate": 0.40, "weak": 0.0}.get(band)


def _text(value: object) -> str:
    return " ".join(str(value or "").strip().split())


def _float(value: object, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(fallback)


def _bounded(value: object, minimum: float = 0.0, maximum: float = 1.0) -> float:
    return max(minimum, min(maximum, _float(value)))


def _canonical(value: object) -> object:
    if isinstance(value, Mapping):
        return {
            str(key): _canonical(item)
            for key, item in sorted(value.items(), key=lambda item: str(item[0]))
        }
    if isinstance(value, (list, tuple, set)):
        rows = [_canonical(item) for item in value]
        return sorted(
            rows,
            key=lambda item: json.dumps(
                item,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ),
        )
    if isinstance(value, float):
        return round(value, 8)
    return value


def payload_hash(value: object) -> str:
    encoded = json.dumps(
        _canonical(value),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _unique_text(values: Iterable[object], limit: int = 32) -> Tuple[str, ...]:
    result = []
    seen = set()
    for raw in values or []:
        value = _text(raw)
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            result.append(value)
        if len(result) >= max(1, int(limit or 1)):
            break
    return tuple(result)


@dataclass(frozen=True)
class SignalEligibility:
    status: str
    reasons: Tuple[str, ...] = ()
    data_quality: str = "unknown"
    validation_status: str = "replay-required"
    decision_eligibility: str = "reference-only"
    contract_version: str = SIGNAL_ELIGIBILITY_CONTRACT_VERSION

    @classmethod
    def create(
        cls,
        status: object,
        reasons: Iterable[object] = (),
        data_quality: object = "unknown",
        validation_status: object = "replay-required",
        decision_eligibility: object = "reference-only",
    ) -> "SignalEligibility":
        normalized = _text(status).lower() or "ineligible"
        if normalized not in {"eligible", "conditional", "ineligible", "reference-only"}:
            normalized = "ineligible"
        decision = _text(decision_eligibility).lower() or "reference-only"
        if decision not in {"eligible", "conditional", "reference-only"}:
            decision = "reference-only"
        return cls(
            status=normalized,
            reasons=_unique_text(reasons),
            data_quality=_text(data_quality).lower() or "unknown",
            validation_status=_text(validation_status).lower() or "replay-required",
            decision_eligibility=decision,
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            "contractVersion": self.contract_version,
            "status": self.status,
            "reasons": list(self.reasons),
            "dataQuality": self.data_quality,
            "validationStatus": self.validation_status,
            "decisionEligibility": self.decision_eligibility,
        }


@dataclass(frozen=True)
class ModelSignal:
    signal_id: str
    signal_type: str
    signal_family: str
    subject_id: str
    horizon: str
    polarity: str
    score: float
    strength_band: str
    confidence: float
    observed_at: str
    source_feature_snapshot_id: str
    feature_set_version: str
    model_release_id: str
    sample_count: int
    coverage_ratio: float
    eligibility: SignalEligibility
    input_features: Dict[str, object] = field(default_factory=dict)
    contract_matched: bool = False
    market_session: str = ""
    source_age_seconds: Optional[int] = None
    freshness_compatible: bool = True
    probability: Optional[float] = None
    probability_lower: Optional[float] = None
    probability_upper: Optional[float] = None
    hypothesis_family_id: str = ""
    hypothesis_contract_ids: Tuple[str, ...] = field(default_factory=tuple)
    outcome_metric: str = ""
    knowledge_cutoff_at: str = ""
    uncertainty_status: str = "uncalibrated"
    material_hash: str = ""
    contract_version: str = MODEL_SIGNAL_CONTRACT_VERSION

    @classmethod
    def create(
        cls,
        signal_type: object,
        signal_family: object,
        subject_id: object,
        horizon: object,
        polarity: object,
        score: object,
        confidence: object,
        observed_at: object,
        source_feature_snapshot_id: object,
        feature_set_version: object,
        model_release_id: object,
        sample_count: object,
        coverage_ratio: object,
        eligibility: SignalEligibility,
        input_features: Mapping[str, object] = None,
        contract_matched: object = False,
        market_session: object = "",
        source_age_seconds: object = None,
        freshness_compatible: object = True,
        probability: object = None,
        probability_lower: object = None,
        probability_upper: object = None,
        hypothesis_family_id: object = "",
        hypothesis_contract_ids: Iterable[object] = (),
        outcome_metric: object = "",
        knowledge_cutoff_at: object = "",
        uncertainty_status: object = "uncalibrated",
    ) -> "ModelSignal":
        normalized_probability = None
        if probability not in (None, ""):
            normalized_probability = _bounded(probability)
        normalized_lower = None if probability_lower in (None, "") else _bounded(probability_lower)
        normalized_upper = None if probability_upper in (None, "") else _bounded(probability_upper)
        if normalized_lower is not None and normalized_upper is not None and normalized_lower > normalized_upper:
            raise ValueError("Model signal probability interval is inverted")
        normalized_contract_ids = tuple(sorted({
            _text(value)
            for value in hypothesis_contract_ids or []
            if _text(value)
        }))
        normalized_source_age = None
        if source_age_seconds not in (None, ""):
            try:
                normalized_source_age = max(0, int(float(source_age_seconds)))
            except (TypeError, ValueError):
                normalized_source_age = None
        material = {
            "contractVersion": MODEL_SIGNAL_CONTRACT_VERSION,
            "signalType": _text(signal_type).lower(),
            "signalFamily": _text(signal_family).lower(),
            "subjectId": _text(subject_id).upper(),
            "horizon": _text(horizon).upper(),
            "polarity": _text(polarity).lower() or "context",
            "score": round(_bounded(score), 8),
            "confidence": round(_bounded(confidence), 8),
            "observedAt": _text(observed_at),
            "featureSetVersion": _text(feature_set_version),
            "modelReleaseId": _text(model_release_id),
            "sampleCount": max(0, int(_float(sample_count))),
            "coverageRatio": round(_bounded(coverage_ratio), 8),
            "eligibility": eligibility.to_dict(),
            "inputFeatures": _canonical(dict(input_features or {})),
            "contractMatched": bool(contract_matched),
            "marketSession": _text(market_session).lower(),
            "sourceAgeSeconds": normalized_source_age,
            "freshnessCompatible": bool(freshness_compatible),
            "probability": normalized_probability,
            "probabilityLower": normalized_lower,
            "probabilityUpper": normalized_upper,
            "hypothesisFamilyId": _text(hypothesis_family_id),
            "hypothesisContractIds": list(normalized_contract_ids),
            "outcomeMetric": _text(outcome_metric),
            "knowledgeCutoffAt": _text(knowledge_cutoff_at) or _text(observed_at),
            "uncertaintyStatus": _text(uncertainty_status).lower() or "uncalibrated",
        }
        digest = payload_hash(material)
        strength_band = (
            "strong" if float(material["score"]) >= signal_strength_floor("strong")
            else "moderate" if float(material["score"]) >= signal_strength_floor("moderate")
            else "weak"
        )
        return cls(
            signal_id="model-signal:" + digest[:32],
            signal_type=str(material["signalType"]),
            signal_family=str(material["signalFamily"]),
            subject_id=str(material["subjectId"]),
            horizon=str(material["horizon"]),
            polarity=str(material["polarity"]),
            score=float(material["score"]),
            strength_band=strength_band,
            confidence=float(material["confidence"]),
            observed_at=str(material["observedAt"]),
            source_feature_snapshot_id=_text(source_feature_snapshot_id),
            feature_set_version=str(material["featureSetVersion"]),
            model_release_id=str(material["modelReleaseId"]),
            sample_count=int(material["sampleCount"]),
            coverage_ratio=float(material["coverageRatio"]),
            eligibility=eligibility,
            input_features=dict(material["inputFeatures"]),
            contract_matched=bool(material["contractMatched"]),
            market_session=str(material["marketSession"]),
            source_age_seconds=normalized_source_age,
            freshness_compatible=bool(material["freshnessCompatible"]),
            probability=normalized_probability,
            probability_lower=normalized_lower,
            probability_upper=normalized_upper,
            hypothesis_family_id=str(material["hypothesisFamilyId"]),
            hypothesis_contract_ids=normalized_contract_ids,
            outcome_metric=str(material["outcomeMetric"]),
            knowledge_cutoff_at=str(material["knowledgeCutoffAt"]),
            uncertainty_status=str(material["uncertaintyStatus"]),
            material_hash=digest,
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            "contractVersion": self.contract_version,
            "signalId": self.signal_id,
            "signalType": self.signal_type,
            "signalFamily": self.signal_family,
            "subjectId": self.subject_id,
            "horizon": self.horizon,
            "polarity": self.polarity,
            "score": self.score,
            "strengthBand": self.strength_band,
            "probability": self.probability,
            "probabilityLower": self.probability_lower,
            "probabilityUpper": self.probability_upper,
            "hypothesisFamilyId": self.hypothesis_family_id,
            "hypothesisContractIds": list(self.hypothesis_contract_ids),
            "outcomeMetric": self.outcome_metric,
            "knowledgeCutoffAt": self.knowledge_cutoff_at,
            "uncertaintyStatus": self.uncertainty_status,
            "confidence": self.confidence,
            "observedAt": self.observed_at,
            "sourceFeatureSnapshotId": self.source_feature_snapshot_id,
            "featureSetVersion": self.feature_set_version,
            "modelReleaseId": self.model_release_id,
            "sampleCount": self.sample_count,
            "coverageRatio": self.coverage_ratio,
            "eligibility": self.eligibility.to_dict(),
            "inputFeatures": dict(self.input_features),
            "contractMatched": self.contract_matched,
            "marketSession": self.market_session,
            "sourceAgeSeconds": self.source_age_seconds,
            "freshnessCompatible": self.freshness_compatible,
            "materialHash": self.material_hash,
        }


@dataclass(frozen=True)
class ModelHypothesisAssessment:
    """Point-in-time result of testing one predictive contract.

    ``not-supported`` deliberately does not mean that a market hypothesis was
    disproved. It only records that the contract conditions were not satisfied
    at this cutoff. Only ``supported`` assessments may create exact TypeDB
    model-evidence nodes.
    """

    assessment_id: str
    hypothesis_contract_id: str
    hypothesis_family_id: str
    model_release_id: str
    signal_type: str
    subject_id: str
    status: str
    observed_at: str
    knowledge_cutoff_at: str
    source_feature_snapshot_id: str
    coverage_ratio: float
    matched_condition_ids: Tuple[str, ...] = ()
    failed_condition_ids: Tuple[str, ...] = ()
    unknown_condition_ids: Tuple[str, ...] = ()
    evidence_ids: Tuple[str, ...] = ()
    decision_eligibility: str = "reference-only"
    scorer_version: str = ""
    material_hash: str = ""
    contract_version: str = MODEL_HYPOTHESIS_ASSESSMENT_CONTRACT_VERSION
    unmatched_measurements: Dict[str, object] = field(default_factory=dict, repr=False)

    @classmethod
    def create(
        cls,
        hypothesis_contract_id: object,
        hypothesis_family_id: object,
        model_release_id: object,
        signal_type: object,
        subject_id: object,
        status: object,
        observed_at: object,
        knowledge_cutoff_at: object,
        source_feature_snapshot_id: object,
        coverage_ratio: object,
        matched_condition_ids: Iterable[object] = (),
        failed_condition_ids: Iterable[object] = (),
        unknown_condition_ids: Iterable[object] = (),
        evidence_ids: Iterable[object] = (),
        decision_eligibility: object = "reference-only",
        scorer_version: object = "",
        unmatched_measurements: Optional[Dict[str, object]] = None,
    ) -> "ModelHypothesisAssessment":
        normalized_status = _text(status).lower() or "untested"
        if normalized_status not in {"supported", "not-supported", "untested"}:
            normalized_status = "untested"
        normalized_eligibility = _text(decision_eligibility).lower() or "reference-only"
        if normalized_status != "supported":
            normalized_eligibility = "reference-only"
        elif normalized_eligibility not in {"eligible", "conditional", "reference-only"}:
            normalized_eligibility = "reference-only"
        material = {
            "contractVersion": MODEL_HYPOTHESIS_ASSESSMENT_CONTRACT_VERSION,
            "hypothesisContractId": _text(hypothesis_contract_id),
            "hypothesisFamilyId": _text(hypothesis_family_id),
            "modelReleaseId": _text(model_release_id),
            "signalType": _text(signal_type).lower(),
            "subjectId": _text(subject_id).upper(),
            "status": normalized_status,
            "observedAt": _text(observed_at),
            "knowledgeCutoffAt": _text(knowledge_cutoff_at) or _text(observed_at),
            "sourceFeatureSnapshotId": _text(source_feature_snapshot_id),
            "coverageRatio": round(_bounded(coverage_ratio), 8),
            "matchedConditionIds": list(_unique_text(matched_condition_ids, 64)),
            "failedConditionIds": list(_unique_text(failed_condition_ids, 64)),
            "unknownConditionIds": list(_unique_text(unknown_condition_ids, 64)),
            "evidenceIds": list(_unique_text(evidence_ids, 64)),
            "decisionEligibility": normalized_eligibility,
            "scorerVersion": _text(scorer_version),
        }
        packet = deepcopy(unmatched_measurements) if normalized_status == "not-supported" else None
        if packet:
            material["unmatchedMeasurements"] = packet
        digest = payload_hash(material)
        return cls(
            assessment_id="model-hypothesis-assessment:" + digest[:32],
            hypothesis_contract_id=str(material["hypothesisContractId"]),
            hypothesis_family_id=str(material["hypothesisFamilyId"]),
            model_release_id=str(material["modelReleaseId"]),
            signal_type=str(material["signalType"]),
            subject_id=str(material["subjectId"]),
            status=str(material["status"]),
            observed_at=str(material["observedAt"]),
            knowledge_cutoff_at=str(material["knowledgeCutoffAt"]),
            source_feature_snapshot_id=str(material["sourceFeatureSnapshotId"]),
            coverage_ratio=float(material["coverageRatio"]),
            matched_condition_ids=tuple(material["matchedConditionIds"]),
            failed_condition_ids=tuple(material["failedConditionIds"]),
            unknown_condition_ids=tuple(material["unknownConditionIds"]),
            evidence_ids=tuple(material["evidenceIds"]),
            decision_eligibility=str(material["decisionEligibility"]),
            scorer_version=str(material["scorerVersion"]),
            material_hash=digest,
            unmatched_measurements=packet or {},
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            "contractVersion": self.contract_version,
            "assessmentId": self.assessment_id,
            "hypothesisContractId": self.hypothesis_contract_id,
            "hypothesisFamilyId": self.hypothesis_family_id,
            "modelReleaseId": self.model_release_id,
            "signalType": self.signal_type,
            "subjectId": self.subject_id,
            "status": self.status,
            "observedAt": self.observed_at,
            "knowledgeCutoffAt": self.knowledge_cutoff_at,
            "sourceFeatureSnapshotId": self.source_feature_snapshot_id,
            "coverageRatio": self.coverage_ratio,
            "matchedConditionIds": list(self.matched_condition_ids),
            "failedConditionIds": list(self.failed_condition_ids),
            "unknownConditionIds": list(self.unknown_condition_ids),
            "evidenceIds": list(self.evidence_ids),
            "decisionEligibility": self.decision_eligibility,
            "scorerVersion": self.scorer_version,
            "materialHash": self.material_hash,
            **({"unmatchedMeasurements": deepcopy(self.unmatched_measurements)} if self.unmatched_measurements else {}),
        }


@dataclass(frozen=True)
class ModelSignalSnapshot:
    snapshot_id: str
    account_id: str
    as_of: str
    source_feature_snapshot_id: str
    feature_set_version: str
    model_release_id: str
    subjects: Tuple[str, ...]
    signals: Tuple[ModelSignal, ...]
    assessments: Tuple[ModelHypothesisAssessment, ...]
    material_hash: str
    shared_material_hash: str
    contract_version: str = MODEL_SIGNAL_CONTRACT_VERSION

    @classmethod
    def create(
        cls,
        account_id: object,
        as_of: object,
        source_feature_snapshot_id: object,
        feature_set_version: object,
        model_release_id: object,
        signals: Iterable[ModelSignal],
        subjects: Iterable[object] = (),
        assessments: Iterable[ModelHypothesisAssessment] = (),
    ) -> "ModelSignalSnapshot":
        rows = tuple(sorted(
            [item for item in signals or [] if isinstance(item, ModelSignal)],
            key=lambda item: (item.subject_id, item.signal_type, item.horizon, item.signal_id),
        ))
        assessment_rows = tuple(sorted(
            [item for item in assessments or [] if isinstance(item, ModelHypothesisAssessment)],
            key=lambda item: (
                item.subject_id,
                item.hypothesis_family_id,
                item.hypothesis_contract_id,
                item.assessment_id,
            ),
        ))
        normalized_subjects = tuple(sorted({
            _text(item).upper()
            for item in [
                *list(subjects or []),
                *(signal.subject_id for signal in rows),
                *(assessment.subject_id for assessment in assessment_rows),
            ]
            if _text(item)
        }))
        material = {
            "contractVersion": MODEL_SIGNAL_CONTRACT_VERSION,
            "modelReleaseId": _text(model_release_id),
            "featureSetVersion": _text(feature_set_version),
            "subjects": list(normalized_subjects),
            "signals": [item.material_hash for item in rows],
            "assessments": [item.material_hash for item in assessment_rows],
        }
        shared_digest = payload_hash(material)
        digest = payload_hash({
            "accountId": _text(account_id),
            "sharedMaterialHash": shared_digest,
        })
        return cls(
            snapshot_id="model-signal-snapshot:" + digest[:32],
            account_id=_text(account_id),
            as_of=_text(as_of),
            source_feature_snapshot_id=_text(source_feature_snapshot_id),
            feature_set_version=_text(feature_set_version),
            model_release_id=_text(model_release_id),
            subjects=normalized_subjects,
            signals=rows,
            assessments=assessment_rows,
            material_hash=digest,
            shared_material_hash=shared_digest,
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            "contractVersion": self.contract_version,
            "snapshotId": self.snapshot_id,
            "accountId": self.account_id,
            "asOf": self.as_of,
            "sourceFeatureSnapshotId": self.source_feature_snapshot_id,
            "featureSetVersion": self.feature_set_version,
            "modelReleaseId": self.model_release_id,
            "signalCount": len(self.signals),
            "assessmentCount": len(self.assessments),
            "subjects": list(self.subjects),
            "signals": [item.to_dict() for item in self.signals],
            "assessments": [item.to_dict() for item in self.assessments],
            "materialHash": self.material_hash,
            "sharedMaterialHash": self.shared_material_hash,
        }


@dataclass(frozen=True)
class ModelSignalBundle:
    """One immutable read packet composed from independently stored releases."""

    bundle_id: str
    account_id: str
    as_of: str
    source_feature_snapshot_id: str
    feature_set_version: str
    model_release_ids: Tuple[str, ...]
    subjects: Tuple[str, ...]
    snapshots: Tuple[ModelSignalSnapshot, ...]
    signals: Tuple[ModelSignal, ...]
    assessments: Tuple[ModelHypothesisAssessment, ...]
    material_hash: str
    contract_version: str = MODEL_SIGNAL_BUNDLE_CONTRACT_VERSION

    @classmethod
    def create(
        cls,
        account_id: object,
        as_of: object,
        source_feature_snapshot_id: object,
        feature_set_version: object,
        snapshots: Iterable[ModelSignalSnapshot],
    ) -> "ModelSignalBundle":
        snapshot_rows = tuple(sorted(
            [item for item in snapshots or [] if isinstance(item, ModelSignalSnapshot)],
            key=lambda item: (item.model_release_id, item.snapshot_id),
        ))
        signal_rows = tuple(sorted(
            [signal for snapshot in snapshot_rows for signal in snapshot.signals],
            key=lambda item: (
                item.subject_id,
                item.model_release_id,
                item.signal_type,
                item.horizon,
                item.signal_id,
            ),
        ))
        assessment_rows = tuple(sorted(
            [assessment for snapshot in snapshot_rows for assessment in snapshot.assessments],
            key=lambda item: (
                item.subject_id,
                item.model_release_id,
                item.hypothesis_family_id,
                item.hypothesis_contract_id,
            ),
        ))
        release_ids = tuple(sorted({item.model_release_id for item in snapshot_rows if item.model_release_id}))
        subjects = tuple(sorted({
            item
            for snapshot in snapshot_rows
            for item in snapshot.subjects
            if item
        }))
        material = {
            "contractVersion": MODEL_SIGNAL_BUNDLE_CONTRACT_VERSION,
            "accountId": _text(account_id),
            "sourceFeatureSnapshotId": _text(source_feature_snapshot_id),
            "featureSetVersion": _text(feature_set_version),
            "modelReleaseIds": list(release_ids),
            "subjects": list(subjects),
            "snapshotMaterialHashes": [item.material_hash for item in snapshot_rows],
        }
        digest = payload_hash(material)
        return cls(
            bundle_id="model-signal-bundle:" + digest[:32],
            account_id=_text(account_id),
            as_of=_text(as_of),
            source_feature_snapshot_id=_text(source_feature_snapshot_id),
            feature_set_version=_text(feature_set_version),
            model_release_ids=release_ids,
            subjects=subjects,
            snapshots=snapshot_rows,
            signals=signal_rows,
            assessments=assessment_rows,
            material_hash=digest,
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            "contractVersion": self.contract_version,
            "bundleId": self.bundle_id,
            "accountId": self.account_id,
            "asOf": self.as_of,
            "sourceFeatureSnapshotId": self.source_feature_snapshot_id,
            "featureSetVersion": self.feature_set_version,
            "modelReleaseIds": list(self.model_release_ids),
            "modelReleaseCount": len(self.model_release_ids),
            "signalCount": len(self.signals),
            "assessmentCount": len(self.assessments),
            "subjects": list(self.subjects),
            "signals": [item.to_dict() for item in self.signals],
            "assessments": [item.to_dict() for item in self.assessments],
            "snapshots": [item.to_dict() for item in self.snapshots],
            "materialHash": self.material_hash,
            "sharedMaterialHash": self.material_hash,
        }
