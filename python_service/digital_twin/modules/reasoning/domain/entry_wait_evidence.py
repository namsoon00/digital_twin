"""Freeze the compiled entry-wait outcome and its measured market witnesses."""

from collections import defaultdict
from datetime import datetime
import math

from digital_twin.modules.market_data.contracts import VERIFIED_PRICE_CLOCK_STATES, source_session_observation
from digital_twin.modules.model_registry.contracts import is_entry_review_deferral_claim, verified_measurement_packet


VERSION = "compiled-entry-wait-evidence-v1"
LEVELS = {"ma5": 5, "ma20": 20, "ma60": 60}


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _bands(rows, quote):
    grouped = defaultdict(list)
    for row in rows:
        if row.get("conditionId") == "level-retest" and row.get("targetKind") == "key-level":
            grouped[row["evidenceId"]].append(row)
    bands = {}
    expected_levels = set()
    for rows in grouped.values():
        condition = {(r.get("field"), r.get("operator")): r for r in rows}
        level = condition.get(("levelType", "=="), {})
        lower = condition.get(("value", ">="), {})
        upper = condition.get(("value", "<="), {})
        name = level.get("observedValue")
        if not isinstance(name, str) or name not in LEVELS:
            return {}, set()
        levels = level.get("expectedValue")
        average = _number(quote.get(name))
        low, high, measured = map(_number, (lower.get("expectedValue"), upper.get("expectedValue"), lower.get("observedValue")))
        if (len(rows) != 3 or len(condition) != 3 or name in bands or not isinstance(levels, list)
                or any(not isinstance(item, str) or item not in LEVELS for item in levels)
                or name not in levels or (expected_levels and expected_levels != set(levels))
                or None in (average, low, high, measured) or average <= 0 or low >= high
                or measured != _number(upper.get("observedValue"))
                or abs((quote["currentPrice"] / average - 1) * 100 - measured) > 0.00501
                or any((r.get("provenance") or {}).get("judgementEvidenceUsable") is not True
                       or (r.get("provenance") or {}).get("freshnessStatus") != "fresh" for r in rows)):
            return {}, set()
        expected_levels = set(levels)
        bands[name] = {"days": LEVELS[name], "average": average, "low": low, "high": high,
                       "distance": measured, "position": "below" if measured < low else "above" if measured > high else "inside"}
    return bands, expected_levels


def attach_entry_wait_evidence(inference, evaluations, evaluated_at):
    by_symbol = {}
    for symbol, evaluated in evaluations.items():
        quote, claim = evaluated["quote"], evaluated["claimContract"]
        price, max_age = _number(quote.get("currentPrice")), _number(quote.get("maxAgeMinutes"))
        if (not is_entry_review_deferral_claim(claim) or not claim.get("ruleFingerprint")
                or not price or price <= 0 or not max_age or max_age <= 0
                or quote.get("sourceTimestampState") not in VERIFIED_PRICE_CLOCK_STATES
                or not quote.get("currency") or quote.get("marketSessionStatus") != "open"
                or quote.get("freshnessStatus") != "fresh" or quote.get("judgementEvidenceUsable") is not True):
            continue
        session = source_session_observation(quote.get("market"), quote.get("sourceAsOf"), evaluated_at)
        if session.get("marketSession") != "regular":
            continue
        source_at = session["sourceAsOf"]
        age = (datetime.fromisoformat(session["capturedAt"].replace("Z", "+00:00"))
               - datetime.fromisoformat(source_at.replace("Z", "+00:00"))).total_seconds() / 60
        if age > max_age:
            continue
        rule_id = claim["ruleId"]
        model = (inference.get("modelEvidenceObservations", {}).get(symbol) or {}).get(rule_id) or {}
        matched = evaluated["matched"]
        if matched:
            if model.get("contractMatched") is not True or model.get("freshnessCompatible") is not True:
                continue
        elif (model.get("status") != "not-supported" or model.get("unknownConditionIds")
              or model.get("failedConditionIds") != ["level-retest"]):
            continue
        packet = verified_measurement_packet(model.get("sourceMeasurements" if matched else "unmatchedMeasurements"),
            rule_id=rule_id, symbol=symbol, release_id=model.get("releaseId"),
            feature_snapshot_id=model.get("sourceFeatureSnapshotId"), cutoff=evaluated_at)
        bands, expected = _bands(packet.get("measurements") or [], quote)
        if (not bands or matched != any(b["position"] == "inside" for b in bands.values())
                or (not matched and set(bands) != expected)):
            continue
        by_symbol[symbol] = {"version": VERSION, "ruleId": rule_id, "ruleFingerprint": claim["ruleFingerprint"],
            "symbol": symbol, "state": "applied" if matched else "released",
            **{k: inference[k] for k in ("accountId", "worldId", "inferenceGenerationId", "sourceAboxSnapshotId")},
            "price": price, "currency": quote["currency"], "bands": bands, "sourceAsOf": source_at,
            "evaluatedAt": session["capturedAt"], "maxAgeMinutes": max_age}
    if by_symbol:
        inference["entryWaitEvaluations"] = by_symbol
