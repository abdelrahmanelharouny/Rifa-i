# Rifa'i Bytecode Specification

## 1. Container Format

The bytecode file begins with the ASCII magic header `RIFAI-RBC` followed by a newline, then a UTF-8 JSON payload.

### Version 1

Version 1 contains exactly:
- `magic`: `RIFAI`
- `format_version`: integer 1
- `source_name`: string or null
- `constants`: typed constant array
- `main`: main code chunk

### Version 2

Version 2 contains all version 1 fields plus:
- `functions`: array of function records.

A function record contains:
- `name`: unique non-empty function name
- `parameter_types`: ordered array of supported value types
- `return_type`: one of supported value types or void
- `chunk`: executable code chunk

### Version 3

Version 3 contains all version 2 fields plus:
- `debug_info`: an object or null.

The `debug_info` object contains:
- `source_text`: original UTF-8 source text or null.
- `local_symbols`: an array of per-chunk records. Each record has `chunk` (the main/function chunk name) and `locals`. Each local entry stores `slot` (zero-based local slot), `name` (source identifier), and `type` (static language type).

Debug metadata is optional for hand-authored bytecode, but compiler-produced source programs embed it by default. Embedded source text is limited to 8 Mi characters and the complete bytecode file is limited to 16 MiB. The verifier rejects unknown chunks, duplicate chunk entries, duplicate slots, invalid names/types, and slots outside their owning chunk. Metadata is informational and does not affect VM execution semantics.

Compiler-produced source modules use bytecode version 11. The serializer writes the explicit format version carried by a BytecodeModule and reads versions 1–11 without silently upgrading legacy modules. Version 4 adds primitive typed-array instructions; version 5 adds nominal structs, unit enums, and intrinsic standard-library CALL targets; version 6 adds typed enum payload construction and pattern matching; version 7 adds recursive/nominal typed-array construction; version 8 adds first-class function values and lexical closures; version 9 adds function effect rows and entry-point capability requirements; version 10 adds structured task metadata and task-scope instructions; version 11 adds actor descriptors and actor message opcodes. The reader and verifier accept versions 1 through 11. Constants are tagged as int, float, bool, or string; non-finite floats are forbidden. JSON keys must be unique.

## 2. Code Chunks and Frames

A code chunk contains:
- `name`: non-empty name (`<main>` for the main program)
- `arity`: non-negative integer
- `local_count`: number of local slots
- `instructions`: ordered instruction array

For a function chunk in versions 2–7, arity equals the explicit parameter signature length. In versions 8–11, arity equals the explicit parameter count plus the hidden capture count. Explicit parameters occupy the first slots; hidden captures follow them in capture_types order. Other locals use the remaining zero-based slots.

Version 1 modules contain only the main chunk. Version 2–9 modules contain one main chunk and zero or more function chunks.

## 3. Instruction Encoding

Each instruction contains:
- `opcode`: exact opcode name
- `operand`: integer, string, or null according to the opcode contract
- `location`: optional source location (line, column, start_offset, end_offset)

Jump targets are absolute, zero-based instruction indices within the current chunk.

| Opcode | Operand | Stack effect | Behavior |
|---|---|---:|---|
| CONSTANT | constant index | +1 | Push a constant-pool value |
| POP | none | -1 | Discard the top value |
| DUP | none | +1 | Duplicate the top value |
| LOAD_LOCAL | local slot | +1 | Push an initialized local |
| STORE_LOCAL | local slot | -1 | Store and pop into a local |
| LOAD_GLOBAL | symbol name | +1 | Push an existing global |
| STORE_GLOBAL | symbol name | -1 | Store and pop into a global |
| NEGATE | none | 0 | Numeric unary negation |
| NOT | none | 0 | Boolean negation |
| ADD | none | -1 | Numeric addition or string concatenation |
| SUBTRACT | none | -1 | Numeric subtraction |
| MULTIPLY | none | -1 | Numeric multiplication |
| DIVIDE | none | -1 | Numeric division, result is float |
| MODULO | none | -1 | Integer remainder |
| EQUAL / NOT_EQUAL | none | -1 | Strict same-type equality/inequality |
| LESS / LESS_EQUAL | none | -1 | Numeric less-than comparisons |
| GREATER / GREATER_EQUAL | none | -1 | Numeric greater-than comparisons |
| AND / OR | none | -1 | Boolean conjunction/disjunction; source-level operators lower to short-circuit branches |
| PRINT | none | -1 | Consume and capture a printable value |
| JUMP | instruction index | 0 | Unconditional branch |
| JUMP_IF_FALSE | instruction index | -1 | Pop bool and branch when false |
| CALL | function name | -arity + returns-value | Invoke a function with arguments already on the stack; target must not require hidden captures |\n| MAKE_CLOSURE | function name | 1 - capture-count | Consume capture values in metadata order and push a callable closure object |\n| CALL_INDIRECT | function signature | -arity - 1 + returns-value | Consume a closure and its explicit arguments, then invoke the closure target |
| RETURN | none | function terminal | Return the top value from value functions; void functions return no value |
| ARRAY_NEW_INT / ARRAY_NEW_FLOAT / ARRAY_NEW_BOOL / ARRAY_NEW_STRING | element count | 1 - count | Pop count homogeneous primitive values and create a typed array |
| ARRAY_NEW_TYPED | `ElementType|Count` | 1 - count | Pop count homogeneous values of the declared recursive/nominal element type and create an array |\n| ARRAY_GET | none | -1 | Pop an integer index and array; push the indexed element |\n| ARRAY_SET | none | -3 | Pop value, index, and array; mutate one element |\n| LENGTH | none | 0 | Replace a string or array with its length |\n| ARRAY_PUSH | none | -2 | Pop value and array; append the typed value |\n| ARRAY_POP | none | 0 | Pop an array and push its final element |\n| HALT | none | 0 | End the main chunk |

+1 means a value is added to the stack; -1 means a value is removed; 0 means stack height is unchanged. CALL consumes exactly the target's explicit arity. MAKE_CLOSURE consumes the target's capture_types count and pushes one closure. CALL_INDIRECT consumes the closure plus the explicit function-type arity, and pushes one result for non-void signatures or none for void signatures. RETURN is valid only in function chunks; HALT is valid only in the main chunk.

### Version 5 Nominal-Type Instructions

Version 5 adds the following instructions:

| Opcode | Operand | Stack effect | Behavior |
|---|---|---:|---|
| STRUCT_NEW | schema string | +1 | Allocate a nominal struct with a checked field schema |
| FIELD_GET | field identifier | 0 | Pop a struct reference and push its initialized field |
| FIELD_SET | field identifier | -2 | Pop value and struct reference, validate the field type, and mutate the field |
| ENUM_NEW | enum schema string | +1 | Construct one declared immutable unit variant |

The STRUCT_NEW operand uses TypeName|field:type,field:type encoding. FIELD_GET and FIELD_SET carry only the field identifier. ENUM_NEW uses EnumName|VariantA,VariantB|SelectedVariant; the verifier checks that the active variant is present in the schema.

Version 5 function parameter/return signatures and debug-local metadata may use nominal type names in addition to primitive and primitive-array types. The new intrinsic CALL targets include math, numeric conversion, string, and file helpers. User-defined function names cannot collide with standard-library names.

STRUCT_NEW, FIELD_GET, FIELD_SET, ENUM_NEW, and the new intrinsic CALL targets are invalid in versions 1–4. Existing v1–v4 bytecode remains readable and executable.

## 4. Verification Invariants

The verifier validates the main chunk and every function chunk:
- Supported bytecode version and typed constants.
- Version-gated nominal instruction contracts and schema encodings.
- Unique function names and supported function signatures.
- Function arity and local-slot layout.
- Opcode/operand contracts and known call targets.
- Constant indices, local slots, and jump targets.
- Exactly one final HALT in the main chunk.
- No HALT in function chunks and no RETURN in the main chunk.
- Correct operand-stack depth at RETURN (zero for void, one for value returns).
- No reachable stack underflow or inconsistent stack depth at control-flow merge points.
- No reachable instruction path falling beyond the end of its chunk.
- An empty operand stack at main HALT.
- Valid source-map types and coordinates.
- For v3, valid debug-metadata structure and chunk/slot references.
- Structural caps on constant count, function count, instruction count, local slots, and constant-string size.

Runtime checks remain necessary for dynamic value types, uninitialized locals, undefined globals, zero division, finite floating-point results, and execution/stack/call-depth, integer-size, string-size, and captured-output limits.

## 5. Compiler Optimization

The compiler optionally runs a conservative optimization pass on the generated module (enabled by default). It folds pure constant unary/binary operations, removes unreferenced constants, deduplicates constants by exact type and value, and removes the neutral DUP/POP pair. The pass is applied independently to main and function chunks. It preserves the local-slot debug table because optimization does not renumber locals.

The optimizer compacts folded expressions and no-op pairs, remapping absolute jump targets to the new instruction indices. It refuses to fold any range entered by a jump at an interior instruction, and preserves DUP/POP pairs targeted by jumps. Operations that can fail at runtime, such as division or modulo by zero, are not folded. Expressions outside compile-time folding bounds remain in bytecode. Optimization can be disabled for debugging or benchmarking using the CLI `--no-optimize` flag.

## 6. Compatibility and Versioning

Version 1 modules remain readable and executable if they use the original main-chunk instruction set. Version 2 adds CALL, RETURN, and the function table. Version 3 adds optional embedded debug metadata without changing executable instructions. Existing v1/v2 modules remain supported; future incompatible instruction/container changes must increment the format version and define an explicit compatibility policy.


## 7. Version 4 Typed Collections

Version 4 introduces homogeneous one-dimensional arrays of primitive values. ARRAY_NEW_INT, ARRAY_NEW_FLOAT, ARRAY_NEW_BOOL, and ARRAY_NEW_STRING encode the element type in the opcode and the element count in the integer operand. They consume count values in source order and push one array object.

ARRAY_GET consumes array and index, then pushes the element. ARRAY_SET consumes array, index, and value, and performs an in-place mutation. LENGTH accepts a string or array and pushes an integer length. ARRAY_PUSH consumes array and value and appends the value. ARRAY_POP consumes an array and pushes its last element.

These original array values are mutable references with a fixed primitive element type. The VM validates runtime element type, zero-based index bounds, empty-pop behavior, and a configurable item-count cap. Array construction counts are verifier-bounded. Formats 1 through 3 cannot use these instructions; collection opcodes in older formats are rejected by the verifier.



### Version 8 First-Class Functions and Closures

Version 8 extends each function record with a `capture_types` array. The ordered `parameter_types` array continues to describe source-visible arguments only. The function chunk's `arity` and initial local slots include both explicit parameters and hidden captures. Versions 1–7 retain their original function-record shape without this field.

Function type names use the canonical form `fn(Type1,Type2)->ReturnType`, optionally followed by a closed effect row such as `!{FileRead}`; zero-argument and nested callable signatures are valid. `void` is permitted only as a function return type. Function types are structural and include their declared effect upper bound in v9 verification.

| Opcode | Operand | Stack effect | Behavior |
|---|---|---:|---|
| MAKE_CLOSURE | target function name | 1 - capture-count | Pop values matching the target's ordered capture_types, then push a closure containing the target and capture environment |
| CALL_INDIRECT | canonical function type | -arity - 1 + returns-value | Pop explicit arguments and the closure object, verify the exact signature, then invoke the target with its hidden environment |

A closure captures values at the point where MAKE_CLOSURE executes. Primitive values are snapshots; arrays and structs retain their existing reference semantics, so mutations through shared references remain visible. Hidden capture slots are runtime locals, not source-visible parameters. CALL cannot invoke a function that declares captures; such a function must be reached through a closure and CALL_INDIRECT.

The VM and native runtime trace closure environments as managed objects, including references held by nested closures. Malformed signatures, capture counts, target names, and stack effects are rejected before execution. Version 8 adds no changes to versions 1–7; the serializer continues to read and write older formats with their original schemas.

### Version 9 Effect Metadata

Version 9 extends each function record with `effects`, a sorted, duplicate-free array drawn from the closed core set (`ConsoleWrite`, `FileRead`, `FileWrite`, `State`). The module payload adds `required_effects`, the inferred effects reachable from the main entry point. These fields are required in version 9 and absent from versions 1–8. A v9 module may not carry unknown, duplicate, or unsorted effect names. Effect metadata describes possible behavior; it does not grant host permission.

Function type names may append a canonical row after the result type, for example `fn(string)->string!{FileRead}` or `fn()->void!{}`. The verifier accepts effect rows only in v9 metadata and enforces the same closed core effect set.

The VM checks `required_effects` against host grants before execution and enforces capabilities again at effectful instructions and built-ins. The Native backend checks the module row before lowering and emits runtime guards for protected operations. A v9 module with missing or altered entry metadata cannot bypass operation-level guards.

### Version 7 Recursive and Nominal Arrays

Version 7 adds `ARRAY_NEW_TYPED`, which generalizes array construction to any supported non-void concrete value type, including nominal structs/enums and other arrays.

| Opcode | Operand | Stack effect | Behavior |
|---|---|---:|---|
| ARRAY_NEW_TYPED | `ElementType|Count` | 1 - count | Pop count values matching the declared element type and push one homogeneous array |

The element type is a recursive type name. Examples include `Point`, `int[]`, `Box_int_specialization[]`, and `Option_int_specialization[][]`. Compiler-generated generic nominal instances use deterministic internal nominal identifiers, so the serialized operand remains unambiguous. The verifier validates the element type and caps the count at 1,000,000 before stack-height analysis. The VM checks every runtime element against the declared element type, recursively validating nested arrays and nominal instance identities.

The same recursive type naming is accepted in function parameter/return metadata, struct fields, enum payloads, and debugger locals in v7 modules. Versions 1–6 remain readable and executable. `ARRAY_NEW_TYPED` is rejected in versions 1–6; primitive array instructions remain valid in all versions that support collections (v4+).

### Version 6 Algebraic-Enum Instructions

Version 6 adds:

| Opcode | Operand | Stack effect | Behavior |
|---|---|---:|---|
| ENUM_NEW_PAYLOAD | Enum`|`Variant`|`type,type | 1 - payload count | Pop ordered payload values, validate each declared type, and push an immutable enum value |
| ENUM_IS | Enum`|`Variant | 0 | Replace an enum value with whether its active variant matches |
| ENUM_GET | Enum`|`Variant`|`index`|`type | 0 | Extract one payload position after validating enum type, active variant, index, and runtime payload type |

The constructor schema is bounded and names a nominal enum, a variant identifier, and an ordered payload type list. Pattern tests and payload access operands are also validated before stack analysis. Runtime extraction checks the active case again so untrusted bytecode cannot read from a different variant. These new opcodes are rejected in versions 1–5.


### Version 10 Structured Concurrency

Bytecode v10 adds structured task metadata and five VM instructions. Earlier
container/function schemas are not rewritten: versions 1–9 retain their
original decoding rules and remain readable by the v10 serializer/verifier.

The BytecodeFunction.is_task metadata field is a strict boolean present in
v10 function records. It marks a callable as a task target; the verifier
rejects ordinary CALL and MAKE_CLOSURE operations targeting such a
function. Task functions cannot carry closure captures or expose task handles
through parameter or return signatures. Debug-local metadata may represent an
owned handle as Task<T> (including Task<void>).

| Opcode | Operand | Stack effect | Behavior |
|---|---|---:|---|
| TASK_SCOPE_ENTER | none | 0 | Begin a lexical task scope owned by the current VM frame |
| TASK_SCOPE_EXIT | none | 0 | Join pending children in deterministic FIFO order and close the scope |
| TASK_SPAWN | task function name | 1 - arity | Pop target arguments and push an opaque Task<T> handle |
| TASK_AWAIT | task result type | -1 for void; otherwise 0 | Pop a matching handle, join it, and push its result when non-void |
| TASK_CANCEL | none | -1 | Pop a handle and cancel it if it has not started |

The verifier requires these operations to appear only in v10 modules. It
checks task targets, arities, operand kinds, result types, stack heights, and
consistent task-scope depth across control-flow merges. A main chunk cannot
halt with an unclosed scope. Function returns may unwind scopes owned by that
function; runtime unwinding joins or cancels the remaining children according
to the task failure/cancellation rules.

Effect inference treats TASK_SPAWN as a call-graph edge, so effects from a
spawned child contribute to the enclosing function and module entry-point
effect rows. The VM checks the inherited host capability policy at spawn and
at child execution. Task handles are opaque runtime-only values and are not
serialized as live execution state.

The Python VM implements deterministic FIFO run-to-completion scheduling at
await/scope-exit boundaries. This is cooperative scheduling, not parallel
execution. The Native C11 backend rejects task-bearing IR explicitly.

### Version 11 Actor Model and Message Isolation

Bytecode v11 adds an `actors` descriptor array. Each descriptor records an
actor name, its private state type, ordered state fields with their primitive
or primitive-array types and literal defaults, and ordered message methods.
Each method records its source-visible parameter types, response type, inferred
effect row, and the private function chunk used to execute the handler.

| Opcode | Operand | Stack effect | Behavior |
|---|---|---:|---|
| ACTOR_NEW | actor name | +1 | Create an isolated actor instance from its declared default state and push an opaque Actor<T> reference |
| ACTOR_SEND | `ActorName|method|argument-count` | `-(argument-count + 1)` | Consume the actor reference and message arguments, copy/validate the payload, and enqueue one-way work |
| ACTOR_ASK | `ActorName|method|argument-count` | `-argument-count` | Consume the actor reference and arguments, process scheduler turns until the request completes, and push the declared non-void reply |

The verifier requires v11 for actor descriptors and these opcodes. It checks
actor and state identifiers, unique state fields and methods, literal default
values, private handler-function identity and signatures, supported effect
metadata, message arity, and the distinction between one-way void messages
and non-void ask requests. It rejects actor descriptors and actor opcodes in
v1–v10 modules.

The VM owns a deterministic cooperative ActorSystem. Mailboxes are bounded
and FIFO, actors are selected round-robin one message per turn, and message,
state, replacement-state, and reply transfers are Sendable-checked and copied.
The host ActorSystem API separately bounds concurrent actors and lifetime actor
creation. Terminal actors leave the scheduler queue while their ActorRef status
records remain inspectable. Actor references are capabilities local to their
owning ActorSystem; they are not raw pointers to private state.

The Native C11 backend explicitly rejects actor-bearing IR. Bytecode v11 is
emitted by the current source compiler; the serializer, verifier, and VM
remain compatible with versions 1–11 and preserve each version's schema.
