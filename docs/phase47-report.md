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

## Licensing follow-up — 2026-12-02

The release-blocking Python package license decision was completed after
Phase 47. The maintainer selected the MIT License and the repository now:

- Includes the complete root-level `LICENSE` text with the maintainer's
  copyright notice.
- Declares `license = "MIT"` and `license-files = ["LICENSE"]` using PEP 639.
- Requires setuptools 77.0.3 or newer, which supports the PEP 639 metadata
  used by this project.
- Verifies in CI that the built wheel and source distribution both contain
  `License-Expression: MIT` and the full MIT license text.
- Uses the production-acceptance audit to require both an SPDX declaration
  and a matching root-level license file.

This resolves the Python package license gate. It does not independently
establish that every contribution or third-party asset is owned by the
maintainer or compatible with MIT; those rights and notice checks remain part
of the maintainer's pre-publication review.

## Validation evidence

The final implementation validation passed in
[GitHub Actions run 46767151462](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46767151462),
on commit `d2af482c80cbe54dd0270af7af9bd6326b59842e`:

- **CPython 3.11:** 657 tests passed.
- **CPython 3.12:** 657 tests passed.
- **CPython 3.13:** 657 tests passed.
- **CPython 3.14:** 657 tests passed.
- **Windows native runtime:** 108 tests passed.
- **VS Code extension:** VSIX packaging and archive inspection passed.
- **Python distributions:** wheel and source distribution built successfully and passed Twine validation.
- **Isolated wheel smoke:** the built wheel installed outside the source checkout and its CLI/resources smoke checks passed.
- **Production acceptance audit:** the non-strict report completed successfully in the Python CI matrix and surfaced unresolved owner gates without hiding them.

At the Phase 47 validation commit, the published-release strict preflight was
not executed as a successful release because the Python package license had
not yet been selected and owner attestations were not configured. The licensing
follow-up above resolves the license decision; the external owner attestations
remain pending. This is intentional fail-closed behavior, not a skipped
production requirement.

## Completion criteria

- [x] Repository-controlled release invariants have an executable audit.
- [x] Release tag and package metadata consistency are checked.
- [x] License declaration and license text are mandatory for release mode.
- [x] External owner-controlled gates are explicit and fail closed in strict mode.
- [x] Normal CI reports unresolved owner gates without hiding them.
- [x] Published-release workflow runs strict preflight before building artifacts.
- [x] Regression tests cover the acceptance-gate decision logic.
- [x] Language feature freeze, bytecode v8, native ABI, and package protocol remain unchanged.
- [x] Final Phase 47 CI run is green and recorded in this report.
- [x] Post-Phase 47 follow-up selects and declares the Python package MIT license.
- [ ] Remaining external and maintainer-controlled release gates are completed before a public stable release.

## Remaining owner-controlled release gates

| Gate | Current status | Action required |
|---|---|---|
| Python package license | PASS | MIT is selected, declared with PEP 639 metadata, and included in wheel/sdist; maintainer rights/notice review remains required before publication. |
| PyPI project ownership | PENDING | Verify the package name is controlled by the intended publisher. |
| PyPI Trusted Publisher | PENDING | Configure and verify the repository/workflow/environment binding. |
| VS Code Marketplace | PENDING | Verify publisher account and distribution credentials. |
| Main branch protection | PENDING | Enable and verify required reviews and CI checks. |
| Local Windows/VS Code acceptance | PENDING | Complete the clean-machine checklist and record the tested commit/environment. |

Phase 47's repository implementation and automated acceptance suite are
complete. Rifa'i is **not yet cleared for public stable 1.0.0 production
release** until every remaining owner-controlled gate is completed and a
strict report for the exact release tag returns READY.
