#!/usr/bin/env python3
"""Assemble reviewed PR snapshots and publish the result of the main-owned train."""

import argparse
import datetime as dt
import importlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


SHA = re.compile(r"[a-f0-9]{40}")
BRANCH = re.compile(r"train/\d{8}-\d{4}")
paths = importlib.import_module("changed-paths")
REDLINE = paths.compile_patterns(paths.read_patterns(Path(__file__).with_name("redline-paths.txt")))
MAX_PRS = 10
TRAIN_LABEL = "train"
REVIEW_LABEL = "needs-redline-review"
BOT = "github-actions[bot]"
FAST_CHECKS = {
    "ci.yml": "pr-fast",
    "source-hygiene.yml": "no-literal-nul-bytes",
    "secret-regression.yml": "tracked-secret-scan",
}
TEST_STEPS = {
    "Run pytest": (r"^FAILED\s+(\S+?\.py)(?=::|\s|$)", "backend/python/"),
    "Vitest unit tests": (r"^\s*FAIL\s+(\S+\.(?:spec|test)\.[cm]?[jt]sx?)\b", "web-admin/"),
    "Jest unit tests": (r"^FAIL\s+(\S+\.[cm]?[jt]sx?)\b", "frontend/CretasFoodTrace/"),
}
JAVA_JOBS = (
    "fast-contracts-shard", "postgres-reversal-concurrency-shard", "JPA repository query startup gate",
    "full-suite",
)
JAVA_FAIL = re.compile(
    r"^\[ERROR\] Tests run: \d+, Failures: \d+, Errors: \d+, Skipped: \d+.*? -- in ([\w.$]+)"
)
FULL_JOBS = {
    "pr-lanes", "java-full / full-suite", "jpa / JPA repository query startup gate", "python / pytest",
    "source / PostgreSQL 13 migration compatibility", "source / no-literal-nul-bytes",
    "secret / tracked-secret-scan", "crosslang / field-names", "agentops / factory-agentops-gate",
    "fresh-db / progress", "ops / script-tests", "soft-delete / scan-surface-in-sync",
    "inventory / Tool descriptor inventory drift gate",
}
FAST_SHARDS, PG_SHARDS = 6, 5
PR_LANES = {
    "java-gate-pr.yml": {"fast-contracts", "postgres-reversal-concurrency", "factory-restore-cli"}
    | {f"fast-contracts-shard ({i}/{FAST_SHARDS})" for i in range(FAST_SHARDS)}
    | {f"postgres-reversal-concurrency-shard ({i}/{PG_SHARDS})" for i in range(PG_SHARDS)},
    "web-admin-gate.yml": {"vitest"},
    "rn-gate.yml": {"jest"},
}


def run(*args, check=True, input_text=None, env=None):
    return subprocess.run(args, check=check, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", input=input_text, env=env)


def git(*args):
    return run("git", *args).stdout.strip()


def output(**values):
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as file:
            for key, value in values.items():
                file.write(f"{key}={value}\n")


class Train:
    def __init__(self, args):
        self.args = args
        self.repo = args.repo
        self.organizers = {login.lower() for login in
                           re.split(r"[,\s]+", os.environ.get("RELEASE_TRAIN_ORGANIZERS", "")) if login}
        self.run_url = f"https://github.com/{self.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"

    def organizer_comment(self, comment):
        return (comment.get("user", {}).get("login", "").lower() in self.organizers
                and comment.get("author_association") in {"OWNER", "MEMBER", "COLLABORATOR"})

    def authorize_comment(self, event):
        comment = event.get("comment", {})
        return (event.get("action") == "created"
                and bool(event.get("issue", {}).get("pull_request"))
                and self.organizer_comment(comment)
                and re.fullmatch(r"终审通过(?: [a-f0-9]{40})?", comment.get("body", "").strip()) is not None)

    def api(self, path, *, paginated=False, fields=None, method=None):
        options = ["--paginate", "--slurp"] if paginated else []
        if method:
            options += ["--method", method]
        arguments = [arg for key, value in (fields or {}).items() for arg in ("-f", f"{key}={value}")]
        data = run("gh", "api", *options, f"repos/{self.repo}/{path}", *arguments).stdout
        return json.loads(data) if data else None

    def jobs(self, run_id, attempt):
        pages = self.api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100", paginated=True)
        jobs = [job for page in pages for job in page["jobs"]]
        if not pages or len(jobs) != pages[0]["total_count"]:
            raise ValueError(f"Incomplete Actions job list for {run_id}/{attempt}")
        return jobs

    def workflow_run(self, pr, workflow):
        head = pr["head"]
        runs = self.api(
            f"actions/workflows/{workflow}/runs?event=pull_request&head_sha={head['sha']}&per_page=30"
        )["workflow_runs"]
        matching = [item for item in runs if item["head_branch"] == head["ref"]
                    and item["head_repository"] and item["head_repository"]["full_name"] == head["repo"]["full_name"]
                    and item["created_at"] >= pr["created_at"]]
        return max(matching, key=lambda item: item["id"], default=None)

    def fast_green(self, pr):
        for workflow, check in FAST_CHECKS.items():
            latest = self.workflow_run(pr, workflow)
            if not latest or latest["conclusion"] != "success":
                return False
            jobs = self.jobs(latest["id"], latest["run_attempt"])
            if not any(job["name"] == check and job["conclusion"] == "success" for job in jobs):
                return False
        return True

    def reviewed(self, pr, comments):
        number, head = pr["number"], pr["head"]["sha"]
        reviews = self.api(f"pulls/{number}/reviews?per_page=100", paginated=True)
        latest = {}
        for page in reviews:
            for review in page:
                if review["author_association"] in {"OWNER", "MEMBER", "COLLABORATOR"}:
                    if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
                        latest[review["user"]["login"].lower()] = review
        if any(review["state"] == "CHANGES_REQUESTED" for review in latest.values()):
            return False
        if any(review["state"] == "APPROVED" and review["commit_id"] == head
               and login in self.organizers for login, review in latest.items()):
            return True
        approvals = [comment for comment in comments if self.organizer_comment(comment)]
        if any(comment["body"].strip() == f"终审通过 {head}" for comment in approvals):
            return True
        plain = [comment for comment in approvals if comment["body"].strip() == "终审通过"]
        run = self.workflow_run(pr, "ci.yml") if plain else None
        return bool(run and any(comment["created_at"] > run["created_at"] for comment in plain))

    def set_labels(self, number, current, *, admit=False, review=False):
        if self.args.dry_run:
            print(f"#{number} 标签预演 · train={admit} needs-redline-review={review}")
            return
        for label, wanted in ((TRAIN_LABEL, admit), (REVIEW_LABEL, review)):
            if wanted and label not in current:
                run("gh", "api", "--method", "POST", f"repos/{self.repo}/issues/{number}/labels",
                    "-f", f"labels[]={label}")
            if not wanted and label in current:
                self.api(f"issues/{number}/labels/{label}", method="DELETE")

    def ensure_labels(self):
        pages = self.api("labels?per_page=100", paginated=True)
        existing = {label["name"] for page in pages for label in page}
        for name, color in ((TRAIN_LABEL, "1D76DB"), (REVIEW_LABEL, "B60205"), ("full-ci", "0E8A16")):
            if name not in existing:
                self.api("labels", fields={"name": name, "color": color})

    def current_pr(self, number):
        pr = self.api(f"pulls/{number}")
        if pr["mergeable"] is None and pr["state"] == "open":
            # GitHub computes mergeability asynchronously on the first request.
            time.sleep(2)
            pr = self.api(f"pulls/{number}")
        return pr

    def open_prs(self):
        if self.args.pr:
            return sorted(set(self.args.pr))
        if self.args.dry_run:
            prs = self.api("pulls?state=open&base=main&sort=created&direction=desc&per_page=3")
            return sorted(pr["number"] for pr in prs)
        pages = self.api("pulls?state=open&base=main&per_page=100", paginated=True)
        return sorted(pr["number"] for page in pages for pr in page)

    def candidate(self, number, base):
        pr = self.current_pr(number)
        head_info = pr["head"]
        if (head_info.get("repo") or {}).get("full_name") != self.repo:
            return None, "列车仅接受本仓库分支的 PR"
        head = head_info["sha"]
        if (pr["state"] != "open" or pr["draft"] or pr["base"]["ref"] != "main"
                or head_info["ref"].startswith("train/")):
            return None, "PR 要求为指向 main 的开放非草稿"
        labels = {label["name"] for label in pr["labels"]}
        if not SHA.fullmatch(head):
            raise ValueError(f"Invalid PR head for #{number}")
        git("fetch", "--no-tags", "origin", f"refs/pull/{number}/head")
        if git("rev-parse", "FETCH_HEAD") != head:
            return None, "读到的 PR 头已更新"
        changed = git("diff", "--name-only", "--no-renames", f"{base}...{head}").splitlines()
        is_redline = any(paths.matches(path, REDLINE) for path in changed)
        comments = [comment for page in self.api(f"issues/{number}/comments?per_page=100", paginated=True)
                    for comment in page]
        if is_redline and not self.reviewed(pr, comments):
            self.set_labels(number, labels, review=True)
            return None, "缺当前头提交的终审"
        if any(comment["user"]["login"] == BOT and f"<!-- train-exclude:{head} -->" in comment["body"]
               for comment in comments):
            return None, "当前头提交已被踢出列车"
        if pr["mergeable"] is not True:
            return None, "与 main 有冲突" if pr["mergeable"] is False and TRAIN_LABEL in labels else "未确认可合并"
        if not self.fast_green(pr):
            return None, "当前头提交的快检查或源码安全检查未全绿"
        self.set_labels(number, labels, admit=True)
        return head, ""

    def conflict(self, number):
        print(f"#{number} 本车冲突，下车")
        if not self.args.dry_run:
            self.api(f"issues/{number}/comments", fields={"body": f"本车冲突，下车\n\n{self.run_url}"})

    def assemble(self, previous=None, drop=None):
        if previous is None:
            git("fetch", "--no-tags", "origin", "refs/heads/main")
            base = git("rev-parse", "FETCH_HEAD")
            if not self.args.dry_run and base != os.environ["GITHUB_SHA"]:
                raise ValueError("main advanced since this workflow was created")
            candidates = []
            for number in self.open_prs():
                head, reason = self.candidate(number, base)
                if head:
                    candidates.append({"number": number, "head": head})
                    if len(candidates) == MAX_PRS:
                        break
                elif reason == "与 main 有冲突":
                    self.conflict(number)
                else:
                    print(f"#{number} 未上车 · {reason}")
        else:
            base = previous["base"]
            if git("ls-remote", "origin", "refs/heads/main").split()[0] != base:
                raise ValueError("main advanced before retry")
            git("fetch", "--no-tags", "origin", f"refs/heads/{previous['branch']}")
            if git("rev-parse", "FETCH_HEAD") != previous["sha"]:
                raise ValueError("First train ref moved before retry")
            candidates = []
            if drop not in {entry["number"] for entry in previous["prs"]}:
                raise ValueError("Retry exclusion is missing from the first train")
            for entry in previous["prs"]:
                if entry["number"] == drop:
                    continue
                head, reason = self.candidate(entry["number"], base)
                if head != entry["head"]:
                    raise ValueError(f"#{entry['number']} changed eligibility before retry: {reason}")
                candidates.append(entry)

        head, onboard = base, []
        for entry in candidates:
            number, pr_head = entry["number"], entry["head"]
            if run("git", "merge-base", "--is-ancestor", pr_head, head, check=False).returncode == 0:
                print(f"#{number} 已在候选历史中，跳过重复合入")
                continue
            result = run("git", "merge-tree", "--write-tree", head, pr_head, check=False)
            if result.returncode == 1:
                self.conflict(number)
                continue
            result.check_returncode()
            tree = result.stdout.splitlines()[0]
            if not SHA.fullmatch(tree):
                raise ValueError("git merge-tree returned no tree")
            if tree == git("rev-parse", f"{head}^{{tree}}"):
                print(f"#{number} 变更已在候选树中，跳过重复合入")
                continue
            head = git("-c", "user.name=cretas-release-train", "-c", "user.email=ci@cretas.local",
                       "commit-tree", tree, "-p", head, "-p", pr_head, "-m", f"Train merge PR #{number}")
            onboard.append({"number": number, "head": pr_head, "merge": head})
        if self.args.dry_run or not onboard:
            print(f"TRAIN_DRY_RUN={str(self.args.dry_run).lower()} BASE={base} SHA={head} PRS={json.dumps(onboard)}")
            return
        self.admin_env()
        timestamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
        while True:
            branch = timestamp.strftime("train/%Y%m%d-%H%M")
            if not git("ls-remote", "origin", f"refs/heads/{branch}"):
                break
            timestamp += dt.timedelta(minutes=1)
        git("push", "origin", f"{head}:refs/heads/{branch}")
        manifest = {"sha": head, "base": base, "branch": branch, "prs": onboard}
        self.open_train_pr(manifest)
        output(sha=head, base=base, manifest=json.dumps(manifest, separators=(",", ":")))
        print(f"TRAIN_ASSEMBLED={json.dumps(manifest, ensure_ascii=False)}")

    def attribute(self, manifest):
        jobs = self.jobs(os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
        failed = [job for job in jobs if job["name"].startswith("first-ci / ")
                  and job["conclusion"] not in {"success", "skipped"}]
        if any(job["name"] == "first-ci / pr-lanes" for job in failed):
            external = self.pr_lane_jobs(manifest)
            if external is None:
                raise ValueError("列车 PR 分片尚未结束")
            errors = [job for job in external if job["conclusion"] != "success"]
            if not errors:
                raise ValueError("列车 PR 分片失败缺少具体作业")
            failed = [job for job in failed if job["name"] != "first-ci / pr-lanes"] + errors
        owners = set()
        attributable = [job for job in failed if job["name"].split(" / ")[-1]
                        not in {"fast-contracts", "postgres-reversal-concurrency"}]
        failures = set()
        if not attributable:
            raise ValueError("缺少可反查的失败 job")
        for job in attributable:
            if job["conclusion"] != "failure":
                raise ValueError(f"作业没有测试失败结论 · {job['name']} · {job['conclusion']}")
            logs = run("gh", "api", f"repos/{self.repo}/actions/jobs/{job['id']}/logs").stdout
            log = re.sub(r"(?m)^\d{4}-\d\d-\d\dT\S+ ", "", logs)
            log = re.sub(r"\x1b\[[0-9;]*m", "", log)
            job_name = job["name"].split(" / ")[-1]
            files = set()
            for step in job.get("steps", []):
                if step["conclusion"] != "failure" or step["name"] not in TEST_STEPS:
                    continue
                pattern, prefix = TEST_STEPS[step["name"]]
                for name in re.findall(pattern, log, re.MULTILINE):
                    name = name.removeprefix("./")
                    files.add(name if name.startswith(prefix) else prefix + name)
            if job_name.startswith(JAVA_JOBS):
                for line in log.splitlines():
                    if match := JAVA_FAIL.match(line):
                        name = match.group(1).split("$")[0].replace(".", "/")
                        files.add(f"backend/java/cretas-api/src/test/java/{name}.java")
            if not files:
                raise ValueError(f"缺少失败测试文件或类 · {job['name']}")
            for file in sorted(files):
                owners.add(self.find_pr(manifest, file))
                failures.add(file)
        if len(owners) != 1:
            raise ValueError(f"失败无法唯一归属 · {sorted(owners)}")
        drop = owners.pop()
        output(drop=drop, failed_tests=json.dumps(sorted(failures), separators=(",", ":")))
        print(f"TRAIN_ATTRIBUTION=PR #{drop}")

    def exclude(self, manifest, number):
        entry = next(pr for pr in manifest["prs"] if pr["number"] == number)
        reasons = json.loads(os.environ["FAILED_TESTS"])
        if not reasons or not all(isinstance(path, str) for path in reasons):
            raise ValueError("Missing failure test names")
        if self.current_pr(number)["head"]["sha"] != entry["head"]:
            return
        marker = f"<!-- train-exclude:{entry['head']} -->"
        self.api(f"issues/{number}/comments", fields={
            "body": f"整车失败，下车。失败测试：\n\n" + "\n".join(f"- `{path}`" for path in reasons)
                    + f"\n\n{self.run_url}\n\n{marker}",
        })
        labels = {label["name"] for label in self.current_pr(number)["labels"]}
        self.set_labels(number, labels)

    def check_main_rules(self):
        rules = self.api("rules/branches/main")
        contexts = {"pr-fast", "release-train"}
        active = [rule["parameters"] for rule in rules if rule["type"] == "required_status_checks"]
        if not any(rule["strict_required_status_checks_policy"] and contexts <= {
            check["context"] for check in rule["required_status_checks"] if check.get("integration_id") == 15368
        } for rule in active):
            raise ValueError("protect-main does not enforce the strict train contexts")

    def admin_env(self):
        if not (token := os.environ.get("RELEASE_TRAIN_ADMIN_TOKEN")):
            raise ValueError("Missing RELEASE_TRAIN_ADMIN_TOKEN")
        return dict(os.environ, GH_TOKEN=token)

    def train_title(self, manifest):
        onboard = " ".join("#" + str(entry["number"]) for entry in manifest["prs"])
        return f"Release {manifest['branch']} ({onboard})"

    def open_train_pr(self, manifest):
        branch, base, sha = (manifest[k] for k in ("branch", "base", "sha"))
        result = run("gh", "pr", "create", "--repo", self.repo, "--base", "main", "--head", branch,
                     "--title", self.train_title(manifest), "--body", f"Train SHA: {sha}\nBase: {base}\n\n{self.run_url}",
                     env=self.admin_env())
        manifest["train_pr"] = int(result.stdout.strip().rsplit("/", 1)[-1])

    def pr_lane_jobs(self, manifest):
        pr = self.current_pr(manifest["train_pr"])
        if pr["state"] != "open" or pr["head"]["sha"] != manifest["sha"] or pr["base"]["sha"] != manifest["base"]:
            raise ValueError("Train PR HEAD or main BASE changed")
        selected = []
        for workflow, required in PR_LANES.items():
            latest = self.workflow_run(pr, workflow)
            if not latest or latest["status"] != "completed":
                return None
            jobs = self.jobs(latest["id"], latest["run_attempt"])
            by_name = {job["name"]: job for job in jobs}
            if missing := required - by_name.keys():
                raise ValueError(f"{workflow} missing expected train PR jobs: {sorted(missing)}")
            selected.extend(by_name[name] for name in sorted(required))
            print(f"TRAIN_PR_LANE {workflow} {latest['html_url']}")
        return selected

    def wait_lanes(self, manifest):
        deadline = time.monotonic() + 38 * 60
        while time.monotonic() < deadline:
            jobs = self.pr_lane_jobs(manifest)
            if jobs is not None:
                for job in jobs:
                    print(f"TRAIN_PR_JOB {job['name']} {job['conclusion']} {job['started_at']} {job['completed_at']}")
                if not all(job["conclusion"] == "success" for job in jobs):
                    raise ValueError("Train PR full lanes failed")
                if self.fast_green(self.current_pr(manifest["train_pr"])):
                    return 0
            time.sleep(20)
        raise ValueError("Timed out waiting for exact train PR lanes")

    def merge(self, manifest):
        self.check_main_rules()
        branch, base, sha = (manifest[k] for k in ("branch", "base", "sha"))
        title = self.train_title(manifest)
        description = f"Train SHA: {sha}\nBase: {base}\n\n{self.run_url}"
        number = manifest["train_pr"]
        pr = self.current_pr(number)
        if pr["state"] != "open" or pr["head"]["sha"] != sha or pr["base"]["sha"] != base or not self.fast_green(pr):
            raise ValueError(f"#{number} exact train PR checks are stale or did not pass")
        if not (jobs := self.pr_lane_jobs(manifest)) or not all(job["conclusion"] == "success" for job in jobs):
            raise ValueError(f"#{number} exact full PR lanes are no longer green")
        for entry in manifest["prs"]:
            head, reason = self.candidate(entry["number"], base)
            if head != entry["head"]:
                raise ValueError(f"Original PR #{entry['number']} changed since assembly: {reason}")
        self.check_main_rules()
        if self.current_pr(number)["base"]["sha"] != base:
            raise ValueError("main moved immediately before train merge")
        statuses = self.api(f"commits/{sha}/status")["statuses"]
        if not any(status["context"] == "release-train" and status["state"] == "success"
                   and status["target_url"] == self.run_url for status in statuses):
            raise ValueError("Current train SHA has no success status from this run")
        run("gh", "pr", "merge", str(number), "--repo", self.repo, "--squash",
            "--match-head-commit", sha, "--subject", title, "--body", description, env=self.admin_env())
        merged = self.current_pr(number)
        if not merged["merged"]:
            raise ValueError(f"#{number} did not merge")
        main_sha = merged["merge_commit_sha"]
        manifest["main_sha"] = main_sha
        published = self.api(f"git/commits/{main_sha}")
        candidate = self.api(f"git/commits/{sha}")
        if [parent["sha"] for parent in published["parents"]] != [base] or published["tree"] != candidate["tree"]:
            raise ValueError(f"Train merged as {main_sha} with unexpected base or tree")
        for entry in manifest["prs"]:
            original_number = entry["number"]
            original = self.current_pr(original_number)
            if original["state"] == "open" and original["head"]["sha"] == entry["head"]:
                self.api(f"issues/{original_number}/comments", fields={
                    "body": f"已随 {branch} 合入 main（#{number}）。main SHA：`{main_sha}`。",
                })
                self.api(f"pulls/{original_number}", fields={"state": "closed"}, method="PATCH")
            else:
                print(f"#{original_number} 变化，保留当前状态供 organizer 核对")
        manifest["train_pr"] = number
        output(merged=main_sha)
        return self.receipt("整车通过并已 squash 合入 main", manifest, fail=False)

    @staticmethod
    def find_pr(manifest, file):
        matches = git("log", "--first-parent", "--diff-merges=first-parent", "--format=%H",
                      f"{manifest['base']}..{manifest['sha']}", "--", file).splitlines()
        matching = [entry["number"] for entry in manifest["prs"] if entry["merge"] in matches]
        print(f"TRAIN_FAILURE_FILE={file} PRS={matching}")
        if len(set(matching)) != 1:
            raise ValueError(f"失败测试文件没有唯一 PR · {file}")
        return matching[0]

    def complete(self, first, retry):
        manifest = None
        if os.environ["FIRST_RESULT"] == "success":
            manifest, prefix = first, "first-ci / "
        elif os.environ["RETRY_RESULT"] == "success":
            manifest, prefix = retry, "retry-ci / "
        if manifest and manifest["prs"]:
            jobs = self.jobs(os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
            green = {job["name"].removeprefix(prefix) for job in jobs
                     if job["name"].startswith(prefix) and job["conclusion"] == "success"}
            if missing := FULL_JOBS - green:
                print(f"TRAIN_REQUIRED_JOBS_MISSING={sorted(missing)}")
                return self.receipt("停车 · 存在缺失或未完成的整车门禁", manifest, fail=True)
            current = git("ls-remote", "origin", "refs/heads/main").split()[0]
            train_sha = git("ls-remote", "origin", f"refs/heads/{manifest['branch']}").split()
            if current == manifest["base"] and train_sha and train_sha[0] == manifest["sha"]:
                self.api(f"statuses/{manifest['sha']}", fields={
                    "state": "success", "context": "release-train", "target_url": self.run_url,
                    "description": "Exact train SHA passed the full CI suite",
                })
                if os.environ.get("AUTO_MERGE") == "1":
                    return self.merge(manifest)
                return self.receipt("全套 CI 绿，已发布试运行状态", manifest, fail=False)
            return self.receipt("停车 · main 或候选分支已变化", manifest, fail=True)
        if first or os.environ["ASSEMBLY_RESULT"] != "success":
            return self.receipt("停车 · 组车、失败归属或整车测试未通过", retry or first, fail=True)
        return self.receipt("无符合条件的 PR", None, fail=False)

    def receipt(self, result, manifest, fail):
        branch = manifest["branch"] if manifest else ""
        train_id = branch.split("/", 1)[-1] or os.environ["GITHUB_RUN_ID"]
        detail = [
            f"# TRAIN-{train_id}", "", result, "", self.run_url,
            f"- 车次分支：{branch or '无'}",
            f"- Base SHA：{manifest['base'] if manifest else '无'}",
            f"- Train SHA：{manifest['sha'] if manifest else '无'}",
            f"- 所含 PR：{' '.join('#' + str(pr['number']) for pr in manifest['prs']) if manifest else '无'}",
            f"- 第一轮：{os.environ['FIRST_RESULT']}",
            f"- 重组：{os.environ['RETRY_RESULT']}",
            f"- 踢出：{os.environ.get('DROPPED_PR') or '无'}",
            f"- Train PR：{manifest.get('train_pr', '无') if manifest else '无'}",
            f"- Main SHA：{manifest.get('main_sha', '无') if manifest else '无'}",
        ]
        body = "\n".join(detail) + "\n"
        print(body)
        Path("outbox").mkdir(exist_ok=True)
        Path(f"outbox/TRAIN-{train_id}.md").write_text(body, encoding="utf-8")
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            file.write(body)
        return int(fail)


def manifest_from(key):
    if not (raw := os.environ.get(key)):
        return None
    manifest = json.loads(raw)
    if not BRANCH.fullmatch(manifest["branch"]) or not all(
        SHA.fullmatch(sha) for sha in (manifest["base"], manifest["sha"],
                                     *(entry["merge"] for entry in manifest["prs"]),
                                     *(entry["head"] for entry in manifest["prs"]))
    ):
        raise ValueError("Malformed train manifest")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "cretasfuture-ai/cretas"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--pr", type=int, action="append")
    parser.add_argument("phase", choices=["authorize-comment", "assemble", "attribute", "retry", "wait-lanes", "complete"],
                        nargs="?", default="assemble")
    args = parser.parse_args()
    if not args.dry_run and (os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("GITHUB_REF") != "refs/heads/main"):
        parser.error("Writing train refs or statuses requires the main release-train workflow")
    if args.pr and not args.dry_run:
        parser.error("--pr is only available in a dry run")
    if args.dry_run and args.phase != "assemble":
        parser.error("--dry-run only assembles")
    train = Train(args)
    first = retry = None
    try:
        if args.phase == "authorize-comment":
            event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
            allowed = os.environ.get("GITHUB_EVENT_NAME") == "issue_comment" and train.authorize_comment(event)
            output(allowed=str(allowed).lower())
        elif args.phase == "assemble":
            if not args.dry_run and not train.organizers:
                raise ValueError("RELEASE_TRAIN_ORGANIZERS is empty")
            if not args.dry_run:
                train.ensure_labels()
            train.assemble()
        elif args.phase == "attribute":
            first = manifest_from("FIRST_MANIFEST")
            if first:
                git("fetch", "--no-tags", "origin", f"refs/heads/{first['branch']}")
                if git("rev-parse", "FETCH_HEAD") != first["sha"]:
                    raise ValueError("First train ref moved")
                train.attribute(first)
        elif args.phase == "retry":
            first, drop = manifest_from("FIRST_MANIFEST"), int(os.environ["DROPPED_PR"])
            train.exclude(first, drop)
            train.assemble(first, drop)
        elif args.phase == "wait-lanes":
            return train.wait_lanes(manifest_from("FIRST_MANIFEST"))
        else:
            first = manifest_from("FIRST_MANIFEST")
            retry = manifest_from("RETRY_MANIFEST")
            return train.complete(first, retry)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"::error::{getattr(exc, 'stderr', None) or str(exc)}", file=sys.stderr)
        if args.phase == "complete":
            manifest = retry or first
            result = ("停车 · main 已合入，后续核验或回填失败" if manifest and manifest.get("main_sha")
                      else "停车 · 无法核验或发布列车结果")
            return train.receipt(result, manifest, fail=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
