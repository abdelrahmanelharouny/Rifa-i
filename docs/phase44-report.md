# Phase 44 — Runtime Security & Reliability

## Objective

Reduce denial-of-service and host-process crash exposure when Rifa'i tooling
receives deeply nested source, malformed bytecode metadata, nested host values,
or malformed language-server protocol messages. Keep the Phase 42 language
feature freeze intact.

## Delivered

- Added a shared recursive-descent nesting budget of **48** across declaration,
  block, expression, unary-expression, and type-annotation parsing. Excessive
  nesting now raises an ordinary, source-aware parser diagnostic and enters the
  existing recovery path instead of exhausting Python recursion.
- Added a **512-character** cap for recursive bytecode type metadata in the
  verifier. This bounds nested array and function-signature validation for
  `.rbc` inputs, including files that are structurally valid JSON.
- Added a **128-level** recursion budget when validating nested runtime values
  supplied by an embedding host. Over-deep values fail validation rather than
  leaking a host `RecursionError`.
- Hardened the LSP JSON boundary to convert JSON decoder recursion overflow
  into a JSON-RPC parse error response. DAP already had a corresponding
  protocol-level `RecursionError` boundary and remains unchanged.
- Added deterministic adversarial regression tests for deeply nested
  parentheses, unary operators, generic types, blocks, bytecode type metadata,
  runtime arrays, and LSP JSON payloads.
- Added deterministic source-input fuzzing (**160 generated sources**) and
  bytecode mutation testing (**192 bit-mutated bytecode samples**, with
  truncation cases) without adding a third-party fuzzing dependency.
- Included the new security suite in the Windows native-runtime CI job and
  the regular test suite.

## Compatibility and scope

- Python package version: **0.45.0**.
- Bytecode format remains **v8**; existing v1–v8 serializer/verifier/VM
  compatibility remains unchanged.
- No syntax, type-system feature, evaluation semantic, standard-library API,
  bytecode opcode, Native C11 ABI, package protocol, or mandatory dependency
  was added or changed.
- The new parser and verifier limits apply to pathological nesting and
  oversized metadata; ordinary programs retain the same compilation and
  execution behavior.
- Security tests are deterministic bounded fuzz/mutation regressions, not a
  substitute for a long-running coverage-guided fuzzing program or a formal
  security certification.

## Validation

The new tests are committed to CI and will be validated on the repository's
supported CPython matrix and Windows native-runtime job. The final CI run and
merge commit are recorded here after the checks complete.

## Completion criteria

- [x] Recursive parser entry points use one bounded nesting budget.
- [x] Bytecode verifier rejects pathological recursive type metadata safely.
- [x] Host-provided deeply nested runtime values fail closed.
- [x] LSP JSON decoder recursion overflow produces a protocol error response.
- [x] Deterministic adversarial source and bytecode mutation tests added.
- [x] Windows CI includes the new security regression suite.
- [x] Language feature freeze, bytecode v8, and Native ABI preserved.
- [ ] Final required CI jobs pass and are recorded.
