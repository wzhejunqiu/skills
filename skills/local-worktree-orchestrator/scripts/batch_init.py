#!/usr/bin/env python3
"""Create batch umbrella (v2) or single-repo batch (v1-compat path via v2 single)."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from common import (
    ROOT_REPO_ID,
    assert_worktree_path_allowed,
    batch_config_lines,
    batch_meta_dir_ws,
    batch_meta_dir_ws_legacy,
    capture_deliver_settings,
    current_branch,
    die,
    discover_repos,
    ensure_exclude_batch,
    ensure_repo,
    ensure_workspace,
    load_deliver_settings,
    manifest_path_from_batch_worktree,
    parallel_root_ws,
    parse_repo_base_json,
    parse_repos_json,
    ref_exists,
    run_git,
    save_manifest,
    select_repos_from_discover,
    validate_batch_id,
    validate_branch_name,
    worktree_path,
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
    p = argparse.ArgumentParser(description="初始化 batch（workspace umbrella 或单仓）")
    p.add_argument("--workspace", default="", help="工作区根（v2；与 --repo 二选一）")
    p.add_argument("--repo", default="", help="单仓路径（快捷方式）")
    p.add_argument("--batch", required=True, help="batch id / 分支名，如 batch/foo")
    p.add_argument(
        "--base",
        default="",
        help="单仓合入分支（作为 batch 起点）；省略时取该仓当前分支",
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
    p.add_argument(
        "--config",
        default="",
        help="显式 config.yaml 路径；默认读取 <平行根>/config.yaml 并固化快照",
    )
    args = p.parse_args()

    ws_arg = (args.workspace or "").strip()
    repo_arg = (args.repo or "").strip()
    if ws_arg and repo_arg:
        die("不要同时传 --workspace 与 --repo")
    if not ws_arg and not repo_arg:
        die("需要 --workspace 或 --repo")

    batch = validate_batch_id(args.batch)
    validate_branch_name(batch)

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

    meta = batch_meta_dir_ws(workspace, batch)
    mpath = meta / "manifest.json"
    existing_manifests = [
        mpath,
        batch_meta_dir_ws_legacy(workspace, batch) / "manifest.json",
    ]
    if repo_arg and not ws_arg:
        # v1 布局：manifest 在 batch worktree 内的 _batch/ 下
        existing_manifests.append(
            manifest_path_from_batch_worktree(worktree_path(repo, batch))
        )
    for existing in existing_manifests:
        if existing.is_file():
            die(
                f"batch 已存在: {existing}",
                next_cmds=[
                    f'python3 .../batch_status.py --workspace "{workspace}" --batch "{batch}"'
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
            wt = worktree_path_ws(workspace, row["id"], batch)
            assert_worktree_path_allowed(repo_path, wt, root)
            if wt.exists():
                die(f"目标目录已存在: {wt}")
            if ref_exists(repo_path, batch):
                die(
                    f"分支已存在: {batch}（repo={repo_path}），无法据此立项",
                    next_cmds=[
                        f'若是既有 batch，请直接用 batch_status.py --batch "{batch}" 接手其 manifest',
                        f'或为已存在分支建 worktree: git -C "{repo_path}" worktree add "{wt}" {batch}',
                        "本命令不支持 resume；确认分支无用后，由用户决定是否删除再重试",
                    ],
                )
            run_git(
                ["worktree", "add", "-b", batch, str(wt), row["start_ref"]],
                cwd=repo_path,
            )
            created.append((repo_path, wt, batch))
            ensure_exclude_batch(wt)
            repos_out.append(
                {
                    "id": row["id"],
                    "path": str(repo_path),
                    "base": row["base"],
                    "batch_branch": batch,
                    "batch_worktree": str(wt.resolve()),
                }
            )
            print(f"→ batch worktree [{row['id']}]: {wt} (from {row['start_ref']})")

        settings = load_deliver_settings(workspace, args.config)
        config_snapshot = capture_deliver_settings(settings)
        manifest = {
            "version": 2,
            "workspace": str(workspace),
            "repos": repos_out,
            "batch": {
                "id": batch,
                "phase": "init",
                "meta_dir": str(meta.resolve()),
                "config": config_snapshot,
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
    print("→ 提交与交付配置（已固化到 manifest 快照）：")
    for line in batch_config_lines(config_snapshot):
        print(f"  {line}")
    print("  （立项后修改 config.yaml 不影响本 batch；如需变更请新建 batch）")
    print("→ phase: init")
    print(
        "下一步：python3 .../task_add.py --workspace <ws> --batch <id> "
        "--id T1 --repo-id <id> ..."
    )


if __name__ == "__main__":
    main()
