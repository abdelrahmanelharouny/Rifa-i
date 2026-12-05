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
6. Replays the first failing input or sequence, recursively shrinks composite
   values, and saves minimized Rifa'i reproducers plus structured JSON evidence.

Stateful properties are executed as independent sequences. All operations in
one sequence share the same program globals and heap within a fresh VM or
Native process; the next sequence starts from a clean process.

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

A suite remains TOML version 1 and is backward-compatible with the original
scalar property format. It has one `[twinspec]` table and one or more
`[[properties]]` entries. Every property has exactly one of `program`
(inline Rifa'i source) or `source_file` (a path relative to the suite), a
boolean `expression`, a case count, and one or more generators.

The default `mode = "property"` retains the original independent-input
behavior. Set `mode = "stateful"` to generate operation sequences and compare
each step against a numeric reference state model.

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
| `array` | `element_kind`, `min_items`, `max_items`, element bounds | Rifa'i array literals containing generated primitive elements |
| `struct` | `type`, `fields` | Positional struct constructors such as `Point(2, 5)` |
| `enum` | `type`, `variants` | Unit or payload enum constructors, including generic types such as `Option<int>.Some(4)` |

Defaults are -100..100 for integers and floats, and 0..16 characters from
lowercase ASCII letters and digits for strings. String alphabets cannot
contain NUL or control characters. The maximum generated string length is
256 characters.

Composite generator example:

```toml
[[properties.generator]]
name = "values"
kind = "array"
element_kind = "int"
min_items = 0
max_items = 12
min = -50
max = 50

[[properties.generator]]
name = "point"
kind = "struct"
type = "Point"
fields = [
  { name = "x", kind = "int", min = -10, max = 10 },
  { name = "y", kind = "int", min = -10, max = 10 },
]

[[properties.generator]]
name = "choice"
kind = "enum"
type = "Option<int>"
variants = [
  { name = "Some", fields = [{ kind = "int", min = -20, max = 20 }] },
  { name = "None" },
]
```

The Rifa'i source supplied by the suite must declare the corresponding nominal
types. Struct fields and enum payloads are generated positionally and support
primitive int, float, bool, and string domains. Generic type application is
written using the exact Rifa'i type spelling in the `type` field.

Array length bounds are `min_items` and `max_items`. For string arrays,
`element_min_length` and `element_max_length` bound each generated string;
`alphabet` controls its characters. Struct and enum payload fields use the
same primitive scalar generator options as standalone generators.

## Stateful properties

A stateful property models a sequence of commands that mutate shared program
state. Each generated sequence runs in one fresh execution; every assertion
step in that sequence sees the mutations from the previous steps.

```toml
[[properties]]
name = "counter follows its model"
mode = "stateful"
source_file = "counter.rif"
state_initial = 0
state_transition = "state + delta"
min_steps = 2
max_steps = 20
expression = "advance({delta}) == {model}"
cases = 100

[[properties.generator]]
name = "delta"
kind = "int"
min = 0
max = 10
```

The model starts at `state_initial`. For each generated command, TwinSpec
evaluates `state_transition` using the previous `state` and numeric generator
values. The resulting post-transition state is exposed to the Rifa'i boolean
expression as `{model}`. Stateful expressions must assert against `{model}`;
generator names `state` and `model` are reserved in this mode.

The transition expression is interpreted by a restricted numeric AST, not
Python `eval`. It supports numeric constants, `state`, numeric generator
names, unary signs, and `+`, `-`, `*`, `/`, `//`, and `%`. Function
calls, attribute access, indexing, and arbitrary Python expressions are
rejected. Generated model values must remain finite and are bounded against
excessive integer growth.

Each stateful property defines `min_steps` and `max_steps` (1..256) and a
sequence count through `cases`. Stateful runs are capped at 1,000 independent
sequences per property. The same seed, property name, and configuration produce
the same sequences and model states. A stateful program can use globals and
mutable structs to model counters, accumulators, and similar stateful objects.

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
default). Integers and floats move toward simpler in-domain values; booleans
shrink toward false; strings shrink toward shorter strings; arrays remove
contiguous chunks and shrink their elements; struct fields shrink recursively;
and enum values can move to simpler variants and payloads. Candidates outside
the declared generator domain are discarded. A candidate is retained only when
it still fails on the selected targets.

For stateful failures, TwinSpec first attempts to remove chunks of operations,
then shrinks the remaining arguments. The numeric reference model is recomputed
after every candidate edit so that later `{model}` assertions remain aligned
with the changed prefix. Minimized stateful artifacts include both the initial
and minimized sequences, the failed step indices, and an executable Rifa'i
reproducer.

A minimized .rif file is directly runnable when the property uses inline
source or has no relative module dependencies. When `source_file` imports
other local modules, keep the reproducer within the same project/module layout
or replay it using the original project sources; the JSON report records the
source suite and inputs needed to reconstruct the test.

## Execution model and limitations

- A stateless property is compiled once per batch. Its generated assertions
  execute sequentially in one fresh VM execution and one fresh native process.
- A stateful property runs each generated sequence in a separate fresh process;
  its steps share mutable globals and heap state within that sequence.
- The numeric model validates scalar state transitions. It is not a general
  interpreter for arbitrary user-defined model code.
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
