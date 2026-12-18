#!/usr/bin/env python3
"""Shared helpers for local-worktree-orchestrator state-machine scripts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
    import msvcrt

BATCH_PHASES = ("init", "planned", "developing", "integrating", "done")
BATCH_PHASE_ORDER = {p: i for i, p in enumerate(BATCH_PHASES)}

TASK_STATUSES = (
    "planned",
    "ready",
    "developing",
    "done_dev",
    "changes_requested",
    "approved",
    "integrating",
    "merged",
    "blocked",
    "cancelled",
)

ROOT_REPO_ID = "_root"
PARALLEL_HOME = ".local-worktree-orchestrator"

ILLEGAL_DIR_CHARS = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
ILLEGAL_REPO_ID = re.compile(r'[^\w.-]')
SAFE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
BAD_BRANCH_CHARS = re.compile(r'[\x00-\x20~^:?*\[\\]')
REVIEW_PART_NAME_RE = re.compile(r"^R(\d+)-review-part(\d+)\.md$")
REVIEW_ROUND_ALERT = 10
SEVERITIES = ("blocker", "major", "minor", "nit")
CATEGORIES = (
    "correctness",
    "security",
    "api",
    "concurrency",
    "performance",
    "reliability",
    "maintainability",
    "test",
    "observability",
    "compatibility",
    "style",
    "docs",
)


def die(msg: str, next_cmds: Optional[List[str]] = None, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    if next_cmds:
        print("下一步：", file=sys.stderr)
        for c in next_cmds:
            print(f"  {c}", file=sys.stderr)
    sys.exit(code)


def run_git(
    args: List[str],
    cwd: Optional[Path] = None,
    check: bool = True,
    capture: bool = True,
) -> subprocess.CompletedProcess:
    cmd = ["git", *args]
    result = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=capture,
        check=False,
    )
    if check and result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        die(f"git {' '.join(args)} 失败: {err}")
    return result


def git_out(args: List[str], cwd: Optional[Path] = None) -> str:
    return run_git(args, cwd=cwd).stdout.strip()


def ensure_repo(repo: Path) -> Path:
    repo = repo.expanduser().resolve()
    if not repo.exists():
        die(f"路径不存在: {repo}")
    r = run_git(["rev-parse", "--show-toplevel"], cwd=repo, check=False)
    if r.returncode != 0:
        die(f"不是 git 仓库: {repo}")
    top = Path((r.stdout or "").strip()).resolve()
    _ = git_out(["rev-parse", "--git-dir"], cwd=top)
    return top


def ensure_workspace(workspace: Path) -> Path:
    workspace = workspace.expanduser().resolve()
    if not workspace.exists():
        die(f"工作区路径不存在: {workspace}")
    if not workspace.is_dir():
        die(f"工作区不是目录: {workspace}")
    return workspace


def try_git_toplevel(path: Path) -> Optional[Path]:
    path = path.expanduser().resolve()
    if not path.is_dir():
        return None
    r = run_git(["rev-parse", "--show-toplevel"], cwd=path, check=False)
    if r.returncode != 0:
        return None
    top = Path((r.stdout or "").strip()).resolve()
    if not top.is_dir():
        return None
    return top


def sanitize_repo_id(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        return ROOT_REPO_ID
    name = ILLEGAL_REPO_ID.sub("-", raw).strip("-")
    if not name or name in (".", ".."):
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        return f"repo-{digest}"
    return name


def validate_task_id(task_id: str) -> str:
    task_id = (task_id or "").strip()
    if not SAFE_NAME.match(task_id) or task_id in (".", ".."):
        die(
            f"非法任务 id: {task_id!r}",
            next_cmds=["任务 id 只允许字母数字开头，可含 . _ -，禁止 / 与 .."],
        )
    return task_id


def validate_batch_id(batch_id: str) -> str:
    batch_id = (batch_id or "").strip()
    if (
        not batch_id
        or batch_id.startswith("/")
        or batch_id.endswith("/")
        or "//" in batch_id
    ):
        die(f"非法 batch id: {batch_id!r}")
    for part in batch_id.split("/"):
        if not SAFE_NAME.match(part) or part in (".", ".."):
            die(
                f"非法 batch id 段: {part!r}（{batch_id}）",
                next_cmds=["batch id 形如 batch/<name>，每段只允许字母数字 . _ -"],
            )
    return batch_id


def validate_branch_name(branch: str) -> str:
    branch = (branch or "").strip()
    if (
        not branch
        or branch.startswith("-")
        or branch.startswith("/")
        or branch.endswith("/")
        or branch.endswith(".")
        or ".." in branch
        or "@{" in branch
        or "//" in branch
        or BAD_BRANCH_CHARS.search(branch)
    ):
        die(f"非法分支名: {branch!r}")
    for part in branch.split("/"):
        if not part or part.startswith(".") or part.endswith(".lock"):
            die(f"非法分支名段: {part!r}（{branch}）")
    return branch


def discover_repos(workspace: Path) -> List[Dict[str, str]]:
    workspace = ensure_workspace(workspace)
    found: List[Tuple[str, Path]] = []
    seen: set[str] = set()
    used_ids: set[str] = set()

    def add(repo_id: str, top: Path) -> None:
        key = str(top)
        if key in seen:
            return
        seen.add(key)
        unique_id = repo_id
        suffix = 2
        while unique_id in used_ids:
            unique_id = f"{repo_id}-{suffix}"
            suffix += 1
        used_ids.add(unique_id)
        found.append((unique_id, top))

    root_top = try_git_toplevel(workspace)
    if root_top is not None and root_top == workspace:
        add(ROOT_REPO_ID, root_top)

    try:
        children = sorted(workspace.iterdir(), key=lambda p: p.name.lower())
    except OSError as e:
        die(f"无法列出工作区: {workspace}: {e}")

    for child in children:
        if not child.is_dir() or child.name.startswith("."):
            continue
        top = try_git_toplevel(child)
        if top is None:
            continue
        if top != child.resolve():
            continue
        add(sanitize_repo_id(child.name), top)

    return [{"id": rid, "path": str(path)} for rid, path in found]


def _path_digest(abs_path: str) -> str:
    return hashlib.sha1(abs_path.encode("utf-8")).hexdigest()[:8]


def project_name_normalized(path: Path) -> str:
    """Readable basename slug + full-path hash, so distinct paths cannot collide."""
    resolved = path.resolve()
    digest = _path_digest(str(resolved))
    name = ILLEGAL_DIR_CHARS.sub("-", (resolved.name or "").strip()).strip("-")
    return f"{name[:40] or 'root'}-{digest}"


def project_name_normalized_legacy(path: Path) -> str:
    abs_path = str(path.resolve())
    if abs_path.startswith("/"):
        abs_path = abs_path[1:]
    name = ILLEGAL_DIR_CHARS.sub("-", abs_path.strip()).strip("-")
    if not name:
        die(f"无法规范化路径: {path}")
    return name


def parallel_root(repo: Path) -> Path:
    """v1 单仓平行根；布局与 legacy 相同（worktree 为 <root>/<branch-dashes>，无 hash）。

    v1 保留无 hash 目录名是为了继续定位既有 manifest/worktree；v2 一律使用
    parallel_root_ws + branch_slug（带 hash，无碰撞）。
    """
    return parallel_root_legacy(repo)


def parallel_root_legacy(repo: Path) -> Path:
    return Path.home() / PARALLEL_HOME / project_name_normalized_legacy(repo)


def parallel_root_ws(workspace: Path) -> Path:
    return Path.home() / PARALLEL_HOME / project_name_normalized(workspace)


def parallel_root_ws_legacy(workspace: Path) -> Path:
    return Path.home() / PARALLEL_HOME / project_name_normalized_legacy(workspace)


def branch_dashes(branch: str) -> str:
    return branch.replace("/", "-")


def branch_slug(branch: str) -> str:
    """Filesystem-safe branch directory name; hash suffix avoids slug collisions."""
    digest = hashlib.sha1(branch.encode("utf-8")).hexdigest()[:8]
    base = branch_dashes(branch).strip("-")[:60].strip("-") or "branch"
    return f"{base}-{digest}"


def worktree_path(repo: Path, branch: str) -> Path:
    return parallel_root(repo) / branch_dashes(branch)


def worktree_path_ws(workspace: Path, repo_id: str, branch: str) -> Path:
    return parallel_root_ws(workspace) / "repos" / sanitize_repo_id(repo_id) / branch_slug(branch)


def worktree_path_ws_legacy(workspace: Path, repo_id: str, branch: str) -> Path:
    return (
        parallel_root_ws_legacy(workspace)
        / "repos"
        / sanitize_repo_id(repo_id)
        / branch_dashes(branch)
    )


def batch_meta_dir_ws(workspace: Path, batch_id: str) -> Path:
    return parallel_root_ws(workspace) / "batches" / branch_slug(batch_id)


def batch_meta_dir_ws_legacy(workspace: Path, batch_id: str) -> Path:
    return parallel_root_ws_legacy(workspace) / "batches" / branch_dashes(batch_id)


def assert_path_within(path: Path, root: Path, what: str = "路径") -> None:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
    except ValueError:
        die(f"{what}越界: {path}（必须位于 {root} 下）")


def assert_worktree_path_allowed(
    repo: Path, path: Path, root: Optional[Path] = None
) -> None:
    path = path.resolve()
    repo = repo.resolve()
    s = str(path)
    if s.startswith("/tmp/") or s.startswith("/private/tmp/"):
        die(f"禁止把 worktree 建到 /tmp: {path}")
    try:
        path.relative_to(repo)
        die(f"禁止把 worktree 放进主仓库内部: {path}")
    except ValueError:
        pass
    if root is not None:
        assert_path_within(path, root, "worktree")


def load_manifest(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        die(f"manifest 不存在: {path}")
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        die("manifest 根必须是对象")
    return data


def save_manifest(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(path)


@contextmanager
def manifest_lock(mpath: Path) -> Iterator[None]:
    lock_path = mpath.with_name("manifest.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lf:
        if fcntl is not None:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        else:  # pragma: no cover - Windows
            lf.seek(0, os.SEEK_END)
            if lf.tell() == 0:
                lf.write(b"\0")
                lf.flush()
            lf.seek(0)
            msvcrt.locking(lf.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lf.seek(0)
                msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)


def is_v2(manifest: Dict[str, Any]) -> bool:
    return int(manifest.get("version") or 1) >= 2


def manifest_path_from_batch_worktree(batch_wt: Path) -> Path:
    """v1 location: inside batch worktree."""
    return batch_wt / "_batch" / "manifest.json"


def add_anchor_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workspace",
        default="",
        help="工作区根绝对路径（v2 umbrella；与 --repo 二选一）",
    )
    parser.add_argument(
        "--repo",
        default="",
        help="单仓绝对路径（v1 兼容 / 单仓快捷方式；与 --workspace 二选一）",
    )


def resolve_anchor(workspace: str = "", repo: str = "") -> Tuple[str, Path]:
    ws = (workspace or "").strip()
    rp = (repo or "").strip()
    if ws and rp:
        die("不要同时传 --workspace 与 --repo")
    if not ws and not rp:
        die("需要 --workspace 或 --repo")
    if ws:
        return "workspace", ensure_workspace(Path(ws))
    return "repo", ensure_repo(Path(rp))


def find_manifest(
    batch_id: str,
    *,
    workspace: Optional[Path] = None,
    repo: Optional[Path] = None,
) -> Path:
    if workspace is not None and repo is not None:
        die("find_manifest: workspace 与 repo 互斥")
    if workspace is None and repo is None:
        die("find_manifest: 需要 workspace 或 repo")
    batch_id = validate_batch_id(batch_id)

    candidates: List[Path] = []
    if workspace is not None:
        candidates.append(batch_meta_dir_ws(workspace, batch_id) / "manifest.json")
        candidates.append(batch_meta_dir_ws_legacy(workspace, batch_id) / "manifest.json")
    else:
        assert repo is not None
        candidates.append(manifest_path_from_batch_worktree(worktree_path(repo, batch_id)))
        candidates.append(batch_meta_dir_ws(repo, batch_id) / "manifest.json")
        candidates.append(batch_meta_dir_ws_legacy(repo, batch_id) / "manifest.json")

    for path in candidates:
        if path.is_file():
            return path

    hint = workspace if workspace is not None else repo
    die(
        f"找不到 manifest（已试 {', '.join(str(c) for c in candidates)}）",
        next_cmds=[
            f'python3 .../batch_init.py --workspace "{hint}" --batch "{batch_id}" --repo-base \'[["id","ref"]]\'',
            f'python3 .../batch_init.py --repo "{hint}" --batch "{batch_id}" --base <ref>',
        ],
    )
    raise AssertionError("unreachable")


def find_manifest_from_args(args: Any, batch_id: str) -> Tuple[Path, str, Path]:
    kind, anchor = resolve_anchor(
        getattr(args, "workspace", ""),
        getattr(args, "repo", ""),
    )
    if kind == "workspace":
        return find_manifest(batch_id, workspace=anchor), kind, anchor
    return find_manifest(batch_id, repo=anchor), kind, anchor


def get_repo_entry(manifest: Dict[str, Any], repo_id: str) -> Dict[str, Any]:
    for r in manifest.get("repos") or []:
        if r.get("id") == repo_id:
            return r
    die(f"repos 中不存在 repo_id={repo_id}")


def resolve_task_repo(manifest: Dict[str, Any], task: Dict[str, Any]) -> Path:
    if is_v2(manifest):
        repo_id = (task.get("repo_id") or "").strip()
        if not repo_id:
            die(f"任务 {task.get('id')} 缺少 repo_id（v2 必填）")
        entry = get_repo_entry(manifest, repo_id)
        return ensure_repo(Path(entry["path"]))
    return ensure_repo(Path(manifest["repo"]))


def task_repo_id(manifest: Dict[str, Any], task: Dict[str, Any]) -> str:
    if is_v2(manifest):
        rid = (task.get("repo_id") or "").strip()
        if not rid:
            die(f"任务 {task.get('id')} 缺少 repo_id")
        return rid
    return ROOT_REPO_ID


def resolve_batch_worktree_for_task(manifest: Dict[str, Any], task: Dict[str, Any]) -> Path:
    if is_v2(manifest):
        entry = get_repo_entry(manifest, task_repo_id(manifest, task))
        wt = entry.get("batch_worktree") or ""
        if not wt:
            die(f"repo_id={entry.get('id')} 缺少 batch_worktree")
        return Path(wt)
    return Path(manifest["batch"]["worktree"])


def resolve_batch_branch_for_task(manifest: Dict[str, Any], task: Dict[str, Any]) -> str:
    if is_v2(manifest):
        entry = get_repo_entry(manifest, task_repo_id(manifest, task))
        branch = entry.get("batch_branch") or ""
        if not branch:
            die(f"repo_id={entry.get('id')} 缺少 batch_branch")
        return branch
    return manifest["batch"]["branch"]


def task_worktree_path(manifest: Dict[str, Any], task: Dict[str, Any]) -> Path:
    if task.get("worktree"):
        return Path(task["worktree"])
    branch = task["branch"]
    # 未启动任务也落在 manifest 自己的平行根下，保证旧布局 manifest 可继续跑。
    root = task_parallel_root(manifest, task)
    if is_v2(manifest):
        return root / "repos" / sanitize_repo_id(task_repo_id(manifest, task)) / branch_slug(branch)
    return root / branch_dashes(branch)


def task_parallel_root(manifest: Dict[str, Any], task: Dict[str, Any]) -> Path:
    repo = resolve_task_repo(manifest, task)
    if is_v2(manifest):
        return parallel_root_ws(ensure_workspace(Path(manifest["workspace"])))
    return parallel_root(repo)


def existing_task_worktree(
    manifest: Dict[str, Any], task: Dict[str, Any]
) -> Tuple[Path, Path, str]:
    raw = (task.get("worktree") or "").strip()
    if not raw:
        die(f"任务 {task.get('id')} 未启动（worktree 为空）")
    repo = resolve_task_repo(manifest, task)
    wt = Path(raw)
    root = task_parallel_root(manifest, task)
    assert_worktree_path_allowed(repo, wt, root)
    if wt.is_dir() and not worktree_registered(repo, wt):
        die(f"目录存在但未注册为 git worktree: {wt}")
    head = ensure_worktree_branch(wt, task["branch"], "任务 worktree")
    return repo, wt, head


def get_task(manifest: Dict[str, Any], task_id: str) -> Dict[str, Any]:
    for t in manifest.get("tasks", []):
        if t.get("id") == task_id:
            return t
    die(f"任务不存在: {task_id}")


def require_batch_phase(manifest: Dict[str, Any], allowed: Tuple[str, ...]) -> None:
    phase = manifest.get("batch", {}).get("phase")
    if phase not in allowed:
        die(
            f"当前 batch.phase={phase}，需要属于 {allowed}",
            next_cmds=["python3 .../batch_status.py --workspace|--repo <anchor> --batch <id>"],
        )


def require_task_status(task: Dict[str, Any], allowed: Tuple[str, ...]) -> None:
    st = task.get("status")
    if st not in allowed:
        die(
            f"任务 {task.get('id')} status={st}，需要属于 {allowed}",
            next_cmds=["python3 .../batch_status.py --workspace|--repo <anchor> --batch <id>"],
        )


def deps_merged(manifest: Dict[str, Any], task: Dict[str, Any]) -> bool:
    by_id = {t["id"]: t for t in manifest.get("tasks", [])}
    for dep in task.get("depends_on") or []:
        d = by_id.get(dep)
        if not d or d.get("status") not in ("merged", "cancelled"):
            return False
    return True


def _append_exclude_line(exclude_file: Path, line: str) -> None:
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.exists() else ""
    if line in existing.splitlines():
        return
    with exclude_file.open("a", encoding="utf-8") as f:
        if existing and not existing.endswith("\n"):
            f.write("\n")
        f.write(line + "\n")


def ensure_exclude_batch(worktree: Path) -> None:
    """Ignore _batch/ via worktree + common info/exclude (local only, not committed)."""
    git_dir = Path(git_out(["rev-parse", "--git-dir"], cwd=worktree))
    if not git_dir.is_absolute():
        git_dir = (worktree / git_dir).resolve()
    common = Path(git_out(["rev-parse", "--git-common-dir"], cwd=worktree))
    if not common.is_absolute():
        common = (worktree / common).resolve()
    line = "_batch/"
    _append_exclude_line(git_dir / "info" / "exclude", line)
    _append_exclude_line(common / "info" / "exclude", line)


def history_dir(manifest: Dict[str, Any], task_id: str) -> Path:
    task_id = validate_task_id(task_id)
    if is_v2(manifest):
        meta = Path(manifest["batch"]["meta_dir"])
        d = meta / "history" / task_id
    else:
        batch_wt = Path(manifest["batch"]["worktree"])
        d = batch_wt / "_batch" / "history" / task_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def extract_finding_ids(text: str, round_n: int) -> List[str]:
    pattern = re.compile(
        rf"^###\s+(R{round_n}-(?:p\d+-)?\d+)(?:\s*[:：]\s*.*)?\s*$",
        re.MULTILINE,
    )
    return pattern.findall(text)


def finding_block(text: str, fid: str) -> str:
    parts = re.split(
        rf"(?m)^###\s+{re.escape(fid)}(?:\s*[:：]\s*.*)?\s*$",
        text,
        maxsplit=1,
    )
    if len(parts) < 2:
        return ""
    rest = parts[1]
    nxt = re.search(r"(?m)^#{2,3}\s+\S", rest)
    return rest[: nxt.start()] if nxt else rest


def section_block(text: str, heading: str) -> str:
    m = re.search(rf"(?im)^##\s+{re.escape(heading)}\s*$", text)
    if not m:
        return ""
    rest = text[m.end() :]
    nxt = re.search(r"(?m)^##\s+\S", rest)
    return rest[: nxt.start()].strip() if nxt else rest.strip()


def parse_part_number(text: str) -> Optional[int]:
    m = re.search(r"(?im)^-\s*Part:\s*(\d+)(?:\s*/\s*\d+)?\s*$", text)
    return int(m.group(1)) if m else None


def review_part_path(meta_dir: Path, round_n: int, part_no: int) -> Path:
    return meta_dir / "review" / f"R{round_n}-review-part{part_no}.md"


def field_value(block: str, name: str) -> str:
    m = re.search(rf"(?im)^-\s*{re.escape(name)}:\s*(.*)$", block)
    return m.group(1).strip() if m else ""


def normalize_base_name(base: str) -> str:
    b = (base or "").strip()
    while b.startswith("origin/"):
        b = b[len("origin/") :]
    return b


def validate_base_field(text: str, expected_base: str) -> None:
    value = field_value(text, "Base")
    if not value:
        die("review 缺少顶层字段 Base")
    ref = value.rsplit("@", 1)[0] if "@" in value else value
    ref = normalize_base_name(ref)
    if re.fullmatch(r"[0-9a-fA-F]{7,64}", ref):
        return
    if ref != expected_base:
        die(f"review Base={ref} 与 batch 集成分支 {expected_base} 不一致")


def validate_acceptance_coverage(text: str, task_acceptance: List[str]) -> None:
    block = section_block(text, "Acceptance check")
    normalized = re.sub(r"\s+", "", block)
    missing: List[str] = []
    for item in task_acceptance or []:
        key = re.sub(r"\s+", "", item or "")
        if key and key not in normalized:
            missing.append(item)
    if missing:
        die(
            "审核未覆盖任务验收项: " + "；".join(missing),
            next_cmds=[
                "在 ## Acceptance check 中逐条列出任务 acceptance，并给出 met/not met 证据",
                "必要时重新分派审核 part",
            ],
        )


def validate_head_field(text: str, actual_head: str, actual_branch: str) -> None:
    value = field_value(text, "Head")
    if not value:
        die("review 缺少顶层字段 Head")
    if value.strip().upper() == "HEAD":
        die(
            "review Head 必须是评审时的实际 sha，不能写 HEAD",
            next_cmds=["写入实际 commit sha（至少 7 位）或 <branch>@<sha>"],
        )
    branch = ""
    sha = value
    if "@" in value:
        branch, sha = value.rsplit("@", 1)
    if branch and branch != actual_branch:
        die(f"review Head 分支={branch} 与任务分支 {actual_branch} 不一致")
    if not re.fullmatch(r"[0-9a-fA-F]{7,64}", sha or ""):
        die("review Head 必须是 <branch>@<sha> 或 <sha>，sha 至少 7 位")
    if not actual_head.lower().startswith(sha.lower()):
        die(
            f"review Head={value} 与任务 worktree HEAD={actual_head} 不一致",
            next_cmds=["在 review 中写入实际 HEAD，或重新审核最新提交"],
        )


def validate_fix_skeleton(
    text: str, round_n: int, expected_ids: List[str]
) -> List[str]:
    errors: List[str] = []
    if not field_value(text, "Review"):
        errors.append("缺少顶层字段 Review（对应 Review 文件路径）")
    overall = field_value(text, "Overall").lower()
    if overall not in ("complete", "partial", "blocked"):
        errors.append("Overall 必须为 complete/partial/blocked")
    found = extract_finding_ids(text, round_n)
    duplicates = sorted({x for x in found if found.count(x) > 1})
    if duplicates:
        errors.append(f"finding 重复回应: {', '.join(duplicates)}")
    missing = [x for x in expected_ids if x not in found]
    if missing:
        errors.append(f"缺少 finding: {', '.join(missing)}")
    extra = [x for x in found if x not in expected_ids]
    if extra:
        errors.append(f"含 review 中不存在的 finding: {', '.join(extra)}")
    if not re.search(r"(?im)^##\s+Verification\s*$", text):
        errors.append("缺少 ## Verification 章节（汇总本轮实际运行的验证命令）")

    unfixed: List[str] = []
    for fid in dict.fromkeys(found):
        block = finding_block(text, fid)
        status = field_value(block, "Status").lower()
        if status not in ("fixed", "wontfix", "deferred"):
            errors.append(f"{fid} Status 必须为 fixed/wontfix/deferred")
            continue
        if not field_value(block, "Change"):
            errors.append(f"{fid} 必须有 Change（改了什么；不改代码时说明原因）")
        if status == "fixed":
            if not field_value(block, "Commit"):
                errors.append(f"{fid} Status=fixed 必须有 Commit")
            if not field_value(block, "Test"):
                errors.append(f"{fid} Status=fixed 必须有 Test")
        if status in ("wontfix", "deferred"):
            unfixed.append(fid)
            if not field_value(block, "Note"):
                errors.append(f"{fid} Status={status} 必须有 Note（理由/owner/deadline）")

    if overall == "complete" and unfixed:
        errors.append(
            "Overall=complete 但存在未 fixed 的 finding: "
            f"{', '.join(unfixed)}；应改为 partial/blocked"
        )
    if overall in ("partial", "blocked") and found and not unfixed:
        errors.append(f"Overall={overall} 但全部 finding 均 fixed，应为 complete")
    if unfixed:
        unresolved = section_block(text, "Unresolved")
        if not unresolved:
            errors.append("存在未 fixed 的 finding，必须提供 ## Unresolved 表")
        else:
            for fid in unfixed:
                if fid not in unresolved:
                    errors.append(f"{fid} 未出现在 ## Unresolved 表中")
    return errors


def archive_notes(content: str, dest: Path, force: bool = False) -> None:
    if not content.strip():
        die(f"notes 内容为空: {dest}")
    if dest.exists() and not force:
        die(f"目标已存在（加 --force 覆盖）: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(dest)
    finally:
        if tmp.exists():
            tmp.unlink()


def copy_notes_file(src: Path, dest: Path, force: bool = False) -> str:
    if not src.is_file():
        die(f"notes 文件不存在: {src}")
    content = src.read_text(encoding="utf-8")
    if not content.strip():
        die(f"notes 文件为空: {src}")
    if dest.exists() and not force:
        die(f"目标已存在（加 --force 覆盖）: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    archive_notes(content, dest, force=force)
    return content


def dirty_paths(cwd: Path, limit: int = 8) -> List[str]:
    """Porcelain lines that make the worktree dirty (_batch/ excluded), for error messages."""
    out = git_out(["status", "--porcelain"], cwd=cwd)
    lines: List[str] = []
    for line in out.splitlines():
        path = line[3:] if len(line) > 3 else line
        path = path.strip().strip('"')
        if path == "_batch" or path.startswith("_batch/"):
            continue
        lines.append(line)
    if len(lines) > limit:
        return lines[:limit] + [f"… 共 {len(lines)} 项"]
    return lines


def status_clean(cwd: Path) -> bool:
    return not dirty_paths(cwd)


def commits_ahead(cwd: Path, base_ref: str) -> int:
    out = git_out(["rev-list", "--count", f"{base_ref}..HEAD"], cwd=cwd)
    try:
        return int(out)
    except ValueError:
        return 0


def ref_exists(repo: Path, ref: str) -> bool:
    r = run_git(["rev-parse", "--verify", "--quiet", ref], cwd=repo, check=False)
    return r.returncode == 0


def rev_parse(cwd: Path, ref: str = "HEAD") -> str:
    return git_out(["rev-parse", ref], cwd=cwd)


def current_branch(cwd: Path) -> str:
    return git_out(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)


def is_ancestor(cwd: Path, ancestor: str, descendant: str) -> bool:
    r = run_git(
        ["merge-base", "--is-ancestor", ancestor, descendant],
        cwd=cwd,
        check=False,
    )
    return r.returncode == 0


def merge_in_progress(cwd: Path) -> bool:
    r = run_git(
        ["rev-parse", "-q", "--verify", "MERGE_HEAD"],
        cwd=cwd,
        check=False,
    )
    return r.returncode == 0


def cherry_pick_in_progress(cwd: Path) -> bool:
    r = run_git(
        ["rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD"],
        cwd=cwd,
        check=False,
    )
    return r.returncode == 0


def commit_range_list(cwd: Path, range_spec: str) -> List[str]:
    """Oldest-first commit sha list for a git revision range."""
    out = git_out(["rev-list", "--reverse", range_spec], cwd=cwd)
    return [line.strip() for line in out.splitlines() if line.strip()]


def registered_worktrees(repo: Path) -> List[Path]:
    out = git_out(["worktree", "list", "--porcelain"], cwd=repo)
    paths: List[Path] = []
    for line in out.splitlines():
        if line.startswith("worktree "):
            paths.append(Path(line[len("worktree ") :]).resolve())
    return paths


def worktree_registered(repo: Path, wt: Path) -> bool:
    return wt.resolve() in registered_worktrees(repo)


def ensure_worktree_branch(path: Path, branch: str, what: str = "worktree") -> str:
    """Require a worktree to be on `branch` and its HEAD to equal that branch tip."""
    if not path.is_dir():
        die(f"{what} 目录不存在: {path}")
    r = run_git(["rev-parse", "--is-inside-work-tree"], cwd=path, check=False)
    if r.returncode != 0 or (r.stdout or "").strip() != "true":
        die(f"{what} 不是 git 工作树: {path}")
    cur = current_branch(path)
    if cur != branch:
        die(
            f"{what} 当前分支为 {cur}，期望 {branch}",
            next_cmds=[f'git -C "{path}" checkout "{branch}"'],
        )
    head = rev_parse(path, "HEAD")
    tip = rev_parse(path, branch)
    if head != tip:
        die(f"{what} HEAD={head} 与分支 {branch} tip={tip} 不一致")
    return head


def validate_task_deps(tasks: List[Dict[str, Any]]) -> None:
    by_id = {t["id"]: t for t in tasks}
    for t in tasks:
        seen: set[str] = set()
        for d in t.get("depends_on") or []:
            if d == t["id"]:
                die(f"任务不能依赖自己: {t['id']}")
            if d not in by_id:
                die(f"任务 {t['id']} 依赖不存在: {d}")
            if d in seen:
                die(f"任务 {t['id']} 重复依赖: {d}")
            seen.add(d)

    # Iterative DFS: a long dependency chain must not hit the recursion limit.
    state: Dict[str, int] = {}
    for start in by_id:
        if state.get(start) == 2:
            continue
        state[start] = 1
        path = [start]
        stack = [iter(by_id[start].get("depends_on") or [])]
        while stack:
            advanced = False
            for dep in stack[-1]:
                if state.get(dep) == 1:
                    cycle = " -> ".join(path + [dep])
                    die(f"任务依赖存在环: {cycle}")
                if state.get(dep) == 2:
                    continue
                state[dep] = 1
                path.append(dep)
                stack.append(iter(by_id[dep].get("depends_on") or []))
                advanced = True
                break
            if not advanced:
                stack.pop()
                state[path.pop()] = 2


def notes_digest(content: str, limit: int = 500) -> str:
    text = content.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（全文见落盘文件）"


def parse_json_string_list(raw: str, name: str, require_items: bool = False) -> List[str]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        die(f"{name} 必须是 JSON 数组: {e}")
    if not isinstance(data, list):
        die(f"{name} 必须是 JSON 数组")
    if not all(isinstance(x, str) and x.strip() for x in data):
        die(f"{name} 元素必须是非空字符串")
    if require_items and not data:
        die(f"{name} 至少需要一条验收标准")
    return [x.strip() for x in data]


def parse_depends(raw: str) -> List[str]:
    deps = [x.strip() for x in (raw or "").split(",") if x.strip()]
    if len(deps) != len(set(deps)):
        die("--depends-on 存在重复任务 id")
    return deps


def parse_repos_json(raw: str) -> List[str]:
    raw = (raw or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        die(f"--repos 必须是 JSON 数组: {e}")
    if not isinstance(data, list) or not data:
        die("--repos 必须是非空 JSON 数组（id 或 path）")
    out: List[str] = []
    for item in data:
        if not isinstance(item, str) or not item.strip():
            die("--repos 元素必须是非空字符串")
        out.append(item.strip())
    return out


def parse_repo_base_json(raw: str) -> Dict[str, str]:
    """Parse --repo-base as JSON object {id: ref} or list of [id, ref] pairs."""
    raw = (raw or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        die(f"--repo-base 必须是 JSON: {e}")
    out: Dict[str, str] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            if not isinstance(k, str) or not isinstance(v, str) or not v.strip():
                die("--repo-base 对象值须为非空字符串 ref")
            out[k.strip()] = v.strip()
        return out
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                die('--repo-base 列表元素须为 ["repo_id","ref"]')
            rid, ref = item[0], item[1]
            if not isinstance(rid, str) or not isinstance(ref, str) or not ref.strip():
                die("--repo-base 对须为非空字符串")
            out[rid.strip()] = ref.strip()
        return out
    die('--repo-base 须为对象或 [["id","ref"],...] 列表')


def select_repos_from_discover(
    discovered: List[Dict[str, str]], selectors: List[str]
) -> List[Dict[str, str]]:
    by_id = {r["id"]: r for r in discovered}
    by_path = {str(Path(r["path"]).resolve()): r for r in discovered}
    selected: List[Dict[str, str]] = []
    seen: set[str] = set()
    for sel in selectors:
        entry = None
        if sel in by_id:
            entry = by_id[sel]
        else:
            try:
                p = str(Path(sel).expanduser().resolve())
                entry = by_path.get(p)
            except OSError:
                entry = None
        if entry is None:
            die(
                f"--repos 选择不在 discover 结果中: {sel}",
                next_cmds=[
                    "python3 .../workspace_discover.py --workspace <ws>",
                    f"可选 id: {', '.join(r['id'] for r in discovered) or '(无)'}",
                ],
            )
        if entry["id"] in seen:
            continue
        seen.add(entry["id"])
        selected.append(dict(entry))
    if not selected:
        die("--repos 解析后为空")
    return selected

DELIVER_COMMIT_MODES = ("default", "single")
CONFIG_FILE_NAMES = ("config.yaml", "config.yml")


def _yaml_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text:
        return ""
    if text[0] in "[{":
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        if text[0] == "'":
            return text[1:-1].replace("''", "'")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text[1:-1]
    low = text.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"[-+]?\d+", text):
        return int(text)
    if re.fullmatch(r"[-+]?\d+\.\d+", text):
        return float(text)
    return text


def _yaml_strip_comment(line: str) -> str:
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line.rstrip()


def _yaml_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def parse_config_yaml(text: str) -> Dict[str, Any]:
    """Parse the small YAML subset used by config.yaml (maps, lists, block scalars)."""
    lines = text.splitlines()

    def next_content(i: int) -> int:
        while i < len(lines):
            stripped = _yaml_strip_comment(lines[i]).strip()
            if stripped:
                return i
            i += 1
        return i

    def parse_block(i: int, indent: int) -> Tuple[Any, int]:
        i = next_content(i)
        if i >= len(lines):
            return {}, i
        line = _yaml_strip_comment(lines[i])
        cur = _yaml_indent(line)
        if cur != indent:
            return {}, i
        if line.strip().startswith("- "):
            return parse_list(i, cur)
        return parse_map(i, cur)

    def parse_block_scalar(i: int, indent: int, style: str) -> Tuple[str, int]:
        i += 1
        collected: List[str] = []
        base: Optional[int] = None
        while i < len(lines):
            raw = lines[i]
            if not raw.strip():
                collected.append("")
                i += 1
                continue
            ind = _yaml_indent(raw)
            if ind <= indent:
                break
            if base is None:
                base = ind
            collected.append(raw[base:] if len(raw) >= base else "")
            i += 1
        while collected and not collected[-1].strip():
            collected.pop()
        if style.startswith(">"):
            value = " ".join(part.strip() for part in collected if part.strip())
        else:
            value = "\n".join(collected)
        if not style.endswith("-"):
            value += "\n"
        return value, i

    def parse_map(i: int, indent: int) -> Tuple[Dict[str, Any], int]:
        result: Dict[str, Any] = {}
        while True:
            i = next_content(i)
            if i >= len(lines):
                break
            line = _yaml_strip_comment(lines[i])
            ind = _yaml_indent(line)
            if ind < indent:
                break
            if ind > indent:
                die(f"config.yaml 缩进不合法: {lines[i]!r}")
            content = line.strip()
            if content.startswith("- "):
                break
            m = re.match(r"^([^:\s][^:]*):(?:\s*(.*))?$", content)
            if not m:
                die(f"config.yaml 行格式不合法: {lines[i]!r}")
            key = m.group(1).strip()
            value = (m.group(2) or "").strip()
            if value in ("|", "|-", "|+", ">", ">-", ">+"):
                parsed, i = parse_block_scalar(i, indent, value)
                result[key] = parsed
                continue
            if value:
                result[key] = _yaml_scalar(value)
                i += 1
                continue
            nxt = next_content(i + 1)
            if nxt < len(lines) and _yaml_indent(_yaml_strip_comment(lines[nxt])) > indent:
                parsed, i = parse_block(nxt, _yaml_indent(_yaml_strip_comment(lines[nxt])))
                result[key] = parsed
                continue
            result[key] = {}
            i += 1
        return result, i

    def parse_list(i: int, indent: int) -> Tuple[List[Any], int]:
        result: List[Any] = []
        while True:
            i = next_content(i)
            if i >= len(lines):
                break
            line = _yaml_strip_comment(lines[i])
            ind = _yaml_indent(line)
            if ind != indent or not line.strip().startswith("- "):
                break
            content = line.strip()[2:].strip()
            if not content:
                nxt = next_content(i + 1)
                if nxt < len(lines) and _yaml_indent(_yaml_strip_comment(lines[nxt])) > indent:
                    parsed, i = parse_block(nxt, _yaml_indent(_yaml_strip_comment(lines[nxt])))
                    result.append(parsed)
                    continue
                result.append("")
                i += 1
                continue
            result.append(_yaml_scalar(content))
            i += 1
        return result, i

    data, _ = parse_block(0, 0)
    if data is None:
        return {}
    if not isinstance(data, dict):
        die("config.yaml 顶层必须是映射（key: value）")
    return data


def config_candidates(root: Path) -> List[Path]:
    return [Path(root) / name for name in CONFIG_FILE_NAMES]


def find_config_file(
    workspace: Path,
    explicit: str = "",
    root: Optional[Path] = None,
) -> Optional[Path]:
    raw = (explicit or "").strip()
    if raw:
        path = Path(raw).expanduser().resolve()
        if not path.is_file():
            die(f"配置不存在: {path}")
        return path
    base = Path(root) if root is not None else parallel_root_ws(workspace)
    for candidate in config_candidates(base):
        if candidate.is_file():
            return candidate
    return None


def manifest_workspace(manifest: Dict[str, Any]) -> Path:
    """Workspace (v2) or repo (v1) used to locate per-project settings."""
    if is_v2(manifest):
        return ensure_workspace(Path(manifest["workspace"]))
    return ensure_repo(Path(manifest["repo"]))


def manifest_config_root(manifest: Dict[str, Any]) -> Path:
    """Parallel root that owns config.yaml for this manifest."""
    if is_v2(manifest):
        return parallel_root_ws(ensure_workspace(Path(manifest["workspace"])))
    return parallel_root(ensure_repo(Path(manifest["repo"])))


def _parse_commit_skills(value: Any, label: str) -> List[str]:
    skills: List[str] = []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, str) or not item.strip():
                die(f"{label} 列表元素必须是非空字符串")
            skills.append(item.strip())
        return skills
    if value:
        die(f"{label} 必须是字符串或字符串数组")
    return skills


def load_deliver_settings(
    workspace: Path,
    explicit: str = "",
    root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read global commit and deliver settings from <parallel-root>/config.yaml."""
    explicit_raw = (explicit or "").strip()
    path = find_config_file(workspace, explicit, root)
    if explicit_raw:
        source = "explicit"
    elif path is not None:
        source = "parallel-root"
    else:
        source = "default"
    raw: Dict[str, Any] = {}
    if path is not None:
        try:
            raw = parse_config_yaml(path.read_text(encoding="utf-8"))
        except OSError as e:
            die(f"无法读取配置: {path}: {e}")

    global_cfg = raw.get("global") or {}
    if not isinstance(global_cfg, dict):
        die(f"config.yaml 的 global 必须是映射: {path}")
    commit_cfg = global_cfg.get("commit") or {}
    if not isinstance(commit_cfg, dict):
        die(f"config.yaml 的 global.commit 必须是映射: {path}")
    if "prompt" in commit_cfg:
        die(
            "global.commit.prompt 已移除，请改用 global.commit.skill",
            next_cmds=[
                "删除 global.commit.prompt，改用 global.commit.skill 指定提交信息规范",
            ],
        )
    commit_skills = _parse_commit_skills(
        commit_cfg.get("skill", commit_cfg.get("skills")),
        "global.commit.skill",
    )

    deliver = raw.get("deliver") or {}
    if not isinstance(deliver, dict):
        die(f"config.yaml 的 deliver 必须是映射: {path}")

    legacy = sorted({"commit_mode", "skill", "skills"} & set(deliver))
    if legacy:
        die(
            f"config.yaml 字段已迁移: {', '.join(legacy)}",
            next_cmds=[
                "deliver.commit.mode 用于交付模式；提交信息规范改为 global.commit.skill",
                "参考本 skill 的 config.example.yaml",
            ],
        )

    commit = deliver.get("commit") or {}
    if not isinstance(commit, dict):
        die(f"config.yaml 的 deliver.commit 必须是映射: {path}")
    if "prompt" in commit:
        die(
            "deliver.commit.prompt 已移除，请改用 global.commit.skill",
            next_cmds=[
                "删除 deliver.commit.prompt，改用 global.commit.skill 指定提交信息规范",
            ],
        )
    moved = sorted({"skill", "skills"} & set(commit))
    if moved:
        die(
            f"config.yaml 的 deliver.commit.{moved[0]} 已提升为全局提交规范",
            next_cmds=[
                "把该字段移到 global.commit.skill，任务 worktree 内提交与交付提交都会遵循",
                "deliver.commit 只保留 mode",
            ],
        )

    mode = str(commit.get("mode") or "default").strip().lower()
    if mode == "multi":
        die(
            "deliver.commit.mode=multi 已改名为 default",
            next_cmds=[f'修改 {path or "config.yaml"} 为 deliver.commit.mode: default'],
        )
    if mode not in DELIVER_COMMIT_MODES:
        die(
            f"非法 deliver.commit.mode={mode!r}（应为 {'/'.join(DELIVER_COMMIT_MODES)}）",
            next_cmds=[f'修改 {path or "config.yaml"} 中的 deliver.commit.mode'],
        )

    return {
        "path": str(path) if path is not None else "",
        "source": source,
        "commit_mode": mode,
        "commit_skills": commit_skills,
        "raw": {"global": global_cfg, "deliver": commit},
    }


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def capture_deliver_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Freeze config.yaml requirements into a manifest snapshot.

    The snapshot keeps the config file hierarchy (`global` / `deliver`) so
    readers use `global.commit.skill` and `deliver.commit.mode` directly.
    """
    return {
        "meta": {
            "path": settings.get("path", ""),
            "source": settings.get("source", "default"),
            "captured_at": _utc_now_iso(),
        },
        "global": {
            "commit": {
                "skill": list(settings.get("commit_skills") or []),
            },
        },
        "deliver": {
            "commit": {
                "mode": settings.get("commit_mode", "default"),
            },
        },
    }


def snapshot_meta(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    meta = snapshot.get("meta") if isinstance(snapshot, dict) else None
    return meta if isinstance(meta, dict) else {}


def snapshot_commit_skills(snapshot: Dict[str, Any]) -> List[str]:
    try:
        value = snapshot["global"]["commit"]["skill"]
    except (KeyError, TypeError):
        return []
    return _parse_commit_skills(value, "配置快照 global.commit.skill")


def snapshot_deliver_mode(snapshot: Dict[str, Any]) -> str:
    try:
        mode = str(snapshot["deliver"]["commit"]["mode"] or "default").strip().lower()
    except (KeyError, TypeError):
        return "default"
    return mode


def validate_config_snapshot(snapshot: Any, label: str = "配置快照") -> None:
    if not isinstance(snapshot, dict):
        die(f"{label} 必须是映射对象")
    try:
        commit = snapshot["global"]["commit"]
        deliver = snapshot["deliver"]["commit"]
    except (KeyError, TypeError):
        die(f"{label} 缺少 global.commit 或 deliver.commit")
    if not isinstance(commit, dict) or not isinstance(deliver, dict):
        die(f"{label} 的 global.commit / deliver.commit 必须是映射")
    if "skill" not in commit:
        die(f"{label} 缺少 global.commit.skill")
    if "mode" not in deliver:
        die(f"{label} 缺少 deliver.commit.mode")
    _parse_commit_skills(commit.get("skill"), f"{label} global.commit.skill")
    mode = str(deliver.get("mode") or "default").strip().lower()
    if mode not in DELIVER_COMMIT_MODES:
        die(
            f"{label} 的 deliver.commit.mode={mode!r} 非法"
            f"（应为 {'/'.join(DELIVER_COMMIT_MODES)}）"
        )


def ensure_batch_config(
    manifest: Dict[str, Any],
    manifest_path: Path,
    workspace: Path,
    explicit: str = "",
    persist: bool = True,
) -> Dict[str, Any]:
    """Return the frozen config snapshot, migrating old manifests once."""
    batch = manifest.setdefault("batch", {})
    snapshot = batch.get("config")
    if snapshot:
        validate_config_snapshot(snapshot)
        return snapshot

    settings = load_deliver_settings(
        workspace,
        explicit,
        root=manifest_config_root(manifest),
    )
    snapshot = capture_deliver_settings(settings)
    batch["config"] = snapshot
    if persist:
        save_manifest(manifest_path, manifest)
        print(
            "→ manifest 缺少配置快照，已按当前 config 固化；"
            "此后本 batch 以快照为准"
        )
    return snapshot


def _config_requirement_lines(
    path: str,
    source: str,
    captured_at: str,
    commit_skills: List[str],
    commit_mode: str,
) -> List[str]:
    lines = [f"配置文件: {path or '(未配置，使用默认值)'}"]
    lines.append(f"配置来源: {source or 'default'}")
    if captured_at:
        lines.append(f"固化时间: {captured_at}")
    if commit_skills:
        lines.append(
            "global.commit.skill: "
            + ", ".join(commit_skills)
            + "（任务 worktree 内开发/修复提交与交付提交信息均须遵循）"
        )
    else:
        lines.append("global.commit.skill: (未配置)")
    lines.append(f"deliver.commit.mode: {commit_mode}")
    if commit_skills:
        lines.append(
            "写入任务 worktree 提交前加载并遵循 skill；生成交付提交信息时同样必须遵循"
        )
    if commit_mode == "single":
        lines.append(
            "single 模式：先生成 commit message（如配置了 skill 必须遵循），"
            "再用 --message-file <path> 传入（--continue 会复用已归档的 message）"
        )
    else:
        lines.append(
            "default 模式：保留 batch 分支提交（优先 ff，无法快进时单次 merge commit），"
            "需要 merge commit 时提交信息同样遵循 skill 配置（如有）"
        )
    return lines


def deliver_requirement_lines(settings: Dict[str, Any]) -> List[str]:
    """Human/agent-readable commit and deliver requirements from config.yaml."""
    return _config_requirement_lines(
        settings.get("path", ""),
        settings.get("source", "default"),
        "",
        list(settings.get("commit_skills") or []),
        str(settings.get("commit_mode") or "default"),
    )


def batch_config_lines(snapshot: Dict[str, Any]) -> List[str]:
    """Human/agent-readable frozen requirements from manifest.batch.config."""
    meta = snapshot_meta(snapshot)
    return _config_requirement_lines(
        str(meta.get("path") or ""),
        str(meta.get("source") or "default"),
        str(meta.get("captured_at") or ""),
        snapshot_commit_skills(snapshot),
        snapshot_deliver_mode(snapshot),
    )
