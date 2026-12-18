#!/usr/bin/env python3
"""Validate dependencies and compute ready tasks without changing batch.phase."""

from __future__ import annotations

import argparse

from common import (
    add_anchor_args,
    deps_merged,
    die,
    find_manifest_from_args,
    load_manifest,
    manifest_lock,
    require_batch_phase,
    save_manifest,
    validate_task_deps,
)


def main() -> None:
    p = argparse.ArgumentParser(description="校验依赖并计算 ready，不修改 phase")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("init", "planned"))

        if not m.get("tasks"):
            die("尚无任务，先 task_add.py")

        validate_task_deps(m["tasks"])

        ready = []
        for t in m["tasks"]:
            if t["status"] not in ("planned", "ready"):
                continue
            deps = t.get("depends_on") or []
            if not deps or deps_merged(m, t):
                t["status"] = "ready"
                ready.append(t["id"])
            else:
                t["status"] = "planned"

        save_manifest(mpath, m)

    print(f"→ ready: {', '.join(ready) if ready else '(none)'}")
    print(f"→ phase 未变（当前 {m['batch'].get('phase')}）")
    blocked = [t["id"] for t in m["tasks"] if t["status"] == "planned"]
    if blocked:
        print(f"→ waiting deps: {', '.join(blocked)}")
    print(
        "下一步：python3 .../batch_advance.py --workspace|--repo ... --batch ... --to planned"
    )
    print(
        "然后：python3 .../batch_advance.py --workspace|--repo ... --batch ... --to developing"
    )


if __name__ == "__main__":
    main()
