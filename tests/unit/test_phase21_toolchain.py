from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

import pytest

from rifai.compiler import Compiler
from rifai.formatter import FormatError, format_source
from rifai.repl import run_repl
from rifai.testing import run_language_test
from rifai.vm.dap import RifaIDebugAdapter
from rifai.vm.debugger import InteractiveDebugger
from rifai.vm.inspection import InspectionError, resolve_inspection
from rifai.vm.machine import VirtualMachine


def test_formatter_is_idempotent_and_preserves_comments_and_strings() -> None:
    source = 'fn add(a: int,b: int)->int{ // sum\nreturn a+b;\n}\nprint("a  b");'
    formatted = format_source(source)
    assert "fn add(a: int, b: int) -> int {" in formatted
    assert "// sum" in formatted
    assert '"a  b"' in formatted
    assert format_source(formatted) == formatted


def test_formatter_rejects_invalid_syntax() -> None:
    with pytest.raises(FormatError):
        format_source("let value: int = ;\n")


def test_repl_keeps_state_between_submissions_and_supports_commands() -> None:
    inputs = iter(["let total: int = 2;", "print(total * 3);", ":history", ":quit"])
    output: list[str] = []
    assert run_repl(input_fn=lambda _: next(inputs), output_fn=output.append) == 0
    rendered = "\n".join(output)
    assert "6" in output
    assert "let total: int = 2;" in rendered
    assert "print(total * 3);" in rendered


def test_language_test_runner_checks_golden_output(tmp_path: Path) -> None:
    program = tmp_path / "answer.rif"
    program.write_text("print(40 + 2);\n", encoding="utf-8")
    program.with_suffix(".rif.out").write_text("42\n", encoding="utf-8")
    result = run_language_test(program)
    assert result.passed is True
    assert result.message == "output matched"


def test_language_test_runner_checks_expected_compile_error(tmp_path: Path) -> None:
    program = tmp_path / "invalid.rif"
    program.write_text("let value: int = true;\n", encoding="utf-8")
    program.with_suffix(".rif.err").write_text("bool", encoding="utf-8")
    result = run_language_test(program)
    assert result.passed is True


def test_safe_inspection_resolves_struct_field_and_array_index() -> None:
    source = "struct Point { x: int }\nlet p: Point = Point(1);\nlet values: int[] = [7, 9];\n"
    compiled = Compiler().compile(source)
    assert compiled.is_success and compiled.module is not None
    result = VirtualMachine().execute(compiled.module)
    value, type_name = resolve_inspection("p.x", (), result.globals)
    assert (value, type_name) == (1, "int")
    value, type_name = resolve_inspection("values[1]", (), result.globals)
    assert (value, type_name) == (9, "int")


def test_safe_inspection_rejects_arbitrary_expression_and_malformed_indexes() -> None:
    with pytest.raises(InspectionError):
        resolve_inspection("__import__('os')", (), {})
    with pytest.raises(InspectionError):
        resolve_inspection("values[1", (), {})


def test_debugger_watch_reports_values_at_breakpoints() -> None:
    source = "let values: int[] = [10, 20];\nprint(values[1]);\n"
    compiled = Compiler(optimize=False).compile(source, source_name="watch.rif")
    assert compiled.is_success and compiled.module is not None
    commands = iter(["continue", "watch values[1]", "continue"])
    output: list[str] = []
    debugger = InteractiveDebugger(
        compiled.module,
        source,
        source_name="watch.rif",
        breakpoints=[2],
        input_fn=lambda _: next(commands),
        output_fn=output.append,
    )
    result = debugger.run()
    assert result.aborted is False
    assert result.execution is not None
    assert result.execution.output == ("20",)
    assert any("Watching values[1]: 20 (int)" in line for line in output)


def test_dap_evaluate_supports_safe_array_paths_without_executing_code() -> None:
    source = "let values: int[] = [40, 42];\nprint(values[1]);\n"
    compiled = Compiler(optimize=False).compile(source)
    assert compiled.is_success and compiled.module is not None
    snapshots = []
    VirtualMachine().execute(compiled.module, on_instruction=snapshots.append)
    paused = next(item for item in snapshots if item.instruction.location and item.instruction.location.line == 2)
    writer = BytesIO()
    adapter = RifaIDebugAdapter(BytesIO(), writer)
    adapter._paused_snapshot = paused
    adapter._handle_evaluate({"seq": 1, "command": "evaluate"}, {"expression": "values[1]"})
    payload = writer.getvalue().split(b"\r\n\r\n", 1)[1]
    response = json.loads(payload.decode("utf-8"))
    assert response["success"] is True
    assert response["body"]["result"] == "42"
    adapter._paused_snapshot = paused
    writer.seek(0)
    writer.truncate(0)
    adapter._handle_evaluate({"seq": 2, "command": "evaluate"}, {"expression": "__import__('os')"})
    rejected = json.loads(writer.getvalue().split(b"\r\n\r\n", 1)[1].decode("utf-8"))
    assert rejected["success"] is False
