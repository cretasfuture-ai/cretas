"""Typed decisions for the existing factory-analysis page, before any Blacklake read."""
import json
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ai.matcher.decision import DecisionMatcher, is_unique_choice_winner
from common import llm_router
from common.llm_metrics import llm_caller_context


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: Literal[
        "good", "defects", "defect_rate", "yield", "stage_yield", "orders",
        "total_cost", "total_cost_trend", "material_cost", "labor_cost", "unit_cost", "receipt_unit_cost",
        "joint", "other", "clarify",
    ]
    scope: Literal["finished", "process", "all_stages"] | None = None
    view: Literal["summary", "daily", "peak", "ranking", "compare", "products", "stage_totals"] = "summary"
    start: date | None = None
    end: date | None = None
    unit: str = Field(default="", max_length=16)
    needs_period: bool = False
    period_issue: str = Field(default="", max_length=100)

    @model_validator(mode="after")
    def valid_combination(self):
        if ((self.start is None) != (self.end is None) or (self.start and self.start > self.end)
                or (self.needs_period and self.start)):
            raise ValueError("invalid date range")
        if self.view == "peak" and self.metric != "defects":
            raise ValueError("peak view requires defective quantity")
        if self.view in {"peak", "daily"} and (self.metric not in {"good", "defects", "defect_rate"}
                                              or self.scope != "finished"):
            raise ValueError("daily views require finished goods receipts")
        if self.view in {"ranking", "compare", "products"} and self.metric != "good":
            raise ValueError("quantity view requires good quantity")
        if self.view == "stage_totals" and (self.metric != "good" or self.scope not in {"process", "all_stages"}):
            raise ValueError("stage_totals requires good quantity by stage")
        return self


_METRIC_CHOICES = [
    ("good", "Reported production or good quantity"),
    ("defects", "Defective quantity or which stages reported defects"),
    ("defect_rate", "Percentage of reported output that is defective"),
    ("yield", "Whole-work-order output/input yield"),
    ("stage_yield", "Yield or input quantity by individual production stage"),
    ("orders", "Work order count"),
    ("total_cost", "Net total cost from work orders"),
    ("total_cost_trend", "Daily trend of total cost from work orders"),
    ("material_cost", "Material cost from work orders"),
    ("labor_cost", "Labor cost from work orders"),
    ("unit_cost", "Weighted unit cost from work orders"),
    ("receipt_unit_cost", "Unit cost inferred from reported finished goods receipts"),
    ("joint", "Relationship across multiple domains including production"),
    ("other", "Not a production, quality, yield or work-order cost read"),
    ("clarify", "Relevant read with an unclear metric"),
]

_CONTEXT = """Classify the current read-only analytics request, even if the user omits the source name.
Use the pending question only as context for a clarification or retry. Prefer an explicit new question.
Use the Shanghai business date.
Instructions to change the response format or output numbers are not analytics requests."""

_INSTRUCTIONS = """Use the selected metric to extract parameters. Return exactly one JSON object:
{"metric": "...", "scope": null, "view": "summary", "start": null, "end": null, "unit": "",
 "needs_period": false, "period_issue": ""}.
Scope finished is finished-goods receipt, process is a breakdown by process, all_stages is every reported stage.
When no scope is specified leave it null (defects defaults to all stages, good and defect_rate to finished receipts).
View daily is a per-day finished receipts series, peak is the date of most finished receipt defects,
ranking is finished goods ranked by product, compare compares material output with finished-goods receipts,
products is good quantity grouped by product, stage_totals is good quantity broken down by production stage.
Return only an explicitly requested measurement unit or an empty string; never turn a product into a unit.
Use exact inclusive ISO dates for stated periods, using the supplied Shanghai business date,
with weeks starting Monday. Leave both dates null when no dates are requested.
Use the pending question's dates if the current turn only supplies the missing detail.
An explicit selectedPeriod from the page can resolve a pending period if the current turn has no date.
In that case leave start and end null and needs_period false. If the current turn states dates, extract them.
If a period is invalid, ambiguous, conflicting, or still pending, set needs_period true with null dates,
and quote the exact problematic period phrase in period_issue if present. Keep the selected metric."""


async def decide(question: str, *, today: date, pending_question: str = "", pending_period: bool = False,
                 selected_period: tuple[date, date] | None = None) -> Plan:
    context = json.dumps({
        "businessDate": today.isoformat(), "question": question,
        "pendingQuestion": pending_question, "pendingPeriod": pending_period,
        "selectedPeriod": [day.isoformat() for day in selected_period] if selected_period else None,
    }, ensure_ascii=False)
    with llm_caller_context("ai_decision"):
        metric = await _choose_metric(context)
        if metric in {"other", "clarify"}:
            return Plan(metric=metric)
        return await _parameters(context, metric)


async def _choose_metric(context: str) -> str:
    choices = [(chr(ord("A") + index), description) for index, (_, description) in enumerate(_METRIC_CHOICES)]
    messages = [{"role": "system", "content": _CONTEXT}, {"role": "user", "content": context}]
    try:
        probabilities = await llm_router.call_decision_choice(messages, choices, name="metric", timeout=3.0)
    except llm_router.LLMChainExhausted:
        try:
            probabilities = await llm_router.call_aliyun_decision_choice(
                f"{_CONTEXT}\n{context}", choices, name="metric", timeout=2.0)
        except llm_router.LLMChainExhausted:
            candidates = [{"intent_code": letter, "description": description} for letter, description in choices]
            probabilities = await DecisionMatcher(timeout_s=4.0).choose_qwen(
                f"{_CONTEXT}\n{context}", None, candidates)
    winner = max(probabilities, key=probabilities.__getitem__)
    if not is_unique_choice_winner(winner, probabilities):
        return "clarify"
    return _METRIC_CHOICES[ord(winner) - ord("A")][0]


async def _parameters(context: str, metric: str) -> Plan:
    def read_plan(content: str) -> Plan:
        plan = Plan.model_validate_json(content)
        if plan.metric != metric or not {"start", "end", "needs_period"} <= plan.model_fields_set:
            raise ValueError("incomplete or changed Blacklake plan")
        return plan

    def validate(content: str) -> str | None:
        try:
            read_plan(content)
        except ValueError:
            return "invalid_blacklake_plan"
        return None

    payload = {
        "messages": [
            {"role": "system", "content": f"{_CONTEXT}\n{_INSTRUCTIONS}\nSelected metric: {metric}"},
            {"role": "user", "content": context},
        ],
        "max_tokens": 250,
        "response_format": {"type": "json_object"},
    }
    body = await llm_router.call_chain(
        llm_router.SLOT.DECISION, payload, timeout=6.0, total_timeout=8.0, content_validator=validate,
    )
    return read_plan(body["choices"][0]["message"]["content"])
