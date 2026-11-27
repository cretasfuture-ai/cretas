"""Exercise selection and Git attribution against real disposable commits."""

import contextlib
import importlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/ci"))
train = importlib.import_module("release-train")
fast = importlib.import_module("pr-fast-select")


def git(*args):
    return train.git(*args)


class ReleaseTrainTest(unittest.TestCase):
    def test_train_only_accepts_same_repository_heads(self):
        runner = train.Train(SimpleNamespace(repo="fixture/train", dry_run=True))
        head = "a" * 40
        pr = {"number": 42, "state": "open", "draft": False, "base": {"ref": "main"},
              "head": {"sha": head, "ref": "topic", "repo": {"full_name": "fixture/train"}},
              "labels": [{"name": "train"}], "mergeable": True}
        with patch.object(runner, "fast_green", return_value=True) as fast_green, \
                patch.object(runner, "reviewed", return_value=True) as reviewed, \
                patch.object(runner, "api", return_value=[[]]) as api, \
                patch.object(runner, "set_labels") as labels, patch.object(train, "git") as source:
            for repo in ({"full_name": "outside/train"}, {"full_name": "fixture/train-fork"}, {}, None):
                with self.subTest(repo=repo), patch.object(
                    runner, "current_pr", return_value={**pr, "head": {**pr["head"], "repo": repo}},
                ):
                    self.assertEqual(runner.candidate(42, "b" * 40),
                                     (None, "列车仅接受本仓库分支的 PR"))
            source.assert_not_called()
            fast_green.assert_not_called()
            reviewed.assert_not_called()
            api.assert_not_called()
            labels.assert_not_called()

            source.side_effect = ["", head, "web-admin/src/components/Ordinary.vue"]
            with patch.object(runner, "current_pr", return_value=pr):
                self.assertEqual(runner.candidate(42, "b" * 40), (head, ""))
            fast_green.assert_called_once_with(pr)
            labels.assert_called_once_with(42, {"train"}, admit=True)

    def test_redline_paths_cover_auth_config_and_dependency_manifests(self):
        examples = (
            "backend/java/cretas-api/src/main/java/com/cretas/aims/config/JwtAuthInterceptor.java",
            "backend/java/cretas-api/src/main/java/com/cretas/aims/utils/JwtUtil.java",
            "backend/java/cretas-api/src/main/java/com/cretas/aims/utils/AuthContext.java",
            "backend/java/cretas-api/src/main/java/com/cretas/aims/utils/SecurityUtils.java",
            "backend/java/cretas-api/src/main/java/com/cretas/aims/utils/TenantResolver.java",
            "backend/java/cretas-api/src/main/java/com/cretas/aims/config/WebConfiguration.java",
            "backend/java/cretas-api/pom.xml",
            "pom.xml",
            "web-admin/package.json",
            "web-admin/package-lock.json",
            "frontend/yarn.lock",
            "frontend/pnpm-lock.yaml",
            "bun.lockb",
            "web-admin/npm-shrinkwrap.json",
        )
        for path in examples:
            with self.subTest(path=path):
                self.assertTrue(train.paths.matches(path, train.REDLINE))
        self.assertFalse(train.paths.matches("web-admin/src/components/Ordinary.vue", train.REDLINE))

    def test_only_an_organizer_approval_comment_can_dispatch(self):
        with patch.dict(os.environ, {"RELEASE_TRAIN_ORGANIZERS": "alex, REVIEW-OWNER  second"}):
            runner = train.Train(SimpleNamespace(repo="fixture/train", dry_run=True))
        comment = {"body": "终审通过", "user": {"login": "review-owner"}, "author_association": "MEMBER"}
        event = {"action": "created", "issue": {"pull_request": {"url": "pr"}}, "comment": comment}
        self.assertTrue(runner.authorize_comment(event))
        self.assertTrue(runner.authorize_comment({**event, "comment": {**comment, "body": "终审通过 " + "a" * 40}}))
        for change in ({"user": {"login": "review"}}, {"user": {"login": "review-owner2"}},
                       {"author_association": "NONE"}, {"body": "终审通过吗"}):
            with self.subTest(change=change):
                self.assertFalse(runner.authorize_comment({**event, "comment": {**comment, **change}}))
        self.assertFalse(runner.authorize_comment({**event, "issue": {}}))

    def test_unmapped_java_path_uses_every_fast_contract_once(self):
        unmapped = fast.JAVA + "src/main/java/com/cretas/aims/service/NoMappingTrainProbeService.java"
        mode, selected, missing = fast.select(fast.JAVA, [unmapped])
        self.assertEqual((mode, selected, missing), ("full", [], [unmapped]))
        matrix = fast.java_matrix(mode, selected)
        expected = subprocess.check_output(
            [sys.executable, str(ROOT / "scripts/ci/shard-tests.py"), "--list",
             str(ROOT / "scripts/ci/java-gate-fast-patterns.txt")], text=True,
        ).strip().split(",")
        actual = [name for entry in matrix for name in entry["tests"].split(",")]
        self.assertEqual(len(matrix), 4)
        self.assertCountEqual(actual, expected)
        print(f"PR_FAST_FALLBACK=4 shards, {len(actual)} classes, same selector as existing gate")

    def test_mapped_java_test_uses_targeted_lane(self):
        changed = next(iter(fast.tracked_tests(fast.JAVA)))
        mode, selected, missing = fast.select(fast.JAVA, [changed.as_posix()])
        self.assertEqual((mode, selected, missing), ("targeted", [changed.stem], []))
        self.assertEqual(fast.java_matrix(mode, selected), [{"shard": "targeted", "tests": changed.stem}])

    def test_dry_run_conflict_order_and_unique_attribution(self):
        with tempfile.TemporaryDirectory(prefix="train-git-") as directory:
            original = Path.cwd()
            os.chdir(directory)
            try:
                git("init", "-b", "main")
                git("config", "user.name", "Train Fixture")
                git("config", "user.email", "train@fixture.invalid")
                (path := Path("test_service.py")).write_text("base\n", encoding="utf-8")
                git("add", ".")
                git("commit", "-m", "base")
                base = git("rev-parse", "HEAD")
                git("remote", "add", "origin", ".")
                prs = {}
                for number, name in ((2, "test_service.py"), (3, "test_service.py"), (4, "other_test.py")):
                    git("checkout", "-b", f"pr{number}", base)
                    Path(name).write_text(f"PR {number}\n", encoding="utf-8")
                    git("add", ".")
                    git("commit", "-m", f"PR {number}")
                    prs[number] = git("rev-parse", "HEAD")
                git("checkout", "main")
                runner = train.Train(SimpleNamespace(repo="fixture/train", dry_run=True, pr=[4, 2, 3]))
                with patch.object(runner, "candidate", side_effect=lambda n, _: (prs[n], "")), \
                        patch.object(runner, "api", side_effect=AssertionError("dry run attempted an API write")), \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    runner.assemble()
                self.assertIn("#3 本车冲突，下车", out.getvalue())
                reading = re.search(r"SHA=([a-f0-9]{40}) PRS=(.+)", out.getvalue())
                self.assertIsNotNone(reading)
                sha, records = reading.groups()
                onboard = json.loads(records)
                self.assertEqual([pr["number"] for pr in onboard], [2, 4])
                for pr in onboard:
                    self.assertEqual(git("rev-parse", f"{pr['merge']}^2"), prs[pr["number"]])
                self.assertEqual(git("rev-parse", "HEAD"), base)
                self.assertEqual(path.read_text(encoding="utf-8"), "base\n")
                self.assertFalse(git("branch", "--list", "train/*"))
                manifest = {"base": base, "sha": sha, "prs": onboard}
                self.assertEqual(runner.find_pr(manifest, "test_service.py"), 2)
                with self.assertRaises(ValueError):
                    runner.find_pr(manifest, "unchanged_test.py")
            finally:
                os.chdir(original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
