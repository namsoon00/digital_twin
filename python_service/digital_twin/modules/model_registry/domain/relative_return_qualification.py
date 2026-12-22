"""Keep relative-return performance tied to a verified comparison input."""
from functools import lru_cache
from math import isclose, isfinite

from digital_twin.modules.market_data.contracts import PAIRED_RETURN_BASIS, verified_relative_returns
from .ontology_rulebox_catalog import governed_graph_inference_rules
from .statistical_signals.measurements import verified_measurement_packet


@lru_cache(maxsize=1)
def relative_rules():
    return {rule.rule_id: any(c.role not in {"any", "optional"} for c in rule.conditions
                             if c.target_kind == "relative-performance-observation")
            for rule in governed_graph_inference_rules()
            if any(c.target_kind == "relative-performance-observation" for c in rule.conditions)}


def verified_relative_packet(packet, rule_id, symbol):
    if not isinstance(packet, dict):
        return {}
    packet = verified_measurement_packet(packet, rule_id=rule_id, symbol=symbol,
        release_id=packet.get("modelReleaseId"), feature_snapshot_id=packet.get("sourceFeatureSnapshotId"),
        cutoff=packet.get("knowledgeCutoffAt"))
    if not packet:
        return {}
    relative = [row for row in packet.get("measurements") or []
                if row.get("targetKind") == "relative-performance-observation"]
    if not relative and relative_rules().get(rule_id):
        return {}
    for row in relative:
        context = row.get("context") or {}
        if context.get("comparisonBasis") == PAIRED_RETURN_BASIS:
            values = verified_relative_returns(context, symbol=symbol, cutoff=packet["knowledgeCutoffAt"])
            if not values or any(context.get(key) != value for key, value in
                                 zip(("stockChangeRate", "proxyChangeRate", "relativeReturnPct"), values)):
                return {}
        else:
            values = [context.get(key) for key in ("stockChangeRate", "proxyChangeRate", "relativeReturnPct")]
            if (context.get("comparisonBasis") != "same-market-previous-close"
                    or context.get("timestampsAligned") is not True
                    or any(type(value) not in (int, float) or not isfinite(value) for value in values)
                    or not isclose(values[0] - values[1], values[2], abs_tol=1e-6)):
                return {}
        if row.get("field") in {"stockChangeRate", "proxyChangeRate", "relativeReturnPct"} and row.get("observedValue") != context.get(row["field"]):
            return {}
    return packet


def freeze_relative_premise(relation, claim, symbol):
    rule_id = (claim or {}).get("ruleId")
    if rule_id not in relative_rules():
        return {}
    inference = relation.get("graphStoreInference") or {}
    for trace in inference.get("traces") or []:
        if trace.get("ruleId") != rule_id or trace.get("matched") is not True:
            continue
        for condition in trace.get("matchedConditions") or []:
            target = condition.get("matchedTargetProperties") or {}
            if (condition.get("judgementEvidenceUsable") is not True or
                    not (condition.get("matchedByTypeDB") or condition.get("matchedByRuleEngine"))):
                continue
            packet = verified_relative_packet(target.get("sourceMeasurements") or condition.get("sourceMeasurements"),
                                              rule_id, symbol)
            if packet:
                return packet
    return {}


def relative_qualification_eligible(claim, contract, symbol):
    rule_id = (claim or {}).get("ruleId")
    if rule_id not in relative_rules():
        return True
    baseline = (contract or {}).get("observationBaseline") or {}
    return bool(verified_relative_packet(baseline.get("relativeReturnPremise"), rule_id, symbol))
