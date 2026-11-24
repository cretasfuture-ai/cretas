"""Single capability boundary for the shared assistant (no HTTP or DB entry)."""
from dataclasses import dataclass, field, replace

from .assemble import decide_plan
from .decide import (
    Ambiguous, Decisions, DecisionTransport, Gates, JsonTransport, KINDS, TableOption,
    _configured_decision,
)
from .entity_scan import scan
from .executor import Result, execute
from .plan import Plan
from .plan_validate import PlanError
from .render import render
from .resources import WORDS, outcome_message
from .schema_card import SchemaCache, build_card, dates


@dataclass(frozen=True)
class Factory:
    id: str
    confidential: bool
    gates: Gates
    json_slots: frozenset[str] = frozenset()
    json_transport: JsonTransport | None = field(default=None, repr=False)
    decision_transport: DecisionTransport = field(default=_configured_decision, repr=False)


@dataclass(frozen=True)
class Upload:
    id: str
    factory_id: str
    name: str
    version: str
    frame: object = field(repr=False)
    field_meta: tuple = field(default=(), repr=False)
    cache: SchemaCache | None = field(default=None, repr=False)
    grain: str = "row"

    def schema(self):
        if self.cache is not None:
            return self.cache.get(self.factory_id, self.id, self.version, self.frame, self.field_meta, grain=self.grain)
        return build_card(self.frame, self.field_meta, version=self.version, grain=self.grain)


@dataclass(frozen=True)
class Outcome:
    status: str
    reason: str = ""
    choices: tuple = ()
    upload_id: str | None = None
    result: Result | None = None
    response: dict | None = None
    message: str = ""


def _table_option(source, confidential):
    card = source.schema()
    protected = set()
    if confidential:
        for column in card.columns:
            series = source.frame[column.name]
            if column.role != "dimension":
                protected.update(str(value).strip() for value in series.dropna())
            if column.role == "time":
                protected.update(day.isoformat() for day in dates(series).dropna())
    return TableOption(source.id, source.name, card, tuple(sorted(protected)))


async def answer_upload(factory, sources, question, history, locale, *, selected_table=None, question_type=None):
    """Use preselected slots when supplied. The caller owns global intent routing."""
    sources = tuple(sources)
    uploads = {s.id: s for s in sources}

    def stop(status, code):
        return Outcome(status, code, message=outcome_message(locale, status, code))

    if (not uploads or len(uploads) != len(sources) or not factory.id or
            any(s.factory_id != factory.id for s in sources)):
        return stop("refuse", "invalid_uploads")
    if (locale not in WORDS or (question_type is not None and question_type not in KINDS)
            or any(not s.id or s.id in {"none", "ask"} for s in sources)):
        return stop("refuse", "invalid_request")
    if selected_table is not None and selected_table not in uploads:
        return stop("refuse", "invalid_uploads")
    try:
        try:
            tables = tuple(_table_option(s, factory.confidential) for s in sources)
        except ValueError:
            return stop("refuse", "invalid_schema")
        table = next((t for t in tables if t.id == selected_table), tables[0])
        scans = {t.id: scan(question, t.card, locale=locale) for t in tables}
        evidence = scans[table.id] if selected_table is not None else tuple(
            replace(entity, id=f"E{i}") for i, entity in enumerate(
                dict.fromkeys(e for found in scans.values() for e in found), 1))
        prior = (history,) if isinstance(history, Plan) else tuple(history or ())
        d = Decisions(table.card, question, evidence, factory.gates, factory.confidential, tables,
                      factory.json_slots, factory.json_transport, prior, factory.decision_transport, locale,
                      tuple(e for found in scans.values() for e in found))
        if selected_table is None:
            selected, = (await d.select("table")).value
            if selected == "ask":
                raise Ambiguous("table", tuple(uploads))
            if selected == "none":
                raise PlanError("no matching upload", code="no_upload")
            table = next(t for t in tables if t.id == selected)
        d = replace(d, card=table.card, entities=scans[table.id])
        plan = await decide_plan(d, kind=question_type)
        result = execute(uploads[table.id].frame, table.card, plan, d.entities, question=question)
        return Outcome("result", upload_id=table.id, result=result, response=render(result, locale))
    except Ambiguous as exc:
        return stop("clarify", exc.slot)
    except PlanError as exc:
        return stop("refuse", exc.code)
