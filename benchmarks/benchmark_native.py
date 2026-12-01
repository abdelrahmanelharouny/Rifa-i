"""Compare the native C11 target with the reference Python VM.

This is an informational end-to-end benchmark. Native timings include process
startup and output capture; no machine-dependent performance threshold is used.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rifai import Compiler, NativeCompiler, VirtualMachine
from rifai.performance import summarize_timing_samples


def build_source(iterations: int) -> tuple[str, tuple[str, ...]]:
    source = (
        "let total: int = 0;\n"
        "let index: int = 0;\n"
        f"while (index < {iterations}) {{\n"
        "    total = total + index;\n"
        "    index = index + 1;\n"
        "}\n"
        "print(total);\n"
    )
    return source, (str(iterations * (iterations - 1) // 2),)


def measure(call: Callable[[], object], repeat: int, warmup: int) -> dict[str, Any]:
    for _ in range(warmup):
        call()
    samples: list[float] = []
    for _ in range(repeat):
        started = time.perf_counter_ns()
        call()
        samples.append((time.perf_counter_ns() - started) / 1_000_000)
    return summarize_timing_samples(samples)


def run_native(executable: Path, expected: tuple[str, ...]) -> None:
    completed = subprocess.run(
        [str(executable)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if completed.returncode != 0:
        raise SystemExit(
            "Native program failed: "
            + (completed.stderr.strip() or f"exit code {completed.returncode}")
        )
    actual = tuple(completed.stdout.splitlines())
    if actual != expected:
        raise SystemExit(f"Native output {actual!r} did not match {expected!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=100_000)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--compiler", help="C compiler command (defaults to CC/Clang/GCC/cc).")
    parser.add_argument("--json", type=Path, help="Write machine-readable results.")
    args = parser.parse_args(argv)
    if args.iterations < 1 or args.repeat < 1 or args.warmup < 0:
        parser.error("--iterations and --repeat must be positive; --warmup cannot be negative.")

    source, expected = build_source(args.iterations)
    compilation = Compiler().compile(source, source_name="native-benchmark.rif")
    if not compilation.is_success or compilation.module is None or compilation.ir_module is None:
        raise SystemExit("Rifa'i compilation failed: " + repr(compilation.diagnostics))

    vm = VirtualMachine(max_steps=max(1_000_000, args.iterations * 20))
    reference = vm.execute(compilation.module)
    if reference.output != expected:
        raise SystemExit(f"Reference VM output {reference.output!r} did not match {expected!r}")

    with tempfile.TemporaryDirectory(prefix="rifai-native-benchmark-") as folder:
        executable = Path(folder) / ("program.exe" if sys.platform == "win32" else "program")
        native_build = NativeCompiler().compile(
            compilation.ir_module,
            executable,
            compiler=args.compiler,
        )
        run_native(executable, expected)

        vm_stats = measure(
            lambda: vm.execute(compilation.module),
            args.repeat,
            args.warmup,
        )
        native_stats = measure(
            lambda: run_native(executable, expected),
            args.repeat,
            args.warmup,
        )

    ratio = (
        vm_stats["median_ms"] / native_stats["median_ms"]
        if native_stats["median_ms"] > 0 else 0.0
    )
    report = {
        "schema_version": 1,
        "benchmark_suite": "native-vm",
        "environment": {
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "platform": platform.platform(),
            "processor": platform.processor() or "unknown",
            "iterations": args.iterations,
            "repeat": args.repeat,
            "warmup": args.warmup,
        },
        "native_compiler": native_build.compiler_version,
        "logical_vm_instructions": reference.instructions_executed,
        "expected_output": list(expected),
        "reference_vm": vm_stats,
        "native_process": native_stats,
        "native_to_vm_speed_ratio": ratio,
        "note": "Native timing includes process startup and output capture; compare on the same machine.",
    }
    print("Rifa'i Native vs VM benchmark")
    print("  C compiler: " + native_build.compiler_version)
    print("  VM median: " + format(vm_stats["median_ms"], ".3f") + " ms")
    print("  Native process median: " + format(native_stats["median_ms"], ".3f") + " ms")
    print("  VM/native ratio: " + format(ratio, ".2f") + "x")
    print("  No timing threshold is enforced.")
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print("Benchmark report written to " + str(args.json))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
