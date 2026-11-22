"""Price authorization and text checks for the public SmartBI insight routes."""
import logging
import os
import re
import unicodedata

import httpx

from common.smartbi_analysis_cache import request_scope
from smartbi.services.chat_session_service import parse_trusted_user_id
from smartbi.services.factory_charts.finance_auth import java_base_url

logger = logging.getLogger(__name__)
_CURRENCY = r"元|人民币|美元|港元|日元|欧元|CNY|RMB|USD|EUR|HKD|JPY|GBP|dollars?"
_NUMBER = r"[0-9][0-9,.]*|[零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟]+"
_PRICE_LABEL = r"售价|单价|价格|成本|金额|营业额|销售额|营收|总额|利润|毛利|实付|应收|应付|price|cost|amount|revenue|profit"
_AMOUNT_VALUE = r"[0-9]+(?:[,.][0-9]+)*|[零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟]+"
_MONEY = re.compile(
    rf"(?:[¥$€£]|{_CURRENCY})\s*[-+]?\s*(?:{_NUMBER})"
    rf"|(?:{_NUMBER})\s*(?:万亿|万|亿|千)?\s*(?:{_CURRENCY})"
    rf"|(?:{_PRICE_LABEL})\s*(?:[:=]|为|是|达|约)?\s*[-+]?\s*(?:{_AMOUNT_VALUE})"
    r"(?![0-9]|[,.][0-9])(?!\s*(?:%|个百分点))",
    re.IGNORECASE,
)
_UNQUALIFIED = re.compile(r"[0-9]+(?:[,.][0-9]+)*(?![0-9]|[,.][0-9])(?!\s*(?:%|笔|单|家|件|次|个|项|倍|条))")


def contains_amount(text: str, *, include_unqualified: bool = False) -> bool:
    normalized = unicodedata.normalize("NFKC", text)
    return bool(_MONEY.search(normalized) or (include_unqualified and _UNQUALIFIED.search(normalized)))


def redact_amounts(text: str, *, include_unqualified: bool = False) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    masked = _MONEY.sub("（金额已隐藏）", normalized)
    return _UNQUALIFIED.sub("（数值已隐藏）", masked) if include_unqualified else masked


def restricted_chat_scope(request):
    role = str(getattr(request.state, "role", "") or "").strip().lower()
    return request_scope(request, permission=f"general-analysis:price-hidden:{role}")


async def can_view_insight_prices(request) -> bool:
    """Check the stored actor via Java's configured policy. No cached grant or client hint."""
    state = request.state
    if getattr(state, "auth_method", None) not in {"internal", "jwt"}:
        return False
    factory = getattr(state, "factory_id", None)
    role = getattr(state, "role", None)
    user_id = parse_trusted_user_id(getattr(state, "user_id", None))
    base = java_base_url()
    secret = os.getenv("INTERNAL_API_SECRET")
    if not (factory and role and user_id and base and secret):
        return False

    targets = [base]
    if base == "http://127.0.0.1:10010" and not (os.getenv("JAVA_API_BASE_URL") or os.getenv("BACKEND_BASE_URL")):
        targets.append("http://127.0.0.1:10020")
    try:
        async with httpx.AsyncClient(timeout=4, follow_redirects=False) as client:
            for index, target in enumerate(targets):
                try:
                    response = await client.get(
                        f"{target}/api/internal/permissions/insight-price-view",
                        params={"factoryId": factory, "userId": user_id, "role": role},
                        headers={"X-Internal-Key": secret},
                    )
                except httpx.ConnectError:
                    if index + 1 < len(targets):
                        continue
                    raise
                response.raise_for_status()
                body = response.json()
                return body["success"] is True and body["data"]["allowed"] is True
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        logger.warning("Insight price check unavailable (%s); using restricted data", type(exc).__name__)
    return False
