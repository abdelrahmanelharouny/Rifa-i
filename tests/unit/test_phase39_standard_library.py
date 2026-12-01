from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, NativeCompiler, VirtualMachine


def _compile(source: str, *, optimize: bool = True):
    result = Compiler(optimize=optimize).compile(
        source, source_name="phase39-standard-library.rif"
    )
    assert result.is_success, result.diagnostics
    assert result.module is not None and result.ir_module is not None
    return result


UTILITY_SOURCE = """
import "@std/math" as math;
import "@std/strings" as strings;
import "@std/collections" as collections;
import "@std/iter" as iter;
import "@std/core" as core;

fn double(value: int) -> int { return value * 2; }
fn is_even(value: int) -> bool { return math::is_even(value); }
fn add(left: int, right: int) -> int { return left + right; }
fn increment(value: int) -> int { return value + 1; }

let values: int[] = [5, 2, 5, 1, 2];
let doubled = collections::map(values, double);
let evens = collections::filter(doubled, is_even);
let total = collections::fold(evens, 0, add);
print(total);
print(collections::any(values, is_even));
print(collections::all(values, fn(value: int) -> bool { return value > 0; }));
print(collections::count_where(values, is_even));
print(collections::reverse(values)[0]);
print(collections::unique_int(values)[2]);
print(collections::sort_int(values)[0]);
print(collections::concat([1, 2], [3, 4])[3]);
print(math::factorial(5));
print(math::is_prime(97));
print(math::lcm(12, 18));
print(math::mean_float([1.0, 2.0, 3.0]));
print(math::clamp_float(4.5, 0.0, 2.0));
print(strings::index_of("aé🙂b🙂", "🙂"));
print(strings::last_index_of("aé🙂b🙂", "🙂"));
print(strings::count_occurrences("one--two--three", "--"));
print(strings::reverse("Aé🙂"));
print(strings::join(strings::split("red|green|blue", "|"), ","));
print(strings::pad_left("42", 5, "0"));
for (value in iter::range_step(5, 0, -2)) { print(value); }
print(core::apply(41, increment));
let constant_value = core::constant(42);
print(constant_value());
"""

UTILITY_OUTPUT = (
    "30", "true", "true", "2", "2", "1", "1", "4", "120", "true", "36",
    "2.0", "2.0", "2", "4", "2", "🙂éA", "red,green,blue", "00042",
    "5", "3", "1", "42", "42",
)


OPTION_SOURCE = """
import "@std/option";
import "@std/convert";

fn plus_one(value: int) -> int { return value + 1; }
fn fallback_value() -> int { return 9; }
fn is_positive(value: int) -> bool { return value > 0; }

let parsed = convert::parse_int("-42");
let mapped = map<int, int>(parsed, plus_one);
let missing = convert::parse_int("4x2");
let recovered = or_else<int>(missing, fallback_value);
let filtered = filter<int>(parsed, is_positive);
let invalid_bool = convert::parse_bool("yes");
print(unwrap_or<int>(mapped, 0));
print(unwrap_or<int>(recovered, 0));
print(is_some<int>(filtered));
print(is_none<bool>(invalid_bool));
print(unwrap_or<int>(convert::parse_int(""), 77));
print(unwrap_or<int>(convert::parse_int("+007"), 0));
print(unwrap_or<bool>(convert::parse_bool("false"), true));
print(convert::int_to_bool(0));
print(convert::float_to_bool(0.5));
print(convert::float_to_int(8.9));
"""

OPTION_OUTPUT = (
    "-41", "9", "false", "true", "77", "7", "false", "false", "true", "8"
)


def test_expanded_standard_library_executes_with_and_without_optimization():
    for optimize in (False, True):
        compiled = _compile(UTILITY_SOURCE, optimize=optimize)
        assert VirtualMachine().execute(compiled.module).output == UTILITY_OUTPUT


def test_option_and_conversion_helpers_cover_valid_and_invalid_inputs():
    compiled = _compile(OPTION_SOURCE)
    assert VirtualMachine().execute(compiled.module).output == OPTION_OUTPUT


def test_string_split_preserves_empty_segments_and_handles_unicode():
    source = """
import "@std/strings" as strings;
let pieces = strings::split("|A||🙂|", "|");
print(len(pieces));
print(pieces[0]);
print(pieces[2]);
print(pieces[4]);
print(len(strings::split("é🙂", "")));
print(strings::contains_text("Rifa'i", "fa"));
print(strings::has_suffix("report.rif", ".rif"));
print(strings::count_occurrences("aaaa", "aa"));
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == (
        "5", "", "", "", "2", "true", "true", "2"
    )


def test_io_helpers_keep_file_access_inside_explicit_vm_root(tmp_path: Path):
    source = """
import "@std/io" as io;
import "@std/strings" as strings;
let created = io::write_text_if_missing("notes.txt", "first");
io::append_line("notes.txt", "second");
io::append_text("notes.txt", "third");
print(created);
print(io::write_text_if_missing("notes.txt", "ignored"));
print(io::read_text_or("missing.txt", "fallback"));
print(io::copy_text("notes.txt", "copy.txt"));
let lines = io::read_lines("notes.txt");
print(len(lines));
print(len(strings::split("first\\nsecond\\nthird", "\\n")));
print(io::read_text_or("notes.txt", ""));
io::write_lines("joined.txt", ["a", "b", "c"]);
print(io::read_text_or("joined.txt", ""));
"""
    compiled = _compile(source)
    output = VirtualMachine(allow_file_io=True, file_root=tmp_path).execute(
        compiled.module
    ).output
    assert output == ("true", "false", "fallback", "true", "3", "a\nb\nc")
    assert (tmp_path / "copy.txt").read_text(encoding="utf-8") == (
        "first\nsecond\nthird"
    )
    assert (tmp_path / "joined.txt").read_text(encoding="utf-8") == "a\nb\nc"


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="Clang/GCC C compiler is not installed",
)
@pytest.mark.parametrize(
    ("source", "expected"),
    [(UTILITY_SOURCE, UTILITY_OUTPUT), (OPTION_SOURCE, OPTION_OUTPUT)],
)
def test_native_backend_matches_vm_for_expanded_standard_library(
    source: str, expected: tuple[str, ...], tmp_path: Path
):
    compiled = _compile(source)
    assert VirtualMachine(gc_threshold=1).execute(compiled.module).output == expected

    executable = tmp_path / "phase39-standard-library"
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


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="Clang/GCC C compiler is not installed",
)
def test_native_file_helpers_match_vm_and_remain_root_confined(tmp_path: Path):
    source = """
import "@std/io" as io;
io::write_text_if_missing("source.txt", "Rifa'i");
io::append_text("source.txt", "-standard library");
print(io::copy_text("source.txt", "copy.txt"));
print(io::read_text_or("copy.txt", ""));
"""
    compiled = _compile(source)
    project = tmp_path / "vm"
    project.mkdir()
    expected = VirtualMachine(
        allow_file_io=True, file_root=project
    ).execute(compiled.module).output

    native_root = tmp_path / "native"
    native_root.mkdir()
    executable = native_root / "phase39-io-native"
    built = NativeCompiler(
        allow_file_io=True, file_root=native_root, gc_threshold=1
    ).compile(compiled.ir_module, executable, optimization=0)
    result = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert tuple(result.stdout.splitlines()) == expected
    assert expected == ("true", "Rifa'i-standard library")
    assert (native_root / "copy.txt").read_text(encoding="utf-8") == (
        "Rifa'i-standard library"
    )
