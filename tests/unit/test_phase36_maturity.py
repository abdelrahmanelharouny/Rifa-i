from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, NativeCompiler, VirtualMachine
from rifai.formatter import format_source
from rifai.lsp import LanguageServer, _position_at


ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "phase36_runtime_parity.rif"


def _open_document(server: LanguageServer, path: Path, source: str) -> str:
    uri = path.resolve().as_uri()
    server.handle_notification(
        "textDocument/didOpen",
        {"textDocument": {"uri": uri, "languageId": "rifai", "version": 1, "text": source}},
    )
    return uri


def test_full_language_feature_set_has_vm_and_native_parity(tmp_path: Path):
    source = EXAMPLE.read_text(encoding="utf-8")
    for optimize in (False, True):
        compiled = Compiler(optimize=optimize).compile(
            source, source_name=str(EXAMPLE)
        )
        assert compiled.is_success, compiled.diagnostics
        assert compiled.module is not None and compiled.ir_module is not None

        expected = (
            "12",
            "record=42",
            "ok:value=40",
            "err:offline",
            "R",
            "🙂",
        )
        vm = VirtualMachine(gc_threshold=1).execute(compiled.module)
        assert vm.output == expected

        if shutil.which("clang") or shutil.which("gcc") or shutil.which("cc"):
            executable = tmp_path / ("phase36-native-opt" if optimize else "phase36-native")
            built = NativeCompiler(gc_threshold=1).compile(
                compiled.ir_module,
                executable,
                optimization=0,
            )
            completed = subprocess.run(
                [str(built.executable_path)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            assert completed.returncode == 0, completed.stderr
            assert tuple(completed.stdout.splitlines()) == expected


def test_phase36_example_formatting_is_stable_and_compilable():
    source = EXAMPLE.read_text(encoding="utf-8")
    formatted = format_source(source)
    assert format_source(formatted) == formatted
    result = Compiler().compile(formatted, source_name=str(EXAMPLE))
    assert result.is_success, result.diagnostics


def test_lsp_resolves_project_local_and_standard_library_imports(tmp_path: Path):
    library = tmp_path / "math.rif"
    library.write_text(
        """
pub fn double(value: int) -> int {
    return value * 2;
}
""".strip() + "\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.rif"
    source = """import "math.rif";
import "@std/iter";
let answer: int = double(21);
let total: int = 0;
for (value in range(1, 4)) {
    total = total + value;
}
print(answer + total);
"""
    main.write_text(source, encoding="utf-8")
    server = LanguageServer()
    uri = _open_document(server, main, source)
    document = server.documents[uri]
    assert document.analysis.semantic is not None
    assert document.analysis.diagnostics == ()

    position = _position_at(source, source.index("double(21)") + 2)
    hover = server.handle_request(
        "textDocument/hover",
        {"textDocument": {"uri": uri}, "position": position},
    )
    assert hover is not None
    assert "double(value: int) -> int" in hover["contents"]["value"]

    completion = server.handle_request(
        "textDocument/completion",
        {
            "textDocument": {"uri": uri},
            "position": _position_at(source, source.index("double(21)") + 2),
        },
    )
    assert any(item.get("filterText") == "double" for item in completion["items"])

    range_completion = server.handle_request(
        "textDocument/completion",
        {
            "textDocument": {"uri": uri},
            "position": _position_at(source, source.index("range(1, 4)") + 2),
        },
    )
    assert any(item.get("filterText") == "range" for item in range_completion["items"])


def test_lsp_reports_type_errors_in_importing_document_coordinates(tmp_path: Path):
    library = tmp_path / "values.rif"
    library.write_text(
        "pub fn text() -> string { return \"wrong\"; }\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.rif"
    source = 'import "values.rif";\nlet answer: int = text();\n'
    main.write_text(source, encoding="utf-8")
    server = LanguageServer()
    uri = _open_document(server, main, source)
    diagnostics = server.take_notifications()[-1]["params"]["diagnostics"]
    assert diagnostics
    assert any(item["range"]["start"]["line"] == 1 for item in diagnostics)


def test_lsp_completes_task_and_actor_keywords_and_types(tmp_path: Path):
    source = "actor Counter { state value: int = 0; fn add(self: Self, amount: int) -> int { return self.value + amount; } }\nprint(42);\n"
    path = tmp_path / "completion.rif"
    server = LanguageServer()
    uri = _open_document(server, path, source)

    completion = server.handle_request(
        "textDocument/completion",
        {
            "textDocument": {"uri": uri},
            "position": _position_at(source, len(source) - 1),
        },
    )
    labels = {item["label"] for item in completion["items"]}
    for keyword in ("task", "scope", "spawn", "await", "cancel", "actor", "send", "ask"):
        assert keyword in labels
    for type_name in ("Task", "Actor"):
        assert type_name in labels
    assert "Counter" in labels

    symbols = server.handle_request(
        "textDocument/documentSymbol",
        {"textDocument": {"uri": uri}},
    )
    actor = next(item for item in symbols if item["name"] == "Counter")
    assert any(item["name"] == "add" for item in actor["children"])

def test_vscode_grammar_covers_current_language_syntax():
    grammar_path = ROOT / "editors" / "vscode" / "syntaxes" / "rifai.tmLanguage.json"
    grammar = json.loads(grammar_path.read_text(encoding="utf-8"))
    patterns = grammar["repository"]
    keywords = patterns["keywords"]["match"]
    operators = patterns["operators"]["match"]
    for word in ("trait", "impl", "in", "type", "pub", "private", "actor", "send", "ask"):
        assert word in keywords
    assert "\\?" in operators
    assert "::" in operators
    assert "Self" in patterns["types"]["match"]
    assert "Actor" in patterns["types"]["match"]
