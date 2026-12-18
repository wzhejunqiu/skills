#!/usr/bin/env python3
"""Merge each repo batch branch into that repo's merge target branch (serial)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from common import (
    ROOT_REPO_ID,
    add_anchor_args,
    batch_config_lines,
    branch_slug,
    die,
    ensure_batch_config,
    ensure_repo,
    ensure_worktree_branch,
    find_manifest_from_args,
    git_out,
    is_ancestor,
    is_v2,
    load_manifest,
    manifest_lock,
    manifest_workspace,
    merge_in_progress,
    parallel_root_ws,
    ref_exists,
    require_batch_phase,
    rev_parse,
    run_git,
    sanitize_repo_id,
    save_manifest,
    snapshot_commit_skills,
    snapshot_deliver_mode,
    snapshot_meta,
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
                "batch_branch": (entry.get("batch_branch") or m["batch"]["id"]).strip(),
                "store": entry,
            }
            for entry in m["repos"]
        ]
    batch = m["batch"]
    return [
        {
            "label": ROOT_REPO_ID,
            "repo": ensure_repo(Path(m["repo"])),
            "base": (batch.get("base") or "").strip(),
            "batch_branch": batch["branch"],
            "store": batch,
        }
    ]


def _workspace_for_manifest(m: dict) -> Path:
    return manifest_workspace(m)


def _settings_from_snapshot(snapshot: dict) -> dict:
    meta = snapshot_meta(snapshot)
    return {
        "path": meta.get("path", ""),
        "source": meta.get("source", "default"),
        "captured_at": meta.get("captured_at", ""),
        "commit_skills": snapshot_commit_skills(snapshot),
        "commit_mode": snapshot_deliver_mode(snapshot),
    }


def _meta_dir(m: dict) -> Path:
    if is_v2(m):
        return Path(m["batch"]["meta_dir"])
    return Path(m["batch"]["worktree"]) / "_batch"


def _temp_worktree(m: dict, target: dict) -> Path:
    workspace = _workspace_for_manifest(m)
    name = f"{sanitize_repo_id(target['label'])}-{branch_slug(target['base'])}"
    return parallel_root_ws(workspace) / "deliver" / name


def _ensure_deliver_worktree(m: dict, target: dict) -> Tuple[Path, bool]:
    repo = target["repo"]
    base = target["base"]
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
    ensure_worktree_branch(wt, base, f"交付 worktree [{target['label']}]")
    return wt, is_temp


def _unmerged(wt: Path) -> bool:
    return bool(
        git_out(["diff", "--name-only", "--diff-filter=U"], cwd=wt).strip()
    )


def _staged_changes(wt: Path) -> bool:
    r = run_git(["diff", "--cached", "--quiet"], cwd=wt, check=False)
    return r.returncode != 0


def _message_archive(m: dict, label: str) -> Path:
    return _meta_dir(m) / "deliver" / f"{sanitize_repo_id(label)}-commit-message.txt"


def _archive_message(m: dict, label: str, content: str) -> Path:
    dest = _message_archive(m, label)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content.rstrip("\n") + "\n", encoding="utf-8")
    return dest


def _load_message(
    m: dict,
    target: dict,
    batch_id: str,
    args: Any,
    required: bool = True,
) -> Tuple[str, Path]:
    """Resolve the single-commit message; archive it for --continue idempotency."""
    label = target["label"]
    if (args.message or "").strip() and (args.message_file or "").strip():
        die("--message 与 --message-file 不能同时使用")

    raw = (args.message_file or "").strip()
    if raw:
        src = Path(raw).expanduser()
        if not src.is_file():
            die(f"message 文件不存在: {src}")
        content = src.read_text(encoding="utf-8").strip()
        if not content:
            die(f"message 文件为空: {src}")
        return content, _archive_message(m, label, content)

    inline = (args.message or "").strip()
    if inline:
        return inline, _archive_message(m, label, inline)

    archived = target["store"].get("deliver_message_path")
    if archived:
        path = Path(archived)
        if path.is_file():
            content = path.read_text(encoding="utf-8").strip()
            if content:
                return content, path

    if required:
        die(
            f"repo_id={label} 缺少交付 commit message",
            next_cmds=[
                "先运行 --plan 查看待交付 diff",
                "按快照的 global.commit.skill（如有）生成 commit message 文件",
                f'python3 .../batch_deliver.py ... --batch "{batch_id}" --message-file <path>',
            ],
        )
    default = f"Merge batch {batch_id} into {target['base']}"
    return default, _archive_message(m, label, default)


def _deliver_default(
    m: dict,
    mpath: Path,
    target: dict,
    batch_id: str,
    cont: bool,
    settings: Dict[str, Any],
    args: Any,
) -> str:
    repo = target["repo"]
    base = target["base"]
    batch_branch = target["batch_branch"]
    label = target["label"]

    wt, is_temp = _ensure_deliver_worktree(m, target)
    if merge_in_progress(wt):
        if not cont:
            die(
                f"repo_id={label} 仍有未完成的 merge: {wt}",
                next_cmds=[
                    f'python3 .../batch_deliver.py ... --batch "{batch_id}" --continue',
                    f'或 git -C "{wt}" merge --abort 后重跑',
                ],
            )
        if not status_clean(wt):
            die(f"冲突尚未解决或工作区不干净: {wt}")
        if not is_ancestor(wt, batch_branch, "HEAD"):
            die(
                f"{batch_branch} 尚未真正合入 {base}；请解决冲突并 commit 后再 --continue"
            )
    else:
        if not status_clean(wt):
            die(f"交付 worktree 不干净: {wt}", next_cmds=["先提交或丢弃改动"])
        if is_ancestor(wt, batch_branch, "HEAD"):
            print(f"→ repo_id={label}: {batch_branch} 已在 {base}，跳过")
        else:
            pre_head = rev_parse(wt, "HEAD")
            target["store"]["deliver_mode"] = "default"
            target["store"]["deliver_pre_head"] = pre_head
            save_manifest(mpath, m)

            # 优先快进：合入分支未前进时直接 ff，不产生交付 merge commit。
            r = run_git(["merge", "--ff-only", batch_branch], cwd=wt, check=False)
            if r.returncode != 0:
                print(
                    f"→ repo_id={label}: {base} 无法快进，退化为单次 merge commit",
                    file=sys.stderr,
                )
                required = bool(settings["commit_skills"])
                _msg, message_path = _load_message(
                    m, target, batch_id, args, required=required
                )
                target["store"]["deliver_message_path"] = str(message_path)
                r = run_git(
                    [
                        "merge",
                        "--no-ff",
                        "-F",
                        str(message_path),
                        batch_branch,
                    ],
                    cwd=wt,
                    check=False,
                )
            if r.returncode != 0:
                print(r.stdout or "")
                print(r.stderr or "", file=sys.stderr)
                if merge_in_progress(wt):
                    die(
                        f"合入冲突: {batch_branch} → {base}（repo_id={label}）",
                        next_cmds=[
                            f'在 "{wt}" 解决冲突并 git commit',
                            f'python3 .../batch_deliver.py ... --batch "{batch_id}" --continue',
                            f'或 git -C "{wt}" merge --abort',
                        ],
                    )
                die(
                    f"合入失败（非冲突原因）: {batch_branch} → {base}（repo_id={label}）"
                )

    head = rev_parse(wt, "HEAD")
    if not is_ancestor(wt, batch_branch, head):
        die(f"{batch_branch} 不是 {base} HEAD 的祖先，交付未完成")
    if is_temp:
        run_git(["worktree", "remove", str(wt)], cwd=repo)
    target["store"]["delivered_head"] = head
    print(f"→ repo_id={label}: {batch_branch} → {base} @ {head}")
    return head


def _deliver_single(
    m: dict,
    mpath: Path,
    target: dict,
    batch_id: str,
    cont: bool,
    settings: Dict[str, Any],
    args: Any,
) -> str:
    repo = target["repo"]
    base = target["base"]
    batch_branch = target["batch_branch"]
    label = target["label"]

    wt, is_temp = _ensure_deliver_worktree(m, target)

    prev = (target["store"].get("delivered_head") or "").strip()
    if prev and ref_exists(repo, prev) and is_ancestor(wt, prev, "HEAD"):
        print(f"→ repo_id={label}: 已交付到 {base}（delivered_head={prev}），跳过")
        if is_temp:
            run_git(["worktree", "remove", str(wt)], cwd=repo)
        return rev_parse(wt, "HEAD")
    if is_ancestor(wt, batch_branch, "HEAD"):
        head = rev_parse(wt, "HEAD")
        print(f"→ repo_id={label}: {batch_branch} 已在 {base}，跳过")
        target["store"]["delivered_head"] = head
        if is_temp:
            run_git(["worktree", "remove", str(wt)], cwd=repo)
        return head

    message_path: Optional[Path] = None
    if not cont:
        _msg, message_path = _load_message(m, target, batch_id, args)
        target["store"]["deliver_message_path"] = str(message_path)

    if cont:
        if merge_in_progress(wt):
            die(
                f"repo_id={label} 存在未完成的 merge，但快照 deliver.commit.mode=single",
                next_cmds=[
                    "先 git merge --abort；本 batch 快照为 single，不能切换为 default",
                ],
            )
        if _unmerged(wt):
            die(
                f"仍有未解决的冲突: {wt}",
                next_cmds=["解决冲突后 git add -A，不要 commit，再 --continue"],
            )
        if not _staged_changes(wt):
            if not status_clean(wt):
                die(f"交付 worktree 有未暂存改动: {wt}", next_cmds=["git add -A 后重试"])
            die(
                f"repo_id={label} 没有待提交的 squash 交付变更; 如未开始交付，请去掉 --continue 重跑",
                next_cmds=[f'python3 .../batch_deliver.py ... --batch "{batch_id}"'],
            )
    else:
        if not status_clean(wt):
            die(f"交付 worktree 不干净: {wt}", next_cmds=["先提交或丢弃改动"])

        pre_head = rev_parse(wt, "HEAD")
        target["store"]["deliver_mode"] = "single"
        target["store"]["deliver_pre_head"] = pre_head
        save_manifest(mpath, m)

        print(f"→ repo_id={label}: squash {batch_branch} → {base}")
        r = run_git(["merge", "--squash", batch_branch], cwd=wt, check=False)
        if r.returncode != 0:
            if _unmerged(wt):
                die(
                    f"合入冲突: {batch_branch} → {base}（repo_id={label}, deliver.commit.mode=single）",
                    next_cmds=[
                        f'在 "{wt}" 解决冲突并 git add -A（不要 commit）',
                        f'python3 .../batch_deliver.py ... --batch "{batch_id}" --continue',
                        f'放弃本次交付: git -C "{wt}" reset --hard HEAD',
                    ],
                )
            print(r.stdout or "")
            print(r.stderr or "", file=sys.stderr)
            die(
                f"squash 合入失败（非冲突原因）: {batch_branch} → {base}（repo_id={label}）"
            )
        if not _staged_changes(wt):
            head = rev_parse(wt, "HEAD")
            print(f"→ repo_id={label}: 内容已在 {base} 中，跳过提交")
            target["store"]["delivered_head"] = head
            if is_temp:
                run_git(["worktree", "remove", str(wt)], cwd=repo)
            return head

    if message_path is None:
        _msg, message_path = _load_message(m, target, batch_id, args)
        target["store"]["deliver_message_path"] = str(message_path)
    run_git(["commit", "-F", str(message_path)], cwd=wt)

    head = rev_parse(wt, "HEAD")
    target["store"]["delivered_head"] = head
    target["store"]["deliver_mode"] = "single"
    print(f"→ repo_id={label}: {batch_branch} → {base} @ {head}（squash 为单 commit）")
    if is_temp:
        run_git(["worktree", "remove", str(wt)], cwd=repo)
    return head


def _deliver_one(
    m: dict,
    mpath: Path,
    target: dict,
    batch_id: str,
    cont: bool,
    settings: Dict[str, Any],
    args: Any,
) -> str:
    repo = target["repo"]
    base = _logical_base(target["base"])
    target["base"] = base
    batch_branch = target["batch_branch"]
    label = target["label"]
    if not base:
        die(f"repo_id={label} 缺少合入分支 base")
    if base == batch_branch:
        die(f"repo_id={label} 的合入分支与 batch 分支相同: {base}")
    if not ref_exists(repo, base):
        die(f"合入分支不存在: {base}（repo_id={label}）")
    if not ref_exists(repo, batch_branch):
        die(f"batch 分支不存在: {batch_branch}（repo_id={label}）")

    if settings["commit_mode"] == "single":
        return _deliver_single(m, mpath, target, batch_id, cont, settings, args)
    return _deliver_default(m, mpath, target, batch_id, cont, settings, args)


def _plan(m: dict, batch_id: str, snapshot: dict) -> None:
    mode = snapshot_deliver_mode(snapshot)
    print(f"→ batch {batch_id} 交付计划（不会执行合入）")
    for target in _targets(m):
        repo = target["repo"]
        base = _logical_base(target["base"])
        target["base"] = base
        batch_branch = target["batch_branch"]
        label = target["label"]
        if not base or not ref_exists(repo, base):
            die(f"合入分支不存在: {base!r}（repo_id={label}）")
        if not ref_exists(repo, batch_branch):
            die(f"batch 分支不存在: {batch_branch}（repo_id={label}）")
        print(f"\n→ repo_id={label}: {batch_branch} → {base}")
        prev = (target["store"].get("delivered_head") or "").strip()
        if prev and ref_exists(repo, prev) and is_ancestor(repo, prev, base):
            print(f"  已交付（delivered_head={prev}），无需重复交付")
            continue
        if is_ancestor(repo, batch_branch, base):
            print("  已包含 batch 分支内容，无需交付")
            continue
        log = git_out(["log", "--oneline", f"{base}..{batch_branch}"], cwd=repo)
        stat = git_out(["diff", "--stat", f"{base}...{batch_branch}"], cwd=repo)
        print("  待交付提交:")
        for line in (log or "(无)").splitlines():
            print(f"    {line}")
        print("  diff stat:")
        for line in (stat or "(无)").splitlines():
            print(f"    {line}")
        print(f'  审查/生成 message: git -C "{repo}" diff {base}...{batch_branch}')
        if mode == "single":
            print(
                f'  交付: python3 .../batch_deliver.py ... --batch "{batch_id}" '
                f"--message-file <path>"
            )
    print("\n" + "\n".join(batch_config_lines(snapshot)))


def main() -> None:
    p = argparse.ArgumentParser(description="将 batch 分支合入各仓合入分支（支持 config.yaml）")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument(
        "--continue",
        dest="cont",
        action="store_true",
        help="冲突已解决并提交后，继续完成交付",
    )
    p.add_argument(
        "--config",
        default="",
        help="仅用于旧 manifest 补配置快照；已有快照时忽略",
    )
    p.add_argument(
        "--message",
        default="",
        help="交付提交信息（与 --message-file 互斥；single 必填）",
    )
    p.add_argument(
        "--message-file",
        default="",
        help="交付提交信息文件；按快照 global.commit.skill 生成后传入",
    )
    p.add_argument(
        "--plan",
        action="store_true",
        help="只输出交付计划与查看 diff 的命令，不执行合入",
    )
    args = p.parse_args()

    if args.plan and (args.cont or args.message or args.message_file):
        die("--plan 不能与 --continue/--message/--message-file 同时使用")

    mpath, _kind, anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("integrating", "done"))
        batch_id = m["batch"]["id"]
        workspace = _workspace_for_manifest(m)
        had_snapshot = bool(m["batch"].get("config"))
        if args.config and had_snapshot:
            print(
                "→ manifest 已有配置快照，--config 不生效",
                file=sys.stderr,
            )
        snapshot = ensure_batch_config(
            m,
            mpath,
            workspace,
            explicit=args.config,
            persist=not args.plan,
        )
        settings = _settings_from_snapshot(snapshot)

        if (
            not args.plan
            and args.message_file
            and not Path(args.message_file).expanduser().is_file()
        ):
            die(f"message 文件不存在: {args.message_file}")

        if args.plan:
            if not had_snapshot:
                print(
                    "→ 旧 manifest 无配置快照；本次仅预览，正式交付时按此固化",
                    file=sys.stderr,
                )
            _plan(m, batch_id, snapshot)
            return

        print("→ 交付配置（manifest 快照）：")
        for line in batch_config_lines(snapshot):
            print(f"  {line}")

        left = [
            t["id"] for t in m.get("tasks", []) if t.get("status") not in ("merged", "cancelled")
        ]
        if left:
            die(
                f"仍有未 merged/cancelled 的任务: {', '.join(left)}",
                next_cmds=["先完成 batch_integrate，再交付"],
            )
        for target in _targets(m):
            _deliver_one(m, mpath, target, batch_id, args.cont, settings, args)
            save_manifest(mpath, m)

    print(f"→ batch {batch_id} 已交付到各仓合入分支")
    print("下一步：python3 .../batch_advance.py --to done → batch_cleanup.py")


if __name__ == "__main__":
    main()
