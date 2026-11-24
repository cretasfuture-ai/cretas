"""Connect a tenant-owned upload to the shared chat stream."""

import hashlib
import hmac
import os
import time
from dataclasses import asdict

import jwt
from pydantic import ValidationError

from common import factory_secrecy
from common.llm_router import DECISION_CHOICE_PAIR
from common.smartbi_analysis_cache import fingerprint, result_key
from smartbi.services.answer_blocks import AnswerBlocks, conclusion
from smartbi.services.row_level_qa import load_upload_frame

from .capability import Factory, Selection, Upload, answer_upload
from .candidates import ProposalConfig
from .decide import Unavailable, _configured_decision
from .plan import Plan
from .plan_validate import SpanUse
from .resources import WORDS, outcome_message


SOURCE = "upload_ask_r12"
MODEL_DEFAULT = "gpt-6.2-sol"
CHOICE_TTL = 300
PROGRESS = {
    "zh-CN": "正在读取上传表并计算…",
    "en-US": "Reading the uploaded table and calculating…",
    "it-IT": "Lettura del file caricato e calcolo in corso…",
}
CHOICE_COPY = {
    "zh-CN": ("请选择计算口径。", "计算口径", "该选项已失效，请重新提问。", "明细"),
    "en-US": ("Choose how to calculate the answer.", "Calculation options", "This option expired. Ask the question again.", "Details"),
    "it-IT": ("Scegli come calcolare la risposta.", "Opzioni di calcolo", "L’opzione è scaduta. Ripeti la domanda.", "Dettagli"),
}


def enabled(factory_id):
    configured = os.getenv("SMARTBI_UPLOAD_ASK_R12_FACTORIES", "").split(",")
    return factory_id == "F006" and factory_id in {value.strip() for value in configured}


async def confidential(factory_id):
    return not await factory_secrecy.process_secret_inert(factory_id) or await factory_secrecy.egress_redaction_on(factory_id)


async def propose(request):
    from common.llm_client import egress_proxy_url, get_llm_proxied_http_client, restore_json
    from common.llm_router import _auth_headers, _paid_provider_enabled, _provider_config

    if not _paid_provider_enabled("openai") or not egress_proxy_url():
        raise Unavailable("proposal provider is not configured")
    endpoint, key = _provider_config("openai")
    if not endpoint or not key:
        raise Unavailable("proposal provider is not configured")
    client = get_llm_proxied_http_client()
    payload = request.responses_payload()
    redacted, tokens = await client.redact_chat_payload({"model": payload["model"], "messages": payload["input"]})
    # The R12 route accepts only a positive nonconfidential policy. If policy
    # changed while preparing the provider call, stop instead of sending a
    # mixture of anonymized content and the original schema enumeration.
    if tokens or await confidential("F006"):
        raise Unavailable("factory egress policy changed")
    payload["input"] = redacted["messages"]
    payload["max_output_tokens"] = 720
    response = await client.post(f"{endpoint.rstrip('/')}/responses", headers=_auth_headers("openai", key),
                                 json=payload, timeout=8.0, follow_redirects=False)
    response.raise_for_status()
    return restore_json(response.json(), tokens)


def configured_factory(factory_id):
    model = os.getenv("SMARTBI_UPLOAD_ASK_R12_PLAN_MODEL", MODEL_DEFAULT).strip()

    async def decide(request):
        if await confidential(factory_id):
            raise Unavailable("factory egress policy changed")
        return await _configured_decision(request)

    return Factory(factory_id, False, proposal_config=ProposalConfig(model), proposal_transport=propose,
                   decision_pair=DECISION_CHOICE_PAIR, decision_transport=decide)


async def source(factory_id, upload_id):
    from smartbi.config import get_pg_pool

    pool = await get_pg_pool()
    async with pool.acquire() as conn:
        frame = await load_upload_frame(conn, upload_id, factory_id)
        fields = await conn.fetch(
            """SELECT fd.original_name, fd.standard_name, fd.is_measure, fd.is_dimension, fd.is_time
                 FROM smart_bi_pg_field_definitions fd
                 JOIN smart_bi_pg_excel_uploads u ON u.id = fd.upload_id
                WHERE fd.upload_id = $1 AND u.factory_id = $2 ORDER BY fd.display_order""",
            upload_id, factory_id,
        )
    metadata = tuple(dict(row) for row in fields)
    version = fingerprint((frame.to_dict(orient="split"), metadata))
    return Upload(str(upload_id), factory_id, str(upload_id), version, frame, metadata)


def cache_key(scope, user_id, upload, query, history, config, locale):
    return result_key(scope if user_id else None, SOURCE, (user_id, upload.id, upload.version, history, locale, query),
                      prompt_version="plan-v1", model_version=f"{config.proposal_config.model}/{config.decision_pair}",
                      question=query)


def _choice_key():
    key = os.getenv("JWT_SECRET", "").encode()
    return hmac.digest(key, b"smartbi/upload-ask-r12/choice:v1", hashlib.sha256) if key else None


def choice_binding(factory_id, user_id, upload, locale, question):
    return fingerprint((SOURCE, factory_id, user_id, upload.id, upload.version, locale, question))


def sign_choice(selection, binding):
    key = _choice_key()
    if not key:
        return None
    return jwt.encode({"binding": binding, "plan": selection.plan.model_dump(mode="json"),
                       "uses": {name: asdict(use) for name, use in selection.number_uses.items()},
                       "exp": int(time.time()) + CHOICE_TTL}, key, algorithm="HS256")


def parse_choice(token, binding):
    key = _choice_key()
    if key is None:
        return None
    try:
        payload = jwt.decode(token, key, algorithms=["HS256"], options={"require": ["exp", "binding", "plan", "uses"]})
        if payload["binding"] != binding:
            return None
        return Selection(Plan.model_validate(payload["plan"]), {name: SpanUse(**use) for name, use in payload["uses"].items()})
    except (jwt.InvalidTokenError, ValidationError, TypeError, AttributeError):
        return None


def _choice_label(plan, locale):
    words = WORDS[locale]
    measures = [f"{words['per'].format(agg=words[m.agg], grain=words[m.per]) if m.per != 'row' else words[m.agg]} · {m.col}"
                if plan.kind != "detail" else f"{CHOICE_COPY[locale][3]} · {m.col}" for m in plan.measures]
    groups = [g.col or words[g.grain] for g in plan.group_by]
    criteria = [f"{f.col} · {f.candidate or f.quote}" for f in plan.filters if f.candidate or f.quote]
    return " / ".join((*measures, *groups, *criteria))


def clarification(outcome, query, binding, locale):
    followups = []
    labels = [_choice_label(selection.plan, locale) for selection in outcome.choices]
    # An indistinguishable pair is not a meaningful choice.
    if len(labels) != len(set(labels)):
        return outcome.message, None
    for selection, label in zip(outcome.choices, labels):
        token = sign_choice(selection, binding) if binding else None
        if token:
            followups.append({"label": label, "question": query, "uploadChoice": token})
    if not followups:
        return outcome.message, None
    prompt, title, _, _ = CHOICE_COPY[locale]
    blocks = AnswerBlocks.payload(conclusion(prompt), [{"type": "details", "kind": "fields", "title": title,
                                                        "fields": [], "followUps": followups}])
    return (prompt, blocks) if blocks else (outcome.message, None)


def failure(locale, code, *, answer=None):
    return {"source": SOURCE, "success": False, "uploadAskStatus": "refuse", "reason": code,
            "answer": answer or outcome_message(locale, "refuse", code), "charts": []}


async def evaluate(config, upload, query, history, locale, *, user_id, token):
    binding = choice_binding(config.id, user_id, upload, locale, query) if user_id else None
    selection = None
    if token:
        selection = parse_choice(token, binding) if binding else None
        if selection is None:
            return failure(locale, "invalid_choice", answer=CHOICE_COPY[locale][2])
    if upload.frame.empty:
        return failure(locale, "no_rows")
    outcome = await answer_upload(config, [upload], query, history, locale, selected_table=upload.id, selection=selection)
    if outcome.status == "result":
        return {"source": SOURCE, "success": True, "uploadAskStatus": "result", **outcome.response}
    if outcome.status == "clarify":
        message, blocks = clarification(outcome, query, binding, locale)
        return {"source": SOURCE, "success": True, "uploadAskStatus": "clarify", "reason": outcome.reason,
                "answer": message, "blocks": blocks, "charts": []}
    return failure(locale, outcome.reason, answer=outcome.message)
