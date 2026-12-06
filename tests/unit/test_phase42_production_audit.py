from __future__ import annotations

import tomllib
from pathlib import Path

import rifai


ROOT = Path(__file__).resolve().parents[2]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_phase42_package_metadata_and_runtime_version_match() -> None:
    project = tomllib.loads(_read("pyproject.toml"))["project"]
    assert project["name"] == "rifai"
    assert project["version"] == rifai.__version__ == "0.57.0"
    assert project["requires-python"] == ">=3.11"
    assert project["dependencies"] == []


def test_language_spec_and_ebnf_include_guarded_match_contract() -> None:
    spec = _read("docs/language-spec.md")
    grammar = _read("docs/grammar.ebnf")

    assert "Bytecode v11 — Phase 56" in spec
    assert "Phase 54" in spec
    assert "Guarded arms do not contribute to exhaustiveness" in spec
    assert 'match_arm            ::= pattern guard_clause? "=>" expression ;' in grammar
    assert 'guard_clause         ::= "if" expression ;' in grammar
    assert "actor_decl" in grammar
    assert "actor_state_field" in grammar
    assert "send" in grammar and "ask" in grammar
    assert "Sendable" in grammar


def test_architecture_matches_current_native_target_contract() -> None:
    architecture = _read("docs/architecture.md")
    native = _read("docs/native-backend.md")

    assert "The initial native target intentionally supports a scalar subset" not in architecture
    assert "arbitrary-precision" in architecture
    assert "First-class function values" in native
    assert "Homogeneous arrays, including nested arrays" in native
    assert "guarded enum-match arms" in native


def test_feature_freeze_and_publication_gates_are_documented() -> None:
    report = _read("docs/phase42-report.md")
    release = _read("docs/release-process.md")

    assert "frozen for the 1.0 candidate" in report
    assert "no Python package license" in report
    assert "1.0 candidate feature freeze" in release
    assert "bytecode v9" in release.lower()
    assert "v1–v9" in release
    assert "closed effect rows" in release
    assert "PYPI_PUBLISH_ENABLED=true" in release
