#!/usr/bin/env python3
"""Create epic umbrella (v2) or single-repo epic (v1-compat path via v2 single)."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from common import (
    ROOT_REPO_ID,
    assert_worktree_path_allowed,
    current_branch,
    die,
    discover_repos,
    ensure_exclude_epic,
    ensure_repo,
    ensure_workspace,
    epic_meta_dir_ws,
    epic_meta_dir_ws_legacy,
    parallel_root_ws,
    parse_repo_base_json,
    parse_repos_json,
    ref_exists,
    run_git,
    save_manifest,
    select_repos_from_discover,
    validate_branch_name,
    validate_epic_id,
    worktree_path_ws,
)


def _logical_base(base: str) -> str:
    b = (base or "").strip()
    while b.startswith("origin/"):
        b = b[len("origin/") :]
    return b


def _ensure_base(repo: Path, base: str) -> str:
    base = base.strip()
    if not base:
        die("--base / --repo-base 的 ref 不能为空")
    if base.startswith("origin/"):
        r = run_git(["fetch", "origin"], cwd=repo, check=False)
        if r.returncode != 0:
            die(
                f"fetch origin 失败，无法使用 {base}",
                next_cmds=["改用本地已存在的 ref"],
            )
    if not ref_exists(repo, base):
        die(
            f"合入分支不存在: {base}（repo={repo}）",
            next_cmds=["检查 ref，或显式传 --base / --repo-base"],
        )
    return base


def main() -> None:
    p = argparse.ArgumentParser(description="初始化 epic（workspace umbrella 或单仓）")
    p.add_argument("--workspace", default="", help="工作区根（v2；与 --repo 二选一）")
    p.add_argument("--repo", default="", help="单仓路径（快捷方式）")
    p.add_argument("--epic", required=True, help="epic id / 分支名，如 epic/foo")
    p.add_argument(
        "--base",
        default="",
        help="单仓合入分支（作为 epic 起点）；省略时取该仓当前分支",
    )
    p.add_argument(
        "--repos",
        default="",
        help="JSON 数组：纳入的 repo id/path；多仓必填，单仓可省略",
    )
    p.add_argument(
        "--repo-base",
        default="",
        help='每仓合入分支：JSON 对象 {"api":"feature/x"} 或 [["api","feature/x"],...]',
    )
    args = p.parse_args()

    ws_arg = (args.workspace or "").strip()
    repo_arg = (args.repo or "").strip()
    if ws_arg and repo_arg:
        die("不要同时传 --workspace 与 --repo")
    if not ws_arg and not repo_arg:
        die("需要 --workspace 或 --repo")

    epic = validate_epic_id(args.epic)
    validate_branch_name(epic)

    bases_map = parse_repo_base_json(args.repo_base)
    default_base = (args.base or "").strip()

    if repo_arg and not ws_arg:
        repo = ensure_repo(Path(repo_arg))
        workspace = repo
        selected = [{"id": ROOT_REPO_ID, "path": str(repo)}]
        if args.repos.strip():
            discovered = discover_repos(workspace) or selected
            selected = select_repos_from_discover(discovered, parse_repos_json(args.repos))
    else:
        workspace = ensure_workspace(Path(ws_arg))
        discovered = discover_repos(workspace)
        if not discovered:
            die(
                f"工作区未发现任何 git 仓库: {workspace}",
                next_cmds=["python3 .../workspace_discover.py --workspace <ws>"],
            )
        if args.repos.strip():
            selected = select_repos_from_discover(discovered, parse_repos_json(args.repos))
        elif len(discovered) == 1:
            selected = [dict(discovered[0])]
        else:
            die(
                "工作区有多个 git 仓库，请用 --repos 指定要修改的子集",
                next_cmds=["python3 .../workspace_discover.py --workspace <ws>"],
            )

    # Resolve per-repo merge target: explicit value > current branch.
    repo_rows = []
    for entry in selected:
        rid = entry["id"]
        repo_path = ensure_repo(Path(entry["path"]))
        base = (bases_map.get(rid) or default_base).strip()
        if not base:
            base = current_branch(repo_path)
            if not base or base == "HEAD":
                die(
                    f"repo_id={rid} 处于 detached HEAD，无法确定合入分支",
                    next_cmds=[
                        "先 git switch <合入分支>",
                        "或显式传 --base / --repo-base 指定合入分支",
                    ],
                )
        start_ref = _ensure_base(repo_path, base)
        repo_rows.append(
            {
                "id": rid,
                "path": str(repo_path),
                "base": _logical_base(base),
                "start_ref": start_ref,
            }
        )

    meta = epic_meta_dir_ws(workspace, epic)
    mpath = meta / "manifest.json"
    for existing in (mpath, epic_meta_dir_ws_legacy(workspace, epic) / "manifest.json"):
        if existing.is_file():
            die(
                f"epic 已存在: {existing}",
                next_cmds=[
                    f'python3 .../epic_status.py --workspace "{workspace}" --epic "{epic}"'
                ],
            )

    root = parallel_root_ws(workspace)
    root.mkdir(parents=True, exist_ok=True)
    meta_created = not meta.exists()
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "history").mkdir(parents=True, exist_ok=True)

    created: list[tuple[Path, Path, str]] = []
    repos_out = []
    try:
        for row in repo_rows:
            repo_path = Path(row["path"])
            wt = worktree_path_ws(workspace, row["id"], epic)
            assert_worktree_path_allowed(repo_path, wt, root)
            if wt.exists():
                die(f"目标目录已存在: {wt}")
            if ref_exists(repo_path, epic):
                die(
                    f"分支已存在: {epic}（repo={repo_path}）",
                    next_cmds=[f'git -C "{repo_path}" worktree add "{wt}" {epic}'],
                )
            run_git(
                ["worktree", "add", "-b", epic, str(wt), row["start_ref"]],
                cwd=repo_path,
            )
            created.append((repo_path, wt, epic))
            ensure_exclude_epic(wt)
            repos_out.append(
                {
                    "id": row["id"],
                    "path": str(repo_path),
                    "base": row["base"],
                    "epic_branch": epic,
                    "epic_worktree": str(wt.resolve()),
                }
            )
            print(f"→ epic worktree [{row['id']}]: {wt} (from {row['start_ref']})")

        manifest = {
            "version": 2,
            "workspace": str(workspace),
            "repos": repos_out,
            "epic": {
                "id": epic,
                "phase": "init",
                "meta_dir": str(meta.resolve()),
            },
            "tasks": [],
        }
        save_manifest(mpath, manifest)
    except BaseException:
        for repo_path, wt, branch in reversed(created):
            try:
                run_git(
                    ["worktree", "remove", "--force", str(wt)],
                    cwd=repo_path,
                    check=False,
                )
                run_git(["branch", "-D", branch], cwd=repo_path, check=False)
            except Exception:
                pass
        if meta_created:
            shutil.rmtree(meta, ignore_errors=True)
        raise

    print(f"→ workspace: {workspace}")
    print(f"→ repos: {', '.join(r['id'] for r in repos_out)}")
    print(f"→ manifest: {mpath}")
    print("→ phase: init")
    print(
        "下一步：python3 .../task_add.py --workspace <ws> --epic <id> "
        "--id T1 --repo-id <id> ..."
    )


if __name__ == "__main__":
    main()
