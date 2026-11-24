"""Store and resolve the platform catalog and each factory's opt-in policy."""
import asyncio
from dataclasses import dataclass
import hashlib
import json
import logging
import re
from typing import Annotated, Literal
from uuid import UUID, uuid4, uuid5

from asyncpg import UndefinedTableError
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from starlette.datastructures import Headers

from common import factory_secrecy
from common.ai_level_context import LevelRoute, LevelTurn, current_level_turn
from smartbi.config import get_pg_pool

logger = logging.getLogger(__name__)
Scene = Literal["decision", "upload", "chart", "synthesis"]
SCENES = {"decision", "upload", "chart", "synthesis"}
LEVEL_PATTERN = r"^[a-z][a-z0-9_-]{0,31}$"
LevelId = Annotated[str, StringConstraints(pattern=LEVEL_PATTERN)]
Pair = tuple[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")],
             Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_./:@-]{0,127}$")]]
TURN_NAMESPACE = UUID("75c5937c-8636-4d28-a626-578bdf125949")
ROUTES = {
    "/api/ai/intent/match": "decision",
    "/api/chat/general-analysis": "upload",
    "/api/chat/general-analysis-stream": "upload",
    "/api/smartbi/chart-insight": "chart",
    "/api/smartbi/financial-dashboard/factory-analysis": "chart",
    "/api/smartbi/synthesis/comprehensive": "synthesis",
    "/api/smartbi/synthesis/comprehensive-stream": "synthesis",
}


class RouteConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern=r"^[A-Za-z0-9._-]{1,32}$")
    location: str = Field(min_length=1, max_length=256)
    decision: list[Pair] = Field(max_length=8)
    generation: list[Pair] = Field(max_length=8)

    @model_validator(mode="after")
    def unique_candidates(self):
        if len(set(self.decision)) != len(self.decision) or len(set(self.generation)) != len(self.generation):
            raise ValueError("a chain must not repeat a provider/model pair")
        return self

    def runtime(self) -> LevelRoute:
        # Include the effective parameters so a reused label never reads a stale result.
        raw = json.dumps(self.model_dump(), sort_keys=True, ensure_ascii=True)
        version = f"{self.version}:{hashlib.sha256(raw.encode()).hexdigest()[:24]}"
        return LevelRoute(version, self.location, tuple(self.decision), tuple(self.generation))


class LevelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: LevelId
    order: int = Field(ge=1, le=32767)
    customer_name: str = Field(min_length=1, max_length=100)
    status: Literal["draft", "shadow", "on"]
    scenes: dict[Scene, RouteConfig]

    @model_validator(mode="after")
    def check_routes(self):
        if self.id == "legacy":
            raise ValueError("legacy is reserved")
        if self.status != "draft" and (
            set(self.scenes) != SCENES
            or any(not r.decision or not r.generation or not r.location.strip() for r in self.scenes.values())
        ):
            raise ValueError("each scene requires both chains and a location")
        return self


class Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid")
    levels: list[LevelConfig] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def check_unique(self):
        if len({level.id for level in self.levels}) != len(self.levels):
            raise ValueError("duplicate level ID")
        if len({level.order for level in self.levels}) != len(self.levels):
            raise ValueError("duplicate level order")
        return self


class FactoryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_level: LevelId
    default_level: LevelId


class FactoryDefault(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_level: LevelId


def validate_policy(catalog: Catalog, policy: FactoryPolicy) -> None:
    levels = {level.id: level for level in catalog.levels}
    maximum = levels.get(policy.max_level)
    default = levels.get(policy.default_level)
    if not maximum or not default or default.order > maximum.order:
        raise ValueError("default level must exist and be within the factory ceiling")
    if default.status == "draft":
        raise ValueError("factory default must be shadow or on")


@dataclass(frozen=True)
class FactoryCatalog:
    catalog: Catalog
    policy: FactoryPolicy


async def load_factory_catalog(factory: str) -> FactoryCatalog | None:
    pool = await get_pg_pool()
    if pool is None:
        raise RuntimeError("AI level configuration database unavailable")
    async with pool.acquire(timeout=1.0) as connection:
        row = await connection.fetchrow(
            """SELECT p.max_level, p.default_level, c.config
               FROM smart_bi_ai_level_factory p CROSS JOIN smart_bi_ai_level_catalog c
               WHERE p.factory_id = $1 AND c.singleton""",
            factory, timeout=1.0,
        )
    if not row:
        return None
    catalog = Catalog.model_validate_json(row["config"])
    policy = FactoryPolicy(max_level=row["max_level"], default_level=row["default_level"])
    validate_policy(catalog, policy)
    return FactoryCatalog(catalog, policy)


async def secrecy_required(factory: str) -> bool:
    # No cached policy result may authorize a new chain after a setting changes.
    try:
        stored = await asyncio.wait_for(factory_secrecy._read(factory), timeout=factory_secrecy.READ_TIMEOUT_S)
        return any(factory_secrecy.resolve(stored, item) for item in (
            factory_secrecy.PROCESS_SECRET, factory_secrecy.CUSTOMER_HELD, factory_secrecy.EGRESS_REDACTION,
        ))
    except Exception:
        return True


def resolve_level(
    catalog: Catalog, policy: FactoryPolicy, scene: Scene, requested: str | None,
    *, protected: bool, personal_preference: LevelId | None = None,
) -> tuple[str, str, str, LevelRoute | None]:
    levels = {level.id: level for level in catalog.levels}
    default = levels[policy.default_level]
    maximum = levels[policy.max_level]
    preference = requested if requested is not None else personal_preference
    selected = levels.get(preference) if preference is not None else default
    reason = "requested" if preference is not None else "factory_default"
    if selected is None or selected.order > maximum.order or selected.status == "draft":
        selected, reason = default, "invalid_level"
    if protected:
        return selected.id, "legacy", "secrecy", None
    if selected.status == "shadow":
        return selected.id, "legacy", "shadow" if reason != "invalid_level" else reason, None
    return selected.id, selected.id, reason, selected.scenes[scene].runtime()


def turn_id(factory: str, user: str, scene: Scene, supplied: str | None) -> UUID:
    try:
        client_id = UUID(supplied) if supplied and len(supplied) <= 36 else None
    except ValueError:
        client_id = None
    return uuid5(TURN_NAMESPACE, f"{factory}/{user}/{scene}/{client_id}") if client_id else uuid4()


def failed_event(body: bytes) -> bool:
    if body.startswith(b"event: error\n"):
        return True
    if not body.startswith((b"event: done\n", b"event: final\n")):
        return False
    try:
        payload = json.loads(body.partition(b"\ndata:")[2])
    except (ValueError, UnicodeError):
        return False
    return isinstance(payload, dict) and (payload.get("success") is False or payload.get("incomplete") is True)


class AILevelMiddleware:
    """Runs inside JWTAuthMiddleware, including while the ASGI stream is consumed."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        scene = ROUTES.get(scope.get("path"))
        state = scope.get("state", {})
        factory, user = state.get("factory_id"), state.get("user_id")
        if (scope["type"] != "http" or scope.get("method") != "POST" or not scene
                or not factory or factory == "PLATFORM" or not user
                or state.get("auth_method") not in {"jwt", "internal"}):
            return await self.app(scope, receive, send)

        unavailable = False
        try:
            assignment = await asyncio.wait_for(load_factory_catalog(factory), timeout=1.5)
        except UndefinedTableError:
            # Java/Python rolling startup before the migration: no enrollment exists.
            return await self.app(scope, receive, send)
        except Exception as error:
            logger.warning("AI level config unavailable: %s", type(error).__name__)
            assignment = None
            unavailable = True
        if assignment is None and not unavailable:
            return await self.app(scope, receive, send)

        headers = Headers(scope=scope)
        raw = headers.get("x-ai-level")
        requested = raw if raw and re.fullmatch(LEVEL_PATTERN, raw) else "!invalid" if raw else None
        protected = unavailable or await secrecy_required(factory)
        if assignment is None:
            selected, actual, reason, route = "legacy", "legacy", "config_unavailable", None
        else:
            selected, actual, reason, route = resolve_level(
                assignment.catalog, assignment.policy, scene, requested, protected=protected,
            )
        turn = LevelTurn(turn_id(factory, str(user), scene, headers.get("x-ai-turn-id")),
                         factory, scene, requested, selected, actual, reason, route,
                         protected=protected, no_capture=headers.get("x-no-training-capture") == "1")
        if selected != requested and requested is not None:
            logger.info("AI level selection rejected factory=%s turn=%s", factory, turn.id)
        token = current_level_turn.set(turn)
        status = 500

        async def observe(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and failed_event(message.get("body", b"")):
                turn.failed = True
            await send(message)

        try:
            return await self.app(scope, receive, observe)
        except BaseException:
            turn.failed = True
            raise
        finally:
            try:
                from common.llm_metrics import record_level_turn
                record_level_turn(turn, status)
            except Exception:
                logger.warning("AI level turn metering unavailable")
            finally:
                current_level_turn.reset(token)
