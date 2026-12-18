#!/usr/bin/env python3
"""Validate task dependencies and mark all planned tasks ready (phase untouched)."""

from __future__ import annotations

import argparse

from common import (
    add_anchor_args,
    assert_acyclic,
    die,
    find_manifest_from_args,
    load_manifest,
    manifest_lock,
    require_batch_phase,
    save_manifest,
)


def main() -> None:
    p = argparse.ArgumentParser(description="校验依赖并把全部任务标 ready")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("init", "planned"))

        if not m.get("tasks"):
            die("尚无任务，先 task_add.py")

        by_id = {t["id"]: t for t in m["tasks"]}
        for t in m["tasks"]:
            for d in t.get("depends_on") or []:
                if d == t["id"]:
                    die(f"任务不能依赖自己: {t['id']}")
                if d not in by_id:
                    die(f"任务 {t['id']} 依赖不存在: {d}")

        assert_acyclic(m["tasks"])

        ready = []
        for t in m["tasks"]:
            if t["status"] in ("planned", "ready"):
                t["status"] = "ready"
                ready.append(t["id"])

        save_manifest(mpath, m)

    print(f"→ ready: {', '.join(ready) if ready else '(none)'}")
    print(f"→ phase 未变（当前 {m['batch'].get('phase')}）")
    stacked = [
        f"{t['id']}→{','.join(t.get('depends_on') or [])}"
        for t in m["tasks"]
        if t.get("depends_on")
    ]
    if stacked:
        print(f"→ stacked (合入时闸依赖): {'; '.join(stacked)}")
    print(
        "下一步：python3 .../batch_advance.py --workspace|--repo ... --batch ... --to planned"
    )
    print(
        "然后：python3 .../batch_advance.py --workspace|--repo ... --batch ... --to developing"
    )


if __name__ == "__main__":
    main()
