"""Company-side ISF integration placeholder. No internal API is guessed locally."""

from collections.abc import Iterable

from pact_eco.errors import AdapterNotConfiguredError, diagnostic


class ISFOrchestratorAdapter:
    """Fail closed while explicitly reporting unavailable integration capabilities."""

    def __init__(
        self,
        *args,
        required_capabilities: Iterable[str] | None = None,
        available_capabilities: Iterable[str] = (),
        **kwargs,
    ) -> None:
        required = set(required_capabilities or {
            "company_private_mapping_pack", "approved_isf_environment",
        })
        missing = sorted(required.difference(available_capabilities))
        if not missing:
            missing = ["company_private_mapping_pack", "approved_isf_environment"]
        raise AdapterNotConfiguredError(
            diagnostic(
                "PACT-CAP-004",
                "ISF capabilities are unavailable; no orchestration call was constructed.",
                evidence={
                    "backend": kwargs.get("backend", "isf"),
                    "missing_capabilities": missing,
                    "available_local_backends": ["local_mock", "mock_isf"],
                },
                recommended_actions=[
                    "Use local_mock or mock_isf for the complete synthetic workflow.",
                    "Implement C0-C6 integration only from approved internal ISF documentation and mapping packs.",
                ],
                impact={
                    "real_job_submitted": False, "synthetic_result_returned": False,
                    "network_requests": 0,
                },
                owner="eda_admin",
            )
        )
