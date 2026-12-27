from __future__ import annotations

import pytest

from pact_eco.artifacts.local_store import LocalArtifactStore
from pact_eco.artifacts.resolver import ArtifactResolver
from pact_eco.errors import ArtifactIntegrityError


def test_artifact_roundtrip_hash_and_protected_retention(tmp_path):
    store = LocalArtifactStore(tmp_path)
    ref = store.put_json("baseline", "baseline", {"synthetic": True, "value": 1}, protected=True)
    assert store.resolve(ref) == b'{\n  "synthetic": true,\n  "value": 1\n}\n'
    assert store.get_metadata(ref).retention.protected
    assert store.verify_hash(ref)
    retained = store.retain(ref.model_copy(update={"retention": ref.retention.model_copy(update={"protected": False})}))
    assert retained.retention.protected


def test_g44_hash_mismatch_rejected(tmp_path):
    store = LocalArtifactStore(tmp_path)
    ref = store.put_json("change", "change_set", {"synthetic": True})
    target = tmp_path / ref.locator
    target.write_text('{"synthetic": false}\n', encoding="utf-8")
    with pytest.raises(ArtifactIntegrityError) as error:
        store.resolve(ref)
    assert error.value.diagnostic.error_code == "PACT-DATA-006"


def test_g44_backend_switch_requires_matching_store(tmp_path):
    store = LocalArtifactStore(tmp_path)
    resolver = ArtifactResolver({"local": store})
    ref = store.put_json("change", "change_set", {"synthetic": True})
    with pytest.raises(ArtifactIntegrityError) as error:
        resolver.resolve(ref.model_copy(update={"backend": "isf"}))
    assert error.value.diagnostic.error_code == "PACT-DATA-011"


def test_artifact_path_traversal_rejected(tmp_path):
    store = LocalArtifactStore(tmp_path)
    ref = store.put_json("log", "log", {"synthetic": True})
    with pytest.raises(ArtifactIntegrityError):
        store.resolve(ref.model_copy(update={"locator": "../outside.json"}))
