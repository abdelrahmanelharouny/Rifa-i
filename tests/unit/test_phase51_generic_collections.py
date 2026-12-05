from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import (
    BytecodeSerializer,
    BytecodeToIR,
    BytecodeVerifier,
    Compiler,
    EFFECTS_FORMAT_VERSION,
    IRToBytecode,
    IRVerifier,
    NativeCompiler,
    VirtualMachine,
)


ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "phase51_generic_collections.rif"

EXPECTED = (
    "true", "0", "-99", "4", "3", "4", "4", "2", "-1.0",
    "4", "2", "4", "2", "3", "20", "4", "two", "1", "3", "5",
    "3", "5", "true", "2", "3", "4", "1", "4", "20", "10", "1",
    "first", "second", "1", "true", "false", "true", "true", "true",
    "true", "false", "42", "core", "42", "true", "true", "true",
    "true", "-77",
)


def _compile(*, optimize: bool = True):
    source = EXAMPLE.read_text(encoding="utf-8")
    result = Compiler(optimize=optimize).compile(
        source, source_name=str(EXAMPLE)
    )
    assert result.is_success, result.diagnostics
    assert result.module is not None and result.ir_module is not None
    return result


@pytest.mark.parametrize("optimize", [False, True])
def test_phase51_generic_collection_algorithms_and_containers(optimize: bool):
    compiled = _compile(optimize=optimize)
    assert compiled.module.format_version == EFFECTS_FORMAT_VERSION
    assert VirtualMachine(gc_threshold=1).execute(compiled.module).output == EXPECTED


def test_phase51_generic_collection_bytecode_and_ir_round_trip():
    compiled = _compile()
    encoded = BytecodeSerializer.to_bytes(compiled.module)
    restored = BytecodeSerializer.from_bytes(encoded)
    assert restored == compiled.module
    assert BytecodeVerifier().verify(restored).is_valid

    lifted = BytecodeToIR().build(restored)
    assert IRVerifier().verify(lifted).is_valid
    relowered = IRToBytecode().lower(lifted)
    assert BytecodeVerifier().verify(relowered).is_valid
    assert VirtualMachine(gc_threshold=1).execute(relowered).output == EXPECTED


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            'import "@std/collections"; let values = set_new<int[]>([]);',
            "does not satisfy constraint 'Equatable'",
        ),
        (
            'import "@std/collections"; let values = sort<string>(["b", "a"]);',
            "does not satisfy constraint 'Ordered'",
        ),
        (
            'import "@std/collections"; let values = map_new<int[], string>([], []);',
            "does not satisfy constraint 'Equatable'",
        ),
    ],
)
def test_phase51_collection_constraints_reject_unsupported_key_and_order_types(
    source: str, message: str
):
    result = Compiler().compile(
        source, source_name=str(ROOT / "examples" / "phase51-invalid.rif")
    )
    assert not result.is_success
    assert any(message in item.message for item in result.diagnostics), result.diagnostics


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="Clang/GCC C compiler is not installed",
)
@pytest.mark.parametrize("optimize", [False, True])
def test_phase51_generic_collections_match_vm_on_native(
    optimize: bool, tmp_path: Path
):
    compiled = _compile(optimize=optimize)
    expected = VirtualMachine(gc_threshold=1).execute(compiled.module).output
    executable = tmp_path / "phase51-generic-collections"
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
