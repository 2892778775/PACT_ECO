"""Shared executable contract for LocalOrchestrator and MockISFAdapter."""

from __future__ import annotations

from pact_eco.models.orchestration import FlowRequest
from pact_eco.orchestration.local import make_observation


def exercise_orchestrator_contract(adapter, request: FlowRequest) -> dict:
    checkpoints = {
        "ECO_APPLY": "after_apply",
        "LEGALIZE": "after_legalization",
        "ROUTE": "after_route",
        "EXTRACT": "after_extraction",
        "SIGNOFF": "after_signoff",
    }
    for stage_type, checkpoint in checkpoints.items():
        def handler(stage, flow_request, stage_type=stage_type, checkpoint=checkpoint):
            return make_observation(
                "pending",
                stage.stage_id,
                0,
                checkpoint,
                {"synthetic_stage": float(stage.attempt + 1)},
            )
        adapter.register_handler(stage_type, handler)
    first = adapter.submit(request)
    duplicate = adapter.submit(request)
    assert duplicate.job_id == first.job_id
    assert adapter.submit_count == 1
    adapter.heartbeat(first)
    observations = adapter.execute_all(first)
    receipt = adapter.get_execution_receipt(first)
    assert receipt.complete
    assert receipt.actual_usage["real_licenses"] == 0.0
    assert receipt.actual_usage["apply_executions"] == 1.0
    assert adapter.get_status(first) == "SUCCEEDED"
    assert [obs.checkpoint for obs in observations] == [
        checkpoints[stage.stage_type] for stage in request.stages
    ]
    adapter.release(first)
    assert not adapter.active_job_ids
    return {
        "backend": adapter.backend,
        "job_id": first.job_id,
        "status": adapter.get_status(first),
        "checkpoint_count": len(observations),
        "apply_executions": receipt.actual_usage["apply_executions"],
        "real_licenses": receipt.actual_usage["real_licenses"],
        "receipt_complete": receipt.complete,
        "synthetic": True,
    }
