"""Per-worker admission and per-endpoint circuit breaking for Decisions."""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Optional

from prometheus_client import Counter

# Keep the two lanes within the former 20-connection shared pool's limit.
DECISIONS_MAX_INFLIGHT = {"decision_choice": 16, "decision_predicate": 4}
DECISIONS_POOL_WAIT_SECONDS = 0.05
DECISIONS_COOLDOWN_SECONDS = 5.0
DECISIONS_FAILURE_THRESHOLD = 2

_OUTCOMES = Counter(
    "llm_decision_requests_total",
    "Decisions outcomes in this worker, including calls skipped before network I/O",
    ["slot", "outcome", "worker"],
)


def record_decision_outcome(slot: str, outcome: str) -> None:
    # Scrapes at the shared Python port can land on different workers.
    _OUTCOMES.labels(slot=slot, outcome=outcome, worker=str(os.getpid())).inc()


@dataclass
class _Circuit:
    failures: int = 0
    retry_at: Optional[float] = None
    probing: bool = False
    generation: int = 0


@dataclass(frozen=True)
class _Admission:
    slot: str
    circuit: _Circuit
    generation: int


class DecisionsGuard:
    """State transitions run without an await on the worker's event loop."""

    def __init__(self) -> None:
        self._inflight = dict.fromkeys(DECISIONS_MAX_INFLIGHT, 0)
        self._circuits: dict[tuple[str, str], _Circuit] = {}

    def admit(self, endpoint: tuple[str, str], slot: str) -> tuple[Optional[_Admission], str]:
        circuit = self._circuits.setdefault(endpoint, _Circuit())
        if circuit.retry_at is not None and (circuit.probing or time.monotonic() < circuit.retry_at):
            return None, "cb_open"
        if self._inflight[slot] >= DECISIONS_MAX_INFLIGHT[slot]:
            return None, "busy"
        self._inflight[slot] += 1
        circuit.probing = circuit.retry_at is not None
        return _Admission(slot, circuit, circuit.generation), ""

    def finish(self, admission: _Admission, *, healthy: Optional[bool]) -> None:
        self._inflight[admission.slot] -= 1
        circuit = admission.circuit
        # Work admitted before the circuit opened must not extend or close the new circuit.
        if admission.generation != circuit.generation:
            return
        was_probe, circuit.probing = circuit.probing, False
        if healthy is None:
            # Cancellation, pool saturation and local rejection say nothing about the supplier.
            return
        if healthy:
            circuit.failures = 0
            circuit.retry_at = None
            return
        circuit.failures += 1
        if was_probe or circuit.failures >= DECISIONS_FAILURE_THRESHOLD:
            circuit.retry_at = time.monotonic() + DECISIONS_COOLDOWN_SECONDS
            circuit.generation += 1
