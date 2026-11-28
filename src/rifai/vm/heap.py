"""Reachability tracking for mutable objects owned by a Rifa'i VM execution."""

from __future__ import annotations

from collections.abc import Iterable

from rifai.vm.runtime import ArrayValue, EnumValue, HeapStatistics, RuntimeValue, StructValue


class ManagedHeap:
    """Track VM compound objects and release unreachable heap roots at safe points.

    Rifa'i's reference implementation is hosted by Python. This manager provides
    VM-level reachability, allocation accounting, and bounded collection points;
    physical object storage and cycle reclamation are delegated to the host
    runtime's garbage collector. The same root/edge contract is intended for a
    future native backend.
    """

    def __init__(self, *, threshold: int = 512, enabled: bool = True) -> None:
        if type(threshold) is not int or threshold < 1:
            raise ValueError("heap collection threshold must be a positive integer.")
        if type(enabled) is not bool:
            raise ValueError("heap collection enabled flag must be a boolean.")
        self.threshold = threshold
        self.enabled = enabled
        self._objects: dict[int, ArrayValue | StructValue] = {}
        self._allocations = 0
        self._collections = 0
        self._reclaimed = 0
        self._peak = 0

    @staticmethod
    def _children(value: RuntimeValue) -> tuple[RuntimeValue, ...]:
        if isinstance(value, ArrayValue):
            return tuple(value.items)
        if isinstance(value, StructValue):
            return tuple(value.fields.values())
        if isinstance(value, EnumValue):
            return tuple(value.payloads)
        return ()

    def _reachable_ids(self, roots: Iterable[RuntimeValue]) -> set[int]:
        marked: set[int] = set()
        pending = list(roots)
        while pending:
            value = pending.pop()
            identity = id(value)
            if identity in marked:
                continue
            if isinstance(value, (ArrayValue, StructValue)):
                marked.add(identity)
                pending.extend(self._children(value))
            elif isinstance(value, EnumValue):
                marked.add(identity)
                pending.extend(self._children(value))
        return marked

    def seed(self, roots: Iterable[RuntimeValue]) -> None:
        """Register pre-existing host values supplied as VM roots."""
        pending = list(roots)
        seen: set[int] = set()
        while pending:
            value = pending.pop()
            identity = id(value)
            if identity in seen:
                continue
            seen.add(identity)
            if isinstance(value, (ArrayValue, StructValue)):
                self._objects[identity] = value
                pending.extend(self._children(value))
            elif isinstance(value, EnumValue):
                pending.extend(self._children(value))
        self._peak = max(self._peak, len(self._objects))

    def track(self, value: RuntimeValue, roots: Iterable[RuntimeValue]) -> None:
        """Record a newly allocated compound object and collect at a safe point."""
        if not isinstance(value, (ArrayValue, StructValue)):
            return
        self._objects[id(value)] = value
        self._allocations += 1
        self._peak = max(self._peak, len(self._objects))
        if self.enabled and len(self._objects) >= self.threshold:
            self.collect(roots)

    def collect(self, roots: Iterable[RuntimeValue]) -> int:
        """Discard tracking references to objects unreachable from VM roots."""
        if not self.enabled:
            return 0
        marked = self._reachable_ids(roots)
        before = len(self._objects)
        self._objects = {
            identity: value
            for identity, value in self._objects.items()
            if identity in marked
        }
        reclaimed = before - len(self._objects)
        self._reclaimed += reclaimed
        self._collections += 1
        return reclaimed

    def statistics(self) -> HeapStatistics:
        """Return an immutable snapshot of this execution's heap counters."""
        return HeapStatistics(
            allocations=self._allocations,
            collections=self._collections,
            reclaimed_objects=self._reclaimed,
            live_objects=len(self._objects),
            peak_tracked_objects=self._peak,
        )
