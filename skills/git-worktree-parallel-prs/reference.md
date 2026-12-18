# git-worktree-parallel-prs 参考

编排以 [SKILL.md](SKILL.md) 为准；本文收纳环境、gh、隔离与排错。Review / Fix 产出规范见 [review-format.md](review-format.md) 与 [fix-format.md](fix-format.md)。

同一 batch 按**依赖窗口**推进：本期可开发任务（`depends_on` 已全部 `merged`/`cancelled`，或无依赖）先统一开发到 `done_dev`、发布到 `published`，再统一审核；窗口未完成时 `task_review` 会拒绝提前审核单个任务。依赖未满足的任务属于下一窗口，不阻塞本轮。

## Workspace umbrella（多仓）

- 工作区根 = 会话给出的当前工作目录；传 `--workspace`。
- **workspace 必须是 git toplevel 或包含独立一级子仓的 umbrella**；在 monorepo 子目录（如 `packages/foo`）启动会发现 0 个仓库，请改传仓库根或 `--repo`。
- `workspace_discover.py`：根若是 git toplevel → `_root`；仅扫描**一级**子目录中的独立 git toplevel；无 `.git` 忽略；不递归。
- `batch_init --repos '["api","web"]'` 必须是 discover 子集；多仓未传 `--repos` 会报错。
- `batch_init` 会**逐仓**解析合入分支：省略 `--base` 时取该仓当前分支，作用于所有纳入仓；`--repo-base` 可按仓覆盖。
- 合入分支不要求是主干；任务开发分支从合入分支创建，PR 最终合回同一分支。
- 当前分支无法确定（detached HEAD）或用户要求统一分支但未给出时，先向用户确认，禁止猜 `main` / `develop` / `master`；多仓当前分支不同时按各仓分别记录。
- 任务必须 `--repo-id`；git/gh 操作在该仓 cwd；stacked 起点仅同仓。
- `--base` 统一存分支名（自动去掉 `origin/`）；带 `/` 的分支（`release/v1`）会同时尝试本地 ref 与 `origin/release/v1`（本地优先）。合入分支必须在远端存在才能开 PR，本地未推送分支请先 push。
- batch id 中的 `/` 会替换为 `-`（如 `batch/auth` → `batches/batch-auth`）；不要同时使用 `batch/a-b` 与 `batch/a/b` 这类映射冲突的 id，脚本会拒绝映射冲突。
- 与 `--repo` 互斥；仅 `--repo` 时内部写成 workspace=该仓的 v2。
- v1 manifest（顶层 `repo`）仍可通过 `--repo` 定位继续跑；缺 `base` 的旧 manifest 需先用 `task_update.py --base` 补齐（不再默认 `main`）。
- 旧的无 hash 目录布局（平行根与 `batches/<batch-id>` 均无 hash）同样会被自动发现，其 worktree/history 继续留在原平行根下。

## 项目配置与 manifest 快照

`<平行根>/config.yaml` 按 workspace 隔离，不同项目互不影响；示例见 [config.example.yaml](config.example.yaml)。本 skill **只支持 `global` 层级**（不兼容 local 版的 `deliver` 段）。

```yaml
global:
  commit:
    skill: storage-review        # 可选，字符串或数组；别名 skills
  merge:
    mode: ask                    # ask（默认）| auto
    method: squash               # 仅 mode=auto 时作为缺省；squash | merge
```

- 读取顺序：显式 `--config` > `<平行根>/config.yaml` > `<平行根>/config.yml` > 默认值（`mode=ask`、`method=squash`、无 commit skill）。
- 配置只在**勘察/立项**读取：勘察子代理只读该文件并输出“项目配置要求”，`batch_init` 读取后固化到 `manifest.batch.config`。**立项后一律以快照为准**，再改 config 不影响本 batch；要变更请新建 batch。
- 快照按配置文件层级保存：

```json
"config": {
  "meta": {"path": "<实际路径；默认值为 ''>", "source": "explicit|parallel-root|default", "captured_at": "<ISO8601>"},
  "global": {
    "commit": {"skill": ["..."]},
    "merge": {"mode": "ask", "method": "squash"}
  }
}
```

- `global.commit.skill`：全局提交信息规范，不做代码审核。开发/修复/解冲突新增提交在写 message 前必须加载该 skill；`skills` 为别名。GitHub 侧 squash/merge 提交信息由平台生成，本 skill 不注入。
- `global.merge.mode`：`ask`（默认）合入前必须向用户确认，合入方式由主代理按改动决定（配置 `method` 不生效）；`auto` 授权主代理在 `approved` 后直接 `pr_merge`。`auto` 不跳过审核、依赖闸、状态机、冲突/checks 处理，仍须经 `pr_merge.py` 并汇报 PR/摘要/checks。
- `global.merge.method`：仅在 `mode=auto` 时作为 `pr_merge` 缺省合入方式，优先级 `--method` > 任务上次尝试（`--continue`/重试沿用）> 快照 > `squash`。`mode=ask` 时快照 method 被忽略，由主代理决定并显式传 `--method`（未传时沿用上次尝试或回退 `squash`）。配置只接受 `squash|merge`；`rebase` 仅可经 CLI 单次使用。
- 旧 manifest 没有 `batch.config` 时，首次 `task_start` / `task_finish` / `pr_merge` 会按当前 config 自动补快照并持久化；此后只读快照。
- 出现 `deliver`、`deliver.commit.mode` 或其它未知字段会直接报错并提示迁移，不静默忽略。

## 安装与认证 gh

没有 gh 就安装，不要降级到网页或手写 REST。

```bash
brew install gh                          # macOS / Linuxbrew
winget install --id GitHub.cli           # Windows
scoop install gh
sudo apt install gh                      # Debian/Ubuntu（需先加官方源）
sudo dnf install gh                      # Fedora
```

无包管理器时用官方二进制：https://github.com/cli/cli/releases。**不要用 curl | sh。**

本 skill 的 manifest 锁在 POSIX 用 `fcntl`、Windows 用 `msvcrt`，两端均可运行；路径由 `pathlib` 处理。

```bash
gh --version
gh auth status
gh auth login
gh auth refresh -s repo
gh repo view --json nameWithOwner,defaultBranchRef
```

gh 没有 dry-run。不确定的命令先用只读形式（`gh pr view --json ...`）验证，写操作优先 draft。

## 环境隔离清单

worktree 只隔离 git 跟踪的文件，以下需单独处理：

| 类别 | 说明 | 处理 |
|---|---|---|
| 依赖目录 | `node_modules` / `.venv` / `vendor` 通常被忽略 | 每个目录各装一次；复用包缓存 |
| 本地配置/凭证 | `.env`、`credentials.json` 多被 gitignore | 从主仓库复制；`ln -s` 时注意共用误改 |
| 开发服务器端口 | 默认端口写死会冲突 | 显式换端口（`PORT=` / `--port`） |
| 容器 | compose 工程名默认取目录名 | 固定了 `container_name` 的需改 `-p` 或覆盖文件 |
| 用户级数据目录 | `~/.config` / `XDG_*` 全局共享 | 环境变量指到 worktree 内；否则串行 |
| IDE | 同窗口切换目录会跟错索引 | 每个 worktree 单独开窗口 |

## 一个分支只能被一个 worktree 签出

报错：`fatal: '<branch>' is already checked out at '<path>'`

| 需求 | 处理 |
|---|---|
| 只用那个分支 | `cd` 到报错路径 |
| 只读审查 | `gh pr checkout <n> --detach --worktree <path>` |
| 确实要双签出 | `--force`（清楚两边不会同时写） |

## Stacked PR

- 统一审核窗口按**依赖是否满足**划分：`depends_on` 尚未全部 `merged`/`cancelled` 的 `planned`/`ready` 任务属于下一窗口，不阻塞本轮审核；依赖已满足的任务必须与同窗口其它任务一起先开发、发布，再统一审核。`developing`/`done_dev` 无论依赖状态都属于本轮窗口。上游合入后，解锁的子任务进入下一轮窗口。
- 子任务 `--depends-on` 父任务 id；多个依赖时，`task_start` 仅取**最后一个同仓、且尚未 `merged`/`cancelled` 的依赖**分支作为 stacked 起点，其余依赖只闸合入（跨仓依赖不作起点，`task_start` 会打印提示并回退 base）。依赖已合入时不再作为起点，自动改用本任务 base，避免 squash 合入后重复带入父任务提交。
- `task_publish` / `gh pr create` 的 `--base` 可用父分支名（任务 `base` 字段）。
- `pr_merge` 会校验 PR 实际 `baseRefName` 与任务 `base` 一致：合入前发现不一致会直接报错、任务保持 `approved`（不进 `blocked`）；按下方步骤改 base 后再合。
- 父 PR 合并后，子任务若仍指向父分支会阻塞。调整顺序：
  1. `task_update.py --task <子> --base <合入分支>`（已开始/已发布任务也允许只改 base；approved/blocked 改 base 会作废批准）
  2. `gh pr edit <n> --base <合入分支>`
  3. 必要时本地 `git rebase --onto <合入分支> <父分支> <子分支>` 后 `git push --force-with-lease`
  4. rebase/push 后必须重新走 `task_start → task_finish → task_publish → task_review`，不能直接合入
- **合入顺序**：`pr_merge` 强制父任务先 `merged`（或 `cancelled`）。

### 父 PR 合并后，子任务切回主干

父 PR 合并后子 PR 仍指向父分支会阻塞合入。两种方案，**都不能沿用旧审核结论**：

方案 A（推荐，保留历史，无需强推）：
1. `task_update.py --task <子> --base main`（若子任务为 `approved`，此操作作废 `approved_head` 并回退 `published`；`blocked` 先 `pr_merge --abort`）
2. `gh pr edit <n> --base main`
3. 子代理在**任务 worktree** 内 `git fetch origin && git merge origin/main`，解冲突后提交（merge 保留祖先关系，HEAD 闸门可正常校验）
4. 主代理 `task_start --task <子>` 重开 → `task_finish` → `task_publish` → 重新 `task_review`

方案 B（确需 rebase 时，历史被重写，必须走 fresh + 安全强推）：
1. `task_update.py --task <子> --base main`（同上作废批准）
2. `gh pr edit <n> --base main`
3. 子代理在任务 worktree 内 `git fetch origin && git rebase --onto origin/main <父分支>`，解冲突完成 rebase
4. 主代理 `task_start --task <子> --fresh`（清空全部 HEAD 锚点；普通重开会被 `task_finish` 以「历史被重写」拒绝）
5. `task_finish`（start_head 为空 → 以 `merge-base(HEAD, base)` 为起点，要求分支相对 base 仍有提交）
6. `task_publish --force-with-lease`（普通 push 会被 non-fast-forward 拒绝；lease 在远端被他人推进时仍会失败，禁止裸 `--force`）
7. 重新 `task_review`（轮次递增，历史 review/fix 文件不覆盖）

## task_start 的分支起点与 base 解析

- 默认从任务 `base`（合入分支）新建分支（本地 ref 优先，其次 `origin/<base>`；合入分支可以是任意分支，不限于主干）。
- 同仓 `depends_on`、父分支在本地存在且父任务尚未 `merged`/`cancelled` 时，以父分支 tip 为 stacked 起点；父任务已合入或跨仓依赖不作起点，回退 base（`task_start` 会打印提示）。
- 若任务分支在本地已存在，`task_start` 直接复用其当前位置建 worktree（断点续跑），**不会**重置到 base；需要从头再来时先确认无未推送提交，再 `git branch -D <branch>`。
- `--fresh`：仅用于 rebase/reset/换基改写历史之后。重开时清空 `start_head`/`dev_head`/`reviewed_head`/`approved_head`，`task_finish` 回退到 merge-base 起点，随后必须重新 publish/review；`developing` 状态也可用，`ready` 不需要，`blocked` 先 `pr_merge --abort`。
- `batch_init` 逐仓 `fetch` 后校验合入分支，多仓不会因未 fetch 而误报缺失。
- `task_finish` 的 base 解析**不发起网络 fetch**，只用已有的本地 / remote-tracking ref；报「起点不存在」时先 `git fetch origin` 再重试。

## 任务修改 / 作废

- 未开始（`planned`/`ready`）任务：`task_update.py` 可改 title/scope/acceptance/depends_on/base（被依赖任务需先 `task_add`，任务表按拓扑序给出）。
- 已开始任务的 `base` 也可单独改（用于 stacked 父任务合并后切回 `main`），其它字段仍冻结。**base 真正变化时**：`approved` 任务的 `approved_head` 作废并回退 `published`，必须重开复审；`blocked` 任务同样作废批准，需先 `pr_merge --abort`；有远端 PR 时同步 `gh pr edit <n> --base <目标>`。base 未变（同值重写）不影响批准。
- 放弃任务：`task_cancel.py --task <id> --reason "..."` → `status=cancelled`；不会自动关闭 PR；`batch_cleanup` 时清理其 worktree/分支（`-d` 失败保留分支并警告；未注册、worktree 不干净或 remove 失败只跳过该任务并保留现场，不中断整批清理）。
- 重开任务会让它回到 `developing`，当前审核窗口随之后移；必须先把受影响任务重新 finish + publish 到 `published`，再统一复审。
- 全部任务都 `cancelled` 时，可从任意未完成 phase 直接 `batch_advance --to done`。
- 依赖成环会在 `task_add` / `task_update` / `task_plan` 阶段被拒绝（迭代式 DFS，长依赖链不受递归深度限制）。

## 审查别人的 PR（接手）

```bash
python3 SCRIPTS/task_add.py --workspace <ws> --batch <id> --id T1 --repo-id <id> \
  --acceptance '["..."]' --from-pr <n>
# 立项推进后
python3 SCRIPTS/task_start.py --workspace <ws> --batch <id> --task T1
```

`task_start` 会 `gh pr view` 校验 PR 仍为 OPEN、用 `git fetch origin pull/<n>/head` 拉取真实 head、重建本地分支并（可行时）设置 upstream，**不会**再从 base 新建空分支。fork PR 也走 `pull/<n>/head`。PR 已 `MERGED`/`CLOSED` 会直接拒绝；分支已被主工作区或其他 worktree 签出时也会拒绝并给出路径。fetch 完成后还会比对 `FETCH_HEAD` 与 gh 返回的 `headRefOid`，不一致（拉取期间 PR 被更新）会拒绝并要求重试。

注意：`task_publish` 默认 `git push -u origin <branch>`（历史重写后需显式 `--force-with-lease`）。若接手的是 fork PR，需先配置指向 fork 的 remote 并手动推送，或改用同仓分支重提 PR。

行级评论 gh 无封装时用 API；数值参数用大写 `-F`：

```bash
gh api repos/<owner>/<repo>/pulls/<n>/comments \
  -f body="..." -f commit_id=<sha> -f path=<file> -F line=<n> -f side=RIGHT
```

## 合并后手工清理（若未走 batch_cleanup）

```bash
git -C <repo> worktree remove <path>
git -C <repo> worktree prune
git -C <repo> branch -d <branch>
git -C <repo> fetch --prune
```

先删 worktree，才能删本地分支。`gh pr merge --delete-branch` 在分支仍被 worktree 签出时会失败。`worktree remove --force` 会丢弃未提交改动；使用前必须 `git status` 并让用户确认。

## 常见报错速查

| 报错 / 现象 | 原因 | 处理 |
|---|---|---|
| `统一审核窗口未就绪：同 batch 本轮仍有任务未完成开发/发布` | 本轮窗口还有 `developing`/`done_dev`，或依赖已满足却仍 `planned`/`ready` 的任务 | 先把本轮任务 `task_finish` 到 `done_dev`，再逐个 `task_publish` 到 `published`，之后统一审核；依赖未满足的任务不用等，它们属于下一窗口 |
| `already checked out at` | 分支已被其他 worktree 签出 | 用该路径 / `--detach` / 谨慎 `--force` |
| `is a missing but already registered worktree` | 目录被删，登记残留 | `git worktree prune` |
| `not a git repository` / gitdir 失效 | 目录被移动或软链 | `git worktree repair <path>` |
| `invalid reference: origin/<base>` | 未 fetch 或该 ref 不存在 | `git fetch`；显式 `--base` / `--repo-base` |
| `fatal: '<path>' is not an empty directory` | 目标目录有残留 | 清空或换目录名 |
| `index.lock` 冲突 | 两 worktree 并发 commit | 串行；确认无进程后再删 lock |
| `gh: command not found` | 未安装 | 见上文安装 |
| `HTTP 403` | token 缺 scope | `gh auth refresh -s repo` |
| `no pull requests found for branch` | 未 push 或 head 名不一致 | `git push -u`；`gh pr list --head` |
| `起点不存在: <base>` | 该仓无此合入分支 | 显式 `--base` / `--repo-base <实际合入分支>`（不自动猜） |
| `FAIL 的 finding 编号与本轮 R<n> 不一致` | 审核子代理未拿到本轮 n | 在审核 prompt 传 `n = review_round + 1` |
| `PR #n base=... 与任务 base=... 不一致` | stacked 父任务已合并或 base 被改 | `task_update.py <anchor> --batch <id> --task <id> --base <目标>` + `gh pr edit <n> --base <目标>`；approved 会因此作废批准，需重开复审 |
| `依赖尚未全部 merged/cancelled` | 父任务未合入或被取消前 | 先完成父任务或 `task_cancel.py <anchor> --batch <id> --task <id>` 取消 |
| `分支 ... 已被 worktree 签出` | 接手 PR 时主工作区/其它 worktree 已检出 | 用该路径，或移除旧 worktree 后重试 |
| task_review 拒绝 PASS | notes 含 blocker/major 或验收行标记为 not met/未满足 | 不要传 `--pass`/`--fail`；修正 review 内容，让脚本自动流转 |
| `FAIL 时必须包含至少一条 finding` | FAIL 只写了验收未达标，没有 finding | 把验收缺口本身写成一条 finding（如 `Category: test`） |
| `FAIL 需要至少一条 blocker/major finding` | 只有 minor/nit 且验收全 met 却判 FAIL | 改判 PASS，或补上真实的 blocker/major / not met |
| `归档目标已存在` | 该轮 review/part 已归档 | 归档前有统一预检，不会写一半；确认后加 `--force` 覆盖重跑 |
| `--id 含非法片段` / `--batch 含非法片段` | id 含路径分隔或非法字符 | 只用字母数字开头的 `[A-Za-z0-9._-]`；batch 可用 `/` 分层 |
| `缺少顶层字段 Review` / 未修项未列入 `Unresolved` | Fix 文档缺必填字段或未修项表 | 按 fix-format.md 补 `Review` 与 `## Unresolved` |
| pr_merge 无下一项 | 依赖未 merged/cancelled 或无一 approved | `batch_status` 查依赖与状态 |
| `mergeStateStatus=BEHIND` / blocked | 分支落后合入分支或 checks 未完成 | 等 checks 完成再 `--continue`；须更新分支时在任务 worktree `git merge origin/<base>`（保留历史），或按 Stacked PR 方案 B 走 rebase + `task_start --fresh` + `task_publish --force-with-lease`，之后重审 |
| `历史被重写` / `修复轮 HEAD 不是上轮 review head 的后代` | rebase/reset/换基改写了任务分支 | `task_start --task <id> --fresh` 清空锚点 → finish → `task_publish --force-with-lease` → 重新 review |
| `git push 失败`（non-fast-forward / fetch first） | 历史重写后普通推送被远端拒绝 | 仅在 `task_start --fresh` 之后用 `task_publish --force-with-lease`；否则先检查是否误改了历史 |
| `part 目录为空` | 子代理未写固定路径 | 确认写入 `<meta_dir>/review/R<n>-review-part<k>.md` |
| `part 编号必须连续` | 缺号或重号 | 补审或重新分配连续编号后重跑 |
| `part 编号与文件名不一致` | `- Part:` 与文件名不一致 | 修正为同一 `k` |
| `各 part Base/Head 不一致` | part 审的不是同一 commit | 固定同一 sha 后重新分派 part |
| `主 review 缺少 part finding` | 合并断言失败 | 检查 part 缺失/前缀错误后重跑，不带缺口合并 |
| `并行模式禁止 --notes-file` | 同时传了主 review 与 part 目录 | 只用 `--part-dir`，不要人工汇总 |
| `--pass/--fail 与审核结论不一致` | 主代理预判了结论 | 删掉这两个参数，让脚本自动流转 |
| `batch id 映射冲突` | 两个不同 batch id 映射到同一 `batches/<id>` | 改用其它 batch id；`/` 会被替换为 `-` |
| `review Base=... 与任务合入分支 ... 不一致` | part 写错 Base | 按任务 base 重新分派 part |
| `审核未覆盖任务验收项` | `## Acceptance check` 漏项 | 逐条列出任务 acceptance 并给 met/not met |
| `--part-dir 必须是 <meta_dir>/review` | part 目录传错 | 用 `batch_status` 的 `meta:` 行拼 `<meta_dir>/review` |
| `review Head 必须是评审时的实际 sha` | 写了 `HEAD` 或过短 sha | 写实际 commit sha（≥7 位）或 `<branch>@<sha>` |
| `config.yaml 含不支持的顶层字段: deliver` | 使用了 local 版的 `deliver` 段 | 改为 `global.merge.method`（squash/merge）；本 skill 只支持 `global` |
| `非法 global.merge.mode` / `非法 global.merge.method` | 配置值非法 | `mode` 用 `ask`/`auto`；`method` 用 `squash`/`merge`（`rebase` 仅 CLI 单次使用） |
| `global.commit.prompt 不受支持` | 使用了已移除的 prompt 字段 | 改用 `global.commit.skill` |

## worktree 维护

```bash
git -C <repo> worktree list
git -C <repo> worktree remove <path>
git -C <repo> worktree prune
git -C <repo> worktree repair <path>
git -C <repo> worktree lock/unlock <path>
```

`worktree remove --force` 会删未提交改动；使用前必须 `git status` 并让用户确认。
