# Phase 50 — Contracts, Invariants & Model-Based Verification

## Status

Implementation is committed on the Phase 50 development branch. This report
describes the delivered scope; exact CI evidence is recorded after the final
branch workflow run.

## Goals

Phase 49 introduced deterministic generated values, stateful command
sequences, and a restricted numeric reference model. Phase 50 extends that
verification layer with named contracts so a suite can express operation
guards, expected postconditions, and properties that must hold across an
entire stateful trace.

The feature is tooling-only. TwinSpec suite format remains version 1, and
Rifa'i source syntax, bytecode v8, VM and Native runtime semantics, Native
ABI, package protocol, and mandatory dependencies remain unchanged.

## Delivered capabilities

- Added ContractSpec and a strict per-property TOML contracts array with
  unique contract identifiers and explicit precondition, postcondition, and
  invariant kinds.
- Added a restricted AST evaluator for preconditions. It accepts scalar
  numeric/boolean inputs, a pre-operation state snapshot, bounded arithmetic,
  comparisons, and boolean combinations. It rejects calls, attributes,
  indexing, and arbitrary Python expressions; it does not use eval.
- Extended stateful model snapshots with {state} (before the command) and
  {model} (after the modeled transition).
- Made preconditions guarded-command rules: a false precondition prevents the
  generated operation and its postconditions from executing, leaves the model
  state unchanged, and emits aligned skip markers for every selected backend.
- Added postcondition checks after the primary operation/property assertion
  and invariant checks after every stateful step, including skipped commands.
  Stateless properties can also declare postconditions and invariants.
- Added per-contract marker attribution, backend comparison, failure JSON
  metadata, and report-level contract check/failure/skip counts.
- Connected contract failures to existing deterministic case and sequence
  shrinking; recomputation keeps model snapshots consistent after edits.
- Added a worked account-withdrawal example, security/validation regressions,
  documentation, and a repository Assurance manifest/CI acceptance check.

## Contract semantics

For stateful properties, preconditions are evaluated against the reference
model's pre-state and generated command arguments. An accepted command applies
state_transition, then executes the program command; the primary assertion
and postconditions check the returned result and actual program state against
the new model. Invariants run after every command or skipped command. A
sequence in which every operation is skipped is considered vacuous and fails
rather than being counted as useful verification evidence.

Precondition expressions are deliberately narrower than Rifa'i expressions.
Postconditions and invariants are compiled as normal Rifa'i boolean
expressions, so they can inspect values and program state through the program
under test.

## Example

The example suite
examples/twinspec/model-contracts.twinspec.toml models an account starting
at 100. Withdrawals must not exceed the current balance. Valid withdrawals
must match the model; the actual account balance must remain nonnegative.
Invalid withdrawals are skipped while preserving state.

## Validation

The final Phase 50 pull-request workflow run
[47462084762](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/47462084762)
completed successfully on December 5, 2026:

- Python 3.11: **675 passed**
- Python 3.12: **675 passed**
- Python 3.13: **675 passed**
- Python 3.14: **675 passed**
- Windows Native runtime/parity suite: **116 passed**
- Project Assurance: **4/4 checks passed**, including the 24-sequence model
  contract suite. The run also verified 650 arithmetic cases and 56 advanced
  composite/stateful cases.
- VS Code extension: package build and inspection passed.
- Python distributions: wheel and sdist built, Twine metadata check passed,
  and the wheel installed successfully in an isolated environment.

The focused Phase 50 regressions cover deterministic precondition guards,
state snapshots across accepted and skipped operations, invariant checks,
stable postcondition failure attribution, and rejection of unsafe Python
expressions. The Assurance report records nonzero skipped steps and contract
coverage for the model-based suite.

## Limitations

- The reference state is still one finite numeric scalar, inherited from
  Phase 49. This phase does not introduce arbitrary model objects or a general
  state-machine language.
- Preconditions are currently scalar numeric/boolean guard expressions and
  cannot call user functions or inspect fields directly.
- Postconditions and invariants are compiled as ordinary Rifa'i boolean
  expressions; their source program must expose any state they need to inspect.
- Passing generated checks is evidence for the selected seed, domains,
  sequence bounds, and targets, not a formal proof or exhaustive verification.
