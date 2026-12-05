# Phase 54 RFC — Effect System & Capability Security

**Status:** Implemented and CI-validated; see [the Phase 54 implementation report](phase54-report.md)  
**Target release:** 0.55.0  
**Baseline:** Phase 53 / bytecode v8 / main `9736900feaaa899e6520e14902be7dc432f84f95`; post-Phase-54 acceptance baseline: closed effect rows and Bytecode v9 emission with v1–v9 read compatibility

## 1. Goals

Rifa'i will expose function effects as part of its source-level signatures, infer effects through direct and indirect calls, check declared effect contracts, and require a host capability policy at execution boundaries. An effect describes *what an operation may do*. A capability grant describes *which operations and resource scopes the host authorizes*. Neither substitutes for the other.

## 2. Chosen syntax

A function can omit an effect row and have it inferred, or declare a closed upper-bound row after its return type:

```rif
fn calculate(a: int, b: int) -> int !{} {
    return a + b;
}

fn load_config(path: string) -> string !{FileRead} {
    return read_text(path);
}
```

The same row can be attached to a function type used by a callback:

```rif
fn transform(reader: fn(string) -> string !{FileRead}, path: string) -> string !{FileRead} {
    return reader(path);
}
```

An explicit row is a contract: every inferred effect must be included in it. An empty row is a purity assertion. Generic functions use the same closed-row contract after their result type; this constrains every specialization and any function-typed callback parameter. Effect rows are sorted and duplicate-free in compiler metadata.

## 3. Core effects in this release

| Effect | Meaning |
|---|---|
| `ConsoleWrite` | Observable output through `print` |
| `FileRead` | Reading file contents or file metadata |
| `FileWrite` | Creating/replacing file contents |
| `State` | Mutating shared/global/heap state (including array and field mutation) |

Pure arithmetic, local variable binding, and immutable value construction are effect-free. Unknown effect names are compile-time errors.

## 4. Inference and propagation

The compiler computes direct effects from syntax and intrinsic calls, builds a call graph, and propagates rows to a fixed point (including recursive call groups). The top-level entry-point row includes only reachable calls from top-level statements. A function's explicit effect row is checked against its inferred row. Function types retain effect rows so indirect closure calls can carry an explicit contract. An indirect callable with no known row is conservatively treated as requiring the full core effect set; annotating the callback type narrows it.

## 5. Generic effect constraints

A generic function's explicit row is a closed upper bound that applies to all generic instantiations. Function-typed generic parameters may carry their own row, allowing code such as `fn apply<T>(f: fn(T) -> int !{FileRead}, x: T) -> int !{FileRead}` to express which effects a callback may perform. This release does not add open effect-row variables or effect polymorphism across row unions.

## 6. Capability policy

The host grants a `CapabilityPolicy` independently of source signatures. The default host policy grants `ConsoleWrite` and `State`, but no file access. `FileRead` and `FileWrite` require separate grants and separate existing directory roots. Paths must be relative, resolve inside the corresponding canonical root, and remain within existing byte/step/runtime limits. The legacy `allow_file_io=True, file_root=...` API remains a compatibility convenience that grants both read and write inside that one root.

The VM validates module entry effects before executing and checks each effectful instruction/builtin at the runtime boundary. The Native compiler rejects a module whose entry effects exceed its supplied grants, and the generated C runtime independently guards console output and file read/write. Both backends use the same capability model and path-scope policy.

## 7. Contracts and diagnostics

An explicit function row is an effect contract. A function that exceeds it fails semantic analysis with the function name, declared row, and inferred effects. `!{}` is the explicit purity contract. Missing capabilities fail before execution when visible in module metadata, and are checked again at the exact runtime effect boundary so malformed or hand-crafted bytecode cannot bypass the policy.

## 8. Compatibility

- Source syntax is extended only by the optional `!{...}` row and callback function-type rows.
- Existing source without annotations continues to compile using inference.
- Bytecode v9 adds effect metadata. Bytecode v1–v8 remain readable and retain their original schema.
- Existing `VirtualMachine(allow_file_io=True, file_root=...)` and `NativeCompiler(allow_file_io=True, file_root=...)` calls remain supported.
- Native file access remains disabled by default.
- No runtime third-party dependency is introduced.

## 9. Explicit non-goals

Koka's effect handlers, open effect-row polymorphism, user-defined algebraic effects, async/await, network/process operations, and resumable effect continuations are not part of Phase 54. The design adopts effect inference, explicit effect signatures, effect constraints, and capability separation without claiming to implement Koka's handler semantics.
