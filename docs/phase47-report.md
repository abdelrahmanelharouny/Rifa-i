# Phase 47 — Release Candidate & Production Acceptance

## Objective

Convert the completed compiler and toolchain into a verifiable release
candidate without adding language features or changing the frozen 1.0
compatibility contract.

## Delivered in this phase

- Added a dependency-free production-acceptance audit that checks package
  version synchronization, changelog coverage, Python support metadata,
  packaged standard-library/native assets, CI coverage, distribution smoke
  tests, VS Code package metadata, required regression suites, and the
  compatibility freeze.
- Added explicit release states: PASS for repository-verified checks, FAIL
  for repository defects, BLOCKED for legal/distribution decisions, and
  PENDING for externally verified owner responsibilities.
- Added strict mode and exact release-tag validation. A strict run fails
  closed unless every repository and owner-controlled gate is PASS.
- Added regression tests for release tag matching, license requirements,
  external attestations, and the strict readiness decision.
- Added the audit to regular CI in report-only mode and made the published
  release workflow require strict preflight before building release artifacts.
- Kept PyPI publishing opt-in and retained OIDC Trusted Publishing; Marketplace
  publication remains manual.
- Added a clean-machine acceptance checklist covering Python installation,
  VM/native parity, package/workspace builds, and VS Code integration.
- Advanced the development package version to 0.48.0 and recorded Phase 47
  without changing source syntax, language semantics, bytecode v8, native ABI,
  package protocol, or mandatory runtime dependencies.

## Important release boundary

This phase does not select a software license, claim the PyPI project name,
configure a PyPI Trusted Publisher, create a Marketplace publisher account,
change GitHub branch-protection settings, or claim that the owner's local
Windows/VS Code environment was tested. Those actions require owner access
and explicit evidence. The release workflow now refuses to build public
release artifacts until these gates are attested and the package license is
present.

## Validation evidence

The Phase 47 pull request CI is the source of truth for this phase's automated
validation. This report must be updated with the final successful run and
test totals before the phase is marked complete.

## Completion criteria

- [x] Repository-controlled release invariants have an executable audit.
- [x] Release tag and package metadata consistency are checked.
- [x] License declaration and license text are mandatory for release mode.
- [x] External owner-controlled gates are explicit and fail closed in strict mode.
- [x] Normal CI reports unresolved owner gates without hiding them.
- [x] Published-release workflow runs strict preflight before building artifacts.
- [x] Regression tests cover the acceptance-gate decision logic.
- [x] Language feature freeze, bytecode v8, native ABI, and package protocol remain unchanged.
- [ ] Final Phase 47 CI run is green and recorded in this report.
- [ ] Owner-controlled release gates are completed before a public stable release.
