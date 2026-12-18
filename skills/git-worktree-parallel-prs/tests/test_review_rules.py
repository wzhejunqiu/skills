#!/usr/bin/env python3
"""Mirrored Review/Fix and HEAD parser contract tests."""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import common  # noqa: E402
import task_review  # noqa: E402


def quiet(fn, *args, **kwargs):
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(
        io.StringIO()
    ):
        return fn(*args, **kwargs)


def review(verdict="FAIL", finding=True, severity="blocker", acceptance="not met"):
    findings = "none"
    if finding:
        findings = f"""### R1-1: 空输入
- Severity: {severity}
- Category: correctness
- Location: src/a.py:42
- Snippet: `x.strip()`
- Summary: 空输入
- Detail: None 导致异常
- Suggestion: 增加校验"""
    return f"""# Review R1 — T1
- Verdict: {verdict}
- Base: main@abc
- Head: feat@def
- Scope: src/a.py
- Acceptance: 空输入返回 400

## Summary
审核结论。

## Findings
{findings}

## Acceptance check
- [{'x' if acceptance == 'met' else ' '}] 空输入返回 400: {acceptance} — 结果

## Verification
- [x] `pytest` — completed
"""


def part(no, total, verdict="PASS", finding_id="", severity="blocker"):
    findings = "none"
    acceptance = "- [x] 验收: met — passed"
    if finding_id:
        findings = f"""### {finding_id}: 问题
- Severity: {severity}
- Category: correctness
- Location: src/a.py:{no}
- Snippet: `x = 1`
- Summary: 问题
- Detail: 细节
- Suggestion: 修复"""
    if verdict == "FAIL":
        acceptance = "- [ ] 验收: not met — 未处理"
    return f"""# Review R1 Part {no} — T1 — tests
- Part: {no}/{total}
- Focus: tests
- Verdict: {verdict}
- Base: main@abc
- Head: feat@def
- Scope: src/a.py
- Acceptance: 验收

## Summary
Part {no}。

## Findings
{findings}

## Acceptance check
{acceptance}

## Verification
- [x] `pytest` — completed
"""


def fix_doc():
    return """# Fix R1 — T1
- Review: history/T1/R1-review.md
- Overall: complete

## Responses
### R1-1: 空输入
- Status: fixed
- Commit: abcdef1
- Change: 增加校验
- Test: `pytest` — passed

## Unresolved
无

## Verification
- [x] `pytest` — passed
"""


class ReviewRulesTests(unittest.TestCase):
    def test_valid_pass_fail(self):
        self.assertEqual(task_review.validate_review_skeleton(review(), 1), "FAIL")
        passed = review("PASS", severity="minor", acceptance="met")
        self.assertEqual(task_review.validate_review_skeleton(passed, 1), "PASS")

    def test_required_single_sections(self):
        for section in ("Summary", "Verification"):
            text = review().replace(f"## {section}", f"## Removed {section}")
            with self.subTest(section=section), self.assertRaises(SystemExit):
                quiet(task_review.validate_review_skeleton, text, 1)

    def test_finding_required_fields_and_enums(self):
        changes = [
            ("- Snippet: `x.strip()`\n", ""),
            ("src/a.py:42", "src/a.py"),
            ("Severity: blocker", "Severity: blocker | major"),
            ("Category: correctness", "Category: other"),
        ]
        for old, new in changes:
            with self.subTest(old=old), self.assertRaises(SystemExit):
                quiet(task_review.validate_review_skeleton, review().replace(old, new), 1)

    def test_location_rejects_absolute(self):
        for loc in ("/abs/a.py:1", "C:\\repo\\a.py:2", "\\\\share\\a.py:3"):
            with self.subTest(loc=loc), self.assertRaises(SystemExit):
                quiet(
                    task_review.validate_review_skeleton,
                    review().replace("src/a.py:42", loc),
                    1,
                )

    def test_base_alignment(self):
        task_review.validate_base_field("- Base: feature/x@abcdef1\n", "feature/x")
        task_review.validate_base_field("- Base: origin/feature/x\n", "feature/x")
        task_review.validate_base_field("- Base: abcdef1\n", "feature/x")
        with self.assertRaises(SystemExit):
            quiet(task_review.validate_base_field, "- Base: main\n", "feature/x")

    def test_verdict_consistency(self):
        with self.assertRaises(SystemExit):
            quiet(task_review.validate_review_skeleton, review("PASS"), 1)
        with self.assertRaises(SystemExit):
            quiet(task_review.validate_review_skeleton, review("FAIL", severity="minor", acceptance="met"), 1)
        with self.assertRaises(SystemExit):
            quiet(task_review.validate_review_skeleton, review("FAIL", finding=False), 1)

    def test_not_met_marker_ignores_evidence(self):
        text = review("PASS", severity="minor", acceptance="met").replace(
            "met — 结果", "met — 上一轮 not met，本轮已补齐"
        )
        self.assertEqual(task_review.validate_review_skeleton(text, 1), "PASS")

    def test_wrong_round_and_duplicate_ids(self):
        with self.assertRaises(SystemExit):
            quiet(task_review.validate_review_skeleton, review().replace("R1-1", "R2-1"), 1)
        text = review().replace("## Acceptance check", "### R1-1: 重复\n- Severity: minor\n## Acceptance check")
        with self.assertRaises(SystemExit):
            quiet(task_review.validate_review_skeleton, text, 1)


class MergeTests(unittest.TestCase):
    def test_merge_preserves_ids_and_any_fail(self):
        merged = task_review.merge_review_parts([
            ("R1-review-part1.md", part(1, 2, "FAIL", "R1-p1-1")),
            ("R1-review-part2.md", part(2, 2, "PASS", "R1-p2-1", "minor")),
        ], 1, "T1")
        self.assertIn("## Part results", merged)
        self.assertIn("R1-p1-1", merged)
        self.assertIn("R1-p2-1", merged)
        self.assertEqual(task_review.validate_review_skeleton(merged, 1), "FAIL")

    def test_merge_rejects_head_and_part_mismatch(self):
        p2 = part(2, 2).replace("Head: feat@def", "Head: other@123")
        for parts in (
            [("R1-review-part1.md", part(1, 2)), ("R1-review-part2.md", p2)],
            [("R1-review-part1.md", part(1, 2)), ("R1-review-part3.md", part(3, 2))],
            [("R1-review-part2.md", part(2, 2, "FAIL", "R1-p1-1"))],
        ):
            with self.subTest(parts=[p[0] for p in parts]), self.assertRaises(SystemExit):
                quiet(task_review.merge_review_parts, parts, 1, "T1")


class FixRulesTests(unittest.TestCase):
    def test_complete_fix(self):
        self.assertEqual(common.validate_fix_skeleton(fix_doc(), 1, ["R1-1"]), [])

    def test_required_commit_test_change_verification(self):
        for fragment in ("- Commit: abcdef1\n", "- Test: `pytest` — passed\n", "- Change: 增加校验\n", "## Verification"):
            text = fix_doc().replace(fragment, "" if fragment != "## Verification" else "## Removed")
            with self.subTest(fragment=fragment):
                self.assertTrue(common.validate_fix_skeleton(text, 1, ["R1-1"]))

    def test_unresolved_and_overall(self):
        text = fix_doc().replace("Overall: complete", "Overall: partial").replace(
            "- Status: fixed\n- Commit: abcdef1\n- Change: 增加校验\n- Test: `pytest` — passed",
            "- Status: deferred\n- Commit: -\n- Change: 未修改\n- Test: 未运行\n- Note: owner=@a，deadline=2026-12-15",
        )
        self.assertTrue(common.validate_fix_skeleton(text, 1, ["R1-1"]))
        text = text.replace("## Unresolved\n无", "## Unresolved\n| ID | Status | Owner | Deadline | Tracking |\n|---|---|---|---|---|\n| R1-1 | deferred | @a | 2026-12-15 | #1 |")
        self.assertEqual(common.validate_fix_skeleton(text, 1, ["R1-1"]), [])


class ReviewWindowTests(unittest.TestCase):
    @staticmethod
    def _task(tid, status, deps=None):
        return {"id": tid, "status": status, "depends_on": deps or []}

    def test_window_blocks_unfinished_batch(self):
        current = self._task("T1", "published")
        for status in ("planned", "ready", "developing", "done_dev"):
            with self.subTest(status=status), self.assertRaises(SystemExit):
                quiet(
                    task_review.validate_review_window,
                    {"tasks": [current, self._task("T2", status)]},
                    current,
                )

    def test_window_allows_reviewed_and_merged_states(self):
        current = self._task("T1", "published")
        tasks = [current] + [
            self._task(f"T{i}", status)
            for i, status in enumerate(
                (
                    "published",
                    "changes_requested",
                    "approved",
                    "integrating",
                    "merged",
                    "blocked",
                    "cancelled",
                ),
                start=2,
            )
        ]
        quiet(task_review.validate_review_window, {"tasks": tasks}, current)

    def test_window_blocks_planned_with_satisfied_dependencies(self):
        current = self._task("T1", "published")
        tasks = [
            current,
            self._task("T2", "planned", deps=["T3"]),
            self._task("T3", "merged"),
        ]
        with self.assertRaises(SystemExit):
            quiet(task_review.validate_review_window, {"tasks": tasks}, current)

    def test_window_defers_planned_with_unmet_dependencies(self):
        current = self._task("T1", "published")
        tasks = [
            current,
            self._task("T2", "planned", deps=["T3"]),
            self._task("T3", "published"),
        ]
        quiet(task_review.validate_review_window, {"tasks": tasks}, current)

    def test_window_defers_ready_with_unmet_dependencies(self):
        current = self._task("T1", "published")
        tasks = [
            current,
            self._task("T2", "ready", deps=["T3"]),
            self._task("T3", "published"),
        ]
        quiet(task_review.validate_review_window, {"tasks": tasks}, current)

    def test_window_blocks_developing_with_unmet_dependencies(self):
        current = self._task("T1", "published")
        tasks = [
            current,
            self._task("T2", "developing", deps=["T3"]),
            self._task("T3", "published"),
        ]
        with self.assertRaises(SystemExit):
            quiet(task_review.validate_review_window, {"tasks": tasks}, current)


class HeadTests(unittest.TestCase):
    def test_supported_head_forms(self):
        actual = "a" * 40
        for value in ("a" * 8, f"feat/x@{actual}"):
            with self.subTest(value=value):
                common.validate_head_field(f"- Head: {value}\n", actual, "feat/x")
        for value in (
            "HEAD", "other@aaaaaaaa", "bbbbbbbb", "feat@not-a-sha",
            "a", "aaaaaa", "feat/x@aaaaaa",
        ):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                quiet(common.validate_head_field, f"- Head: {value}\n", actual, "feat/x")


if __name__ == "__main__":
    unittest.main()
