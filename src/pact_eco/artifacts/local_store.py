"""Hash-verified local ArtifactStore with atomic writes and protected baselines."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path, PurePosixPath

from pact_eco.artifacts.refs import ArtifactRef, RetentionPolicy
from pact_eco.errors import ArtifactIntegrityError, diagnostic


class LocalArtifactStore:
    backend = "local"

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def put_json(
        self,
        artifact_id: str,
        artifact_type: str,
        value: dict,
        *,
        confidentiality: str = "synthetic",
        protected: bool = False,
    ) -> ArtifactRef:
        payload = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8")
        return self.put_bytes(
            artifact_id,
            artifact_type,
            payload,
            suffix=".json",
            confidentiality=confidentiality,
            protected=protected,
        )

    def put_bytes(
        self,
        artifact_id: str,
        artifact_type: str,
        payload: bytes,
        *,
        suffix: str = ".bin",
        confidentiality: str = "synthetic",
        protected: bool = False,
    ) -> ArtifactRef:
        locator = PurePosixPath(artifact_type, f"{artifact_id}{suffix}")
        target = self.root.joinpath(*locator.parts)
        metadata = target.with_suffix(target.suffix + ".meta.json")
        digest = hashlib.sha256(payload).hexdigest()
        ref = ArtifactRef(
            artifact_id=artifact_id,
            artifact_type=artifact_type,
            backend="local",
            locator=locator.as_posix(),
            hash=digest,
            size_bytes=len(payload),
            confidentiality=confidentiality,
            retention=RetentionPolicy(protected=protected),
        )
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            self._atomic_write(target, payload)
            self._atomic_write(
                metadata,
                (json.dumps(ref.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            )
        return ref

    def resolve(self, ref: ArtifactRef) -> bytes:
        self._validate_backend(ref)
        target = self._path(ref)
        try:
            payload = target.read_bytes()
        except OSError as error:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-004",
                    f"Artifact {ref.artifact_id} cannot be resolved.",
                    evidence={"artifact_id": ref.artifact_id, "detail": str(error)},
                    recommended_actions=["Restore the referenced artifact from the configured backend."],
                    owner="user",
                )
            ) from error
        actual = hashlib.sha256(payload).hexdigest()
        if actual != ref.hash:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-006",
                    f"Artifact hash mismatch for {ref.artifact_id}; use is refused.",
                    evidence={"expected_sha256": ref.hash, "actual_sha256": actual},
                    impact={"artifact": "rejected", "baseline": "unchanged"},
                    recommended_actions=["Re-fetch the artifact and verify backend/type/schema before retrying."],
                    owner="platform",
                )
            )
        return payload

    def get_metadata(self, ref: ArtifactRef) -> ArtifactRef:
        self._validate_backend(ref)
        target = self._path(ref)
        metadata = target.with_suffix(target.suffix + ".meta.json")
        try:
            stored = ArtifactRef.model_validate_json(metadata.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-007",
                    f"Artifact metadata is missing or invalid for {ref.artifact_id}.",
                    recommended_actions=["Re-register the artifact and verify its schema."],
                    owner="platform",
                )
            ) from error
        if stored != ref:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-008",
                    f"Artifact metadata mismatch for {ref.artifact_id}.",
                    recommended_actions=["Check backend, artifact type, confidentiality, and retention."],
                    owner="platform",
                )
            )
        self.resolve(ref)
        return stored

    def verify_hash(self, ref: ArtifactRef) -> bool:
        self.resolve(ref)
        return True

    def retain(self, ref: ArtifactRef) -> ArtifactRef:
        retained = ref.model_copy(deep=True)
        retained.retention.protected = True
        target = self._path(ref)
        metadata = target.with_suffix(target.suffix + ".meta.json")
        self._atomic_write(
            metadata,
            (json.dumps(retained.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        return retained

    def release(self, ref: ArtifactRef) -> None:
        # M2 never deletes evidence or protected artifacts; lifecycle GC belongs to M6.
        self.get_metadata(ref)

    def _path(self, ref: ArtifactRef) -> Path:
        locator = PurePosixPath(ref.locator)
        if locator.is_absolute() or ".." in locator.parts:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-009",
                    "Artifact locator must be relative and confined to its backend.",
                    recommended_actions=["Use an opaque relative ArtifactRef locator."],
                    owner="platform",
                )
            )
        return self.root.joinpath(*locator.parts)

    def _validate_backend(self, ref: ArtifactRef) -> None:
        if ref.backend != self.backend:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-010",
                    f"Artifact backend {ref.backend} cannot be resolved by {self.backend}.",
                    recommended_actions=["Select the matching ArtifactResolver backend."],
                    owner="platform",
                )
            )

    @staticmethod
    def _atomic_write(path: Path, payload: bytes) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
