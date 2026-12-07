"""Command-line interface for the Rifa'i compiler and virtual machine."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from rifai import __version__
from rifai.capabilities import CapabilityPolicy
from rifai.bytecode.disassembler import disassemble
from rifai.bytecode.serializer import BytecodeFormatError, BytecodeSerializer
from rifai.bytecode.verifier import BytecodeVerifier
from rifai.compiler import Compiler
from rifai.errors.diagnostics import Diagnostic
from rifai.frontend.ast_nodes import format_ast
from rifai.frontend.lexer import Lexer, LexResult
from rifai.frontend.parser import Parser, ParseResult
from rifai.frontend.semantic import SemanticAnalyzer
from rifai.frontend.tokens import Token
from rifai.vm.machine import VirtualMachine
from rifai.vm.observability import RuntimeProfiler
from rifai.vm.recording import (
    RuntimeTraceSession,
    TraceCompatibilityError,
    TraceError,
    TraceIntegrityError,
)
from rifai.performance import (
    PerformanceDataError,
    analyze_profile_document,
    compare_benchmark_documents,
    render_benchmark_comparison,
    render_profile_advice,
)
from rifai.vm.runtime import BytecodeValidationError, VMRuntimeError
from rifai.native import NativeBackendError, NativeCompiler


def _read_source(file_path: Path) -> str | None:
    try:
        return file_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"[io] {file_path}: {exc.strerror or exc}", file=sys.stderr)
        return None
    except UnicodeDecodeError as exc:
        print(
            f"[io] {file_path}: Failed to decode file as UTF-8 ({exc.reason}).",
            file=sys.stderr,
        )
        return None


def _print_diagnostics(diagnostics: Sequence[Diagnostic], file_path: Path) -> None:
    for diagnostic in diagnostics:
        print(diagnostic.format(str(file_path)), file=sys.stderr)


def _format_token_line(token: Token) -> str:
    location = f"{token.line}:{token.column}"
    literal_part = f"  literal={token.literal!r}" if token.literal is not None else ""
    return (
        f"{location:<10} {token.token_type.name:<15} "
        f"{token.lexeme!r}{literal_part}"
    )


def _run_tokens_command(file_path: Path) -> int:
    source = _read_source(file_path)
    if source is None:
        return 1
    result: LexResult = Lexer(source).scan_tokens()
    for token in result.tokens:
        print(_format_token_line(token))
    if result.has_errors:
        _print_diagnostics(result.diagnostics, file_path)
        return 1
    return 0


def _run_parse_command(file_path: Path) -> int:
    source = _read_source(file_path)
    if source is None:
        return 1
    lex_result = Lexer(source).scan_tokens()
    if lex_result.has_errors:
        _print_diagnostics(lex_result.diagnostics, file_path)
        return 1
    parse_result: ParseResult = Parser(lex_result.tokens).parse()
    if parse_result.has_errors:
        _print_diagnostics(parse_result.diagnostics, file_path)
        return 1
    print(
        f"Parsing succeeded: {len(parse_result.program.declarations)} "
        f"top-level declaration(s)."
    )
    return 0


def _run_ast_command(file_path: Path) -> int:
    source = _read_source(file_path)
    if source is None:
        return 1
    lex_result = Lexer(source).scan_tokens()
    if lex_result.has_errors:
        _print_diagnostics(lex_result.diagnostics, file_path)
        return 1
    parse_result = Parser(lex_result.tokens).parse()
    if parse_result.has_errors:
        _print_diagnostics(parse_result.diagnostics, file_path)
        return 1
    print(format_ast(parse_result.program))
    return 0


def _run_check_command(file_path: Path) -> int:
    source = _read_source(file_path)
    if source is None:
        return 1
    result = Compiler(optimize=False).compile(source, source_name=str(file_path))
    if not result.is_success:
        _print_diagnostics(result.diagnostics, file_path)
        return 1
    print(f"Semantic check passed: {file_path}")
    return 0


def _compile_source_file(file_path: Path, *, optimize: bool = True):
    source = _read_source(file_path)
    if source is None:
        return None, None, None
    result = Compiler(optimize=optimize).compile(source, source_name=str(file_path))
    if not result.is_success:
        _print_diagnostics(result.diagnostics, file_path)
        return None, None, None
    return result.module, result.optimization, result.ir_stats


def _run_compile_command(
    file_path: Path,
    output_path: Path | None,
    *,
    optimize: bool = True,
) -> int:
    if file_path.suffix.lower() != ".rif":
        print(f"[io] Expected a .rif source file, got: {file_path}", file=sys.stderr)
        return 1
    module, stats, ir_stats = _compile_source_file(file_path, optimize=optimize)
    if module is None:
        return 1
    validation = BytecodeVerifier().verify(module)
    if not validation.is_valid:
        _print_diagnostics(validation.diagnostics, file_path)
        return 1
    target = output_path or file_path.with_suffix(".rbc")
    try:
        BytecodeSerializer.write(module, target)
    except (OSError, BytecodeFormatError) as exc:
        print(f"[io] Could not write {target}: {exc}", file=sys.stderr)
        return 1
    print(f"Compilation succeeded: {file_path} -> {target}")
    print(
        f"Bytecode v{module.format_version}: "
        f"{len(module.main.instructions)} main instruction(s), "
        f"{len(module.functions)} function(s), "
        f"{len(module.constants)} constant(s)."
    )
    if stats is not None:
        print(
            f"Optimization: {stats.original_instruction_count} -> "
            f"{stats.optimized_instruction_count} instruction(s), "
            f"{stats.folded_expressions} expression(s) folded, "
            f"{stats.constants_before} -> {stats.constants_after} constant(s)."
        )
        print(
            "Advanced optimization: "
            f"{stats.constant_loads_propagated} constant load(s) propagated, "
            f"{stats.branches_folded} branch(es) folded, "
            f"{stats.unreachable_instructions_removed} unreachable instruction(s) removed, "
            f"{stats.common_subexpressions_eliminated} common expression(s) reused."
        )
    if ir_stats is not None:
        print(
            "IR pipeline: "
            f"{ir_stats.function_count} function(s), "
            f"{ir_stats.block_count} block(s), "
            f"{ir_stats.operation_count} operation(s), "
            f"{ir_stats.value_count} value(s), "
            f"{ir_stats.edge_count} edge(s), "
            f"{ir_stats.loop_back_edge_count} loop back-edge(s), "
            f"{ir_stats.constant_folds} IR constant fold(s), "
            f"{ir_stats.branches_simplified} branch simplification(s), "
            f"{ir_stats.blocks_removed} unreachable block(s) removed, "
            f"{ir_stats.dead_operations_removed} dead operation(s) removed, "
            f"{ir_stats.copy_propagations} copy value(s) propagated, "
            f"{ir_stats.global_cse_eliminated} global common expression(s) reused, "
            f"{ir_stats.loop_invariants_hoisted} loop invariant operation(s) hoisted, "
            f"{ir_stats.side_effecting_operations} side-effecting operation(s) analyzed."
        )
    return 0


def _run_native_command(
    file_path: Path,
    output_path: Path | None,
    *,
    compiler: str | None = None,
    optimization: int = 2,
    emit_c_path: Path | None = None,
    optimize: bool = True,
    allow_file_io: bool = False,
    max_steps: int = 1_000_000,
    max_stack_depth: int = 100_000,
    max_call_depth: int = 1_024,
    max_string_length: int = 16 * 1024 * 1024,
    max_output_chars: int = 16 * 1024 * 1024,
    max_integer_bits: int = 1_000_000,
    max_array_items: int = 1_000_000,
    max_file_bytes: int = 1_048_576,
    max_alloc_bytes: int = 256 * 1024 * 1024,
    gc_threshold: int = 512,
    gc_enabled: bool = True,
    file_read_root: Path | None = None,
    file_write_root: Path | None = None,
) -> int:
    if file_path.suffix.lower() != ".rif":
        print(f"[native] Expected a .rif source file, got: {file_path}", file=sys.stderr)
        return 2
    source = _read_source(file_path)
    if source is None:
        return 1
    compilation = Compiler(optimize=optimize).compile(
        source,
        source_name=str(file_path),
    )
    if not compilation.is_success or compilation.ir_module is None:
        _print_diagnostics(compilation.diagnostics, file_path)
        return 1

    default_output = file_path.with_suffix(".exe" if sys.platform == "win32" else "")
    target = output_path or default_output
    try:
        policy = _cli_capability_policy(
            file_path,
            allow_file_io=allow_file_io,
            file_read_root=file_read_root,
            file_write_root=file_write_root,
        )
        result = NativeCompiler(
            capabilities=policy,
            max_steps=max_steps,
            max_stack_depth=max_stack_depth,
            max_call_depth=max_call_depth,
            max_string_length=max_string_length,
            max_output_chars=max_output_chars,
            max_integer_bits=max_integer_bits,
            max_array_items=max_array_items,
            max_file_bytes=max_file_bytes,
            max_alloc_bytes=max_alloc_bytes,
            gc_threshold=gc_threshold,
            gc_enabled=gc_enabled,
        ).compile(
            compilation.ir_module,
            target,
            compiler=compiler,
            optimization=optimization,
            emit_c_path=emit_c_path,
        )
    except (NativeBackendError, OSError, ValueError) as exc:
        print(f"[native] {exc}", file=sys.stderr)
        return 1

    print(f"Native compilation succeeded: {file_path} -> {result.executable_path}")
    print(f"Target: C11 -> {result.compiler_version}")
    print(f"IR functions: {len(compilation.ir_module.functions)}")
    print(f"Generated C source: {result.source_bytes} bytes")
    if result.c_source_path is not None:
        print(f"C source saved: {result.c_source_path}")
    return 0


def _load_bytecode(file_path: Path):
    try:
        module = BytecodeSerializer.read(file_path)
    except (OSError, BytecodeFormatError) as exc:
        print(f"[bytecode] {file_path}: {exc}", file=sys.stderr)
        return None
    validation = BytecodeVerifier().verify(module)
    if not validation.is_valid:
        _print_diagnostics(validation.diagnostics, file_path)
        return None
    return module


def _print_runtime_error(exc: VMRuntimeError, source_name: str) -> None:
    print(exc.diagnostic.format(source_name), file=sys.stderr)
    stack_trace = exc.format_stack_trace()
    if stack_trace:
        print(stack_trace, file=sys.stderr)


def _cli_capability_policy(
    source_path: Path,
    *,
    allow_file_io: bool = False,
    file_read_root: Path | None = None,
    file_write_root: Path | None = None,
) -> CapabilityPolicy:
    """Create an explicit least-privilege policy from CLI arguments."""
    if allow_file_io and (file_read_root is not None or file_write_root is not None):
        raise ValueError(
            "--allow-file-io cannot be combined with --file-read-root or --file-write-root."
        )
    if allow_file_io:
        return CapabilityPolicy.from_legacy_file_io(
            True, source_path.resolve().parent
        )
    grants = {"ConsoleWrite", "State"}
    if file_read_root is not None:
        grants.add("FileRead")
    if file_write_root is not None:
        grants.add("FileWrite")
    return CapabilityPolicy(
        grants=frozenset(grants),
        file_read_root=file_read_root,
        file_write_root=file_write_root,
    )


def _add_capability_arguments(command_parser: argparse.ArgumentParser) -> None:
    """Add explicit read/write root options to an execution command."""
    command_parser.add_argument(
        "--allow-file-io",
        action="store_true",
        help="Compatibility grant for FileRead and FileWrite inside the source file's directory.",
    )
    command_parser.add_argument("--file-read-root", type=Path, help="Grant FileRead under this directory only.")
    command_parser.add_argument("--file-write-root", type=Path, help="Grant FileWrite under this directory only.")


def _execute_module(
    module,
    source_path: Path,
    *,
    capabilities: CapabilityPolicy | None = None,
) -> int:
    try:
        result = VirtualMachine(capabilities=capabilities).execute(module)
    except BytecodeValidationError as exc:
        _print_diagnostics(exc.diagnostics, source_path)
        return 1
    except VMRuntimeError as exc:
        _print_runtime_error(exc, str(source_path))
        return 1
    for line in result.output:
        print(line)
    return 0


def _run_vm_command(
    file_path: Path,
    *,
    capabilities: CapabilityPolicy | None = None,
) -> int:
    module = _load_bytecode(file_path)
    if module is None:
        return 1
    return _execute_module(module, file_path, capabilities=capabilities)


def _run_command(
    file_path: Path,
    *,
    optimize: bool = True,
    capabilities: CapabilityPolicy | None = None,
) -> int:
    if file_path.suffix.lower() == ".rbc":
        module = _load_bytecode(file_path)
        if module is None:
            return 1
        return _execute_module(module, file_path, capabilities=capabilities)
    if file_path.suffix.lower() != ".rif":
        print(
            f"[io] Expected a .rif source or .rbc bytecode file, got: {file_path}",
            file=sys.stderr,
        )
        return 1
    module, _, _ = _compile_source_file(file_path, optimize=optimize)
    if module is None:
        return 1
    validation = BytecodeVerifier().verify(module)
    if not validation.is_valid:
        _print_diagnostics(validation.diagnostics, file_path)
        return 1
    return _execute_module(module, file_path, capabilities=capabilities)


def _run_disasm_command(file_path: Path) -> int:
    module = _load_bytecode(file_path)
    if module is None:
        return 1
    print(disassemble(module))
    return 0


def _run_debug_command(
    file_path: Path,
    breakpoints: Sequence[int],
    *,
    optimize: bool = True,
    capabilities: CapabilityPolicy | None = None,
) -> int:
    """Debug a source program or a standalone compiled bytecode module."""
    debug_source_name = str(file_path)
    if file_path.suffix.lower() == ".rif":
        source = _read_source(file_path)
        if source is None:
            return 1
        result = Compiler(optimize=optimize).compile(source, source_name=str(file_path))
        if not result.is_success or result.module is None:
            _print_diagnostics(result.diagnostics, file_path)
            return 1
        module = result.module
        debug_symbols = module.debug_info.as_mapping() if module.debug_info else result.debug_symbols
        debug_source_name = str(file_path)
    elif file_path.suffix.lower() == ".rbc":
        module = _load_bytecode(file_path)
        if module is None:
            return 1
        info = module.debug_info
        debug_symbols = info.as_mapping() if info is not None else {}
        source = info.source_text if info is not None and info.source_text is not None else ""
        debug_source_name = module.source_name or str(file_path)
        if not source and module.source_name:
            candidate = Path(module.source_name)
            if not candidate.is_absolute() and not candidate.is_file():
                candidate = (file_path.parent / candidate).resolve()
            if candidate.is_file():
                loaded_source = _read_source(candidate)
                if loaded_source is not None:
                    source = loaded_source
                    debug_source_name = str(candidate)
    else:
        print(
            f"[debug] Expected a .rif source or .rbc bytecode file, got: {file_path}",
            file=sys.stderr,
        )
        return 2

    invalid = [line for line in breakpoints if type(line) is not int or line < 1]
    if invalid:
        print("[debug] Breakpoint lines must be positive integers.", file=sys.stderr)
        return 2

    available_lines = {
        instruction.location.line
        for chunk in (module.main, *(function.chunk for function in module.functions))
        for instruction in chunk.instructions
        if instruction.location is not None
    }
    if source:
        out_of_range = [line for line in breakpoints if line > len(source.splitlines())]
        if out_of_range:
            print("[debug] A breakpoint line is outside the source file.", file=sys.stderr)
            return 2
    invalid_lines = [line for line in breakpoints if line not in available_lines]
    if invalid_lines:
        print(
            "[debug] No executable bytecode is mapped to breakpoint line(s): "
            + ", ".join(str(line) for line in invalid_lines),
            file=sys.stderr,
        )
        return 2

    from rifai.vm.debugger import InteractiveDebugger

    debugger = InteractiveDebugger(
        module,
        source,
        debug_symbols=debug_symbols,
        source_name=debug_source_name,
        breakpoints=breakpoints,
        vm=VirtualMachine(capabilities=capabilities),
    )
    try:
        outcome = debugger.run()
    except VMRuntimeError as exc:
        _print_runtime_error(exc, debug_source_name)
        return 1
    if outcome.aborted:
        print("Debugging aborted.", file=sys.stderr)
        return 130
    if outcome.execution is None:
        return 1
    print("Program output:")
    for line in outcome.execution.output:
        print(line)
    print(f"Execution finished: {outcome.execution.instructions_executed} instruction(s).")
    return 0


def _run_inspect_command(file_path: Path, output_path: Path | None, *, optimize: bool) -> int:
    source = _read_source(file_path)
    if source is None:
        return 1
    from rifai.inspect import inspect_source
    snapshot = inspect_source(source, source_name=str(file_path), optimize=optimize)
    rendered = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    if output_path is None:
        sys.stdout.write(rendered)
    else:
        try:
            output_path.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            print(f"[io] Could not write {output_path}: {exc}", file=sys.stderr)
            return 1
    return 0 if snapshot["success"] else 1



def _run_native_profile_command(
    file_path: Path,
    output_path: Path | None,
    *,
    output_format: str,
    optimize: bool,
    compiler: str | None,
    capabilities: CapabilityPolicy | None = None,
) -> int:
    """Build an instrumented Native executable and export its runtime profile."""
    if output_format != "json":
        print("[profile] Native profiling currently supports versioned JSON output only.", file=sys.stderr)
        return 2
    if file_path.suffix.lower() != ".rif":
        print("[profile] Native profiling requires a .rif source file.", file=sys.stderr)
        return 2
    source = _read_source(file_path)
    if source is None:
        return 1
    compilation = Compiler(optimize=optimize).compile(
        source, source_name=str(file_path)
    )
    if not compilation.is_success or compilation.ir_module is None:
        _print_diagnostics(compilation.diagnostics, file_path)
        return 1

    try:
        with tempfile.TemporaryDirectory(prefix="rifai-native-profile-") as temp_dir:
            root = Path(temp_dir)
            executable = root / ("profile.exe" if os.name == "nt" else "profile")
            profile_path = root / "native-profile.json"
            native = NativeCompiler(
                profile_runtime=True,
                capabilities=capabilities,
            ).compile(
                compilation.ir_module,
                executable,
                compiler=compiler,
                optimization=2,
            )
            environment = os.environ.copy()
            environment["RIFAI_NATIVE_PROFILE"] = str(profile_path)
            try:
                process = subprocess.run(
                    [str(native.executable_path)],
                    cwd=file_path.resolve().parent,
                    env=environment,
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                )
                status = "success" if process.returncode == 0 else "error"
                program_output = process.stdout.replace("\r\n", "\n").replace("\r", "\n").splitlines()
                diagnostic = process.stderr[-4000:] if process.stderr else ""
            except subprocess.TimeoutExpired as exc:
                status = "timeout"
                program_output = []
                diagnostic = f"Native execution exceeded 120 seconds: {exc}"
            if not profile_path.is_file():
                print("[profile] Native runtime did not emit its profile report.", file=sys.stderr)
                return 1
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            document = {
                "schema_version": 1,
                "backend": "native",
                "status": status,
                "program_output": program_output,
                "profile": profile,
            }
            if diagnostic:
                document["diagnostic"] = diagnostic
            rendered = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
            if output_path is None:
                sys.stdout.write(rendered)
            else:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(rendered, encoding="utf-8", newline="\n")
            return 0 if status == "success" else 1
    except (NativeBackendError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"[profile] Native profiling failed: {exc}", file=sys.stderr)
        return 1




def _trace_program_metadata(file_path: Path, *, optimize: bool) -> dict[str, object]:
    return {
        "filename": file_path.name,
        "kind": "source" if file_path.suffix.lower() == ".rif" else "bytecode",
        "optimized": optimize,
        "backend": "python-vm",
    }


def _trace_identity(
    file_path: Path,
    module,
    *,
    optimize: bool,
    capabilities: CapabilityPolicy,
) -> dict[str, object]:
    try:
        raw = file_path.read_bytes()
    except OSError as exc:
        raise TraceIntegrityError(f"Could not hash program {file_path}: {exc}") from exc

    lock_hash = None
    lock_path = next(
        (parent / "rifai.lock" for parent in file_path.resolve().parents
         if (parent / "rifai.lock").is_file()),
        None,
    )
    if lock_path is not None:
        lock_hash = hashlib.sha256(lock_path.read_bytes()).hexdigest()

    def root_fingerprint(root: Path | None) -> str | None:
        return (
            hashlib.sha256(str(root).encode("utf-8")).hexdigest()
            if root is not None else None
        )

    return {
        "source_hash": hashlib.sha256(raw).hexdigest(),
        "package_lock_hash": lock_hash,
        "compiler_version": __version__,
        "runtime_version": __version__,
        "bytecode_version": module.format_version,
        "environment": RuntimeTraceSession.environment_fingerprint(),
        "optimized": optimize,
        "capability_grants": sorted(capabilities.grants),
        "file_read_root_hash": root_fingerprint(capabilities.file_read_root),
        "file_write_root_hash": root_fingerprint(capabilities.file_write_root),
    }


def _load_trace_program(
    trace_path: Path,
    document: dict[str, object],
    program_override: Path | None,
) -> tuple[Path, object, str]:
    metadata = document.get("program")
    if not isinstance(metadata, dict):
        raise TraceIntegrityError("Trace program metadata is missing.")
    filename = metadata.get("filename")
    kind = metadata.get("kind")
    optimized = metadata.get("optimized")
    if (
        not isinstance(filename, str)
        or not filename
        or not isinstance(kind, str)
        or kind not in {"source", "bytecode"}
        or type(optimized) is not bool
    ):
        raise TraceIntegrityError("Trace program metadata is invalid.")
    if (
        filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
        or ":" in filename
        or "\\x00" in filename
        or Path(filename).name != filename
    ):
        raise TraceIntegrityError("Trace program filename must be a plain basename, not a path.")

    candidate = program_override
    if candidate is None:
        candidates = (
            trace_path.parent / filename,
            Path.cwd() / filename,
        )
        candidate = next((item for item in candidates if item.is_file()), None)
    if candidate is None or not candidate.is_file():
        raise TraceCompatibilityError(
            f"Cannot locate the recorded program {filename!r}. Supply --program <path>."
        )
    candidate = candidate.resolve()

    if kind == "source":
        if candidate.suffix.lower() != ".rif":
            raise TraceCompatibilityError("The replay program must be a .rif source file.")
        module, _, _ = _compile_source_file(candidate, optimize=optimized)
        source = _read_source(candidate)
        if module is None or source is None:
            raise TraceCompatibilityError("The recorded source program could not be compiled.")
    else:
        if candidate.suffix.lower() != ".rbc":
            raise TraceCompatibilityError("The replay program must be a .rbc bytecode file.")
        module = _load_bytecode(candidate)
        if module is None:
            raise TraceCompatibilityError("The recorded bytecode program could not be verified.")
        debug_info = module.debug_info
        source = debug_info.source_text if debug_info is not None and debug_info.source_text else ""
    return candidate, module, source


def _policy_from_trace_identity(
    identity: dict[str, object],
    *,
    file_read_root: Path | None = None,
    file_write_root: Path | None = None,
) -> CapabilityPolicy:
    grants = identity.get("capability_grants")
    if not isinstance(grants, list) or not all(isinstance(item, str) for item in grants):
        raise TraceIntegrityError("Trace capability metadata is malformed.")

    def validate_root(
        effect: str,
        supplied: Path | None,
        expected_hash: object,
    ) -> Path | None:
        flag = "--file-read-root" if effect == "FileRead" else "--file-write-root"
        if effect not in grants:
            if supplied is not None:
                raise TraceCompatibilityError(
                    f"{flag} was supplied but the trace did not record {effect}."
                )
            if expected_hash is not None:
                raise TraceIntegrityError(f"Trace has a root fingerprint without {effect}.")
            return None
        if supplied is None:
            raise TraceCompatibilityError(
                f"Replay requires the original {flag}; "
                "the trace stores only its privacy-preserving fingerprint."
            )
        try:
            resolved = supplied.expanduser().resolve()
        except OSError as exc:
            raise TraceCompatibilityError(f"Could not resolve the {effect} root: {exc}") from exc
        if not resolved.is_dir():
            raise TraceCompatibilityError(f"The supplied {effect} root is not an existing directory.")
        actual_hash = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()
        if not isinstance(expected_hash, str) or actual_hash != expected_hash:
            raise TraceCompatibilityError(
                f"The supplied {effect} root does not match the recorded root fingerprint."
            )
        return resolved

    read_root = validate_root("FileRead", file_read_root, identity.get("file_read_root_hash"))
    write_root = validate_root("FileWrite", file_write_root, identity.get("file_write_root_hash"))
    try:
        return CapabilityPolicy(
            grants=frozenset(grants),
            file_read_root=read_root,
            file_write_root=write_root,
        )
    except (OSError, ValueError) as exc:
        raise TraceCompatibilityError(
            f"Recorded capability policy is unavailable or invalid: {exc}"
        ) from exc


def _diagnostic_from_runtime_error(exc: VMRuntimeError) -> dict[str, object]:
    return {
        "phase": exc.diagnostic.phase.value,
        "message": exc.diagnostic.message,
        "line": exc.diagnostic.line,
        "column": exc.diagnostic.column,
    }


def _run_record_command(
    file_path: Path,
    output_path: Path,
    *,
    optimize: bool,
    capabilities: CapabilityPolicy,
    redact_sensitive: bool = True,
    compact: bool = False,
) -> int:
    try:
        if output_path.resolve() == file_path.resolve():
            print("[record] Trace output must not overwrite the source/bytecode input.", file=sys.stderr)
            return 2
    except OSError as exc:
        print(f"[record] Could not resolve trace output path: {exc}", file=sys.stderr)
        return 2
    if file_path.suffix.lower() == ".rif":
        module, _, _ = _compile_source_file(file_path, optimize=optimize)
    elif file_path.suffix.lower() == ".rbc":
        module = _load_bytecode(file_path)
    else:
        print("[record] Expected a .rif source or .rbc bytecode file.", file=sys.stderr)
        return 2
    if module is None:
        return 1

    try:
        identity = _trace_identity(
            file_path, module, optimize=optimize, capabilities=capabilities
        )
        session = RuntimeTraceSession.record(
            identity,
            _trace_program_metadata(file_path, optimize=optimize),
            redact_sensitive=redact_sensitive,
        )
    except (OSError, ValueError, TraceError) as exc:
        print(f"[record] {exc}", file=sys.stderr)
        return 1

    execution = None
    diagnostic: dict[str, object] = {}
    status = "success"
    try:
        execution = VirtualMachine(capabilities=capabilities).execute(
            module,
            trace=session,
        )
    except VMRuntimeError as exc:
        status = "error"
        diagnostic = _diagnostic_from_runtime_error(exc)
        _print_runtime_error(exc, str(file_path))
    except BytecodeValidationError as exc:
        status = "error"
        diagnostic = {
            "phase": "bytecode",
            "messages": [item.message for item in exc.diagnostics],
        }
        _print_diagnostics(exc.diagnostics, file_path)
    except TraceError as exc:
        status = "error"
        diagnostic = {"phase": "trace", "message": str(exc)}
        print(f"[record] {exc}", file=sys.stderr)
    except Exception as exc:
        status = "error"
        diagnostic = {
            "phase": "host",
            "type": type(exc).__name__,
            "message": str(exc),
        }
        print(f"[record] Runtime aborted: {type(exc).__name__}: {exc}", file=sys.stderr)

    try:
        session.finish(status, diagnostic)
        session.write(output_path, compact=compact)
    except TraceError as exc:
        print(f"[record] Could not finalize trace: {exc}", file=sys.stderr)
        return 1

    if execution is not None:
        for line in execution.output:
            print(line)
    print(
        f"[record] {status}: {output_path} "
        f"({session.event_count} logical event(s), trace v1)"
    )
    return 0 if status == "success" else 1


def _run_replay_command(
    trace_path: Path,
    program_override: Path | None = None,
    *,
    file_read_root: Path | None = None,
    file_write_root: Path | None = None,
) -> int:
    try:
        document = RuntimeTraceSession.read_document(trace_path)
        program_path, module, _source = _load_trace_program(
            trace_path, document, program_override
        )
        metadata = document["program"]
        assert isinstance(metadata, dict)
        identity_doc = document["identity"]
        assert isinstance(identity_doc, dict)
        optimize = metadata["optimized"]
        assert type(optimize) is bool
        capabilities = _policy_from_trace_identity(
            identity_doc,
            file_read_root=file_read_root,
            file_write_root=file_write_root,
        )
        current_identity = _trace_identity(
            program_path,
            module,
            optimize=optimize,
            capabilities=capabilities,
        )
        session = RuntimeTraceSession.replay(document, current_identity)
    except (OSError, ValueError, TraceError) as exc:
        print(f"[replay] {exc}", file=sys.stderr)
        return 1

    execution = None
    diagnostic: dict[str, object] = {}
    status = "success"
    try:
        execution = VirtualMachine(capabilities=capabilities).execute(
            module,
            trace=session,
        )
    except VMRuntimeError as exc:
        status = "error"
        diagnostic = _diagnostic_from_runtime_error(exc)
        if session.divergence is None:
            _print_runtime_error(exc, str(program_path))
    except BytecodeValidationError as exc:
        status = "error"
        diagnostic = {
            "phase": "bytecode",
            "messages": [item.message for item in exc.diagnostics],
        }
        _print_diagnostics(exc.diagnostics, program_path)
    except TraceError as exc:
        status = "error"
        diagnostic = {"phase": "trace", "message": str(exc)}
        if session.divergence is None:
            print(f"[replay] {exc}", file=sys.stderr)
    except Exception as exc:
        status = "error"
        diagnostic = {
            "phase": "host",
            "type": type(exc).__name__,
            "message": str(exc),
        }
        print(f"[replay] Runtime aborted: {type(exc).__name__}: {exc}", file=sys.stderr)

    if session.divergence is not None:
        print(f"[replay] {session.divergence}", file=sys.stderr)
        return 1
    try:
        session.finish(status, diagnostic)
    except TraceError as exc:
        print(f"[replay] {exc}", file=sys.stderr)
        return 1

    if execution is not None:
        for line in execution.output:
            print(line)
    recorded_outcome = document["outcome"]
    assert isinstance(recorded_outcome, dict)
    recorded_status = recorded_outcome.get("status")
    if recorded_status == "error":
        print(
            f"[replay] verified {session.event_count} event(s); "
            "the recorded runtime failure was reproduced."
        )
    else:
        print(
            f"[replay] verified {session.event_count} logical event(s); "
            "output and termination outcome match."
        )
    return 0


def _run_debug_replay_command(
    trace_path: Path,
    program_override: Path | None,
    breakpoints: Sequence[int],
    *,
    file_read_root: Path | None = None,
    file_write_root: Path | None = None,
) -> int:
    try:
        document = RuntimeTraceSession.read_document(trace_path)
        program_path, module, source = _load_trace_program(
            trace_path, document, program_override
        )
        metadata = document["program"]
        identity_doc = document["identity"]
        assert isinstance(metadata, dict) and isinstance(identity_doc, dict)
        optimize = metadata["optimized"]
        assert type(optimize) is bool
        capabilities = _policy_from_trace_identity(
            identity_doc,
            file_read_root=file_read_root,
            file_write_root=file_write_root,
        )
        current_identity = _trace_identity(
            program_path, module, optimize=optimize, capabilities=capabilities
        )
        session = RuntimeTraceSession.replay(document, current_identity)
    except (OSError, ValueError, TraceError) as exc:
        print(f"[debug] {exc}", file=sys.stderr)
        return 1

    debug_info = module.debug_info
    debug_symbols = debug_info.as_mapping() if debug_info is not None else {}
    from rifai.vm.debugger import InteractiveDebugger

    debugger = InteractiveDebugger(
        module,
        source,
        debug_symbols=debug_symbols,
        source_name=str(program_path),
        breakpoints=breakpoints,
        vm=VirtualMachine(capabilities=capabilities),
        trace=session,
    )
    try:
        outcome = debugger.run()
    except TraceError as exc:
        if session.divergence is not None:
            print(f"[debug] {session.divergence}", file=sys.stderr)
        else:
            print(f"[debug] {exc}", file=sys.stderr)
        return 1
    except VMRuntimeError as exc:
        if session.divergence is None:
            print(exc.diagnostic.format(str(program_path)), file=sys.stderr)
        if session.divergence is None:
            try:
                session.finish(
                    "error",
                    _diagnostic_from_runtime_error(exc),
                )
            except TraceError as trace_exc:
                print(f"[debug] {trace_exc}", file=sys.stderr)
                return 1
        else:
            print(f"[debug] {session.divergence}", file=sys.stderr)
            return 1
        return 0

    if outcome.aborted:
        print("[debug] Replay debugging was aborted before completion.", file=sys.stderr)
        return 130
    if outcome.execution is not None:
        for line in outcome.execution.output:
            print(line)
    try:
        session.finish("success", {})
    except TraceError as exc:
        print(f"[debug] {exc}", file=sys.stderr)
        return 1
    print(
        f"[debug] replay verified: {session.event_count} logical event(s); "
        "the debugger followed the recorded execution."
    )
    return 0


def _run_profile_command(
    file_path: Path,
    output_path: Path | None,
    *,
    output_format: str,
    max_trace_events: int,
    optimize: bool,
    backend: str = "vm",
    compiler: str | None = None,
    capabilities: CapabilityPolicy | None = None,
) -> int:
    """Execute one program and export a bounded aggregate profile/timeline."""
    if backend == "native":
        return _run_native_profile_command(
            file_path,
            output_path,
            output_format=output_format,
            optimize=optimize,
            compiler=compiler,
            capabilities=capabilities,
        )
    if file_path.suffix.lower() == ".rif":
        module, _, _ = _compile_source_file(file_path, optimize=optimize)
        if module is None:
            return 1
    elif file_path.suffix.lower() == ".rbc":
        module = _load_bytecode(file_path)
        if module is None:
            return 1
    else:
        print(
            f"[io] Expected a .rif source or .rbc bytecode file, got: {file_path}",
            file=sys.stderr,
        )
        return 2

    try:
        profiler = RuntimeProfiler(max_trace_events=max_trace_events)
    except ValueError as exc:
        print(f"[profile] {exc}", file=sys.stderr)
        return 2
    execution = None
    failure: dict[str, object] | None = None
    status = "success"
    try:
        execution = VirtualMachine(
            capabilities=capabilities,
        ).execute(module, profiler=profiler)
    except VMRuntimeError as exc:
        status = "error"
        _print_runtime_error(exc, str(file_path))
        diagnostic = exc.diagnostic
        failure = {
            "phase": diagnostic.phase.value,
            "message": diagnostic.message,
            "line": diagnostic.line,
            "column": diagnostic.column,
            "stack_trace": exc.format_stack_trace(),
        }
    except BytecodeValidationError as exc:
        status = "error"
        _print_diagnostics(exc.diagnostics, file_path)
        failure = {
            "phase": "bytecode",
            "diagnostics": [
                {
                    "phase": item.phase.value,
                    "message": item.message,
                    "line": item.line,
                    "column": item.column,
                }
                for item in exc.diagnostics
            ],
        }

    profile = (
        execution.runtime_profile if execution is not None
        else profiler.profile
    )
    if profile is None:
        print("[vm] Profiling did not produce a runtime snapshot.", file=sys.stderr)
        return 1

    if output_format == "chrome-trace":
        document = profile.to_chrome_trace_dict()
        document["metadata"]["status"] = status
        document["metadata"]["program_output"] = (
            list(execution.output) if execution is not None else []
        )
        if failure is not None:
            document["metadata"]["diagnostic"] = failure
    else:
        document = {
            "schema_version": 1,
            "status": status,
            "program_output": list(execution.output) if execution is not None else [],
            "profile": profile.to_dict(),
        }
        if failure is not None:
            document["diagnostic"] = failure

    rendered = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    if output_path is None:
        sys.stdout.write(rendered)
    else:
        try:
            output_path.write_text(rendered, encoding="utf-8", newline="\n")
        except OSError as exc:
            print(f"[io] Could not write {output_path}: {exc}", file=sys.stderr)
            return 1
    return 0 if status == "success" else 1


def _load_json_document(path: Path) -> dict[str, object] | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"[io] Could not read {path}: {exc}", file=sys.stderr)
        return None
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"[json] Could not parse {path}: {exc}", file=sys.stderr)
        return None
    if not isinstance(document, dict):
        print(f"[json] Expected a JSON object in {path}.", file=sys.stderr)
        return None
    return document


def _write_analysis_document(
    document: dict[str, object], output_path: Path | None
) -> int:
    rendered = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if output_path is None:
        sys.stdout.write(rendered)
        return 0
    try:
        output_path.write_text(rendered, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"[io] Could not write {output_path}: {exc}", file=sys.stderr)
        return 1
    print(f"Analysis written to {output_path}")
    return 0


def _run_analyze_profile_command(
    profile_path: Path,
    output_path: Path | None,
    *,
    output_format: str,
    top_n: int,
    min_share: float,
) -> int:
    document = _load_json_document(profile_path)
    if document is None:
        return 1
    try:
        advice = analyze_profile_document(document, top_n=top_n, min_share=min_share)
    except (PerformanceDataError, ValueError) as exc:
        print(f"[performance] {exc}", file=sys.stderr)
        return 2
    if output_format == "json":
        return _write_analysis_document(advice, output_path)
    rendered = render_profile_advice(advice)
    if output_path is None:
        print(rendered)
        return 0
    try:
        output_path.write_text(rendered, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"[io] Could not write {output_path}: {exc}", file=sys.stderr)
        return 1
    print(f"Analysis written to {output_path}")
    return 0


def _run_compare_benchmarks_command(
    baseline_path: Path,
    candidate_path: Path,
    output_path: Path | None,
    *,
    output_format: str,
) -> int:
    baseline = _load_json_document(baseline_path)
    candidate = _load_json_document(candidate_path)
    if baseline is None or candidate is None:
        return 1
    try:
        comparison = compare_benchmark_documents(baseline, candidate)
    except (PerformanceDataError, ValueError) as exc:
        print(f"[performance] {exc}", file=sys.stderr)
        return 2
    if output_format == "json":
        return _write_analysis_document(comparison, output_path)
    rendered = render_benchmark_comparison(comparison)
    if output_path is None:
        print(rendered)
        return 0
    try:
        output_path.write_text(rendered, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"[io] Could not write {output_path}: {exc}", file=sys.stderr)
        return 1
    print(f"Comparison written to {output_path}")
    return 0


def _run_format_command(file_path: Path, *, check: bool = False, write: bool = False, output_path: Path | None = None) -> int:
    if file_path.suffix.lower() != ".rif":
        print(f"[format] Expected a .rif source file, got: {file_path}", file=sys.stderr)
        return 2
    source = _read_source(file_path)
    if source is None:
        return 1
    from rifai.formatter import FormatError, format_source
    try:
        formatted = format_source(source)
    except FormatError as exc:
        _print_diagnostics(exc.diagnostics, file_path)
        return 1
    if check:
        if formatted != source:
            print(f"Formatting required: {file_path}", file=sys.stderr)
            return 1
        print(f"Already formatted: {file_path}")
        return 0
    destination = file_path if write else output_path
    if destination is None:
        sys.stdout.write(formatted)
        return 0
    try:
        destination.write_text(formatted, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"[io] Could not write {destination}: {exc}", file=sys.stderr)
        return 1
    print(f"Formatted: {destination}")
    return 0

def _run_language_tests(path: Path, *, verbose: bool = False) -> int:
    from rifai.testing import run_tests
    return run_tests(path, verbose=verbose)

def _run_repl_command(*, optimize: bool = True) -> int:
    from rifai.repl import run_repl
    return run_repl(optimize=optimize)

def build_parser() -> argparse.ArgumentParser:
    """Build the top-level Rifa'i CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="rifai",
        description="Rifa'i source compiler, bytecode toolchain, virtual machine, and native C11 backend.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)
    source_commands = (
        ("tokens", "Lex a Rifa'i source file and inspect its tokens."),
        ("parse", "Lex and parse a Rifa'i source file."),
        ("ast", "Lex, parse, and print the Rifa'i AST."),
        ("check", "Run lexical, syntax, and semantic validation."),
    )
    for name, help_text in source_commands:
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("file", type=Path, help="Path to a .rif source file.")

    compile_parser = subparsers.add_parser(
        "compile",
        help="Compile a .rif source file into a .rbc bytecode module.",
    )
    compile_parser.add_argument("file", type=Path, help="Path to a .rif source file.")
    compile_parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output .rbc path (defaults to the source path with a .rbc suffix).",
    )
    compile_parser.add_argument(
        "--no-optimize",
        action="store_true",
        help="Disable both bytecode and IR optimizations for debugging or benchmarking.",
    )

    native_parser = subparsers.add_parser(
        "native",
        help="Compile a .rif source file into a standalone native executable.",
    )
    native_parser.add_argument("file", type=Path, help="Path to a .rif source file.")
    native_parser.add_argument(
        "-o", "--output", type=Path,
        help="Native executable path (defaults to the source path without .rif).",
    )
    native_parser.add_argument(
        "--compiler", type=str,
        help="C compiler command (defaults to CC, then clang, gcc, or cc).",
    )
    native_parser.add_argument(
        "-O", "--opt-level", type=int, choices=(0, 1, 2, 3), default=2,
        help="Native compiler optimization level (default: 2).",
    )
    native_parser.add_argument(
        "--emit-c", type=Path,
        help="Also write the generated C11 source to this path.",
    )
    native_parser.add_argument(
        "--no-optimize", action="store_true",
        help="Disable Rifa'i IR optimizations before native lowering.",
    )
    _add_capability_arguments(native_parser)
    native_parser.add_argument("--max-steps", type=int, default=1_000_000, help="Maximum executed IR operations and terminators.")
    native_parser.add_argument("--max-stack-depth", type=int, default=100_000, help="Maximum reserved C-frame local, SSA, edge-copy, and root slots across active calls.")
    native_parser.add_argument("--max-call-depth", type=int, default=1_024, help="Maximum active native call frames, including main.")
    native_parser.add_argument("--max-string-length", type=int, default=16 * 1024 * 1024, help="Maximum Unicode code points per string.")
    native_parser.add_argument("--max-output-chars", type=int, default=16 * 1024 * 1024, help="Maximum total printed Unicode code points.")
    native_parser.add_argument("--max-integer-bits", type=int, default=1_000_000, help="Maximum integer bit length.")
    native_parser.add_argument("--max-array-items", type=int, default=1_000_000, help="Maximum items in one array.")
    native_parser.add_argument("--max-file-bytes", type=int, default=1_048_576, help="Maximum bytes read or written per file.")
    native_parser.add_argument("--max-alloc-bytes", type=int, default=256 * 1024 * 1024, help="Maximum live tracked native allocation bytes.")
    native_parser.add_argument("--gc-threshold", type=int, default=512, help="Tracked allocations between safe-point GC cycles.")
    native_parser.add_argument("--no-gc", action="store_true", help="Disable automatic mark-and-sweep collection.")

    run_parser = subparsers.add_parser(
        "run",
        help="Compile and execute a .rif file, or execute an existing .rbc file.",
    )
    run_parser.add_argument(
        "file",
        type=Path,
        help="Path to a .rif source file or .rbc bytecode file.",
    )
    run_parser.add_argument(
        "--no-optimize",
        action="store_true",
        help="Disable bytecode and IR optimization for .rif source files.",
    )
    _add_capability_arguments(run_parser)

    profile_parser = subparsers.add_parser(
        "profile",
        help="Profile VM or Native execution and export versioned runtime evidence.",
    )
    profile_parser.add_argument("file", type=Path, help="Path to a .rif source or .rbc bytecode file.")
    profile_parser.add_argument("-o", "--output", type=Path, help="Write the profile document to this path.")
    profile_parser.add_argument(
        "--backend", choices=("vm", "native"), default="vm",
        help="Execution backend to profile (default: vm).",
    )
    profile_parser.add_argument(
        "--compiler", type=str,
        help="C compiler command for --backend native (defaults to CC, then clang/gcc/cc).",
    )
    profile_parser.add_argument(
        "--format", choices=("json", "chrome-trace"), default="json",
        help="Output format: versioned JSON or Chrome Trace Event JSON (default: json).",
    )
    profile_parser.add_argument(
        "--max-trace-events", type=int, default=10_000,
        help="Maximum instruction events retained in the trace (0 disables trace events; default: 10000).",
    )
    profile_parser.add_argument(
        "--no-optimize", action="store_true",
        help="Disable compiler optimizations before profiling source files.",
    )
    _add_capability_arguments(profile_parser)

    analyze_profile_parser = subparsers.add_parser(
        "analyze-profile",
        help="Analyze a saved VM profile and rank evidence-backed optimization opportunities.",
    )
    analyze_profile_parser.add_argument("profile", type=Path, help="JSON output from 'rifai profile'.")
    analyze_profile_parser.add_argument("-o", "--output", type=Path, help="Write the analysis to this path.")
    analyze_profile_parser.add_argument(
        "--format", choices=("text", "json"), default="text",
        help="Human-readable advice or machine-readable JSON (default: text).",
    )
    analyze_profile_parser.add_argument(
        "--top", type=int, default=10,
        help="Maximum functions, source locations, and opcodes to rank (1..100).",
    )
    analyze_profile_parser.add_argument(
        "--min-share", type=float, default=0.10,
        help="Minimum opcode-group instruction share for heuristic recommendations (0..1; default: 0.10).",
    )

    compare_benchmarks_parser = subparsers.add_parser(
        "compare-benchmarks",
        help="Compare pipeline benchmark JSON reports from matching environments.",
    )
    compare_benchmarks_parser.add_argument("baseline", type=Path, help="Earlier benchmark JSON report.")
    compare_benchmarks_parser.add_argument("candidate", type=Path, help="New benchmark JSON report.")
    compare_benchmarks_parser.add_argument("-o", "--output", type=Path, help="Write the comparison to this path.")
    compare_benchmarks_parser.add_argument(
        "--format", choices=("text", "json"), default="text",
        help="Human-readable comparison or machine-readable JSON (default: text).",
    )

    disasm_parser = subparsers.add_parser(
        "disasm",
        help="Verify and disassemble a compiled Rifa'i .rbc file.",
    )
    disasm_parser.add_argument("file", type=Path, help="Path to a .rbc bytecode file.")

    vm_parser = subparsers.add_parser(
        "vm",
        help="Verify and execute a compiled Rifa'i .rbc file in the Rifa'i VM.",
    )
    vm_parser.add_argument("file", type=Path, help="Path to a .rbc bytecode file.")
    _add_capability_arguments(vm_parser)

    inspect_parser = subparsers.add_parser(
        "inspect",
        help="Export lexer, AST, semantic, and bytecode pipeline data as JSON.",
    )
    inspect_parser.add_argument("file", type=Path, help="Path to a .rif source file.")
    inspect_parser.add_argument("-o", "--output", type=Path, help="Write JSON to this path instead of stdout.")
    inspect_parser.add_argument("--no-optimize", action="store_true", help="Inspect without bytecode or IR optimization.")

    debug_parser = subparsers.add_parser(
        "debug",
        help="Debug a .rif source program or a compiled .rbc module.",
    )
    debug_parser.add_argument("file", nargs="?", type=Path, help="Path to a .rif source file, unless --replay is used.")
    debug_parser.add_argument("--replay", type=Path, help="Replay and debug a recorded .rtrace event trace.")
    debug_parser.add_argument(
        "-b", "--breakpoint", action="append", type=int, default=[],
        help="Pause before executing instructions mapped to this source line; may be repeated.",
    )
    debug_parser.add_argument(
        "--no-optimize", action="store_true",
        help="Disable bytecode and IR optimization to retain the most direct source-level stepping.",
    )

    _add_capability_arguments(debug_parser)

    record_parser = subparsers.add_parser(
        "record",
        help="Execute a source/bytecode program and record its deterministic runtime events.",
    )
    record_parser.add_argument("file", type=Path, help="Path to a .rif source or .rbc bytecode program.")
    record_parser.add_argument("-o", "--output", type=Path, required=True, help="Output .rtrace trace file.")
    record_parser.add_argument("--no-optimize", action="store_true", help="Disable compiler optimizations for source programs.")
    record_parser.add_argument("--no-redact-sensitive", action="store_true", help="Keep sensitive effect arguments/results in the trace; use only in trusted environments.")
    record_parser.add_argument("--compact", action="store_true", help="Write compact JSON while preserving every logical event.")
    _add_capability_arguments(record_parser)

    replay_parser = subparsers.add_parser(
        "replay",
        help="Replay a verified deterministic event trace without repeating recorded external effects.",
    )
    replay_parser.add_argument("trace", type=Path, help="Path to a .rtrace trace file.")
    replay_parser.add_argument("--program", type=Path, help="Override the source/bytecode path stored in the trace.")
    replay_parser.add_argument("--file-read-root", type=Path, help="Supply the original FileRead root fingerprint match.")
    replay_parser.add_argument("--file-write-root", type=Path, help="Supply the original FileWrite root fingerprint match.")

    repl_parser = subparsers.add_parser("repl", help="Start the interactive Rifa'i REPL.")
    repl_parser.add_argument("--no-optimize", action="store_true", help="Disable compiler optimizations.")

    format_parser = subparsers.add_parser("format", help="Format a Rifa'i source file.")
    format_parser.add_argument("file", type=Path, help="Path to a .rif source file.")
    format_group = format_parser.add_mutually_exclusive_group()
    format_group.add_argument("--check", action="store_true", help="Check formatting without changing the file.")
    format_group.add_argument("--write", action="store_true", help="Rewrite the source file in place.")
    format_group.add_argument("-o", "--output", type=Path, help="Write formatted source to another file.")

    test_parser = subparsers.add_parser("test", help="Run Rifa'i language tests.")
    test_parser.add_argument("path", nargs="?", type=Path, default=Path("tests/language"))
    test_parser.add_argument("-v", "--verbose", action="store_true", help="Show every passing test.")

    assure_parser = subparsers.add_parser(
        "assure",
        help="Run configured language, source, TwinSpec, and concurrent-schedule assurance checks.",
    )
    assure_parser.add_argument("path", nargs="?", type=Path, default=Path("."), help="Project directory, .rif file, TwinSpec suite, or *.schedule.json scenario.")
    assure_parser.add_argument("--manifest", type=Path, help="Use a project-local rifai-assurance.toml manifest.")
    assure_parser.add_argument("--targets", help="Override execution targets: vm,native (default: manifest/discovery).")
    assure_parser.add_argument("--seed", type=int, help="Override the deterministic property-test seed.")
    assure_parser.add_argument("--cases", type=int, help="Override TwinSpec case counts.")
    assure_parser.add_argument("--no-minimize", action="store_true", help="Disable TwinSpec failure shrinking.")
    assure_parser.add_argument("--compiler", help="C compiler command for Native C11 checks.")
    assure_parser.add_argument("--compile-timeout", type=int, default=120, help="Native compiler timeout in seconds.")
    assure_parser.add_argument("--run-timeout", type=float, default=10.0, help="Native executable timeout in seconds.")
    assure_parser.add_argument("--max-steps", type=int, default=1_000_000, help="Execution step budget for VM and Native checks.")
    assure_parser.add_argument("--format", choices=("text", "json", "markdown"), default="text", help="Assurance report format.")
    assure_parser.add_argument("-o", "--output", type=Path, help="Write the report to this path.")

    twinspec_parser = subparsers.add_parser(
        "twinspec",
        help="Run deterministic property tests and compare the VM with Native C11.",
    )
    twinspec_parser.add_argument("suite", type=Path, help="Path to a version-1 TwinSpec TOML suite.")
    twinspec_parser.add_argument("--targets", default="vm,native", help="Comma-separated targets: vm,native (default: both).")
    twinspec_parser.add_argument("--seed", type=int, default=42, help="Deterministic generation seed (default: 42).")
    twinspec_parser.add_argument("--cases", type=int, help="Override the case count for every property.")
    twinspec_parser.add_argument("--compiler", help="C compiler command for the native target.")
    twinspec_parser.add_argument("--compile-timeout", type=int, default=120, help="Native compiler timeout in seconds.")
    twinspec_parser.add_argument("--run-timeout", type=float, default=10.0, help="Native executable timeout in seconds.")
    twinspec_parser.add_argument("--max-steps", type=int, default=1_000_000, help="Execution step budget for each target.")
    twinspec_parser.add_argument("--failures-dir", type=Path, default=Path("twinspec-failures"), help="Directory for minimized .rif and JSON failure artifacts.")
    twinspec_parser.add_argument("--json-output", type=Path, help="Write a machine-readable suite report to this path.")
    twinspec_parser.add_argument("--no-minimize", action="store_true", help="Do not minimize the first failing case in each property.")
    twinspec_parser.add_argument("--minimize-budget", type=int, default=64, help="Maximum shrink attempts per failing property.")

    schedule_parser = subparsers.add_parser(
        "schedule-explore",
        help="Explore bounded concurrent schedules and check model invariants.",
    )
    schedule_parser.add_argument("scenario", type=Path, help="Path to a .schedule.json scenario.")
    schedule_parser.add_argument("--seed", type=int, default=42, help="Deterministic exploration seed.")
    schedule_parser.add_argument("--max-schedules", type=int, help="Maximum terminal/deadlock/failure schedules.")
    schedule_parser.add_argument("--max-states", type=int, help="Maximum unique execution states.")
    schedule_parser.add_argument("--no-por", action="store_true", help="Disable partial-order reduction.")
    schedule_parser.add_argument("--no-minimize", action="store_true", help="Disable failing-schedule shrinking.")
    schedule_parser.add_argument("--minimize-budget", type=int, default=64, help="Maximum schedule-shrink attempts.")
    schedule_parser.add_argument("--format", choices=("text", "json"), default="text", help="Exploration report format.")
    schedule_parser.add_argument("-o", "--output", type=Path, help="Write the report to this path.")

    subparsers.add_parser("debug-adapter", help="Start the Rifa'i Debug Adapter Protocol server over stdio.")
    subparsers.add_parser("lsp", help="Start the Rifa'i Language Server over stdio.")

    package_parser = subparsers.add_parser(
        "pkg",
        help="Manage Rifa'i projects, dependencies, lockfiles, and package registries.",
    )
    package_parser.add_argument(
        "--project", type=Path, default=Path("."),
        help="Project directory or rifai.toml path (default: current directory).",
    )
    package_parser.add_argument(
        "--registry", type=str,
        help="Registry URL or local directory; overrides [registries].default.",
    )
    package_commands = package_parser.add_subparsers(dest="pkg_action", required=True)

    init_parser = package_commands.add_parser("init", help="Initialize a Rifa'i package in a directory.")
    init_parser.add_argument("path", nargs="?", type=Path, default=Path("."))
    init_parser.add_argument("--name", type=str, help="Package name (defaults to the directory name).")

    new_parser = package_commands.add_parser("new", help="Create a new Rifa'i project directory.")
    new_parser.add_argument("name", type=str, help="New project/package name.")

    add_parser = package_commands.add_parser("add", help="Add and install a registry or local path dependency.")
    add_parser.add_argument("name", type=str)
    class _ExplicitVersion(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            setattr(namespace, self.dest, values)
            setattr(namespace, "version_explicit", True)
    add_parser.set_defaults(version="*", version_explicit=False, path=None)
    add_parser.add_argument("version", nargs="?", default="*", action=_ExplicitVersion, help="SemVer range (default: latest compatible).")
    add_parser.add_argument("--path", type=str, help="Use a local package directory instead of a registry version.")

    remove_parser = package_commands.add_parser("remove", help="Remove a direct dependency.")
    remove_parser.add_argument("name", type=str)

    build_parser = package_commands.add_parser("build", help="Resolve dependencies and compile the package entry to verified bytecode.")
    build_parser.add_argument("--locked", action="store_true", help="Require an existing, unchanged rifai.lock.")
    build_parser.add_argument("--no-optimize", action="store_true", help="Disable IR and bytecode optimization.")

    install_parser = package_commands.add_parser("install", help="Install dependencies from rifai.lock when possible.")
    install_parser.add_argument("--locked", action="store_true", help="Require an existing, unchanged lockfile.")

    package_commands.add_parser("update", help="Refresh every dependency to the newest versions satisfying manifest ranges.")

    package_commands.add_parser("list", help="List direct and transitive locked dependencies.")
    package_commands.add_parser("verify", help="Verify installed package files against the lockfile.")

    search_parser = package_commands.add_parser("search", help="Search the configured registry catalog.")
    search_parser.add_argument("query", type=str)

    info_parser = package_commands.add_parser("info", help="Show published versions for a package.")
    info_parser.add_argument("name", type=str)

    pack_parser = package_commands.add_parser("pack", help="Build a source package archive.")
    pack_parser.add_argument("-o", "--output", type=Path, help="Output .tar.gz path.")

    package_commands.add_parser("publish", help="Publish an immutable package version to the configured registry.")

    workspace_parser = package_commands.add_parser("workspace", help="Inspect and validate a multi-package workspace.")
    workspace_commands = workspace_parser.add_subparsers(dest="workspace_action", required=True)
    workspace_commands.add_parser("list", help="List workspace packages.")
    workspace_commands.add_parser("graph", help="Print local dependency edges.")
    workspace_commands.add_parser("check", help="Validate members, paths, and dependency cycles.")
    workspace_build_parser = workspace_commands.add_parser("build", help="Build every package in dependency order.")
    workspace_build_parser.add_argument("--locked", action="store_true", help="Require an unchanged lockfile for every package.")
    workspace_build_parser.add_argument("--no-optimize", action="store_true", help="Disable compiler optimizations.")

    registry_parser = package_commands.add_parser("registry-serve", help="Run the reference Rifa'i registry server.")
    registry_parser.add_argument("--root", type=Path, default=Path("./rifai-registry"), help="Filesystem registry root.")
    registry_parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1).")
    registry_parser.add_argument("--port", type=int, default=8765, help="TCP port (default: 8765).")
    registry_parser.add_argument("--read-token", help="Optional bearer token required for reads.")
    registry_parser.add_argument("--publish-token", help="Bearer token required for publishing.")
    registry_parser.add_argument("--storage-url", help="Optional HTTPS GET/PUT object-storage endpoint.")
    registry_parser.add_argument("--storage-token", help="Bearer token for the upstream object store.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entrypoint for the Rifa'i CLI."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "pkg":
        from rifai.package_manager import run_package_command
        return run_package_command(args)

    if args.command == "compile":
        return _run_compile_command(
            args.file,
            args.output,
            optimize=not args.no_optimize,
        )
    if args.command == "native":
        return _run_native_command(
            args.file,
            args.output,
            compiler=args.compiler,
            optimization=args.opt_level,
            emit_c_path=args.emit_c,
            optimize=not args.no_optimize,
            allow_file_io=args.allow_file_io,
            file_read_root=args.file_read_root,
            file_write_root=args.file_write_root,
            max_steps=args.max_steps,
            max_stack_depth=args.max_stack_depth,
            max_call_depth=args.max_call_depth,
            max_string_length=args.max_string_length,
            max_output_chars=args.max_output_chars,
            max_integer_bits=args.max_integer_bits,
            max_array_items=args.max_array_items,
            max_file_bytes=args.max_file_bytes,
            max_alloc_bytes=args.max_alloc_bytes,
            gc_threshold=args.gc_threshold,
            gc_enabled=not args.no_gc,
        )
    if args.command == "record":
        try:
            policy = _cli_capability_policy(
                args.file,
                allow_file_io=args.allow_file_io,
                file_read_root=args.file_read_root,
                file_write_root=args.file_write_root,
            )
        except (OSError, ValueError) as exc:
            print(f"[capability] {exc}", file=sys.stderr)
            return 2
        return _run_record_command(
            args.file,
            args.output,
            optimize=not args.no_optimize,
            capabilities=policy,
            redact_sensitive=not args.no_redact_sensitive,
            compact=args.compact,
        )
    if args.command == "replay":
        return _run_replay_command(
            args.trace,
            args.program,
            file_read_root=args.file_read_root,
            file_write_root=args.file_write_root,
        )
    if args.command == "profile":
        try:
            policy = _cli_capability_policy(
                args.file,
                allow_file_io=args.allow_file_io,
                file_read_root=args.file_read_root,
                file_write_root=args.file_write_root,
            )
        except (OSError, ValueError) as exc:
            print(f"[capability] {exc}", file=sys.stderr)
            return 2
        return _run_profile_command(
            args.file,
            args.output,
            output_format=args.format,
            max_trace_events=args.max_trace_events,
            optimize=not args.no_optimize,
            backend=args.backend,
            compiler=args.compiler,
            capabilities=policy,
        )
    if args.command == "analyze-profile":
        return _run_analyze_profile_command(
            args.profile,
            args.output,
            output_format=args.format,
            top_n=args.top,
            min_share=args.min_share,
        )
    if args.command == "compare-benchmarks":
        return _run_compare_benchmarks_command(
            args.baseline,
            args.candidate,
            args.output,
            output_format=args.format,
        )
    if args.command == "debug" and args.replay is not None:
        return _run_debug_replay_command(
            args.replay,
            args.file,
            args.breakpoint,
            file_read_root=args.file_read_root,
            file_write_root=args.file_write_root,
        )
    if args.command == "debug" and args.file is None:
        print("[debug] Provide a source file or --replay <trace>.", file=sys.stderr)
        return 2
    if args.command in {"run", "vm", "debug"}:
        try:
            policy = _cli_capability_policy(
                args.file,
                allow_file_io=args.allow_file_io,
                file_read_root=args.file_read_root,
                file_write_root=args.file_write_root,
            )
        except (OSError, ValueError) as exc:
            print(f"[capability] {exc}", file=sys.stderr)
            return 2
        if args.command == "run":
            return _run_command(args.file, optimize=not args.no_optimize, capabilities=policy)
        if args.command == "vm":
            return _run_vm_command(args.file, capabilities=policy)
        return _run_debug_command(
            args.file,
            args.breakpoint,
            optimize=not args.no_optimize,
            capabilities=policy,
        )
    if args.command == "inspect":
        if args.file.suffix.lower() != ".rif":
            print(f"[io] Expected a .rif source file, got: {args.file}", file=sys.stderr)
            return 2
        return _run_inspect_command(args.file, args.output, optimize=not args.no_optimize)
    if args.command == "repl":
        return _run_repl_command(optimize=not args.no_optimize)
    if args.command == "format":
        return _run_format_command(args.file, check=args.check, write=args.write, output_path=args.output)
    if args.command == "test":
        return _run_language_tests(args.path, verbose=args.verbose)
    if args.command == "assure":
        from rifai.assurance import run_assurance
        return run_assurance(
            args.path,
            manifest=args.manifest,
            targets=args.targets,
            seed=args.seed,
            cases=args.cases,
            minimize=False if args.no_minimize else None,
            compiler=args.compiler,
            compile_timeout=args.compile_timeout,
            run_timeout=args.run_timeout,
            max_steps=args.max_steps,
            output_format=args.format,
            output_path=args.output,
        )
    if args.command == "twinspec":
        from rifai.twinspec import run_twinspec
        return run_twinspec(
            args.suite,
            targets=args.targets,
            seed=args.seed,
            cases=args.cases,
            compiler=args.compiler,
            compile_timeout=args.compile_timeout,
            run_timeout=args.run_timeout,
            max_steps=args.max_steps,
            minimize=not args.no_minimize,
            minimize_budget=args.minimize_budget,
            failures_dir=args.failures_dir,
            json_output=args.json_output,
        )
    if args.command == "schedule-explore":
        from rifai.concurrency_assurance import main as schedule_main
        forwarded = [str(args.scenario), "--seed", str(args.seed)]
        if args.max_schedules is not None:
            forwarded.extend(["--max-schedules", str(args.max_schedules)])
        if args.max_states is not None:
            forwarded.extend(["--max-states", str(args.max_states)])
        if args.no_por:
            forwarded.append("--no-por")
        if args.no_minimize:
            forwarded.append("--no-minimize")
        forwarded.extend(["--minimize-budget", str(args.minimize_budget), "--format", args.format])
        if args.output is not None:
            forwarded.extend(["--output", str(args.output)])
        return schedule_main(forwarded)
    if args.command == "debug-adapter":
        from rifai.vm.dap import serve
        return serve()
    if args.command == "lsp":
        from rifai.lsp import serve
        return serve()

    commands = {
        "tokens": _run_tokens_command,
        "parse": _run_parse_command,
        "ast": _run_ast_command,
        "check": _run_check_command,
        "disasm": _run_disasm_command,
    }
    command = commands.get(args.command)
    if command is None:
        parser.print_help()
        return 2
    return command(args.file)
