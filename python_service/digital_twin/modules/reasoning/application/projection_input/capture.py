"""Capture bounded source observations and a secret-free replay context."""

from __future__ import annotations

from dataclasses import replace
from digital_twin.modules.reasoning.domain.ontology_projection_input import compact_external_signals_for_ontology
from digital_twin.modules.reasoning.domain.ontology_projection_input import projection_input_summary
from digital_twin.modules.portfolio.contracts import AccountSnapshot
from digital_twin.modules.reasoning.domain.reasoning_shadow import frozen_projection_runtime_context
from digital_twin.modules.reasoning.domain.reasoning_shadow import pack_projection_runtime_contexts
from digital_twin.modules.reasoning.domain.reasoning_comparison_identity import PAIRED_VALIDATION_INPUT_VERSION
from digital_twin.modules.reasoning.domain.reasoning_source_snapshot import reasoning_source_snapshot_id
from digital_twin.modules.reasoning.domain.validation_portfolio_input import read_validation_portfolio_input, read_validation_runtime_input
import time
from .ports import CaptureInputs, PreparedGraphInput


def capture_graph_input(
    _inputs: CaptureInputs,
    snapshot: AccountSnapshot,
    target_symbols,
    target_scoped_input,
    reasoning_context,
    stage_timings,
    emit,
) -> PreparedGraphInput:
    emit("observation_input.start")
    observation_input = snapshot.projection_observation_input(
        target_symbols if target_scoped_input else None
    )
    input_mode = str(observation_input.get("mode") or "full")
    input_symbols = list(observation_input.get("targetSymbols") or [])
    computation_symbols = list(input_symbols)
    if input_mode == "full":
        requested_computation_symbols = {
            str(symbol or "").upper().strip()
            for symbol in (reasoning_context or {}).get(
                "projectionComputationTargetSymbols"
            ) or []
            if str(symbol or "").strip()
        }
        available_symbols = {
            str(getattr(item, "symbol", "") or "").upper().strip()
            for item in list(snapshot.positions or []) + list(snapshot.watchlist or [])
            if str(getattr(item, "symbol", "") or "").strip()
            and not item.is_cash()
        }
        computation_symbols = sorted(
            requested_computation_symbols.intersection(available_symbols)
        )
    emit(
        "observation_input.done",
        inputMode=input_mode,
        targetSymbolCount=len(input_symbols),
    )
    # TypeDB rules consume facts, research claims, and bounded summaries.
    # The full provider archive stays on the monitor snapshot for the
    # research/notification read models and is never copied into this live
    # ABox assembly path.
    emit("external_signal_compaction.start")
    compaction_started = time.perf_counter()
    projection_external_signals = compact_external_signals_for_ontology(
        snapshot.external_signals,
        target_symbols=input_symbols if input_mode == "target-scoped" else None,
        settings=_inputs.settings,
    )
    input_projection = projection_input_summary(
        snapshot.external_signals,
        projection_external_signals,
        target_symbols=input_symbols if input_mode == "target-scoped" else [],
    )
    stage_timings["externalSignalCompactionMs"] = round((time.perf_counter() - compaction_started) * 1000)
    emit(
        "external_signal_compaction.done",
        retainedBytes=int(input_projection.get("projectedExternalSignalBytes") or 0),
        sourceBytes=int(input_projection.get("sourceExternalSignalBytes") or 0),
    )
    graph_input_snapshot = replace(
        snapshot, external_signals=projection_external_signals
    )
    emit("active_tbox.start")
    active_tbox_started = time.perf_counter()
    active_tbox = _inputs.active_tbox_context()
    stage_timings["activeTBoxReadMs"] = int(
        (time.perf_counter() - active_tbox_started) * 1000
    )
    emit(
        "active_tbox.done",
        runtimeMs=stage_timings["activeTBoxReadMs"],
        status=str(active_tbox.get("status") or ""),
    )
    emit("runtime_context.start")
    runtime_context_started = time.perf_counter()

    def context_progress(stage, **details):
        metric = {
            "cache_key.done": "runtimeContextCacheKeyMs",
            "outcome_revision.done": "runtimeContextOutcomeRevisionMs",
            "cache_read.done": "runtimeContextCacheReadMs",
            "cache_revision_verify.done": "runtimeContextCacheRevisionVerifyMs",
            "decision_episodes.done": "runtimeContextDecisionEpisodesMs",
            "metadata.done": "runtimeContextMetadataMs",
            "decision_performance.done": "runtimeContextDecisionPerformanceMs",
            "hypothesis_proposals.done": "runtimeContextHypothesisProposalsMs",
            "hypothesis_lifecycles.done": "runtimeContextHypothesisLifecyclesMs",
            "pipeline_health.done": "runtimeContextPipelineHealthMs",
            "temporal_windows.done": "runtimeContextTemporalWindowsMs",
            "portfolio_lifecycle.done": "runtimeContextPortfolioLifecycleMs",
            "freeze.done": "runtimeContextFreezeMs",
            "cache_write.done": "runtimeContextCacheWriteMs",
            "copy.done": "runtimeContextCopyMs",
        }.get(stage)
        if metric:
            stage_timings[metric] = int(details.get("runtimeMs") or 0)
            if stage in {"freeze.done", "cache_write.done", "copy.done", "cache_key.done",
                         "outcome_revision.done", "cache_read.done", "cache_revision_verify.done"}:
                return
        emit("runtime_context." + str(stage or "unknown"), **details)

    validation_packets = (reasoning_context or {}).get("validationRuntimeContexts")
    context_assembly_started = time.perf_counter()
    if ((reasoning_context or {}).get("validationOnly") is True
            and (reasoning_context or {}).get("validationInputMode") == PAIRED_VALIDATION_INPUT_VERSION
            and validation_packets):
        runtime_context = read_validation_runtime_input(
            validation_packets.get(snapshot.account_id) or {}, snapshot.account_id,
            reasoning_source_snapshot_id(snapshot.account_id, snapshot.generated_at), snapshot.generated_at,
            computation_symbols,
        )
        # Source facts are shared, while each release still owns its TBox and calculator.
        runtime_context["activeTBox"] = active_tbox
        _inputs.last_runtime_contexts[snapshot.account_id] = frozen_projection_runtime_context(runtime_context)
    else:
        runtime_context = _inputs.runtime_context(
            snapshot,
            active_tbox=active_tbox,
            target_symbols=computation_symbols or None,
            progress_callback=context_progress,
        )
    stage_timings["runtimeContextAssemblyMs"] = round(
        (time.perf_counter() - context_assembly_started) * 1000
    )
    enrichment_started = time.perf_counter()
    performance_projection = runtime_context.get("decisionPerformanceProjection") or {}
    if performance_projection.get("required") is False:
        stage_timings["runtimeContextUnusedPortfolioPerformanceExcluded"] = 1
    # The release owns feature semantics, including when replaying another
    # release's immutable observations. Never inherit its calculator version.
    feature_version = str(_inputs.settings.get("_reasoningFeatureSetVersion") or "")
    if feature_version:
        runtime_context["settings"] = {
            **dict(runtime_context.get("settings") or {}),
            "_reasoningFeatureSetVersion": feature_version,
        }
        _inputs.last_runtime_contexts[snapshot.account_id] = frozen_projection_runtime_context(runtime_context)
    if ((reasoning_context or {}).get("validationOnly") is True
            and (reasoning_context or {}).get("validationInputMode") == PAIRED_VALIDATION_INPUT_VERSION):
        packet = dict((reasoning_context or {}).get("validationPortfolioContexts") or {}).get(snapshot.account_id)
        runtime_context["portfolioLifecycle"] = read_validation_portfolio_input(
            packet or {}, snapshot.account_id,
            reasoning_source_snapshot_id(snapshot.account_id, snapshot.generated_at), snapshot.generated_at,
        )
        _inputs.last_runtime_contexts[snapshot.account_id] = frozen_projection_runtime_context(runtime_context)
    source_facts = [
        dict(item)
        for item in (reasoning_context or {}).get("sourceFacts") or []
        if isinstance(item, dict)
    ]
    if source_facts:
        lineage_started = time.perf_counter()
        runtime_context = {
            **dict(runtime_context or {}),
            "reasoningSourceFacts": source_facts,
            "semanticChangeSet": dict(
                (reasoning_context or {}).get("semanticChangeSet") or {}
            ),
        }
        _inputs.last_runtime_contexts[snapshot.account_id] = (
            frozen_projection_runtime_context(runtime_context)
        )
        stage_timings["runtimeContextLineageFreezeMs"] = round((time.perf_counter() - lineage_started) * 1000)
    stage_timings["runtimeContextEnrichmentMs"] = round((time.perf_counter() - enrichment_started) * 1000)
    packet_started = time.perf_counter()
    try:
        runtime_context_packet = pack_projection_runtime_contexts(
            {
                snapshot.account_id: _inputs.last_runtime_contexts.get(
                    snapshot.account_id
                )
                or frozen_projection_runtime_context(runtime_context),
            }
        )
    except ValueError:
        # Graph assembly remains decision-critical. An oversized optional
        # shadow replay packet may skip V2 sampling, but must never block
        # the active V1 projection.
        runtime_context_packet = {}
    stage_timings["runtimeContextPacketMs"] = round((time.perf_counter() - packet_started) * 1000)
    stage_timings["runtimeContextMs"] = int(
        (time.perf_counter() - runtime_context_started) * 1000
    )
    runtime_context_cache = dict(
        _inputs.last_runtime_context_cache_status.get(str(snapshot.account_id or ""))
        or {}
    )
    stage_timings["runtimeContextCacheHit"] = (
        1 if str(runtime_context_cache.get("status") or "") == "hit" else 0
    )
    stage_timings["runtimeContextCacheAgeMs"] = int(
        runtime_context_cache.get("ageMs") or 0
    )
    emit(
        "runtime_context.done",
        runtimeMs=stage_timings["runtimeContextMs"],
        **{key: stage_timings[key] for key in (
            "runtimeContextAssemblyMs", "runtimeContextDecisionEpisodesMs",
            "runtimeContextTemporalWindowsMs", "runtimeContextCacheKeyMs",
            "runtimeContextFreezeMs", "runtimeContextCacheWriteMs", "runtimeContextCopyMs",
            "runtimeContextEnrichmentMs", "runtimeContextLineageFreezeMs", "runtimeContextPacketMs",
        ) if key in stage_timings},
    )
    decision_memory = (
        runtime_context.get("decisionEpisodeProjection")
        if isinstance(runtime_context, dict)
        else {}
    )
    if isinstance(decision_memory, dict):
        stage_timings["decisionEpisodeSourceCount"] = int(
            decision_memory.get("sourceEpisodeCount") or 0
        )
        stage_timings["decisionEpisodeIncludedCount"] = int(
            decision_memory.get("includedEpisodeCount") or 0
        )
        stage_timings["decisionEpisodeDroppedCount"] = int(
            decision_memory.get("droppedEpisodeCount") or 0
        )
    lifecycle_projection = (
        runtime_context.get("hypothesisLifecycleAboxProjection")
        if isinstance(runtime_context, dict)
        else {}
    )
    if isinstance(lifecycle_projection, dict):
        stage_timings["hypothesisLifecycleAboxProjectionMs"] = int(
            lifecycle_projection.get("readMs") or 0
        )
        stage_timings["hypothesisLifecycleAboxRecordCount"] = int(
            lifecycle_projection.get("recordCount") or 0
        )
        stage_timings["hypothesisLifecycleAboxProjectionEnabled"] = (
            1 if lifecycle_projection.get("enabled") else 0
        )

    return PreparedGraphInput(
        observation_input=observation_input,
        input_mode=input_mode,
        input_symbols=input_symbols,
        computation_symbols=computation_symbols,
        projection_external_signals=projection_external_signals,
        input_projection=input_projection,
        graph_input_snapshot=graph_input_snapshot,
        active_tbox=active_tbox,
        runtime_context=runtime_context,
        runtime_context_packet=runtime_context_packet,
    )
