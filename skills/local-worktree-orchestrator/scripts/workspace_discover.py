#!/usr/bin/env python3
"""Discover independent git repos under a workspace root (no recursion)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from common import (
    deliver_requirement_lines,
    discover_repos,
    ensure_workspace,
    load_deliver_settings,
    parallel_root_ws,
)


def main() -> None:
    p = argparse.ArgumentParser(description="发现工作区下的独立 git 仓库")
    p.add_argument(
        "--workspace",
        required=True,
        help="工作区根绝对路径（会话给定的当前工作目录）",
    )
    p.add_argument(
        "--config",
        default="",
        help="显式 config.yaml 路径；默认读取 <平行根>/config.yaml",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="仅输出 JSON 数组 [{id,path}, ...]",
    )
    args = p.parse_args()

    ws = ensure_workspace(Path(args.workspace))
    repos = discover_repos(ws)

    if args.json:
        print(json.dumps(repos, ensure_ascii=False, indent=2))
        return

    print(f"workspace: {ws}")
    print(f"parallel_root: {parallel_root_ws(ws)}")
    settings = load_deliver_settings(ws, args.config)
    print(f"config: {settings['path'] or '(none)'}")
    print(f"source: {settings['source']}")
    print("config requirements:")
    for line in deliver_requirement_lines(settings):
        print(f"  {line}")

    if not repos:
        print("repos: (none)")
        print("提示：根与一级子目录均未发现 git toplevel")
        return
    print(f"repos ({len(repos)}):")
    for r in repos:
        print(f"  - id={r['id']}  path={r['path']}")


if __name__ == "__main__":
    main()
