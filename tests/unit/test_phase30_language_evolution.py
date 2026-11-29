from __future__ import annotations

from pathlib import Path

import pytest

from rifai import Compiler, Lexer, Parser, VirtualMachine


def test_user_defined_marker_traits_constrain_generic_functions():
    source = """
trait Renderable {}
struct Point { x: int, }
impl Renderable for Point;

fn preserve<T: Renderable>(value: T) -> T {
    return value;
}

let point = preserve(Point(42));
print(point.x);
"""
    lexical = Lexer(source).scan_tokens()
    assert not lexical.has_errors, lexical.diagnostics
    parsed = Parser(lexical.tokens).parse()
    assert not parsed.has_errors, parsed.diagnostics
    compiled = Compiler().compile(source, source_name="phase30-traits.rif")
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None
    assert VirtualMachine().execute(compiled.module).output == ("42",)


def test_user_defined_marker_trait_rejects_non_conforming_type():
    source = """
trait Renderable {}
struct Point { x: int, }
fn preserve<T: Renderable>(value: T) -> T { return value; }
let point = preserve(Point(42));
"""
    compiled = Compiler().compile(source, source_name="phase30-traits-negative.rif")
    assert not compiled.is_success
    assert any("does not satisfy constraint 'Renderable'" in item.message for item in compiled.diagnostics)


def test_marker_trait_implementation_supports_generic_nominal_instances():
    source = """
trait Printable {}
struct Box<T: Display> { value: T, }
impl Printable for Box<int>;
fn preserve<T: Printable>(value: T) -> T { return value; }
let box = preserve(Box<int>(9));
print(box.value);
"""
    compiled = Compiler().compile(source, source_name="phase30-generic-traits.rif")
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None
    assert VirtualMachine().execute(compiled.module).output == ("9",)


def test_duplicate_and_unknown_trait_implementations_are_diagnostics():
    duplicate = """
trait Marker {}
struct Point { x: int, }
impl Marker for Point;
impl Marker for Point;
"""
    compiled = Compiler().compile(duplicate, source_name="phase30-duplicate-trait.rif")
    assert not compiled.is_success
    assert any("Duplicate implementation" in item.message for item in compiled.diagnostics)

    unknown = "impl Missing for int;"
    compiled = Compiler().compile(unknown, source_name="phase30-unknown-trait.rif")
    assert not compiled.is_success
    assert any("Unknown trait 'Missing'" in item.message for item in compiled.diagnostics)


def test_result_module_provides_typed_success_and_failure_values(tmp_path: Path):
    source = """
import "@std/result";
let success: Result<int, string> = Result<int, string>.Ok(42);
let failure: Result<int, string> = Result<int, string>.Err("offline");
print(is_ok(success));
print(is_err(failure));
print(unwrap_or(success, 0));
print(unwrap_or(failure, 7));
print(error_or(success, "fallback"));
print(error_or(failure, "fallback"));
"""
    main = tmp_path / "main.rif"
    compiled = Compiler().compile(source, source_name=str(main))
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None
    assert VirtualMachine().execute(compiled.module).output == (
        "true", "true", "42", "7", "fallback", "offline"
    )
