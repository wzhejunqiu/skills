#!/usr/bin/env python3
"""Edit a not-yet-started local batch task definition."""

from __future__ import annotations

import argparse
from typing import List

from common import (
    add_anchor_args,
    deps_merged,
    die,
    find_manifest_from_args,
    get_task,
    load_manifest,
    manifest_lock,
    parse_depends,
    parse_json_string_list,
    require_batch_phase,
    require_task_status,
    save_manifest,
    validate_task_deps,
)


def main() -> None:
    p = argparse.ArgumentParser(description="修改尚未开始的任务定义")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--title", default=None, help="新标题")
    p.add_argument("--scope", default=None, help="JSON 数组，覆盖 scope")
    p.add_argument("--acceptance", default=None, help="JSON 数组，覆盖 acceptance")
    p.add_argument(
        "--depends-on", default=None, help="逗号分隔；传空字符串表示清空依赖"
    )
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("init", "planned", "developing", "integrating"))
        task = get_task(m, args.task)
        require_task_status(task, ("planned", "ready"))
        values = (args.title, args.scope, args.acceptance, args.depends_on)
        if not any(value is not None for value in values):
            die("没有指定要修改的字段（--title/--scope/--acceptance/--depends-on）")

        by_id = {t["id"]: t for t in m.get("tasks", [])}
        changed: List[str] = []
        if args.title is not None:
            title = args.title.strip()
            if not title:
                die("--title 不能为空")
            task["title"] = title
            changed.append("title")
        if args.scope is not None:
            task["scope"] = parse_json_string_list(args.scope, "--scope")
            changed.append("scope")
        if args.acceptance is not None:
            task["acceptance"] = parse_json_string_list(
                args.acceptance, "--acceptance", require_items=True
            )
            changed.append("acceptance")
        if args.depends_on is not None:
            deps = parse_depends(args.depends_on)
            for dep in deps:
                if dep == task["id"]:
                    die("任务不能依赖自己")
                if dep not in by_id:
                    die(f"依赖任务不存在: {dep}")
            task["depends_on"] = deps
            changed.append("depends_on")

        validate_task_deps(m.get("tasks", []))
        if m["batch"].get("phase") != "init":
            task["status"] = "ready" if deps_merged(m, task) else "planned"
        save_manifest(mpath, m)

    print(f"→ updated task {task['id']}: {', '.join(changed)}")
    print(f"→ status={task['status']} deps={','.join(task.get('depends_on') or []) or '-'}")


if __name__ == "__main__":
    main()
