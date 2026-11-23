"""Conservative read direction for the combined decision fallback."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from typing import Any, Mapping, Optional

from ai.matcher.decision import WRITE_ACTION_EXAMPLES
from ai.matcher.fallback_combo import FallbackDecision
from common.chinese_read_signals import AGGREGATE_VERBS, READ_VERBS

READ_DIRECTION = "read_direction"
_WRITE_VERBS = "|".join(WRITE_ACTION_EXAMPLES)
_REQUEST_LEAD = r"(?:(?:请|帮我|给我|麻烦|先|想要|我要)\s*)*"
_CLAUSE_BREAK = re.compile(r"[,;.!?、。\n]+|然后|随后|并且|之后|以后")
_HAN = re.compile(r"[\u3400-\u9fff]")
_READ_HEAD = re.compile(rf"^{_REQUEST_LEAD}(?:{READ_VERBS}|查(?!封|扣|处)|看下|列出)")
_READ_TAIL = re.compile(r"(?:给我|帮我)(?:看看|看下|看一下|查一下)$")
_READ_RESULT = re.compile(rf"(?:{AGGREGATE_VERBS}|状态|明细|记录|列表|清单|情况)$")
_PAST_QUESTION = re.compile(r"(?:了|过)(?:没(?:有)?|吗)$")
_FACT_QUESTION = re.compile(
    r"哪(?:一?[个张批步位]|些|儿|里)|谁|多少|有几|有没有|有无|怎么样|咋样|是否(?:已|有)"
)
_DIRECTIVE = re.compile(
    r"^(?:请|帮我|给我|麻烦|能不能|可不可以|能否|可以|把|我要|想要)"
    r"|^[\u3400-\u9fff](?:一下|下|个|一[张笔条批份单件])"
    r"|^([\u3400-\u9fff])\1"
)
_WRITE_HEAD = re.compile(
    rf"^{_REQUEST_LEAD}(?:{_WRITE_VERBS})(?!了|过|的|单|{AGGREGATE_VERBS}|记录|状态|明细|情况|清单|列表)"
)
_FOLLOWUP_WRITE = re.compile(rf"(?:再|并|后|就|立即|顺便){_REQUEST_LEAD}(?:把|{_WRITE_VERBS})")


def is_explicit_read(query: str) -> bool:
    """Require a read form in each clause and abstain on mixed or polite action requests."""
    text = unicodedata.normalize("NFKC", query)
    if 2 * len(_HAN.findall(text)) <= sum(char.isalpha() for char in text):
        return False
    clauses = [s.strip() for s in _CLAUSE_BREAK.split(text) if s.strip()]
    for clause in clauses:
        if not _HAN.search(clause) or _FOLLOWUP_WRITE.search(clause):
            return False
        if _READ_HEAD.search(clause) or _READ_TAIL.search(clause):
            continue
        if _DIRECTIVE.search(clause):
            return False
        if _PAST_QUESTION.search(clause):
            continue
        if _WRITE_HEAD.search(clause) or not (_FACT_QUESTION.search(clause) or _READ_RESULT.search(clause)):
            return False
    return bool(clauses)


def _topic(code: str, row: Mapping[str, Any]) -> tuple[str, ...]:
    domain, subject = row.get("semantic_domain"), row.get("semantic_object")
    if domain and subject:
        return str(domain), str(subject)
    stem, _, _ = code.rpartition("_")
    return (stem,) if "_" in stem else ()


def guard_read_direction(
    decision: FallbackDecision, query: str, by_code: Mapping[str, Mapping[str, Any]], *, contextual: bool = False,
) -> FallbackDecision:
    """Hold a conflicting write and offer only related, already-recalled reads for clarification."""
    if decision.outcome == "NONE" or (contextual and decision.act in ("PAGE", "CHANGE_PARAM")):
        return decision
    code = decision.intent or next(iter(decision.top), None)
    row = by_code.get(code or "")
    if not row or row.get("confirmation_mode") != "WRITE" or not is_explicit_read(query):
        return decision

    topic = _topic(code, row)
    alternatives: dict[str, float] = {}
    for read in decision.top:
        related = by_code.get(read)
        if not related or related.get("confirmation_mode") != "READ" or not topic or _topic(read, related) != topic:
            continue
        score = decision.intent_probs.get(read, 0.0)
        if score > 0 or decision.hop == "buttons":
            alternatives[read] = score
    choices = list(alternatives)
    return replace(
        decision,
        outcome="CLARIFY",
        intent=next(iter(choices), None),
        top=choices,
        reason=READ_DIRECTION,
        intent_probs=alternatives,
    )
