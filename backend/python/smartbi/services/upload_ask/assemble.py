"""Bind closed slot choices to local schema names and entity IDs."""
from dataclasses import dataclass

from .decide import Ambiguous, Decisions, Option, Pick, named, options
from .plan import Claim, Confidence, Filter, Group, Measure, Order, Plan, Rejected, Share, Time
from .plan_validate import PlanError, validate


@dataclass(frozen=True)
class MetricChoice:
    name: str
    agg: str
    per: str
    p: float | None


def assemble(card, question, entities, *, kind, metrics, groups=(), roles, fuzzy=None,
             share=None, order=None, revised=False, rejected=(), ask=None):
    """Also accepts decoded decisions from a replay. Never parses sentence intent."""
    measures = []
    for i, m in enumerate(metrics, 1):
        col = card.fields.get(m.name)
        if col is None:
            raise PlanError("unknown column", code="unknown_column")
        measures.append(Measure(id=f"m{i}", col=m.name, agg=m.agg, per=m.per, p=m.p,
                                num=col.num if m.agg == "ratio" else (), den=col.den if m.agg == "ratio" else ()))
    filters, claims, excluded = [], [], list(rejected)
    grouping = list(groups)
    references = []
    time = None
    for entity in entities:
        if entity.id not in roles:
            raise PlanError("missing entity decision")
        decision = roles[entity.id]
        action, *args = decision.value
        if action in {"negated_alternative", "table_reference", "not_candidate"}:
            excluded.append(Rejected(ent=(entity.id,), quote=entity.quote, why=action))
        elif action == "field" and args == [entity.value]:
            references.append(entity)
        elif action == "time":
            col, = args
            if time and time.col != col:
                raise Ambiguous("time", (time.col, col))
            time = Time(col=col, ent=(*(time.ent if time else ()), entity.id), p=decision.p)
        elif action == "claim":
            claims.append(Claim(kind="threshold", col=args[0], ent=(entity.id,)))
        elif action in {"eq", "ne", "gt", "ge", "lt", "le"}:
            filters.append(Filter(col=args[0], op=action, ent=(entity.id,), quote=entity.quote, p=decision.p,
                                  candidate=(fuzzy or {}).get(entity.id)))
        else:
            raise PlanError("unknown entity role")
    for entity in references:
        def bind(node):
            return node.model_copy(update={"ent": (*node.ent, entity.id)})

        # A named header belongs to the selected element using that column. Binding
        # once is sufficient even when two statistics refer to the same column.
        for nodes in (measures, grouping, filters):
            index = next((i for i, node in enumerate(nodes) if node.col == entity.value), None)
            if index is not None:
                nodes[index] = bind(nodes[index])
                break
        else:
            if share and share.base_col == entity.value:
                share = bind(share)
            elif time and time.col == entity.value:
                time = bind(time)
            elif card.fields[entity.value].role == "time" and (any(g.grain for g in grouping)
                                                               or any(m.per != "row" for m in measures)):
                time = Time(col=entity.value, ent=(entity.id,))
            else:
                raise PlanError("unused column reference")
    if revised and not any(r.why == "negated_alternative" for r in excluded):
        raise Ambiguous("revised", ())
    plan = Plan(kind=kind, measures=measures, group_by=grouping, filters=filters, time=time, claims=claims,
                rejected=excluded, order=order, share=share, ask=Confidence(p=ask))
    return validate(plan, card, entities, question=question)


async def decide_plan(d: Decisions, *, kind=None, rejected=()):
    """One selected upload. Table selection can be requested separately with select('table')."""
    ask = await d.select("ask")
    if ask.value:
        raise Ambiguous("ask", ())
    if kind is None:
        kind, = (await d.select("kind")).value
    if kind == "unrelated":
        raise PlanError("question is unrelated to this upload", code="unrelated")
    detail = kind == "detail"
    chosen = await d.select("measure", options("measure", d.card, detail=detail))
    if chosen.value[0] != "col":
        raise Ambiguous("measure", chosen.value)
    names = [chosen.value[1]]
    mentions = {e.value for e in d.entities if e.kind == "column"}
    for name, col in d.card.fields.items():
        if name in mentions and name not in names and (detail or col.role in {"rate", "measure"}):
            if (await d.select("include", context=name)).value:
                names.append(name)
    metrics = []
    for name in names:
        agg = Pick(("sum",), None) if detail else await d.select("agg", context=name)
        per = Pick(("row",), None) if detail else await d.select("per", context=name)
        metrics.append(MetricChoice(name, agg.value[0], per.value[0], chosen.p if name == names[0] else None))
    groups = []
    if not detail:
        grouping = (await d.select("group")).value
        if grouping[0] != "none":
            groups.append(Group(**{grouping[0]: grouping[1]}))
    roles, fuzzy = {}, {}
    for e in d.entities:
        pick = await d.select("entity", options("entity", d.card, entity=e), context=e.id)
        roles[e.id] = pick
        if pick.value == ("absent",):
            raise PlanError("value absent", code="value_absent")
        if pick.value[0] in {"eq", "ne"} and e.candidates:
            selected = await d.select("fuzzy", options("fuzzy", d.card, entity=e), context=e.id)
            if selected.value == ("absent",):
                raise PlanError("value absent", code="value_absent")
            if selected.value[0] != "value" or selected.value[1] != pick.value[1]:
                raise Ambiguous("fuzzy", selected.value)
            fuzzy[e.id] = selected.value[2]
    share = order = None

    async def target():
        if len(metrics) == 1:
            return "m1"
        offered = tuple(named((f"m{i}",), m.name) for i, m in enumerate(metrics, 1))
        return (await d.select("measure", offered)).value[0]

    if not detail:
        denom = await d.select("share")
        if denom.value != ("none",):
            base_choices = (Option(("same",), "同一指标", public=True), *(
                named(("col", c.name), c.name) for c in d.card.columns if c.additive))
            base = (await d.select("share_base", base_choices)).value
            share = Share(of=await target(), denominator=denom.value[0], p=denom.p,
                          base_col=base[1] if base[0] == "col" else None)
    if kind == "ranking":
        order = Order(by=await target(), dir=(await d.select("order")).value[0], limit=1)
    revised = await d.select("revised")
    plan = assemble(d.card, d.question, d.entities, kind=kind, metrics=metrics, groups=groups,
                    roles=roles, fuzzy=fuzzy, share=share, order=order, revised=revised.value, rejected=rejected, ask=ask.p)
    complete = await d.select("complete", context=plan)
    if not complete.value:
        raise Ambiguous("complete", ())
    return plan.model_copy(update={"complete": Confidence(p=complete.p)})
