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

## Contracts, invariants, and model-based verification

Phase 50 adds named contracts to each property through nested TOML tables. The
suite stays at TOML version 1; suites that do not declare contracts keep the
Phase 43–49 behavior.

Three contract kinds are available:

- **precondition** — stateful command guard, evaluated against the state
  immediately before the command. A false guard skips the command and its
  property/postcondition assertions; the reference model remains unchanged.
- **postcondition** — checked after the command and the primary property
  expression. Use {model} for the expected post-transition model value.
- **invariant** — checked after every stateful step, including skipped
  commands. Use it for properties that must remain true throughout the trace.
  For stateless properties, postconditions and invariants are checked after
  the generated property expression.

A TOML contracts entry looks like this:

```toml
[[properties.contracts]]
name = "sufficient_balance"
kind = "precondition"
expression = "{amount} <= {state}"

[[properties.contracts]]
name = "balance_matches_model"
kind = "postcondition"
expression = "account.balance == {model}"

[[properties.contracts]]
name = "balance_nonnegative"
kind = "invariant"
expression = "account.balance >= 0"
```

For a stateful property, {state} is the pre-operation reference state and
{model} is the post-operation reference state after applying
state_transition. The generated sequence is evaluated in order. If every
precondition is false for a sequence, that sequence is reported as a vacuous
failure rather than silently passing without exercising the program.

Precondition expressions run through a small, restricted evaluator, not
Python eval. They support numeric/boolean constants, {placeholder} values,
arithmetic (+, -, *, /, //, %), comparisons (==, !=, <, <=, >, >=), and boolean
combinations (&&, ||, !). Placeholders must name declared scalar numeric/boolean
generators, or {state} in stateful mode. Function calls, attribute access,
indexing, strings, arrays, and arbitrary Python expressions are rejected. The
same rendered guard is checked in the compiled Rifa'i program so the reference
model and program-side guard cannot silently disagree.

Postconditions and invariants are compiled as ordinary Rifa'i boolean
expressions. Their placeholders can use generated values and, for stateful
properties, {state} and {model}. They can therefore inspect program state
through the source program and compare it with the independent reference
model.

The JSON report lists every configured contract, its kind, check count, and
skipped postcondition count. Failed cases include contract_failures with the
contract's stable name (for example, postcondition:balance_matches_model)
and per-backend marker evidence. Suite summaries include contract_checks,
contract_failures, and skipped_steps. Contract failures are included in
normal shrinking and stateful sequence minimization, so the saved reproducer
retains the named failure.

The runner accepts at most 32 contracts per property. Contract names are
unique identifiers, and each expression is limited to 1,024 characters; the
restricted precondition evaluator has a 512-character bound. TwinSpec remains
testing evidence rather than a formal proof system. A passing result means the
declared generated traces and contracts passed for the selected targets and
seed; it is not proof over all possible executions.

A complete worked example is available in
examples/twinspec/model-contracts.twinspec.toml and
examples/twinspec/model-contracts.rif.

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

A minimized `.rif` file remains available as a lightweight reproducer. Each
failure also attempts to create a `*-replay.zip` bundle containing the suite,
the minimized source, and the project's relative `.rif`/`.toml` source and
manifest files. Extract the archive without changing its `project/` layout,
then run the command recorded in `REPLAY.txt`. Bundles are bounded to a
32 MiB source snapshot and at most 4096 project source/configuration files;
external binaries, Python environments, and registry packages are not
vendored.

## Execution model and limitations

- A stateless property is compiled once per batch. Its generated assertions
  execute sequentially in one fresh VM execution and one fresh native process.
- A stateful property runs each generated sequence in a separate fresh process;
  its steps share mutable globals and heap state within that sequence.
- The reference model supports the original scalar `state_initial` /
  `state_transition` form and bounded structured models with 1–32 numeric
  fields. A structured initial state is a TOML inline table; its transition
  table defines one safe arithmetic expression per field, using pre-state
  names such as `state_balance` and numeric generated inputs. The expressions
  are parsed and evaluated through a restricted AST; `eval`, calls, attribute
  access, indexing, and arbitrary host execution are not supported.
- Generator trees can nest arrays, structs, and enum payloads. Definitions
  are bounded to depth 8 and 256 generator nodes per property. Existing
  `element_kind` array syntax remains valid.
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


## Phase 53: nested composite generators and structured reference models

Array generators can use an inline `element` generator instead of the legacy
primitive `element_kind`:

```toml
[[properties.generator]]
name = "nodes"
kind = "array"
min_items = 1
max_items = 4
element = { kind = "struct", type = "Node", fields = [
  { name = "labels", kind = "array", min_items = 0, max_items = 3,
    element = { kind = "string", min_length = 1, max_length = 8 } },
  { name = "point", kind = "struct", type = "Point", fields = [
    { name = "x", kind = "int", min = -20, max = 20 }
  ] }
] }
```

Struct fields and enum payloads use the same recursive generator definitions.
Generation, rendering, and shrinking preserve nested arrays and nominal
constructors. The parser enforces depth and node budgets before generating any
values.

For multiple related model fields, define matching tables:

```toml
state_initial = { balance = 100, revision = 0 }
state_transition = { balance = "state_balance - amount", revision = "state_revision + 1" }
```

A property can reference `{state_balance}` and `{model_balance}` in safe
contracts and use the resulting model values in its boolean assertion. All
fields transition atomically from the same pre-state snapshot; one transition
cannot accidentally read another field's just-updated value.

Failure ZIPs preserve the relative locations of project `.rif` and `.toml`
files where a project root can be identified. Shrinking remains deterministic
and budget-limited: the result is a practical minimized reproducer, not a
mathematical guarantee of a globally smallest counterexample. The generated
bundle is a replay aid, not a replacement for external toolchains or packages.
