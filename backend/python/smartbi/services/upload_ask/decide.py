"""Closed decision slots. Only WireRequest crosses the provider boundary."""
import json
from dataclasses import dataclass, field
from typing import Awaitable, Callable, get_args

from .egress import Mask, Position, RedactionError, WireText, compose, fixed
from .normalization import canonical
from .plan import Agg, Denominator, Per, Plan
from .plan_validate import PlanError
from .schema_card import physical_unit


class Unavailable(PlanError):
    def __init__(self, message="decision provider unavailable"):
        super().__init__(message, code="decision_unavailable")


class Ambiguous(PlanError):
    def __init__(self, slot, options):
        self.slot, self.options = slot, options
        super().__init__(f"clarify {slot}")


@dataclass(frozen=True)
class Gates:
    minimum: float
    margin: float
    ask: float
    complete: float

    def __post_init__(self):
        if not all(0 <= v <= 1 for v in (self.minimum, self.margin, self.ask, self.complete)):
            raise ValueError("invalid decision thresholds")


@dataclass(frozen=True)
class Option:
    value: tuple
    label: str
    template: str | None = None
    private_parts: tuple[str, ...] = ()
    public: bool = False

    @classmethod
    def described(cls, value, template, *parts):
        return cls(value, template.format(*parts), template, parts)


@dataclass(frozen=True)
class Pick:
    value: tuple | bool
    p: float | None


@dataclass(frozen=True)
class WireRequest:
    prompt: str
    choices: tuple[tuple[str, str], ...]
    predicate: bool
    slot: str


@dataclass(frozen=True)
class TableOption:
    id: str
    name: str
    card: object
    protected: tuple[str, ...] = field(default=(), repr=False)


# A JSON transport returns one offered option ID or a boolean, never a generated column/value.
JsonTransport = Callable[[WireRequest], Awaitable[str | bool]]
DecisionTransport = Callable[[WireRequest], Awaitable[dict[str, float] | float]]


async def _configured_decision(req):
    from common.llm_router import call_decision_choice, call_decision_predicate

    if req.predicate:
        return await call_decision_predicate("按给出的规则判断。", req.prompt, name="slot")
    return await call_decision_choice([{"role": "user", "content": req.prompt}], list(req.choices), name="slot")


async def _try_transport(transport, request):
    try:
        return await transport(request)
    except Exception:
        # A transport exception can encapsulate a request body. Do not attach it
        # to an error object exported by the capability.
        return None


def _plan_context(plan, wire, *, history=False):
    return {
        "kind": fixed(plan.kind),
        "measures": [[wire(m.col, exact=True), fixed(m.agg), fixed(m.per),
                      [wire(c, exact=True) for c in m.num], [wire(c, exact=True) for c in m.den]]
                     for m in plan.measures],
        "group_by": [[wire(g.col, exact=True) if g.col else None, fixed(g.grain) if g.grain else None]
                     for g in plan.group_by],
        "time": [wire(plan.time.col, exact=True), [] if history else list(map(fixed, plan.time.ent))]
                if plan.time else None,
        "filters": [[wire(f.col, exact=True), fixed(f.op), wire(f.candidate, exact=True) if f.candidate else None,
                     None if history else wire(f.quote), [] if history else list(map(fixed, f.ent))] for f in plan.filters],
        "share": [fixed(plan.share.denominator), wire(plan.share.base_col, exact=True) if plan.share.base_col else None]
                 if plan.share else None,
        "rejected": [] if history else [[wire(r.quote), fixed(r.why), list(map(fixed, r.ent))] for r in plan.rejected],
        "claims": [] if history else [[wire(c.col, exact=True), fixed(c.kind), list(map(fixed, c.ent))] for c in plan.claims],
    }


RULES = {
    "table": "选择用户指的上传表。",
    "kind": "选择用户要的回答形状。",
    "measure": "选择主指标或明细列。不能唯一决定请指出。",
    "include": "用户也要求这个指标吗？",
    "agg": "选择统计量。用户说不要 X 要 Y 时选 Y。",
    "per": "选择观察单位；日均的观察单位为每天。",
    "group": "选择分组键。",
    "entity": "这段实体在问句中承担什么角色？",
    "fuzzy": "选择这段原话实际指的表内取值。",
    "share": "有占比要求时选择分母范围。",
    "share_base": "分母用同一指标还是另外一列合计？",
    "order": "选择极值排序方向。",
    "revised": "用户是否否定了一个原先的说法？",
    "ask": "当前信息不足、歧义或多子句无法唯一回答，需要反问吗？",
    "complete": "口径句是否覆盖用户全部肯定与否定条件且没有增加限制？",
}
KINDS = {"scalar": "算一个数", "grouped": "分组汇总", "ranking": "排名找极值", "detail": "列明细",
         "analysis": "要解读", "unrelated": "不是问这张表"}
AGGS = dict(zip(get_args(Agg), ("合计", "平均", "最低", "最高", "计数", "去重计数", "比率")))
GRAINS = {"row": "每行", "day": "每日", "week": "每周", "month": "每月"}
DENOMS = {"none": "不求占比", **dict(zip(get_args(Denominator), ("全表", "同筛选范围", "上级分组")))}


def _enum(mapping):
    return tuple(Option((key,), label, public=True) for key, label in mapping.items())


def named(value, *parts, template="{}"):
    return Option.described(value, template, *parts)


def options(slot, card, *, entity=None, tables=(), detail=False):
    dims = [c.name for c in card.columns if c.role == "dimension"]
    measures = [c.name for c in card.columns if c.role in {"measure", "rate"}]
    if slot == "table":
        return tuple(named((t.id,), t.name, *t.card.fields,
                           template="{} (" + ", ".join("{}" for _ in t.card.fields) + ")")
                     for t in tables) + _enum({"none": "都不是", "ask": "需要问"})
    if slot == "kind":
        return _enum(KINDS)
    if slot == "measure":
        return tuple(named(("col", n), n) for n in (card.fields if detail else measures)) + _enum({"missing": "表里没有", "ambiguous": "两个都说得通"})
    if slot == "agg":
        return _enum(AGGS)
    if slot == "per":
        return _enum({g: GRAINS[g] for g in get_args(Per)})
    if slot == "group":
        return (_enum({"none": "不分组"}) + tuple(named(("col", n), n) for n in dims) +
                tuple(Option(("grain", g), GRAINS[g]) for g in ("day", "week", "month")))
    if slot == "share":
        return _enum(DENOMS)
    if slot == "order":
        return _enum({"asc": "最低", "desc": "最高"})
    if slot == "fuzzy":
        def preference(v):
            if canonical(entity.value) == canonical(v):
                return 0, "档案完全一致"
            if canonical(v).startswith(canonical(entity.value)):
                return 1, "可能的简称"
            return 2, "部分重叠"

        ordered = sorted(entity.candidates, key=lambda pair: preference(pair[1])[0])
        return tuple(named(("value", c, v), c, v, template="{} = {} (" + preference(v)[1] + ")") for c, v in ordered) + _enum(
            {"none": "都不是", "absent": "档案或表里没有这个名字"})
    if slot != "entity" or entity is None:
        raise ValueError("invalid slot")
    result = list(_enum({"negated_alternative": "被否定的说法", "table_reference": "只是指代这张表"}))
    if entity.candidates or entity.kind in {"code", "literal", "value", "partial"}:
        result.extend(_enum({"not_candidate": "都不是，这段不是独立条件", "absent": "档案或表里没有这个名字"}))
    if entity.kind == "column":
        result.append(named(("field", entity.value), entity.value, template="指代计划中的列 {}"))
    if entity.kind == "date":
        result.extend(named(("time", c.name), c.name, template="{} 时间范围") for c in card.columns if c.role == "time")
    elif entity.kind == "number":
        for n in measures:
            for op, label in {"gt": ">", "ge": "≥", "lt": "<", "le": "≤", "claim": "判断阈值"}.items():
                result.append(named((op, n), n, template="{} " + label))
    elif entity.kind != "column" or entity.candidates:
        columns = list(dict.fromkeys(c for c, _ in entity.candidates)) or dims
        for n in columns:
            result.extend((named(("eq", n), n, template="{} 筛选等于"), named(("ne", n), n, template="{} 筛选排除")))
    return tuple(result)


@dataclass
class Decisions:
    card: object = field(repr=False)
    question: str = field(repr=False)
    entities: tuple = field(repr=False)
    gates: Gates
    confidential: bool
    tables: tuple[TableOption, ...] = field(default=(), repr=False)
    json_slots: frozenset[str] = frozenset()
    json_transport: JsonTransport | None = field(default=None, repr=False)
    history: tuple[str | Plan, ...] = field(default=(), repr=False)
    decision_transport: DecisionTransport = field(default=_configured_decision, repr=False)
    locale: str = "en-US"
    protected_entities: tuple = field(default=(), repr=False)

    def __post_init__(self):
        if type(self.confidential) is not bool:
            raise Unavailable("factory privacy policy required")

    def request(self, slot, choices, context):
        mask = None
        previous = self.history[-1] if self.history else None
        if self.confidential:
            secrets = [value for card in (self.card, *(t.card for t in self.tables))
                       for c in card.columns for value in (c.name, *c.values)]
            for table in self.tables:
                secrets.extend((table.name, *table.protected))
            for e in (*self.protected_entities, *self.entities):
                if e.kind in {"partial", "literal", "code"}:
                    secrets.append(str(e.value))
                elif e.kind == "date":
                    if e.value and e.value[0] == e.value[1]:
                        secrets.append(e.value[0].isoformat())
                    else:
                        secrets.append(e.quote)
                elif e.kind == "number" and e.value is not None:
                    secrets.append(str(e.value))
            if isinstance(previous, Plan):
                _plan_context(previous, lambda value, **_: secrets.append(value), history=True)
            mask = Mask(secrets, self.locale)

        def wire(value, *, exact=False):
            return mask.apply(value, exact=exact) if mask else WireText(value)

        def context_value(value):
            if isinstance(value, Plan):
                return _plan_context(value, wire)
            if isinstance(value, dict):
                return [[wire(str(key)), context_value(item)] for key, item in value.items()]
            if isinstance(value, (tuple, list)):
                return [context_value(item) for item in value]
            if value is None or type(value) is bool:
                return value
            return wire(str(value))

        history = ([_plan_context(previous, wire, history=True)] if isinstance(previous, Plan) else [])
        if not self.confidential:
            history = [wire(h) if isinstance(h, str) else _plan_context(h, wire, history=True)
                       for h in self.history if isinstance(h, (str, Plan))]
        boundaries = {p for e in (*self.protected_entities, *self.entities) for p in (e.start, e.end)}
        question = mask.apply(self.question, boundaries=boundaries) if mask else wire(self.question)
        columns = [[wire(c.name, exact=True), fixed(c.role),
                    fixed(c.unit) if physical_unit(c.unit) else wire(c.unit, exact=True), c.additive,
                    [wire(cn, exact=True) for cn in c.num], [wire(cn, exact=True) for cn in c.den]]
                   for c in self.card.columns]
        entities = []
        for e in self.entities:
            start, end = question.span(e.start, e.end)
            entities.append([fixed(e.id), fixed(e.kind), Position(start), Position(end), question.slice(start, end),
                             [[wire(col, exact=True), wire(val, exact=True)] for col, val in e.candidates]])
        context_wire = fixed(context) if slot in {"entity", "fuzzy"} and any(
            context == e.id for e in self.entities) else context_value(context)
        payload = {"history": history, "question": question, "columns": columns,
                   "entities": entities, "context": context_wire}
        offered = []
        for i, option in enumerate(choices):
            if option.template:
                label = compose(option.template, [wire(p, exact=True) for p in option.private_parts])
            else:
                label = fixed(option.label) if option.public else wire(option.label, exact=True)
            offered.append((fixed(f"o{i}"), label))
        # Verify the serialized prompt and all option descriptions together at
        # the boundary shared by native and JSON transports.
        serialized = None
        try:
            serialized = (mask or Mask((), self.locale)).encode([payload, offered])
        except RedactionError:
            pass
        if serialized is None:
            raise Unavailable("protected values remain")
        clean, clean_offered = json.loads(serialized)
        prompt = RULES[slot] + "\n" + json.dumps(clean, ensure_ascii=False)
        return WireRequest(prompt, tuple(tuple(pair) for pair in clean_offered), not choices, slot)

    async def select(self, slot, choices=None, *, context=""):
        predicate = slot in {"include", "ask", "revised", "complete"}
        if choices is None:
            choices = () if predicate else options(slot, self.card, tables=self.tables)
        if not predicate and not choices:
            raise Unavailable("no enumerated choices")
        req = self.request(slot, choices, context)
        ids = {k: o for (k, _), o in zip(req.choices, choices)}
        if slot not in self.json_slots:
            try:
                answer = await _try_transport(self.decision_transport, req)
                if predicate:
                    p = answer
                    if type(p) not in {int, float} or not 0 <= p <= 1:
                        raise Unavailable("invalid predicate probability")
                    threshold = {"ask": self.gates.ask, "complete": self.gates.complete}.get(slot, self.gates.minimum)
                    if slot in {"include", "revised"} and max(p, 1-p) < threshold:
                        raise Ambiguous(slot, (True, False))
                    return Pick(p >= (0.5 if slot in {"include", "revised"} else threshold), p)
                probs = answer
                if not isinstance(probs, dict) or set(probs) != set(ids) or any(
                    type(p) not in {int, float} or not 0 <= p <= 1 for p in probs.values()
                ):
                    raise Unavailable("incomplete distribution")
                ranked = sorted(ids, key=probs.__getitem__, reverse=True)
                first = ranked[0]
                second = probs[ranked[1]] if len(ranked) > 1 else 0
                close_name_choices = slot in {"entity", "fuzzy"} and probs[first] - second < self.gates.margin
                if len(ranked) > 1 and (probs[first] == second or close_name_choices or
                        (probs[first] < self.gates.minimum and probs[first]-second < self.gates.margin)):
                    raise Ambiguous(slot, tuple(ids[k].value for k in ranked[:2]))
                return Pick(ids[first].value, probs[first])
            except Ambiguous:
                raise
            except Unavailable:
                pass
        if self.json_transport is None:
            raise Unavailable("JSON provider unavailable")
        if slot not in self.json_slots and self.confidential:
            req = self.request(slot, choices, context)
        value = await _try_transport(self.json_transport, req)
        if predicate and type(value) is bool:
            return Pick(value, None)
        if not predicate and isinstance(value, str) and value in ids:
            return Pick(ids[value].value, None)
        raise Unavailable("invalid JSON decision")
