"""Closed decision slots. Only WireRequest crosses the provider boundary."""
import json
from dataclasses import dataclass, field
from typing import Awaitable, Callable, get_args

from .entity_scan import _width_normalized, literal_matches
from .plan import Agg, Denominator, Per
from .plan_validate import PlanError


class Unavailable(PlanError):
    pass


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


# A JSON transport returns one offered option ID or a boolean, never a generated column/value.
JsonTransport = Callable[[WireRequest], Awaitable[str | bool]]
DecisionTransport = Callable[[WireRequest], Awaitable[dict[str, float] | float]]


async def _configured_decision(req):
    from common.llm_router import call_decision_choice, call_decision_predicate

    if req.predicate:
        return await call_decision_predicate("按给出的规则判断。", req.prompt, name="slot")
    return await call_decision_choice([{"role": "user", "content": req.prompt}], list(req.choices), name="slot")


class _Mask:
    def __init__(self, secrets):
        self.names = {}
        for name in secrets:
            if not name:
                continue
            folded = name.casefold()
            if folded not in self.names:
                self.names[folded] = (name, f"⟦{len(self.names)+1}⟧")
        if any("⟦" in n or "⟧" in n for n in self.names):
            raise Unavailable("placeholder collision")

    def apply(self, text):
        if not self.names:
            return text
        hits = []
        normalized = _width_normalized(text)
        for name, token in self.names.values():
            hits.extend((m.start(), m.end(), token)
                        for m in literal_matches(normalized, _width_normalized(name)))
        parts, pos = [], 0
        for a, b, token in sorted(hits, key=lambda h: (h[0], -h[1])):
            if a >= pos:
                parts.extend((text[pos:a], token))
            elif b > pos:
                parts.append(token)
            pos = max(pos, b)
        return "".join([*parts, text[pos:]])

    def verify(self, text):
        if any(next(literal_matches(text, n), None) for n, _ in self.names.values()):
            raise Unavailable("could not remove protected literals")

    def payload(self, value):
        if isinstance(value, str):
            return self.apply(value)
        if isinstance(value, (list, tuple)):
            return [self.payload(item) for item in value]
        if isinstance(value, dict):
            return {key: self.payload(item) for key, item in value.items()}
        return value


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
    return tuple(Option((key,), label) for key, label in mapping.items())


def options(slot, card, *, entity=None, tables=(), detail=False):
    dims = [c.name for c in card.columns if c.role == "dimension"]
    measures = [c.name for c in card.columns if c.role in {"measure", "rate"}]
    if slot == "table":
        return tuple(Option((t.id,), f"{t.name} ({', '.join(t.card.fields)})") for t in tables) + _enum({"none": "都不是", "ask": "需要问"})
    if slot == "kind":
        return _enum(KINDS)
    if slot == "measure":
        return tuple(Option(("col", n), n) for n in (card.fields if detail else measures)) + _enum({"missing": "表里没有", "ambiguous": "两个都说得通"})
    if slot == "agg":
        return _enum(AGGS)
    if slot == "per":
        return _enum({g: GRAINS[g] for g in get_args(Per)})
    if slot == "group":
        return (_enum({"none": "不分组"}) + tuple(Option(("col", n), n) for n in dims) +
                tuple(Option(("grain", g), GRAINS[g]) for g in ("day", "week", "month")))
    if slot == "share":
        return _enum(DENOMS)
    if slot == "order":
        return _enum({"asc": "最低", "desc": "最高"})
    if slot == "fuzzy":
        def preference(v):
            if str(entity.value).casefold() == v.casefold():
                return 0, "档案完全一致"
            if v.casefold().startswith(str(entity.value).casefold()):
                return 1, "可能的简称"
            return 2, "部分重叠"

        ordered = sorted(entity.candidates, key=lambda pair: preference(pair[1])[0])
        return tuple(Option(("value", c, v), f"{c} = {v} ({preference(v)[1]})") for c, v in ordered) + _enum(
            {"none": "都不是", "absent": "档案或表里没有这个名字"})
    if slot != "entity" or entity is None:
        raise ValueError("invalid slot")
    result = list(_enum({"negated_alternative": "被否定的说法", "table_reference": "只是指代这张表"}))
    if entity.candidates or entity.kind in {"code", "literal", "value", "partial"}:
        result.extend(_enum({"not_candidate": "都不是，这段不是独立条件", "absent": "档案或表里没有这个名字"}))
    if entity.kind == "column":
        result.append(Option(("field", entity.value), "指代计划中的列 " + entity.value))
    if entity.kind == "date":
        result.extend(Option(("time", c.name), c.name + " 时间范围") for c in card.columns if c.role == "time")
    elif entity.kind == "number":
        for n in measures:
            for op, label in {"gt": ">", "ge": "≥", "lt": "<", "le": "≤", "claim": "判断阈值"}.items():
                result.append(Option((op, n), f"{n} {label}"))
    elif entity.kind != "column" or entity.candidates:
        columns = list(dict.fromkeys(c for c, _ in entity.candidates)) or dims
        for n in columns:
            result.extend((Option(("eq", n), n + " 筛选等于"), Option(("ne", n), n + " 筛选排除")))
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
    history: tuple[str, ...] = field(default=(), repr=False)
    decision_transport: DecisionTransport = field(default=_configured_decision, repr=False)

    def __post_init__(self):
        if type(self.confidential) is not bool:
            raise Unavailable("factory privacy policy required")
        secrets = []
        if self.confidential:
            for card in (self.card, *(t.card for t in self.tables)):
                for c in card.columns:
                    secrets.extend((c.name, *c.values))
            secrets.extend(t.name for t in self.tables)
            secrets.extend(str(e.value) for e in self.entities if e.kind in {"partial", "literal", "code"})
        self._mask = _Mask(secrets)

    def request(self, slot, choices, context):
        wire = self._mask.apply
        columns = [[wire(c.name), c.role, wire(c.unit), c.additive,
                    list(map(wire, c.num)), list(map(wire, c.den))] for c in self.card.columns]
        entities = [[e.id, e.kind, e.start, e.end, wire(e.quote),
                     [[wire(col), wire(val)] for col, val in e.candidates]] for e in self.entities]
        payload = {"history": list(map(wire, self.history)), "question": wire(self.question),
                   "columns": columns, "entities": entities, "context": self._mask.payload(context)}
        prompt = RULES[slot] + "\n" + json.dumps(payload, ensure_ascii=False)
        offered = tuple((f"o{i}", wire(o.label)) for i, o in enumerate(choices))
        self._mask.verify(json.dumps([prompt, offered], ensure_ascii=False))
        return WireRequest(prompt, offered, not choices, slot)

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
                answer = await self.decision_transport(req)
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
            except Exception:
                if self.json_transport is None:
                    raise Unavailable("decision provider unavailable") from None
        if self.json_transport is None:
            raise Unavailable("JSON provider unavailable")
        try:
            value = await self.json_transport(req)
        except Exception:
            raise Unavailable("JSON provider unavailable") from None
        if predicate and type(value) is bool:
            return Pick(value, None)
        if not predicate and isinstance(value, str) and value in ids:
            return Pick(ids[value].value, None)
        raise Unavailable("invalid JSON decision")
