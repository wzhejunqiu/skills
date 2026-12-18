#!/usr/bin/env python3
"""Merge each repo epic branch into that repo's merge target branch (serial)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

from common import (
    ROOT_REPO_ID,
    add_anchor_args,
    branch_slug,
    die,
    ensure_repo,
    ensure_workspace,
    ensure_worktree_branch,
    find_manifest_from_args,
    git_out,
    is_ancestor,
    is_v2,
    load_manifest,
    manifest_lock,
    merge_in_progress,
    parallel_root_ws,
    ref_exists,
    require_epic_phase,
    rev_parse,
    run_git,
    sanitize_repo_id,
    save_manifest,
    status_clean,
)


def _logical_base(base: str) -> str:
    b = (base or "").strip()
    while b.startswith("origin/"):
        b = b[len("origin/") :]
    return b


def _branch_worktree(repo: Path, branch: str) -> Optional[Path]:
    out = git_out(["worktree", "list", "--porcelain"], cwd=repo)
    current: Optional[Path] = None
    for line in out.splitlines():
        if line.startswith("worktree "):
            current = Path(line[len("worktree ") :])
        elif line.startswith("branch ") and current is not None:
            if line[len("branch ") :] == f"refs/heads/{branch}":
                return current
    return None


def _targets(m: dict) -> list[dict]:
    if is_v2(m):
        return [
            {
                "label": entry["id"],
                "repo": ensure_repo(Path(entry["path"])),
                "base": (entry.get("base") or "").strip(),
                "epic_branch": (entry.get("epic_branch") or m["epic"]["id"]).strip(),
                "store": entry,
            }
            for entry in m["repos"]
        ]
    epic = m["epic"]
    return [
        {
            "label": ROOT_REPO_ID,
            "repo": ensure_repo(Path(m["repo"])),
            "base": (epic.get("base") or "").strip(),
            "epic_branch": epic["branch"],
            "store": epic,
        }
    ]


def _temp_worktree(m: dict, target: dict) -> Path:
    if is_v2(m):
        workspace = ensure_workspace(Path(m["workspace"]))
    else:
        workspace = ensure_repo(Path(m["repo"]))
    name = f"{sanitize_repo_id(target['label'])}-{branch_slug(target['base'])}"
    return parallel_root_ws(workspace) / "deliver" / name


def _deliver_one(m: dict, target: dict, epic_id: str, cont: bool) -> str:
    repo = target["repo"]
    base = _logical_base(target["base"])
    target["base"] = base
    epic_branch = target["epic_branch"]
    label = target["label"]
    if not base:
        die(f"repo_id={label} 缺少合入分支 base")
    if base == epic_branch:
        die(f"repo_id={label} 的合入分支与 epic 分支相同: {base}")
    if not ref_exists(repo, base):
        die(f"合入分支不存在: {base}（repo_id={label}）")
    if not ref_exists(repo, epic_branch):
        die(f"epic 分支不存在: {epic_branch}（repo_id={label}）")

    temp_path = _temp_worktree(m, target)
    wt = _branch_worktree(repo, base)
    if wt is None:
        if temp_path.exists():
            die(
                f"临时交付 worktree 已存在但未注册: {temp_path}",
                next_cmds=[f'git -C "{repo}" worktree prune', f'rm -rf "{temp_path}"'],
            )
        wt = temp_path
        run_git(["worktree", "add", str(wt), base], cwd=repo)
    is_temp = wt.resolve() == temp_path.resolve()
    ensure_worktree_branch(wt, base, f"交付 worktree [{label}]")

    if merge_in_progress(wt):
        if not cont:
            die(
                f"repo_id={label} 仍有未完成的 merge: {wt}",
                next_cmds=[
                    f'python3 .../epic_deliver.py ... --epic "{epic_id}" --continue',
                    f'或 git -C "{wt}" merge --abort 后重跑',
                ],
            )
        if not status_clean(wt):
            die(f"冲突尚未解决或工作区不干净: {wt}")
        if not is_ancestor(wt, epic_branch, "HEAD"):
            die(
                f"{epic_branch} 尚未真正合入 {base}；请解决冲突并 commit 后再 --continue"
            )
    else:
        if not status_clean(wt):
            die(f"交付 worktree 不干净: {wt}", next_cmds=["先提交或丢弃改动"])
        if is_ancestor(wt, epic_branch, "HEAD"):
            print(f"→ repo_id={label}: {epic_branch} 已在 {base}，跳过")
        else:
            r = run_git(
                [
                    "merge",
                    "--no-ff",
                    "-m",
                    f"Merge epic {epic_id} into {base}",
                    epic_branch,
                ],
                cwd=wt,
                check=False,
            )
            if r.returncode != 0:
                print(r.stdout or "")
                print(r.stderr or "", file=sys.stderr)
                if merge_in_progress(wt):
                    die(
                        f"合入冲突: {epic_branch} → {base}（repo_id={label}）",
                        next_cmds=[
                            f'在 "{wt}" 解决冲突并 git commit',
                            f'python3 .../epic_deliver.py ... --epic "{epic_id}" --continue',
                            f'或 git -C "{wt}" merge --abort',
                        ],
                    )
                die(
                    f"合入失败（非冲突原因）: {epic_branch} → {base}（repo_id={label}）"
                )

    head = rev_parse(wt, "HEAD")
    if not is_ancestor(wt, epic_branch, head):
        die(f"{epic_branch} 不是 {base} HEAD 的祖先，交付未完成")
    if is_temp:
        run_git(["worktree", "remove", str(wt)], cwd=repo)
    target["store"]["delivered_head"] = head
    print(f"→ repo_id={label}: {epic_branch} → {base} @ {head}")
    return head


def main() -> None:
    p = argparse.ArgumentParser(description="将 epic 分支合入各仓合入分支")
    add_anchor_args(p)
    p.add_argument("--epic", required=True)
    p.add_argument(
        "--continue",
        dest="cont",
        action="store_true",
        help="冲突已解决并提交后，继续完成交付",
    )
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.epic)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_epic_phase(m, ("integrating", "done"))
        epic_id = m["epic"]["id"]
        left = [
            t["id"] for t in m.get("tasks", []) if t.get("status") not in ("merged", "cancelled")
        ]
        if left:
            die(
                f"仍有未 merged/cancelled 的任务: {', '.join(left)}",
                next_cmds=["先完成 epic_integrate，再交付"],
            )
        for target in _targets(m):
            _deliver_one(m, target, epic_id, args.cont)
            save_manifest(mpath, m)

    print(f"→ epic {epic_id} 已交付到各仓合入分支")
    print("下一步：python3 .../epic_advance.py --to done → epic_cleanup.py")


if __name__ == "__main__":
    main()
