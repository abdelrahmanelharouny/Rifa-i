from __future__ import annotations

import json
import tomllib
from pathlib import Path

import rifai


ROOT = Path(__file__).resolve().parents[2]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_python_distribution_versions_and_scripts_are_consistent() -> None:
    project = tomllib.loads(_read("pyproject.toml"))["project"]

    assert project["name"] == "rifai"
    assert project["version"] == rifai.__version__ == "0.59.0"
    assert project["requires-python"] == ">=3.11"
    assert set(project["scripts"]) == {
        "rifai",
        "rifai-lsp",
        "rifai-repl",
        "rifai-fmt",
        "rifai-test",
        "rifai-twinspec",
        "rifai-assure",
        "rifai-schedule-explore",
    }
    assert project["urls"]["Repository"].endswith("/Rifa-i")


def test_distribution_declares_all_runtime_assets() -> None:
    metadata = tomllib.loads(_read("pyproject.toml"))
    package_data = metadata["tool"]["setuptools"]["package-data"]

    assert package_data["rifai"] == ["stdlib_modules/*.rif"]
    assert package_data["rifai.native"] == ["runtime.c"]

    resources = Path(rifai.__file__).parent
    for module in (
        "core.rif",
        "math.rif",
        "strings.rif",
        "collections.rif",
        "convert.rif",
        "io.rif",
        "iter.rif",
        "result.rif",
        "option.rif",
    ):
        assert (resources / "stdlib_modules" / module).is_file()
    assert (resources / "native" / "runtime.c").is_file()


def test_current_documentation_matches_workspace_and_bytecode_features() -> None:
    package_docs = _read("docs/package-manager.md")
    architecture = _read("docs/architecture.md")

    assert "local path dependencies are supported" in package_docs
    assert "published packages cannot contain path dependencies" in package_docs
    assert "portable bytecode format (v11)" in package_docs
    assert "versions 1 through 11" in architecture
    assert "bytecode v11" in architecture
    assert "short-circuit evaluation" in architecture
    assert "Phase 40" in architecture


def test_release_workflow_uses_a_safe_opt_in_for_pypi() -> None:
    workflow = _read(".github/workflows/release.yml")

    assert "release:" in workflow
    assert "types: [published]" in workflow
    assert "vars.PYPI_PUBLISH_ENABLED == 'true'" in workflow
    assert "id-token: write" in workflow
    assert "pypa/gh-action-pypi-publish@release/v1" in workflow
    assert "RELEASE_TAG" in workflow
    assert "actions/setup-node@v4" in workflow


def test_release_documentation_records_manual_publisher_prerequisites() -> None:
    release_docs = _read("docs/release-process.md")

    assert "PYPI_PUBLISH_ENABLED=true" in release_docs
    assert "Trusted Publisher" in release_docs
    assert "license and ownership terms" in release_docs


def test_vscode_extension_manifest_has_repository_and_runtime_client() -> None:
    package = json.loads(_read("editors/vscode/package.json"))

    assert package["repository"]["url"].endswith("/Rifa-i.git")
    assert package["dependencies"]["vscode-languageclient"]
    assert package["engines"]["vscode"]
