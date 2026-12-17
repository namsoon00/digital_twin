"""Route verified source changes near RuleBox boundaries to normal reasoning.

A comparison here can only request a turn. The released engine owns condition
groups, model evidence, subject eligibility, final decisions and publication.
"""

from dataclasses import dataclass
import math
from typing import NamedTuple

from digital_twin.modules.market_data.contracts import (
    VERIFIED_PRICE_CLOCK_STATES, parse_datetime, source_session_observation, verified_flow_measurements,
)
from digital_twin.modules.model_registry.contracts import GraphInferenceRule
from digital_twin.modules.portfolio.contracts import account_snapshot_from_monitor_state, expects_kr_microstructure_signals
from .account_policy_facts import native_account_weight_pct
from .compiled_rulebox import value_matches
from .ontology_observation_quality import position_observation_profiles
from .ontology_worlds import world_from_snapshot
from .portfolio_ontology_exposure_concepts import position_weight
from .portfolio_ontology_market_concepts import pct_distance_safe
from .portfolio_ontology_runtime_concepts import account_investment_strategy_profile, is_watchlist_position

_QUOTE_FIELDS = {"currentPrice": "current_price", "priceChangeRate": "change_rate", "changeRate": "change_rate",
                 "profitLossRate": "profit_loss_rate"}
_FLOW_FIELDS = {"tradeStrength": "trade_strength", "bidAskImbalance": "bid_ask_imbalance",
                "smartMoneyNetVolume": "foreign_net_volume", "foreignNetVolume": "foreign_net_volume",
                "institutionNetVolume": "institution_net_volume", "individualNetVolume": "individual_net_volume"}
_LEVELS = {"ma5": "ma5_distance", "ma20": "ma20_distance", "ma60": "ma60_distance"}
_DISTANCE_FIELDS = {level + "Distance": field for level, field in _LEVELS.items()}
_WEIGHT_FIELDS = {"positionWeight": "market_value", "positionAccountWeight": "market_value"}
_POSITION_FIELDS = {**_QUOTE_FIELDS, **_FLOW_FIELDS, **_DISTANCE_FIELDS, **_WEIGHT_FIELDS}
_POLICY_FIELDS = {"strategyLossTolerancePct": "lossTolerancePct", "strategyProfitProtectionPct": "profitProtectionPct",
                  "strategyMaxPositionWeightPct": "maxPositionWeightPct", "policyLimitRatio": "maxPositionWeightPct"}
_OPERATORS = frozenset({"<", "<=", ">", ">=", "lt", "lte", "gt", "gte", "==", "!=", "eq", "ne"})


class Evidence(NamedTuple):
    value: float
    clocks: tuple


@dataclass(frozen=True)
class Boundary:
    rule_id: str
    source: str
    world_id: str
    symbol: str
    fields: tuple
    comparisons: tuple
    kind: str


@dataclass(frozen=True)
class RuleBoundaryPlan:
    release_id: str
    boundaries: tuple
    enabled_rule_ids: tuple


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _supported(operator, threshold):
    if operator not in _OPERATORS:
        return False
    if isinstance(threshold, dict):
        if threshold.get("field"):
            return threshold["field"] in _POLICY_FIELDS
        return _number(threshold.get("default", threshold.get("value"))) is not None
    return _number(threshold) is not None


def _relation_comparisons(filters):
    comparisons = []
    for key, value in filters.items():
        operator = {"minValue": ">=", "maxValue": "<=", "value": "=="}.get(key)
        if not operator:
            return ()
        if isinstance(value, dict):
            operator = value.get("operator", operator)
            value = {key: item for key, item in value.items() if key != "operator"}
        if not _supported(operator, value):
            return ()
        comparisons.append((operator, value))
    return tuple(comparisons)


def _boundary_inputs(condition):
    if condition.kind == "subject_property":
        if condition.field in _POSITION_FIELDS and _supported(condition.operator, condition.value):
            return (condition.field,), ((condition.operator, condition.value),), "subject"
        return (), (), ""
    if condition.direction != "out" or condition.relation_property_filters:
        return (), (), ""
    filters = dict(condition.target_property_filters)
    if condition.target_kind == "key-level" and condition.relation_type == "HAS_TECHNICAL_INDICATOR":
        levels = filters.pop("levelType", None)
        levels = levels if isinstance(levels, list) else [levels]
        if levels and all(level in _LEVELS for level in levels):
            return tuple(level + "Distance" for level in levels), _relation_comparisons(filters), "levels"
    if condition.target_kind == "flow-metric" and condition.relation_type == "HAS_TRADE_FLOW":
        field = filters.pop("field", None)
        if field in _FLOW_FIELDS and filters.pop("dataScope", None) == "verified-current-flow-v1":
            if filters.pop("judgementEvidenceUsable", True) is True:
                return (field,), _relation_comparisons(filters), "verified-flow"
    return (), (), ""


def rule_boundary_plan(released_rules, model_rules, release_id):
    """Extract supported source predicates from a release and its model scorer."""
    model_by_id = {rule.rule_id: rule for rule in model_rules if rule.enabled}
    boundaries, enabled = [], []
    for payload in released_rules:
        if payload.get("enabled") is False:
            continue
        rule = GraphInferenceRule.from_dict(payload)
        enabled.append(rule.rule_id)
        if rule.source_kind != "stock":
            continue
        source = next((c.value for c in rule.conditions if c.kind == "subject_property" and c.field == "source"
                       and c.role == "required" and c.operator in {"==", "eq"}
                       and c.value in ("watchlist", "holding")), "")
        scope = rule.model_input_contract.get("evolutionScope") or {}
        inputs = list(rule.conditions)
        raw = model_by_id.get(rule.rule_id)
        model_contract = rule.model_input_contract
        if (raw and model_contract.get("hypothesisContractId") == rule.rule_id
                and any(c.relation_type == "HAS_MODEL_SIGNAL" for c in rule.conditions)):
            # The compiled rule retains the account predicates. The same
            # governed scorer used during projection owns the market inputs.
            model_ids = {p.get("conditionId") for p in model_contract.get("conditionProfiles") or []}
            inputs.extend(c for c in raw.conditions if c.condition_id in model_ids)
        for condition in inputs:
            fields, comparisons, kind = _boundary_inputs(condition)
            if fields and comparisons:
                boundary = Boundary(rule.rule_id, source, str(scope.get("worldId") or ""),
                                    str(scope.get("symbol") or "").upper(), fields, comparisons, kind)
                if boundary not in boundaries:
                    boundaries.append(boundary)
    return RuleBoundaryPlan(release_id, tuple(boundaries), tuple(enabled))


def _position_objects(snapshot):
    result = {}
    for position in [*snapshot.positions, *snapshot.watchlist]:
        if not position.is_cash() and position.key() and (
                position.key() not in result or not is_watchlist_position(position)):
            result[position.key()] = position
    return result


def _policy_limits(snapshot):
    profile = account_investment_strategy_profile((snapshot.metadata or {}).get("accountContext") or {})
    return {field: profile.get(key) for field, key in _POLICY_FIELDS.items()}


def _inputs_changed(prior, previous, position, snapshot, fields):
    # Polling clocks and freshness labels alone cannot change the numeric
    # result. Reject unchanged inputs before building observation profiles.
    attributes = {_POSITION_FIELDS[field] for field in fields}
    if fields.intersection(_DISTANCE_FIELDS):
        attributes.update({"current_price", *_LEVELS})
    if "smartMoneyNetVolume" in fields:
        attributes.add("institution_net_volume")
    if any(getattr(prior, key) != getattr(position, key) for key in attributes):
        return True
    return bool(fields.intersection(_WEIGHT_FIELDS)
                and position_weight(prior, previous.portfolio) != position_weight(position, snapshot.portfolio))


def _side_facts(position, snapshot, fields, settings):
    facts = {}
    clock = parse_datetime(snapshot.generated_at)
    quote_at = parse_datetime(position.source_as_of)
    if not clock or _number(position.current_price) is None or position.current_price <= 0:
        return facts
    session = source_session_observation(position.market or position.currency, position.source_as_of, snapshot.generated_at,
                                        position.quote_status, position.market_session)
    if session.get("marketSession") != "regular":
        return facts
    if set(fields).intersection(_FLOW_FIELDS):
        for row in verified_flow_measurements(position, snapshot.generated_at, "open", settings):
            if row["judgementEvidenceUsable"]:
                facts[row["field"]] = Evidence(row["value"], (parse_datetime(row["sourceAsOf"]),))
    profiles = position_observation_profiles(position, {"settings": settings or {}, "asOf": snapshot.generated_at})
    if (position.source_timestamp_state not in VERIFIED_PRICE_CLOCK_STATES
            or not quote_at or profiles["quote"].get("judgementEvidenceUsable") is not True):
        return facts
    for field, attribute in _QUOTE_FIELDS.items():
        value = _number(getattr(position, attribute))
        if field in {"priceChangeRate", "changeRate"} and not position.price_change_usable:
            continue
        if field == "profitLossRate" and (is_watchlist_position(position) or position.quantity <= 0 or position.average_price <= 0):
            continue
        if value is not None:
            facts[field] = Evidence(value, (quote_at,))
    trend_at = parse_datetime(profiles["trend"].get("sourceAsOf"))
    if trend_at and profiles["trend"].get("judgementEvidenceUsable") is True:
        for level in _LEVELS:
            average = _number(getattr(position, level))
            if average and average > 0:
                facts[level + "Distance"] = Evidence(pct_distance_safe(position.current_price, average), (quote_at, trend_at))
    if not is_watchlist_position(position) and position.quantity > 0 and snapshot.portfolio.total > 0:
        weight = native_account_weight_pct(position_weight(position, snapshot.portfolio))
        if weight > 0:
            for field in _WEIGHT_FIELDS:
                facts[field] = Evidence(weight, (quote_at, clock))
    return facts


def _threshold_result(boundary, facts, limits):
    results = []
    for field in boundary.fields:
        if field not in facts:
            results.append(None)
            continue
        value = facts[field].value
        if boundary.kind == "levels":
            value = round(value, 2)
        results.append(all(value_matches(value, operator, threshold, limits)
                           for operator, threshold in boundary.comparisons))
    if True in results:
        return True
    return False if None not in results else None


def _advanced(before, after, fields):
    common = [field for field in fields if field in before and field in after]
    return bool(common
                and any(after[field].clocks != before[field].clocks for field in common)
                and all(all(new >= old for new, old in zip(after[field].clocks, before[field].clocks))
                        and (after[field].value == before[field].value or after[field].clocks != before[field].clocks)
                        for field in common))


def crossed_rule_boundaries(plan, snapshot, previous, settings):
    if not plan or not plan.boundaries or previous.get("accountId") != snapshot.account_id:
        return {}
    old_clock = parse_datetime(previous.get("generatedAt"))
    new_clock = parse_datetime(snapshot.generated_at)
    if not old_clock or not new_clock or old_clock >= new_clock:
        return {}
    old = account_snapshot_from_monitor_state({
        **{key: previous[key] for key in ("accountId", "generatedAt", "positions", "watchlist", "portfolio")
           if key in previous},
        "metadata": {key: value for key, value in (previous.get("metadata") or {}).items()
                     if key in {"tenantId", "tenant_id", "marketWorldId", "marketId", "accountContext"}},
    })
    if not old:
        return {}
    world = world_from_snapshot(snapshot, settings).world_id
    if world_from_snapshot(old, settings).world_id != world:
        return {}
    previous_positions = _position_objects(old)
    before_limits, after_limits = _policy_limits(old), _policy_limits(snapshot)
    crossings = {}
    for symbol, position in _position_objects(snapshot).items():
        prior = previous_positions.get(symbol)
        if not prior or (prior.market, prior.currency) != (position.market, position.currency):
            continue
        source = "watchlist" if is_watchlist_position(position) else "holding"
        if is_watchlist_position(prior) != is_watchlist_position(position):
            continue
        unavailable_fields = set()
        if source == "watchlist":
            unavailable_fields.update({*_WEIGHT_FIELDS, "profitLossRate"})
        if not expects_kr_microstructure_signals(position.market, position.currency, symbol):
            unavailable_fields.update(_FLOW_FIELDS)
        candidates = [check for check in plan.boundaries if (not check.source or check.source == source)
                      and (not check.world_id or check.world_id == world)
                      and (not check.symbol or check.symbol == symbol)
                      and not unavailable_fields.intersection(check.fields)]
        fields = {field for check in candidates for field in check.fields}
        if not fields or (before_limits == after_limits and not _inputs_changed(prior, old, position, snapshot, fields)):
            continue
        before = _side_facts(prior, old, fields, settings)
        after = _side_facts(position, snapshot, fields, settings)
        prior_quote, quote = before.get("currentPrice"), after.get("currentPrice")
        if prior_quote and quote and prior_quote.clocks == quote.clocks and prior_quote.value != quote.value:
            # A different price under the very same source revision is not a
            # price crossing, even when a candle or portfolio clock advanced.
            candidates = [check for check in candidates if all(field in _FLOW_FIELDS for field in check.fields)]
        changed = [check for check in candidates
                   if _advanced(before, after, check.fields)
                   and (earlier := _threshold_result(check, before, before_limits)) is not None
                   and (current := _threshold_result(check, after, after_limits)) is not None and current != earlier]
        if changed:
            crossings[symbol] = {
                "ruleIds": sorted({check.rule_id for check in changed}),
                "fields": sorted({_POSITION_FIELDS[field] for check in changed for field in check.fields}),
                "portfolio": any(field in _WEIGHT_FIELDS for check in changed for field in check.fields),
            }
    return crossings
