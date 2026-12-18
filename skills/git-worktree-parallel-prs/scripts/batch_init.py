#!/usr/bin/env python3
"""Create batch metadata dir + umbrella/v2 or single-repo manifest (phase=init)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from common import (
    ROOT_REPO_ID,
    batch_config_lines,
    batch_meta_dir,
    batch_meta_dir_ws,
    batch_meta_dir_ws_legacy,
    capture_config_snapshot,
    current_branch,
    die,
    discover_repos,
    ensure_repo,
    ensure_workspace,
    load_config_settings,
    normalize_base_name,
    parallel_root_ws,
    parse_repo_base_json,
    parse_repos_json,
    resolve_base_ref,
    save_manifest,
    select_repos_from_discover,
    validate_id,
)


def _current_base(repo: Path) -> str:
    branch = normalize_base_name(current_branch(repo))
    if not branch or branch == "HEAD":
        die(
            f"仓库处于 detached HEAD，无法确定合入分支: {repo}",
            next_cmds=[
                "先 git switch <合入分支>",
                "或显式传 --base / --repo-base 指定合入分支",
            ],
        )
    return branch


def main() -> None:
    p = argparse.ArgumentParser(description="初始化 PR batch 元数据与 manifest")
    p.add_argument("--workspace", default="", help="工作区根（v2；与 --repo 二选一）")
    p.add_argument("--repo", default="", help="单仓路径（快捷方式；与 --workspace 二选一）")
    p.add_argument("--batch", required=True, help="batch id，如 batch/auth")
    p.add_argument(
        "--base",
        default="",
        help="统一合入分支；省略时逐仓取当前分支（不自动猜 develop/master）",
    )
    p.add_argument(
        "--repo-base",
        default="",
        help='每仓合入分支：JSON 对象 {"api":"feature/x"} 或 [["api","feature/x"],...]',
    )
    p.add_argument(
        "--repos",
        default="",
        help='JSON 数组：要纳入的 repo id 或 path（须为 discover 子集）；'
        "省略且 --workspace 时若仅发现一仓则自动选用；多仓时必填",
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

    batch_id = validate_id(args.batch, "--batch", allow_slash=True)

    base_user = normalize_base_name((args.base or "").strip())
    repo_bases = parse_repo_base_json(args.repo_base)

    if repo_arg and not ws_arg:
        # Single-repo shortcut → still write v2 umbrella with workspace=repo
        repo = ensure_repo(Path(repo_arg))
        workspace = repo
        selected = [{"id": ROOT_REPO_ID, "path": str(repo)}]
        if args.repos.strip():
            discovered = discover_repos(workspace)
            if not discovered:
                discovered = selected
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
                next_cmds=[
                    "python3 .../workspace_discover.py --workspace <ws>",
                    f"--repos '{json.dumps([r['id'] for r in discovered])}'",
                ],
            )

    # Resolve merge target per repo: explicit value > current branch.
    selected_ids = {entry["id"] for entry in selected}
    unknown_repo_bases = sorted(set(repo_bases) - selected_ids)
    if unknown_repo_bases:
        die(
            f"--repo-base 包含未纳入的 repo id: {', '.join(unknown_repo_bases)}",
            next_cmds=[
                f"可选 id: {', '.join(sorted(selected_ids))}",
                "或先用 --repos 纳入对应仓库",
            ],
        )
    resolved_by_repo = {}
    repos_out = []
    missing_bases = []
    for entry in selected:
        repo_path = ensure_repo(Path(entry["path"]))
        base = normalize_base_name(repo_bases.get(entry["id"]) or base_user)
        if not base:
            base = _current_base(repo_path)
        resolved = resolve_base_ref(repo_path, base, fetch=True, soft=True)
        if resolved is None:
            missing_bases.append(f"{entry['id']} ({repo_path})")
            continue
        resolved_by_repo[entry["id"]] = resolved
        repos_out.append({"id": entry["id"], "path": str(repo_path), "base": base})
    if missing_bases:
        die(
            f"以下仓找不到合入分支 {base_user or '(当前分支)'}: {', '.join(missing_bases)}",
            next_cmds=[
                "用 --base 指定所有纳入仓都存在的合入分支",
                "或用 --repo-base 逐仓指定合入分支",
                "或从 --repos 排除这些仓，分批立项",
                "python3 .../workspace_discover.py --workspace <ws>",
            ],
        )

    unique_bases = {row["base"] for row in repos_out}
    stored_base = next(iter(unique_bases)) if len(unique_bases) == 1 else ""

    meta = batch_meta_dir_ws(workspace, batch_id)
    mpath = meta / "manifest.json"
    existing_manifests = [mpath]
    if mpath.is_file():
        try:
            existing = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        existing_batch = existing.get("batch") or {}
        if not isinstance(existing_batch, dict):
            existing_batch = {}
        existing_id = str(existing_batch.get("id") or "")
        if existing_id and existing_id != batch_id:
            die(
                f"batch id 映射冲突: {batch_id} 与已有 {existing_id} 指向同一目录 {meta}；"
                "请改用其它 batch id（'/' 会被替换为 '-'）"
            )
    existing_manifests.append(batch_meta_dir_ws_legacy(workspace, batch_id) / "manifest.json")
    if repo_arg and not ws_arg:
        existing_manifests.append(batch_meta_dir(repo, batch_id) / "manifest.json")
    for existing in existing_manifests:
        if existing.is_file():
            die(
                f"batch 已存在: {existing}",
                next_cmds=[
                    f'python3 .../batch_status.py --workspace "{workspace}" --batch "{batch_id}"'
                ],
            )
    settings = load_config_settings(workspace, args.config)
    config_snapshot = capture_config_snapshot(settings)

    parallel_root_ws(workspace).mkdir(parents=True, exist_ok=True)
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "history").mkdir(parents=True, exist_ok=True)

    manifest = {
        "version": 2,
        "workspace": str(workspace),
        "repos": repos_out,
        "batch": {
            "id": batch_id,
            "base": stored_base,
            "phase": "init",
            "meta_dir": str(meta.resolve()),
            "config": config_snapshot,
        },
        "tasks": [],
    }
    save_manifest(mpath, manifest)

    print(f"→ workspace: {workspace}")
    print(f"→ repos: {', '.join(r['id'] for r in repos_out)}")
    print(f"→ batch meta: {meta}")
    print(f"→ manifest: {mpath}")
    resolved_desc = ", ".join(f"{rid}={ref}" for rid, ref in resolved_by_repo.items())
    print(f"→ base (合入分支): {resolved_desc}")
    print("→ 提交与合入配置（已固化到 manifest 快照）：")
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
