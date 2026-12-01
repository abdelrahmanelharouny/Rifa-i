# Phase 38 — Advanced Runtime Parity

## Objective

Close the native runtime's source-diagnostic gap while retaining the Python VM
as the reference execution model. Preserve Rifa'i source semantics, bytecode
v8, and the existing native ABI.

## Delivered

### Source-aware native runtime failures

- The C11 runtime tracks the source line and column associated with each
  generated IR operation and terminator.
- Runtime traps, resource-limit failures, and call-frame limit failures now
  include the active source coordinates when available.
- Failures without source-mapped IR continue to use a generic location-free
  message; the runtime does not invent a source position.
- Native runtime failures continue to exit with status code 70.

### Cross-backend regression coverage

- Added tests that execute the same failing program through the Python VM and
  native C11 backend.
- Tests compare exact line/column coordinates for string-length, integer-bit,
  array-item, captured-output, and recursive call-depth failures.
- Added the Phase 38 suite to Windows native-runtime CI.
- Kept existing integrated VM/native parity checks for closures, traits,
  Result propagation, generalized iterators, Unicode, optimization modes,
  and garbage-collection stress.

### Compatibility

- Python distribution version: **0.39.0**.
- Bytecode remains **v8**.
- No source-language syntax or runtime ABI changes.
- Backend-specific resource accounting remains explicit: VM instruction
  budgets count logical bytecode instructions; native budgets count emitted
  IR operations/terminators. VM operand-stack capacity and native active
  frame-slot capacity are different runtime storage models.

## Validation

The Phase 38 pull-request CI completed successfully:

- **Python 3.11:** 573 passed.
- **Python 3.12:** 573 passed.
- **Python 3.13:** 573 passed.
- **Python 3.14:** 573 passed.
- **Windows native runtime:** 34 passed, including all Phase 38 source-location
  parity cases.
- **VS Code VSIX packaging and archive inspection:** passed.
- **Python wheel/source build, Twine validation, isolated wheel installation,
  and installed CLI smoke test:** passed.

The PR workflow was run at
[run 46711683161](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46711683161).
Post-merge main-branch validation is tracked separately.
