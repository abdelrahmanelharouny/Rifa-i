# Phase 28 — Local Dependencies, Workspaces, and Registry Interoperability

## Local path dependencies
- Relative path dependency tables are parsed and validated.
- The resolver supports recursive local packages and mixed path/registry dependency graphs.
- Compiler imports resolve local source directories in place, so developer edits are visible without republishing.
- The lock records source, relative path, package version, dependency declarations, and source-tree SHA-256.
- Locked installation and verification detect local source drift; update refreshes local digests.
- Cycles and conflicting package-name-to-path mappings are rejected.
- Published packages remain portable by rejecting path dependencies during publish.

## Workspaces
- Added root workspace members and exclude patterns.
- Member paths are relative and confined to the workspace root.
- Duplicate package names and invalid member manifests are rejected.
- Workspace list, graph, and check commands expose the unified local dependency graph and detect cycles.

## Registry
- Added versioned endpoints for health, catalog, package indexes, version metadata, and immutable archives.
- Kept Phase 27 object-store paths available.
- Added a reference filesystem server with path confinement, bounded uploads, package/version validation, archive-before-index checks, SHA-256 validation, atomic replacement, and immutable release metadata.
- Read operations support optional bearer-token protection. Every publish/write requires a configured publishing token.
- Documents HTTPS reverse-proxy deployment and an external object-gateway compatibility contract.

## Compatibility
- Existing Phase 27 manifests and lock version 1 remain supported.
- Bytecode remains version 7.
- No third-party runtime dependency is introduced.

- Added a pluggable storage-adapter protocol and an HTTP GET/PUT upstream adapter with bearer auth, HTTPS validation, bounded reads/writes, and immutable object checks. End-to-end proxy publishing is covered by tests.
