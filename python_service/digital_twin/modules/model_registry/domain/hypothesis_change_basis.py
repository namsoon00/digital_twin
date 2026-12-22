"""Explain why proven paths changed; never infer a new market hypothesis."""

from copy import deepcopy
from datetime import datetime
import math
from digital_twin.modules.market_data.contracts import PAIRED_RETURN_BASIS, RELATIVE_RETURN_PROOF_FIELDS, verified_relative_returns
from operator import ge, gt, le, lt
from digital_twin.modules.model_registry.domain.statistical_signals.contracts import signal_strength_floor
from digital_twin.modules.model_registry.domain.statistical_signals.measurements import verified_measurement_packet
from digital_twin.modules.model_registry.domain.hypothesis_data_readiness import source_check, summary


VERSION = "hypothesis-change-basis-v2"
MODEL_FIELDS = (
    "hypothesisContractId", "signalType", "releaseId", "score", "strengthBand",
    "contractMatched", "freshnessCompatible", "eligibilityStatus", "observedAt",
    "sourceFeatureSnapshotId", "sourceObservation", "modelInputWindows", "sourceMeasurements", "status",
    "requiredStrengthBand", "minimumScore", "failedConditionIds", "unknownConditionIds",
)


def mapping(value):
    return value if isinstance(value, dict) else {}


def clock(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.timestamp() if stamp.tzinfo else None
    except (TypeError, ValueError):
        return None


def lifecycle_observation_basis(context):
    """Copy current subject input proof, including models below the rule band."""
    facts = mapping(context.get("facts"))
    models = deepcopy(mapping(context.get("modelEvidenceObservations")))
    traces = mapping(context.get("graphStoreInference")).get("traces") or []
    for trace in traces:
        for condition in trace.get("matchedConditions") or []:
            props = mapping(condition.get("matchedTargetProperties"))
            rule = props.get("hypothesisContractId")
            if not rule:
                continue
            row = models.setdefault(rule, {k: deepcopy(props[k]) for k in MODEL_FIELDS if k in props})
            row["label"] = trace.get("label") or trace.get("ruleLabel") or rule
            filters = mapping(mapping(condition.get("ruleConditionShape")).get("targetPropertyFilters"))
            if filters.get("strengthBand"):
                row["requiredStrengthBand"] = filters["strengthBand"]
                row["minimumScore"] = signal_strength_floor(filters["strengthBand"])
    return {"version": VERSION, "models": models,
            "nativeRuleIds": sorted({str(t.get('ruleId')) for t in traces if t.get('ruleId')
                                     and t.get('matched') is not False and not t.get('managementResolution')}),
            "nativeClaimFingerprints": {str(t['ruleId']): mapping(t.get('claimContract'))['ruleFingerprint']
                for t in traces if t.get('ruleId') and mapping(t.get('claimContract')).get('ruleFingerprint')},
            "nativeGenerationId": context.get('inferenceGenerationId') or mapping(context.get('graphStoreInference')).get('inferenceGenerationId') or '',
            "profiles": deepcopy(mapping(context.get("observationProfiles"))),
            "quote": {k: facts[k] for k in ("sourceAsOf", "currentPrice", "quoteSource") if k in facts}}


def legacy_observation_basis(payload):
    models = {}
    for evidence in mapping(payload.get("evidenceDetails")).values():
        if evidence.get("relationType") == "HAS_MODEL_SIGNAL" and evidence.get("ruleId"):
            models[evidence["ruleId"]] = {**mapping(evidence.get("observedValue")), "label": evidence.get("label")}
    return {"models": models, "profiles": deepcopy(mapping(payload.get("observationProfiles"))), "quote": {
        "sourceAsOf": mapping(mapping(payload.get("observationProfiles")).get("quote")).get("sourceAsOf")}}


def source_refresh_decision(before, current, rule_ids):
    """Require a new usable source observation for each price/flow contract.

    Scores, feature IDs, polling times and elapsed freshness are not new market
    observations. Other model families retain their own source contracts, so a
    disclosure can be evaluated while the stock exchange is closed.
    """
    before, current = mapping(before), mapping(current)
    previous_models, models = mapping(before.get("models")), mapping(current.get("models"))
    checks = []
    for rule_id in sorted(set(rule_ids)):
        old, new = mapping(previous_models.get(rule_id)), mapping(models.get(rule_id))
        signal = str(new.get("signalType") or old.get("signalType") or "")
        domain = "quote" if signal.startswith("price-") else "flow" if signal.startswith("flow-") else ""
        if not domain:
            continue
        profile = mapping(mapping(current.get("profiles")).get(domain))
        old_profile = mapping(mapping(before.get("profiles")).get(domain))
        source = mapping(new.get("sourceObservation"))
        prior_source = mapping(old.get("sourceObservation"))
        # Flow has its own clock; a newer stock quote cannot renew flow evidence.
        stamp = profile.get("sourceAsOf") or (source.get("observedAt") if source.get("verified") else None)
        prior_stamp = old_profile.get("sourceAsOf") or (prior_source.get("observedAt") if prior_source.get("verified") else None)
        if domain == "quote":
            stamp = stamp or mapping(current.get("quote")).get("sourceAsOf")
            prior_stamp = prior_stamp or mapping(before.get("quote")).get("sourceAsOf")
        now_clock, old_clock = clock(stamp), clock(prior_stamp)
        checks.append(source_check(rule_id, domain, old, new, profile, stamp, prior_stamp,
                                   now_clock, old_clock, bool(before)))
    return summary(checks)


def _relative_removal_witnesses(old, new):
    """A failed dataState predicate alone cannot prove relative weakness ended."""
    if (new.get("status") != "not-supported" or not old.get("releaseId")
            or old["releaseId"] != new.get("releaseId")):
        return []
    packet = mapping(old.get("sourceMeasurements"))
    packet = verified_measurement_packet(packet, rule_id=old.get("hypothesisContractId"),
        symbol=packet.get("symbol"), release_id=old["releaseId"], feature_snapshot_id=old.get("sourceFeatureSnapshotId"),
        cutoff=packet.get("knowledgeCutoffAt"))
    witnesses = [r for r in packet.get("measurements") or []
                 if r.get("targetKind") == "relative-performance-observation" and r.get("field") in {"relativeReturnPct", "proxyChangeRate"}]
    if not witnesses:
        return []
    proof, checked = [], set()
    operators = {"<": lt, "<=": le, ">": gt, ">=": ge}
    for witness in witnesses:
        context = mapping(witness.get("context"))
        prior = (clock(mapping(witness.get("provenance")).get("sourceAsOf")), clock(context.get("proxySourceAsOf")))
        candidates = [r for r in new.get("relativeObservations") or []
                      if r.get("proxySymbol") == context.get("proxySymbol")
                      and r.get("comparisonWindow") == context.get("comparisonWindow")
                      and r.get("comparisonBasis") == context.get("comparisonBasis")]
        if not context.get("proxySymbol") or not context.get("comparisonWindow") or len(candidates) != 1 or None in prior:
            return []
        candidate = candidates[0]
        if context.get("comparisonBasis") == PAIRED_RETURN_BASIS and (
                not verified_relative_returns(context) or not verified_relative_returns(candidate)):
            return []
        clocks = (clock(candidate.get("sourceAsOf")), clock(candidate.get("proxySourceAsOf")))
        if (candidate.get("dataState") != "sufficient"
                or not all(candidate.get(k) is True for k in ("judgementEvidenceUsable", "timestampsAligned",
                                                               "stockEvidenceUsable", "proxyEvidenceUsable"))
                or None in clocks or clocks == prior or any(a < b for a, b in zip(clocks, prior))
                or witness.get("conditionId") not in (new.get("failedConditionIds") or [])):
            return []
        field = witness["field"]
        previous, current, target = witness.get("observedValue"), candidate.get(field), witness.get("expectedValue")
        compare = operators.get(witness.get("operator"))
        if not compare or any(type(value) not in (int, float) or not math.isfinite(value) for value in (previous, current, target)):
            return []
        scope = (context["proxySymbol"], context["comparisonWindow"], witness["conditionId"])
        checked.add(scope)
        # Check the scorer's recorded failure against the same authored
        # comparison and the same proxy; a failure of dataState is not enough.
        if compare(previous, target) and not compare(current, target):
            proof.append((scope, {"field": field, "proxySymbol": context["proxySymbol"], "previous": previous,
                "current": current, "threshold": target, "operator": witness["operator"],
                "sourceAsOf": candidate["sourceAsOf"], "proxySourceAsOf": candidate["proxySourceAsOf"],
                **({k: candidate[k] for k in (*RELATIVE_RETURN_PROOF_FIELDS, "stockChangeRate", "proxyChangeRate", "relativeReturnPct") if k in candidate}
                   if candidate.get("comparisonBasis") == PAIRED_RETURN_BASIS else {})}))
    return [row for _, row in proof] if {scope for scope, _ in proof} == checked else []


def compare_change_basis(before, current, rule_ids, *, removed=False, require_model_proof=False, removed_models=()):
    """A negative match requires current input proof, not absence from a graph."""
    before, current = mapping(before), mapping(current)
    previous_models, models = mapping(before.get("models")), mapping(current.get("models"))
    comparisons, missing, revaluations = [], [], []
    for rule_id in sorted(set(rule_ids)):
        old, new = mapping(previous_models.get(rule_id)), mapping(models.get(rule_id))
        if not old and not new and not require_model_proof and rule_id not in removed_models:
            continue  # Non-model rules keep their native lifecycle contract.
        unavailable = (not new or new.get("status") == "untested"
                       or new.get("freshnessCompatible") is False
                       or new.get("eligibilityStatus") in {"ineligible", "reference-only"}
                       or bool(new.get("unknownConditionIds")))
        removal_witnesses = []
        if (removed and (require_model_proof or rule_id in removed_models or (old and not new))
                and str(old.get("signalType") or new.get("signalType") or "").startswith("cross-asset-residual-")):
            removal_witnesses = _relative_removal_witnesses(old, new)
            unavailable = unavailable or not removal_witnesses
        if unavailable:
            missing.append(rule_id)
        new = {**new, **{k: old[k] for k in ("requiredStrengthBand", "minimumScore") if k in old and k not in new}}
        comparisons.append({"ruleId": rule_id, "label": old.get("label") or new.get("label") or rule_id,
                            "previous": deepcopy(old), "current": deepcopy(new),
                            **({"relativeRemovalWitnesses": removal_witnesses} if removal_witnesses and not unavailable else {}),
                            "comparison": "unavailable" if unavailable else "verified"})
        old_source, new_source = mapping(old.get("sourceObservation")), mapping(new.get("sourceObservation"))
        same_source = (old_source.get("verified") is True and new_source.get("verified") is True
                       and clock(old_source.get("observedAt")) is not None
                       and clock(old_source.get("observedAt")) == clock(new_source.get("observedAt"))
                       and old_source.get("currentPrice") == new_source.get("currentPrice"))
        price_signal = str(new.get("signalType") or old.get("signalType") or "").startswith("price-")
        changed = old.get("score") != new.get("score") or old.get("strengthBand") != new.get("strengthBand")
        old_quote, new_quote = mapping(before.get("quote")), mapping(current.get("quote"))
        same_quote_clock = (clock(old_quote.get("sourceAsOf")) is not None
                            and clock(old_quote.get("sourceAsOf")) == clock(new_quote.get("sourceAsOf")))
        # Migrated snapshots have no model source clock. Keep their comparison
        # explicit and tentative rather than announcing a new market movement.
        if not same_source and same_quote_clock and price_signal and changed:
            comparisons[-1]["comparison"] = "source-comparison-partial"
            revaluations.append(rule_id)
        if not unavailable and old and price_signal and same_source and changed:
            revaluations.append(rule_id)
    if missing and removed:
        category, reason = "data-unavailable", "이전 근거를 현재 자료로 다시 확인하지 못했습니다. 조건 해제나 가설 강화·약화로 판단하지 않습니다."
    elif comparisons and revaluations and len(revaluations) == len(comparisons):
        category = "reassessment"
        reason = ("시세의 원천 시각은 같지만 모델 입력의 전후 비교가 불완전해 변화 원인을 추가 확인해야 합니다."
                  if any(row["comparison"] == "source-comparison-partial" for row in comparisons)
                  else "새 시세 변동 없이 분석에 사용한 기간·입력 구성이 바뀌어 조건을 재평가했습니다.")
    else:
        category, reason = "market-change", "규칙의 근거 변화를 확인했습니다."
    return {"version": VERSION, "category": category, "reason": reason,
            "ruleComparisons": comparisons, "unavailableRuleIds": missing}
