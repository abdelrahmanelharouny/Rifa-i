"""Stateful interactive shell for the Rifa'i language."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from rifai.compiler import Compiler
from rifai.errors.diagnostics import Diagnostic
from rifai.vm.machine import VirtualMachine
from rifai.vm.runtime import BytecodeValidationError, VMRuntimeError


def _delimiter_depth(source: str) -> tuple[int, int, int]:
    braces = parens = brackets = 0
    in_string = escaped = in_comment = False
    index = 0
    while index < len(source):
        char = source[index]
        if in_comment:
            if char == "\n":
                in_comment = False
            index += 1
            continue
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if source.startswith("//", index):
            in_comment = True
            index += 2
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            braces += 1
        elif char == "}":
            braces -= 1
        elif char == "(":
            parens += 1
        elif char == ")":
            parens -= 1
        elif char == "[":
            brackets += 1
        elif char == "]":
            brackets -= 1
        index += 1
    return braces, parens, brackets


def run_repl(
    *,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
    optimize: bool = True,
    max_session_chars: int = 1_048_576,
) -> int:
    """Run an interactive session.

    The shell keeps a deterministic source transcript and recompiles it on each
    submission. File I/O remains disabled, so replaying earlier statements does
    not repeat external side effects. Only output from the newest submission is
    displayed.
    """
    read = input if input_fn is None else input_fn
    write = print if output_fn is None else output_fn
    history = ""
    pending: list[str] = []
    displayed_output_count = 0
    write("Rifa'i REPL — enter Rifa'i code; :help for commands, :quit to exit.")

    while True:
        try:
            line = read("... " if pending else "rifai> ")
        except (EOFError, StopIteration):
            write("")
            return 0

        command = line.strip()
        if not pending and command.startswith(":"):
            if command in {":q", ":quit", ":exit"}:
                return 0
            if command == ":help":
                write(":help  show help")
                write(":history  show the current session source")
                write(":reset  clear variables, functions, and output history")
                write(":quit  leave the REPL")
                continue
            if command == ":history":
                write(history if history else "<empty session>")
                continue
            if command == ":reset":
                history = ""
                displayed_output_count = 0
                write("Session reset.")
                continue
            write(f"Unknown REPL command: {command}")
            continue

        if not command and not pending:
            continue
        pending.append(line)
        candidate = (history + "\n" + "\n".join(pending)).lstrip("\n")
        if len(candidate) > max_session_chars:
            write(f"Session source limit ({max_session_chars} characters) exceeded.")
            pending.clear()
            continue

        compilation = Compiler(optimize=optimize).compile(candidate, source_name="<repl>")
        if not compilation.is_success or compilation.module is None:
            depths = _delimiter_depth(candidate)
            incomplete = any(value > 0 for value in depths) or any(
                "Unexpected end of file" in item.message for item in compilation.diagnostics
            )
            if incomplete:
                continue
            for diagnostic in compilation.diagnostics:
                write(diagnostic.format("<repl>"))
            pending.clear()
            continue

        try:
            execution = VirtualMachine(allow_file_io=False).execute(compilation.module)
        except VMRuntimeError as exc:
            write(exc.diagnostic.format("<repl>"))
            pending.clear()
            continue
        except BytecodeValidationError as exc:
            for diagnostic in exc.diagnostics:
                write(diagnostic.format("<repl>"))
            pending.clear()
            continue

        for output in execution.output[displayed_output_count:]:
            write(output)
        displayed_output_count = len(execution.output)
        history = candidate
        pending.clear()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rifai-repl", description="Start the interactive Rifa'i shell.")
    parser.add_argument("--no-optimize", action="store_true", help="Disable compiler optimizations.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    return run_repl(optimize=not args.no_optimize)


if __name__ == "__main__":
    raise SystemExit(main())
