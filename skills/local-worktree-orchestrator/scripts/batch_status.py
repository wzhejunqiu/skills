#!/usr/bin/env python3
"""Read-only status of batch phase, tasks, and worktrees."""

from __future__ import annotations

import argparse
from pathlib import Path

from common import (
    add_anchor_args,
    batch_config_lines,
    find_manifest_from_args,
    is_v2,
    load_manifest,
    run_git,
)


def main() -> None:
    p = argparse.ArgumentParser(description="打印 batch 状态与任务对照")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    m = load_manifest(mpath)
    batch = m["batch"]

    print(f"manifest: {mpath}")
    if is_v2(m):
        print(f"workspace:{m.get('workspace')}")
        print(f"batch:     {batch.get('id')}")
        print(f"meta:     {batch.get('meta_dir')}")
        print(f"phase:    {batch.get('phase')}")
        print("repos:")
        for r in m.get("repos") or []:
            print(
                f"  - id={r.get('id')} path={r.get('path')} "
                f"base={r.get('base')} batch_branch={r.get('batch_branch')}"
            )
            print(f"    batch_worktree: {r.get('batch_worktree')}")
            print(f"    delivered_head: {r.get('delivered_head') or '-'}")
    else:
        print(f"repo:     {m.get('repo')}")
        print(f"batch:     {batch.get('id')}")
        print(f"branch:   {batch.get('branch')}")
        print(f"worktree: {batch.get('worktree')}")
        print(f"base:     {batch.get('base')}")
        print(f"delivered_head: {batch.get('delivered_head') or '-'}")
        print(f"phase:    {batch.get('phase')}")
    snapshot = batch.get("config")
    if snapshot:
        print("config:   (manifest 快照)")
        for line in batch_config_lines(snapshot):
            print(f"  {line}")
    else:
        print(
            "config:   (未固化；首次 task_start/task_finish/batch_deliver "
            "将按当前 config 补快照)"
        )
    print()
    print("tasks:")
    print(
        f"{'ID':<8} {'REPO':<12} {'STATUS':<18} {'ROUND':<6} {'BRANCH':<32} DEPENDS"
    )
    for t in m.get("tasks", []):
        deps = ",".join(t.get("depends_on") or []) or "-"
        rid = t.get("repo_id") or "-"
        print(
            f"{t.get('id', ''):<8} {rid:<12} {t.get('status', ''):<18} "
            f"{str(t.get('review_round', 0)):<6} {t.get('branch', ''):<32} "
            f"{deps}"
        )
        print(f"         worktree: {t.get('worktree') or '-'}")
        print(f"         start_head: {t.get('start_head') or '-'}")
        print(f"         dev_head: {t.get('dev_head') or '-'}")
        print(f"         reviewed_head: {t.get('reviewed_head') or '-'}")
        print(f"         approved_head: {t.get('approved_head') or '-'}")
        print(f"         merged_head:   {t.get('merged_head') or '-'}")
        if t.get("integrating_from_head") or t.get("integrating_commits"):
            print(
                f"         integrate:     from {t.get('integrating_from_head') or '-'} "
                f"commits={t.get('integrating_commits', 0)}"
            )
        print(f"         last_review: {t.get('last_review_path') or '-'}")
        print(f"         last_fix:    {t.get('last_fix_path') or '-'}")
        if t.get("cancel_reason"):
            print(f"         cancel:      {t.get('cancel_reason')}")
    print()

    if is_v2(m):
        repos = list(m.get("repos") or [])
    else:
        repos = [{"id": "_root", "path": m["repo"]}]
    for r in repos:
        repo_path = r.get("path") or ""
        print(f"git worktree list [{r.get('id')}]:")
        if not repo_path:
            print("  (缺少 repo path)")
        elif not Path(repo_path).is_dir():
            print(f"  (repo 路径不存在: {repo_path})")
        else:
            rr = run_git(["worktree", "list"], cwd=Path(repo_path), check=False)
            print((rr.stdout or rr.stderr or "").rstrip())
        print()


if __name__ == "__main__":
    main()
