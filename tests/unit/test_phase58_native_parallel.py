from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
import shutil
import subprocess

import pytest

from rifai import Compiler
from rifai.bytecode.instructions import Opcode
from rifai.native import NativeBackendError, NativeBackendUnsupported, NativeCompiler, NativeFFICompiler


def _has_native_compiler() -> bool:
    configured = os.environ.get("CC")
    return bool(configured and shutil.which(configured.split()[0])) or any(
        shutil.which(name) for name in ("clang", "gcc", "cc")
    )


def _compile(source: str):
    result = Compiler(optimize=False).compile(
        source,
        source_name="phase58-native-parallel.rif",
    )
    assert result.is_success, result.diagnostics
    assert result.ir_module is not None
    return result


def _parallel_program(iterations: int = 400_000) -> str:
    return f"""
fn scale(value: float) -> float {{
    return value * 2.0;
}}

task fn calculate(seed: float) -> bool {{
    let index: float = 0.0;
    let total: float = seed;
    while (index < {float(iterations):.1f}) {{
        total = total + index;
        index = index + 1.0;
    }}
    return scale(total) > seed;
}}

scope {{
    let first: Task<bool> = spawn calculate(1.0);
    let second: Task<bool> = spawn calculate(2.0);
    let third: Task<bool> = spawn calculate(3.0);
    let fourth: Task<bool> = spawn calculate(4.0);
    print(await first);
    print(await second);
    print(await third);
    print(await fourth);
}}
"""


def _build_and_run(source: str, tmp_path: Path, **native_options):
    compiled = _compile(source)
    executable = tmp_path / ("phase58-native.exe" if os.name == "nt" else "phase58-native")
    native = NativeCompiler(**native_options).compile(
        compiled.ir_module,
        executable,
        optimization=0,
    )
    profile = tmp_path / "native-profile.json"
    environment = os.environ.copy()
    environment["RIFAI_NATIVE_PROFILE"] = str(profile)
    completed = subprocess.run(
        [str(native.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=environment,
        timeout=90,
    )
    return native, completed, profile


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_tasks_execute_on_multiple_workers_and_keep_gc_roots(tmp_path: Path):
    _native, completed, profile_path = _build_and_run(
        _parallel_program(),
        tmp_path,
        worker_count=4,
        max_steps=10_000_000,
        gc_threshold=1,
        profile_runtime=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == ["true", "true", "true", "true"]

    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    summary = profile["summary"]
    assert summary["configured_workers"] == 4
    assert summary["parallel_tasks_completed"] == 4
    assert summary["peak_parallel_workers"] >= 2


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_task_scope_joins_unawaited_children_and_cancel_is_non_interrupting(tmp_path: Path):
    source = """
task fn child() -> bool {
    let index: float = 0.0;
    let total: float = 0.0;
    while (index < 200000.0) {
        total = total + index;
        index = index + 1.0;
    }
    return total > 0.0;
}
scope {
    let first: Task<bool> = spawn child();
    let second: Task<bool> = spawn child();
    cancel second;
}
print("joined");
"""
    _native, completed, _profile = _build_and_run(
        source, tmp_path, worker_count=3, max_steps=5_000_000
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == ["joined"]


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_task_failures_propagate_through_await(tmp_path: Path):
    source = """
task fn fail() -> float {
    return 1.0 / 0.0;
}
scope {
    let handle: Task<float> = spawn fail();
    print(await handle);
}
"""
    _native, completed, _profile = _build_and_run(
        source, tmp_path, worker_count=2
    )
    assert completed.returncode == 70
    assert "Native task failed" in completed.stderr


def test_native_parallel_task_analysis_rejects_unsafe_operations_and_types():
    invalid_sources = (
        """
task fn text() -> string { return "not sendable"; }
scope { let handle: Task<string> = spawn text(); }
""",
        """
task fn noisy() -> void { print("not parallel safe"); }
scope { let handle: Task<void> = spawn noisy(); }
""",
        """
task fn host_call(value: float) -> float { return sqrt(value); }
scope { let handle: Task<float> = spawn host_call(4.0); }
""",
        """
let shared: float = 0.0;
task fn mutate() -> void { shared = shared + 1.0; }
scope { let handle: Task<void> = spawn mutate(); }
""",
    )
    for source in invalid_sources:
        compiled = _compile(source)
        with pytest.raises(NativeBackendUnsupported):
            NativeCompiler().emit_c(compiled.ir_module)


def test_native_backend_rejects_unbalanced_task_scopes_in_hand_built_ir():
    compiled = _compile(
        """
task fn child() -> float { return 2.0; }
scope {
    let handle: Task<float> = spawn child();
    print(await handle);
}
"""
    )
    assert compiled.ir_module is not None
    main = compiled.ir_module.main
    malformed_blocks = tuple(
        replace(
            block,
            operations=tuple(
                operation
                for operation in block.operations
                if operation.opcode is not Opcode.TASK_SCOPE_EXIT
            ),
        )
        for block in main.blocks
    )
    malformed = replace(
        compiled.ir_module,
        main=replace(main, blocks=malformed_blocks),
    )
    with pytest.raises(NativeBackendUnsupported, match="Task scope"):
        NativeCompiler().emit_c(malformed)


def test_native_ffi_rejects_task_bearing_modules():
    compiled = _compile(
        """
task fn child(value: float) -> float { return value * 2.0; }
scope {
    let handle: Task<float> = spawn child(21.0);
    print(await handle);
}
"""
    )
    with pytest.raises(NativeBackendUnsupported, match="serialized"):
        NativeFFICompiler().header_text(compiled.ir_module)


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_parallel_tasks_pass_address_and_undefined_sanitizers(tmp_path: Path):
    try:
        _native, completed, _profile = _build_and_run(
            _parallel_program(iterations=120_000),
            tmp_path,
            worker_count=4,
            max_steps=5_000_000,
            sanitizers=("address", "undefined"),
        )
    except NativeBackendError as exc:
        pytest.skip(f"Address/UndefinedBehaviorSanitizer is not supported by this toolchain: {exc}")

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == ["true", "true", "true", "true"]
    assert "ERROR: AddressSanitizer" not in completed.stderr
    assert "runtime error:" not in completed.stderr




def _parallel_actor_program(iterations: int = 240_000) -> str:
    return f"""
actor Accumulator {{
    state total: float = 0.0;

    fn work(self: Self, rounds: float) -> float {{
        let index: float = 0.0;
        let value: float = 0.0;
        while (index < {float(iterations):.1f}) {{
            value = value + index;
            index = index + 1.0;
        }}
        self.total = value + rounds;
        return self.total;
    }}

    fn current(self: Self) -> float {{
        return self.total;
    }}
}}

let first = spawn Accumulator();
let second = spawn Accumulator();
send first.work(1.0);
send second.work(2.0);
print(ask first.current());
print(ask second.current());
"""


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_actor_mailboxes_are_fifo_isolated_and_execute_on_multiple_workers(tmp_path: Path):
    _native, completed, profile_path = _build_and_run(
        _parallel_actor_program(),
        tmp_path,
        worker_count=4,
        max_steps=10_000_000,
        gc_threshold=1,
        profile_runtime=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        str((240_000 - 1) * 240_000 / 2 + 1),
        str((240_000 - 1) * 240_000 / 2 + 2),
    ]
    summary = json.loads(profile_path.read_text(encoding="utf-8"))["summary"]
    assert summary["configured_workers"] == 4
    assert summary["parallel_actor_jobs_completed"] >= 2
    assert summary["peak_parallel_workers"] >= 2


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_actor_one_way_message_failure_is_propagated_at_program_exit(tmp_path: Path):
    source = """
actor Fragile {
    state value: float = 0.0;
    fn fail(self: Self) -> float {
        return 1.0 / 0.0;
    }
}
let native_actor = spawn Fragile();
send native_actor.fail();
"""
    _native, completed, _profile = _build_and_run(
        source, tmp_path, worker_count=2
    )
    assert completed.returncode == 70
    assert "Native actor failed" in completed.stderr


def test_native_actors_reject_non_scalar_state_and_message_contracts():
    invalid_sources = (
        """
actor Counter {
    state value: int = 0;
    fn current(self: Self) -> int { return self.value; }
}
let native_actor = spawn Counter();
print(ask native_actor.current());
""",
        """
actor Counter {
    state value: float = 0.0;
    fn get(self: Self, name: string) -> float { return self.value; }
}
let native_actor = spawn Counter();
print(ask native_actor.get("value"));
""",
    )
    for source in invalid_sources:
        compiled = _compile(source)
        with pytest.raises(NativeBackendUnsupported, match="float/bool"):
            NativeCompiler().emit_c(compiled.ir_module)


def test_native_interop_rejects_actor_handlers_that_could_enter_external_c_symbols():
    compiled = _compile(
        """
fn host(value: float) -> float { return value; }
actor Counter {
    state value: float = 0.0;
    fn add(self: Self, amount: float) -> float {
        self.value = host(self.value + amount);
        return self.value;
    }
}
let native_actor = spawn Counter();
print(ask native_actor.add(1.0));
"""
    )
    from rifai.native import NativeInteropCompiler

    with pytest.raises(NativeBackendUnsupported, match="actor workers"):
        NativeInteropCompiler({"host": "host_impl"}).emit_c(compiled.ir_module)


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_actor_mailboxes_pass_address_and_undefined_sanitizers(tmp_path: Path):
    try:
        _native, completed, _profile = _build_and_run(
            _parallel_actor_program(iterations=60_000),
            tmp_path,
            worker_count=4,
            max_steps=4_000_000,
            sanitizers=("address", "undefined"),
        )
    except NativeBackendError as exc:
        pytest.skip(f"Address/UndefinedBehaviorSanitizer is not supported by this toolchain: {exc}")

    assert completed.returncode == 0, completed.stderr
    assert "ERROR: AddressSanitizer" not in completed.stderr
    assert "runtime error:" not in completed.stderr


@pytest.mark.skipif(
    os.environ.get("RIFAI_RUN_TSAN") != "1",
    reason="ThreadSanitizer is enabled in the dedicated native-sanitizer CI job",
)
def test_native_parallel_tasks_pass_thread_sanitizer(tmp_path: Path):
    try:
        _native, completed, _profile = _build_and_run(
            _parallel_program(iterations=100_000),
            tmp_path,
            worker_count=4,
            max_steps=5_000_000,
            sanitizers=("thread",),
        )
    except NativeBackendError as exc:
        pytest.skip(f"ThreadSanitizer is not supported by this compiler: {exc}")

    if "ThreadSanitizer: unexpected memory mapping" in completed.stderr:
        pytest.skip("This runner does not support the ThreadSanitizer shadow-memory layout.")
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == ["true", "true", "true", "true"]
    assert "WARNING: ThreadSanitizer" not in completed.stderr


@pytest.mark.skipif(
    os.environ.get("RIFAI_RUN_TSAN") != "1",
    reason="ThreadSanitizer is enabled in the dedicated native-sanitizer CI job",
)
def test_native_actor_mailboxes_pass_thread_sanitizer(tmp_path: Path):
    try:
        _native, completed, _profile = _build_and_run(
            _parallel_actor_program(iterations=40_000),
            tmp_path,
            worker_count=4,
            max_steps=3_000_000,
            sanitizers=("thread",),
        )
    except NativeBackendError as exc:
        pytest.skip(f"ThreadSanitizer is not supported by this compiler: {exc}")

    if "ThreadSanitizer: unexpected memory mapping" in completed.stderr:
        pytest.skip("This runner does not support the ThreadSanitizer shadow-memory layout.")
    assert completed.returncode == 0, completed.stderr
    assert "WARNING: ThreadSanitizer" not in completed.stderr
