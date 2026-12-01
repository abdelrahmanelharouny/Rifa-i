# Phase 40 — Package Ecosystem Maturity

## Objective

Harden dependency resolution, lockfile reproducibility, registry metadata,
publishing immutability, and the credential boundary around remote registry
requests without changing the Rifa'i language or bytecode format.

## Delivered

### Dependency graph and lockfile integrity

- Locked installation validates lockfile schema, exact manifest digest, and
  configured registry identity before downloading archives.
- Registry entries require canonical versions, canonical archive paths,
  SHA-256 and installed-tree digests, valid dependency maps, and registry
  provenance.
- The validator walks all direct and transitive dependency edges, checks each
  locked version against its declared range, rejects missing or duplicate
  entries, and rejects unused packages outside the reachable graph.
- Local path dependencies are checked for duplicate identities, unsafe paths,
  malformed source digests, and source drift.
- `pkg list` and `pkg verify` now validate the same locked dependency graph.
  Verification also rejects unlisted or missing vendored package directories
  and symbolic links.

### SemVer correctness

- Empty `||` alternatives, missing comparator operands, and malformed
  wildcard/operator combinations are rejected.
- Prerelease candidates are admitted per comparator set only when that
  alternative explicitly mentions a prerelease with the same version core.

### Registry and publishing integrity

- Registry reads and external object-storage requests do not follow redirects,
  preventing bearer credentials from crossing to another origin.
- Remote responses check advertised content length before bounded reads.
- Registry indexes and catalogs are schema-checked on read and write.
- Filesystem registry publishing keeps archives and previously published
  version metadata immutable.
- Before accepting a new package version in its index, the reference server
  verifies archive SHA-256 and compares the embedded manifest identity,
  dependencies, and description with the submitted index metadata.
- Catalog updates must reference existing package indexes and match their
  latest-version metadata.

## Compatibility

- Python package version: **0.41.0**.
- Existing manifest and lockfile schema remain unchanged.
- Bytecode remains **v8**.
- No lexer, parser, language type-system, opcode, or native ABI changes.
- No new third-party runtime dependency.

## Validation

The behavioral implementation passed PR CI run
[46725158198](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46725158198):

- **588 passed** on each of CPython 3.11, 3.12, 3.13, and 3.14.
- **41 passed** in the Windows native runtime suite.
- VS Code VSIX package build and archive inspection succeeded.
- Python wheel and source distribution built and validated; an isolated wheel
  installation verified package resources and CLI execution.

The final version/documentation commit is revalidated by the PR workflow.
