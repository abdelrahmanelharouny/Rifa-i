"""Host-controlled effect capabilities and resource-scoped grants."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


CORE_EFFECTS = frozenset({"ConsoleWrite", "FileRead", "FileWrite", "State"})


class CapabilityError(PermissionError):
    """Raised when a runtime operation exceeds its host capability policy."""


@dataclass(frozen=True, slots=True)
class CapabilityPolicy:
    """Immutable execution grants, with separate canonical roots for file access.

    Effect rows describe possible program behavior. This policy separately
    determines which behavior the host authorizes and which filesystem subtree
    each file capability may access.
    """

    grants: frozenset[str] = frozenset({"ConsoleWrite", "State"})
    file_read_root: Path | None = None
    file_write_root: Path | None = None

    def __post_init__(self) -> None:
        grants = frozenset(self.grants)
        unknown = sorted(grants - CORE_EFFECTS)
        if unknown:
            raise ValueError("Unknown capability grant(s): " + ", ".join(unknown) + ".")
        object.__setattr__(self, "grants", grants)

        read_root = Path(self.file_read_root).expanduser().resolve() if self.file_read_root is not None else None
        write_root = Path(self.file_write_root).expanduser().resolve() if self.file_write_root is not None else None
        if "FileRead" in grants and read_root is None:
            raise ValueError("FileRead capability requires an existing file_read_root.")
        if "FileWrite" in grants and write_root is None:
            raise ValueError("FileWrite capability requires an existing file_write_root.")
        if read_root is not None and ("FileRead" not in grants or not read_root.is_dir()):
            raise ValueError("file_read_root requires FileRead and must be an existing directory.")
        if write_root is not None and ("FileWrite" not in grants or not write_root.is_dir()):
            raise ValueError("file_write_root requires FileWrite and must be an existing directory.")
        object.__setattr__(self, "file_read_root", read_root)
        object.__setattr__(self, "file_write_root", write_root)

    @classmethod
    def default(cls) -> CapabilityPolicy:
        """Return the compatibility-safe default: console output and state only."""
        return cls()

    @classmethod
    def from_legacy_file_io(
        cls,
        allow_file_io: bool,
        file_root: str | Path | None,
        *,
        base: CapabilityPolicy | None = None,
    ) -> CapabilityPolicy:
        """Translate the historical all-or-nothing file-I/O switch."""
        if type(allow_file_io) is not bool:
            raise ValueError("allow_file_io must be a boolean.")
        existing = base or cls.default()
        if not allow_file_io:
            if file_root is not None:
                raise ValueError("file_root requires allow_file_io=True.")
            return existing
        if file_root is None:
            raise ValueError("file_root is required when file I/O is enabled.")
        root = Path(file_root).expanduser().resolve()
        grants = set(existing.grants) | {"FileRead", "FileWrite"}
        return cls(grants=frozenset(grants), file_read_root=root, file_write_root=root)

    def allows(self, effect: str) -> bool:
        """Return whether this policy grants one named effect."""
        return effect in self.grants

    def missing(self, effects: Iterable[str]) -> tuple[str, ...]:
        """Return sorted effects not granted by the host."""
        return tuple(sorted(set(effects) - self.grants))

    def require(self, effect: str) -> None:
        """Raise a capability error before performing an unauthorized operation."""
        if effect not in self.grants:
            raise CapabilityError(f"Capability '{effect}' is not granted to this execution.")

    def resolve_file_path(self, effect: str, raw_path: object) -> Path:
        """Resolve a relative path beneath the root associated with FileRead/FileWrite."""
        if effect == "FileRead":
            self.require("FileRead")
            root = self.file_read_root
        elif effect == "FileWrite":
            self.require("FileWrite")
            root = self.file_write_root
        else:
            raise ValueError(f"'{effect}' is not a path-scoped file capability.")
        if root is None:
            raise CapabilityError(f"Capability '{effect}' has no configured filesystem root.")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise CapabilityError("File path must be a non-empty relative string.")
        # Keep the Python VM and Native runtime on the same portable path
        # grammar. The C runtime accepts only slash-separated relative paths;
        # it rejects dot segments, traversal, drive prefixes, and backslashes.
        segments = raw_path.split("/")
        if ".." in segments:
            # Keep the established traversal diagnostic stable for embedders
            # and tests that consume the public runtime error text.
            raise CapabilityError(
                "File path must stay inside the configured capability root."
            )
        if (
            raw_path.startswith("/")
            or "\\" in raw_path
            or ":" in raw_path
            or any(part in ("", ".") for part in segments)
        ):
            raise CapabilityError(
                "File path must use non-empty relative segments separated by '/'."
            )
        relative = Path(*raw_path.split("/"))
        if relative.is_absolute():
            raise CapabilityError("File path must stay inside the configured capability root.")
        candidate = (root / relative).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            raise CapabilityError(
                f"File path escapes the configured {effect} root."
            ) from None
        return candidate
