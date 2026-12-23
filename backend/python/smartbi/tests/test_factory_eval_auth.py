"""factory 评测登录: 没量到必须退 None(调用方退 2), 且绝不碰免密 demo-login。"""
import io
import urllib.error
import pytest

from smartbi.scripts import factory_eval_auth as fea


def _http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b""))


def test_missing_credentials_is_not_measured(monkeypatch):
    monkeypatch.delenv("FACTORY_EVAL_USERNAME", raising=False)
    monkeypatch.delenv("FACTORY_EVAL_PASSWORD", raising=False)
    calls = []
    assert fea.factory_login("http://x", lambda *a, **k: calls.append(a)) is None
    assert calls == []  # 缺凭证时一个请求都不发


def test_login_rejected_returns_none(monkeypatch):
    monkeypatch.setenv("FACTORY_EVAL_USERNAME", "u")
    monkeypatch.setenv("FACTORY_EVAL_PASSWORD", "p")

    def boom(*a, **k):
        raise _http_error(403)

    assert fea.factory_login("http://x", boom) is None


def test_wrong_tenant_returns_none(monkeypatch):
    monkeypatch.setenv("FACTORY_EVAL_USERNAME", "u")
    monkeypatch.setenv("FACTORY_EVAL_PASSWORD", "p")
    resp = {"data": {"token": "t", "factoryId": "LIUSHANMEN"}}
    assert fea.factory_login("http://x", lambda *a, **k: resp) is None


def test_success_uses_unified_login_never_demo(monkeypatch):
    monkeypatch.setenv("FACTORY_EVAL_USERNAME", "u")
    monkeypatch.setenv("FACTORY_EVAL_PASSWORD", "p")
    urls = []

    def ok(url, payload, **k):
        urls.append(url)
        return {"data": {"token": "t", "factoryId": "F006", "username": "u", "role": "viewer"}}

    assert fea.factory_login("http://x", ok) == {"Authorization": "Bearer t"}
    assert urls == ["http://x/api/mobile/auth/unified-login"]


def test_preview_requires_independent_scoped_account(monkeypatch):
    monkeypatch.setenv("FACTORY_EVAL_USERNAME", "viewer")
    monkeypatch.setenv("FACTORY_EVAL_PREVIEW_USERNAME", "qa-preview")
    monkeypatch.setenv("FACTORY_EVAL_PREVIEW_PASSWORD", "p")
    data = {"token": "t", "factoryId": "F006", "username": "qa-preview", "role": "custom",
            "modulePermissions": {"production": "rw"}}
    assert fea.factory_login("http://x", lambda *_: {"data": data}, preview=True) == {"Authorization": "Bearer t"}
    for changes in ({"factoryId": "LIUSHANMEN"}, {"username": "viewer"},
                    {"modulePermissions": {"*": "rw"}}, {"modulePermissions": {"production": "r"}}):
        assert fea.factory_login("http://x", lambda *_: {"data": {**data, **changes}}, preview=True) is None

    monkeypatch.setenv("FACTORY_EVAL_PREVIEW_USERNAME", "Viewer")
    seen = []

    def unexpected(*_):
        seen.append(True)

    assert fea.factory_login("http://x", unexpected, preview=True) is None
    assert seen == []


def test_preview_capability_admits_without_module_write(monkeypatch):
    monkeypatch.setenv("FACTORY_EVAL_USERNAME", "viewer")
    monkeypatch.setenv("FACTORY_EVAL_PREVIEW_USERNAME", "qa-preview")
    monkeypatch.setenv("FACTORY_EVAL_PREVIEW_PASSWORD", "synthetic")
    data = {"token": "t", "factoryId": "F006", "username": "qa-preview",
            "modulePermissions": {"production": "r"}}
    for flag, expected in ((True, {"Authorization": "Bearer t"}), (False, None), ("true", None)):
        response = {"data": {**data, "evaluationPreviewOnly": flag}}
        assert fea.factory_login("http://x", lambda *_: response, preview=True) == expected
    wrong_tenant = {"data": {**data, "factoryId": "OTHER", "evaluationPreviewOnly": True}}
    assert fea.factory_login("http://x", lambda *_: wrong_tenant, preview=True) is None


def test_expired_preview_signs_in_once_without_refresh_or_logout(monkeypatch):
    monkeypatch.setenv("FACTORY_EVAL_PREVIEW_USERNAME", "qa-preview")
    monkeypatch.setenv("FACTORY_EVAL_PREVIEW_PASSWORD", "synthetic")
    auth = {"Authorization": "Bearer expired"}
    contacts = []

    def post(url, payload, headers=None, **_):
        contacts.append(url)
        if url.endswith("/unified-login"):
            return {"data": {"token": "renewed", "factoryId": "F006", "username": "qa-preview",
                             "evaluationPreviewOnly": True}}
        if headers["Authorization"] == "Bearer expired":
            raise fea.HttpFailure(401)
        return {"success": True, "data": {"status": "PREVIEW"}}

    payload = {"sessionId": "fixture", "previewOnly": True}
    assert fea.execute_preview_with_relogin("http://x", auth, payload, post)["success"] is True
    assert auth == {"Authorization": "Bearer renewed"}
    assert [url.rsplit("/", 1)[1] for url in contacts] == ["execute", "unified-login", "execute"]


def test_preview_403_is_a_refusal_and_does_not_trigger_relogin():
    def refused(*_, **__):
        raise fea.HttpFailure(403)

    with pytest.raises(fea.HttpFailure) as error:
        fea.execute_preview_with_relogin(
            "http://x", {}, {"sessionId": "fixture", "previewOnly": True}, refused,
            login=lambda *_, **__: pytest.fail("403 must not trigger relogin"))
    assert error.value.status == 403
