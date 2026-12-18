#!/usr/bin/env python3
"""Cancel a local batch task without deleting history or forcing branch removal."""

from __future__ import annotations

import argparse

from common import (
    add_anchor_args,
    deps_merged,
    die,
    find_manifest_from_args,
    get_task,
    load_manifest,
    manifest_lock,
    require_task_status,
    save_manifest,
)

CANCELLABLE = (
    "planned",
    "ready",
    "developing",
    "done_dev",
    "changes_requested",
    "approved",
)


def main() -> None:
    p = argparse.ArgumentParser(description="把任务标记为 cancelled（作废）")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--reason", default="", help="作废原因（写入 manifest）")
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        task = get_task(m, args.task)
        if task.get("status") == "blocked":
            die(
                "Local blocked 任务须先回退 batch merge，再取消",
                next_cmds=[
                    "python3 .../batch_integrate.py --workspace|--repo ... "
                    "--batch ... --task ... --abort"
                ],
            )
        require_task_status(task, CANCELLABLE)
        task["status"] = "cancelled"
        task["cancel_reason"] = args.reason.strip()
        for other in m.get("tasks", []):
            if other.get("status") == "planned" and deps_merged(m, other):
                other["status"] = "ready"
        save_manifest(mpath, m)

    print(f"→ task {task['id']} → cancelled")
    if task.get("worktree"):
        print(f"→ worktree 保留: {task['worktree']}（batch_cleanup 时移除）")
    print("下一步：继续其它任务；全部 merged/cancelled 后 batch_advance --to done → batch_cleanup")


if __name__ == "__main__":
    main()
