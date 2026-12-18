#!/usr/bin/env python3
"""Read-only status of batch phase, tasks, PRs, and worktrees."""

from __future__ import annotations

import argparse

from common import (
    add_anchor_args,
    batch_config_lines,
    find_manifest_from_args,
    is_v2,
    load_manifest,
    review_window_state,
    run_git,
)


def main() -> None:
    p = argparse.ArgumentParser(description="打印 batch 状态与任务/PR 对照")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    m = load_manifest(mpath)
    batch = m["batch"]

    print(f"manifest: {mpath}")
    if is_v2(m):
        print(f"workspace:{m.get('workspace')}")
        print("repos:")
        for r in m.get("repos") or []:
            print(
                f"  - id={r.get('id')} base={r.get('base') or '-'} "
                f"path={r.get('path')}"
            )
    else:
        print(f"repo:     {m.get('repo')}")
    print(f"batch:    {batch.get('id')}")
    print(f"meta:     {batch.get('meta_dir')}")
    print(f"base:     {batch.get('base')}")
    print(f"phase:    {batch.get('phase')}")
    snapshot = batch.get("config")
    if snapshot:
        print("config:   (manifest 快照)")
        for line in batch_config_lines(snapshot):
            print(f"          {line}")
    else:
        print(
            "config:   (未固化；首次 task_start/task_finish/pr_merge "
            "将按当前 config 补快照)"
        )
    print()
    print("tasks:")
    print(
        f"{'ID':<8} {'REPO':<12} {'STATUS':<18} {'ROUND':<6} {'PR':<8} {'BRANCH':<28} BASE/DEPS"
    )
    for t in m.get("tasks", []):
        deps = ",".join(t.get("depends_on") or []) or "-"
        pr = t.get("pr_number")
        pr_s = f"#{pr}" if pr else "-"
        rid = t.get("repo_id") or "-"
        print(
            f"{t.get('id', ''):<8} {rid:<12} {t.get('status', ''):<18} "
            f"{str(t.get('review_round', 0)):<6} {pr_s:<8} "
            f"{t.get('branch', ''):<28} "
            f"base={t.get('base', '-')} deps={deps}"
        )
        print(f"         worktree: {t.get('worktree') or '-'}")
        print(f"         pr_url:   {t.get('pr_url') or '-'}")
        print(f"         start_head: {t.get('start_head') or '-'}")
        print(f"         dev_head: {t.get('dev_head') or '-'}")
        print(f"         reviewed_head: {t.get('reviewed_head') or '-'}")
        print(f"         approved_head: {t.get('approved_head') or '-'}")
        print(f"         last_review: {t.get('last_review_path') or '-'}")
        print(f"         last_fix:    {t.get('last_fix_path') or '-'}")
        if t.get("cancel_reason"):
            print(f"         cancel:      {t.get('cancel_reason')}")
    print()

    blocking, deferred = review_window_state(m)
    print("review window:")
    if blocking:
        detail = ", ".join(
            f"{t.get('id')}({t.get('status')})" for t in blocking
        )
        print(f"  本轮未完成: {detail}")
    else:
        print("  本轮未完成: (none)")
    if deferred:
        detail = ", ".join(
            f"{t.get('id')}({t.get('status')})" for t in deferred
        )
        print(f"  下一窗口:   {detail}（依赖未满足）")
    print()

    if is_v2(m):
        repos = list(m.get("repos") or [])
    else:
        repos = [{"id": "_root", "path": m["repo"]}]
    for r in repos:
        print(f"git worktree list [{r.get('id')}]:")
        rr = run_git(["worktree", "list"], cwd=r["path"], check=False)
        print((rr.stdout or rr.stderr or "").rstrip())
        print()


if __name__ == "__main__":
    main()
