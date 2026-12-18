#!/usr/bin/env python3
"""Tests for shared local helpers and discovery rules."""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import common  # noqa: E402


def quiet(fn, *args, **kwargs):
    with contextlib.redirect_stderr(io.StringIO()):
        return fn(*args, **kwargs)


class HelperTests(unittest.TestCase):
    def test_branch_slug_collision(self):
        self.assertNotEqual(common.branch_slug("feat/a-b"), common.branch_slug("feat/a/b"))

    def test_strict_json_lists(self):
        self.assertEqual(common.parse_json_string_list('[" a "]', "--scope"), ["a"])
        self.assertEqual(
            common.parse_json_string_list('["ok"]', "--acceptance", True), ["ok"]
        )
        for raw in ("[]", "[1]", '[" "]'):
            with self.subTest(raw=raw), self.assertRaises(SystemExit):
                quiet(common.parse_json_string_list, raw, "--acceptance", True)

    def test_config_yaml_subset(self):
        data = common.parse_config_yaml(
            """# top comment
global:
  commit:
    skill:
      - storage-review
      - go-backend-review
deliver:
  commit:
    mode: single
    text: |
      第一行

      第二行
other:
  enabled: true
"""
        )
        self.assertEqual(data["deliver"]["commit"]["mode"], "single")
        self.assertEqual(
            data["global"]["commit"]["skill"],
            ["storage-review", "go-backend-review"],
        )
        self.assertEqual(data["deliver"]["commit"]["text"], "第一行\n\n第二行\n")
        self.assertTrue(data["other"]["enabled"])

    def test_load_deliver_settings_validates_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = ws / "config.yaml"
            cfg.write_text("deliver:\n  commit:\n    mode: squash\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                quiet(common.load_deliver_settings, ws, str(cfg))
            cfg.write_text(
                "global:\n  commit:\n    skill: storage-review\n"
                "deliver:\n  commit:\n    mode: single\n",
                encoding="utf-8",
            )
            settings = common.load_deliver_settings(ws, str(cfg))
            self.assertEqual(settings["source"], "explicit")
            self.assertEqual(settings["commit_mode"], "single")
            self.assertEqual(settings["commit_skills"], ["storage-review"])
            cfg.write_text(
                "global:\n  commit:\n    skill:\n"
                "      - storage-review\n      - go-backend-review\n",
                encoding="utf-8",
            )
            settings = common.load_deliver_settings(ws, str(cfg))
            self.assertEqual(settings["commit_mode"], "default")
            self.assertEqual(
                settings["commit_skills"], ["storage-review", "go-backend-review"]
            )
            # prompt 字段已移除，出现时直接拒绝。
            cfg.write_text("global:\n  commit:\n    prompt: 只审查\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                quiet(common.load_deliver_settings, ws, str(cfg))

    def test_load_deliver_settings_rejects_legacy_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = ws / "config.yaml"
            for text in (
                "deliver:\n  commit_mode: single\n",
                "deliver:\n  commit:\n    skill: storage-review\n",
                "deliver:\n  commit:\n    prompt: 只审查\n",
            ):
                with self.subTest(text=text):
                    cfg.write_text(text, encoding="utf-8")
                    with self.assertRaises(SystemExit):
                        quiet(common.load_deliver_settings, ws, str(cfg))

    def test_load_deliver_settings_source_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = common.load_deliver_settings(Path(tmp))
            self.assertEqual(settings["source"], "default")
            self.assertEqual(settings["commit_mode"], "default")
            self.assertEqual(settings["commit_skills"], [])

    def test_capture_deliver_settings_keeps_config_hierarchy(self):
        snapshot = common.capture_deliver_settings(
            {
                "path": "/tmp/x/config.yaml",
                "source": "parallel-root",
                "commit_mode": "single",
                "commit_skills": ["storage-review"],
            }
        )
        self.assertEqual(snapshot["meta"]["path"], "/tmp/x/config.yaml")
        self.assertEqual(snapshot["meta"]["source"], "parallel-root")
        self.assertRegex(snapshot["meta"]["captured_at"], r"Z$")
        self.assertEqual(snapshot["global"]["commit"]["skill"], ["storage-review"])
        self.assertEqual(snapshot["deliver"]["commit"]["mode"], "single")

    def test_snapshot_accessors_and_validation(self):
        snapshot = {
            "meta": {"path": "/tmp/config.yaml", "source": "explicit"},
            "global": {"commit": {"skill": ["storage-review"]}},
            "deliver": {"commit": {"mode": "single"}},
        }
        self.assertEqual(common.snapshot_meta(snapshot)["source"], "explicit")
        self.assertEqual(common.snapshot_commit_skills(snapshot), ["storage-review"])
        self.assertEqual(common.snapshot_deliver_mode(snapshot), "single")
        common.validate_config_snapshot(snapshot)
        with self.assertRaises(SystemExit):
            quiet(common.validate_config_snapshot, {"global": {}, "deliver": {}})
        with self.assertRaises(SystemExit):
            quiet(
                common.validate_config_snapshot,
                {
                    "global": {"commit": {"skill": []}},
                    "deliver": {"commit": {"mode": "squash"}},
                },
            )

    def test_dependency_validation(self):
        self.assertEqual(common.parse_depends("T1,T2"), ["T1", "T2"])
        with self.assertRaises(SystemExit):
            quiet(common.parse_depends, "T1,T1")
        common.validate_task_deps([
            {"id": "T1", "depends_on": []},
            {"id": "T2", "depends_on": ["T1"]},
        ])
        for tasks in (
            [{"id": "T1", "depends_on": ["T1"]}],
            [{"id": "T1", "depends_on": ["T2"]}, {"id": "T2", "depends_on": ["T1"]}],
            [{"id": "T1", "depends_on": ["missing"]}],
        ):
            with self.subTest(tasks=tasks), self.assertRaises(SystemExit):
                quiet(common.validate_task_deps, tasks)

    def test_archive_atomic_contract(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "R1.md"
            common.archive_notes("one\n", dest)
            self.assertEqual(dest.read_text(encoding="utf-8"), "one\n")
            with self.assertRaises(SystemExit):
                quiet(common.archive_notes, "two\n", dest)
            common.archive_notes("two\n", dest, force=True)
            self.assertEqual(dest.read_text(encoding="utf-8"), "two\n")

    def test_long_dependency_chain_uses_iterative_dfs(self):
        tasks = [
            {"id": f"T{i}", "depends_on": [f"T{i - 1}"] if i else []}
            for i in range(1500)
        ]
        common.validate_task_deps(tasks)
        cyclic = [dict(t) for t in tasks]
        cyclic[0]["depends_on"] = ["T1499"]
        with self.assertRaises(SystemExit):
            quiet(common.validate_task_deps, cyclic)

    def test_unicode_repo_ids_and_collision_suffix(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            for name in ("中文", "a b", "a-b"):
                repo = ws / name
                repo.mkdir()
                subprocess.run(
                    ["git", "init", "-q", "-b", "main"], cwd=repo,
                    check=True, capture_output=True,
                )
            ids = [r["id"] for r in common.discover_repos(ws)]
            self.assertIn("中文", ids)
            self.assertIn("a-b", ids)
            self.assertIn("a-b-2", ids)
            self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
