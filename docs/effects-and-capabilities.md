# Effects and Capability Security

Phase 54 introduces two related but independent concepts:

- An **effect row** describes behavior a function may perform.
- A **capability policy** describes which behavior the host permits for one execution and which filesystem roots are accessible.

A source annotation never grants permission by itself. The host remains in control.

## Function effect rows

Effect annotations are optional and follow a function's return type:

```rif
fn calculate(left: int, right: int) -> int !{} {
    return left + right;
}

fn load_config(path: string) -> string !{FileRead} {
    return read_text(path);
}

fn save_config(path: string, content: string) -> bool !{FileWrite} {
    return write_text(path, content);
}
```

The compiler infers effects for unannotated functions. An explicit row is a closed upper bound: every inferred effect must appear in the row. An empty row (`!{}`) is an explicit purity contract. Unknown or duplicate effect names are rejected.

The core effects in this release are:

| Effect | Operations |
|---|---|
| `ConsoleWrite` | Observable output through `print` |
| `FileRead` | Reading file content and file metadata |
| `FileWrite` | Creating or replacing file content |
| `State` | Mutating globals, arrays, and struct fields |

Effects propagate through direct calls, recursive call groups, and indirect closure calls. Callback types may declare a bound of their own:

```rif
fn transform(
    reader: fn(string) -> string !{FileRead},
    path: string
) -> string !{FileRead} {
    return reader(path);
}
```

A callback whose inferred effects exceed its declared bound is rejected during semantic analysis, including when passed to a generic higher-order function.

## Host capability policies

The default Python host policy grants `ConsoleWrite` and `State`, but grants neither file access capability. File reading and writing are separate grants, each requiring an existing directory root.

```python
from pathlib import Path

from rifai import CapabilityPolicy, Compiler, VirtualMachine

source = 'print(read_text("config.txt"));'
compiled = Compiler().compile(source, source_name="app.rif")

if not compiled.is_success or compiled.module is None:
    raise RuntimeError(compiled.diagnostics)

policy = CapabilityPolicy(
    grants=frozenset({"ConsoleWrite", "State", "FileRead"}),
    file_read_root=Path("./config").resolve(),
)

result = VirtualMachine(capabilities=policy).execute(compiled.module)
for line in result.output:
    print(line)
```

For write-only access, grant `FileWrite` and provide `file_write_root`; do not add `FileRead` unless the program needs it:

```python
policy = CapabilityPolicy(
    grants=frozenset({"ConsoleWrite", "State", "FileWrite"}),
    file_write_root=Path("./output").resolve(),
)
```

The root must already exist. File paths provided by Rifa'i code must be relative and resolve within the corresponding canonical root. Parent traversal and paths escaping through symlinks are rejected. Existing per-file and runtime budgets still apply.

### CLI usage

File access is denied by default by `run`, `vm`, `native`, `debug`, and `profile`.

```bash
# No file grants: file I/O in the program is rejected.
rifai run app.rif

# Read files under ./config only.
rifai run app.rif --file-read-root ./config

# Write files under ./output only.
rifai run app.rif --file-write-root ./output

# Supply both grants with independent roots.
rifai native app.rif --file-read-root ./config --file-write-root ./output

# Execute an existing bytecode file with a read grant.
rifai vm app.rbc --file-read-root ./config
```

The legacy `--allow-file-io` option remains available as a compatibility convenience. It grants both `FileRead` and `FileWrite` within the source/bytecode file's directory. It cannot be combined with either explicit root option.

### Existing Python callers

The historical APIs remain supported:

```python
VirtualMachine(allow_file_io=True, file_root=project_root)
NativeCompiler(allow_file_io=True, file_root=project_root)
```

That legacy switch intentionally grants both file effects in one root. New integrations should prefer `CapabilityPolicy` and request only the required effects.

## Runtime enforcement and bytecode

The compiler emits bytecode v9 with inferred effects on functions and the entry point. The VM checks entry-point requirements before starting and checks each effectful operation again at the runtime boundary. The Native compiler checks entry-point requirements before generating C; generated C code also guards console output, state mutation, and file operations.

The per-operation checks matter because bytecode is input data: a manually modified module can omit or falsify its entry-effect header. Such metadata cannot authorize an operation. The runtime still checks the actual operation against the host policy.

Bytecode v1–v8 remain readable with their original schema. New compilation emits v9. No Native ABI v1, FFI ABI v1, or package registry protocol v1 changes are part of Phase 54.

## Standard-library callback contracts

The higher-order helpers in `@std/option`, `@std/result`, `@std/collections`, and `@std/core` declare `!{}` on callback parameters in this release. Their generic algorithms therefore accept pure callbacks and reject a callback whose inferred effects exceed that bound. This keeps a call such as `collections::map(values, transform)` from silently inheriting arbitrary file or state permissions. Effectful callbacks can be called directly, or used in a user-defined higher-order function with an explicit closed row such as `fn(T)->U!{ConsoleWrite}`.

This is intentionally conservative: the current type system does not infer an effect-row variable for a generic callback parameter or instantiate one per call site. In particular, the standard-library `for_each` callback is pure-only in this release; an effect-polymorphic variant is a future extension rather than an implicit privilege grant.

## Scope limits

Effect rows are closed in this release. Open row variables, effect polymorphism, user-defined effects, effect handlers, asynchronous effects, and resumable continuations are not implemented. An unannotated or unresolved indirect callback is treated conservatively by effect analysis; known closures returned from local factory functions are tracked through their return sites and aliases.


## Implementation and acceptance

See [the Phase 54 implementation report](phase54-report.md) for the delivered compiler/IR/bytecode/runtime changes, compatibility contract, security boundaries, regression coverage, and exact CI acceptance evidence.
