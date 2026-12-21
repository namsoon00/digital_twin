"""Read native composition conclusions and their exact frozen measurements.

No action selection, probability estimate, threshold evaluation or vote count
is performed here. Missing historical proof remains explicitly unavailable.
"""

from copy import deepcopy
from itertools import combinations, product
from datetime import datetime, timedelta, timezone
from math import isfinite

from digital_twin.modules.model_registry.contracts import verified_measurement_packet
from digital_twin.modules.reasoning.contracts import condition_execution_proven
from .strategy_observations import linked_market_conditions


VERSION = "native-evidence-composition-v1"


def _rows(value):
    return [r for r in value or [] if isinstance(r, dict)]


def _usable(condition):
    return (condition.get("judgementEvidenceUsable") is not False
            and condition.get("freshnessStatus") not in {"stale", "expired", "missing", "unknown"}
            and (condition_execution_proven(condition) or condition.get("matched") is True))


def _windows(packet):
    return sorted({str(c.get("windowKey") or c.get("comparisonWindow"))
                   for row in packet["measurements"] for c in [row.get("context") or {}]
                   if c.get("windowKey") or c.get("comparisonWindow")})


def _market_deadline(condition):
    def stamp(value):
        try:
            parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
        except ValueError:
            return None
    observed = stamp(condition.get("observedAt"))
    maximum = condition.get("maxAgeMinutes")
    limit = stamp(condition.get("validUntil"))
    if (not observed or condition.get("freshnessStatus") != "fresh" or type(maximum) not in (int, float)
            or not isfinite(maximum) or maximum <= 0 or maximum > 525600
            or (condition.get("validUntil") and limit is None)):
        return None
    deadline = observed + timedelta(minutes=maximum)
    return min(deadline, limit) if limit else deadline


def native_evidence_composition(identity, relation):
    traces = _rows((relation.get("graphStoreInference") or {}).get("traces"))
    rules = {r.get("rule_id") or r.get("ruleId"): r for r in _rows(relation.get("matchedRules"))}
    trace_index = {r.get("ruleId") or r.get("rule_id"): r for r in traces}
    receipts, missing, native = {}, set(), []
    for trace in traces:
        rid = trace.get("ruleId") or trace.get("rule_id")
        if not rid or trace.get("matched") is False:
            continue
        response = (rules.get(rid) or {}).get("compositionResponse") or {}
        conditions = linked_market_conditions(trace, trace_index, rid) if response.get("opinionAction") else _rows(trace.get("matchedConditions"))
        model_proofs = {}
        for condition in conditions:
            props = condition.get("matchedTargetProperties") or {}
            contract = props.get("hypothesisContractId")
            if not contract or not _usable(condition):
                continue
            receipt = verified_measurement_packet(props.get("sourceMeasurements"),
                rule_id=contract, symbol=identity["symbol"], release_id=props.get("releaseId"),
                feature_snapshot_id=props.get("sourceFeatureSnapshotId"),
                cutoff=props.get("knowledgeCutoffAt"))
            if not receipt:
                missing.add(contract)
                continue
            deadline = (_market_deadline(condition) if condition_execution_proven(condition)
                        and condition.get("judgementEvidenceUsable") is True else None)
            if deadline:
                model_proofs.setdefault(condition.get("conditionId"), []).append((contract, receipt, deadline))
            key = (contract, props.get("releaseId"), receipt["measurementFingerprint"])
            previous_deadline = receipts.get(key, {}).get("validUntil")
            clocks = [d for d in (previous_deadline, deadline.isoformat().replace("+00:00", "Z") if deadline else None) if d]
            receipts[key] = {
                "ruleId": contract, "signalType": props.get("signalType"),
                "polarity": props.get("polarity"), "horizons": _windows(receipt),
                "sourceMeasurements": receipt,
                **({"validUntil": min(clocks)} if clocks else {}),
                "nativeRuleIds": sorted(set(receipts.get(key, {}).get("nativeRuleIds", [])) | {rid}),
            }
        if (response.get("version") != "rule-evidence-composition-v1"
                or response.get("authority") != "typedb-rulebox"):
            continue
        required = set(response.get("conditionIds") or [])
        proved = {c.get("conditionId") for c in conditions if _usable(c)}
        if len(required) < 2 or not required.issubset(proved):
            continue
        ids = sorted({(c.get("matchedTargetProperties") or {}).get("hypothesisContractId")
                      for c in conditions if _usable(c) and
                      (c.get("matchedTargetProperties") or {}).get("hypothesisContractId")})
        # A policy combination cannot manufacture a policy response. The
        # policy must also have its own independent native match.
        policy = response.get("policyRuleId")
        if policy and not (rules.get(policy) or {}).get("managementResponse"):
            continue
        opinion_proofs = []
        if response.get("opinionAction"):
            if not required.issubset({c.get("conditionId") for c in conditions if _usable(c)
                    and condition_execution_proven(c) and c.get("judgementEvidenceUsable") is True}):
                continue
            for (primary, a, a_deadline), (secondary, b, b_deadline) in product(model_proofs.get("opinion-primary", []),
                                                         model_proofs.get("opinion-confirmation", [])):
                roots_a, roots_b = set(a["rootEvidenceIds"]), set(b["rootEvidenceIds"])
                if primary != secondary and roots_a - roots_b and roots_b - roots_a:
                    opinion_proofs.append({"primaryRuleId": primary, "confirmationRuleId": secondary,
                        "primaryMeasurementFingerprint": a["measurementFingerprint"],
                        "confirmationMeasurementFingerprint": b["measurementFingerprint"],
                        "validUntil": min(a_deadline, b_deadline).isoformat().replace("+00:00", "Z")})
            if not opinion_proofs:
                continue
        native.append({**deepcopy(response), "ruleId": rid, "sourceContractIds": ids,
                       "nativeConditionIds": sorted(required),
                       **({"opinionProofs": opinion_proofs} if opinion_proofs else {})})
    evidence = sorted(receipts.values(), key=lambda r: (
        r["ruleId"], r["sourceMeasurements"]["modelReleaseId"], r["sourceMeasurements"]["measurementFingerprint"]))
    for index, row in enumerate(evidence):
        row["id"] = "source-group:" + str(index + 1)
    relationships = []
    for a, b in combinations(evidence, 2):
        pa, pb = a["sourceMeasurements"], b["sourceMeasurements"]
        roots = sorted(set(pa["rootEvidenceIds"]) & set(pb["rootEvidenceIds"]))
        same_snapshot = pa["sourceFeatureSnapshotId"] == pb["sourceFeatureSnapshotId"]
        horizons_differ = bool(a["horizons"] and b["horizons"] and a["horizons"] != b["horizons"])
        opposing = {a.get("polarity"), b.get("polarity")} == {"support", "risk"}
        relationships.append({
            "left": a["id"], "right": b["id"], "sharedEvidenceIds": roots,
            "sharedObservation": bool(roots and same_snapshot),
            "differentHorizons": horizons_differ, "opposingDirections": opposing,
            "independenceEstablished": False,
        })
    return {"version": VERSION, "authority": "typedb-materialized-synthesis", **identity,
            "compositions": sorted(native, key=lambda r: r["code"]),
            "evidenceGroups": evidence, "relationships": relationships,
            "unavailableRuleIds": sorted(missing - {r["ruleId"] for r in evidence}),
            "independenceEstablished": False, "selectedMarketAction": None}
