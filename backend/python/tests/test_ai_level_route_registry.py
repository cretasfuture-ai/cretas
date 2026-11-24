"""Normal Python Gate discovers this contract; register new sibling routes explicitly."""
import ast
from functools import lru_cache
from pathlib import Path

from smartbi.services.ai_level_routes import INGRESS, ROUTES

ROOT = Path(__file__).resolve().parents[1]
METHODS = {"get", "post", "put", "patch", "delete", "api_route"}


@lru_cache
def parse(path):
    return ast.parse(path.read_text(encoding="utf-8"))


def prefix_of(call):
    return next((item.value.value for item in call.keywords
                 if item.arg == "prefix" and isinstance(item.value, ast.Constant)), "")


def mount_targets(path, name):
    tree = parse(path)
    imports = {}
    for statement in ast.walk(tree):
        if not isinstance(statement, ast.ImportFrom) or not statement.module or statement.level:
            continue
        parent = ROOT.joinpath(*statement.module.split("."))
        for alias in statement.names:
            child = (parent / alias.name).with_suffix(".py")
            local = alias.asname or alias.name
            if child.is_file():
                imports[local] = (child, None)
            elif parent.with_suffix(".py").is_file():
                imports[local] = (parent.with_suffix(".py"), alias.name)

    for include in ast.walk(tree):
        if (not isinstance(include, ast.Call) or not isinstance(include.func, ast.Attribute)
                or include.func.attr != "include_router" or not isinstance(include.func.value, ast.Name)
                or include.func.value.id != name or not include.args):
            continue
        target = include.args[0]
        if isinstance(target, ast.Name):
            module, router = imports.get(target.id, (path, target.id))
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            module, _ = imports.get(target.value.id, (None, None))
            router = target.attr
        else:
            continue
        if module is not None and router is not None:
            yield module, router, prefix_of(include)


def mounted_prefixes(path, name, inherited=""):
    router_prefix = next((prefix_of(node.value) for node in ast.walk(parse(path))
                          if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                          and isinstance(node.value.func, ast.Name) and node.value.func.id == "APIRouter"
                          and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)), "")
    actual = inherited + router_prefix
    yield path.relative_to(ROOT).as_posix(), actual
    for target, child, mount in mount_targets(path, name):
        yield from mounted_prefixes(target, child, actual + mount)


def http_paths(tree):
    return {
        decorator.args[0].value
        for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for decorator in node.decorator_list
        if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr in METHODS and decorator.args
        and isinstance(decorator.args[0], ast.Constant) and isinstance(decorator.args[0].value, str)
    }


def test_model_and_cache_ingress_must_be_registered():
    mounts = set(mounted_prefixes(ROOT / "main.py", "app"))
    for (relative, prefix), entries in INGRESS.items():
        assert (relative, prefix) in mounts, (relative, prefix)
        found = http_paths(parse(ROOT / relative))
        assert found == entries.keys(), (relative, found - entries.keys(), entries.keys() - found)
        for suffix, scene in entries.items():
            if scene != "pass":
                assert prefix + suffix in ROUTES

    registered = {relative for relative, _ in INGRESS}
    for parent in ("smartbi/api", "smartbi/agent", "llm/api", "food_kb/api", "ai"):
        for path in (ROOT / parent).glob("*.py"):
            tree = parse(path)
            calls_model = any(
                isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in {
                    "call_chain", "call_chain_stream", "get_llm_http_client", "result_key",
                    "LLMMapper", "SemanticMapper", "InsightGenerator", "ComprehensiveSynthesisEngine",
                }
                for node in ast.walk(tree)
            )
            if http_paths(tree) and calls_model:
                assert path.relative_to(ROOT).as_posix() in registered, path
