from __future__ import annotations

import pytest

from rifai import Compiler, VirtualMachine


def _compile(source: str):
    result = Compiler(optimize=False).compile(source, source_name="phase56-sendable.rif")
    assert result.is_success, result.diagnostics
    assert result.module is not None
    return result


def test_sendable_marker_opt_in_allows_structs_in_generic_bounds() -> None:
    source = """
struct Point { x: int, y: int, }
impl Sendable for Point;

fn transfer<T: Sendable>(value: T) -> T {
    return value;
}

let point = Point(20, 22);
let copied = transfer(point);
print(copied.x + copied.y);
"""
    assert VirtualMachine().execute(_compile(source).module).output == ("42",)


def test_primitive_values_are_sendable_without_explicit_marker_impl() -> None:
    source = """
fn transfer<T: Sendable>(value: T) -> T { return value; }
print(transfer(42));
print(transfer(4.5));
print(transfer(true));
print(transfer("safe"));
"""
    assert VirtualMachine().execute(_compile(source).module).output == (
        "42", "4.5", "true", "safe"
    )


def test_typed_arrays_are_sendable_when_the_element_type_is_sendable() -> None:
    source = """
struct Point { x: int, }
impl Sendable for Point;
fn transfer<T: Sendable>(value: T) -> T { return value; }
let points: Point[] = [Point(1), Point(2)];
print(transfer(points)[1].x);
"""
    assert VirtualMachine().execute(_compile(source).module).output == ("2",)


def test_sendable_structs_require_nested_aggregate_opt_in() -> None:
    source = """
struct Inner { value: int, }
struct Outer { inner: Inner, }
impl Sendable for Outer;
fn transfer<T: Sendable>(value: T) -> T { return value; }
let outer = Outer(Inner(42));
transfer(outer);
"""
    result = Compiler().compile(source, source_name="phase56-sendable-nested.rif")
    assert not result.is_success
    assert any(
        "field 'inner' has non-Sendable type 'Inner'" in item.message
        for item in result.diagnostics
    )


def test_nested_aggregate_sendable_conformance_is_order_independent() -> None:
    source = """
struct Inner { value: int, }
struct Outer { inner: Inner, }
impl Sendable for Outer;
impl Sendable for Inner;
fn transfer<T: Sendable>(value: T) -> T { return value; }
let outer = Outer(Inner(42));
print(transfer(outer).inner.value);
"""
    assert VirtualMachine().execute(_compile(source).module).output == ("42",)


def test_sendable_enum_payloads_must_be_sendable() -> None:
    source = """
struct Hidden { value: int, }
enum Message { Number(int), Hidden(Hidden) }
impl Sendable for Message;
"""
    result = Compiler().compile(source, source_name="phase56-sendable-enum.rif")
    assert not result.is_success
    assert any(
        "variant 'Hidden' contains non-Sendable type 'Hidden'" in item.message
        for item in result.diagnostics
    )


def test_generic_aggregate_sendable_checks_concrete_field_arguments() -> None:
    source = """
struct Box<T> { value: T, }
impl Sendable for Box<int>;
fn transfer<T: Sendable>(value: T) -> T { return value; }
let value = Box<int>(42);
print(transfer(value).value);
"""
    assert VirtualMachine().execute(_compile(source).module).output == ("42",)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            "struct Point { x: int, } impl Sendable for Point; impl Sendable for Point;",
            "Duplicate implementation of trait 'Sendable'",
        ),
        (
            "struct Callback { callback: fn()->int, } impl Sendable for Callback;",
            "function and closure values cannot cross actor boundaries",
        ),
        (
            "struct Point { x: int, } impl Sendable for Point { fn bad(self: Point) -> int { return self.x; } }",
            "Sendable is a built-in marker capability",
        ),
        (
            "trait Sendable {}",
            "conflicts with a reserved declaration or built-in constraint",
        ),
    ],
)
def test_invalid_sendable_declarations_fail_during_compilation(source: str, message: str) -> None:
    result = Compiler().compile(source, source_name="phase56-sendable-invalid.rif")
    assert not result.is_success
    assert any(message in item.message for item in result.diagnostics)
