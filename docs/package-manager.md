# Rifa'i Package Manager and Ecosystem

Phase 28 extends the Phase 27 ecosystem with local path dependencies, workspace discovery and dependency-cycle validation, a stable Registry API, and a reference registry server. Existing Phase 27 manifests and lockfiles remain compatible. It is an ecosystem layer over the existing compiler and module system; ordinary single-file `.rif` programs and relative imports keep working.

## Project layout

Initialize a project in the current directory, or create a new project directory:

```bash
rifai pkg init
rifai pkg new weather-app
```

The generated project has this shape:

```text
weather-app/
  rifai.toml
  .gitignore
  src/
    main.rif
```

A manifest is UTF-8 TOML:

```toml
[package]
name = "weather-app"
version = "0.1.0"
description = "A Rifa'i application"
entry = "src/main.rif"

[dependencies]

[registries]
default = "../rifai-registry"
```

Required metadata is the package name and a valid SemVer version. Names use lowercase ASCII letters, digits, and hyphens. The entry path must be relative and remain inside the package root. The default entry is `src/main.rif`.

## CLI

The package commands operate on the nearest project manifest, or on the path supplied with `--project`. A registry override is supplied with `--registry`:

| Command | Purpose |
|---|---|
| `rifai pkg init [path] [--name NAME]` | Initialize a project in a directory |
| `rifai pkg new NAME` | Create a project directory and initialize it |
| `rifai pkg add NAME [RANGE]` | Add a direct dependency and resolve/install the graph |
| `rifai pkg remove NAME` | Remove a direct dependency and re-resolve |
| `rifai pkg install` | Install the current lock, or resolve when no matching lock exists |
| `rifai pkg install --locked` | Require the existing manifest-matched lockfile; never update versions |
| `rifai pkg update` | Re-resolve compatible dependency versions |
| `rifai pkg list` | List direct and transitive locked packages |
| `rifai pkg verify` | Verify installed package identity and content hashes |
| `rifai pkg search QUERY` | Search the configured registry catalog |
| `rifai pkg info NAME` | List published versions and metadata |
| `rifai pkg pack [-o FILE]` | Build a source-only `.tar.gz` archive |
| `rifai pkg publish` | Publish the immutable package version |
| `rifai pkg workspace list` | List workspace packages |
| `rifai pkg workspace graph` | Print local dependency edges |
| `rifai pkg workspace check` | Validate members and dependency cycles |
| `rifai pkg registry-serve` | Run the reference registry server |

Examples:

```bash
# Add a compatible dependency
rifai pkg add json-tools "^1.2.0"

# Reinstall exactly what was resolved and committed
rifai pkg install --locked
rifai pkg verify

# Intentionally refresh versions within manifest ranges
rifai pkg update

# Inspect and publish the current package
rifai pkg info json-tools
rifai pkg pack
rifai pkg publish
```

The `--project` and `--registry` options are placed immediately after `pkg`, before the action, for example:

```bash
rifai pkg --project ./weather-app --registry ./registry install
```

## Semantic versions and dependency resolution

Dependencies are declared under `[dependencies]` as package-name to version-range strings:

```toml
[dependencies]
json-tools = "^1.2.0"
csv-reader = "~2.4.1"
terminal-colors = ">=1.0.0 <2.0.0"
```

Supported range syntax includes exact and partial versions, wildcards (`1.x`, `1.2.*`), caret (`^1.2.3`), tilde (`~1.2.3`), comparison operators (`>=`, `<=`, `>`, `<`, `=`), whitespace/comma conjunctions, and `||` alternatives. Empty alternatives, missing comparator versions, and wildcard comparators with operators are rejected. Standard SemVer prerelease ordering is used; a prerelease candidate is eligible only when that specific OR alternative explicitly mentions a prerelease with the same major/minor/patch core. For example, `>=1.2.3-alpha <1.3.0` can select `1.2.3-beta`, but does not admit `1.3.0-alpha`.

The resolver includes transitive dependencies, sorts candidates deterministically from newest compatible stable versions, and backtracks when a selected version causes a downstream conflict. If no graph satisfies all constraints, installation fails with a dependency conflict rather than silently picking incompatible versions. Registry dependencies and local path dependencies are supported. Path dependencies are intended for local development and workspaces; published packages cannot contain path dependencies because relative paths are not portable.

## Lockfile and installed packages

`rifai.lock` is generated automatically. It records:

- Lockfile schema version and SHA-256 of the exact `rifai.toml` bytes.
- The selected version of every direct and transitive package.
- Registry location, archive path, archive SHA-256, package dependency metadata, and installed-tree SHA-256.
- A package source marker for every registry entry and a separate, source-digested table for local path dependencies.

Commit both `rifai.toml` and `rifai.lock` to version control. Do not commit `rifai_packages/`: it is reproducibly materialized by `rifai pkg install --locked`. Before downloading anything, locked installation validates the lock schema, registry and manifest identity, every package record, all transitive dependency edges, and each locked version against the declared range. Missing transitive packages, duplicate entries, unreachable extra packages, and incompatible versions are rejected. `rifai pkg list` uses the same graph validation. `rifai pkg verify` also rejects extra or missing vendored package directories, symlinked package directories, identity changes, and modified package trees.

Installation stages and verifies the complete dependency tree before replacing the existing vendor directory. Archive and download sizes, file counts, and unpacked size are bounded. Archives may contain regular files only; traversal paths, drive-qualified paths, links, and special files are rejected. Archive checksums are checked before extraction.

## Imports

The existing relative module syntax is unchanged. Installed packages and standard-library modules can be imported using reserved module roots:

```rif
import "@json-tools" as json;
import "@std/math" as math;
import "@std/strings" as strings;

print(math::square_int(7));
print(strings::repeat("rif", 2));
```

A package import without a subpath resolves the `entry` declared in that package's manifest. A submodule import such as `import "@json-tools/parser" as parser;` resolves the requested path inside the package root. All regular package modules still use Rifa'i's namespacing and public/private export rules. A missing package produces a diagnostic that points to `rifai pkg install`.

The compiler also supports `@std/<module>` imports. These files ship with the Python package and are included in built distributions.

## Standard library modules

The standard library is organized as ordinary Rifa'i source modules under `src/rifai/stdlib_modules`:

| Module | Main helpers |
|---|---|
| `@std/core` | Generic `identity`, `choose`, `apply`, `tap`, and `constant` |
| `@std/math` | Integer and float math, factorial, primality, GCD/LCM, aggregates, interpolation |
| `@std/strings` | Search, prefix/suffix, split/join, replace, reverse, repeat, Unicode-aware padding |
| `@std/collections` | Generic `map`, `filter`, `fold`, `any`, `all`, `count_where`, `for_each`, `reverse`, and `concat`; integer sorting and uniqueness |
| `@std/convert` | Scalar conversions and Option-returning decimal integer/boolean parsers |
| `@std/io` | Read/write, append, copy, and line-oriented text helpers |
| `@std/iter` | Generalized iterators, ascending `range`, signed `range_step`, and Unicode-aware `chars` |
| `@std/result` | Generic `Result<T, E>` helpers and typed error propagation |
| `@std/option` | Generic `Option<T>` and mapping, chaining, fallback, and filtering helpers |

The standard modules call existing typed language functions and intrinsics. `@std/option` represents absence separately from `Result<T, E>` failures; `convert::parse_int` and `convert::parse_bool` return `Option` for invalid text. When generic inference cannot determine an `Option<T>` payload from the wrapped value, provide the type argument explicitly, for example `unwrap_or<int>(parsed, 0)` or `map<int, string>(parsed, format)`. Generic collection transforms accept typed function values and return new arrays rather than mutating their inputs. String search, splitting, and reversal use code-point-aware intrinsics. The modules do not bypass type checking, runtime limits, the VM's file-I/O capability, or the native backend's file-I/O opt-in and sandbox. `range_step(start, end, step)` is half-open; positive and negative steps are supported, while a zero step yields no values.

## Registry format and publishing

A registry is a directory or an HTTPS base URL. The registry serves the following UTF-8 JSON index/catalog resources and immutable gzip tar archives:

```text
catalog.json
index/<package-name>.json
packages/<package-name>/<version>.tar.gz
```

An index contains a package name and a `versions` object. Each version entry declares its archive path relative to the registry, archive SHA-256, dependency ranges, and description. The catalog lists package names, descriptions, and latest versions.

For local development:

```bash
# From a package directory:
rifai pkg --registry ../registry publish

# From a consumer project:
rifai pkg --registry ../registry search "json"
rifai pkg --registry ../registry add json-tools "^1.0.0"
rifai pkg --registry ../registry install --locked
```

Remote registries must use HTTPS. Reads use GET; publishing writes the archive first, then updates the index and catalog through PUT. A remote server must implement that small object-store contract. Supply an optional bearer credential through `RIFAI_REGISTRY_TOKEN`; do not place credentials in the URL or manifest. Registry clients and the external object-storage adapter do not follow HTTP redirects, so bearer credentials are never forwarded to a redirect target. Local registry writes enforce the same archive and published-version metadata immutability as the reference server. Package versions are immutable: publishing an existing name/version pair is rejected. The reference server checks each newly indexed archive's SHA-256, manifest name/version, dependencies, and description against the index metadata, and checks that catalog latest-version entries match the package indexes.

`rifai pkg pack` includes the manifest, Rifa'i source files, and common README/license files. It omits Git metadata, virtual environments, build outputs, lockfiles, and installed dependencies. The archive is deterministic with normalized tar member metadata.

## Python API

The package manager can also be used programmatically:

```python
from rifai.package_manager import (
    PackageManager,
    SemanticVersion,
    initialize_project,
    version_satisfies,
)

initialize_project("./weather-app")
manager = PackageManager("./weather-app", registry="./registry")
manager.add("json-tools", "^1.0.0")
manager.verify()

assert version_satisfies("1.4.0", "^1.0.0")
```

The package manager has no new third-party runtime dependencies and requires the existing Python 3.11+ runtime.


## Local path dependencies

Declare a sibling package using a relative path:

    [dependencies]
    shared-math = { path = "../shared-math" }

The path is relative to the declaring package manifest. The target must contain a valid rifai.toml, its package name must match the dependency key, and its entry file must stay inside the package root. Local package source is compiled directly from its original directory, so edits are visible without republishing or copying files into rifai_packages. The lock records the relative path, package version, dependency declarations, and source-tree SHA-256. Locked installation and verification detect local source drift; run rifai pkg update to refresh the path digest after intentional edits. Published packages cannot include path dependencies because relative paths are not portable.

## Workspaces

A workspace root remains a normal Rifa'i package and adds a workspace table:

    [package]
    name = "platform"
    version = "0.1.0"
    entry = "src/main.rif"

    [workspace]
    members = ["packages/*"]
    exclude = ["packages/archived"]

Each member has its own manifest and version. Member patterns must be relative and cannot escape the workspace root. Duplicate package names are rejected. Local dependencies between workspace members form one graph; the checker reports a full cycle path if a cycle exists.

    rifai pkg workspace list
    rifai pkg workspace graph
    rifai pkg workspace check
    rifai pkg workspace build
    rifai pkg workspace build --locked

The root package is included when it declares a package table. Excluded patterns are omitted.

### Building packages and workspaces

A package can be built directly from its manifest entry:

    rifai pkg build
    rifai pkg build --locked
    rifai pkg build --no-optimize

The command resolves and installs the package's declared dependencies, compiles the `[package].entry` source, verifies the resulting bytecode, and writes `build/rifai/<package-name>.rbc`. The entry path must resolve to a file inside the package root. Use `--locked` in CI or reproducible builds to require an existing lockfile that matches the manifest; no dependency versions are refreshed in locked mode.

A workspace build validates the full local dependency graph, computes a deterministic dependency-first order, and builds every included member (including the root package when it has a valid package manifest):

    rifai pkg --project ./workspace workspace build
    rifai pkg --project ./workspace workspace build --locked
    rifai pkg --project ./workspace workspace build --no-optimize

Each package is compiled from its own manifest entry and receives its own `build/rifai/<package-name>.rbc` artifact. Workspace cycles and invalid graph declarations fail before compilation begins. The command produces the current portable bytecode format (v11); it does not build native executables. The compiler's v1–v11 serialization compatibility is described in the [bytecode specification](bytecode-spec.md). Use `rifai native` separately when a native C11 executable is required.

## Registry protocol v1 and reference server

The versioned HTTP endpoints are:

- GET /v1/health
- GET and PUT /v1/catalog
- GET and PUT /v1/packages/{name}
- GET /v1/packages/{name}/{version}
- GET and PUT /v1/packages/{name}/{version}/archive

Phase 27 object paths remain supported: catalog.json, index/{name}.json, and packages/{name}/{version}.tar.gz. The v1 API maps to the same object model and does not require changes to existing package-manager clients.

The reference server uses a root-confined filesystem adapter, bounded uploads, atomic object replacement, package and SemVer validation, archive-before-index publication, checksum validation, and immutable archives and version metadata.

    export RIFAI_REGISTRY_PUBLISH_TOKEN="replace-with-a-long-random-secret"
    rifai pkg registry-serve --root ./registry --host 127.0.0.1 --port 8765
    rifai pkg --registry http://127.0.0.1:8765 publish

Set RIFAI_REGISTRY_READ_TOKEN to require a separate read credential. Read requests accept either the read token or publishing token. Every write requires the publishing token, and publishing is disabled when no publish token is configured. Bind to loopback for development. For public deployment, terminate TLS at a trusted reverse proxy and expose an HTTPS endpoint; non-local remote registries must continue to use HTTPS.

The filesystem backend is the reference adapter. External storage gateways can integrate by implementing the same path-based GET/PUT object contract or by placing a compatible gateway/reverse proxy in front of their storage. This preserves the original protocol while providing a versioned REST surface.


### External object storage backend

The reference server can also proxy an upstream object service that implements the same legacy object-path GET/PUT contract. This is a concrete adapter layer for private object gateways and compatible storage services:

    export RIFAI_REGISTRY_PUBLISH_TOKEN="registry-publish-secret"
    export RIFAI_REGISTRY_STORAGE_URL="https://objects.example.net/rifai"
    export RIFAI_REGISTRY_STORAGE_TOKEN="object-store-secret"
    rifai pkg registry-serve --host 127.0.0.1 --port 8765

Or pass --storage-url and --storage-token to registry-serve. The upstream endpoint receives catalog.json, index/{name}.json, and packages/{name}/{version}.tar.gz requests. The adapter applies HTTPS validation, bearer authentication, object size limits, path confinement, immutable archive checks, and immutable index-version checks. The upstream PUT implementation should provide atomic object replacement and private access controls; TLS termination and public access to the Rifa'i registry should remain behind a trusted HTTPS reverse proxy.
