"""Graph-proven notification contract for reference-only market observations."""

from __future__ import annotations

import hashlib
import json
from typing import Dict, Iterable, List, Mapping

from digital_twin.modules.model_registry.contracts import has_material_delta, relation_lifecycle_transition_contract, rule_notification_intent
from digital_twin.modules.decisions.contracts import is_graph_backed_relation_context
from digital_twin.modules.notifications.domain.follow_up_transition_evidence import follow_up_transition_evidence
from digital_twin.modules.notifications.domain.relation_change import relation_change_evidence, relation_change_snapshot
from digital_twin.modules.notifications.domain.management_observation import management_observation_contract, management_only_observation_requested
from digital_twin.modules.notifications.domain.rule_delivery_comparison import rule_delivery_comparison
from digital_twin.modules.notifications.domain.rule_context_event import native_context_rule_ids
from digital_twin.modules.notifications.domain.rule_entry_wait_event import entry_wait_observation


CONTEXT_OBSERVATION_NOTIFICATION_VERSION = "typedb-context-observation-notification-v2"
CONTEXT_OBSERVATION_DECISION_MODE = "typedb-context-observation"
CONTEXT_OBSERVATION_DELIVERY_VERSION = "typedb-context-observation-delivery-v6"
TYPEDB_AI_HANDOFF_OBSERVATION_VERSION = "typedb-ai-handoff-observation-v2"
REVIEW_OBSERVATION_NOTIFICATION_VERSION = "typedb-review-observation-notification-v3"
REVIEW_OBSERVATION_DECISION_MODE = "typedb-review-observation"
REVIEW_OBSERVATION_DELIVERY_VERSION = "typedb-review-observation-delivery-v7"

DELIVERY_POLICY_BLOCKING_DECISIONS = {
    "baseline",
    "cooldown",
    "in-flight",
    "unchanged-inference",
}


def _mapping(value: object) -> Dict[str, object]:
    return dict(value or {}) if isinstance(value, Mapping) else {}


def _text(value: object) -> str:
    return str(value or "").strip()


def _delivery_policy_block_reason(payload: Mapping[str, object], *, predecision_cadence_is_binding=True) -> str:
    cadence = _mapping(payload.get("preDecisionDeliveryCadence")) or _mapping(
        _mapping(payload.get("metadata")).get("preDecisionDeliveryCadence")
    )
    if predecision_cadence_is_binding and cadence and cadence.get("eligible") is False:
        minutes = _text(cadence.get("minutes"))
        return (
            "같은 종목의 추론 알림 간격"
            + (" " + minutes + "분" if minutes else "")
            + "이 지나지 않아 AI 해석은 웹 이력에만 저장합니다."
        )
    decision = _text(payload.get("cooldownDecision")).lower()
    if payload.get("cooldownSuppressed") is True or decision in DELIVERY_POLICY_BLOCKING_DECISIONS:
        return _text(payload.get("cooldownReason")) or (
            "같은 상태의 재알림 간격이 지나지 않아 웹 이력에만 저장합니다."
        )
    return ""


def _relation_context(value: object) -> Dict[str, object]:
    payload = _mapping(value)
    relation = _mapping(payload.get("ontologyRelationContext"))
    if relation:
        return relation
    metadata = _mapping(payload.get("metadata"))
    relation = _mapping(metadata.get("ontologyRelationContext"))
    if relation:
        return relation
    if payload.get("graphStoreInference") or payload.get("graphStoreUsed"):
        return payload
    return {}


def _reasoning_delivery_trigger(value: object) -> Dict[str, object]:
    payload = _mapping(value)
    trigger = _mapping(payload.get("reasoningDeliveryTrigger"))
    if not trigger:
        trigger = _mapping(_mapping(payload.get("metadata")).get("reasoningDeliveryTrigger"))
    return trigger


def _material_review_lifecycle_transition(value: object) -> Dict[str, object]:
    payload = _mapping(value)
    transition = _mapping(payload.get("relationLifecycleTransition"))
    relation = _relation_context(payload)
    if not transition:
        transition = relation_lifecycle_transition_contract(relation)
    if not transition or not bool(transition.get("material") or transition.get("deliverable")):
        return {}
    current_state = _text(transition.get("currentState")).lower()
    evidence_delta = _mapping(transition.get("evidenceDelta"))
    if current_state in {"observed", "invalidated", "expired"} or has_material_delta(evidence_delta) or transition.get("changeCategory") == "data-availability":
        return transition
    return {}


def _rule_rows(relation: Mapping[str, object]) -> Iterable[Dict[str, object]]:
    graph = _mapping(relation.get("graphStoreInference"))
    for group in (
        relation.get("activeRules"),
        relation.get("matchedRules"),
        relation.get("referenceRules"),
        graph.get("relations"),
        graph.get("traces"),
    ):
        for item in group or []:
            if isinstance(item, Mapping):
                yield dict(item)


def _rule_id(row: Mapping[str, object]) -> str:
    return _text(row.get("ruleId") or row.get("rule_id") or row.get("sourceRuleId"))


def _hypothesis_rows(relation: Mapping[str, object]) -> Iterable[Dict[str, object]]:
    brain = _mapping(relation.get("investmentBrain"))
    hypothesis_set = _mapping(relation.get("hypothesisSet")) or _mapping(
        brain.get("hypothesisSet")
    )
    for item in hypothesis_set.get("hypotheses") or []:
        if isinstance(item, Mapping):
            yield dict(item)


def typedb_ai_handoff_relation_set(
    relation: Mapping[str, object], hypothesis_ids: Iterable[object]
) -> List[Dict[str, object]]:
    """Return every verified TypeDB relation that supports the handoff candidates.

    This is deliberately a set projection, not a winner selection.  The AI may
    compare hypotheses later, but the deterministic TypeDB stage must preserve
    all graph-authored relations that explain those candidates.
    """

    candidate_ids = {_text(value) for value in hypothesis_ids or [] if _text(value)}
    supporting_rule_ids = set()
    for hypothesis in _hypothesis_rows(relation):
        hypothesis_id = _text(hypothesis.get("hypothesisId") or hypothesis.get("hypothesis_id"))
        if hypothesis_id not in candidate_ids:
            continue
        for value in hypothesis.get("supportingRuleIds") or hypothesis.get("supporting_rule_ids") or []:
            if _text(value):
                supporting_rule_ids.add(_text(value))

    decision = _mapping(relation.get("decision"))
    envelope = _mapping(relation.get("actionEnvelope")) or _mapping(
        decision.get("actionEnvelope")
    )
    assessments = _mapping(relation.get("assessmentBundle"))
    opinion = _mapping(assessments.get("investmentOpinion"))
    for container, keys in (
        (envelope, ("drivingRuleIds", "supportRuleIds")),
        (opinion, ("ruleIds",)),
    ):
        for key in keys:
            for value in container.get(key) or []:
                if _text(value):
                    supporting_rule_ids.add(_text(value))

    rows_by_id: Dict[str, Dict[str, object]] = {}
    fallback_rows: Dict[str, Dict[str, object]] = {}
    for row in _rule_rows(relation):
        rule_id = _rule_id(row)
        if not rule_id or row.get("matched") is False:
            continue
        rows_by_id.setdefault(rule_id, row)
        basis = _mapping(row.get("knowledgeBasis") or row.get("knowledge_basis"))
        rule_kind = _text(
            basis.get("ruleKind")
            or basis.get("rule_kind")
            or row.get("ruleKind")
            or row.get("rule_kind")
        ).lower()
        requires_hypothesis = _text(
            basis.get("requiresHypothesis")
            if "requiresHypothesis" in basis
            else basis.get("requires_hypothesis")
        ).lower() in {"1", "true", "yes", "on"}
        if (
            not _explicit_false(row, basis)
            and (
                rule_kind in {"predictive", "predictive-hypothesis"}
                or requires_hypothesis
            )
        ):
            fallback_rows.setdefault(rule_id, row)

    selected_ids = sorted(rule_id for rule_id in supporting_rule_ids if rule_id in rows_by_id)
    if not selected_ids:
        selected_ids = sorted(fallback_rows)
    return [rows_by_id[rule_id] for rule_id in selected_ids]


def typedb_ai_handoff_relation_set_fingerprint(
    relation_ids: Iterable[object],
    hypothesis_ids: Iterable[object],
    inference_generation_id: object,
) -> str:
    material = {
        "hypothesisIds": sorted({_text(value) for value in hypothesis_ids or [] if _text(value)}),
        "inferenceGenerationId": _text(inference_generation_id),
        "relationIds": sorted({_text(value) for value in relation_ids or [] if _text(value)}),
    }
    return hashlib.sha256(
        json.dumps(material, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _explicit_false(row: Mapping[str, object], basis: Mapping[str, object]) -> bool:
    for container in (basis, row):
        if "requiresHypothesis" in container:
            value = container.get("requiresHypothesis")
        elif "requires_hypothesis" in container:
            value = container.get("requires_hypothesis")
        else:
            continue
        if value is False or value == 0:
            return True
        return _text(value).lower() in {"0", "false", "no", "off", "disabled"}
    return False


def typedb_context_observation_contract(value: object) -> Dict[str, object]:
    """Return a delivery contract only when the selected TypeDB rule proves it.

    Metadata flags alone are intentionally insufficient. The selected rule must
    carry the explicit ontology knowledge basis that makes it reference-only.
    """

    payload = _mapping(value)
    relation = _relation_context(payload)
    if not is_graph_backed_relation_context(relation):
        return {}
    stage_observation = _mapping(payload.get("typedbAiHandoffObservation"))
    if stage_observation:
        subject_case = _mapping(payload.get("investmentSubjectDecisionCase"))
        # Production uses the compact subject projection, where the candidate
        # identity and hypothesis ids live at the subject root. Historical and
        # test payloads may still carry the full nested candidate snapshot.
        candidate = _mapping(subject_case.get("candidateSet")) or subject_case
        synthesis = _mapping(subject_case.get("synthesis"))
        subject_case_id = _text(
            payload.get("investmentSubjectDecisionCaseId")
            or subject_case.get("subjectCaseId")
        )
        generation_id = _text(
            subject_case.get("inferenceGenerationId")
            or synthesis.get("inference_generation_id")
            or synthesis.get("inferenceGenerationId")
        )
        candidate_fingerprint = _text(
            candidate.get("fingerprint")
            or candidate.get("candidateFingerprint")
            or subject_case.get("candidateFingerprint")
        )
        hypothesis_ids = [
            _text(item)
            for item in stage_observation.get("hypothesisIds") or []
            if _text(item)
        ]
        candidate_hypothesis_ids = {
            _text(item)
            for key in (
                "executionEligibleHypothesisIds",
                "eligibleHypothesisIds",
                "referenceHypothesisIds",
                "execution_eligible_hypothesis_ids",
                "eligible_hypothesis_ids",
                "reference_hypothesis_ids",
            )
            for item in candidate.get(key) or []
            if _text(item)
        }
        graph = _mapping(relation.get("graphStoreInference"))
        relation_generation_id = _text(
            relation.get("inferenceGenerationId")
            or graph.get("inferenceGenerationId")
        )
        relation_rows = typedb_ai_handoff_relation_set(relation, hypothesis_ids)
        relation_ids = [_rule_id(row) for row in relation_rows if _rule_id(row)]
        marker_relation_ids = sorted({
            _text(item)
            for item in stage_observation.get("relationIds") or []
            if _text(item)
        })
        relation_set_fingerprint = typedb_ai_handoff_relation_set_fingerprint(
            relation_ids,
            hypothesis_ids,
            generation_id,
        )
        identity_matches = bool(
            _text(stage_observation.get("status")).lower() == "eligible"
            and subject_case_id
            and subject_case_id == _text(stage_observation.get("subjectCaseId"))
            and generation_id
            and generation_id == _text(stage_observation.get("inferenceGenerationId"))
            and candidate_fingerprint
            and candidate_fingerprint == _text(stage_observation.get("candidateFingerprint"))
            and set(hypothesis_ids) == candidate_hypothesis_ids
            and relation_ids
            and sorted(relation_ids) == marker_relation_ids
            and relation_set_fingerprint == _text(stage_observation.get("relationSetFingerprint"))
            and (not relation_generation_id or relation_generation_id == generation_id)
        )
        if not identity_matches:
            return {}
        subject = _mapping(relation.get("subject"))
        facts = _mapping(relation.get("facts"))
        relation_summaries = [{
            "relationId": _rule_id(row),
            "label": _text(
                row.get("label") or row.get("ruleLabel") or row.get("targetLabel")
            ),
            "decisionEffect": _text(row.get("decisionEffect") or row.get("decision_effect")),
            "evidenceRole": _text(row.get("evidenceRole") or row.get("evidence_role")),
            "candidateAction": _text(row.get("candidateAction") or row.get("candidate_action")).upper(),
        } for row in relation_rows]
        return {
            "schemaVersion": TYPEDB_AI_HANDOFF_OBSERVATION_VERSION,
            "status": "eligible",
            "decisionMode": CONTEXT_OBSERVATION_DECISION_MODE,
            "messageClass": "typedb-ai-handoff-stage-change",
            "ruleKind": "ai-handoff-stage-observation",
            "decisionEligibility": "stage-observation",
            "requiresHypothesis": True,
            "requiresAiJudgement": False,
            "requiresAiNarrative": False,
            "action": "NO_ACTION",
            "validationState": "typedb-stage-verified",
            "symbol": _text(subject.get("symbol") or facts.get("symbol")).upper(),
            "market": _text(subject.get("market") or facts.get("market")).upper(),
            "hypothesisIds": hypothesis_ids,
            "relationIds": relation_ids,
            "relations": relation_summaries,
            "relationSetFingerprint": relation_set_fingerprint,
            "subjectCaseId": subject_case_id,
            "candidateFingerprint": candidate_fingerprint,
            "graphSource": _text(relation.get("source")),
            "graphStore": _text(relation.get("graphStore") or graph.get("graphStore")),
            "sourceAboxSnapshotId": _text(
                relation.get("sourceAboxSnapshotId")
                or graph.get("sourceAboxSnapshotId")
                or subject_case.get("sourceAboxSnapshotId")
            ),
            "inferenceGenerationId": generation_id,
            "aiHandoffPending": stage_observation.get("independent") is not True,
        }
    if management_only_observation_requested(payload):
        management = management_observation_contract(payload)
        if not management:
            return {}  # A broken policy proof cannot fall back to a generic notice.
        return {"schemaVersion": CONTEXT_OBSERVATION_NOTIFICATION_VERSION, "status": "eligible",
                "decisionMode": CONTEXT_OBSERVATION_DECISION_MODE, **management}
    wait = entry_wait_observation(relation)
    wait_synthesis = _mapping(payload.get("v2DecisionSynthesis"))
    wait_case = _mapping(payload.get("investmentSubjectDecisionCase"))
    eligible = (wait_synthesis.get("eligible_hypothesis_ids") or wait_synthesis.get("eligibleHypothesisIds")
                or wait_case.get("eligibleHypothesisIds"))
    candidate = _text(wait_synthesis.get("graph_candidate_action") or wait_synthesis.get("graphCandidateAction")).upper()
    if wait and not eligible and candidate in {"", "NO_ACTION"}:
        return {"schemaVersion": CONTEXT_OBSERVATION_NOTIFICATION_VERSION, "status": "eligible",
                "decisionMode": CONTEXT_OBSERVATION_DECISION_MODE, "messageClass": "typedb-entry-wait-observation",
                "ruleKind": "entry-review-deferral", "decisionEligibility": "condition-observation",
                "requiresHypothesis": False, "requiresAiJudgement": False, "requiresAiNarrative": False,
                "action": "NO_ACTION", "validationState": "typedb-purpose-verified",
                "accountId": wait["accountId"], "worldId": wait["worldId"],
                "symbol": wait["symbol"], "market": (relation.get("subject") or {}).get("market"),
                "relationIds": [wait["ruleId"]], "sourceAboxSnapshotId": wait["sourceAboxSnapshotId"],
                "inferenceGenerationId": wait["inferenceGenerationId"]}
    context_rule_ids = native_context_rule_ids(relation)
    if context_rule_ids and not any(_hypothesis_rows(relation)):
        subject = _mapping(relation.get('subject'))
        return {'schemaVersion': CONTEXT_OBSERVATION_NOTIFICATION_VERSION, 'status': 'eligible',
                'decisionMode': CONTEXT_OBSERVATION_DECISION_MODE,
                'messageClass': 'typedb-context-rule-observation', 'ruleKind': 'context-observation',
                'decisionEligibility': 'reference-only', 'requiresHypothesis': False,
                'requiresAiJudgement': False, 'requiresAiNarrative': False, 'action': 'NO_ACTION',
                'validationState': 'typedb-context-verified', 'symbol': subject.get('symbol'),
                'market': subject.get('market'), 'relationIds': context_rule_ids,
                'sourceAboxSnapshotId': relation['sourceAboxSnapshotId'],
                'inferenceGenerationId': relation['inferenceGenerationId']}
    # Purpose-bound notices can describe a constraint or a registered outcome
    # without inventing a market hypothesis. Publication authority is unchanged.
    publication = _mapping(payload.get("typedbObservationPublication")) or _mapping(payload.get("decisionPublication"))
    if publication.get("outcomeKind") == "OBSERVATION":
        current = relation_change_snapshot(payload)
        purpose_rule_ids = {intent["ruleId"] for row in current["hypotheses"] + current["rules"]
                            for intent in [rule_notification_intent(row.get("claimContract"))] if intent}
        # Recognizing this message contract must not depend on novelty. The
        # locked receipt check must still run after another worker delivered it.
        if current["proofIdentityVerified"] and (purpose_rule_ids or current["outcomeTracking"]):
            return {"schemaVersion": CONTEXT_OBSERVATION_NOTIFICATION_VERSION, "status": "eligible",
                    "decisionMode": CONTEXT_OBSERVATION_DECISION_MODE, "messageClass": "rule-purpose-observation",
                    "ruleKind": "purpose-bound-observation", "decisionEligibility": "purpose-observation",
                    "requiresHypothesis": False, "requiresAiJudgement": False, "requiresAiNarrative": False,
                    "action": "NO_ACTION", "validationState": "typedb-purpose-verified",
                    **{key: current[key] for key in ("symbol", "market", "sourceAboxSnapshotId", "inferenceGenerationId")},
                    "relationIds": sorted(purpose_rule_ids)}
    lifecycle_transition = relation_lifecycle_transition_contract(relation)
    if (
        relation.get("relationLifecycleOnly") is True
        and lifecycle_transition
        and bool(lifecycle_transition.get("material") or lifecycle_transition.get("deliverable"))
    ):
        subject = _mapping(relation.get("subject"))
        facts = _mapping(relation.get("facts"))
        graph = _mapping(relation.get("graphStoreInference"))
        return {
            "schemaVersion": CONTEXT_OBSERVATION_NOTIFICATION_VERSION,
            "status": "eligible",
            "decisionMode": CONTEXT_OBSERVATION_DECISION_MODE,
            "messageClass": "typedb-relation-lifecycle-change",
            "selectedRuleId": "",
            "selectedLifecycleKey": lifecycle_transition.get("lifecycleKey"),
            "selectedRuleLabel": lifecycle_transition.get("changeLabel"),
            "ruleKind": "relation-lifecycle-observation",
            "decisionEligibility": "reference-only",
            "requiresHypothesis": False,
            "requiresAiJudgement": False,
            "requiresAiNarrative": True,
            "action": "NO_ACTION",
            "validationState": "lifecycle-observation",
            "symbol": _text(subject.get("symbol") or facts.get("symbol")).upper(),
            "market": _text(subject.get("market") or facts.get("market")).upper(),
            "graphSource": _text(relation.get("source")),
            "graphStore": _text(relation.get("graphStore") or graph.get("graphStore")),
            "sourceAboxSnapshotId": _text(
                relation.get("sourceAboxSnapshotId") or graph.get("sourceAboxSnapshotId")
            ),
            "inferenceGenerationId": _text(
                relation.get("inferenceGenerationId") or graph.get("inferenceGenerationId")
            ),
            "relationLifecycleTransition": lifecycle_transition,
        }
    decision = _mapping(relation.get("decision"))
    envelope = _mapping(relation.get("actionEnvelope")) or _mapping(decision.get("actionEnvelope"))
    synthesis = _mapping(payload.get("v2DecisionSynthesis"))
    selected_rule_id = _text(
        decision.get("selectedRuleId")
        or envelope.get("selectedRuleId")
        or synthesis.get("selected_rule_id")
        or synthesis.get("selectedRuleId")
    )
    if not selected_rule_id:
        return {}

    selected_row: Dict[str, object] = {}
    for row in _rule_rows(relation):
        rule_id = _text(row.get("ruleId") or row.get("rule_id") or row.get("sourceRuleId"))
        if rule_id != selected_rule_id:
            continue
        basis = _mapping(row.get("knowledgeBasis") or row.get("knowledge_basis"))
        rule_kind = _text(
            basis.get("ruleKind")
            or basis.get("rule_kind")
            or row.get("ruleKind")
            or row.get("rule_kind")
        ).lower()
        eligibility = _text(
            basis.get("decisionEligibility")
            or basis.get("decision_eligibility")
            or row.get("decisionEligibility")
            or row.get("decision_eligibility")
        ).lower()
        if (
            rule_kind == "context-observation"
            and eligibility == "reference-only"
            and _explicit_false(row, basis)
        ):
            selected_row = row
            break
    if not selected_row:
        return {}

    subject = _mapping(relation.get("subject"))
    facts = _mapping(relation.get("facts"))
    graph = _mapping(relation.get("graphStoreInference"))
    return {
        "schemaVersion": CONTEXT_OBSERVATION_NOTIFICATION_VERSION,
        "status": "eligible",
        "decisionMode": CONTEXT_OBSERVATION_DECISION_MODE,
        "messageClass": "informational-market-state-change",
        "selectedRuleId": selected_rule_id,
        "selectedRuleLabel": _text(
            selected_row.get("label")
            or selected_row.get("ruleLabel")
            or selected_row.get("targetLabel")
            or decision.get("label")
        ),
        "ruleKind": "context-observation",
        "decisionEligibility": "reference-only",
        "requiresHypothesis": False,
        "requiresAiJudgement": False,
        "requiresAiNarrative": True,
        "action": "NO_ACTION",
        "validationState": "reference-only",
        "symbol": _text(subject.get("symbol") or facts.get("symbol")).upper(),
        "market": _text(subject.get("market") or facts.get("market")).upper(),
        "graphSource": _text(relation.get("source")),
        "graphStore": _text(relation.get("graphStore") or graph.get("graphStore")),
        "knowledgeOwner": _text(
            _mapping(selected_row.get("knowledgeBasis")).get("owner")
        ),
        "theoryFamily": _text(
            _mapping(selected_row.get("knowledgeBasis")).get("theoryFamily")
        ),
        "sourceAboxSnapshotId": _text(
            relation.get("sourceAboxSnapshotId") or graph.get("sourceAboxSnapshotId")
        ),
        "inferenceGenerationId": _text(
            relation.get("inferenceGenerationId") or graph.get("inferenceGenerationId")
        ),
    }


def is_typedb_context_observation_notification(value: object) -> bool:
    return bool(typedb_context_observation_contract(value))


def typedb_review_observation_contract(value: object) -> Dict[str, object]:
    """Return an actionless contract for TypeDB hypotheses that cannot act alone.

    A risk, constraint, or still-unqualified predictive hypothesis can be
    useful enough for an AI explanation, but it may not manufacture
    HOLD/BUY/SELL. Execution-qualified ``originate`` syntheses remain on the
    investment-judgement path; shadow qualification stays review-only.
    """

    payload = _mapping(value)
    relation = _relation_context(payload)
    if not is_graph_backed_relation_context(relation):
        return {}
    synthesis = _mapping(payload.get("v2DecisionSynthesis"))
    if not synthesis:
        synthesis = _mapping(_mapping(payload.get("metadata")).get("v2DecisionSynthesis"))
    action_authority = _text(
        synthesis.get("action_authority") or synthesis.get("actionAuthority")
    ).lower()
    disposition_code = _text(
        synthesis.get("disposition_code") or synthesis.get("dispositionCode")
    ).upper()
    execution_eligible_hypothesis_ids = [
        _text(item)
        for item in (
            synthesis.get("execution_eligible_hypothesis_ids")
            or synthesis.get("executionEligibleHypothesisIds")
            or []
        )
        if _text(item)
    ]
    reference_hypothesis_ids = [
        _text(item)
        for item in (
            synthesis.get("reference_hypothesis_ids")
            or synthesis.get("referenceHypothesisIds")
            or []
        )
        if _text(item)
    ]
    eligible_hypothesis_ids = [
        _text(item)
        for item in (
            synthesis.get("eligible_hypothesis_ids")
            or synthesis.get("eligibleHypothesisIds")
            or []
        )
        if _text(item)
    ]
    qualification_pending = bool(
        action_authority == "originate"
        and disposition_code == "HYPOTHESIS_QUALIFICATION_PENDING"
        and not execution_eligible_hypothesis_ids
    )
    research_only = bool(
        disposition_code == "HYPOTHESIS_RESEARCH_ONLY"
        and (eligible_hypothesis_ids or reference_hypothesis_ids)
        and not execution_eligible_hypothesis_ids
    )
    if action_authority not in {"modify", "observe"} and not qualification_pending:
        return {}
    review_hypothesis_ids = list(dict.fromkeys([
        *eligible_hypothesis_ids,
        *reference_hypothesis_ids,
    ]))
    if not review_hypothesis_ids:
        return {}
    relation_rows = typedb_ai_handoff_relation_set(relation, review_hypothesis_ids)
    relation_ids = [_rule_id(row) for row in relation_rows if _rule_id(row)]
    if not relation_ids or (not research_only and not eligible_hypothesis_ids):
        return {}
    subject = _mapping(relation.get("subject"))
    facts = _mapping(relation.get("facts"))
    lifecycle_transition = relation_lifecycle_transition_contract(relation)
    return {
        "schemaVersion": REVIEW_OBSERVATION_NOTIFICATION_VERSION,
        "status": "eligible",
        "decisionMode": REVIEW_OBSERVATION_DECISION_MODE,
        "messageClass": (
            "typedb-hypothesis-qualification-review"
            if qualification_pending
            else "typedb-hypothesis-research-review"
            if research_only
            else "typedb-risk-or-constraint-review"
        ),
        "relationIds": relation_ids,
        "relations": [{
            "relationId": _rule_id(row),
            "label": _text(
                row.get("label") or row.get("ruleLabel") or row.get("targetLabel")
            ),
            "decisionEffect": _text(row.get("decisionEffect") or row.get("decision_effect")),
            "evidenceRole": _text(row.get("evidenceRole") or row.get("evidence_role")),
            "candidateAction": _text(row.get("candidateAction") or row.get("candidate_action")).upper(),
        } for row in relation_rows],
        "ruleKind": "review-observation",
        "decisionEligibility": "review-only",
        "requiresHypothesis": True,
        "requiresAiJudgement": False,
        "requiresAiNarrative": True,
        "actionAuthority": action_authority,
        "action": "NO_ACTION",
        "validationState": (
            "qualification-pending" if qualification_pending else "review-only"
        ),
        "symbol": _text(subject.get("symbol") or facts.get("symbol")).upper(),
        "market": _text(subject.get("market") or facts.get("market")).upper(),
        "eligibleHypothesisIds": eligible_hypothesis_ids,
        "executionEligibleHypothesisIds": execution_eligible_hypothesis_ids,
        "referenceHypothesisIds": reference_hypothesis_ids,
        "reviewHypothesisIds": review_hypothesis_ids,
        "qualificationPending": qualification_pending,
        "researchOnly": research_only,
        "dispositionCode": disposition_code,
        "relationLifecycleTransition": lifecycle_transition,
        "graphSource": _text(relation.get("source")),
        "graphStore": _text(relation.get("graphStore")),
    }


def typedb_narrative_only_contract(value: object) -> Dict[str, object]:
    return typedb_context_observation_contract(value) or typedb_review_observation_contract(value)


def context_observation_evidence_presentation(value: object) -> Dict[str, object]:
    """Build concrete customer facts for the selected reference-only rule."""

    payload = _mapping(value)
    contract = typedb_context_observation_contract(payload)
    if not contract:
        return {}
    selected_rule_id = _text(contract.get("selectedRuleId"))
    if not any(term in selected_rule_id.lower() for term in ("disclosure", "issuer-ir", "earnings")):
        return {}
    brief = _mapping(payload.get("notificationAiDecisionBrief"))
    if not brief:
        audit = _mapping(payload.get("notificationAiExecutionAudit"))
        brief = _mapping(audit.get("decisionBrief"))
    evidence = _mapping(brief.get("evidence"))
    candidates: List[Dict[str, object]] = []
    disclosure = _mapping(evidence.get("disclosure"))
    if disclosure:
        candidates.append(disclosure)
    for item in evidence.get("researchEvidence") or []:
        if isinstance(item, Mapping):
            candidates.append(dict(item))
    for item in payload.get("researchEvidence") or []:
        if isinstance(item, Mapping):
            candidates.append(dict(item))

    def eligible(item: Mapping[str, object]) -> bool:
        kind = _text(item.get("kind") or item.get("eventType")).lower()
        is_disclosure = bool(
            "disclosure" in kind
            or "filing" in kind
            or _text(item.get("officialDocumentState")).lower()
            == "document-verified"
        )
        decision_eligible = bool(
            item.get("investmentJudgmentEligible") is True
            or _text(item.get("evidenceEligibilityState")).lower() == "eligible"
        )
        return bool(
            is_disclosure
            and item.get("documentVerified") is True
            and item.get("analysisReady") is True
            and _text(item.get("documentHash"))
            and decision_eligible
        )

    rows = [item for item in candidates if eligible(item)]
    if not rows:
        return {}
    rows.sort(
        key=lambda item: _text(
            item.get("sourceAsOf")
            or item.get("publishedAt")
            or item.get("receiptDate")
            or item.get("observedAt")
        ),
        reverse=True,
    )
    item = rows[0]
    item_kind = _text(item.get("kind") or item.get("eventType")).lower()
    is_issuer_ir = item_kind == "issuer-ir"
    analysis = _mapping(item.get("disclosureAnalysis"))
    confirmed_facts = [
        _text(entry)
        for entry in analysis.get("confirmedFacts") or []
        if _text(entry)
    ][:3]
    watch_items = [
        _text(entry)
        for entry in analysis.get("watchItems") or []
        if _text(entry)
    ][:3]
    summary = _text(
        analysis.get("impactSummary")
        or analysis.get("summary")
        or item.get("summary")
    )
    return {
        "kind": "issuer-ir" if is_issuer_ir else "disclosure",
        "evidenceId": _text(item.get("evidenceId") or item.get("id")),
        "title": _text(item.get("reportName") or item.get("title") or ("기업 IR 원문" if is_issuer_ir else "공시 원문")),
        "source": _text(item.get("sourcePublisher") or item.get("source") or ("기업 공식 IR" if is_issuer_ir else "공시 원문")),
        "receiptDate": _text(
            item.get("receiptDate")
            or item.get("publishedAt")
            or item.get("sourceAsOf")
        ),
        "sourceRevision": _text(item.get("sourceRevision")),
        "url": _text(item.get("url") or item.get("sourceUrl")),
        "summary": summary,
        "confirmedFacts": confirmed_facts,
        "watchItems": watch_items,
        "documentVerified": True,
        "analysisReady": True,
    }


def context_observation_delivery_decision(value: object) -> Dict[str, object]:
    """Push a verified RuleBox relation transition; raw ticks only start reasoning."""

    payload = _mapping(value)
    contract = typedb_context_observation_contract(payload)
    if not contract:
        return {}
    publication = _mapping(payload.get("typedbObservationPublication")) or _mapping(
        payload.get("decisionPublication")
    )
    outcome = _text(publication.get("outcomeKind")).upper()
    insight = _mapping(payload.get("ontologyInsight"))
    semantic = _mapping(insight.get("semanticComponents"))
    material_source_keys = sorted({
        _text(item)
        for item in (
            semantic.get("materialSourceEventKeys")
            or insight.get("materialSourceEventKeys")
            or payload.get("materialSourceEventKeys")
            or []
        )
        if _text(item)
    })
    verified_follow_ups = follow_up_transition_evidence(payload)
    relation = _relation_context(payload)
    notification_intent_rule_ids = sorted({
        _text(row.get("ruleId") or row.get("rule_id") or row.get("sourceRuleId"))
        for row in _rule_rows(relation)
        if _text(row.get("ruleId") or row.get("rule_id") or row.get("sourceRuleId"))
        and _text(_mapping(row.get("knowledgeBasis") or row.get("knowledge_basis")).get("owner"))
        == "notification-policy"
        and row.get("matched") is not False
    })
    verified_evidence = context_observation_evidence_presentation(payload)
    lifecycle_transition = relation_lifecycle_transition_contract(relation)
    reasoning_trigger = _reasoning_delivery_trigger(payload)
    saved = _mapping(payload.get("relationChangeEvidence"))
    # Publication reads the same scoped successful receipt as final admission.
    # Re-read under the send lock later, since another job may deliver meanwhile.
    receipt_loaded = "ruleNotificationReceiptBaseline" in payload
    baseline = payload["ruleNotificationReceiptBaseline"] if receipt_loaded else (
        saved.get("previous") or payload.get("rulePolicyReceiptBaseline"))
    comparison = rule_delivery_comparison(payload, baseline, stage="publication",
                                         require_recovery_receipt=receipt_loaded or bool(saved))
    relation_change = comparison["relationChangeEvidence"]
    authorization_sources = ["typedb-relation-transition"] if relation_change["eligible"] else []

    decision = {
        "version": CONTEXT_OBSERVATION_DELIVERY_VERSION,
        "decision": "suppress",
        "reason": relation_change["reason"],
        "suppressionReason": "context_observation_web_history",
        "pushValueClass": "web-only-context-observation",
        "publicationOutcome": outcome,
        "relationIds": list(contract.get("relationIds") or []),
        "authorizationSources": authorization_sources,
        "materialSourceEventCount": len(material_source_keys),
        "verifiedFollowUpTransitionCount": len(verified_follow_ups),
        "notificationIntentRuleIds": notification_intent_rule_ids,
        "verifiedEvidenceId": _text(verified_evidence.get("evidenceId")),
        "reasoningDeliveryTrigger": reasoning_trigger,
        "relationLifecycleTransition": lifecycle_transition,
        "stageObservation": contract.get("decisionEligibility") == "stage-observation",
        "relationTransitionIds": [item["transitionId"] for item in relation_change["transitions"]],
        "customerEventIds": [item["eventId"] for item in relation_change["customerEvents"]],
        "historyOnlyEventIds": [item["eventId"] for item in relation_change.get("historyOnlyEvents") or []],
        "notificationPurposes": sorted({item["purpose"] for item in relation_change["customerEvents"]}),
        "comparisonVersion": comparison["ruleNotificationComparison"]["version"],
        "baselineSource": comparison["ruleNotificationComparison"]["baselineSource"],
        "sourceRecheckRequired": any(row.get("sourceRecheckRequired") for row in relation_change["suppressedTransitions"]),
    }
    if not relation_change["eligible"] and relation_change.get("historyOnlyEvents"):
        decision["suppressionReason"] = relation_change["nonDeliveryReasonCode"]
    if decision["stageObservation"]:
        decision.pop("selectedRuleId", None)
    if outcome != "OBSERVATION":
        decision.update({
            "reason": "검증된 참고 관찰 발행물이 없어 투자 푸시로 보내지 않습니다.",
            "suppressionReason": "missing_context_observation_publication",
        })
        return decision
    # Receipt-bound changes reach admission before binding cooldown is decided.
    delivery_policy_block_reason = _delivery_policy_block_reason(
        payload, predecision_cadence_is_binding=(
            contract.get("decisionEligibility") != "management-policy"
            and not any(event.get("purpose") == "entry-wait" for event in relation_change["customerEvents"])
        ))
    if delivery_policy_block_reason:
        decision.update({
            "reason": delivery_policy_block_reason,
            "suppressionReason": "context_observation_delivery_cooldown",
        })
        return decision
    if authorization_sources:
        stage_observation = contract.get("decisionEligibility") == "stage-observation"
        decision.update({
            "decision": "send",
            "reason": ("자료 상태 변화: " if relation_change["transitions"] and not relation_change["customerEvents"]
                       and all(row.get("changeCategory") == "data-availability" for row in relation_change["transitions"])
                       else "규칙 근거 확인: ") + relation_change["reason"],
            "suppressionReason": "",
            "pushValueClass": (
                "material-typedb-stage-observation"
                if stage_observation
                else "material-context-observation"
            ),
        })
    return decision


def review_observation_delivery_decision(value: object) -> Dict[str, object]:
    """Deliver a grounded AI insight without granting trade execution authority."""

    payload = _mapping(value)
    contract = typedb_review_observation_contract(payload)
    if not contract:
        return {}
    publication = _mapping(payload.get("decisionPublication"))
    outcome = _text(publication.get("outcomeKind")).upper()
    relation_transition = _mapping(payload.get("decisionTransition")) or _mapping(
        _mapping(payload.get("ontologyRelationDiff")).get("decisionTransition")
    )
    lifecycle_transition = _material_review_lifecycle_transition(payload)
    reasoning_trigger = _reasoning_delivery_trigger(payload)
    insight = _mapping(payload.get("ontologyInsight"))
    semantic = _mapping(insight.get("semanticComponents"))
    material_source_keys = sorted({
        _text(item)
        for item in (
            semantic.get("materialSourceEventKeys")
            or insight.get("materialSourceEventKeys")
            or payload.get("materialSourceEventKeys")
            or []
        )
        if _text(item)
    })
    verified_follow_ups = follow_up_transition_evidence(payload)
    validated = _mapping(payload.get("notificationAiValidatedResponse"))
    assessment = _mapping(validated.get("insightAssessment"))
    insight_transition = _mapping(payload.get("investmentInsightTransition"))
    execution = _mapping(payload.get("notificationAiExecutionAudit"))
    fallback = _mapping(execution.get("fallback"))
    writer = _mapping(payload.get("notificationWriterProvenance"))
    insight_publishable = bool(
        assessment.get("publishable") is True
        and _text(assessment.get("dominantThesis"))
        and _text(assessment.get("causalMechanism"))
        and _text(assessment.get("investmentImplication"))
    )
    ai_publication_complete = bool(
        _text(execution.get("status")).lower() == "completed"
        and fallback.get("used") is not True
        and (not writer or bool(writer.get("aiAuthored")))
    )
    next_condition_available = bool(
        _text(validated.get("nextActionPlan") or validated.get("invalidationCondition"))
        or [item for item in validated.get("nextChecks") or [] if _text(item)]
        or [item for item in validated.get("followUpConditions") or [] if _text(item)]
        or _text(assessment.get("invalidationCondition"))
        or [item for item in assessment.get("catalysts") or [] if _text(item)]
    )
    authorization_sources = []
    if material_source_keys:
        authorization_sources.append("material-source-event")
    if verified_follow_ups:
        authorization_sources.append("verified-follow-up-transition")
    if (
        reasoning_trigger.get("material") is True
        and reasoning_trigger.get("userObservable") is True
        and bool(reasoning_trigger.get("facts"))
    ):
        authorization_sources.append("verified-reasoning-trigger")
    if lifecycle_transition:
        authorization_sources.append("material-hypothesis-transition")

    decision = {
        "version": REVIEW_OBSERVATION_DELIVERY_VERSION,
        "decision": "suppress",
        "reason": "행동 권한이 없는 관계 검토가 반복되어 웹 이력에만 저장합니다.",
        "suppressionReason": "review_observation_web_history",
        "pushValueClass": "web-only-review-observation",
        "publicationOutcome": outcome,
        "relationIds": list(contract.get("relationIds") or []),
        "authorizationSources": authorization_sources,
        "materialSourceEventCount": len(material_source_keys),
        "verifiedFollowUpTransitionCount": len(verified_follow_ups),
        "nextConditionAvailable": next_condition_available,
        "relationTransitionMaterial": bool(relation_transition.get("material")),
        "reasoningDeliveryTrigger": reasoning_trigger,
        "relationLifecycleTransition": lifecycle_transition,
        "actionAuthority": contract.get("actionAuthority"),
        "qualificationPending": bool(contract.get("qualificationPending")),
        "investmentInsightPublishable": insight_publishable,
        "investmentInsightTransition": insight_transition,
        "aiPublicationComplete": ai_publication_complete,
    }
    if outcome != "REVIEW_ONLY":
        decision.update({
            "reason": "검증된 관계 검토 발행물이 없어 사용자 알림으로 보내지 않습니다.",
            "suppressionReason": "missing_review_observation_publication",
        })
        return decision
    delivery_policy_block_reason = _delivery_policy_block_reason(payload)
    if delivery_policy_block_reason:
        decision.update({
            "reason": delivery_policy_block_reason,
            "suppressionReason": "review_observation_delivery_cooldown",
        })
        return decision
    if not ai_publication_complete:
        decision.update({
            "reason": "완료되고 검증된 AI 투자 인사이트가 없어 웹 이력에만 저장합니다.",
            "suppressionReason": "review_observation_ai_publication_incomplete",
        })
        return decision
    if not insight_publishable:
        decision.update({
            "reason": "지배 가설·인과 경로·투자 의미의 근거 연결이 완성되지 않아 웹 이력에만 저장합니다.",
            "suppressionReason": "investment_insight_contract_incomplete",
        })
        return decision
    if not next_condition_available:
        decision.update({
            "reason": "현재 관점을 재검증할 다음 조건이 없어 웹 이력에만 저장합니다.",
            "suppressionReason": "investment_insight_missing_next_condition",
        })
        return decision
    if insight_transition.get("material") is True:
        transition_kind = _text(insight_transition.get("kind")).lower()
        decision.update({
            "decision": "send",
            "reason": (
                "이 종목의 첫 근거 기반 투자 인사이트가 완성됐습니다."
                if transition_kind == "initial-insight"
                else "투자 방향, 관측 기간, 근거 강도 또는 지배 가설이 달라졌습니다."
            ),
            "suppressionReason": "",
            "pushValueClass": (
                "initial-grounded-investment-insight"
                if transition_kind == "initial-insight"
                else "material-investment-insight-change"
            ),
        })
    elif authorization_sources and verified_follow_ups:
        decision.update({
            "decision": "send",
            "reason": "직전 투자 관점의 확인 조건이 실제로 성립해 결과를 다시 평가했습니다.",
            "suppressionReason": "",
            "pushValueClass": "verified-investment-insight-condition",
        })
    else:
        decision.update({
            "reason": "투자 인사이트의 핵심 의미가 이전과 같아 웹 이력에만 저장합니다.",
            "suppressionReason": "unchanged_investment_insight",
        })
    return decision
