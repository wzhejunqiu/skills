#!/usr/bin/env python3
"""Shared helpers for git-worktree-parallel-prs state-machine scripts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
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
    "published",
    "changes_requested",
    "approved",
    "integrating",
    "merged",
    "blocked",
    "cancelled",
)

ROOT_REPO_ID = "_root"
PARALLEL_HOME = ".parallel-pr-worktree"
REVIEW_ROUND_ALERT = 10

SEVERITIES = ("blocker", "major", "minor", "nit")
ACCEPTANCE_STATUS_RE = re.compile(
    r"[:：]\s*(not\s+met|未满足|未达成|met|已满足|达成)", re.IGNORECASE
)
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

ILLEGAL_DIR_CHARS = re.compile(r'[/\\:*?"<>|\x00]')
ILLEGAL_REPO_ID = re.compile(r'[^\w.-]')
ID_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REVIEW_PART_NAME_RE = re.compile(r"^R(\d+)-review-part(\d+)\.md$")
BAD_BRANCH_CHARS = re.compile(r'[\x00-\x20~^:?*\[\\]')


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


def run_gh(
    args: List[str],
    cwd: Optional[Path] = None,
    check: bool = True,
    capture: bool = True,
) -> subprocess.CompletedProcess:
    if shutil.which("gh") is None:
        die(
            "未找到 gh（GitHub CLI）",
            next_cmds=[
                "brew install gh  # 或其他平台安装方式见 reference.md",
                "gh auth login",
            ],
        )
    result = subprocess.run(
        ["gh", *args],
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=capture,
        check=False,
    )
    if check and result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        die(f"gh {' '.join(args)} 失败: {err}")
    return result


def gh_out(args: List[str], cwd: Optional[Path] = None) -> str:
    return run_gh(args, cwd=cwd).stdout.strip()


def ensure_repo(repo: Path) -> Path:
    repo = repo.expanduser().resolve()
    if not repo.exists():
        die(f"路径不存在: {repo}")
    r = run_git(["rev-parse", "--show-toplevel"], cwd=repo, check=False)
    if r.returncode != 0:
        die(f"不是 git 仓库: {repo}")
    top = Path((r.stdout or "").strip()).resolve()
    if not top.is_dir():
        die(f"不是 git 仓库: {repo}")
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


def validate_id(value: str, label: str, allow_slash: bool = False) -> str:
    """Validate manifest-owned ids (batch id / task id) used in paths.

    Only alnum-led segments of [A-Za-z0-9._-] are accepted; batch ids may use
    '/' as a hierarchy separator. This keeps ids from escaping their meta dir.
    """
    v = (value or "").strip()
    if not v:
        die(f"{label} 不能为空")
    if "\\" in v or "\x00" in v:
        die(f"{label} 含非法字符: {value!r}")
    if not allow_slash and "/" in v:
        die(f"{label} 不允许包含 '/': {v}")
    for seg in v.split("/"):
        if not ID_SEGMENT_RE.match(seg):
            die(
                f"{label} 含非法片段 {seg!r}（{v}）："
                "每段须以字母或数字开头，仅含 [A-Za-z0-9._-]"
            )
    return v


def sanitize_repo_id(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        return ROOT_REPO_ID
    name = ILLEGAL_REPO_ID.sub("-", raw).strip("-")
    if not name or name in (".", ".."):
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        return f"repo-{digest}"
    return name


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
    """Find git tops: workspace itself (if git) + immediate child dirs that are git tops."""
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
        # Only accept repos whose toplevel is exactly this child (not a parent)
        if top != child.resolve():
            continue
        add(sanitize_repo_id(child.name), top)

    return [{"id": rid, "path": str(path)} for rid, path in found]


def project_name_normalized(path: Path) -> str:
    """Readable basename slug + full-path hash, so distinct paths cannot collide.

    `/a/b-c` and `/a/b/c` previously both normalized to `a-b-c`, which made two
    unrelated workspaces share one parallel root.
    """
    resolved = path.resolve()
    digest = hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:8]
    name = ILLEGAL_DIR_CHARS.sub("-", (resolved.name or "").strip()).strip("-")
    return f"{name[:40] or 'root'}-{digest}"


def project_name_normalized_legacy(path: Path) -> str:
    """Pre-hash layout (full path with separators replaced); old manifests only."""
    abs_path = str(path.resolve())
    if abs_path.startswith("/"):
        abs_path = abs_path[1:]
    abs_path = abs_path.strip()
    name = ILLEGAL_DIR_CHARS.sub("-", abs_path)
    name = name.strip("-")
    if not name:
        die(f"无法规范化路径: {path}")
    return name


def _parallel_root(path: Path) -> Path:
    return Path.home() / PARALLEL_HOME / project_name_normalized(path)


def _parallel_root_legacy(path: Path) -> Path:
    return Path.home() / PARALLEL_HOME / project_name_normalized_legacy(path)


def parallel_root(repo: Path) -> Path:
    """v1: parallel root keyed by repo path (same layout as v2 today)."""
    return _parallel_root(repo)


def parallel_root_legacy(repo: Path) -> Path:
    return _parallel_root_legacy(repo)


def parallel_root_ws(workspace: Path) -> Path:
    """v2: parallel root keyed by workspace path."""
    return _parallel_root(workspace)


def parallel_root_ws_legacy(workspace: Path) -> Path:
    return _parallel_root_legacy(workspace)


def branch_dashes(branch: str) -> str:
    """Legacy batch id dir name (no hash); kept so old manifests stay locatable."""
    return branch.replace("/", "-")


def branch_dir_name(branch: str) -> str:
    """Worktree/meta dir name: readable prefix + short hash to avoid collisions."""
    safe = branch.replace("/", "-").strip("-")[:60].strip("-") or "branch"
    digest = hashlib.sha1(branch.encode("utf-8")).hexdigest()[:8]
    return f"{safe}-{digest}"


def worktree_path(repo: Path, branch: str) -> Path:
    """v1 worktree path."""
    return parallel_root(repo) / branch_dir_name(branch)


def worktree_path_ws(workspace: Path, repo_id: str, branch: str) -> Path:
    """v2 worktree path under workspace umbrella."""
    return (
        parallel_root_ws(workspace)
        / "repos"
        / sanitize_repo_id(repo_id)
        / branch_dir_name(branch)
    )


def batch_meta_dir(repo: Path, batch_id: str) -> Path:
    """Legacy location (v1 and pre-hash v2 share this layout)."""
    return parallel_root_legacy(repo) / "batches" / branch_dashes(batch_id)


def batch_meta_dir_ws(workspace: Path, batch_id: str) -> Path:
    """Current layout: hashed workspace root + hashed batch id (no collisions)."""
    return parallel_root_ws(workspace) / "batches" / branch_dir_name(batch_id)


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


def normalize_base_name(base: str) -> str:
    """Strip a leading origin/ so the value is usable as a GitHub PR base."""
    b = (base or "").strip()
    while b.startswith("origin/"):
        b = b[len("origin/") :]
    return b


def resolve_base_ref(
    repo: Path, base: str, fetch: bool = True, soft: bool = False
) -> Optional[str]:
    """Return a usable ref for base, preferring the local ref.

    Local first keeps the current branch tip (including unpushed commits);
    origin/<base> is the fallback for branches that only exist remotely. Fetch
    is best-effort; with fetch=False no network access is attempted at all.
    With soft=True returns None instead of exiting when the base is missing.
    """
    logical = normalize_base_name(base)
    if not logical or logical == "HEAD":
        if soft:
            return None
        die(
            "合入分支未确定；请显式传 --base / --repo-base 或 task_update --base",
            next_cmds=[
                "batch_init 省略 --base 时取各仓当前分支，不自动猜 main/develop/master",
            ],
        )
    candidates = [logical, f"origin/{logical}"]
    if fetch:
        run_git(["fetch", "origin"], cwd=repo, check=False)
    for c in candidates:
        if ref_exists(repo, c):
            return c
    if soft:
        return None
    die(
        f"起点不存在: {logical}（仓库 {repo}，已试 {', '.join(candidates)}）",
        next_cmds=[
            "git fetch origin",
            f"显式传本地或远程 ref：--base <ref>（batch_init 省略时取各仓当前分支，不自动猜 develop/master）",
        ],
    )
    return None  # unreachable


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
    """Return ('workspace'|'repo', path)."""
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
    """Locate manifest: v2 under workspace meta; v1 under repo meta.

    When only --repo is given, try v1 path first, then v2 path with workspace=repo
    (single-repo umbrella).
    """
    if workspace is not None and repo is not None:
        die("find_manifest: workspace 与 repo 互斥")
    if workspace is None and repo is None:
        die("find_manifest: 需要 workspace 或 repo")
    batch_id = validate_id(batch_id, "--batch", allow_slash=True)

    raw_candidates: List[Path] = []
    if workspace is not None:
        raw_candidates.append(batch_meta_dir_ws(workspace, batch_id) / "manifest.json")
        raw_candidates.append(batch_meta_dir_ws_legacy(workspace, batch_id) / "manifest.json")
    else:
        assert repo is not None
        raw_candidates.append(batch_meta_dir_ws(repo, batch_id) / "manifest.json")
        raw_candidates.append(batch_meta_dir(repo, batch_id) / "manifest.json")
        raw_candidates.append(batch_meta_dir_ws_legacy(repo, batch_id) / "manifest.json")

    # Current and legacy layouts may coincide for single-repo anchors; dedupe.
    candidates: List[Path] = []
    seen_paths: set[str] = set()
    for path in raw_candidates:
        key = str(path)
        if key not in seen_paths:
            seen_paths.add(key)
            candidates.append(path)

    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            die(f"manifest 无法解析: {path}: {e}")
        if not isinstance(data, dict):
            die(f"manifest 根必须是对象: {path}")
        batch_meta = data.get("batch") or {}
        if not isinstance(batch_meta, dict):
            batch_meta = {}
        existing_id = str(batch_meta.get("id") or "")
        if existing_id and existing_id != batch_id:
            die(
                f"batch id 映射冲突: {batch_id} 与已有 {existing_id} 指向同一目录 "
                f"{path.parent}；请改用其它 batch id（'/' 会被替换为 '-'）"
            )
        return path

    hint = workspace if workspace is not None else repo
    die(
        f"找不到 manifest（已试 {', '.join(str(c) for c in candidates)}）",
        next_cmds=[
            f'python3 .../batch_init.py --workspace "{hint}" --batch "{batch_id}"',
            f'python3 .../batch_init.py --repo "{hint}" --batch "{batch_id}"',
        ],
    )
    raise AssertionError("unreachable")


def find_manifest_from_args(args: Any, batch_id: str) -> Tuple[Path, str, Path]:
    """Return (mpath, kind, anchor) where kind is workspace|repo."""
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


def default_base_for_repo(manifest: Dict[str, Any], repo_id: str = "") -> str:
    """Return the merge target for a repo: repos[].base, then batch.base.

    Never falls back to main/develop/master. An empty result means the caller
    must ask the user (or require an explicit --base).
    """
    batch_base = normalize_base_name(manifest.get("batch", {}).get("base") or "")
    if is_v2(manifest) and repo_id:
        entry = get_repo_entry(manifest, repo_id)
        base = normalize_base_name(entry.get("base") or batch_base)
        if base:
            return base
        path = Path(entry["path"])
        if path.is_dir():
            branch = normalize_base_name(current_branch(path))
            if branch and branch != "HEAD":
                return branch
    return batch_base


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


def task_worktree_path(manifest: Dict[str, Any], task: Dict[str, Any]) -> Path:
    if task.get("worktree"):
        return Path(task["worktree"])
    branch = task["branch"]
    # Use the manifest's own parallel root so legacy-layout manifests keep working.
    root = task_parallel_root(manifest, task)
    if is_v2(manifest):
        return root / "repos" / sanitize_repo_id(task_repo_id(manifest, task)) / branch_dir_name(branch)
    return root / branch_dir_name(branch)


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
    """A dependency is satisfied when merged; cancelled deps do not block forever."""
    by_id = {t["id"]: t for t in manifest.get("tasks", [])}
    for dep in task.get("depends_on") or []:
        d = by_id.get(dep)
        if not d or d.get("status") not in ("merged", "cancelled"):
            return False
    return True


WINDOW_PENDING_STATUSES = ("planned", "ready", "developing", "done_dev")
WINDOW_SETTLED_STATUSES = (
    "published",
    "changes_requested",
    "approved",
    "integrating",
    "merged",
    "blocked",
    "cancelled",
)


def review_window_state(
    manifest: Dict[str, Any], exclude_task_id: str = ""
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Split unfinished tasks into this review window's blockers and the next window.

    `developing` / `done_dev` always belong to the current window. A `planned` / `ready`
    task whose depends_on are not all merged/cancelled is scheduled for a later window
    and must not block the current one.
    """
    blocking: List[Dict[str, Any]] = []
    deferred: List[Dict[str, Any]] = []
    for task in manifest.get("tasks", []):
        if task.get("id") == exclude_task_id:
            continue
        status = task.get("status")
        if status in WINDOW_SETTLED_STATUSES:
            continue
        if status not in WINDOW_PENDING_STATUSES:
            continue
        if status in ("planned", "ready") and not deps_merged(manifest, task):
            deferred.append(task)
            continue
        blocking.append(task)
    return blocking, deferred


def validate_task_deps(tasks: List[Dict[str, Any]]) -> None:
    by_id = {t["id"]: t for t in tasks}
    for t in tasks:
        seen: set[str] = set()
        for dep in t.get("depends_on") or []:
            if dep == t["id"]:
                die(f"任务不能依赖自己: {t['id']}")
            if dep not in by_id:
                die(f"任务 {t['id']} 依赖不存在: {dep}")
            if dep in seen:
                die(f"任务 {t['id']} 重复依赖: {dep}")
            seen.add(dep)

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


def assert_acyclic(tasks: List[Dict[str, Any]]) -> None:
    validate_task_deps(tasks)


def same_repo_deps_for_stack(
    manifest: Dict[str, Any], task: Dict[str, Any], parent: Dict[str, Any]
) -> bool:
    return task_repo_id(manifest, task) == task_repo_id(manifest, parent)


def meta_dir_for_manifest(manifest: Dict[str, Any]) -> Path:
    """Resolve the meta dir in the manifest's own layout (current or legacy).

    A stored `batch.meta_dir` is trusted only when it matches one of the layouts
    derivable from the current anchor; otherwise fall back to the on-disk manifest.
    """
    batch_id = manifest["batch"]["id"]
    if is_v2(manifest):
        ws = ensure_workspace(Path(manifest["workspace"]))
        candidates = [
            batch_meta_dir_ws(ws, batch_id),
            batch_meta_dir_ws_legacy(ws, batch_id),
        ]
    else:
        repo = ensure_repo(Path(manifest["repo"]))
        candidates = [
            batch_meta_dir(repo, batch_id),
            batch_meta_dir_ws_legacy(repo, batch_id),
            batch_meta_dir_ws(repo, batch_id),
        ]
    stored = (manifest["batch"].get("meta_dir") or "").strip()
    if stored:
        stored_path = Path(stored).resolve()
        for candidate in candidates:
            if stored_path == candidate.resolve():
                return candidate
    for candidate in candidates:
        if (candidate / "manifest.json").is_file():
            return candidate
    return candidates[0]


def history_dir(manifest: Dict[str, Any], task_id: str) -> Path:
    d = meta_dir_for_manifest(manifest) / "history" / task_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def extract_finding_ids(text: str, round_n: int) -> List[str]:
    """Find `### R<n>-<k>` or `### R<n>-p<part>-<k>` headings.

    A short title may follow `:` or `：`.
    """
    pattern = re.compile(
        rf"^###\s+(R{round_n}-(?:p\d+-)?\d+)(?:\s*[:：]\s*.*)?\s*$",
        re.MULTILINE,
    )
    return pattern.findall(text)


def finding_block(text: str, fid: str) -> str:
    """Return the body of one finding, stopping at the next ##/### heading."""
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
    """Return the content under a level-2 heading, without the heading itself."""
    m = re.search(rf"(?im)^##\s+{re.escape(heading)}\s*$", text)
    if not m:
        return ""
    rest = text[m.end() :]
    nxt = re.search(r"(?m)^##\s+\S", rest)
    return rest[: nxt.start()].strip() if nxt else rest.strip()


def parse_part_number(text: str) -> Optional[int]:
    """Parse `- Part: <k>/<n>` from a parallel review part document."""
    m = re.search(r"(?im)^-\s*Part:\s*(\d+)(?:\s*/\s*\d+)?\s*$", text)
    return int(m.group(1)) if m else None


def review_part_path(meta_dir: Path, round_n: int, part_no: int) -> Path:
    """Fixed path for a parallel review part document."""
    return meta_dir / "review" / f"R{round_n}-review-part{part_no}.md"


def field_value(block: str, name: str) -> str:
    m = re.search(rf"(?im)^-\s*{re.escape(name)}:\s*(.*)$", block)
    return m.group(1).strip() if m else ""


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


def line_not_met(line: str) -> bool:
    """True only when an acceptance checkbox line carries a not-met status."""
    line = (line or "").strip()
    if not re.match(r"^-\s*\[[ xX]\]\s*\S", line):
        return False
    m = ACCEPTANCE_STATUS_RE.search(line)
    if not m:
        return False
    return m.group(1).lower().replace(" ", "") in ("notmet", "未满足", "未达成")


def acceptance_not_met(text: str) -> bool:
    block = section_block(text, "Acceptance check")
    return any(line_not_met(line) for line in block.splitlines())


def validate_acceptance_coverage(text: str, task_acceptance: List[str]) -> None:
    """Every task acceptance item must be visible in the review acceptance table."""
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


def validate_fix_skeleton(
    text: str, round_n: int, expected_ids: List[str]
) -> List[str]:
    """Validate Fix document against the review's finding IDs and status fields."""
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
                errors.append(
                    f"{fid} Status={status} 必须有 Note（理由/owner/deadline）"
                )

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
    # Write to a temp file and rename so readers never observe partial content.
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(dest)
    finally:
        if tmp.exists():
            tmp.unlink()


def dirty_paths(cwd: Path, limit: int = 8) -> List[str]:
    """Porcelain status lines (untracked included), for actionable error messages."""
    out = git_out(["status", "--porcelain"], cwd=cwd)
    lines = [line for line in out.splitlines() if line.strip()]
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
        ["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=cwd, check=False
    )
    return r.returncode == 0


def registered_worktrees(repo: Path) -> List[Path]:
    out = git_out(["worktree", "list", "--porcelain"], cwd=repo)
    return [
        Path(line[len("worktree ") :]).resolve()
        for line in out.splitlines()
        if line.startswith("worktree ")
    ]


def worktree_registered(repo: Path, wt: Path) -> bool:
    return wt.resolve() in registered_worktrees(repo)


def ensure_worktree_branch(path: Path, branch: str, what: str = "worktree") -> str:
    if not str(path) or not path.is_dir():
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


def task_parallel_root(manifest: Dict[str, Any], task: Dict[str, Any]) -> Path:
    # meta dir = <root>/batches/<batch-id>; worktrees live under the same root.
    return meta_dir_for_manifest(manifest).parent.parent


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
    """Parse --repos as JSON list of ids or paths."""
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
    return out


def select_repos_from_discover(
    discovered: List[Dict[str, str]], selectors: List[str]
) -> List[Dict[str, str]]:
    """Map selectors (id or path) to discovered entries; must be subset."""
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


CONFIG_FILE_NAMES = ("config.yaml", "config.yml")
MERGE_MODES = ("ask", "auto")
MERGE_METHODS = ("squash", "merge")
CONFIG_TOP_LEVEL_KEYS = ("global",)
CONFIG_GLOBAL_KEYS = ("commit", "merge")
CONFIG_COMMIT_KEYS = ("skill", "skills")
CONFIG_MERGE_KEYS = ("mode", "method")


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
    """Workspace (v2) or repo (v1) used to locate per-project config."""
    if is_v2(manifest):
        return ensure_workspace(Path(manifest["workspace"]))
    return ensure_repo(Path(manifest["repo"]))


def manifest_config_root(manifest: Dict[str, Any]) -> Path:
    """Parallel root that owns config.yaml for this manifest."""
    if is_v2(manifest):
        return parallel_root_ws(ensure_workspace(Path(manifest["workspace"])))
    return parallel_root(ensure_repo(Path(manifest["repo"])))


def _parse_commit_skills(value: Any, label: str) -> List[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        skills: List[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                die(f"{label} 列表元素必须是非空字符串")
            skills.append(item.strip())
        return skills
    if value:
        die(f"{label} 必须是字符串或字符串数组")
    return []


def _config_error_keys(path: Optional[Path], scope: str, keys: List[str]) -> None:
    if scope == "global":
        allowed = "global 只支持 commit/merge"
    else:
        allowed = f"{scope} 只支持 " + "/".join(
            CONFIG_COMMIT_KEYS if scope == "global.commit" else CONFIG_MERGE_KEYS
        )
    die(
        f"config.yaml 的 {scope} 含不支持的字段: {', '.join(keys)}",
        next_cmds=[
            f"修改 {path or 'config.yaml'}：{allowed}",
            "参考本 skill 的 config.example.yaml",
        ],
    )


def load_config_settings(
    workspace: Path,
    explicit: str = "",
    root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read global commit and merge settings from <parallel-root>/config.yaml."""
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

    unknown_top = sorted(set(raw) - set(CONFIG_TOP_LEVEL_KEYS))
    if unknown_top:
        next_cmds = [
            "本 skill 的 config.yaml 只支持 global 层级（与 local-worktree-orchestrator 不同）",
            "参考本 skill 的 config.example.yaml",
        ]
        if "deliver" in unknown_top:
            next_cmds.insert(
                0,
                "deliver.commit.mode 已迁移为 global.merge.method（squash|merge）",
            )
        die(
            f"config.yaml 含不支持的顶层字段: {', '.join(unknown_top)}",
            next_cmds=next_cmds,
        )

    global_cfg = raw.get("global") or {}
    if not isinstance(global_cfg, dict):
        die(f"config.yaml 的 global 必须是映射: {path}")
    unknown_global = sorted(set(global_cfg) - set(CONFIG_GLOBAL_KEYS))
    if unknown_global:
        _config_error_keys(path, "global", unknown_global)

    commit_cfg = global_cfg.get("commit") or {}
    if not isinstance(commit_cfg, dict):
        die(f"config.yaml 的 global.commit 必须是映射: {path}")
    if "prompt" in commit_cfg:
        die(
            "global.commit.prompt 不受支持，请改用 global.commit.skill",
            next_cmds=["删除 global.commit.prompt，改用 global.commit.skill 指定提交信息规范"],
        )
    unknown_commit = sorted(set(commit_cfg) - set(CONFIG_COMMIT_KEYS))
    if unknown_commit:
        _config_error_keys(path, "global.commit", unknown_commit)
    commit_skills = _parse_commit_skills(
        commit_cfg.get("skill", commit_cfg.get("skills")),
        "global.commit.skill",
    )

    merge_cfg = global_cfg.get("merge") or {}
    if not isinstance(merge_cfg, dict):
        die(f"config.yaml 的 global.merge 必须是映射: {path}")
    unknown_merge = sorted(set(merge_cfg) - set(CONFIG_MERGE_KEYS))
    if unknown_merge:
        _config_error_keys(path, "global.merge", unknown_merge)

    mode = str(merge_cfg.get("mode") if merge_cfg.get("mode") is not None else "ask")
    mode = mode.strip().lower()
    if mode not in MERGE_MODES:
        die(
            f"非法 global.merge.mode={mode!r}（应为 {'/'.join(MERGE_MODES)}）",
            next_cmds=[f"修改 {path or 'config.yaml'} 中的 global.merge.mode"],
        )

    method = str(
        merge_cfg.get("method") if merge_cfg.get("method") is not None else "squash"
    )
    method = method.strip().lower()
    if method == "rebase":
        die(
            "global.merge.method 不支持 rebase；配置只允许 squash|merge",
            next_cmds=["rebase 仅可通过 pr_merge --method 单次使用"],
        )
    if method not in MERGE_METHODS:
        die(
            f"非法 global.merge.method={method!r}（应为 {'/'.join(MERGE_METHODS)}）",
            next_cmds=[f"修改 {path or 'config.yaml'} 中的 global.merge.method"],
        )

    return {
        "path": str(path) if path is not None else "",
        "source": source,
        "commit_skills": commit_skills,
        "merge_mode": mode,
        "merge_method": method,
        "raw": {"global": global_cfg},
    }


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def capture_config_snapshot(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Freeze config.yaml requirements into a manifest snapshot (global only)."""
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
            "merge": {
                "mode": settings.get("merge_mode", "ask"),
                "method": settings.get("merge_method", "squash"),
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


def snapshot_merge_mode(snapshot: Dict[str, Any]) -> str:
    try:
        mode = str(snapshot["global"]["merge"]["mode"] or "ask").strip().lower()
    except (KeyError, TypeError):
        return "ask"
    return mode


def snapshot_merge_method(snapshot: Dict[str, Any]) -> str:
    try:
        method = str(snapshot["global"]["merge"]["method"] or "squash").strip().lower()
    except (KeyError, TypeError):
        return "squash"
    return method


def validate_config_snapshot(snapshot: Any, label: str = "配置快照") -> None:
    if not isinstance(snapshot, dict):
        die(f"{label} 必须是映射对象")
    try:
        commit = snapshot["global"]["commit"]
        merge = snapshot["global"]["merge"]
    except (KeyError, TypeError):
        die(f"{label} 缺少 global.commit 或 global.merge")
    if not isinstance(commit, dict) or not isinstance(merge, dict):
        die(f"{label} 的 global.commit / global.merge 必须是映射")
    if "skill" not in commit:
        die(f"{label} 缺少 global.commit.skill")
    if "mode" not in merge:
        die(f"{label} 缺少 global.merge.mode")
    if "method" not in merge:
        die(f"{label} 缺少 global.merge.method")
    _parse_commit_skills(commit.get("skill"), f"{label} global.commit.skill")
    mode = str(merge.get("mode") or "ask").strip().lower()
    if mode not in MERGE_MODES:
        die(
            f"{label} 的 global.merge.mode={mode!r} 非法"
            f"（应为 {'/'.join(MERGE_MODES)}）"
        )
    method = str(merge.get("method") or "squash").strip().lower()
    if method not in MERGE_METHODS:
        die(
            f"{label} 的 global.merge.method={method!r} 非法"
            f"（应为 {'/'.join(MERGE_METHODS)}）"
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

    settings = load_config_settings(
        workspace,
        explicit,
        root=manifest_config_root(manifest),
    )
    snapshot = capture_config_snapshot(settings)
    batch["config"] = snapshot
    if persist:
        save_manifest(manifest_path, manifest)
        print("→ manifest 缺少配置快照，已按当前 config 固化；此后本 batch 以快照为准")
    return snapshot


def _config_requirement_lines(
    path: str,
    source: str,
    captured_at: str,
    commit_skills: List[str],
    merge_mode: str,
    merge_method: str,
) -> List[str]:
    lines = [f"配置文件: {path or '(未配置，使用默认值)'}"]
    lines.append(f"配置来源: {source or 'default'}")
    if captured_at:
        lines.append(f"固化时间: {captured_at}")
    if commit_skills:
        lines.append(
            "global.commit.skill: "
            + ", ".join(commit_skills)
            + "（任务 worktree 内开发/修复提交信息须遵循）"
        )
    else:
        lines.append("global.commit.skill: (未配置)")
    lines.append(f"global.merge.mode: {merge_mode}")
    if merge_mode == "auto":
        lines.append(
            f"global.merge.method: {merge_method}（mode=auto 时的 pr_merge 缺省值）"
        )
    else:
        lines.append(
            f"global.merge.method: {merge_method}（mode=ask 时不生效，由主代理决定）"
        )
    if commit_skills:
        lines.append("写入任务 worktree 提交前加载并遵循对应 skill")
    if merge_mode == "auto":
        lines.append(
            "mode=auto：审核通过后主代理可直接 pr_merge，不必逐次向用户确认；"
            "仍须汇报 PR、改动摘要与 checks"
        )
        lines.append(
            f"method={merge_method}：pr_merge 缺省使用 gh pr merge --{merge_method}"
            "（可用 --method 单次覆盖）"
        )
    else:
        lines.append(
            "mode=ask：合入前必须向用户确认 PR、改动摘要与 checks；"
            "合入方式由主代理按改动自行决定"
        )
        lines.append(
            "method：ask 模式下配置不生效；pr_merge 未传 --method 时沿用上次尝试或回退 squash"
        )
    return lines


def config_requirement_lines(settings: Dict[str, Any]) -> List[str]:
    """Human/agent-readable commit and merge requirements from config.yaml."""
    return _config_requirement_lines(
        settings.get("path", ""),
        settings.get("source", "default"),
        "",
        list(settings.get("commit_skills") or []),
        str(settings.get("merge_mode") or "ask"),
        str(settings.get("merge_method") or "squash"),
    )


def batch_config_lines(snapshot: Dict[str, Any]) -> List[str]:
    """Human/agent-readable frozen requirements from manifest.batch.config."""
    meta = snapshot_meta(snapshot)
    return _config_requirement_lines(
        str(meta.get("path") or ""),
        str(meta.get("source") or "default"),
        str(meta.get("captured_at") or ""),
        snapshot_commit_skills(snapshot),
        snapshot_merge_mode(snapshot),
        snapshot_merge_method(snapshot),
    )
