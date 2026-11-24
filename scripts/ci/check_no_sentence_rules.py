"""Ratchet source-level sentence rules. See docs/rules-casebook/ai-luna-core-cases.md."""

import argparse
import ast
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("no_sentence_rules_baseline.json")
SOURCES = {
    "backend/java/": {".java"},
    "backend/python/": {".py"},
    "web-admin/src/": {".ts", ".tsx", ".js", ".vue"},
    "frontend/CretasFoodTrace/src/": {".ts", ".tsx", ".js"},
}
KINDS = {"regex", "phrase"}
INPUT = r"(?:\w*(?:question|user_?input|user_?message|search_?query)\w*|(?:normalized|processed|original|cleaned|trimmed|raw)_?(?:input|text|query)|q|query|input|text|trimmed|normalized)"
INPUT_NAME = re.compile(INPUT, re.I)
STRONG_INPUT = re.compile(r"question|user_?input|user_?message", re.I)
STRONG_INPUT_PATTERN = r"\w*(?:question|user_?input|user_?message)\w*"
RULE_NAME = re.compile(
    r"(?:intent|question_?type|route|routing|capability|domain|action|report|analysis|query|ask)"
    r"\w*(?:regex|patterns?|phrases?|keywords?|indicators?|triggers?|rules|mapping|cues|markers|hints|_re\b)"
    r"|(?:keywords?|phrases?|patterns?|regex)\w*(?:intent|route|routing|question_?type|capability)", re.I,
)
VUE_SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script\s*>", re.S | re.I)
ALTERNATIVE = re.compile(r"\\.|\[(?:\\.|[^\\\]])*\]|\|")
LITERAL = r'"(?:\\.|[^"\\])*"' + "|" + r"'(?:\\.|[^'\\])*'"
COMMENTS_AND_STRINGS = r"<!--.*?-->|/\*.*?\*/|//[^\n]*|\"\"\".*?\"\"\"|" + LITERAL
JAVA_TOKEN = re.compile(COMMENTS_AND_STRINGS, re.S)
JS_TOKEN = re.compile(COMMENTS_AND_STRINGS
                      + r"|`(?:\\.|[^`\\])*`|/(?:\\.|\[(?:\\.|[^\\\]\n])*\]|[^/\\\[\n])+/[dgimsuvy]*", re.S)
DECISION = re.compile(r"intent|question.?type|route|classif|capability|select.?operation|resolve.?mode", re.I)
DECISION_FILE = re.compile(r"intent|question|rout|classif|chat|conversation|ask|recogniz|planner|row_level_qa|phrases", re.I)
RE_CALLS = {"compile", "search", "match", "fullmatch"}


def source_file(path):
    parts = PurePosixPath(path).parts
    if not parts or set(parts) & {"test", "tests", "__tests__", "__mocks__", "node_modules", "migrations"}:
        return False
    if re.search(r"(?:^test_|_(?:test|spec)\.py$|\.(?:test|spec)\.)", parts[-1]):
        return False
    return any(path.startswith(prefix) and PurePosixPath(path).suffix in suffixes
               for prefix, suffixes in SOURCES.items())


def regex_size(pattern):
    return 1 + sum(match.group() == "|" for match in ALTERNATIVE.finditer(pattern))


def words(pattern):
    """Ignore shape-only patterns such as ISO dates, numbers and token formats."""
    stripped = re.sub(r"\\(?:[uU][0-9a-fA-F]{4,8}|.)|\[[^\]]*\]|\(\?P?<\w+>|\(\?[aiLmsux-]+[:)]", "", pattern)
    return bool(re.search(r"[^\W\d_]{2,}|[\u3400-\u9fff]", stripped))


def py_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return py_name(node.value)
    return ""


def py_string_nodes(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node
    elif isinstance(node, ast.JoinedStr):
        yield from (value for value in node.values if isinstance(value, ast.Constant))
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.BinOp, ast.keyword)):
        children = node.values if isinstance(node, ast.Dict) else ast.iter_child_nodes(node)
        for child in children:
            if child is not None:
                yield from py_string_nodes(child)


def python_rules(path, source):
    tree = ast.parse(source, filename=path)
    nodes = list(ast.walk(tree))
    parents = {child: parent for parent in nodes for child in ast.iter_child_nodes(parent)}
    bindings = defaultdict(list)
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    bindings[target.id].append(node.value)
    modules = {alias.asname or alias.name for node in nodes if isinstance(node, ast.Import)
               for alias in node.names if alias.name == "re"} | {"re"}
    imports = {alias.asname or alias.name: alias.name for node in nodes
               if isinstance(node, ast.ImportFrom) and node.module == "re"
               for alias in node.names if alias.name in RE_CALLS}
    wrappers = {node.name for node in nodes if isinstance(node, ast.FunctionDef)
                and any(isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "compile" and py_name(call.func.value) in modules
                        for call in ast.walk(node))}

    def regex_call(node):
        func = node.func
        if isinstance(func, ast.Attribute) and py_name(func.value) in modules:
            return func.attr if func.attr in RE_CALLS else ""
        return imports.get(py_name(func), "")

    def input_expr(node):
        return any(INPUT_NAME.fullmatch(py_name(value)) for value in ast.walk(node)
                   if isinstance(value, (ast.Attribute, ast.Name)))

    def question_expr(node, context):
        return input_expr(node) and (DECISION_FILE.search(PurePosixPath(path).stem) or in_decision(context)
                                     or STRONG_INPUT.search(ast.unparse(node)))

    def in_decision(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return bool(DECISION.search(node.name))
        return False

    found = {kind: set() for kind in KINDS}

    def record(kind, node, seen=frozenset()):
        if isinstance(node, ast.Name) and node.id not in seen:
            for value in bindings[node.id]:
                record(kind, value, seen | {node.id})
        elif isinstance(node, ast.Call) and (regex_call(node) == "compile" or py_name(node.func) in wrappers):
            for value in [*node.args[:1], *node.keywords]:
                record(kind, value, seen)
        elif isinstance(node, (ast.Dict, ast.List, ast.Set, ast.Tuple)):
            for value in (node.values if isinstance(node, ast.Dict) else node.elts):
                record(kind, value, seen)
        elif isinstance(node, ast.Subscript):
            name = py_name(node.value)
            if isinstance(node.slice, ast.Constant) and name and name not in seen:
                for value in bindings[name]:
                    if isinstance(value, ast.Dict):
                        for key, item in zip(value.keys, value.values):
                            if isinstance(key, ast.Constant) and key.value == node.slice.value:
                                record(kind, item, seen | {name})
                    elif isinstance(value, ast.Call) and py_name(value.func) in wrappers:
                        for keyword in value.keywords:
                            if keyword.arg == node.slice.value:
                                record(kind, keyword.value, seen | {name})
            else:
                record(kind, node.value, seen)
        elif isinstance(node, ast.keyword):
            record(kind, node.value, seen)
        else:
            for literal in py_string_nodes(node):
                if words(literal.value):
                    found[kind].add(literal)

    legacy_regex_tables = {
        "upload_daily_ask.py": {"_WORDS", "_QUESTION_FORMS", "_GROUPED_MEAN_FORMS", "_ROLLUP_PATTERNS", "_EXTREMES"},
        "conversation.py": {"patterns"},  # _joint_axes
    }.get(PurePosixPath(path).name, set())
    legacy_phrase_tables = {"_PATTERNS"} if path.endswith("/materialized_analytics/query_router.py") else set()
    for name, values in list(bindings.items()):
        if RULE_NAME.search(name) or name in legacy_regex_tables or name in legacy_phrase_tables:
            for value in values:
                kind = "regex" if name in legacy_regex_tables or isinstance(value, ast.Call) and (
                    regex_call(value) == "compile" or py_name(value.func) in wrappers) else "phrase"
                record(kind, value)

    for node in nodes:
        if isinstance(node, ast.Dict):
            fields = {key.value: value for key, value in zip(node.keys, node.values)
                      if isinstance(key, ast.Constant) and isinstance(key.value, str)}
            if fields.keys() & {"intent", "intent_code", "question_type", "route", "capability"}:
                for field in fields.keys() & {"keywords", "phrases", "pattern", "regex"}:
                    record("regex" if field in {"pattern", "regex"} else "phrase", fields[field])
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Call) and regex_call(key) == "compile" and (
                    isinstance(value, ast.Attribute) or isinstance(value, ast.Constant) and isinstance(value.value, str)
                ):
                    record("regex", key)
        if not isinstance(node, ast.Call) or not node.args:
            continue
        call = regex_call(node)
        if call in {"search", "match", "fullmatch"} and len(node.args) > 1 and question_expr(node.args[1], node):
            record("regex", node.args[0])
        if isinstance(node.func, ast.Attribute) and not call and question_expr(node.args[0], node):
            if node.func.attr in {"search", "match", "fullmatch"}:
                record("regex", node.func.value)
                scope = parents.get(node)
                if isinstance(scope, ast.comprehension):
                    target = scope.target
                    iterator = scope.iter
                    if (isinstance(target, (ast.Tuple, ast.List)) and target.elts
                            and py_name(target.elts[-1]) == py_name(node.func.value)
                            and isinstance(iterator, ast.Call) and isinstance(iterator.func, ast.Attribute)
                            and iterator.func.attr == "items"):
                        record("regex", iterator.func.value)
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"startswith", "endswith"}:
            if input_expr(node.func.value) and (in_decision(node) or STRONG_INPUT.search(ast.unparse(node.func.value))):
                record("phrase", node.args[0])

    for node in nodes:
        if not isinstance(node, ast.Compare):
            continue
        for left, operator, right in zip([node.left, *node.comparators], node.ops, node.comparators):
            if isinstance(operator, (ast.In, ast.NotIn)) and input_expr(right):
                if in_decision(node) or STRONG_INPUT.search(ast.unparse(right)):
                    record("phrase", left)
                    parent = parents.get(node)
                    if isinstance(parent, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
                        for generator in parent.generators:
                            if py_name(generator.target) == py_name(left):
                                record("phrase", generator.iter)

    # A pattern used by the matcher and also found by name is still one entry.
    found["phrase"] -= found["regex"]
    return {kind: [(node.lineno, regex_size(node.value) if kind == "regex" else 1)
                   for node in sorted(literals, key=lambda node: (node.lineno, node.col_offset))]
            for kind, literals in found.items() if literals}


def lexical_rules(path, source):
    java = path.endswith(".java")
    input_pattern = INPUT if DECISION_FILE.search(PurePosixPath(path).stem) else STRONG_INPUT_PATTERN
    if path.endswith(".vue"):
        # Preserve source line numbers and scan script blocks only.
        chunks = []
        end = 0
        for script in VUE_SCRIPT.finditer(source):
            chunks.extend(("\n" * source[end:script.start(1)].count("\n"), script[1]))
            end = script.end(1)
        source = "".join(chunks)
    literals = []

    def token(match):
        value = match.group()
        if value.startswith(("//", "/*", "<!--")):
            return "\n" * value.count("\n") + " "
        literals.append((value, source.count("\n", 0, match.start()) + 1))
        return f"@{len(literals) - 1}@" + "\n" * value.count("\n")

    code = (JAVA_TOKEN if java else JS_TOKEN).sub(token, source)
    found = {kind: set() for kind in KINDS}
    slot = r"@(\d+)@"

    def add(kind, *indices):
        found[kind].update(int(index) for index in indices)

    input_matchers = {name.lower() for name in re.findall(
        rf"\b(\w+)\s*\.\s*(?:test|exec|matcher)\s*\(\s*{input_pattern}\b", code, re.I)}
    declarations = re.finditer(r"\b(\w+)\s*=(?!=)\s*(?:(?:Pattern\.compile|new\s+RegExp)\s*\(([^;]+)|"
                               r"(@\d+@)|((?:Arrays\.asList|List\.of|Set\.of|Map\.of(?:Entries)?)?\s*[\[({][^;]+))", code)
    for entry in declarations:
        name, compiled, literal, collection = entry.groups()
        legacy_regex = path.endswith(("/BusinessQueryPhrases.java", "/NamedReadPhrases.java"))
        legacy_fragment = path.endswith("/NamedReadPhrases.java") and name in {
            "POLITE", "QUERY_VERB", "READ", "MATERIAL", "CUSTOMER", "END", "CUSTOMER_END", "NAME_MARKER", "MARKER",
        }
        used_on_input = name.lower() in input_matchers
        if not (legacy_regex or RULE_NAME.search(name) or used_on_input):
            continue
        for index in re.findall(slot, compiled or literal or collection):
            value, _ = literals[int(index)]
            kind = "regex" if value.startswith("/") or compiled or legacy_fragment else "phrase"
            if kind == "regex" or RULE_NAME.search(name):
                add(kind, index)

    if java:
        for match in re.finditer(r"\b(\w+)\.(?:put|addAll|add)\s*\(([^;]*)\)", code):
            name, args = match.groups()
            legacy_question_table = path.endswith("/IntentKnowledgeBase.java") and name.endswith(
                ("Indicators", "Keywords", "Phrases"))
            if not (RULE_NAME.search(name) or legacy_question_table):
                continue
            patterns = re.findall(rf"Pattern\.compile\(\s*{slot}", args)
            if patterns:
                add("regex", *patterns)
            else:
                phrases = re.findall(slot, args)
                if ".put" in match[0] and re.fullmatch(rf"\s*{slot}\s*,\s*{slot}\s*", args):
                    phrases = phrases[:1]
                add("phrase", *phrases)
        for call in re.finditer(rf"\b{input_pattern}\s*\.\s*(contains|matches|startsWith|endsWith)\s*\(\s*{slot}", code, re.I):
            add("regex" if call[1].lower() == "matches" else "phrase", call[2])
        for call in re.finditer(rf"\bPattern\.compile\(\s*{slot}\s*\)\s*\.matcher\(\s*{input_pattern}\b", code, re.I):
            add("regex", call[1])
        for call in re.finditer(rf"\bMap\.(?:of|entry)\s*\(\s*Pattern\.compile\(\s*{slot}", code):
            add("regex", call[1])
    else:
        for call in re.finditer(rf"{slot}\s*\.\s*(?:test|exec)\s*\(\s*{input_pattern}\b|"
                                rf"\b{input_pattern}(?:\.value)?\s*\.\s*(includes|startsWith|endsWith|match|search)\s*\(\s*{slot}", code, re.I):
            add("regex" if call[1] or call[2].lower() in {"match", "search"} else "phrase", call[1] or call[3])
        for literal in re.findall(r"\{([^{}]+)\}", code):
            if re.search(r"\b(?:intent(?:Code)?|questionType|route|capability)\s*:", literal):
                for matcher in re.finditer(rf"\b(?:pattern|regex)\s*:\s*(?:new\s+RegExp\(\s*)?{slot}", literal):
                    add("regex", matcher[1])
                for phrases in re.findall(r"\b(?:keywords|phrases)\s*:\s*\[([^]]*)\]", literal):
                    add("phrase", *re.findall(slot, phrases))
    return {kind: [(line, regex_size(value) if kind == "regex" else 1)
                   for index in sorted(indices) for value, line in [literals[index]] if words(value)]
            for kind, indices in found.items()}


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args]).decode("utf-8")


def inventory(root, ref=None):
    args = ("ls-tree", "-r", "--name-only", "-z", ref) if ref else (
        "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *SOURCES)
    return {path for path in git(root, *args).split("\0") if path and source_file(path)}


def measure(path, source):
    rules = python_rules(path, source) if path.endswith(".py") else lexical_rules(path, source)
    return {kind: (sum(size for _, size in entries), sorted({line for line, _ in entries}))
            for kind, entries in rules.items() if entries}


def configuration(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("route_inventory") is not None:
        raise ValueError("route_inventory is reserved for AUDIT-AI-ENTRIES")
    limits = data["baseline"]
    approved = defaultdict(dict)
    for name, kinds in limits.items():
        if not source_file(name) or not kinds or not kinds.keys() <= KINDS:
            raise ValueError(f"invalid baseline entry: {name}")
        if any(type(limit) is not int or limit <= 0 for limit in kinds.values()):
            raise ValueError(f"invalid baseline count: {name}")
    for entry in data["allowlist"]:
        name, kind, limit = entry["path"], entry["kind"], entry["max"]
        if (not source_file(name) or kind not in KINDS or type(limit) is not int or limit <= 0
                or kind in approved[name] or not entry["reason"].strip()
                or not entry["approval_source"].strip()
                or date.fromisoformat(entry["date"]).isoformat() != entry["date"]):
            raise ValueError(f"invalid approved exception: {name} {kind}")
        approved[name][kind] = limit
    return limits, approved


def changed_sources(root, *refs):
    return set(git(root, "diff", "--no-renames", "--name-only", "-z", *refs, "--", *SOURCES).split("\0"))


def check(root, baseline, base_ref, ref=None):
    limits, approved = configuration(baseline)
    paths = inventory(root, ref)
    if not paths:
        raise ValueError("no production source files found")
    changed = changed_sources(root, base_ref, *([ref] if ref else [])) if base_ref else set()
    base_paths = inventory(root, base_ref) if base_ref else set()
    modified = changed_sources(root, ref) if ref else set()
    errors = 0
    scanned = 0
    totals = Counter()
    for path in sorted(paths):
        file = root / path
        if not ref and not file.exists():  # Unstaged deletion.
            continue
        source = (git(root, "show", f"{ref}:{path}").lstrip("\ufeff")
                  if ref and (path in modified or not file.exists()) else file.read_text(encoding="utf-8-sig"))
        scanned += 1
        current = measure(path, source)
        previous = {}
        if path in changed and path in base_paths:
            previous = measure(path, git(root, "show", f"{base_ref}:{path}").lstrip("\ufeff"))
        for kind, (count, lines) in current.items():
            totals[kind] += count
            limit = limits.get(path, {}).get(kind, 0)
            if base_ref and (path in changed or path not in base_paths):
                limit = min(limit, previous.get(kind, (0, []))[0])
            limit = max(limit, approved.get(path, {}).get(kind, 0))
            if count > limit:
                errors += 1
                print(f"{path}: {kind} {count} > {limit}; lines {','.join(map(str, lines[:12]))}")
    if not scanned:
        raise ValueError("no production source files read")
    print(f"sentence rules: {'FAIL' if errors else 'PASS'}; {scanned} files; "
          f"{totals['regex']} regex entries, {totals['phrase']} phrase entries; {errors} over ceiling")
    return int(bool(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--base-ref", help="also enforce the measured ceiling at this git revision")
    parser.add_argument("--ref", help="scan this git revision instead of the working tree")
    args = parser.parse_args()
    try:
        return check(args.root, args.baseline, args.base_ref, args.ref)
    except (OSError, ValueError, SyntaxError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as exc:
        print(f"sentence rules: ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
