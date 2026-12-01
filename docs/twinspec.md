# Rifa'i TwinSpec

TwinSpec is Rifa'i's deterministic property-testing and differential-execution
tool. It is implemented entirely as a development tool: it does not add source
syntax, a bytecode opcode, VM behavior, a Native ABI surface, or a package
manifest change.

## What it verifies

For each property, TwinSpec:

1. Loads a Rifa'i program and a boolean expression containing named input
   placeholders.
2. Generates typed values from the configured domains using a reproducible
   seed.
3. Appends one tagged boolean assertion branch for every generated input and
   compiles that combined source exactly once into verified typed IR and
   bytecode. The tags distinguish property results from any ordinary output
   printed by the user's program.
4. Executes the same generated source on the selected targets: the Python
   reference VM, Native C11, or both.
5. Treats a false property result, a runtime/compile failure, missing property
   markers, or any VM/native captured-output difference as a failure.
6. Replays the first failing input in isolation, greedily shrinks its generated
   values while preserving the failure, and saves the minimized source and a
   JSON report.

This is differential testing at the observable program-result boundary. It
does not claim that both runtimes have identical resource counters,
implementation details, floating-point library behavior, debugger hooks, or
host integration.

## Install and run

The command is included in the Rifa'i Python package:

```powershell
rifai twinspec examples/twinspec/arithmetic.twinspec.toml --targets vm,native --seed 42
```

The standalone console entrypoint is also available:

```powershell
rifai-twinspec examples/twinspec/arithmetic.twinspec.toml --targets vm,native --seed 42
```

The native target requires Clang, GCC, or a compatible C11 compiler. To run
without a native compiler, select `--targets vm`. Use `--cases 500` to
override every property's configured count, `--no-minimize` to disable
shrinking, and `--json-output report.json` to save the full suite report.

## Suite format

A suite is TOML version 1. It has one `[twinspec]` table and one or more
`[[properties]]` entries. Every property has exactly one of `program`
(inline Rifa'i source) or `source_file` (a path relative to the suite), a
boolean `expression`, a case count, and one or more generators.

```toml
[twinspec]
version = 1
name = "integer arithmetic"

[[properties]]
name = "addition is commutative"
source_file = "arithmetic.rif"
expression = "add({left}, {right}) == add({right}, {left})"
cases = 250

[[properties.generator]]
name = "left"
kind = "int"
min = -10000
max = 10000

[[properties.generator]]
name = "right"
kind = "int"
min = -10000
max = 10000
```

Generator placeholders use the form `{name}` in the property expression.
Every declared generator must be used, and every placeholder must have a
matching generator. Generator names must be Rifa'i identifiers.

### Generator kinds

| Kind | Options | Generated values |
|---|---|---|
| `int` | `min`, `max` | Inclusive arbitrary-precision integer range |
| `float` | `min`, `max` | Finite floating-point range rendered with round-trip decimal precision |
| `bool` | none | `true` or `false` |
| `string` | `min_length`, `max_length`, `alphabet` | Bounded strings from the supplied alphabet |

Defaults are -100..100 for integers and floats, and 0..16 characters from
lowercase ASCII letters and digits for strings. String alphabets cannot
contain NUL or control characters. The maximum generated string length is
256 characters.

## Reproducibility

The default seed is 42. A property's pseudo-random stream is derived from the
master seed and the property's SHA-256 name digest, so renaming/reordering a
different property does not consume its random stream. The same suite,
property name, seed, and case count produce the same generated inputs across
supported Python versions.

The seed, generator definitions, and values are included in failure reports.
Use the original seed to replay a complete property run.

## Failure artifacts and shrinking

When a property fails, TwinSpec creates a failure JSON record and a Rifa'i
reproducer in `twinspec-failures/` by default. The JSON record includes the
suite/property names, seed, first failing case, failing case indices, initial
input values, minimized values, backend outputs/errors, and reproducer filename.

Shrinking is deterministic and bounded by `--minimize-budget` (64 attempts by
default). Integers and floats move toward zero and simpler rounded values;
booleans shrink toward false; strings shrink toward empty strings and shorter
substrings. Float inputs are rendered with round-trip decimal precision so
small configured ranges are not rounded out of their domains. A candidate is retained only when it still fails on the selected
targets. For VM/native mismatches, the isolated candidate is replayed against
both targets.

A minimized .rif file is directly runnable when the property uses inline
source or has no relative module dependencies. When `source_file` imports
other local modules, keep the reproducer within the same project/module layout
or replay it using the original project sources; the JSON report records the
source suite and inputs needed to reconstruct the test.

## Execution model and limitations

- One property is compiled once per batch. Its generated assertions execute
  sequentially in one fresh VM execution and one fresh native process.
- Property expressions should be pure and independent. Do not use mutable
  globals, file I/O, or state carried from an earlier generated input.
- File I/O is disabled for both targets by TwinSpec.
- The VM uses its existing logical bytecode-step limit; the Native target uses
  its existing IR-operation budget. Their counters are not interchangeable.
- Compilation errors are suite/property failures. Native compiler absence or
  unsupported native operations are reported as native-target failures; use
  `--targets vm` when native execution is not available.
- Shrinking replays individual cases and may invoke the native compiler many
  times. Reduce `--minimize-budget` or use `--no-minimize` for quicker
  diagnosis.
- TwinSpec reserves two long output marker strings for generated assertions.
  User code should not deliberately print those exact strings.
- TwinSpec checks boolean property results and cross-target output parity. It
  is not a formal proof system and does not exhaustively cover the input space.

## Exit codes

- `0`: every property passed on every selected target.
- `1`: one or more properties failed.
- `2`: suite configuration or invocation is invalid.

TwinSpec is an independent verification layer over the Phase 42 frozen
language contract. Adding or changing language syntax, bytecode, or runtime
semantics is outside its scope.
