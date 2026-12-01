from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, NativeCompiler, VirtualMachine
from rifai.formatter import format_source


def _compile(source: str):
    result = Compiler(optimize=False).compile(source, source_name="phase33.rif")
    assert result.is_success, result.diagnostics
    assert result.module is not None
    return result


def test_trait_required_and_default_methods_dispatch_for_concrete_receivers():
    source = """
trait Renderable {
    fn render(self: Self) -> string;
    fn describe(self: Self) -> string {
        return "rendered=" + self.render();
    }
}

struct Point { x: int, y: int, }

impl Renderable for Point {
    fn render(self: Point) -> string {
        return to_string(self.x + self.y);
    }
}

fn render_twice<T: Renderable>(value: T) -> string {
    return value.describe();
}

let point = Point(20, 22);
print(point.render());
print(point.describe());
print(render_twice(point));
"""
    compiled = _compile(source)
    output = VirtualMachine().execute(compiled.module).output
    assert output == ("42", "rendered=42", "rendered=42")


def test_trait_method_can_be_overridden_while_default_method_is_inherited():
    source = """
trait Labelled {
    fn label(self: Self) -> string;
    fn bracketed(self: Self) -> string {
        return "[" + self.label() + "]";
    }
}
struct Item { value: int, }
impl Labelled for Item {
    fn label(self: Item) -> string { return to_string(self.value); }
}
let item = Item(42);
print(item.bracketed());
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("[42]",)


def test_method_receiver_expression_is_evaluated_exactly_once():
    source = """
trait Value {
    fn value(self: Self) -> int;
}
struct Number { number: int, }
impl Value for Number {
    fn value(self: Number) -> int { return self.number; }
}
fn make_number() -> Number {
    print("receiver");
    return Number(42);
}
print(make_number().value());
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("receiver", "42")


def test_method_dispatch_supports_concrete_generic_nominal_implementations():
    source = """
trait Readable {
    fn read(self: Self) -> int;
}
struct Box<T: Display> { value: T, }
impl Readable for Box<int> {
    fn read(self: Box<int>) -> int { return self.value; }
}
fn read_value<T: Readable>(value: T) -> int {
    return value.read();
}
let box = Box<int>(42);
print(box.read());
print(read_value(box));
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42", "42")


def test_generic_trait_impl_bounds_are_order_independent():
    source = """
trait Renderable {}
trait Readable {}
struct Box<T: Renderable> { value: T, }
impl Readable for Box<int>;
impl Renderable for int;
let box = Box<int>(42);
print(box.value);
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42",)


def test_legacy_marker_traits_and_generic_constraints_remain_compatible():
    source = """
trait Marker {}
struct Point { value: int, }
impl Marker for Point;
fn preserve<T: Marker>(value: T) -> T { return value; }
print(preserve(Point(42)).value);
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42",)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            """
trait Renderable { fn render(self: Self) -> string; }
struct Point { x: int, }
impl Renderable for Point {}
""",
            "requires method 'render'",
        ),
        (
            """
trait Renderable { fn render(self: Self) -> string; }
struct Point { x: int, }
impl Renderable for Point {
    fn render(self: Point) -> int { return self.x; }
}
""",
            "must return 'string'",
        ),
        (
            """
trait Renderable { fn render(self: Self) -> string; }
struct Point { x: int, }
impl Renderable for Point {
    fn render(self: Point, prefix: string) -> string { return prefix; }
}
""",
            "must use parameter types",
        ),
        (
            """
trait Renderable { fn render(self: Self) -> string; }
struct Point { x: int, }
impl Renderable for Point {
    fn render(self: Point) -> string { return "ok"; }
    fn render(self: Point) -> string { return "again"; }
}
""",
            "more than once",
        ),
        (
            """
trait Renderable { fn render(self: Self) -> string; }
struct Point { x: int, }
impl Renderable for Point {
    fn display(self: Point) -> string { return "ok"; }
}
""",
            "does not declare method 'display'",
        ),
    ],
)
def test_invalid_trait_implementations_are_compile_time_diagnostics(source: str, message: str):
    compiled = Compiler().compile(source, source_name="phase33-invalid.rif")
    assert not compiled.is_success
    assert any(message in item.message for item in compiled.diagnostics)


def test_duplicate_trait_signatures_are_rejected_without_an_implementation():
    source = """
trait Repeated {
    fn value(self: Self) -> int;
    fn value(self: Self) -> int;
}
"""
    result = Compiler().compile(source, source_name="phase33-duplicate-signature.rif")
    assert not result.is_success
    assert any("declares method 'value' more than once" in item.message for item in result.diagnostics)


def test_trait_methods_require_self_receiver_and_reject_generic_method_definitions():
    invalid_receiver = """
trait Bad { fn render(value: Self) -> string; }
struct Point { x: int, }
impl Bad for Point {}
"""
    result = Compiler().compile(invalid_receiver, source_name="phase33-receiver.rif")
    assert not result.is_success
    assert any("first parameter as 'self: Self'" in item.message for item in result.diagnostics)

    generic_method = """
trait Bad {
    fn convert<T>(self: Self, value: T) -> string;
}
"""
    result = Compiler().compile(generic_method, source_name="phase33-generic-method.rif")
    assert not result.is_success
    assert any("Generic trait methods are not supported" in item.message for item in result.diagnostics)


def test_missing_trait_constraint_is_rejected_even_when_method_name_exists():
    source = """
trait Renderable { fn render(self: Self) -> string; }
struct Point { x: int, }
impl Renderable for Point {
    fn render(self: Point) -> string { return "point"; }
}
struct Other { x: int, }
fn render<T: Renderable>(value: T) -> string { return value.render(); }
print(render(Other(1)));
"""
    result = Compiler().compile(source, source_name="phase33-bound.rif")
    assert not result.is_success
    assert any("does not satisfy constraint 'Renderable'" in item.message for item in result.diagnostics)


def test_ambiguous_same_named_trait_methods_for_one_receiver_are_diagnostics():
    source = """
trait First { fn value(self: Self) -> int; }
trait Second { fn value(self: Self) -> int; }
struct Item { n: int, }
impl First for Item { fn value(self: Item) -> int { return self.n; } }
impl Second for Item { fn value(self: Item) -> int { return self.n + 1; } }
let item = Item(41);
print(item.value());
"""
    result = Compiler().compile(source, source_name="phase33-ambiguous.rif")
    assert not result.is_success
    assert any("Ambiguous method 'value'" in item.message for item in result.diagnostics)


def test_enum_variant_calls_are_not_misclassified_as_trait_methods():
    source = """
enum Status { Ready, Failed(string) }
enum Option<T> { Some(T), None }
let failed = Status.Failed("offline");
let status: Status = Status.Ready;
let some: Option<int> = Option<int>.Some(42);
let inferred: Option<int> = Option.Some(42);
print(match (failed) {
    Status.Failed(message) => message,
    Status.Ready => "ready",
});
print(match (status) {
    Status.Failed(message) => message,
    Status.Ready => "ready",
});
print(match (some) {
    Option.Some(value) => to_string(value),
    Option.None => "none",
});
print(match (inferred) {
    Option.Some(value) => to_string(value),
    Option.None => "none",
});
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("offline", "ready", "42", "42")


def test_method_calls_work_through_imported_traits_and_aliases(tmp_path: Path):
    (tmp_path / "traits.rif").write_text(
        """
trait Renderable {
    fn render(self: Self) -> string;
}
""",
        encoding="utf-8",
    )
    source = """
import "traits.rif" as contracts;
struct Point { x: int, }
struct Wrapper<T: contracts::Renderable> { value: T, }
impl contracts::Renderable for Point {
    fn render(self: Point) -> string { return to_string(self.x); }
}
fn display<T: contracts::Renderable>(value: T) -> string { return value.render(); }
let wrapper = Wrapper<Point>(Point(42));
print(display(Point(42)));
print(wrapper.value.render());
"""
    path = tmp_path / "main.rif"
    compiled = Compiler(optimize=False).compile(source, source_name=str(path))
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None
    assert VirtualMachine().execute(compiled.module).output == ("42", "42")


def test_trait_syntax_round_trips_through_source_formatter():
    source = """
trait Renderable{fn render(self:Self)->string;}
struct Point{x:int,}
impl Renderable for Point{fn render(self:Point)->string{return "point";}}
"""
    formatted = format_source(source)
    assert "trait Renderable {" in formatted
    assert "impl Renderable for Point {" in formatted
    assert format_source(formatted) == formatted


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="Clang/GCC C compiler is not installed",
)
def test_trait_method_static_dispatch_matches_vm_in_native_backend(tmp_path: Path):
    source = """
trait Renderable {
    fn render(self: Self) -> string;
    fn describe(self: Self) -> string { return "value=" + self.render(); }
}
struct Point { x: int, }
impl Renderable for Point {
    fn render(self: Point) -> string { return to_string(self.x); }
}
fn show<T: Renderable>(value: T) -> string { return value.describe(); }
print(show(Point(42)));
"""
    compiled = Compiler(optimize=False).compile(source, source_name="phase33-native.rif")
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None and compiled.ir_module is not None
    expected = VirtualMachine().execute(compiled.module).output
    assert expected == ("value=42",)

    executable = tmp_path / "phase33-trait-native"
    built = NativeCompiler().compile(compiled.ir_module, executable, optimization=0)
    result = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert tuple(result.stdout.splitlines()) == expected
