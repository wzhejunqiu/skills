#!/usr/bin/env python3
"""Unit tests for scripts/common.py helpers."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import common  # noqa: E402


def quiet(fn, *args, **kwargs):
    """Run fn while swallowing stderr (die prints there)."""
    with contextlib.redirect_stderr(io.StringIO()):
        return fn(*args, **kwargs)


class HelperTests(unittest.TestCase):
    def test_normalize_base_name(self):
        self.assertEqual(common.normalize_base_name("origin/main"), "main")
        self.assertEqual(common.normalize_base_name("origin/origin/main"), "main")
        self.assertEqual(common.normalize_base_name("release/v1"), "release/v1")
        self.assertEqual(common.normalize_base_name("  main  "), "main")
        self.assertEqual(common.normalize_base_name(""), "")

    def test_branch_dir_name_avoids_collision(self):
        a = common.branch_dir_name("feat/a-b")
        b = common.branch_dir_name("feat/a/b")
        self.assertNotEqual(a, b)
        self.assertEqual(a, common.branch_dir_name("feat/a-b"))
        self.assertFalse(a.startswith("-"))

    def test_extract_finding_ids(self):
        text = "### R1-1\n### R2-1: 短标题\n### R2-2：中文冒号\n"
        self.assertEqual(common.extract_finding_ids(text, 2), ["R2-1", "R2-2"])
        self.assertEqual(common.extract_finding_ids(text, 3), [])

    def test_finding_block_and_field_value(self):
        text = (
            "### R1-1: 空密码\n"
            "- Severity: blocker\n"
            "- Location: src/a.py:42\n"
            "\n"
            "### R1-2: 其他\n"
            "- Severity: minor\n"
        )
        block = common.finding_block(text, "R1-1")
        self.assertEqual(common.field_value(block, "Severity"), "blocker")
        self.assertEqual(common.field_value(block, "Location"), "src/a.py:42")
        self.assertNotIn("R1-2", block)

    def test_parse_repos_json(self):
        self.assertEqual(common.parse_repos_json('["a","b"]'), ["a", "b"])
        with self.assertRaises(SystemExit):
            quiet(common.parse_repos_json, "not-json")
        with self.assertRaises(SystemExit):
            quiet(common.parse_repos_json, "[]")

    def test_select_repos_from_discover(self):
        discovered = [
            {"id": "a", "path": "/x/a"},
            {"id": "b", "path": "/x/b"},
        ]
        selected = common.select_repos_from_discover(discovered, ["b"])
        self.assertEqual([r["id"] for r in selected], ["b"])
        with self.assertRaises(SystemExit):
            quiet(common.select_repos_from_discover, discovered, ["missing"])

    def test_assert_acyclic(self):
        ok = [
            {"id": "A", "depends_on": []},
            {"id": "B", "depends_on": ["A"]},
        ]
        common.assert_acyclic(ok)

        cyclic = [
            {"id": "A", "depends_on": ["B"]},
            {"id": "B", "depends_on": ["A"]},
        ]
        with self.assertRaises(SystemExit):
            quiet(common.assert_acyclic, cyclic)

        self_dep = [{"id": "A", "depends_on": ["A"]}]
        with self.assertRaises(SystemExit):
            quiet(common.assert_acyclic, self_dep)

    def test_validate_id(self):
        self.assertEqual(common.validate_id("T1", "--id"), "T1")
        self.assertEqual(common.validate_id("task.1_x-2", "--id"), "task.1_x-2")
        self.assertEqual(
            common.validate_id("batch/auth", "--batch", allow_slash=True),
            "batch/auth",
        )
        for bad in ("", "../evil", "..", "a/b", "-lead", "a\\b", ".hidden"):
            with self.subTest(bad=bad):
                with self.assertRaises(SystemExit):
                    quiet(common.validate_id, bad, "--id")
        for bad in ("batch//x", "/abs", "batch/../x", "batch/"):
            with self.subTest(bad=bad):
                with self.assertRaises(SystemExit):
                    quiet(common.validate_id, bad, "--batch", True)

    def test_discover_repos_disambiguates_sanitized_ids(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            for name in ("a b", "a-b"):
                repo = ws / name
                repo.mkdir()
                subprocess.run(
                    ["git", "init", "-q", "-b", "main"],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                )
            repos = common.discover_repos(ws)
            ids = [r["id"] for r in repos]
            self.assertEqual(len(ids), 2)
            self.assertEqual(len(set(ids)), 2)
            self.assertIn("a-b", ids)

    def test_parallel_paths_have_no_collisions(self):
        self.assertNotEqual(
            common.project_name_normalized(Path("/a/b-c")),
            common.project_name_normalized(Path("/a/b/c")),
        )
        self.assertNotEqual(
            common.batch_meta_dir_ws(Path("/ws"), "batch/a-b"),
            common.batch_meta_dir_ws(Path("/ws"), "batch/a/b"),
        )
        self.assertLessEqual(len(common.branch_dir_name("feat/" + "x" * 300)), 70)
        # 旧布局算法保留不变，既有 manifest 仍可被发现
        self.assertEqual(
            common.project_name_normalized_legacy(Path("/a/b-c")),
            common.project_name_normalized_legacy(Path("/a/b/c")),
        )

    def test_long_dependency_chain_uses_iterative_dfs(self):
        tasks = [
            {"id": f"T{i}", "depends_on": [f"T{i - 1}"] if i else []}
            for i in range(1500)
        ]
        common.assert_acyclic(tasks)
        cyclic = [dict(t) for t in tasks]
        cyclic[0]["depends_on"] = ["T1499"]
        with self.assertRaises(SystemExit):
            quiet(common.assert_acyclic, cyclic)

    def test_archive_notes(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "R1-review.md"
            common.archive_notes("hello\n", dest)
            self.assertEqual(dest.read_text(encoding="utf-8"), "hello\n")
            with self.assertRaises(SystemExit):
                quiet(common.archive_notes, "again\n", dest)
            common.archive_notes("again\n", dest, force=True)
            self.assertEqual(dest.read_text(encoding="utf-8"), "again\n")
            with self.assertRaises(SystemExit):
                quiet(common.archive_notes, "   \n", Path(td) / "x.md")

    def test_review_round_alert(self):
        self.assertEqual(common.REVIEW_ROUND_ALERT, 10)

    def test_default_base_never_guesses_main(self):
        manifest = {
            "version": 1,
            "repo": "/x",
            "batch": {"id": "b", "base": "", "phase": "init", "meta_dir": "/x"},
            "tasks": [],
        }
        self.assertEqual(common.default_base_for_repo(manifest), "")
        self.assertIsNone(common.resolve_base_ref(Path("."), "", soft=True))

    def test_acceptance_status_markers(self):
        evidence_only = "## Acceptance check\n- [x] a: met — 证据: not met 已修复\n"
        self.assertFalse(common.acceptance_not_met(evidence_only))
        self.assertTrue(common.line_not_met("- [ ] b: not met — 未处理"))
        self.assertTrue(common.line_not_met("- [ ] b: 未满足 — 未处理"))
        self.assertFalse(common.line_not_met("- [x] b: met — 已修复"))

    def test_acceptance_coverage(self):
        text = "## Acceptance check\n- [x] 登录失败返回 401: met — ok\n"
        common.validate_acceptance_coverage(text, ["登录失败返回 401"])
        with self.assertRaises(SystemExit):
            quiet(common.validate_acceptance_coverage, text, ["并发 100 请求无重复扣款"])

    def test_review_window_state_splits_deferred(self):
        manifest = {
            "tasks": [
                {"id": "T0", "status": "merged"},
                {"id": "T1", "status": "published"},
                {"id": "T2", "status": "ready", "depends_on": ["T0"]},
                {"id": "T3", "status": "ready", "depends_on": ["T1"]},
                {"id": "T4", "status": "planned"},
                {"id": "T5", "status": "developing", "depends_on": ["T1"]},
                {"id": "T6", "status": "done_dev"},
            ]
        }
        blocking, deferred = common.review_window_state(manifest, exclude_task_id="T1")
        self.assertEqual([t["id"] for t in blocking], ["T2", "T4", "T5", "T6"])
        self.assertEqual([t["id"] for t in deferred], ["T3"])

    def test_review_window_state_excludes_current(self):
        manifest = {
            "tasks": [
                {"id": "T1", "status": "published"},
                {"id": "T2", "status": "ready"},
            ]
        }
        blocking, deferred = common.review_window_state(manifest)
        self.assertEqual([t["id"] for t in blocking], ["T2"])
        self.assertEqual(deferred, [])

    def test_batch_id_mapping_conflict(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(
            Path, "home", return_value=Path(td)
        ):
            ws = Path(td) / "ws"
            ws.mkdir()
            batch_dir = (
                Path(td)
                / common.PARALLEL_HOME
                / common.project_name_normalized_legacy(ws)
                / "batches"
                / "batch-auth"
            )
            batch_dir.mkdir(parents=True)
            manifest = {
                "version": 2,
                "workspace": str(ws),
                "repos": [{"id": "_root", "path": str(ws)}],
                "batch": {
                    "id": "batch/auth",
                    "base": "main",
                    "phase": "init",
                    "meta_dir": str(batch_dir),
                },
                "tasks": [],
            }
            (batch_dir / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            self.assertTrue(common.find_manifest("batch/auth", workspace=ws).is_file())
            with self.assertRaises(SystemExit):
                quiet(common.find_manifest, "batch-auth", workspace=ws)


class ConfigTests(unittest.TestCase):
    def test_parse_config_yaml_subset(self):
        data = common.parse_config_yaml(
            """
# comment
global:
  commit:
    skill:
      - storage-review
      - "go-backend-review"
  merge:
    mode: auto  # inline comment
    method: squash
"""
        )
        self.assertEqual(
            data["global"]["commit"]["skill"],
            ["storage-review", "go-backend-review"],
        )
        self.assertEqual(
            data["global"]["merge"], {"mode": "auto", "method": "squash"}
        )

    def test_load_config_settings_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            settings = common.load_config_settings(ws)
            self.assertEqual(settings["source"], "default")
            self.assertEqual(settings["merge_mode"], "ask")
            self.assertEqual(settings["merge_method"], "squash")
            self.assertEqual(settings["commit_skills"], [])

    def test_load_config_settings_explicit(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            cfg = Path(td) / "cfg.yaml"
            cfg.write_text(
                "global:\n"
                "  commit:\n"
                "    skill: storage-review\n"
                "  merge:\n"
                "    mode: auto\n"
                "    method: merge\n",
                encoding="utf-8",
            )
            settings = common.load_config_settings(ws, str(cfg))
            self.assertEqual(settings["source"], "explicit")
            self.assertEqual(settings["merge_mode"], "auto")
            self.assertEqual(settings["merge_method"], "merge")
            self.assertEqual(settings["commit_skills"], ["storage-review"])

    def test_load_config_rejects_invalid_values(self):
        bad_configs = {
            "deliver": "deliver:\n  commit:\n    mode: single\n",
            "rebase": "global:\n  merge:\n    method: rebase\n",
            "mode": "global:\n  merge:\n    mode: ask-me\n",
            "unknown": "global:\n  merge:\n    auto: true\n",
            "prompt": "global:\n  commit:\n    prompt: hello\n",
        }
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            root = common.parallel_root_ws(ws)
            root.mkdir(parents=True)
            cfg = root / "config.yaml"
            for name, text in bad_configs.items():
                with self.subTest(name=name):
                    cfg.write_text(text, encoding="utf-8")
                    with self.assertRaises(SystemExit):
                        quiet(common.load_config_settings, ws)

    def test_config_snapshot_roundtrip(self):
        settings = {
            "path": "/tmp/config.yaml",
            "source": "parallel-root",
            "commit_skills": ["storage-review"],
            "merge_mode": "auto",
            "merge_method": "merge",
        }
        snapshot = common.capture_config_snapshot(settings)
        common.validate_config_snapshot(snapshot)
        self.assertEqual(common.snapshot_merge_mode(snapshot), "auto")
        self.assertEqual(common.snapshot_merge_method(snapshot), "merge")
        self.assertEqual(common.snapshot_commit_skills(snapshot), ["storage-review"])
        lines = common.batch_config_lines(snapshot)
        self.assertTrue(any("global.merge.mode: auto" in line for line in lines))
        self.assertTrue(
            any("mode=auto 时的 pr_merge 缺省值" in line for line in lines)
        )
        self.assertTrue(any("mode=auto" in line for line in lines))

        broken = {
            "meta": {},
            "global": {"commit": {"skill": []}, "merge": {"mode": "auto"}},
        }
        with self.assertRaises(SystemExit):
            quiet(common.validate_config_snapshot, broken)

    def test_config_lines_mark_method_inactive_for_ask(self):
        settings = {
            "path": "",
            "source": "default",
            "commit_skills": [],
            "merge_mode": "ask",
            "merge_method": "merge",
        }
        lines = common.config_requirement_lines(settings)
        self.assertTrue(
            any("mode=ask 时不生效" in line for line in lines), lines
        )
        self.assertTrue(
            any("由主代理按改动自行决定" in line for line in lines), lines
        )

    def test_ensure_batch_config_backfills_manifest(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(
            Path, "home", return_value=Path(td)
        ):
            ws = Path(td) / "ws"
            ws.mkdir()
            root = common.parallel_root_ws(ws)
            root.mkdir(parents=True)
            (root / "config.yaml").write_text(
                "global:\n  merge:\n    mode: auto\n", encoding="utf-8"
            )
            meta = common.batch_meta_dir_ws(ws, "batch/test")
            meta.mkdir(parents=True)
            mpath = meta / "manifest.json"
            manifest = {
                "version": 2,
                "workspace": str(ws),
                "repos": [{"id": "_root", "path": str(ws)}],
                "batch": {
                    "id": "batch/test",
                    "base": "main",
                    "phase": "init",
                    "meta_dir": str(meta),
                },
                "tasks": [],
            }
            snapshot = common.ensure_batch_config(manifest, mpath, ws)
            self.assertEqual(common.snapshot_merge_mode(snapshot), "auto")
            saved = json.loads(mpath.read_text(encoding="utf-8"))
            self.assertEqual(
                saved["batch"]["config"]["global"]["merge"]["mode"], "auto"
            )


class GitBaseTests(unittest.TestCase):
    def _git(self, repo: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=repo, check=True, capture_output=True, text=True
        )

    def _commit(self, repo: Path, message: str) -> None:
        self._git(repo, "add", ".")
        self._git(
            repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            message,
        )

    def test_resolve_base_ref_with_slash(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bare = root / "origin.git"
            repo = root / "repo"
            subprocess.run(
                ["git", "init", "--bare", str(bare)],
                check=True,
                capture_output=True,
            )
            repo.mkdir()
            self._git(repo, "init", "-b", "main")
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            self._commit(repo, "init")
            self._git(repo, "remote", "add", "origin", str(bare))
            self._git(repo, "push", "-u", "origin", "main")

            self._git(repo, "checkout", "-b", "release/v1")
            (repo / "v1.txt").write_text("v1\n", encoding="utf-8")
            self._commit(repo, "v1")
            self._git(repo, "push", "-u", "origin", "release/v1")
            self._git(repo, "checkout", "main")

            ref = common.resolve_base_ref(repo, "release/v1", fetch=True)
            self.assertEqual(ref, "release/v1")
            self.assertIsNone(
                common.resolve_base_ref(repo, "missing/base", fetch=False, soft=True)
            )

    def test_resolve_base_ref_fetch_false_never_fetches(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bare = root / "origin.git"
            repo = root / "repo"
            subprocess.run(
                ["git", "init", "--bare", str(bare)], check=True, capture_output=True
            )
            repo.mkdir()
            self._git(repo, "init", "-b", "main")
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            self._commit(repo, "init")
            self._git(repo, "remote", "add", "origin", str(bare))
            self._git(repo, "checkout", "-b", "dev")
            (repo / "dev.txt").write_text("dev\n", encoding="utf-8")
            self._commit(repo, "dev")
            self._git(repo, "push", "-u", "origin", "dev")
            self._git(repo, "checkout", "main")
            self._git(repo, "branch", "-D", "dev")
            # Drop remote-tracking refs so only a real fetch could resolve dev.
            subprocess.run(
                ["git", "update-ref", "-d", "refs/remotes/origin/dev"],
                cwd=repo,
                check=True,
                capture_output=True,
            )

            self.assertIsNone(
                common.resolve_base_ref(repo, "dev", fetch=False, soft=True)
            )
            self.assertEqual(
                common.resolve_base_ref(repo, "dev", fetch=True), "origin/dev"
            )

    def test_status_clean(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            self._git(repo, "init", "-b", "main")
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            self._commit(repo, "init")
            self.assertTrue(common.status_clean(repo))
            (repo / "dirty.txt").write_text("x\n", encoding="utf-8")
            self.assertFalse(common.status_clean(repo))


if __name__ == "__main__":
    unittest.main()
