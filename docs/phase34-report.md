# Phase 34 — Advanced Error Handling

## Objective

Complete the typed Result workflow introduced in Phase 30 with explicit error propagation and composable transformation/recovery helpers. Recoverable application errors remain ordinary statically typed values. The compiler lowers propagation into existing control flow, enum operations, and function returns; it does not add hidden exception unwinding.

## Language surface

### Postfix Result propagation

The postfix `?` operator unwraps `Ok(T)` and propagates `Err(E)` from the current function:

```rif
import "@std/result";

fn parse_count(value: int, valid: bool) -> Result<int, string> {
    if (valid) {
        return Result<int, string>.Ok(value);
    }
    return Result<int, string>.Err("offline");
}

fn stringify(value: Result<int, string>) -> Result<string, string> {
    let count: int = value?;
    return Result<string, string>.Ok(to_string(count));
}
```

For an operand `Result<T, E>`, `value?` has the success payload type `T`. If the operand is `Err(error)`, the current function returns `Err(error)` using the function's own `Result<U, E>` type. The success type may differ between caller and callee; the error payload type must match exactly.

The compiler restricts `?` to the standard generic `Result<T, E>` enum and only permits it inside a function whose return type is `Result<U, E>`. It rejects non-Result operands, non-Result enclosing return types, usage outside functions, and mismatched error types. The operand is evaluated once.

### Result combinators

The `@std/result` module keeps the original helpers and adds:

- `map(result, transform)`: transform only the success payload.
- `map_err(result, transform)`: transform only the error payload.
- `and_then(result, transform)`: chain a function that returns another Result.
- `or_else(result, recover)`: recover from an error with another Result.
- `unwrap_or_else(result, fallback)`: turn an error into a fallback success value.

These functions accept statically typed function values, so ordinary named functions and Phase 32 closures can be used as transformations.

### Custom error types

The error payload `E` can be any concrete type, including a user-defined enum with payloads. Applications can model error categories such as missing resources, denied operations, invalid input, or domain-specific validation failures without collapsing them into unstructured strings.

## Compiler and runtime implementation

1. The lexer recognizes postfix `?`; the parser creates a dedicated `TryExpression` node.
2. Generic specialization resolves the operand and enclosing return types to concrete `Result<T, E>` instances and checks that their error types match.
3. Semantic analysis validates the concrete Result enum declarations, `Ok` and `Err` payload layouts, and enclosing function return type.
4. AST-to-IR lowering evaluates the operand exactly once and creates a tag-test branch:
   - `Ok`: extract the success payload and continue through a typed IR block parameter.
   - `Err`: extract the error payload, construct the enclosing function's `Result<U, E>.Err`, and terminate that path with the ordinary IR `RETURN` terminator.
5. The existing IR verifier, bytecode serializer/verifier, Python VM, and C11 native backend handle those branches and enum operations. No runtime exception stack or new opcode is needed.

## Compatibility and versioning

- Package version: 0.35.0.
- Bytecode remains v8. No bytecode opcode, serialized function metadata, or runtime ABI is added.
- Existing `Result<T, E>` constructors, match expressions, helpers, generic specializations, closures, and enum behavior remain compatible.
- VM and native execution use the same typed control-flow representation.

## Explicit boundaries

- This phase implements recoverable typed errors through `Result<T, E>`; it does not turn VM faults into catchable values.
- `try/catch`, `throw`, and implicit exception unwinding are not added. Invalid bytecode, resource-limit violations, and disabled capabilities remain source-aware runtime diagnostics.
- Error propagation requires the same error payload type in the operand and enclosing Result return type. Applications can convert between error types with `map_err` before propagation.

## Regression coverage

The Phase 34 test module covers:
- Success unwrapping and error propagation across functions with different Result success types.
- Multiple propagation layers and generic function specializations.
- User-defined enum error payloads.
- Error type mismatch, non-Result input, non-Result return type, and top-level propagation diagnostics.
- Single evaluation of the propagation operand.
- `map`, `map_err`, `and_then`, `or_else`, and `unwrap_or_else`.
- VM and native output parity with a low native GC threshold.

The example `examples/phase34_advanced_error_handling.rif` is part of the CI pipeline. The structured `rifai inspect` pipeline also resolves imports before generic specialization and semantic analysis, so imported standard-library traits, types, and Result-based code are represented consistently with normal compilation.

## Validation

Pull request [#35](https://github.com/abdelrahmanelharouny/Rifa-i/pull/35) CI passed on commit `41dafcc3fe5052009277932edf1b3c69177966ac`.

- Linux, Python 3.11: **546 passed** in 19.39 seconds.
- Windows native runtime and Win32 file-capability suite: **29 passed** in 17.74 seconds.
- Phase 34 CLI smoke: `rifai check`, `rifai run`, and `rifai inspect` all passed; output was `count=42` and `error: offline`, and inspection confirmed bytecode v8.
- Inspection now resolves source and standard-library imports before running generic specialization and semantic analysis; a regression test covers `@std/result` with postfix propagation.

Workflow run: [46689870860](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46689870860).
