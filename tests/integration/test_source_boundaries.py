from __future__ import annotations

import ast
from pathlib import Path


def test_core_has_no_isf_sdk_or_company_absolute_path_dependency(project_root):
    source_root = project_root / "src/pact_eco"
    forbidden_imports = {"isf", "isf_sdk", "primetime", "pt_shell"}
    for path in source_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = {alias.name.split(".")[0] for alias in node.names}
                assert not names.intersection(forbidden_imports), path
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_imports, path
        text = path.read_text(encoding="utf-8")
        assert "D:\\Project" not in text
        assert "D:\\Career" not in text
        assert "autoTuner" not in text
