from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

_SEEDS = (
    "print(1);",
    "fn identity(value: int) -> int { return value; } print(identity(42));",
    "let values: int[] = [1, 2, 3]; print(len(values));",
    "if (true) { print(1); } else { print(2); }",
    "enum Maybe<T: Display> { Some(T), None } print(Maybe<int>.Some(3));",
)
_MUTATION_TOKENS = (
    "(", ")", "{", "}", "[", "]", ";", ",", ":", "fn", "let",
    "print", "true", "false", "==", "!=", "+", "-", "*/", "->",
    '"unterminated', "// fuzz", "/* comment */", "Option<int>",
)
_WORKER = r'''
import json
import random
import sys
from io import BytesIO
from pathlib import Path

from rifai import ArrayValue, BytecodeSerializer, BytecodeVerifier, Compiler, VirtualMachine
from rifai.lsp import read_message, serve
from rifai.vm.dap import DAPProtocolError, RifaIDebugAdapter
from rifai.bytecode.serializer import BytecodeFormatError
from rifai.frontend.lexer import Lexer
from rifai.frontend.parser import Parser
from rifai.json_limits import JSONNestingError, enforce_json_nesting_limit

batch = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for case_index, case in enumerate(batch):
    try:
        source = case["source"]
        tokens = Lexer(source).scan_tokens()
        parsed = Parser(tokens.tokens).parse()
        assert isinstance(parsed.has_errors, bool)
        compilation = Compiler().compile(source, source_name=f"fuzz-case-{case_index}.rif")
        if compilation.is_success and compilation.module is not None:
            payload = BytecodeSerializer.to_bytes(compilation.module)
            rng = random.Random(case["seed"])
            for _ in range(12):
                candidate = bytearray(payload)
                for _ in range(rng.randint(1, 4)):
                    offset = rng.randrange(len(candidate))
                    candidate[offset] ^= 1 << rng.randrange(8)
                try:
                    decoded = BytecodeSerializer.from_bytes(bytes(candidate))
                except BytecodeFormatError:
                    continue
                checked = BytecodeVerifier().verify(decoded)
                assert isinstance(checked.is_valid, bool)

        depth_rng = random.Random(case["seed"] ^ 0x53)
        for _ in range(4):
            depth = depth_rng.randrange(0, 180)
            document = '{"payload":' + ('[' * depth) + '0' + (']' * depth) + '}'
            try:
                enforce_json_nesting_limit(document)
            except JSONNestingError:
                pass

        value = 1
        type_name = "int"
        for _ in range(depth_rng.randrange(0, 180)):
            value = ArrayValue(element_type=type_name, items=[value])
            type_name += "[]"
        assert isinstance(VirtualMachine._matches_type(value, type_name), bool)

        nested_value = {"sample": "value"}
        for _ in range(depth_rng.randrange(0, 150)):
            nested_value = {"next": nested_value}
        lsp_document = {
            "jsonrpc": "2.0",
            "id": case_index + 1,
            "method": "unknown/fuzz-method",
            "params": nested_value,
        }
        lsp_payload = json.dumps(lsp_document, separators=(",", ":")).encode("utf-8")
        lsp_frame = (
            f"Content-Length: {len(lsp_payload)}\r\n\r\n".encode("ascii")
            + lsp_payload
        )
        lsp_output = BytesIO()
        assert serve(BytesIO(lsp_frame), lsp_output) == 0
        response_body = read_message(BytesIO(lsp_output.getvalue()))
        if response_body is not None:
            json.loads(response_body.decode("utf-8"))

        dap_document = {
            "seq": case_index + 1,
            "type": "request",
            "command": "initialize",
            "arguments": nested_value,
        }
        dap_payload = json.dumps(dap_document, separators=(",", ":")).encode("utf-8")
        dap_frame = (
            f"Content-Length: {len(dap_payload)}\r\n\r\n".encode("ascii")
            + dap_payload
        )
        adapter = RifaIDebugAdapter(BytesIO(dap_frame), BytesIO())
        try:
            message = adapter._read_message()
            assert isinstance(message, dict)
        except DAPProtocolError:
            # Depth-limit rejections are expected outcomes for hostile payloads.
            pass
    except Exception as exc:
        print(
            f"case_index={case_index} seed={case.get('seed')} "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        raise
'''


def _mutate(base: str, rng: random.Random) -> str:
    value = base
    for _ in range(rng.randint(1, 7)):
        operation = rng.randrange(4)
        if operation == 0:
            position = rng.randrange(len(value) + 1)
            token = rng.choice(_MUTATION_TOKENS)
            value = value[:position] + token + value[position:]
        elif operation == 1 and value:
            start = rng.randrange(len(value))
            end = min(len(value), start + rng.randint(1, 12))
            value = value[:start] + value[end:]
        elif operation == 2 and value:
            position = rng.randrange(len(value))
            value = value[:position] + rng.choice(_MUTATION_TOKENS) + value[position + 1 :]
        else:
            value += rng.choice(_MUTATION_TOKENS)
        value = value[:2048]
    return value


def _run_batch(batch: list[dict[str, object]], timeout: float) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory(prefix="rifai-fuzz-") as temporary:
        payload = Path(temporary) / "batch.json"
        payload.write_text(json.dumps(batch, ensure_ascii=False), encoding="utf-8")
        try:
            completed = subprocess.run(
                [sys.executable, "-c", _WORKER, str(payload)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            return False, f"timeout after {timeout}s: {exc}"
        if completed.returncode != 0:
            return False, completed.stderr[-8000:] or completed.stdout[-8000:]
    return True, ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run isolated deterministic mutation fuzzing across the Rifa'i frontend, bytecode verifier, runtime values, and LSP/DAP framing."
    )
    parser.add_argument("--cases", type=int, default=64)
    parser.add_argument("--seed", type=int, default=5301)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--timeout", type=float, default=8.0, help="Wall-clock budget per isolated worker batch.")
    parser.add_argument("--artifacts-dir", type=Path, default=Path(".rifai/fuzz"))
    args = parser.parse_args(argv)
    if type(args.cases) is not int or not 1 <= args.cases <= 100_000:
        parser.error("--cases must be between 1 and 100000")
    if type(args.batch_size) is not int or not 1 <= args.batch_size <= 128:
        parser.error("--batch-size must be between 1 and 128")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")

    rng = random.Random(args.seed)
    cases = [
        {"id": index, "seed": rng.getrandbits(64), "source": _mutate(rng.choice(_SEEDS), rng)}
        for index in range(args.cases)
    ]
    failures: list[dict[str, object]] = []
    batches = [
        cases[start : start + args.batch_size]
        for start in range(0, len(cases), args.batch_size)
    ]
    args.artifacts_dir.mkdir(parents=True, exist_ok=True)

    for batch_index, batch in enumerate(batches):
        passed, details = _run_batch(batch, args.timeout)
        if passed:
            continue
        batch_dir = args.artifacts_dir / f"batch-{batch_index:04d}"
        batch_dir.mkdir(parents=True, exist_ok=True)
        for case in batch:
            case_path = batch_dir / f"case-{case['id']:06d}.rif"
            case_path.write_text(str(case["source"]), encoding="utf-8", newline="\n")
            failures.append({
                "id": case["id"], "seed": case["seed"],
                "source_file": case_path.name, "batch": batch_index, "details": details,
            })
        (batch_dir / "failure.json").write_text(
            json.dumps({"format": "rifai.fuzz.failure.v1", "cases": batch, "details": details},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    summary = {
        "format": "rifai.fuzz.run.v1", "seed": args.seed, "cases": args.cases,
        "batch_size": args.batch_size, "batch_timeout_seconds": args.timeout,
        "batches": len(batches),
        "failed_batches": len({item["batch"] for item in failures}),
        "saved_cases": len(failures), "failures": failures,
    }
    (args.artifacts_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"Deterministic fuzzing: {args.cases} cases in {len(batches)} isolated batches; "
        f"{summary['failed_batches']} failed batch(es), {len(failures)} case artifact(s)."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
