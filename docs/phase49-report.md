# Phase 49 — Advanced Property-Based & Stateful Testing

## Status

**Implementation complete; acceptance is gated on the Phase 49 CI workflow.**
Phase 49 expands TwinSpec from scalar independent inputs into structured-value
property testing and stateful sequence verification.

## Objectives delivered

- Deterministic \`array\` generators with primitive element domains and bounded
  item counts.
- \`struct\` generators that construct declared nominal values from primitive
  field domains.
- \`enum\` generators for unit and payload variants, including generic nominal
  types such as \`Option<int>\`.
- Domain-preserving recursive shrink candidates for arrays, struct fields,
  and enum variants/payloads.
- Stateful property mode with independent sequences, configurable sequence
  bounds, and ordered execution in one fresh process per sequence.
- A restricted numeric reference-model expression, initial state, and
  post-transition \`{model}\` assertion placeholder.
- Stateful sequence shrinking using deterministic operation-chunk deletion,
  argument reduction, and reference-model recomputation after every edit.
- Versioned failure artifacts containing composite inputs, original and
  minimized stateful sequences, failed step indices, and executable \`.rif\`
  reproducers.
- Repository sample suite and Assurance Engine/CI integration.
- TwinSpec documentation, Phase 49 report, changelog, and package version
  \`0.50.0\`.

## TwinSpec data model

The suite format remains version 1. Existing scalar suites remain valid and
retain their original \`mode = "property"\` behavior.

New generator kinds:

- \`array\`: \`element_kind\`, \`min_items\`, \`max_items\`, scalar element bounds.
- \`struct\`: safe \`type\` spelling and ordered primitive \`fields\`.
- \`enum\`: safe \`type\` spelling and a list of unit or payload \`variants\`.
- Generic type applications are emitted using the supplied nominal type
  expression, e.g. \`GeneratedOption<int>.Some(9)\`.

The configured Rifa'i program must declare the generated nominal types. The
engine only renders typed constructors; the compiler remains responsible for
semantic type validation.

## Stateful reference model

A stateful property declares:

- \`mode = "stateful"\`.
- \`state_initial\`: a finite numeric initial model state.
- \`state_transition\`: a restricted arithmetic expression over \`state\` and
  numeric generator names.
- \`min_steps\` / \`max_steps\`: inclusive generated command-sequence bounds.
- \`expression\`: a Rifa'i boolean expression that must use \`{model}\`.
- \`cases\`: number of independent sequences (maximum 1,000 per property).

Supported transition syntax is deliberately restricted to numeric constants,
names, unary signs, and \`+\`, \`-\`, \`*\`, \`/\`, \`//\`, \`%\`. It is parsed with the
Python AST and interpreted node-by-node; Python \`eval\`, calls, attribute
access, indexing, and arbitrary Python expressions are not accepted.

For each step, the model applies the transition and exposes the resulting
post-state as \`{model}\`. TwinSpec then renders and executes the assertion
against the same stateful program instance. All steps in one sequence share
mutable globals and heap objects. Each new sequence receives a fresh process
and starts from the configured initial state.

## Shrinking and failure reproduction

Shrinking is deterministic and bounded by the existing minimize budget:

- Arrays remove chunks, shorten, and shrink individual elements.
- Struct values shrink their fields recursively.
- Enums shrink payloads or switch to a simpler alternative variant.
- Stateful sequences first attempt deterministic chunk removal, then shrink
  operation arguments.
- The model snapshots are recomputed after sequence or input edits so that
  the \`{model}\` oracle stays consistent with the candidate sequence.

Failure reports retain initial and minimized inputs/sequences, seed, sequence
index, failed step indices, target outcomes, and reproducer paths. Stateful
reproducers contain the entire minimized sequence, not only the failing final
command.

## CI / Assurance integration

The committed \`rifai-assurance.toml\` now includes the advanced TwinSpec suite.
CI validates the full Python matrix, Windows Native tests, VS Code packaging,
the Assurance Engine report, and wheel/sdist build and isolated installation.
The Assurance job checks that the advanced suite contributes both its
composite property and its stateful sequence property to a passing report.

## Compatibility

Phase 49 is tooling-only:

- No source syntax or language semantics changed.
- Bytecode v8, VM behavior, Native C11 runtime/ABI, and package protocol are
  unchanged.
- The suite format remains version 1 and old scalar suites continue to load.
- No mandatory runtime dependency was added.
- File I/O remains disabled during TwinSpec execution.

## Limits

The reference-model transition language currently models one finite numeric
state value. It is a compact model oracle, not a general host-language model
interpreter. Struct and enum generator payload fields currently use primitive
domains; arbitrarily nested recursive type generators are not part of this
phase. Stateful sequences execute independently and do not share state across
different generated cases.

TwinSpec remains property-based testing, not a formal proof system. Its
results establish evidence over generated inputs and selected execution
targets only.
