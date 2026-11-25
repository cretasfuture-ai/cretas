"""2026-11-25 Steve 定 (B467): qwen3.8-flash 不做任何事; 阿里云只用 A、C 账号还有免费额度的模型。

两层都要查:
  1. 源码 (AST): 生产 Python 的字符串常量里没有停用型号、没有 B 账号。docstring 与注释不算, 那是说明文字。
  2. 运行期: 每个槽真正展开的链、VL 缺省链、环境变量覆盖、直接点名, 都到不了停用型号和 B 账号。

每一层都有阳性对照: 故意造一个会红的输入, 证明仪器照得出。
"""
import ast
import importlib
from pathlib import Path

import pytest

from common import llm_router

pytestmark = pytest.mark.usefixtures("egress_as_factory_request")

PY_ROOT = Path(__file__).resolve().parents[1]
REPO_SCRIPTS = PY_ROOT.parents[1] / "scripts"
BANNED_MODELS = ("qwen3.8-flash", "qwen3.7-flash")
B_NAMES = {"aliyun_b", "aliyun_b_vl", "LLM_ALIYUN_B_API_KEY", "LLM_ALIYUN_B_BASE_URL"}

#: 允许出现的地方, 逐条写明赋值的名字 —— 只放「禁用名单」「停用说明」「认账」, 不放整个文件。
ALLOWED = {
    ("common/llm_router.py", "_PAID_MODEL_DENYLIST"),
    ("common/llm_router.py", "_PAID_MODEL_PREFIX_DENYLIST"),
    ("common/llm_router.py", "_DISABLED_ACCOUNTS"),
    ("common/llm_router.py", "ALIYUN_DECISION_PAIR"),
    ("common/vl_client.py", "is_paid_denied"),
    ("common/llm_metrics.py", "_guess_provider"),
}


def _is_banned(value: str) -> bool:
    for part in value.split(","):
        part = part.strip()
        if part in B_NAMES or part.split("/", 1)[0] in {"aliyun_b", "aliyun_b_vl"}:
            return True
        if part.rsplit("/", 1)[-1].lower().startswith(BANNED_MODELS):
            return True
    return False


def _hits(source: str):
    """[(行号, 字符串, 所在的赋值名或函数名)]。docstring 这类单独成句的字符串不算。"""
    tree = ast.parse(source)
    prose = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    found = []

    def walk(node, owners):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            owners = owners + [node.name]
        elif isinstance(node, ast.Assign):
            owners = owners + [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            owners = owners + [node.target.id]
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose \
                and _is_banned(node.value):
            found.append((node.lineno, node.value, owners))
        for child in ast.iter_child_nodes(node):
            walk(child, owners)

    walk(tree, [])
    return found


def _production_files():
    for root in (PY_ROOT, REPO_SCRIPTS):
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(root)
            if any(part in {"tests", "venv", ".venv", "venv-current", "node_modules"} for part in rel.parts):
                continue
            if path.name.startswith("test_"):
                continue
            yield root, path, rel.as_posix()


def test_no_production_constant_names_a_banned_model_or_the_b_account():
    scanned, allowed_seen, bad = 0, set(), []
    for root, path, rel in _production_files():
        try:
            hits = _hits(path.read_text(encoding="utf-8-sig"))
        except SyntaxError as e:  # 读不懂就算没量到, 不能当没有
            bad.append(f"{rel}: 解析失败 {e}")
            continue
        scanned += 1
        for line, value, owners in hits:
            key = next(((rel, o) for o in owners if root == PY_ROOT and (rel, o) in ALLOWED), None)
            if key:
                allowed_seen.add(key)
            else:
                bad.append(f"{rel}:{line} {value!r} (在 {owners})")
    assert scanned > 300, f"只扫到 {scanned} 个文件 —— 闸空转"
    assert not bad, "还有地方会用到停用型号或 B 账号:\n" + "\n".join(bad)
    # 阳性对照: 禁用名单本身就含这些字, 扫不到说明扫描器瞎了; 白名单里没人用的也要删。
    assert allowed_seen == ALLOWED, f"白名单与实际不一致: {sorted(ALLOWED ^ allowed_seen)}"


@pytest.mark.parametrize("src", [
    'MODEL = "qwen3.8-flash"',
    'call(model="qwen3.8-flash-2026-10-01")',
    'x = os.getenv("M", "qwen3.7-flash")',
    'CHAIN = "aliyun_a_vl/qwen4-max,aliyun_c_vl/qwen3.8-flash"',
    'PAIR = ("aliyun_b_vl", "decision-model-preview")',
    'key = os.environ["LLM_ALIYUN_B_API_KEY"]',
    'def f():\n    chain: list = ["aliyun_b"]',
])
def test_scanner_sees_the_shapes_it_must_see(src):
    assert _hits(src), src


@pytest.mark.parametrize("src", [
    '"""以前用 qwen3.8-flash"""\nx = 1',
    '# qwen3.8-flash\nx = 1',
    'MODEL = "qwen3.8:27b"',
    'MODEL = "deepseek-v4.1-flash-1017"',
    'account = "aliyun_c_vl"',
])
def test_scanner_leaves_prose_and_other_models_alone(src):
    assert not _hits(src), src


def _all_runtime_pairs(module):
    pairs = {p for s in module.SLOT for p in module._build_chain(s)}
    pairs |= {p for chain in module.SLOT_MODELS.values() for p in chain}
    pairs |= set(module._VL_CHAIN) | set(module._parse_pairs(module._VL_DEFAULT_CHAIN))
    pairs |= set(module._SAFE_MODELS) | set(module._MINIMAL_SAFE_SET)
    return pairs


def _offenders(pairs):
    return sorted(p for p in pairs if p[0].startswith("aliyun_b") or p[1].lower().startswith(BANNED_MODELS))


def test_runtime_chains_only_use_free_quota_models_on_a_and_c():
    pairs = _all_runtime_pairs(llm_router)
    assert _offenders(pairs) == []
    aliyun = {p for chain in llm_router.SLOT_MODELS.values() for p in chain if p[0].startswith("aliyun")}
    assert aliyun and {a for a, _m in aliyun} == {"aliyun_a_vl", "aliyun_c_vl"}
    assert {m for _a, m in aliyun} == {"deepseek-v4.1-flash-1017", "deepseek-v4.1-flash", "qwen4-max", "kimi-k3.1-pro"}
    assert not [a for a in llm_router.DEFAULT_CHAIN if a.startswith("aliyun_b")]
    # 阳性对照
    assert _offenders([("aliyun_a_vl", "qwen3.8-flash"), ("aliyun_b_vl", "x"), ("aliyun_a_vl", "qwen4-max")]) == [
        ("aliyun_a_vl", "qwen3.8-flash"), ("aliyun_b_vl", "x")]


@pytest.mark.parametrize("pair", [
    ("aliyun_a_vl", "qwen3.8-flash"),
    ("aliyun_c_vl", "qwen3.8-flash-2026-10-01"),
    ("aliyun_a_vl", "qwen3.7-flash"),
    ("aliyun_b_vl", "qwen4-max"),
])
def test_vl_env_override_cannot_bring_them_back(monkeypatch, pair):
    """就算有人同时改了 LLM_VL_CHAIN 和识图登记表, 停用型号 / B 账号也进不了链; 同一条里的合格条目照常进。"""
    good = ("aliyun_c_vl", "qwen4-max")
    monkeypatch.setitem(llm_router._VISION_VERIFIED, pair, "假装登记过")
    monkeypatch.setattr(llm_router, "_VL_CHAIN", llm_router._parse_pairs("%s/%s,%s/%s" % (pair + good)))
    assert llm_router._vl_pool() == [good]


@pytest.mark.parametrize("pair,reason", [
    (("aliyun_a_vl", "qwen3.8-flash"), "paid_denylist"),
    (("aliyun_c_vl", "qwen3.8-flash-latest"), "paid_denylist"),
    (("aliyun_a_vl", "qwen3.7-flash"), "paid_denylist"),
    (("aliyun_b_vl", "qwen4-max"), "provider_disabled"),
    (("aliyun_b", "qwen4-max"), "provider_disabled"),
])
def test_the_gate_refuses_them_even_if_someone_registers_them(monkeypatch, pair, reason):
    monkeypatch.setitem(llm_router._SAFE_MODELS, pair, None)
    monkeypatch.setattr(llm_router, "_registry_stale", lambda *a, **k: False)
    assert llm_router._refuse_reason(*pair) == reason
    monkeypatch.setitem(llm_router._SAFE_MODELS, ("aliyun_c_vl", "some-free-model"), None)
    assert llm_router._refuse_reason("aliyun_c_vl", "some-free-model") is None


def test_liveness_positive_control_is_not_a_banned_model():
    module = importlib.import_module("smartbi.scripts.minimal_safe_set_liveness")
    assert _offenders([module.POSITIVE_CONTROL]) == []
