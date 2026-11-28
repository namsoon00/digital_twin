"""Read collected facts without launching a rule execution or a provider call."""

from digital_twin.infrastructure.snapshot_payload_codec import snapshot_json_loads
from digital_twin.modules.portfolio.contracts import account_snapshot_from_monitor_state

from ..domain.observation_evidence import EvidenceContractError
from ..domain.ontology_projection_input import compact_external_signals_for_ontology
from ..domain.ontology_worlds import world_from_snapshot
from ..domain.projection_facts import build_factual_graph, factual_runtime_metadata
from ..domain.reasoning_source_snapshot import verified_reasoning_source_payload


def collected_source_head(connection, account_id):
    return connection.execute(
        "SELECT snapshot_id,generated_at FROM verified_reasoning_source_snapshots "
        "WHERE account_id=%s ORDER BY generated_at DESC LIMIT 1", (account_id,),
    ).fetchone()


def collected_source_graph(connection, head, request, settings):
    row = connection.execute(
        "SELECT snapshot_id,account_id,generated_at,contract_version,fingerprint,payload_json "
        "FROM verified_reasoning_source_snapshots WHERE snapshot_id=%s", (head["snapshot_id"],),
    ).fetchone() or {}
    payload = snapshot_json_loads(row.get("payload_json"))
    if (row.get("account_id") != request["accountId"] or row.get("generated_at") != head["generated_at"]
            or not verified_reasoning_source_payload(row, payload)):
        raise EvidenceContractError("collected observation source proof mismatch")
    snapshot = account_snapshot_from_monitor_state(payload)
    if not snapshot or not snapshot.has_live_account_data():
        return None
    world = world_from_snapshot(snapshot, settings)
    if world.world_id != request["worldId"]:
        raise EvidenceContractError("collected observation source world mismatch")
    symbol = request["symbol"]
    observation = snapshot.projection_observation_input([symbol])
    if symbol not in observation["availableSymbols"]:
        return None
    # Use only the owner-frozen account, provider facts and clock. No current
    # policy, outcome, model, or collection lookup is applied to historical inputs.
    source_id = row["snapshot_id"]
    context = {"asOf": snapshot.generated_at, "snapshotId": source_id,
        "account": {**snapshot.metadata.get("accountContext", {}), "accountId": snapshot.account_id,
                    "accountLabel": snapshot.account_label, "provider": snapshot.provider,
                    "mode": snapshot.mode, "status": snapshot.status},
        "metadata": factual_runtime_metadata(snapshot.metadata, target_symbols=[symbol])}
    signals = compact_external_signals_for_ontology(snapshot.external_signals, target_symbols=[symbol])
    graph = build_factual_graph(snapshot, observation, signals, context, {}, {})
    return {"entities": [entity.to_dict() for entity in graph.entities],
            "relations": [relation.to_dict() for relation in graph.relations]}, source_id
