#!/usr/bin/env python3
"""Select affected tests against the actual PR merge tree, with module fallback."""

import argparse
import importlib
import json
import re
import subprocess
from pathlib import Path


paths = importlib.import_module("changed-paths")
shards = importlib.import_module("shard-tests")
CI = Path(__file__).resolve().parent
JAVA = "backend/java/cretas-api/"
WEB = "web-admin/"
PYTHON = "backend/python/"
MODULES = {JAVA: "java-gate-pr", WEB: "web-admin-gate", PYTHON: "python-gate"}


def tracked_tests(module):
    tracked = subprocess.check_output(["git", "ls-files", "-z", module])
    files = [Path(name) for name in tracked.decode().split("\0") if name]
    if module == JAVA:
        return [p for p in files if "/src/test/java/" in p.as_posix()
                and re.search(r"(?:Test|Tests|IT)\.java$", p.name) and p.is_file()]
    if module == WEB:
        return [p for p in files if re.search(r"\.(spec|test)\.[cm]?[jt]sx?$", p.name)
                and p.is_file() and not {"e2e", "node_modules"}.intersection(p.parts)]
    ignored = {line.split("#", 1)[0].strip() for line in
               Path(PYTHON, "ci-gate-excludes.txt").read_text(encoding="utf-8").splitlines()}
    ignored.add("tests/test_data_accuracy.py")
    return [p for p in files if re.fullmatch(r"(test_.*|.*_test)\.py", p.name) and p.is_file()
            and p.relative_to(PYTHON).as_posix() not in ignored]


def select(module, changed):
    pats = paths.compile_patterns(paths.read_patterns(CI / "trigger-paths" / (MODULES[module] + ".txt")))
    relevant = [path for path in changed or [] if paths.matches(path, pats)]
    if changed and not relevant:
        return "none", [], []
    tests = tracked_tests(module) if relevant else []
    by_path = {test.as_posix(): test for test in tests}
    selected, missing = set(), []
    for file in relevant:
        if file in by_path:
            selected.add(by_path[file])
            continue
        name = Path(file).stem
        matches = []
        if module == JAVA and file.startswith(JAVA + "src/main/java/") and file.endswith(".java"):
            matches = [test for test in tests if test.stem.startswith(name)]
        elif module == WEB and file.startswith(WEB + "src/") and Path(file).suffix in {".vue", ".ts", ".tsx", ".js"}:
            matches = [test for test in tests if test.stem.split(".")[0] == name]
        elif module == PYTHON and file.startswith(PYTHON) and file.endswith(".py") and name not in {"__init__", "conftest"}:
            matches = [test for test in tests if test.stem in {f"test_{name}", f"{name}_test"}]
        selected.update(matches)
        if not matches:
            missing.append(file)
    if missing or not selected:
        return "full", [], missing
    if module == JAVA:
        return "targeted", sorted({test.stem for test in selected}), []
    return "targeted", sorted(test.relative_to(module).as_posix() for test in selected), []


def java_matrix(mode, selected):
    if mode == "none":
        return [{"shard": "compile", "tests": ""}]
    if mode == "targeted":
        return [{"shard": "targeted", "tests": ",".join(selected)}]
    names, empty = shards.matched(shards.read_patterns(CI / "java-gate-fast-patterns.txt"),
                                 shards.all_classes(JAVA + "src/test/java"))
    if empty or not names:
        raise SystemExit(f"Invalid fast-contracts selector: patterns without classes={empty}")
    weights = shards.read_weights(shards.WEIGHTS_FILE)
    owner = (shards.assign_balanced(names, 4, weights) if weights is not None else
             {name: shards.shard_of(name, 4) for name in names})
    matrix = [{"shard": f"full-{i}", "tests": ",".join(n for n in names if owner[n] == i)} for i in range(4)]
    if not all(entry["tests"] for entry in matrix):
        raise SystemExit("A fast-contracts fallback shard is empty")
    return matrix


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--changed-file", action="append", help="Explicit diff input for local controls")
    args = parser.parse_args()
    changed = args.changed_file
    if changed is None:
        changed, warning = paths.changed_files(args.base, "HEAD") if args.base else (None, "missing base")
        if warning:
            print(f"::warning::PR fast diff unavailable ({warning}); run all module fallbacks")
    output = {}
    for key, module in (("java", JAVA), ("web", WEB), ("python", PYTHON)):
        mode, selected, missing = select(module, changed)
        print(f"PR_FAST {key} mode={mode} matched={len(selected)} unmapped={json.dumps(missing)}")
        output[f"{key}_mode"] = mode
        if key == "java":
            matrix = java_matrix(mode, selected)
            print(f"PR_FAST java shards={len(matrix)} classes={sum(len(row['tests'].split(',')) for row in matrix if row['tests'])}")
            output["java_matrix"] = json.dumps(matrix, separators=(",", ":"))
        else:
            output[f"{key}_tests"] = json.dumps(selected, separators=(",", ":"))
    if args.output:
        with args.output.open("a", encoding="utf-8") as out:
            for key, value in output.items():
                out.write(f"{key}={value}\n")


if __name__ == "__main__":
    main()
