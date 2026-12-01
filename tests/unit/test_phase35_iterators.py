from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, Lexer, NativeCompiler, Parser, VirtualMachine
from rifai.formatter import format_source
from rifai.frontend.ast_nodes import ForInStatement


def _compile(source: str, *, optimize: bool = True):
    result = Compiler(optimize=optimize).compile(
        source, source_name="phase35-iterators.rif"
    )
    assert result.is_success, result.diagnostics
    assert result.module is not None and result.ir_module is not None
    return result


STANDARD_SOURCE = """
import "@std/iter";

fn sum<I: Iterator>(values: I) -> int {
    let total: int = 0;
    for (value in values) {
        total = total + value;
    }
    return total;
}

print(sum(range(1, 5)));
for (character in chars("Aé🙂")) {
    print(character);
}
let nested: int[][] = [[1, 2], [3, 4]];
for (row in nested) {
    print(row[1]);
}
"""


CUSTOM_SOURCE = """
import "@std/iter";

struct Cursor {
    values: string[],
    index: int,
}

impl Iterator for Cursor {
    type Item = string;

    fn has_next(self: Cursor) -> bool {
        return self.index < len(self.values);
    }

    fn next(self: Cursor) -> string {
        let value: string = self.values[self.index];
        self.index = self.index + 1;
        return value;
    }
}

let factory_calls: int = 0;
fn make_cursor() -> Cursor {
    factory_calls = factory_calls + 1;
    return Cursor(["first", "skip", "second", "stop", "unseen"], 0);
}

for (value in make_cursor()) {
    if (value == "skip") {
        continue;
    }
    if (value == "stop") {
        break;
    }
    print(value);
}
print(factory_calls);
"""


@pytest.mark.parametrize("optimize", [False, True])
def test_range_and_string_iterators_work_in_generic_functions(optimize: bool):
    compiled = _compile(STANDARD_SOURCE, optimize=optimize)
    expected = ("10", "A", "é", "🙂", "2", "4")
    assert VirtualMachine().execute(compiled.module).output == expected


def test_user_defined_iterator_uses_associated_item_and_preserves_loop_control():
    compiled = _compile(CUSTOM_SOURCE)
    assert VirtualMachine().execute(compiled.module).output == (
        "first",
        "second",
        "1",
    )


def test_iterator_expression_is_evaluated_once_and_next_runs_only_for_entered_items():
    source = """
import "@std/iter";

struct Counter {
    current: int,
    end: int,
}
impl Iterator for Counter {
    type Item = int;
    fn has_next(self: Counter) -> bool { return self.current < self.end; }
    fn next(self: Counter) -> int {
        let value: int = self.current;
        self.current = self.current + 1;
        return value;
    }
}
let calls: int = 0;
fn make_counter() -> Counter {
    calls = calls + 1;
    return Counter(0, 5);
}
for (value in make_counter()) {
    if (value == 2) { break; }
    print(value);
}
print(calls);
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("0", "1", "1")


def test_for_in_parser_keeps_a_typed_source_level_node_and_formatter_is_stable():
    source = """
trait Iterator {
type Item;
fn has_next(self: Self) -> bool;
fn next(self: Self) -> Self::Item;
}
struct Cursor { index: int, }
impl Iterator for Cursor {
type Item = int;
fn has_next(self: Cursor) -> bool { return self.index < 1; }
fn next(self: Cursor) -> int { self.index = self.index + 1; return 42; }
}
for (item in Cursor(0)) { print(item); }
"""
    lexical = Lexer(source).scan_tokens()
    assert not lexical.has_errors, lexical.diagnostics
    parsed = Parser(lexical.tokens).parse()
    assert not parsed.has_errors, parsed.diagnostics
    trait = next(item for item in parsed.program.declarations if getattr(item, "name", None) == "Iterator")
    assert trait.associated_types == ("Item",)
    implementation = next(
        item for item in parsed.program.declarations
        if getattr(item, "trait_name", None) == "Iterator"
    )
    assert tuple(name for name, _ in implementation.associated_types) == ("Item",)
    loop = parsed.program.declarations[-1]
    assert isinstance(loop, ForInStatement)
    formatted = format_source(source)
    assert "type Item;" in formatted
    assert "type Item = int;" in formatted
    assert format_source(formatted) == formatted


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            """
trait Iterator {
    type Item;
    fn has_next(self: Self) -> bool;
    fn next(self: Self) -> Self::Item;
}
struct Broken { index: int, }
impl Iterator for Broken {
    fn has_next(self: Broken) -> bool { return self.index < 1; }
    fn next(self: Broken) -> int { return 1; }
}
for (item in Broken(0)) { print(item); }
""",
            "requires associated type 'Item'",
        ),
        (
            """
trait Iterator {
    type Item;
    fn has_next(self: Self) -> bool;
    fn next(self: Self) -> Self::Item;
}
struct Broken { index: int, }
impl Iterator for Broken {
    type Item = int;
    fn has_next(self: Broken) -> bool { return self.index < 1; }
}
for (item in Broken(0)) { print(item); }
""",
            "requires method 'next'",
        ),
        (
            """
trait Iterator {
    type Item;
    fn has_next(self: Self) -> bool;
    fn next(self: Self) -> Self::Item;
}
struct Broken { index: int, }
impl Iterator for Broken {
    type Other = int;
    type Item = int;
    fn has_next(self: Broken) -> bool { return self.index < 1; }
    fn next(self: Broken) -> int { return 1; }
}
for (item in Broken(0)) { print(item); }
""",
            "does not declare associated type 'Other'",
        ),
        (
            """
import "@std/iter";
for (item in 42) { print(item); }
""",
            "for-in requires an array or a value implementing 'Iterator'",
        ),
    ],
)
def test_invalid_iterator_contracts_and_sources_are_compile_time_errors(
    source: str, message: str
):
    result = Compiler().compile(source, source_name="phase35-invalid-iterator.rif")
    assert not result.is_success
    assert any(message in item.message for item in result.diagnostics), result.diagnostics


def test_array_for_in_remains_compatible_without_importing_iterator_trait():
    source = """
let values: int[] = [10, 20, 30];
for (value in values) { print(value); }
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("10", "20", "30")


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="Clang/GCC C compiler is not installed",
)
def test_native_range_custom_and_unicode_iterators_match_vm(tmp_path: Path):
    compiled = _compile(STANDARD_SOURCE)
    expected = VirtualMachine(gc_threshold=1).execute(compiled.module).output
    executable = tmp_path / "phase35-iterator-native"
    built = NativeCompiler(gc_threshold=1).compile(
        compiled.ir_module, executable, optimization=0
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
