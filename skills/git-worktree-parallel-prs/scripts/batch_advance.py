#!/usr/bin/env python3
"""Advance batch.phase with precondition checks."""

from __future__ import annotations

import argparse

from common import (
    BATCH_PHASE_ORDER,
    add_anchor_args,
    batch_config_lines,
    die,
    find_manifest_from_args,
    load_manifest,
    manifest_lock,
    review_window_state,
    save_manifest,
    validate_task_deps,
)


def main() -> None:
    p = argparse.ArgumentParser(description="推进 batch.phase")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument(
        "--to",
        required=True,
        choices=["planned", "developing", "integrating", "done"],
    )
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        cur = m["batch"]["phase"]
        target = args.to

        if cur == target:
            print(f"→ already phase={cur}")
            return

        if BATCH_PHASE_ORDER.get(target, -1) < BATCH_PHASE_ORDER.get(cur, -1):
            die(f"禁止回退 phase: {cur} → {target}")

        tasks = m.get("tasks", [])

        if target == "planned":
            if cur != "init":
                die(f"进入 planned 需要 phase=init，当前 {cur}")
            if not tasks:
                die("进入 planned 前至少有一个任务")
            validate_task_deps(tasks)
            for t in tasks:
                if t["status"] == "planned":
                    t["status"] = "ready"

        elif target == "developing":
            if cur != "planned":
                die(
                    f"进入 developing 需要 phase=planned（当前 {cur}）",
                    next_cmds=[
                        "python3 .../task_plan.py --workspace|--repo ... --batch ...",
                        "python3 .../batch_advance.py --workspace|--repo ... "
                        "--batch ... --to planned",
                    ],
                )
            if not any(t["status"] == "ready" for t in tasks):
                die("进入 developing 需要至少一个 ready 任务")
            unready = [
                t["id"] for t in tasks if t["status"] not in ("ready", "cancelled")
            ]
            if unready:
                die(
                    f"进入 developing 前所有任务必须 ready/cancelled，仍有: {', '.join(unready)}",
                    next_cmds=[
                        "python3 .../task_plan.py --workspace|--repo ... --batch ...",
                        "再执行 batch_advance --to planned / --to developing",
                    ],
                )

        elif target == "integrating":
            if cur != "developing":
                die(f"进入 integrating 需要 phase=developing，当前 {cur}")
            if not any(t["status"] == "approved" for t in tasks):
                die("进入 integrating 需要至少一个 approved 任务")
            blocking, deferred = review_window_state(m)
            print("→ review window:")
            pending = ", ".join(
                f"{t.get('id')}({t.get('status')})" for t in blocking
            )
            print(f"  本轮未完成: {pending or '(none)'}")
            if deferred:
                later = ", ".join(
                    f"{t.get('id')}({t.get('status')})" for t in deferred
                )
                print(f"  下一窗口:   {later}（依赖未满足）")
            waiting = [
                f"{t.get('id')}({t.get('status')})"
                for t in tasks
                if t.get("status") in ("published", "changes_requested", "blocked")
            ]
            if waiting:
                print(f"  待审/待修: {', '.join(waiting)}")
            if blocking or waiting:
                print("  提示：只有 approved 任务可合入；其余任务保持待审/修复，不随本阶段推进")
            snapshot = m["batch"].get("config")
            if snapshot:
                print("→ 合入配置（manifest 快照）：")
                for line in batch_config_lines(snapshot):
                    print(f"  {line}")
            else:
                print("→ 合入配置：未固化；pr_merge 首次运行将按当前 config 补快照")

        elif target == "done":
            if not tasks:
                die("进入 done 前至少有一个任务")
            unfinished = [
                t["id"]
                for t in tasks
                if t["status"] not in ("merged", "cancelled")
            ]
            if unfinished:
                die(f"仍有未 merged/cancelled 任务: {', '.join(unfinished)}")
            all_cancelled = all(t["status"] == "cancelled" for t in tasks)
            if not all_cancelled and cur != "integrating":
                die(f"进入 done 需要 phase=integrating，当前 {cur}")

        m["batch"]["phase"] = target
        save_manifest(mpath, m)
    print(f"→ phase: {cur} → {target}")


if __name__ == "__main__":
    main()
