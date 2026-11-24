"""Authenticated request context shared by routing, caches, usage and evidence."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

Pair = tuple[str, str]


@dataclass(frozen=True)
class LevelRoute:
    version: str
    location: str
    decision: tuple[Pair, ...]
    generation: tuple[Pair, ...]


@dataclass
class LevelTurn:
    id: UUID
    factory: str
    scene: str
    requested: str | None
    selected: str
    actual: str
    reason: str
    route: LevelRoute | None = None
    baseline_namespace: bool = False
    no_capture: bool = False
    cache_hit: bool = False
    failed: bool = False

    def evidence(self) -> dict:
        return {
            "turnId": str(self.id), "scene": self.scene, "requestedLevel": self.requested,
            "selectedLevel": self.selected, "actualLevel": self.actual,
            "chainVersion": self.route.version if self.route else "legacy",
            "location": self.route.location if self.route else None, "reason": self.reason,
        }


current_level_turn: ContextVar[LevelTurn | None] = ContextVar("current_level_turn", default=None)
_decision_phase: ContextVar[bool] = ContextVar("ai_level_decision_phase", default=False)


def level_evidence() -> dict | None:
    turn = current_level_turn.get()
    return turn.evidence() if turn else None


def active_route() -> LevelRoute | None:
    turn = current_level_turn.get()
    return turn.route if turn else None


def configured_chain(slot: str) -> tuple[Pair, ...] | None:
    route = active_route()
    if route is None:
        return None
    if slot == "decision" or _decision_phase.get():
        return route.decision
    return None if slot in {"vl", "warehouse_vl"} else route.generation


def cache_identity() -> tuple[str, str, str] | None:
    turn = current_level_turn.get()
    if turn and turn.route:
        return (turn.factory, turn.actual, turn.route.version)
    if turn and turn.baseline_namespace:
        return (turn.factory, "basic", "legacy")
    return None


def note_cache_hit() -> None:
    turn = current_level_turn.get()
    if turn:
        turn.cache_hit = True


@contextmanager
def decision_phase():
    token = _decision_phase.set(True)
    try:
        yield
    finally:
        _decision_phase.reset(token)
