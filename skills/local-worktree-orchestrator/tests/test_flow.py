#!/usr/bin/env python3
"""End-to-end tests for the local batch state machine."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import common  # noqa: E402


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.env = os.environ.copy()
        self.env["HOME"] = str(self.home)
        self._git("init", "-b", "main")
        self._git("config", "user.name", "Test")
        self._git("config", "user.email", "test@example.com")
        (self.repo / "README.md").write_text("init\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def _git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args], cwd=str(cwd or self.repo), check=True,
            capture_output=True, text=True,
        )

    def _raw(self, script, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT_DIR / script), *args],
            text=True, capture_output=True, env=self.env,
        )

    def _run(self, script, *args):
        result = self._raw(script, *args)
        if result.returncode:
            self.fail(f"{script} failed\nstdout={result.stdout}\nstderr={result.stderr}")
        return result

    def _manifest_path(self):
        matches = list(self.home.rglob("manifest.json"))
        self.assertEqual(len(matches), 1, matches)
        return matches[0]

    def _manifest(self):
        return json.loads(self._manifest_path().read_text(encoding="utf-8"))

    def _write_config(self, text):
        parallel_root = (
            Path(self.env["HOME"])
            / common.PARALLEL_HOME
            / common.project_name_normalized(self.repo)
        )
        parallel_root.mkdir(parents=True, exist_ok=True)
        (parallel_root / "config.yaml").write_text(text, encoding="utf-8")
        return parallel_root / "config.yaml"

    def _approve_and_integrate(self, batch="batch/test"):
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "integrating")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)

    def _task(self, task_id="T1"):
        return next(t for t in self._manifest()["tasks"] if t["id"] == task_id)

    def _init(self, batch="batch/test", config=""):
        if config:
            self._write_config(config)
        self._run("batch_init.py", "--repo", str(self.repo), "--batch", batch, "--base", "main")

    def _add(self, batch, task_id="T1", deps=""):
        self._run(
            "task_add.py", "--repo", str(self.repo), "--batch", batch,
            "--id", task_id, "--repo-id", "_root", "--title", task_id,
            "--scope", '["README.md"]', "--acceptance", '["ok"]', "--depends-on", deps,
        )

    def _new_task(self, batch="batch/test", config=""):
        self._init(batch, config=config)
        self._add(batch)
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        self.assertEqual(self._manifest()["batch"]["phase"], "init")
        for phase in ("planned", "developing"):
            self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", phase)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        return Path(self._task()["worktree"])

    def _commit(self, wt, text="change", filename="change.txt"):
        (wt / filename).write_text(text + "\n", encoding="utf-8")
        self._git("add", ".", cwd=wt)
        self._git("commit", "-m", text, cwd=wt)
        return self._git("rev-parse", "HEAD", cwd=wt).stdout.strip()

    def _finish(self, batch="batch/test", *extra, task_id="T1"):
        return self._run(
            "task_finish.py", "--repo", str(self.repo), "--batch", batch,
            "--task", task_id, *extra,
        )

    def _part(self, n, fail, head, branch, batch):
        findings = "none"
        acceptance = "- [x] ok: met — ok"
        verdict = "PASS"
        if fail:
            verdict = "FAIL"
            findings = f"""### R{n}-p1-1: 问题
- Severity: blocker
- Category: correctness
- Location: README.md:1
- Snippet: `init`
- Summary: 问题
- Detail: 细节
- Suggestion: 修复"""
            acceptance = "- [ ] ok: not met — 未处理"
        return f"""# Review R{n} Part 1 — T1 — tests
- Part: 1/1
- Focus: tests
- Verdict: {verdict}
- Base: {batch}
- Head: {branch}@{head}
- Scope: README.md
- Acceptance: 验收

## Summary
Part 1。

## Findings
{findings}

## Acceptance check
{acceptance}

## Verification
- [x] `pytest` — completed
"""

    def _write_part(self, batch, fail=False, task_id="T1"):
        task = self._task(task_id)
        wt = Path(task["worktree"])
        n = int(task.get("review_round") or 0) + 1
        head = self._git("rev-parse", "HEAD", cwd=wt).stdout.strip()
        review_dir = self._manifest_path().parent / "review"
        review_dir.mkdir(exist_ok=True)
        path = review_dir / f"R{n}-review-part1.md"
        path.write_text(self._part(n, fail, head, task["branch"], batch), encoding="utf-8")
        return review_dir

    def _review(self, batch="batch/test", fail=False, task_id="T1"):
        review_dir = self._write_part(batch, fail, task_id)
        return self._run(
            "task_review.py", "--repo", str(self.repo), "--batch", batch,
            "--task", task_id, "--part-dir", str(review_dir),
        )

    def _fail_and_reopen(self, batch="batch/test"):
        wt = self._new_task(batch)
        self._commit(wt)
        self._finish(batch)
        self._review(batch, fail=True)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        return wt, Path(self._task()["last_review_path"])

    def _fix(self, review_path, status):
        fixed = status == "fixed"
        return f"""# Fix R1 — T1
- Review: {review_path}
- Overall: {'complete' if fixed else 'partial'}

## Responses
### R1-p1-1: 问题
- Status: {status}
- Commit: {'abcdef1' if fixed else '-'}
- Change: {'已修复' if fixed else '未修改'}
- Test: {'`pytest` — passed' if fixed else '未运行'}
{'' if fixed else '- Note: owner=@a，deadline=2026-12-15'}

## Unresolved
{'无' if fixed else '| ID | Status | Owner | Deadline | Tracking |\n|---|---|---|---|---|\n| R1-p1-1 | deferred | @a | 2026-12-15 | #1 |'}

## Verification
- [x] `pytest` — completed
"""

    def test_pass_merge_done_cleanup(self):
        wt = self._new_task()
        head = self._commit(wt)
        self._finish()
        self.assertEqual(self._task()["dev_head"], head)
        self._review()
        self.assertEqual(self._task()["approved_head"], head)
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "integrating")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertEqual(self._task()["status"], "merged")
        batch_wt = Path(self._manifest()["repos"][0]["batch_worktree"])
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "done")
        self._run("batch_cleanup.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertFalse(wt.exists())
        self.assertTrue(batch_wt.exists())
        self.assertTrue(self._manifest_path().is_file())

    def test_deliver_merges_batch_into_merge_branch(self):
        wt = self._new_task()
        self._commit(wt, "deliver")
        self._finish()
        self._review()
        batch = "batch/test"
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "integrating")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)
        self._run("batch_deliver.py", "--repo", str(self.repo), "--batch", batch)
        self.assertTrue((self.repo / "change.txt").is_file())
        self.assertEqual(
            self._git("rev-parse", "main").stdout.strip(),
            self._manifest()["repos"][0]["delivered_head"],
        )
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "done")
        self._run("batch_cleanup.py", "--repo", str(self.repo), "--batch", batch)

    def test_global_commit_skill_guides_worktree_commits(self):
        batch = "batch/test"
        self._init(batch, config="global:\n  commit:\n    skill: storage-review\n")
        self._add(batch)
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        for phase in ("planned", "developing"):
            self._run(
                "batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", phase
            )
        # 立项后改 config 不影响已固化的快照。
        self._write_config("global:\n  commit:\n    skill: go-backend-review\n")
        started = self._run(
            "task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1"
        )
        self.assertIn("global.commit.skill: storage-review", started.stdout)
        self.assertNotIn("go-backend-review", started.stdout)
        wt = Path(self._task()["worktree"])
        self._commit(wt, "feat: 遵循规范", "a.txt")
        finished = self._finish(batch)
        self.assertIn("global.commit.skill: storage-review", finished.stdout)
        self.assertIn("feat: 遵循规范", finished.stdout)

    def test_deliver_single_squashes_multiple_commits(self):
        wt = self._new_task(config="deliver:\n  commit:\n    mode: single\n")
        self._commit(wt, "one", "a.txt")
        self._commit(wt, "two", "b.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        self._approve_and_integrate(batch)
        before = self._git("rev-parse", "main").stdout.strip()
        message = self.root / "message.txt"
        message.write_text(
            "feat: 单提交交付\n\nCode Source From: Self Code\nAI Co-author: NONE\n",
            encoding="utf-8",
        )
        self._run(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", batch,
            "--message-file", str(message),
        )
        self.assertEqual(
            self._git("rev-list", "--count", f"{before}..main").stdout.strip(), "1"
        )
        self.assertEqual(self._git("rev-parse", "main^").stdout.strip(), before)
        self.assertIn(
            "feat: 单提交交付", self._git("log", "-1", "--format=%B", "main").stdout
        )
        self.assertEqual(
            self._git("rev-parse", "main").stdout.strip(),
            self._manifest()["repos"][0]["delivered_head"],
        )
        self.assertEqual(self._manifest()["repos"][0]["deliver_mode"], "single")
        self.assertTrue((self.repo / "a.txt").is_file())
        self.assertTrue((self.repo / "b.txt").is_file())

    def test_deliver_single_requires_message(self):
        wt = self._new_task(config="deliver:\n  commit:\n    mode: single\n")
        self._commit(wt, "one", "a.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        self._approve_and_integrate(batch)
        # 快照没有 skill 也不允许脚本编造提交信息。
        result = self._raw("batch_deliver.py", "--repo", str(self.repo), "--batch", batch)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("缺少交付 commit message", result.stderr)
        self.assertIn("--message-file", result.stderr)
        self.assertTrue(self._git("status", "--porcelain", cwd=self.repo).stdout.strip() == "")
        # 校验失败发生在 squash 之前，工作区没有被弄脏，可直接重跑。
        message = self.root / "message.txt"
        message.write_text("fix: 修复交付\n", encoding="utf-8")
        self._run(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", batch,
            "--message-file", str(message),
        )
        self.assertEqual(
            self._git("log", "-1", "--format=%s", "main").stdout.strip(), "fix: 修复交付"
        )

    def test_deliver_single_conflict_then_continue(self):
        wt = self._new_task(config="deliver:\n  commit:\n    mode: single\n")
        self._commit(wt, "task", "README.md")
        self._finish()
        self._review()
        batch = "batch/test"
        self._approve_and_integrate(batch)
        self._commit(self.repo, "main-change", "README.md")
        message = self.root / "message.txt"
        message.write_text("feat: 冲突后单提交\n", encoding="utf-8")
        result = self._raw(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", batch,
            "--message-file", str(message),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("合入冲突", result.stderr)
        (self.repo / "README.md").write_text("resolved\n", encoding="utf-8")
        self._git("add", ".", cwd=self.repo)
        self._run("batch_deliver.py", "--repo", str(self.repo), "--batch", batch, "--continue")
        self.assertEqual(
            self._git("log", "-1", "--format=%s", "main").stdout.strip(), "feat: 冲突后单提交"
        )
        self.assertEqual(
            self._git("rev-parse", "main").stdout.strip(),
            self._manifest()["repos"][0]["delivered_head"],
        )

    def test_deliver_default_keeps_all_commits(self):
        wt = self._new_task()
        self._commit(wt, "one", "a.txt")
        self._commit(wt, "two", "b.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        self._approve_and_integrate(batch)
        before = self._git("rev-parse", "main").stdout.strip()
        self._run("batch_deliver.py", "--repo", str(self.repo), "--batch", batch)
        self.assertEqual(
            self._git("rev-list", "--count", f"{before}..main").stdout.strip(), "2"
        )
        self.assertEqual(
            self._git("log", "--merges", "--format=%H", f"{before}..main").stdout.strip(), ""
        )
        self.assertEqual(self._manifest()["repos"][0]["deliver_mode"], "default")

    def test_deliver_default_uses_message_for_merge_commit(self):
        wt = self._new_task(
            config="global:\n  commit:\n    skill: storage-review\n"
            "deliver:\n  commit:\n    mode: default\n"
        )
        self._commit(wt, "one", "a.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        self._approve_and_integrate(batch)
        # 合入分支前进，无法快进，必须产生 merge commit。
        (self.repo / "main.txt").write_text("main\n", encoding="utf-8")
        self._git("add", ".", cwd=self.repo)
        self._git("commit", "-m", "main-change", cwd=self.repo)
        result = self._raw("batch_deliver.py", "--repo", str(self.repo), "--batch", batch)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("缺少交付 commit message", result.stderr)
        message = self.root / "merge-message.txt"
        message.write_text("Merge batch/test: 团队提交信息\n", encoding="utf-8")
        self._run(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", batch,
            "--message-file", str(message),
        )
        self.assertEqual(
            self._git("log", "-1", "--format=%s", "main").stdout.strip(),
            "Merge batch/test: 团队提交信息",
        )

    def test_deliver_plan_shows_diff_without_merging(self):
        wt = self._new_task(
            config="global:\n  commit:\n    skill: storage-review\n"
            "deliver:\n  commit:\n    mode: single\n"
        )
        self._commit(wt, "one", "a.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        self._approve_and_integrate(batch)
        before = self._git("rev-parse", "main").stdout.strip()
        result = self._run(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", batch, "--plan"
        )
        self.assertIn("storage-review", result.stdout)
        self.assertIn("任务 worktree 内开发/修复提交", result.stdout)
        self.assertIn("加载并遵循 skill", result.stdout)
        self.assertIn("git -C", result.stdout)
        self.assertEqual(self._git("rev-parse", "main").stdout.strip(), before)

    def test_deliver_plan_does_not_persist_missing_snapshot(self):
        wt = self._new_task()
        self._commit(wt, "one", "a.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        self._approve_and_integrate(batch)
        mpath = self._manifest_path()
        manifest = self._manifest()
        del manifest["batch"]["config"]
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        before = mpath.read_text(encoding="utf-8")
        self._run(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", batch, "--plan"
        )
        self.assertEqual(mpath.read_text(encoding="utf-8"), before)
        self.assertNotIn("config", self._manifest()["batch"])

    def test_deliver_into_non_main_current_branch(self):
        self._git("checkout", "-b", "feature/target")
        batch = "batch/feature"
        self._run("batch_init.py", "--repo", str(self.repo), "--batch", batch)
        self._add(batch)
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        for phase in ("planned", "developing"):
            self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", phase)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        wt = Path(self._task()["worktree"])
        self._commit(wt, "feature")
        self._finish(batch)
        self._review(batch)
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "integrating")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)
        self._run("batch_deliver.py", "--repo", str(self.repo), "--batch", batch)
        self.assertTrue((self.repo / "change.txt").is_file())
        self.assertEqual(
            self._git("rev-parse", "feature/target").stdout.strip(),
            self._manifest()["repos"][0]["delivered_head"],
        )

    def test_deliver_conflict_then_continue(self):
        wt = self._new_task()
        self._commit(wt, "task", "README.md")
        self._finish()
        self._review()
        batch = "batch/test"
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "integrating")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)
        self._commit(self.repo, "main-change", "README.md")
        result = self._raw("batch_deliver.py", "--repo", str(self.repo), "--batch", batch)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("合入冲突", result.stderr)
        (self.repo / "README.md").write_text("resolved\n", encoding="utf-8")
        self._git("add", ".", cwd=self.repo)
        self._git("commit", "-m", "resolve", cwd=self.repo)
        self._run("batch_deliver.py", "--repo", str(self.repo), "--batch", batch, "--continue")
        self.assertEqual(
            self._git("rev-parse", "main").stdout.strip(),
            self._manifest()["repos"][0]["delivered_head"],
        )

    def test_fix_all_deferred_allows_zero_commit(self):
        _wt, review = self._fail_and_reopen()
        old_head = self._task()["reviewed_head"]
        notes = self.root / "fix.md"
        notes.write_text(self._fix(review, "deferred"), encoding="utf-8")
        result = self._finish("batch/test", "--fix-notes-file", str(notes))
        self.assertIn("无新提交", result.stdout)
        self.assertEqual(self._task()["dev_head"], old_head)
        self.assertEqual(self._task()["last_fix_notes"], "fixed=0 wontfix=0 deferred=1")

    def test_fixed_without_commit_has_no_partial_archive(self):
        _wt, review = self._fail_and_reopen()
        notes = self.root / "fix.md"
        notes.write_text(self._fix(review, "fixed"), encoding="utf-8")
        result = self._raw(
            "task_finish.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--fix-notes-file", str(notes),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((review.parent / "R1-fix.md").exists())
        self.assertEqual(self._task()["status"], "developing")

    def test_finish_then_new_commit_reopens_and_recovers(self):
        wt = self._new_task()
        self._commit(wt, "v1")
        self._finish()
        self._commit(wt, "v2")
        review_dir = self._write_part("batch/test")
        result = self._raw(
            "task_review.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--part-dir", str(review_dir),
        )
        self.assertNotEqual(result.returncode, 0)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self._finish()
        self._review()
        self.assertEqual(self._task()["status"], "approved")

    def test_approved_head_blocks_merge_and_reopen(self):
        wt = self._new_task()
        self._commit(wt, "v1")
        self._finish()
        self._review()
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "integrating")
        self._commit(wt, "v2")
        result = self._raw("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._task()["status"], "approved")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self._finish()
        self._review()
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertEqual(self._task()["status"], "merged")

    def test_dependency_start_gate_and_cancellation(self):
        self._init()
        self._add("batch/test", "T1")
        self._add("batch/test", "T2", "T1")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        for phase in ("planned", "developing"):
            self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", phase)
        result = self._raw("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T2")
        self.assertNotEqual(result.returncode, 0)
        self._run("task_cancel.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self.assertEqual(self._task("T2")["status"], "ready")
        self._run("task_cancel.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T2")
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "done")
        self._run("batch_cleanup.py", "--repo", str(self.repo), "--batch", "batch/test")

    def test_all_cancelled_from_planned(self):
        self._init()
        self._add("batch/test")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "planned")
        self._run("task_cancel.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "done")
        self._run("batch_cleanup.py", "--repo", str(self.repo), "--batch", "batch/test")

    def _batch_wt(self):
        return Path(self._manifest()["repos"][0]["batch_worktree"])

    def _merges_since(self, base, head):
        return self._git(
            "log", "--merges", "--format=%H", f"{base}..{head}", cwd=self._batch_wt()
        ).stdout.strip()

    def test_conflict_continue(self):
        wt = self._new_task()
        self._commit(wt, "task", "README.md")
        self._finish()
        self._review()
        batch_wt = self._batch_wt()
        self._commit(batch_wt, "batch", "README.md")
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "integrating")
        result = self._raw("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cherry-pick", result.stderr)
        self.assertEqual(self._task()["status"], "blocked")
        (batch_wt / "README.md").write_text("resolved\n", encoding="utf-8")
        self._git("add", ".", cwd=batch_wt)
        self._git("cherry-pick", "--continue", cwd=batch_wt)
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1", "--continue")
        self.assertEqual(self._task()["status"], "merged")

    def test_linear_integration_has_no_merge_commit(self):
        wt = self._new_task()
        self._commit(wt, "sub-task-1", "a.txt")
        self._commit(wt, "sub-task-2", "b.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "integrating")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)
        batch_wt = self._batch_wt()
        self.assertEqual(self._merges_since("main", batch), "")
        self.assertEqual(
            self._git("rev-list", "--count", f"main..{batch}", cwd=batch_wt).stdout.strip(),
            "2",
        )
        # 任务分支保持不动（审核 sha 不变），线性集成只改写集成分支。
        task = self._task()
        self.assertEqual(
            self._git("rev-parse", task["branch"], cwd=batch_wt).stdout.strip(),
            task["approved_head"],
        )
        self.assertNotEqual(
            self._git("rev-parse", batch, cwd=batch_wt).stdout.strip(),
            task["approved_head"],
        )

    def test_parallel_tasks_integrate_linearly(self):
        batch = "batch/test"
        self._init(batch)
        self._add(batch, "T1")
        self._add(batch, "T2")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        for phase in ("planned", "developing"):
            self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", phase)
        for task_id in ("T1", "T2"):
            self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", task_id)
        wt1 = Path(self._task("T1")["worktree"])
        wt2 = Path(self._task("T2")["worktree"])
        self._commit(wt1, "t1", "t1.txt")
        self._commit(wt2, "t2", "t2.txt")
        for task_id in ("T1", "T2"):
            self._finish(batch, task_id=task_id)
        for task_id in ("T1", "T2"):
            self._review(batch, task_id=task_id)
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "integrating")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)
        batch_wt = self._batch_wt()
        self.assertEqual(self._merges_since("main", batch), "")
        self.assertEqual(
            self._git("rev-list", "--count", f"main..{batch}", cwd=batch_wt).stdout.strip(),
            "2",
        )
        self.assertEqual(self._task("T1")["status"], "merged")
        self.assertEqual(self._task("T2")["status"], "merged")

    def test_review_requires_whole_batch_dev_done(self):
        batch = "batch/test"
        self._init(batch)
        self._add(batch, "T1")
        self._add(batch, "T2")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        for phase in ("planned", "developing"):
            self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", phase)
        for task_id in ("T1", "T2"):
            self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", task_id)
        wt1 = Path(self._task("T1")["worktree"])
        wt2 = Path(self._task("T2")["worktree"])
        self._commit(wt1, "t1", "t1.txt")
        self._commit(wt2, "t2", "t2.txt")
        self._finish(batch, task_id="T1")

        review_dir = self._write_part(batch, task_id="T1")
        blocked = self._raw(
            "task_review.py", "--repo", str(self.repo), "--batch", batch,
            "--task", "T1", "--part-dir", str(review_dir),
        )
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("统一审核窗口未就绪", blocked.stderr)
        self.assertIn("T2: developing", blocked.stderr)
        self.assertEqual(self._task("T1")["status"], "done_dev")

        self._finish(batch, task_id="T2")
        self._review(batch, task_id="T1")
        self._review(batch, task_id="T2")
        self.assertEqual(self._task("T1")["status"], "approved")
        self.assertEqual(self._task("T2")["status"], "approved")

    def test_review_window_allows_dependency_blocked_planned(self):
        batch = "batch/test"
        self._init(batch)
        self._add(batch, "T1")
        self._add(batch, "T2", deps="T1")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        for phase in ("planned", "developing"):
            self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", phase)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        wt = Path(self._task("T1")["worktree"])
        self._commit(wt, "t1", "t1.txt")
        self._finish(batch, task_id="T1")
        self.assertEqual(self._task("T2")["status"], "planned")
        # 依赖尚未合入的 planned 任务不属于本轮窗口，不阻塞 T1 审核。
        self._review(batch, task_id="T1")
        self.assertEqual(self._task("T1")["status"], "approved")

    def test_crash_recovery_rolls_back_partial_linear_integration(self):
        wt = self._new_task()
        self._commit(wt, "a", "a.txt")
        self._commit(wt, "b", "b.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        batch_wt = self._batch_wt()
        from_head = self._git("rev-parse", "HEAD", cwd=batch_wt).stdout.strip()
        # 模拟只应用了 1 个提交后崩溃：batch 分支多了一个不属于任务的提交。
        (batch_wt / "partial.txt").write_text("partial\n", encoding="utf-8")
        self._git("add", ".", cwd=batch_wt)
        self._git("commit", "-m", "partial", cwd=batch_wt)
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "integrating")
        path = self._manifest_path()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        task = manifest["tasks"][0]
        task["status"] = "integrating"
        task["integrating_from_head"] = from_head
        task["integrating_commits"] = 2
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)
        self.assertEqual(self._task()["status"], "merged")
        self.assertFalse((batch_wt / "partial.txt").exists())
        self.assertEqual(self._merges_since("main", batch), "")

    def test_deliver_fast_forward_has_no_merge_commit(self):
        wt = self._new_task()
        self._commit(wt, "deliver-ff")
        self._finish()
        self._review()
        batch = "batch/test"
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", "integrating")
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", batch)
        self._run("batch_deliver.py", "--repo", str(self.repo), "--batch", batch)
        merges = self._git("log", "--merges", "--format=%H", "main").stdout.strip()
        self.assertEqual(merges, "")
        self.assertEqual(
            self._git("rev-parse", "main").stdout.strip(),
            self._git("rev-parse", batch, cwd=self._batch_wt()).stdout.strip(),
        )

    def test_base_defaults_to_current_branch(self):
        self._git("checkout", "-b", "feature/base")
        self._run("batch_init.py", "--repo", str(self.repo), "--batch", "batch/default")
        entry = self._manifest()["repos"][0]
        self.assertEqual(entry["base"], "feature/base")
        self.assertEqual(
            self._git("rev-parse", "batch/default").stdout.strip(),
            self._git("rev-parse", "feature/base").stdout.strip(),
        )

    def test_conflict_abort_returns_approved(self):
        wt = self._new_task()
        self._commit(wt, "task", "README.md")
        self._finish()
        self._review()
        batch_wt = Path(self._manifest()["repos"][0]["batch_worktree"])
        self._commit(batch_wt, "batch", "README.md")
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "integrating")
        result = self._raw("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertNotEqual(result.returncode, 0)
        self._run("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1", "--abort")
        self.assertEqual(self._task()["status"], "approved")
        self.assertEqual(self._git("status", "--porcelain", cwd=batch_wt).stdout, "")

    def test_multi_repo_batch_worktrees(self):
        ws = self.root / "ws"
        ws.mkdir()
        for name in ("api", "web"):
            repo = ws / name
            repo.mkdir()
            self._git("init", "-b", "main", cwd=repo)
            self._git("config", "user.name", "Test", cwd=repo)
            self._git("config", "user.email", "test@example.com", cwd=repo)
            (repo / "README.md").write_text(name + "\n", encoding="utf-8")
            self._git("add", ".", cwd=repo)
            self._git("commit", "-m", "init", cwd=repo)
        self._run(
            "batch_init.py", "--workspace", str(ws), "--batch", "batch/multi",
            "--repos", '["api","web"]', "--repo-base", '[["api","main"],["web","main"]]',
        )
        manifest = self._manifest()
        self.assertEqual(len(manifest["repos"]), 2)
        for entry in manifest["repos"]:
            self.assertTrue(Path(entry["batch_worktree"]).is_dir())
            self._run(
                "task_add.py", "--workspace", str(ws), "--batch", "batch/multi",
                "--id", "T-" + entry["id"], "--repo-id", entry["id"],
                "--title", entry["id"], "--acceptance", '["ok"]',
            )
        self._run("task_plan.py", "--workspace", str(ws), "--batch", "batch/multi")
        self._run("batch_advance.py", "--workspace", str(ws), "--batch", "batch/multi", "--to", "planned")
        self._run("batch_advance.py", "--workspace", str(ws), "--batch", "batch/multi", "--to", "developing")
        for task in self._manifest()["tasks"]:
            self._run("task_start.py", "--workspace", str(ws), "--batch", "batch/multi", "--task", task["id"])
        self.assertTrue(all(Path(t["worktree"]).is_dir() for t in self._manifest()["tasks"]))

    def test_v1_manifest_still_runs(self):
        self._init()
        self._add("batch/test")
        old_path = self._manifest_path()
        v2 = json.loads(old_path.read_text(encoding="utf-8"))
        v2_batch_wt = Path(v2["repos"][0]["batch_worktree"])
        batch_wt = (
            self.home / common.PARALLEL_HOME
            / common.project_name_normalized_legacy(self.repo)
            / common.branch_dashes("batch/test")
        )
        self._git("worktree", "remove", str(v2_batch_wt))
        batch_wt.parent.mkdir(parents=True, exist_ok=True)
        self._git("worktree", "add", str(batch_wt), "batch/test")
        task = v2["tasks"][0]
        task.pop("repo_id", None)
        for key in ("start_head", "dev_head", "reviewed_head", "review_branch", "approved_head"):
            task.pop(key, None)
        v1 = {
            "version": 1,
            "repo": str(self.repo),
            "batch": {
                "id": "batch/test", "branch": "batch/test", "worktree": str(batch_wt),
                "base": "main", "phase": "init",
            },
            "tasks": [task],
        }
        meta = batch_wt / "_batch"
        meta.mkdir()
        (meta / "manifest.json").write_text(json.dumps(v1), encoding="utf-8")
        old_path.unlink()
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "planned")
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "developing")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        wt = Path(self._task()["worktree"])
        self._commit(wt)
        self._finish()
        self._review()
        self.assertEqual(self._task()["status"], "approved")

    def test_review_archive_preflight(self):
        wt = self._new_task()
        self._commit(wt)
        self._finish()
        review_dir = self._write_part("batch/test")
        history = self._manifest_path().parent / "history" / "T1"
        history.mkdir(parents=True)
        (history / "R1-review-part1.md").write_text("stale\n", encoding="utf-8")
        result = self._raw(
            "task_review.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--part-dir", str(review_dir),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((history / "R1-review.md").exists())
        self.assertEqual((history / "R1-review-part1.md").read_text(encoding="utf-8"), "stale\n")


    def test_crash_recovery_marks_blocked_then_continue(self):
        wt = self._new_task()
        self._commit(wt, "task", "README.md")
        self._finish()
        self._review()
        batch_wt = Path(self._manifest()["repos"][0]["batch_worktree"])
        self._commit(batch_wt, "batch", "README.md")
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "integrating")
        result = self._raw("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._task()["status"], "blocked")
        # 模拟崩溃窗口：merge 冲突已发生，但状态停留 integrating（MERGE_HEAD 仍在）
        path = self._manifest_path()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["tasks"][0]["status"] = "integrating"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        result = self._raw("batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertNotEqual(result.returncode, 0)
        # 恢复必须把任务补记为 blocked，否则 --continue 永远找不到它
        self.assertEqual(self._task()["status"], "blocked")
        (batch_wt / "README.md").write_text("resolved\n", encoding="utf-8")
        self._git("add", ".", cwd=batch_wt)
        self._git("cherry-pick", "--continue", cwd=batch_wt)
        self._run(
            "batch_integrate.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--continue",
        )
        self.assertEqual(self._task()["status"], "merged")

    def test_reopen_done_dev_after_fix_is_new_round(self):
        wt, review = self._fail_and_reopen()
        notes = self.root / "fix.md"
        notes.write_text(self._fix(review, "fixed"), encoding="utf-8")
        self._commit(wt, "v2-fix")
        self._finish("batch/test", "--fix-notes-file", str(notes))
        archived = review.parent / "R1-fix.md"
        self.assertTrue(archived.exists())
        # 修复已归档后再次重开 = 新一轮开发，不再要求重写 R1-fix.md
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self.assertFalse(self._task()["from_changes_requested"])
        self._commit(wt, "v3-more")
        self._finish()
        self._review()
        self.assertEqual(self._task()["status"], "approved")
        self.assertEqual(self._task()["review_round"], 2)
        self.assertEqual(
            archived.read_text(encoding="utf-8"), notes.read_text(encoding="utf-8")
        )

    def test_fresh_reopen_after_history_rewrite(self):
        wt = self._new_task()
        self._commit(wt)
        self._finish()
        self._review()
        self.assertEqual(self._task()["status"], "approved")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self._git("reset", "--hard", "main", cwd=wt)
        self._commit(wt, "rebased")
        result = self._raw(
            "task_finish.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--fresh", result.stderr)
        # developing 状态同样允许 fresh：清空锚点后 finish 回退到 merge-base 起点
        self._run(
            "task_start.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--fresh",
        )
        task = self._task()
        self.assertEqual(task["start_head"], "")
        self.assertEqual(task["approved_head"], "")
        self._finish()
        self.assertEqual(self._task()["status"], "done_dev")
        self._review()
        self.assertEqual(self._task()["status"], "approved")
        self.assertEqual(self._task()["review_round"], 2)

    def test_cleanup_skips_dirty_cancelled_worktree(self):
        self._init()
        self._add("batch/test", "T1")
        self._add("batch/test", "T2")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        for phase in ("planned", "developing"):
            self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", phase)
        for task_id in ("T1", "T2"):
            self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", task_id)
        wt1 = Path(self._task("T1")["worktree"])
        wt2 = Path(self._task("T2")["worktree"])
        (wt2 / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
        for task_id in ("T1", "T2"):
            self._run("task_cancel.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", task_id)
        self._run("batch_advance.py", "--repo", str(self.repo), "--batch", "batch/test", "--to", "done")
        result = self._run("batch_cleanup.py", "--repo", str(self.repo), "--batch", "batch/test")
        # 脏 worktree 只跳过自身，不中断其它任务清理，且可重入
        self.assertIn("未完全清理", result.stdout)
        self.assertFalse(wt1.exists())
        self.assertTrue(wt2.exists())
        self.assertTrue(self._task("T2")["worktree"])

    def test_batch_init_snapshots_config(self):
        self._init(
            "batch/test",
            config="global:\n  commit:\n    skill: storage-review\n"
            "deliver:\n  commit:\n    mode: single\n",
        )
        config = self._manifest()["batch"]["config"]
        self.assertEqual(config["meta"]["source"], "parallel-root")
        self.assertTrue(config["meta"]["path"].endswith("config.yaml"))
        self.assertEqual(config["meta"]["captured_at"][-1], "Z")
        self.assertEqual(config["global"]["commit"]["skill"], ["storage-review"])
        self.assertEqual(config["deliver"]["commit"]["mode"], "single")

    def test_deliver_uses_snapshot_not_current_config(self):
        wt = self._new_task(config="deliver:\n  commit:\n    mode: single\n")
        self._commit(wt, "one", "a.txt")
        self._finish()
        self._review()
        batch = "batch/test"
        self._approve_and_integrate(batch)
        # 立项后把 config 改回 default，快照仍要求 single + message。
        self._write_config("deliver:\n  commit:\n    mode: default\n")
        explicit = self.root / "explicit-config.yaml"
        explicit.write_text("deliver:\n  commit:\n    mode: default\n", encoding="utf-8")
        result = self._raw(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", batch,
            "--config", str(explicit),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("已有配置快照", result.stderr)
        self.assertIn("缺少交付 commit message", result.stderr)
        message = self.root / "message.txt"
        message.write_text("feat: 按快照交付\n", encoding="utf-8")
        self._run(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", batch,
            "--message-file", str(message),
        )
        self.assertEqual(self._manifest()["repos"][0]["deliver_mode"], "single")

    def test_deliver_rejects_commit_mode_flag(self):
        result = self._raw(
            "batch_deliver.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--commit-mode", "single",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("commit-mode", result.stderr)

    def test_legacy_manifest_without_snapshot_migrates(self):
        batch = "batch/test"
        self._init(batch)
        self._add(batch)
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        for phase in ("planned", "developing"):
            self._run("batch_advance.py", "--repo", str(self.repo), "--batch", batch, "--to", phase)
        mpath = self._manifest_path()
        manifest = self._manifest()
        del manifest["batch"]["config"]
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        started = self._run(
            "task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1"
        )
        self.assertIn("已按当前 config 固化", started.stdout)
        self.assertIn("config", self._manifest()["batch"])

    def test_workspace_discover_prints_config_requirements(self):
        self._write_config(
            "global:\n  commit:\n    skill: storage-review\n"
            "deliver:\n  commit:\n    mode: single\n"
        )
        result = self._run(
            "workspace_discover.py", "--workspace", str(self.repo)
        )
        self.assertIn("parallel_root:", result.stdout)
        self.assertIn("config:", result.stdout)
        self.assertIn("global.commit.skill: storage-review", result.stdout)
        self.assertIn("deliver.commit.mode: single", result.stdout)

    def test_batch_status_prints_snapshot(self):
        self._init(
            "batch/test",
            config="global:\n  commit:\n    skill: storage-review\n"
            "deliver:\n  commit:\n    mode: default\n",
        )
        result = self._run(
            "batch_status.py", "--repo", str(self.repo), "--batch", "batch/test"
        )
        self.assertIn("manifest 快照", result.stdout)
        self.assertIn("global.commit.skill: storage-review", result.stdout)
        self.assertIn("deliver.commit.mode: default", result.stdout)




if __name__ == "__main__":
    unittest.main()
