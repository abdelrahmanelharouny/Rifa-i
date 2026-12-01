from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, Lexer, NativeCompiler, Parser, VirtualMachine
from rifai.formatter import format_source
from rifai.frontend import TryExpression


SOURCE = """
import "@std/result";

fn parse_count(value: int, valid: bool) -> Result<int, string> {
    if (valid) {
        return Result<int, string>.Ok(value);
    }
    return Result<int, string>.Err("invalid input");
}

fn stringify(value: Result<int, string>) -> Result<string, string> {
    let count: int = value?;
    return Result<string, string>.Ok(to_string(count));
}

fn prefix(value: Result<string, string>) -> Result<string, string> {
    let text: string = value?;
    return Result<string, string>.Ok("count=" + text);
}

fn display(value: Result<string, string>) -> string {
    return match (value) {
        Result.Ok(text) => "ok:" + text,
        Result.Err(error) => "err:" + error,
    };
}

print(display(prefix(stringify(parse_count(41, true)))));
print(display(prefix(stringify(parse_count(41, false)))));
"""


def _compile(source: str, *, optimize: bool = False):
    result = Compiler(optimize=optimize).compile(source, source_name="phase34.rif")
    assert result.is_success, result.diagnostics
    assert result.module is not None and result.ir_module is not None
    return result


def test_question_mark_lexes_parses_and_is_exposed_in_the_ast():
    source = """
import "@std/result";
fn convert(value: Result<int, string>) -> Result<string, string> {
    let count: int = value?;
    return Result<string, string>.Ok(to_string(count));
}
"""
    lexical = Lexer(source).scan_tokens()
    assert not lexical.has_errors, lexical.diagnostics
    assert any(item.token_type.name == "QUESTION" and item.lexeme == "?" for item in lexical.tokens)
    parsed = Parser(lexical.tokens).parse()
    assert not parsed.has_errors, parsed.diagnostics
    function = next(item for item in parsed.program.declarations if getattr(item, "name", None) == "convert")
    declaration = function.body.statements[0]
    assert isinstance(declaration.initializer, TryExpression)


def test_question_mark_formatter_is_stable_and_does_not_insert_whitespace():
    source = """
import "@std/result";
fn convert(value: Result<int, string>) -> Result<string, string> {
let count:int=value?;
return Result<string,string>.Ok(to_string(count));
}
"""
    formatted = format_source(source)
    assert "value?" in formatted
    assert format_source(formatted) == formatted


def test_question_mark_propagates_err_across_different_result_success_types():
    compiled = _compile(SOURCE)
    assert VirtualMachine().execute(compiled.module).output == (
        "ok:count=41",
        "err:invalid input",
    )


def test_question_mark_propagates_through_generic_function_specializations():
    source = """
import "@std/result";

fn preserve<T: Display>(value: Result<T, string>) -> Result<T, string> {
    let item: T = value?;
    return Result<T, string>.Ok(item);
}

let success = preserve<int>(Result<int, string>.Ok(42));
let failure = preserve<int>(Result<int, string>.Err("offline"));
print(match (success) {
    Result.Ok(value) => to_string(value),
    Result.Err(error) => error,
});
print(match (failure) {
    Result.Ok(value) => to_string(value),
    Result.Err(error) => error,
});
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42", "offline")


def test_question_mark_supports_user_defined_error_enums():
    source = """
import "@std/result";

enum ParseError { Invalid, Empty }

fn read_value(valid: bool) -> Result<int, ParseError> {
    if (valid) {
        return Result<int, ParseError>.Ok(42);
    }
    return Result<int, ParseError>.Err(ParseError.Invalid);
}

fn use_value(value: Result<int, ParseError>) -> Result<string, ParseError> {
    let item: int = value?;
    return Result<string, ParseError>.Ok(to_string(item));
}

print(match (use_value(read_value(true))) {
    Result.Ok(text) => text,
    Result.Err(error) => "error",
});
print(match (use_value(read_value(false))) {
    Result.Ok(text) => text,
    Result.Err(error) => "error",
});
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42", "error")


def test_result_map_map_err_and_then_or_else_and_unwrap_or_else():
    source = """
import "@std/result";

fn increment(value: int) -> int { return value + 1; }
fn decorate(error: string) -> string { return "wrapped:" + error; }
fn recover(error: string) -> Result<int, string> {
    if (error == "offline") {
        return Result<int, string>.Ok(0);
    }
    return Result<int, string>.Err("unrecoverable");
}
fn length(error: string) -> int { return len(error); }
fn parse_again(value: int) -> Result<int, string> {
    return Result<int, string>.Ok(value * 2);
}

let mapped = map(Result<int, string>.Ok(41), increment);
let mapped_error = map_err(Result<int, string>.Err("offline"), decorate);
let chained = and_then(Result<int, string>.Ok(21), parse_again);
let recovered = or_else(Result<int, string>.Err("offline"), recover);
let fallback = unwrap_or_else(Result<int, string>.Err("offline"), length);

print(match (mapped) {
    Result.Ok(value) => to_string(value),
    Result.Err(error) => error,
});
print(match (mapped_error) {
    Result.Ok(value) => to_string(value),
    Result.Err(error) => error,
});
print(match (chained) {
    Result.Ok(value) => to_string(value),
    Result.Err(error) => error,
});
print(match (recovered) {
    Result.Ok(value) => to_string(value),
    Result.Err(error) => error,
});
print(fallback);
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == (
        "42",
        "wrapped:offline",
        "42",
        "0",
        "7",
    )


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            """
import "@std/result";
let invalid = Result<int, string>.Ok(1)?;
""",
            "only valid inside a function",
        ),
        (
            """
import "@std/result";
fn invalid(value: int) -> Result<int, string> {
    let item = value?;
    return Result<int, string>.Ok(item);
}
""",
            "requires a value of type Result<T, E>",
        ),
        (
            """
import "@std/result";
fn invalid(value: Result<int, string>) -> int {
    let item = value?;
    return item;
}
""",
            "only valid inside a function returning Result<U, E>",
        ),
        (
            """
import "@std/result";
fn invalid(value: Result<int, string>) -> Result<int, int> {
    let item = value?;
    return Result<int, int>.Ok(item);
}
""",
            "Cannot propagate Result error type 'string' into return error type 'int'",
        ),
    ],
)
def test_invalid_question_mark_contexts_are_compile_time_diagnostics(
    source: str, message: str
):
    result = Compiler().compile(source, source_name="phase34-invalid.rif")
    assert not result.is_success
    assert any(message in item.message for item in result.diagnostics)


def test_result_propagation_keeps_the_operand_single_evaluation():
    source = """
import "@std/result";

fn produce() -> Result<int, string> {
    print("called");
    return Result<int, string>.Ok(42);
}
fn consume() -> Result<int, string> {
    let item = produce()?;
    return Result<int, string>.Ok(item);
}
print(match (consume()) {
    Result.Ok(value) => to_string(value),
    Result.Err(error) => error,
});
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("called", "42")


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="Clang/GCC C compiler is not installed",
)
def test_native_result_propagation_matches_vm(tmp_path: Path):
    compiled = _compile(SOURCE)
    expected = VirtualMachine().execute(compiled.module).output
    assert expected == ("ok:count=41", "err:invalid input")

    executable = tmp_path / "phase34-result-native"
    built = NativeCompiler().compile(
        compiled.ir_module,
        executable,
        optimization=0,
        gc_threshold=1,
    )
    result = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert tuple(result.stdout.splitlines()) == expected
