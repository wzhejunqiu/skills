#!/usr/bin/env python3
"""Discover independent git repos under a workspace root (no recursion)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from common import discover_repos, ensure_workspace


def main() -> None:
    p = argparse.ArgumentParser(description="发现工作区下的独立 git 仓库")
    p.add_argument(
        "--workspace",
        required=True,
        help="工作区根绝对路径（会话给定的当前工作目录）",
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
    if not repos:
        print("repos: (none)")
        print("提示：根与一级子目录均未发现 git toplevel")
        return
    print(f"repos ({len(repos)}):")
    for r in repos:
        print(f"  - id={r['id']}  path={r['path']}")


if __name__ == "__main__":
    main()
