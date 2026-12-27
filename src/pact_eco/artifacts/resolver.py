"""Backend-selecting ArtifactResolver with mandatory hash verification."""

from __future__ import annotations

from pact_eco.artifacts.refs import ArtifactRef
from pact_eco.errors import ArtifactIntegrityError, diagnostic


class ArtifactResolver:
    def __init__(self, stores: dict[str, object]) -> None:
        self.stores = stores

    def resolve(self, ref: ArtifactRef) -> bytes:
        if ref.backend not in self.stores:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-011",
                    f"No ArtifactStore is configured for backend {ref.backend}.",
                    recommended_actions=["Register the correct backend; never reinterpret its locator locally."],
                    owner="platform",
                )
            )
        return self.stores[ref.backend].resolve(ref)

    def get_metadata(self, ref: ArtifactRef) -> ArtifactRef:
        if ref.backend not in self.stores:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-011",
                    f"No ArtifactStore is configured for backend {ref.backend}.",
                    owner="platform",
                )
            )
        return self.stores[ref.backend].get_metadata(ref)

    def verify_hash(self, ref: ArtifactRef) -> bool:
        self.resolve(ref)
        return True
