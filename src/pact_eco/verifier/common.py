"""Shared metric/scenario identity hashes, not acceptance logic."""

from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest
from pact_eco.utils.ids import stable_digest


def scenario_set_hash(design: DesignManifest) -> str:
    return stable_digest("active_scenarios", design.active_scenarios)


def metric_definitions_hash(contract: QoRContract) -> str:
    return stable_digest(
        "metric_definitions",
        contract.units.model_dump(mode="json"),
        contract.scope.model_dump(mode="json"),
        contract.hard_constraints.model_dump(mode="json"),
    )
