"""Versioned, checksummed event traces for deterministic VM record/replay."""

from __future__ import annotations

import base64
import hashlib
import json
import math
from pathlib import Path
import platform
import re
import sys
from collections.abc import Callable, Mapping

TRACE_FORMAT = "rifai-event-trace"
TRACE_VERSION = 1
MAX_TRACE_EVENTS = 1_000_000
MAX_TRACE_BYTES = 64 * 1024 * 1024
MAX_EVENT_BYTES = 8 * 1024 * 1024
_ZERO_CHECKSUM = "0" * 64

_SECRET_TEXT = re.compile(
    r"(?i)(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{15,}|"
    r"AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._~+/=-]{12,})"
)
_SENSITIVE_KEY = re.compile(
    r"(?i)(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|"
    r"credential|authorization|cookie)"
)
_SENSITIVE_PATH = re.compile(
    r"(?i)(?:^|[/\\])(?:\.env(?:\..*)?|credentials?[^/\\]*|"
    r"secrets?[^/\\]*|[^/\\]*(?:private|token|password|secret)[^/\\]*)$"
)


class TraceError(Exception):
    """Base class for trace format, integrity, and replay failures."""


class TraceIntegrityError(TraceError):
    """The trace payload or its checksum chain is invalid."""


class TraceCompatibilityError(TraceError):
    """The trace was produced by a different program/runtime contract."""


class TraceRedactedDataError(TraceError):
    """Replay needs a value intentionally removed by sensitive-data redaction."""


class RecordedEffectError(TraceError):
    """An external host effect failed in the original execution."""


class ReplayDivergenceError(TraceError):
    """Replay differs from the recorded logical event sequence."""

    def __init__(
        self,
        sequence: int,
        message: str,
        *,
        expected: object = None,
        actual: object = None,
    ) -> None:
        self.sequence = sequence
        self.expected = expected
        self.actual = actual
        detail = f"Replay diverged at event #{sequence}: {message}"
        if expected is not None or actual is not None:
            detail += f" Expected={expected!r}; actual={actual!r}."
        super().__init__(detail)


def _canonical_bytes(value: object) -> bytes:
    try:
        rendered = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise TraceIntegrityError(f"Trace value is not canonical JSON data: {exc}") from exc
    return rendered.encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _encode_value(value: object, *, depth: int = 0) -> object:
    if depth > 64:
        raise TraceIntegrityError("Trace value nesting exceeds 64 levels.")
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise TraceIntegrityError("Non-finite floating-point values cannot be traced.")
        return value
    if isinstance(value, bytes):
        return {"$rifai_bytes": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (tuple, list)):
        return [_encode_value(item, depth=depth + 1) for item in value]
    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TraceIntegrityError("Trace object keys must be strings.")
            result[key] = _encode_value(item, depth=depth + 1)
        return result
    raise TraceIntegrityError(
        f"Unsupported trace value type: {type(value).__name__}."
    )


def _decode_value(value: object, *, depth: int = 0) -> object:
    if depth > 64:
        raise TraceIntegrityError("Trace value nesting exceeds 64 levels.")
    if isinstance(value, list):
        return [_decode_value(item, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        if set(value) == {"$rifai_bytes"} and isinstance(value["$rifai_bytes"], str):
            try:
                return base64.b64decode(value["$rifai_bytes"], validate=True)
            except (ValueError, TypeError) as exc:
                raise TraceIntegrityError("Trace contains invalid encoded bytes.") from exc
        return {
            key: _decode_value(item, depth=depth + 1)
            for key, item in value.items()
        }
    return value


def _redact_value(value: object, *, redact_sensitive: bool, sensitive: bool = False) -> object:
    encoded = _encode_value(value)
    if not redact_sensitive:
        return encoded
    if sensitive:
        raw = _canonical_bytes(encoded)
        return {
            "$rifai_redacted": {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
            }
        }
    if isinstance(encoded, str):
        if _SECRET_TEXT.search(encoded):
            raw = encoded.encode("utf-8")
            return {
                "$rifai_redacted": {
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": len(raw),
                }
            }
        return encoded
    if isinstance(encoded, list):
        return [
            _redact_value(item, redact_sensitive=True)
            for item in encoded
        ]
    if isinstance(encoded, dict):
        protected: dict[str, object] = {}
        for key, item in encoded.items():
            key_is_sensitive = _SENSITIVE_KEY.search(key) is not None
            path_is_sensitive = (
                key.casefold() in {"path", "file", "filename"}
                and isinstance(item, str)
                and _SENSITIVE_PATH.search(item) is not None
            )
            protected[key] = _redact_value(
                item,
                redact_sensitive=True,
                sensitive=key_is_sensitive or path_is_sensitive,
            )
        return protected
    return encoded


def _contains_redaction(value: object) -> bool:
    if isinstance(value, dict):
        if "$rifai_redacted" in value:
            return True
        return any(_contains_redaction(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_redaction(item) for item in value)
    return False


def _raise_recorded_error(error: object) -> None:
    if not isinstance(error, dict):
        raise RecordedEffectError("The recorded host effect failed.")
    name = error.get("type")
    message = error.get("message")
    if not isinstance(message, str):
        message = "The recorded host effect failed."
    exception_types: dict[str, type[Exception]] = {
        "OSError": OSError,
        "FileNotFoundError": FileNotFoundError,
        "PermissionError": PermissionError,
        "TimeoutError": TimeoutError,
        "ConnectionError": ConnectionError,
        "IndexError": IndexError,
        "KeyError": KeyError,
        "ValueError": ValueError,
        "TypeError": TypeError,
        "RuntimeError": RuntimeError,
    }
    exception_type = exception_types.get(name) if isinstance(name, str) else None
    if exception_type is None:
        raise RecordedEffectError(f"{name or 'External effect'}: {message}")
    raise exception_type(message)


class RuntimeTraceSession:
    """One execution's logical event recorder or strict sequential replayer.

    The session deliberately records effect boundaries and cooperative
    scheduling decisions, not every CPU instruction. It is single-use.
    """

    def __init__(
        self,
        *,
        mode: str,
        identity: Mapping[str, object],
        program: Mapping[str, object],
        redact_sensitive: bool = True,
        document: Mapping[str, object] | None = None,
    ) -> None:
        if mode not in {"record", "replay"}:
            raise ValueError("Trace mode must be 'record' or 'replay'.")
        if type(redact_sensitive) is not bool:
            raise ValueError("redact_sensitive must be a boolean.")
        self.mode = mode
        self.identity = dict(identity)
        self.program = dict(program)
        self.redact_sensitive = redact_sensitive
        self._events: list[dict[str, object]] = []
        self._index = 0
        self._outcome: dict[str, object] | None = None
        self._expected_outcome: dict[str, object] | None = None
        self._finished = False
        self._divergence: TraceError | None = None
        if mode == "replay":
            if document is None:
                raise ValueError("Replay mode requires a verified trace document.")
            self._events = list(document["events"])  # type: ignore[arg-type]
            self._expected_outcome = dict(document["outcome"])  # type: ignore[arg-type]

    @classmethod
    def record(
        cls,
        identity: Mapping[str, object],
        program: Mapping[str, object],
        *,
        redact_sensitive: bool = True,
    ) -> RuntimeTraceSession:
        return cls(
            mode="record",
            identity=identity,
            program=program,
            redact_sensitive=redact_sensitive,
        )

    @classmethod
    def replay(
        cls,
        document: Mapping[str, object],
        expected_identity: Mapping[str, object],
    ) -> RuntimeTraceSession:
        cls.verify_document(document)
        actual = document.get("identity")
        if not isinstance(actual, dict):
            raise TraceIntegrityError("Trace identity is missing or malformed.")
        differences = [
            key for key in sorted(set(actual) | set(expected_identity))
            if actual.get(key) != expected_identity.get(key)
        ]
        if differences:
            details = ", ".join(
                f"{key}: recorded={actual.get(key)!r}, current={expected_identity.get(key)!r}"
                for key in differences
            )
            raise TraceCompatibilityError(
                "Replay compatibility check failed (" + details + ")."
            )
        program = document.get("program")
        if not isinstance(program, dict):
            raise TraceIntegrityError("Trace program metadata is missing or malformed.")
        return cls(
            mode="replay",
            identity=actual,
            program=program,
            document=document,
        )

    @staticmethod
    def environment_fingerprint() -> dict[str, str]:
        """Return the host ABI facts required for strict replay compatibility."""
        return {
            "python_implementation": platform.python_implementation(),
            "python_minor": f"{sys.version_info.major}.{sys.version_info.minor}",
            "platform": sys.platform,
            "machine": platform.machine().lower(),
        }

    @staticmethod
    def read_document(path: str | Path) -> dict[str, object]:
        trace_path = Path(path)
        try:
            size = trace_path.stat().st_size
            if size > MAX_TRACE_BYTES:
                raise TraceIntegrityError(
                    f"Trace exceeds the maximum size of {MAX_TRACE_BYTES} bytes."
                )
            raw = trace_path.read_bytes()
            if len(raw) > MAX_TRACE_BYTES:
                raise TraceIntegrityError(
                    f"Trace exceeds the maximum size of {MAX_TRACE_BYTES} bytes."
                )
        except OSError as exc:
            raise TraceIntegrityError(f"Could not read trace {trace_path}: {exc}") from exc
        def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
            result: dict[str, object] = {}
            for key, value in pairs:
                if key in result:
                    raise TraceIntegrityError(
                        f"Trace JSON contains duplicate object key {key!r}."
                    )
                result[key] = value
            return result

        try:
            document = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=unique_object,
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TraceIntegrityError(f"Trace is not valid UTF-8 JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise TraceIntegrityError("Trace root must be a JSON object.")
        RuntimeTraceSession.verify_document(document)
        return document

    @staticmethod
    def verify_document(document: Mapping[str, object]) -> None:
        expected_root_keys = {
            "format", "trace_version", "identity", "program",
            "events", "outcome", "checksum",
        }
        if set(document) != expected_root_keys:
            raise TraceIntegrityError("Trace root contains missing or unknown fields.")
        if document.get("format") != TRACE_FORMAT:
            raise TraceIntegrityError("Unknown trace format identifier.")
        if type(document.get("trace_version")) is not int or document.get("trace_version") != TRACE_VERSION:
            raise TraceIntegrityError(
                f"Unsupported trace version {document.get('trace_version')!r}; "
                f"this runtime supports version {TRACE_VERSION}."
            )

        identity = document.get("identity")
        program = document.get("program")
        events = document.get("events")
        outcome = document.get("outcome")
        if not isinstance(identity, dict) or not isinstance(program, dict):
            raise TraceIntegrityError("Trace identity or program metadata is malformed.")

        identity_keys = {
            "source_hash", "package_lock_hash", "compiler_version",
            "runtime_version", "bytecode_version", "environment",
            "optimized", "capability_grants", "file_read_root_hash",
            "file_write_root_hash",
        }
        if set(identity) != identity_keys:
            raise TraceIntegrityError("Trace identity contains missing or unknown fields.")
        if not isinstance(identity.get("source_hash"), str) or re.fullmatch(
            r"[a-f0-9]{64}", identity["source_hash"]
        ) is None:
            raise TraceIntegrityError("Trace source_hash must be a lowercase SHA-256 digest.")
        lock_hash = identity.get("package_lock_hash")
        if lock_hash is not None and (
            not isinstance(lock_hash, str)
            or re.fullmatch(r"[a-f0-9]{64}", lock_hash) is None
        ):
            raise TraceIntegrityError("Trace package_lock_hash must be null or a lowercase SHA-256 digest.")
        for field in ("compiler_version", "runtime_version"):
            if not isinstance(identity.get(field), str) or not identity[field]:
                raise TraceIntegrityError(f"Trace {field} must be a non-empty string.")
        if type(identity.get("bytecode_version")) is not int or identity["bytecode_version"] < 1:
            raise TraceIntegrityError("Trace bytecode_version must be a positive integer.")
        environment = identity.get("environment")
        environment_keys = {"python_implementation", "python_minor", "platform", "machine"}
        if (
            not isinstance(environment, dict)
            or set(environment) != environment_keys
            or any(not isinstance(environment.get(key), str) or not environment[key]
                   for key in environment_keys)
        ):
            raise TraceIntegrityError("Trace environment fingerprint is malformed.")
        if type(identity.get("optimized")) is not bool:
            raise TraceIntegrityError("Trace optimized identity flag must be a boolean.")
        grants = identity.get("capability_grants")
        if (
            not isinstance(grants, list)
            or any(not isinstance(item, str) or not item for item in grants)
            or grants != sorted(set(grants))
        ):
            raise TraceIntegrityError("Trace capability_grants must be unique sorted strings.")
        for field in ("file_read_root_hash", "file_write_root_hash"):
            value = identity.get(field)
            if value is not None and (
                not isinstance(value, str)
                or re.fullmatch(r"[a-f0-9]{64}", value) is None
            ):
                raise TraceIntegrityError(f"Trace {field} must be null or a lowercase SHA-256 digest.")

        if (
            set(program) != {"filename", "kind", "optimized", "backend"}
            or not isinstance(program.get("filename"), str)
            or not program["filename"]
            or not isinstance(program.get("kind"), str)
            or program.get("kind") not in {"source", "bytecode"}
            or type(program.get("optimized")) is not bool
            or program.get("optimized") != identity["optimized"]
            or program.get("backend") != "python-vm"
        ):
            raise TraceIntegrityError("Trace program metadata is malformed or unsupported.")

        if not isinstance(events, list) or len(events) > MAX_TRACE_EVENTS:
            raise TraceIntegrityError("Trace event collection is invalid or exceeds its limit.")
        if (
            not isinstance(outcome, dict)
            or set(outcome) != {"status", "diagnostic"}
            or not isinstance(outcome.get("status"), str)
            or outcome.get("status") not in {"success", "error", "aborted"}
            or not isinstance(outcome.get("diagnostic"), dict)
        ):
            raise TraceIntegrityError("Trace outcome is missing or malformed.")
        previous = _ZERO_CHECKSUM
        for index, event in enumerate(events, start=1):
            if not isinstance(event, dict) or set(event) != {
                "sequence", "kind", "payload", "previous_checksum", "checksum"
            }:
                raise TraceIntegrityError(f"Trace event #{index} is malformed or has unknown fields.")
            sequence = event.get("sequence")
            kind = event.get("kind")
            payload = event.get("payload")
            prior = event.get("previous_checksum")
            checksum = event.get("checksum")
            if (
                type(sequence) is not int or sequence != index
                or not isinstance(kind, str) or not kind or len(kind) > 128
            ):
                raise TraceIntegrityError(f"Trace event #{index} has invalid ordering or kind.")
            if prior != previous or not isinstance(checksum, str) or re.fullmatch(r"[a-f0-9]{64}", checksum) is None:
                raise TraceIntegrityError(f"Trace event #{index} breaks the checksum chain.")
            core = {
                "sequence": sequence,
                "kind": kind,
                "payload": payload,
                "previous_checksum": prior,
            }
            if _digest(core) != checksum:
                raise TraceIntegrityError(f"Trace event #{index} checksum mismatch.")
            if len(_canonical_bytes(payload)) > MAX_EVENT_BYTES:
                raise TraceIntegrityError(f"Trace event #{index} exceeds its size limit.")
            previous = checksum
        root = {
            "format": TRACE_FORMAT,
            "trace_version": TRACE_VERSION,
            "identity": identity,
            "program": program,
            "events": events,
            "outcome": outcome,
        }
        root_checksum = document.get("checksum")
        if not isinstance(root_checksum, str) or re.fullmatch(r"[a-f0-9]{64}", root_checksum) is None:
            raise TraceIntegrityError("Trace root checksum is malformed.")
        if root_checksum != _digest(root):
            raise TraceIntegrityError("Trace root checksum mismatch.")

    @property
    def event_count(self) -> int:
        return len(self._events)

    @property
    def divergence(self) -> TraceError | None:
        return self._divergence

    @property
    def is_replay(self) -> bool:
        return self.mode == "replay"

    def _fail(self, error: TraceError) -> None:
        if self._divergence is None:
            self._divergence = error
        raise self._divergence

    def _append(self, kind: str, payload: object) -> None:
        if self._finished:
            raise TraceError("Cannot append events after the trace has been finalized.")
        if not isinstance(kind, str) or not kind or len(kind) > 128:
            raise ValueError("Trace event kind must be a non-empty string of at most 128 characters.")
        if len(self._events) >= MAX_TRACE_EVENTS:
            raise TraceIntegrityError(
                f"Trace event limit ({MAX_TRACE_EVENTS}) exceeded."
            )
        sequence = len(self._events) + 1
        previous = self._events[-1]["checksum"] if self._events else _ZERO_CHECKSUM
        core = {
            "sequence": sequence,
            "kind": kind,
            "payload": payload,
            "previous_checksum": previous,
        }
        if len(_canonical_bytes(payload)) > MAX_EVENT_BYTES:
            raise TraceIntegrityError(
                f"Trace event #{sequence} exceeds {MAX_EVENT_BYTES} bytes."
            )
        self._events.append({**core, "checksum": _digest(core)})

    def _next(self, kind: str) -> dict[str, object]:
        if self._divergence is not None:
            raise self._divergence
        sequence = self._index + 1
        if self._index >= len(self._events):
            self._fail(
                ReplayDivergenceError(
                    sequence,
                    f"unexpected event {kind!r}; the recorded trace has ended.",
                    expected=None,
                    actual=kind,
                )
            )
        event = self._events[self._index]
        self._index += 1
        expected_kind = event["kind"]
        if expected_kind != kind:
            self._fail(
                ReplayDivergenceError(
                    sequence,
                    f"expected {expected_kind!r}, observed {kind!r}.",
                    expected=expected_kind,
                    actual=kind,
                )
            )
        return event

    def observe(self, kind: str, payload: object, *, sensitive: bool = False) -> None:
        """Record or compare an event whose result is already determined."""
        safe = _redact_value(
            payload,
            redact_sensitive=self.redact_sensitive,
            sensitive=sensitive,
        )
        if self.mode == "record":
            self._append(kind, safe)
            return
        event = self._next(kind)
        expected = event["payload"]
        if _contains_redaction(expected) or _contains_redaction(safe):
            self._fail(
                TraceRedactedDataError(
                    f"Event #{event['sequence']} ({kind}) contains redacted data "
                    "and cannot be compared during replay. Re-record with "
                    "--no-redact-sensitive only in a trusted environment."
                )
            )
        if _canonical_bytes(expected) != _canonical_bytes(safe):
            self._fail(
                ReplayDivergenceError(
                    int(event["sequence"]),
                    f"payload mismatch for {kind!r}.",
                    expected=expected,
                    actual=safe,
                )
            )

    def exchange(
        self,
        kind: str,
        request: object,
        producer: Callable[[], object],
        *,
        sensitive: bool = False,
    ) -> object:
        """Record one host effect's result, or return it without host access on replay."""
        safe_request = _redact_value(
            request,
            redact_sensitive=self.redact_sensitive,
            sensitive=sensitive,
        )
        if self.mode == "record":
            try:
                result = producer()
            except Exception as exc:
                outcome: dict[str, object] = {
                    "status": "error",
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                }
                payload = {
                    "request": safe_request,
                    "outcome": _redact_value(
                        outcome,
                        redact_sensitive=self.redact_sensitive,
                        sensitive=sensitive,
                    ),
                }
                self._append(kind, payload)
                raise
            outcome = {
                "status": "ok",
                "value": _redact_value(
                    result,
                    redact_sensitive=self.redact_sensitive,
                    sensitive=sensitive,
                ),
            }
            self._append(kind, {"request": safe_request, "outcome": outcome})
            return result

        event = self._next(kind)
        payload = event["payload"]
        if not isinstance(payload, dict) or not isinstance(payload.get("outcome"), dict):
            self._fail(
                TraceIntegrityError(
                    f"Effect event #{event['sequence']} has an invalid payload."
                )
            )
        recorded_request = payload.get("request")
        recorded_outcome = payload["outcome"]
        if (
            _contains_redaction(recorded_request)
            or _contains_redaction(safe_request)
            or _contains_redaction(recorded_outcome)
        ):
            self._fail(
                TraceRedactedDataError(
                    f"Effect event #{event['sequence']} ({kind}) contains redacted "
                    "request or result data and cannot be replayed."
                )
            )
        if _canonical_bytes(recorded_request) != _canonical_bytes(safe_request):
            self._fail(
                ReplayDivergenceError(
                    int(event["sequence"]),
                    f"request mismatch for external effect {kind!r}.",
                    expected=recorded_request,
                    actual=safe_request,
                )
            )
        if recorded_outcome.get("status") == "error":
            _raise_recorded_error(recorded_outcome.get("error"))
        if recorded_outcome.get("status") != "ok" or "value" not in recorded_outcome:
            self._fail(
                TraceIntegrityError(
                    f"Effect event #{event['sequence']} has an unknown outcome."
                )
            )
        return _decode_value(recorded_outcome["value"])

    def external_effect(
        self,
        kind: str,
        request: object,
        producer: Callable[[], object],
        *,
        sensitive: bool = False,
    ) -> object:
        """Host-embedding hook for input, random, clock, network, or custom effects."""
        if not isinstance(kind, str) or not (
            kind.startswith("host.")
            or kind in {"input", "random", "clock", "network"}
        ):
            raise ValueError(
                "External effect kind must be input, random, clock, network, or host.*."
            )
        return self.exchange(f"effect.{kind}", request, producer, sensitive=sensitive)

    def finish(self, status: str, diagnostic: Mapping[str, object] | None = None) -> None:
        if self._finished:
            raise TraceError("Trace session has already been finalized.")
        if status not in {"success", "error", "aborted"}:
            raise ValueError("Trace outcome status must be success, error, or aborted.")
        outcome: dict[str, object] = {
            "status": status,
            "diagnostic": _redact_value(
                dict(diagnostic or {}),
                redact_sensitive=self.redact_sensitive,
            ),
        }
        if self.mode == "record":
            self._outcome = outcome
            self._finished = True
            return
        if self._divergence is not None:
            raise self._divergence
        if self._index != len(self._events):
            event = self._events[self._index]
            self._fail(
                ReplayDivergenceError(
                    int(event["sequence"]),
                    f"execution ended before recorded event {event['kind']!r}.",
                    expected=event["kind"],
                    actual="<execution finished>",
                )
            )
        expected_outcome = self._expected_outcome or {}
        if _contains_redaction(expected_outcome) or _contains_redaction(outcome):
            self._fail(
                TraceRedactedDataError(
                    "The trace outcome contains redacted diagnostic data and cannot be compared."
                )
            )
        if _canonical_bytes(expected_outcome) != _canonical_bytes(outcome):
            self._fail(
                ReplayDivergenceError(
                    len(self._events) + 1,
                    "program termination status or diagnostic differs from the recorded outcome.",
                    expected=expected_outcome,
                    actual=outcome,
                )
            )
        self._finished = True

    def to_document(self) -> dict[str, object]:
        if self.mode != "record" or not self._finished or self._outcome is None:
            raise TraceError("Only a finalized recording can be serialized.")
        root: dict[str, object] = {
            "format": TRACE_FORMAT,
            "trace_version": TRACE_VERSION,
            "identity": self.identity,
            "program": self.program,
            "events": self._events,
            "outcome": self._outcome,
        }
        document = {**root, "checksum": _digest(root)}
        self.verify_document(document)
        return document

    def write(self, path: str | Path, *, compact: bool = False) -> None:
        if type(compact) is not bool:
            raise ValueError("compact must be a boolean.")
        target = Path(path)
        document = self.to_document()
        formatting = {"separators": (",", ":")} if compact else {"indent": 2}
        rendered = json.dumps(
            document,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            **formatting,
        ) + "\n"
        if len(rendered.encode("utf-8")) > MAX_TRACE_BYTES:
            raise TraceIntegrityError(
                f"Trace exceeds the maximum serialized size of {MAX_TRACE_BYTES} bytes."
            )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(rendered, encoding="utf-8", newline="\n")
        except OSError as exc:
            raise TraceIntegrityError(f"Could not write trace {target}: {exc}") from exc
