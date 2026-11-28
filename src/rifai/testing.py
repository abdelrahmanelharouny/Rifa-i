"""Golden-output and smoke-test runner for Rifa'i source programs."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Sequence

from rifai.compiler import Compiler
from rifai.vm.machine import VirtualMachine
from rifai.vm.runtime import BytecodeValidationError, VMRuntimeError


@dataclass(frozen=True, slots=True)
class LanguageTestResult:
    path: Path
    passed: bool
    message: str
    actual_output: str = ""


def _normalize(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")


def discover_tests(path: str | Path) -> tuple[Path, ...]:
    """Discover one .rif test file or every .rif file below a directory."""
    target = Path(path)
    if target.is_file():
        return (target,) if target.suffix.lower() == ".rif" else ()
    if not target.is_dir():
        return ()
    return tuple(sorted(item for item in target.rglob("*.rif") if item.is_file()))


def run_language_test(path: str | Path) -> LanguageTestResult:
    """Compile and execute one program, checking optional .out/.err golden files."""
    source_path = Path(path)
    try:
        source = source_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return LanguageTestResult(source_path, False, f"Could not read source: {exc}")

    expected_output_path = source_path.with_suffix(source_path.suffix + ".out")
    expected_error_path = source_path.with_suffix(source_path.suffix + ".err")
    expected_error = None
    if expected_error_path.is_file():
        try:
            expected_error = _normalize(expected_error_path.read_text(encoding="utf-8"))
        except OSError as exc:
            return LanguageTestResult(source_path, False, f"Could not read expected error: {exc}")

    compilation = Compiler().compile(source, source_name=str(source_path))
    if not compilation.is_success or compilation.module is None:
        actual_error = "\n".join(item.format(str(source_path)) for item in compilation.diagnostics)
        if expected_error is not None and expected_error in actual_error:
            return LanguageTestResult(source_path, True, "expected compilation error")
        if expected_error is not None:
            return LanguageTestResult(source_path, False, f"Expected error {expected_error!r}; got {actual_error!r}")
        return LanguageTestResult(source_path, False, actual_error or "Compilation failed.")

    try:
        execution = VirtualMachine(allow_file_io=False).execute(compilation.module)
    except (VMRuntimeError, BytecodeValidationError) as exc:
        if isinstance(exc, VMRuntimeError):
            actual_error = exc.diagnostic.format(str(source_path))
        else:
            actual_error = "\n".join(item.format(str(source_path)) for item in exc.diagnostics)
        if expected_error is not None and expected_error in actual_error:
            return LanguageTestResult(source_path, True, "expected runtime error")
        return LanguageTestResult(source_path, False, actual_error)

    if expected_error is not None:
        return LanguageTestResult(source_path, False, f"Expected failure containing {expected_error!r}, but execution succeeded.")

    actual_output = "\n".join(execution.output)
    if expected_output_path.is_file():
        try:
            expected_output = _normalize(expected_output_path.read_text(encoding="utf-8"))
        except OSError as exc:
            return LanguageTestResult(source_path, False, f"Could not read expected output: {exc}", actual_output)
        if _normalize(actual_output) != expected_output:
            return LanguageTestResult(
                source_path, False,
                f"Output mismatch: expected {expected_output!r}, got {_normalize(actual_output)!r}.",
                actual_output,
            )
        return LanguageTestResult(source_path, True, "output matched", actual_output)
    return LanguageTestResult(source_path, True, "compiled and executed", actual_output)


def run_tests(
    path: str | Path = "tests/language",
    *,
    verbose: bool = False,
    output_fn=print,
) -> int:
    """Run a language test suite and return a process exit code."""
    target = Path(path)
    tests = discover_tests(target)
    if not tests:
        output_fn(f"No Rifa'i tests found at: {target}")
        return 5
    results = [run_language_test(item) for item in tests]
    for result in results:
        if result.passed:
            if verbose:
                output_fn(f"PASS {result.path}: {result.message}")
        else:
            output_fn(f"FAIL {result.path}: {result.message}")
    passed = sum(item.passed for item in results)
    failed = len(results) - passed
    output_fn(f"{passed} passed, {failed} failed, {len(results)} total.")
    return 0 if failed == 0 else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rifai-test", description="Run Rifa'i language tests.")
    parser.add_argument("path", nargs="?", type=Path, default=Path("tests/language"))
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)
    return run_tests(args.path, verbose=args.verbose)


if __name__ == "__main__":
    raise SystemExit(main())
