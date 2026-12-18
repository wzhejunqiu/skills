#!/usr/bin/env python3
"""End-to-end PR flow tests using an isolated stateful fake gh."""

from __future__ import annotations

import json
import os
import shutil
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
        subprocess.run(["git", "init", "--bare", str(self.root / "origin.git")], check=True, capture_output=True)
        self._git("remote", "add", "origin", str(self.root / "origin.git"))
        self._git("push", "-u", "origin", "main")
        self._install_fake_gh()

    def tearDown(self):
        self.tmp.cleanup()

    def _install_fake_gh(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        state = self.root / "gh-state.json"
        state.write_text(json.dumps({
            "number": 1, "state": "OPEN", "merge_ok": True, "track": True,
            "isDraft": True, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
        }), encoding="utf-8")
        gh = bin_dir / "gh"
        gh.write_text(r'''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
p = Path(os.environ["FAKE_GH_STATE"])
s = json.loads(p.read_text())
args = sys.argv[1:]
def save():
    p.write_text(json.dumps(s))
def option(name, default=""):
    return args[args.index(name) + 1] if name in args else default
if args[:2] == ["pr", "list"]:
    items = [] if not s.get("branch") or s.get("state") != "OPEN" else [{"number": 1, "url": s.get("url", "https://github.com/example/repo/pull/1")}]
    print(json.dumps(items)); sys.exit(0)
if args[:2] == ["pr", "create"]:
    s["branch"] = option("--head")
    s["base"] = option("--base")
    s["state"] = "OPEN"
    s["isDraft"] = "--draft" in args
    s["head"] = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    s["url"] = "https://github.com/example/repo/pull/1"
    save(); print(s["url"]); sys.exit(0)
if args[:2] == ["pr", "ready"]:
    s["isDraft"] = False; save(); sys.exit(0)
if args[:2] == ["pr", "view"]:
    if s.get("track") and s.get("branch"):
        r = subprocess.run(["git", "rev-parse", "origin/" + s["branch"]], text=True, capture_output=True)
        if r.returncode == 0:
            s["head"] = r.stdout.strip(); save()
    print(json.dumps({
        "number": 1, "url": s.get("url", "https://github.com/example/repo/pull/1"),
        "state": s.get("state", "OPEN"), "headRefName": s.get("branch", ""),
        "headRefOid": s.get("head", ""), "baseRefName": s.get("base", "main"),
        "isDraft": s.get("isDraft", False), "mergeable": s.get("mergeable", "MERGEABLE"),
        "mergeStateStatus": s.get("mergeStateStatus", "CLEAN"),
    })); sys.exit(0)
if args[:2] == ["pr", "merge"]:
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(" ".join(args) + "\n")
    if not s.get("merge_ok", True):
        print("blocked by fake checks", file=sys.stderr); sys.exit(1)
    s["state"] = "MERGED"; save(); sys.exit(0)
print("unsupported gh call: " + " ".join(args), file=sys.stderr); sys.exit(1)
''', encoding="utf-8")
        gh.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}{os.pathsep}{self.env.get('PATH', '')}"
        self.env["FAKE_GH_STATE"] = str(state)
        self.env["FAKE_GH_LOG"] = str(self.root / "gh.log")

    def _gh_state(self):
        return json.loads(Path(self.env["FAKE_GH_STATE"]).read_text(encoding="utf-8"))

    def _set_gh(self, **values):
        state = self._gh_state()
        state.update(values)
        Path(self.env["FAKE_GH_STATE"]).write_text(json.dumps(state), encoding="utf-8")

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

    def _task(self, task_id="T1"):
        return next(t for t in self._manifest()["tasks"] if t["id"] == task_id)

    def _init(self, batch="batch/test"):
        self._run("batch_init.py", "--repo", str(self.repo), "--batch", batch)

    def _write_config(self, text):
        root = (
            self.home
            / common.PARALLEL_HOME
            / common.project_name_normalized(self.repo)
        )
        root.mkdir(parents=True, exist_ok=True)
        (root / "config.yaml").write_text(text, encoding="utf-8")

    def _add(self, batch="batch/test", task_id="T1", deps="", from_pr=0):
        args = [
            "task_add.py", "--repo", str(self.repo), "--batch", batch,
            "--id", task_id, "--repo-id", "_root", "--title", task_id,
            "--scope", '["README.md"]', "--acceptance", '["验收"]', "--depends-on", deps,
        ]
        if from_pr:
            args += ["--from-pr", str(from_pr)]
        self._run(*args)

    def _advance(self, batch, phase):
        return self._run(
            "batch_advance.py", "--repo", str(self.repo), "--batch", batch,
            "--to", phase,
        )

    def _new_task(self, batch="batch/test"):
        self._init(batch)
        self._add(batch)
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        self.assertEqual(self._manifest()["batch"]["phase"], "init")
        self._advance(batch, "planned")
        self._advance(batch, "developing")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        return Path(self._task()["worktree"])

    def _commit(self, wt, text="change", filename="change.txt"):
        (wt / filename).write_text(text + "\n", encoding="utf-8")
        self._git("add", ".", cwd=wt)
        self._git("commit", "-m", text, cwd=wt)
        return self._git("rev-parse", "HEAD", cwd=wt).stdout.strip()

    def _finish(self, batch="batch/test", *extra):
        return self._run("task_finish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1", *extra)

    def _publish(self, batch="batch/test"):
        self._run("task_publish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")

    def _part(self, n, fail, head, branch):
        findings = "none"
        acceptance = "- [x] 验收: met — ok"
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
            acceptance = "- [ ] 验收: not met — 未处理"
        return f"""# Review R{n} Part 1 — T1 — tests
- Part: 1/1
- Focus: tests
- Verdict: {verdict}
- Base: main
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

    def _review_dir(self, batch="batch/test", fail=False):
        task = self._task()
        wt = Path(task["worktree"])
        n = int(task.get("review_round") or 0) + 1
        head = self._git("rev-parse", "HEAD", cwd=wt).stdout.strip()
        review_dir = self._manifest_path().parent / "review"
        review_dir.mkdir(exist_ok=True)
        (review_dir / f"R{n}-review-part1.md").write_text(
            self._part(n, fail, head, task["branch"]), encoding="utf-8"
        )
        return review_dir

    def _review(self, batch="batch/test", fail=False):
        review_dir = self._review_dir(batch, fail)
        return self._run("task_review.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1", "--part-dir", str(review_dir))

    def _reviewed(self, fail=False, batch="batch/test"):
        wt = self._new_task(batch)
        head = self._commit(wt)
        self._finish(batch)
        self._publish(batch)
        self._review(batch, fail)
        return wt, head

    def _fix(self, review_path, status):
        fixed = status == "fixed"
        unresolved = "无" if fixed else "| ID | Status | Owner | Deadline | Tracking |\n|---|---|---|---|---|\n| R1-p1-1 | deferred | @a | 2026-12-15 | #1 |"
        note = "" if fixed else "- Note: owner=@a，deadline=2026-12-15\n"
        return f"""# Fix R1 — T1
- Review: {review_path}
- Overall: {'complete' if fixed else 'partial'}

## Responses
### R1-p1-1: 问题
- Status: {status}
- Commit: {'abcdef1' if fixed else '-'}
- Change: {'已修复' if fixed else '未修改'}
- Test: {'`pytest` — passed' if fixed else '未运行'}
{note}
## Unresolved
{unresolved}

## Verification
- [x] `pytest` — completed
"""

    def test_publish_review_merge_cleanup(self):
        wt, head = self._reviewed()
        self.assertEqual(self._task()["approved_head"], head)
        self._advance("batch/test", "integrating")
        self._run("pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertEqual(self._task()["status"], "merged")
        self._advance("batch/test", "done")
        self._run("batch_cleanup.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertFalse(wt.exists())
        self.assertTrue(self._manifest_path().is_file())
        self.assertIn("--squash", Path(self.env["FAKE_GH_LOG"]).read_text(encoding="utf-8"))

    def test_remote_head_mismatch_rejects_merge(self):
        _wt, _head = self._reviewed()
        self._set_gh(track=False, head="b" * 40)
        self._advance("batch/test", "integrating")
        result = self._raw("pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._task()["status"], "approved")

    def test_blocked_abort_then_retry(self):
        _wt, _head = self._reviewed()
        self._set_gh(merge_ok=False)
        self._advance("batch/test", "integrating")
        result = self._raw("pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._task()["status"], "blocked")
        self._run("pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1", "--abort")
        self.assertEqual(self._task()["status"], "approved")
        self._set_gh(merge_ok=True)
        self._run("pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertEqual(self._task()["status"], "merged")

    def test_integrating_crash_recovers_and_merges(self):
        _wt, _head = self._reviewed()
        path = self._manifest_path()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["tasks"][0]["status"] = "integrating"
        manifest["batch"]["phase"] = "integrating"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self._run("pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertEqual(self._task()["status"], "merged")

    def test_fix_all_deferred_zero_commit(self):
        wt, _head = self._reviewed(fail=True)
        review = Path(self._task()["last_review_path"])
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        notes = self.root / "fix.md"
        notes.write_text(self._fix(review, "deferred"), encoding="utf-8")
        result = self._finish("batch/test", "--fix-notes-file", str(notes))
        self.assertIn("无新提交", result.stdout)
        self.assertEqual(self._task()["status"], "done_dev")

    def test_fixed_without_commit_no_partial_archive(self):
        _wt, _head = self._reviewed(fail=True)
        review = Path(self._task()["last_review_path"])
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        notes = self.root / "fix.md"
        notes.write_text(self._fix(review, "fixed"), encoding="utf-8")
        result = self._raw("task_finish.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1", "--fix-notes-file", str(notes))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((review.parent / "R1-fix.md").exists())

    def test_new_commit_after_publish_reopens(self):
        wt, _head = self._reviewed(fail=False)
        # Reopen from approved, add a commit, then finish/publish/review round 2.
        self._commit(wt, "v2")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self._finish()
        self._publish()
        self._review()
        self.assertEqual(self._task()["review_round"], 2)
        self.assertEqual(self._task()["approved_head"], self._git("rev-parse", "HEAD", cwd=wt).stdout.strip())

    def test_default_base_uses_current_non_main_branch(self):
        self._git("checkout", "-b", "feature/x")
        feature_head = self._git("rev-parse", "HEAD").stdout.strip()
        self._init()
        manifest = self._manifest()
        self.assertEqual(manifest["repos"][0]["base"], "feature/x")
        self.assertEqual(manifest["batch"]["base"], "feature/x")
        self._add()
        self.assertEqual(self._task()["base"], "feature/x")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._advance("batch/test", "planned")
        self._advance("batch/test", "developing")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        wt = Path(self._task()["worktree"])
        self.assertEqual(
            self._git("rev-parse", "HEAD", cwd=wt).stdout.strip(), feature_head
        )

    def test_explicit_base_overrides_current_branch(self):
        self._git("checkout", "-b", "feature/y")
        self._run(
            "batch_init.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--base", "main",
        )
        manifest = self._manifest()
        self.assertEqual(manifest["repos"][0]["base"], "main")
        self.assertEqual(manifest["batch"]["base"], "main")
        self._add()
        self.assertEqual(self._task()["base"], "main")

    def test_repo_base_overrides_current_branch(self):
        self._git("checkout", "-b", "feature/z")
        self._run(
            "batch_init.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--repo-base", '[["_root","main"]]',
        )
        manifest = self._manifest()
        self.assertEqual(manifest["repos"][0]["base"], "main")
        self.assertEqual(manifest["batch"]["base"], "main")
        self._add()
        self.assertEqual(self._task()["base"], "main")

    def test_multi_repo_defaults_to_each_current_branch(self):
        ws = self.root / "ws"
        ws.mkdir()
        for name, branch in (("api", "feature/api"), ("web", "feature/web")):
            repo = ws / name
            repo.mkdir()
            self._git("init", "-b", "main", cwd=repo)
            self._git("config", "user.name", "Test", cwd=repo)
            self._git("config", "user.email", "test@example.com", cwd=repo)
            (repo / "README.md").write_text(name + "\n", encoding="utf-8")
            self._git("add", ".", cwd=repo)
            self._git("commit", "-m", "init", cwd=repo)
            self._git("checkout", "-b", branch, cwd=repo)
        self._run(
            "batch_init.py", "--workspace", str(ws), "--batch", "batch/multi",
            "--repos", '["api","web"]',
        )
        manifest = self._manifest()
        by_id = {r["id"]: r for r in manifest["repos"]}
        self.assertEqual(by_id["api"]["base"], "feature/api")
        self.assertEqual(by_id["web"]["base"], "feature/web")
        self.assertEqual(manifest["batch"]["base"], "")
        for repo_id in ("api", "web"):
            self._run(
                "task_add.py", "--workspace", str(ws), "--batch", "batch/multi",
                "--id", "T-" + repo_id, "--repo-id", repo_id, "--title", repo_id,
                "--scope", '["README.md"]', "--acceptance", '["ok"]',
            )
        tasks = {t["repo_id"]: t for t in self._manifest()["tasks"]}
        self.assertEqual(tasks["api"]["base"], "feature/api")
        self.assertEqual(tasks["web"]["base"], "feature/web")

    def test_all_cancelled_from_planned_cleanup(self):
        self._init()
        self._add()
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._advance("batch/test", "planned")
        self._run("task_cancel.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self._advance("batch/test", "done")
        self._run("batch_cleanup.py", "--repo", str(self.repo), "--batch", "batch/test")

    def test_stacked_dependency_does_not_gate_start(self):
        self._init()
        self._add(task_id="T1")
        self._add(task_id="T2", deps="T1")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._advance("batch/test", "planned")
        self._advance("batch/test", "developing")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        wt1 = Path(self._task("T1")["worktree"])
        self._commit(wt1, "parent")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T2")
        wt2 = Path(self._task("T2")["worktree"])
        self.assertTrue((wt2 / "change.txt").is_file())

    def _start_dev_window(self, batch="batch/test"):
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", batch)
        self._advance(batch, "planned")
        self._advance(batch, "developing")

    def test_stacked_dependency_does_not_block_review_window(self):
        batch = "batch/test"
        self._init(batch)
        self._add(batch, "T1")
        self._add(batch, "T2", deps="T1")
        self._start_dev_window(batch)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._commit(Path(self._task("T1")["worktree"]))
        self._run("task_finish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._run("task_publish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        result = self._review(batch)
        self.assertIn("下一窗口", result.stdout)
        self.assertIn("T2", result.stdout)
        self.assertEqual(self._task("T1")["status"], "approved")
        self.assertEqual(self._task("T2")["status"], "ready")

    def test_advance_integrating_prints_review_window(self):
        batch = "batch/test"
        self._init(batch)
        self._add(batch, "T1")
        self._add(batch, "T2", deps="T1")
        self._start_dev_window(batch)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._commit(Path(self._task("T1")["worktree"]))
        self._run("task_finish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._run("task_publish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._review(batch)
        result = self._advance(batch, "integrating")
        self.assertIn("review window", result.stdout)
        self.assertIn("本轮未完成: (none)", result.stdout)
        self.assertIn("下一窗口", result.stdout)
        self.assertIn("T2(ready)", result.stdout)

    def test_ready_task_blocks_review_window(self):
        batch = "batch/test"
        self._init(batch)
        self._add(batch, "T1")
        self._add(batch, "T2")
        self._start_dev_window(batch)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._commit(Path(self._task("T1")["worktree"]))
        self._run("task_finish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._run("task_publish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        review_dir = self._review_dir(batch)
        result = self._raw(
            "task_review.py", "--repo", str(self.repo), "--batch", batch,
            "--task", "T1", "--part-dir", str(review_dir),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("统一审核窗口未就绪", result.stderr)
        self.assertIn("T2", result.stderr)
        self.assertEqual(self._task("T1")["status"], "published")

    def test_stacked_start_falls_back_to_base_after_parent_merged(self):
        batch = "batch/test"
        self._init(batch)
        self._add(batch, "T1")
        self._add(batch, "T2", deps="T1")
        self._start_dev_window(batch)
        self._run("task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._commit(Path(self._task("T1")["worktree"]), "parent")
        self._run("task_finish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._run("task_publish.py", "--repo", str(self.repo), "--batch", batch, "--task", "T1")
        self._review(batch)
        self._advance(batch, "integrating")
        self._run("pr_merge.py", "--repo", str(self.repo), "--batch", batch)
        self.assertEqual(self._task("T1")["status"], "merged")
        result = self._run(
            "task_start.py", "--repo", str(self.repo), "--batch", batch, "--task", "T2"
        )
        self.assertIn("不再作为 stacked 起点", result.stdout)
        wt2 = Path(self._task("T2")["worktree"])
        self.assertFalse((wt2 / "change.txt").exists())
        self.assertEqual(
            self._git("rev-parse", "HEAD", cwd=wt2).stdout.strip(),
            self._git("rev-parse", "main").stdout.strip(),
        )

    def test_from_pr_uses_real_head(self):
        self._git("checkout", "-b", "feature/pr")
        (self.repo / "pr.txt").write_text("from pr\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "pr")
        sha = self._git("rev-parse", "HEAD").stdout.strip()
        self._git("push", "-u", "origin", "feature/pr")
        subprocess.run(["git", "--git-dir", str(self.root / "origin.git"), "update-ref", "refs/pull/1/head", sha], check=True)
        self._git("checkout", "main")
        self._git("branch", "-D", "feature/pr")
        self._set_gh(branch="feature/pr", base="main", head=sha, track=False)
        self._init()
        self._add(from_pr=1)
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._advance("batch/test", "planned")
        self._advance("batch/test", "developing")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        wt = Path(self._task()["worktree"])
        self.assertTrue((wt / "pr.txt").is_file())
        self.assertEqual(self._git("rev-parse", "HEAD", cwd=wt).stdout.strip(), sha)

    def test_review_archive_preflight(self):
        wt = self._new_task()
        self._commit(wt)
        self._finish()
        self._publish()
        review_dir = self._review_dir()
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

    def test_review_rejects_wrong_part_dir(self):
        wt = self._new_task()
        self._commit(wt)
        self._finish()
        self._publish()
        wrong = self.root / "wrong-review"
        result = self._raw(
            "task_review.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--part-dir", str(wrong),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--part-dir 必须是", result.stderr)

    def test_review_rejects_missing_acceptance_coverage(self):
        wt = self._new_task()
        self._commit(wt)
        self._finish()
        self._publish()
        review_dir = self._review_dir()
        part = review_dir / "R1-review-part1.md"
        part.write_text(
            part.read_text(encoding="utf-8").replace("验收", "其他"),
            encoding="utf-8",
        )
        result = self._raw(
            "task_review.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--part-dir", str(review_dir),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("审核未覆盖任务验收项", result.stderr)

    def test_v2_manifest_without_head_fields(self):
        wt = self._new_task()
        path = self._manifest_path()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        for key in ("start_head", "dev_head", "reviewed_head", "review_branch", "approved_head"):
            manifest["tasks"][0].pop(key, None)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self._commit(wt)
        self._finish()
        self._publish()
        self._review()
        self.assertEqual(self._task()["status"], "approved")

    def test_v1_manifest_still_runs(self):
        self._init()
        self._add()
        path = self._manifest_path()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["version"] = 1
        manifest["repo"] = str(self.repo)
        manifest.pop("workspace")
        manifest.pop("repos")
        manifest["tasks"][0].pop("repo_id", None)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._advance("batch/test", "planned")
        self._advance("batch/test", "developing")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        wt = Path(self._task()["worktree"])
        self._commit(wt)
        self._finish()
        self._publish()
        self._review()
        self.assertEqual(self._task()["status"], "approved")

    def test_empty_acceptance_rejected(self):
        self._init()
        result = self._raw(
            "task_add.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--id", "T1", "--repo-id", "_root", "--title", "T1", "--acceptance", "[]",
        )
        self.assertNotEqual(result.returncode, 0)


    def test_reopen_done_dev_after_fix_is_new_round(self):
        wt, _head = self._reviewed(fail=True)
        review = Path(self._task()["last_review_path"])
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        notes = self.root / "fix.md"
        notes.write_text(self._fix(review, "fixed"), encoding="utf-8")
        self._commit(wt, "v2-fix", "fix.txt")
        self._finish("batch/test", "--fix-notes-file", str(notes))
        self._publish()
        archived = review.parent / "R1-fix.md"
        self.assertTrue(archived.exists())
        # 修复已归档后再次重开 = 新一轮开发，不要求重写 R1-fix.md
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self.assertFalse(self._task()["from_changes_requested"])
        self._commit(wt, "v3-more", "more.txt")
        self._finish()
        self._publish()
        self._review()
        self.assertEqual(self._task()["status"], "approved")
        self.assertEqual(self._task()["review_round"], 2)
        self.assertEqual(
            archived.read_text(encoding="utf-8"), notes.read_text(encoding="utf-8")
        )

    def test_update_base_invalidates_approval(self):
        _wt, head = self._reviewed()
        self.assertEqual(self._task()["status"], "approved")
        # 同值重写不影响批准
        self._run(
            "task_update.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--base", "main",
        )
        self.assertEqual(self._task()["approved_head"], head)
        self.assertEqual(self._task()["status"], "approved")
        # base 真正变化 → 批准作废并回退到 published，必须重新审核
        result = self._run(
            "task_update.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--base", "develop",
        )
        task = self._task()
        self.assertEqual(task["base"], "develop")
        self.assertEqual(task["approved_head"], "")
        self.assertEqual(task["status"], "published")
        self.assertIn("作废", result.stdout)

    def test_fresh_reopen_and_force_publish_after_rebase(self):
        wt, _head = self._reviewed()
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        self._git("reset", "--hard", "origin/main", cwd=wt)
        self._commit(wt, "rebased", "rebased.txt")
        result = self._raw(
            "task_finish.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--fresh", result.stderr)
        self._run(
            "task_start.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--fresh",
        )
        self.assertEqual(self._task()["start_head"], "")
        self.assertEqual(self._task()["approved_head"], "")
        self._finish()
        # 历史已重写：普通 push 被远端拒绝，必须显式 --force-with-lease
        result = self._raw(
            "task_publish.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1"
        )
        self.assertNotEqual(result.returncode, 0)
        self._run(
            "task_publish.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--force-with-lease",
        )
        self._review()
        self.assertEqual(self._task()["status"], "approved")
        self.assertEqual(self._task()["review_round"], 2)

    def test_continue_inherits_merge_method(self):
        self._reviewed()
        self._set_gh(merge_ok=False)
        self._advance("batch/test", "integrating")
        result = self._raw(
            "pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--method", "merge", "--delete-branch",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._task()["status"], "blocked")
        self.assertEqual(self._task()["merge_method"], "merge")
        self.assertTrue(self._task()["merge_delete_branch"])
        self._set_gh(merge_ok=True)
        self._run(
            "pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--task", "T1", "--continue",
        )
        self.assertEqual(self._task()["status"], "merged")
        log = Path(self.env["FAKE_GH_LOG"]).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(log), 2)
        self.assertIn("--merge", log[0])
        self.assertIn("--merge", log[1])
        self.assertNotIn("--squash", log[1])
        self.assertIn("--delete-branch", log[1])

    def test_batch_init_freezes_config_snapshot(self):
        self._write_config(
            "global:\n"
            "  commit:\n"
            "    skill:\n"
            "      - storage-review\n"
            "  merge:\n"
            "    mode: auto\n"
            "    method: merge\n"
        )
        self._init()
        config = self._manifest()["batch"]["config"]
        self.assertEqual(config["meta"]["source"], "parallel-root")
        self.assertEqual(config["global"]["commit"]["skill"], ["storage-review"])
        self.assertEqual(config["global"]["merge"]["mode"], "auto")
        self.assertEqual(config["global"]["merge"]["method"], "merge")

    def test_pr_merge_uses_snapshot_method_in_auto_mode(self):
        self._write_config(
            "global:\n  merge:\n    mode: auto\n    method: merge\n"
        )
        self._reviewed()
        self._advance("batch/test", "integrating")
        self._run("pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test")
        log = Path(self.env["FAKE_GH_LOG"]).read_text(encoding="utf-8")
        self.assertIn("--merge", log)
        self.assertNotIn("--squash", log)

    def test_ask_mode_ignores_snapshot_method(self):
        self._write_config("global:\n  merge:\n    method: merge\n")
        self._reviewed()
        self._advance("batch/test", "integrating")
        result = self._run(
            "pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test"
        )
        log = Path(self.env["FAKE_GH_LOG"]).read_text(encoding="utf-8")
        self.assertIn("--squash", log)
        self.assertNotIn("--merge", log)
        self.assertIn("mode=ask", result.stdout)
        self.assertIn("不生效", result.stdout)

    def test_cli_method_overrides_snapshot(self):
        self._write_config(
            "global:\n  merge:\n    mode: auto\n    method: merge\n"
        )
        self._reviewed()
        self._advance("batch/test", "integrating")
        self._run(
            "pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test",
            "--method", "squash",
        )
        log = Path(self.env["FAKE_GH_LOG"]).read_text(encoding="utf-8")
        self.assertIn("--squash", log)

    def test_pr_merge_backfills_missing_snapshot(self):
        self._reviewed()
        path = self._manifest_path()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["batch"].pop("config", None)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self._advance("batch/test", "integrating")
        self._run("pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertEqual(self._task()["status"], "merged")
        self.assertIn("config", self._manifest()["batch"])

    def test_mode_auto_reports_direct_merge(self):
        self._write_config("global:\n  merge:\n    mode: auto\n")
        self._reviewed()
        self._advance("batch/test", "integrating")
        result = self._run(
            "pr_merge.py", "--repo", str(self.repo), "--batch", "batch/test"
        )
        self.assertIn("mode=auto", result.stdout)
        self.assertEqual(self._task()["status"], "merged")

    def test_legacy_layout_manifest_still_runs(self):
        self._init()
        self._add()
        new_meta = self._manifest_path().parent
        # 子进程 HOME 被重定向到 self.home，旧布局路径需按同一 HOME 拼接
        legacy_meta = (
            self.home / common.PARALLEL_HOME
            / common.project_name_normalized_legacy(self.repo)
            / "batches" / common.branch_dashes("batch/test")
        )
        self.assertNotEqual(new_meta, legacy_meta)
        legacy_meta.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(new_meta), str(legacy_meta))
        mpath = legacy_meta / "manifest.json"
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        manifest["batch"]["meta_dir"] = str(legacy_meta)
        mpath.write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(self._manifest_path(), mpath)
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._advance("batch/test", "planned")
        self._advance("batch/test", "developing")
        self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1")
        wt = Path(self._task()["worktree"])
        # 旧布局 manifest 的 worktree 与 history 都必须留在旧平行根下
        legacy_root = legacy_meta.parent.parent.resolve()
        self.assertTrue(str(wt.resolve()).startswith(str(legacy_root)))
        self._commit(wt)
        self._finish()
        self._publish()
        self._review()
        self.assertEqual(self._task()["status"], "approved")
        self.assertTrue(
            Path(self._task()["last_review_path"]).resolve().is_relative_to(legacy_meta.resolve())
        )

    def test_from_pr_head_mismatch_rejected(self):
        self._git("checkout", "-b", "feature/pr")
        (self.repo / "pr.txt").write_text("from pr\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "pr")
        sha = self._git("rev-parse", "HEAD").stdout.strip()
        self._git("push", "-u", "origin", "feature/pr")
        subprocess.run(
            ["git", "--git-dir", str(self.root / "origin.git"), "update-ref", "refs/pull/1/head", sha],
            check=True,
        )
        self._git("checkout", "main")
        self._git("branch", "-D", "feature/pr")
        # gh 看到的 head 与实际 fetch 到的不一致（拉取竞态）→ 必须拒绝
        self._set_gh(branch="feature/pr", base="main", head="b" * 40, track=False)
        self._init()
        self._add(from_pr=1)
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._advance("batch/test", "planned")
        self._advance("batch/test", "developing")
        result = self._raw(
            "task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", "T1"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("headRefOid", result.stderr)

    def test_cleanup_skips_dirty_cancelled_worktree(self):
        self._init()
        self._add(task_id="T1")
        self._add(task_id="T2")
        self._run("task_plan.py", "--repo", str(self.repo), "--batch", "batch/test")
        self._advance("batch/test", "planned")
        self._advance("batch/test", "developing")
        for task_id in ("T1", "T2"):
            self._run("task_start.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", task_id)
        wt1 = Path(self._task("T1")["worktree"])
        wt2 = Path(self._task("T2")["worktree"])
        (wt2 / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
        for task_id in ("T1", "T2"):
            self._run("task_cancel.py", "--repo", str(self.repo), "--batch", "batch/test", "--task", task_id)
        self._advance("batch/test", "done")
        result = self._run("batch_cleanup.py", "--repo", str(self.repo), "--batch", "batch/test")
        self.assertIn("未完全清理", result.stdout)
        self.assertFalse(wt1.exists())
        self.assertTrue(wt2.exists())
        self.assertTrue(self._task("T2")["worktree"])


if __name__ == "__main__":
    unittest.main()
