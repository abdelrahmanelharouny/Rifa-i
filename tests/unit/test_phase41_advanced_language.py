from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, NativeCompiler, Parser, Lexer, VirtualMachine
from rifai.formatter import format_source
from rifai.frontend.ast_nodes import MatchExpression, MatchArm, format_ast


def _compile(source: str, *, optimize: bool = True):
    result = Compiler(optimize=optimize).compile(
        source, source_name="phase41-advanced-language.rif"
    )
    assert result.is_success, result.diagnostics
    assert result.module is not None and result.ir_module is not None
    return result


SOURCE = """
enum Message { Number(int), Text(string), Empty }

let guard_calls: int = 0;
fn is_large(value: int) -> bool {
    guard_calls = guard_calls + 1;
    return value > 5;
}
fn describe(message: Message) -> string {
    return match (message) {
        Message.Number(value) if value < 0 => "negative",
        Message.Number(value) if value == 0 => "zero",
        Message.Number(value) if is_large(value) => "positive",
        Message.Number(value) => "fallback-number",
        Message.Text(text) if len(text) == 0 => "empty-text",
        Message.Text(text) => text,
        Message.Empty => "empty",
    };
}
print(describe(Message.Number(-3)));
print(describe(Message.Number(0)));
print(describe(Message.Number(8)));
print(describe(Message.Number(3)));
print(describe(Message.Text("")));
print(describe(Message.Text("hello")));
print(describe(Message.Empty));
print(guard_calls);
"""

EXPECTED = (
    "negative", "zero", "positive", "fallback-number",
    "empty-text", "hello", "empty", "2",
)


def test_guarded_match_payload_bindings_and_lazy_guard_evaluation():
    for optimize in (False, True):
        compiled = _compile(SOURCE, optimize=optimize)
        assert VirtualMachine(gc_threshold=1).execute(compiled.module).output == EXPECTED


def test_guarded_wildcard_falls_through_and_does_not_cover_exhaustiveness():
    source = """
enum State { Ready, Waiting, Failed }
fn label(state: State) -> string {
    return match (state) {
        State.Ready => "ready",
        _ if state == State.Waiting => "waiting",
        State.Waiting => "waiting-fallback",
        State.Failed => "failed",
    };
}
print(label(State.Ready));
print(label(State.Waiting));
print(label(State.Failed));
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == (
        "ready", "waiting", "failed"
    )


def test_match_guard_is_parsed_exposed_in_ast_and_formatted_stably():
    source = """
enum Value { Number(int), Empty }
let result = match (Value.Number(4)) {
    Value.Number(n) if n > 0 => "positive",
    Value.Number(n) => "non-positive",
    Value.Empty => "empty",
};
"""
    lexed = Lexer(source).scan_tokens()
    assert not lexed.has_errors, lexed.diagnostics
    parsed = Parser(lexed.tokens).parse()
    assert not parsed.has_errors, parsed.diagnostics
    match = next(
        item.initializer for item in parsed.program.declarations
        if getattr(item, "name", None) == "result"
    )
    assert isinstance(match, MatchExpression)
    first, second, third = match.arms
    assert isinstance(first, MatchArm) and first.guard is not None
    assert second.guard is None and third.guard is None
    formatted = format_source(source)
    assert "if n > 0 =>" in formatted
    assert format_source(formatted) == formatted
    assert "guard:" in format_ast(match)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            """
enum Choice { Number(int), Empty }
let item = match (Choice.Number(1)) {
    Choice.Number(value) if value => "yes",
    Choice.Empty => "empty",
};
""",
            "A match guard must have type 'bool'",
        ),
        (
            """
enum Choice { Number(int), Empty }
let item = match (Choice.Number(1)) {
    Choice.Number(value) if value > 0 => "yes",
    Choice.Empty if true => "empty",
};
""",
            "Non-exhaustive match; missing variant(s): Empty, Number",
        ),
        (
            """
enum Choice { Number(int), Empty }
let item = match (Choice.Number(1)) {
    Choice.Number(value) => "covered",
    Choice.Number(other) if other > 0 => "unreachable",
    Choice.Empty => "empty",
};
""",
            "Unreachable match arm for 'Choice.Number'",
        ),
        (
            """
enum Choice { Number(int), Empty }
let item = match (Choice.Number(1)) {
    Choice.Number(value) if value > 0 => "yes",
    Choice.Empty if false => "empty",
};
""",
            "Non-exhaustive match; missing variant(s): Empty, Number",
        ),
    ],
)
def test_invalid_guards_and_non_exhaustive_matches_are_compile_time_errors(
    source: str, message: str
):
    result = Compiler().compile(source, source_name="phase41-invalid.rif")
    assert not result.is_success
    assert any(message in item.message for item in result.diagnostics), result.diagnostics


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="Clang/GCC C compiler is not installed",
)
@pytest.mark.parametrize("optimize", [False, True])
def test_native_guarded_match_matches_vm(tmp_path: Path, optimize: bool):
    compiled = _compile(SOURCE, optimize=optimize)
    expected = VirtualMachine(gc_threshold=1).execute(compiled.module).output
    executable = tmp_path / ("phase41-native-opt" if optimize else "phase41-native")
    built = NativeCompiler(gc_threshold=1).compile(
        compiled.ir_module, executable, optimization=0
    )
    completed = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
    assert tuple(completed.stdout.splitlines()) == expected == EXPECTED

    
def test_phase41_guarded_matching_example_compiles_and_runs():
    example_path = Path(__file__).resolve().parents[2] / "examples" / "phase41_guarded_matching.rif"
    source = example_path.read_text(encoding="utf-8")
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == (
        "negative code",
        "zero code",
        "large code",
        "ordinary code",
        "empty text",
        "connected",
        "empty signal",
    )
