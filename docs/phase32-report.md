# Phase 32 — First-Class Functions & Lexical Closures

## Objective

Promote functions from named call targets to ordinary statically typed values. Function values can be assigned, passed to other functions, returned from functions, stored in locals, and invoked indirectly. Anonymous lambdas may retain the lexical values they need after their creating function returns.

## Language surface

### Structural function types

Function types use the canonical source form:

```rif
fn(int)->int
fn(string, int)->bool
fn()->void
fn(int)->fn(int)->int
```

Parameter and return types are checked exactly. Function values do not use implicit variance or implicit conversions. Named functions are first-class values and may initialize a compatible function-typed variable or parameter.

### Typed lambda expressions

Lambdas use an explicit parameter list, explicit return type, and block body:

```rif
let increment = fn(value: int) -> int {
    return value + 1;
};

fn apply(operation: fn(int)->int, value: int) -> int {
    return operation(value);
}

print(apply(increment, 41));
```

Expression-bodied lambdas and implicit lambda parameter/return inference are intentionally outside this phase.

## Capture and lifetime semantics

- A lambda captures referenced local bindings when the lambda expression executes.
- Captured bindings use value-snapshot semantics. Reassigning the original primitive variable after closure creation does not change the closure's captured value.
- Reference-backed values such as arrays and structs retain their existing reference semantics. Capturing them preserves the reference; mutations to the referenced object remain visible.
- A captured binding cannot be reassigned from inside the closure. This avoids silently introducing shared mutable cells or ambiguous write-back semantics.
- A local owned by an enclosing lambda can still be reassigned by that enclosing lambda even when an inner lambda captures a snapshot of it.
- Nested closures forward needed values through intermediate closure environments. A returned inner closure never relies on the continued existence of an outer VM frame.
- Global variables remain globals rather than closure captures.

These rules are deliberately distinct from shared-cell closures: this phase does not introduce reference cells or mutable lexical bindings.

## Compiler and IR

The semantic analyzer now resolves named functions as function values, constructs function signatures, validates indirect calls, checks lambda parameter and return types, and records capture layouts and capture-source bindings.

AST-to-IR lowering emits each lambda as a separate function body. Capture values are supplied in deterministic source order. Function metadata keeps source-visible parameter types separate from hidden capture types; total entry arity includes both.

Two explicit IR operations represent the runtime boundary:

- `MAKE_CLOSURE` consumes the target's capture values and produces a callable value.
- `CALL_INDIRECT` consumes the callable value and its explicit arguments, then produces a result for non-void signatures.

The IR verifier checks closure targets, capture counts/types, function signatures, indirect-call argument counts, and result types. Closure creation and indirect calls are classified as observable and potentially trapping, so optimization cannot remove or incorrectly reuse them.

The bytecode-to-IR lifting path and IR-to-bytecode lowering path preserve capture metadata and dynamic stack effects.

## Bytecode v8

Version 8 adds:

- `capture_types` to function metadata.
- `MAKE_CLOSURE` with a function-name operand.
- `CALL_INDIRECT` with a canonical function-signature operand.
- Function type names in function signatures and debugger-local metadata.

For v8 function chunks, the first local slots contain explicit parameters, followed by hidden captures. Chunk arity equals the explicit parameter count plus capture count. Direct `CALL` cannot invoke a body that requires hidden captures; such a body is reached through its closure object and `CALL_INDIRECT`.

The serializer and verifier accept bytecode versions 1–8. Versions 1–7 keep their original function-record schema and remain readable/executable. Closure metadata and both closure opcodes are rejected in older formats.

## Runtime and native backend

### Python VM

The VM uses an immutable closure value containing the target function name, canonical signature, and ordered captures. Indirect calls validate the signature, argument types, capture layout, and target before creating the call frame. Captures are placed after explicit parameters in hidden local slots.

The managed heap tracks closure values and follows their captured references. This keeps captured arrays and structs reachable for the lifetime of a reachable closure.

### Native C11

The native backend represents a closure as a managed runtime object containing a typed C adapter and its capture environment. Generated adapters unbox explicit arguments and hidden captures using their statically verified types, call the compiled target, and box its result. The native collector traverses closure environments, including nested references.

The native backend supports the same capture and indirect-call cases as the VM rather than silently falling back to interpretation.

## Regression coverage

Phase 32 adds coverage for:

- Named function values passed as arguments and invoked indirectly.
- Primitive capture snapshots and shared array references.
- Nested closure capture forwarding.
- Capturing and invoking another function value from an inner closure.
- Captured-binding reassignment diagnostics and valid reassignment in an enclosing lambda.
- Generic function signatures containing type variables inside callable types.
- Distinct lambda targets generated for separate generic specializations.
- Bytecode v8 serialization, v7 feature gating, bytecode-to-IR-to-bytecode round-trip, and optimized execution.
- Native execution parity with the VM, including generic and nested closures and a low GC threshold.

## Explicit boundaries

- Lambda parameters and return types must be explicit.
- Lambda bodies are blocks; expression-bodied lambdas are not included.
- Captured bindings are immutable snapshots. Shared mutable capture cells are not introduced.
- Directly invoking a function-return expression without first binding the returned callable to a variable is not supported by the current call-expression grammar.
- Closure values are ordinary language values in the compiler/VM/native runtime, not a general-purpose C ABI/FFI closure interface.

## Validation

Pull request [#33](https://github.com/abdelrahmanelharouny/Rifa-i/pull/33) CI passed on commit `b63d43e35582d548e0c25f50184a2c3f3f553110`.

- Linux, Python 3.11: **514 passed** in 14.17 seconds.
- Windows native runtime and Win32 file-capability suite: **29 passed** in 17.86 seconds.
- Native C11 closure parity: all four parameterized cases passed in the Linux suite, including nested closures, shared array captures, and separate generic specializations.
- Phase 32 CLI smoke: passed; output was `42`, `10`, `42`, and inspection reported bytecode format v8.
- The complete workflow's developer-tooling, package/workspace build, debugger, optimizer, historical phase examples, native runtime, and benchmark smoke steps passed.

Workflow run: [46664746913](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46664746913).

Post-merge main-branch CI is the final release gate and is recorded after the merge.
