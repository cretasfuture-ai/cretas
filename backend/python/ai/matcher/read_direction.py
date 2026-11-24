"""Conservative read direction for the combined decision fallback."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from typing import Any, Mapping, Optional

from ai.matcher.decision import WRITE_ACTION_VERBS
from ai.matcher.fallback_combo import FallbackDecision
from common.chinese_read_signals import AGGREGATE_VERBS, READ_VERBS

READ_DIRECTION = "read_direction"
_HAN = re.compile(r"[\u3400-\u9fff]")
_REQUEST_LEAD = re.compile(r"^(?:(?:请问|请|帮我|给我|麻烦|先|想要|我要)\s*)+")
_CLAUSE_BREAK = re.compile(r"[,;!?、。\n]|(?<!\d)\.|\.(?!\d)|先.+再")
_QUESTION_HEAD = re.compile(r"^(?:谁|多少|几(?!乎)|哪|有没有|有无|有几|是否|怎么|为什么|何时|何处|何人)")
_LOOKUP_HEAD = re.compile(rf"^(?:{READ_VERBS}|查查|查下|查|看一看|看一眼|看下|看|列出)")
_LOOKUP_HOMOGRAPH = re.compile(rf"^(?:查[封扣处收验]|看[守护管押]|(?:{AGGREGATE_VERBS})[员师])")
_LOOKUP_OBJECT = re.compile(r"(?:明细|记录|清单|列表|状态|情况|报表|台账|详情)$")
_ACTION_STRUCTURE = re.compile(
    r"并|就|把|然后|随后|直接|顺便|的话|给我|帮我"
    r"|[\u3400-\u9fff](?:掉|进去|进来|给(?![的了过]))|写进|(?:一下|一遍|吧)$"
)
# Adjacent predicates can form a command with no punctuation or conjunction.
# Use the existing command forms only as vetoes in those positions.
_WRITE_VERBS = "|".join(map(re.escape, WRITE_ACTION_VERBS))
_AFTER_LOOKUP = re.compile(
    rf"^(?:完(?!成)|好|(?:{_WRITE_VERBS})(?=(?:昨|今|明)天|[这那该]|[一两几][笔张条批份单件]))"
    rf"|后(?:{_WRITE_VERBS})"
)
_MODAL_REQUEST = re.compile(r"^[能可应该要]|能不能|可不可以|能否|可否|可以|要不要|行不行|好不好|是否[能可应该要]")
_QUESTION_TAIL = re.compile(
    r"(?:有|共|计|了|是|为)(?:多少|几)(?:[个张笔条批件份单台人次吨箱袋包元]|公斤)?(?:呢|吗|么)?$"
    r"|(?:了|过)(?:没(?:有)?|吗|么|了吗|了么)$"
    r"|(?:有没有|有无|哪里|哪儿|什么|谁|怎么|咋样|怎么样)(?:呢|吗|么)?$"
)
_FACT_WITH_QUESTION_END = re.compile(
    r"(?:有|是)(?:哪|几|多少|谁|什么)|有没有|有无|是不是|是否|是.+的吗$"
)


def is_explicit_read(query: str) -> bool:
    """Recognize a single lookup or factual question. Ambiguity leaves ranking alone."""
    text = unicodedata.normalize("NFKC", query).strip()
    if 2 * len(_HAN.findall(text)) <= sum(char.isalpha() for char in text):
        return False
    question_end = text.endswith(("?", "吗", "么", "呢"))
    clause = text.rstrip("。.!?").rstrip()
    content = _REQUEST_LEAD.sub("", clause, count=1)
    if (_CLAUSE_BREAK.search(clause) or _ACTION_STRUCTURE.search(content) or _MODAL_REQUEST.search(content)
            or _LOOKUP_HOMOGRAPH.match(content)):
        return False
    # A courtesy question alone can still be an instruction. A non-initial
    # question needs an interrogative ending and evidence of asking for a fact.
    factual_question = bool(_QUESTION_TAIL.search(content) or (question_end and _FACT_WITH_QUESTION_END.search(content)))
    lookup = _LOOKUP_HEAD.match(content)
    if lookup:
        body = content[lookup.end():].strip()
        # Bare 看 can ask someone to handle or supervise the object. Require
        # a named lookup object or a factual question to resolve that reading.
        if lookup.group() == "看" and not (factual_question or _LOOKUP_OBJECT.search(body)):
            return False
        return bool(body) and not _AFTER_LOOKUP.search(body)
    return factual_question or bool(_QUESTION_HEAD.match(content))


def _topic(code: str, row: Mapping[str, Any]) -> tuple[str, ...]:
    domain, subject = row.get("semantic_domain"), row.get("semantic_object")
    if domain and subject:
        return str(domain), str(subject)
    stem, _, _ = code.rpartition("_")
    return (stem,) if "_" in stem else ()


def guard_read_direction(
    decision: FallbackDecision, query: str, by_code: Mapping[str, Mapping[str, Any]], *, contextual: bool = False,
) -> FallbackDecision:
    """Move a related read ahead of a conflicting write while keeping the original choices."""
    if decision.outcome == "NONE" or (contextual and decision.act in ("PAGE", "CHANGE_PARAM")):
        return decision
    code = decision.intent or next(iter(decision.top), None)
    row = by_code.get(code or "")
    if not row or row.get("confirmation_mode") != "WRITE" or not is_explicit_read(query):
        return decision

    topic = _topic(code, row)
    buttons = decision.button_codes(by_code)
    for read in buttons:
        related = by_code.get(read)
        if not related or related.get("confirmation_mode") != "READ" or not topic or _topic(read, related) != topic:
            continue
        score = decision.intent_probs.get(read, 0.0)
        if score > 0 or decision.hop == "buttons":
            return replace(
                decision, outcome="CLARIFY", intent=read,
                top=[read] + [candidate for candidate in buttons if candidate != read],
                reason=READ_DIRECTION,
            )
    return decision
