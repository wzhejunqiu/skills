---
name: git-worktree-parallel-prs
description: >
  按本 skill 的编排流程完成任务：git worktree + manifest 状态机；主代理只做流程把控并独占执行
  scripts/*.py；勘察/立项/开发/修复/审核/合入冲突处理由子代理执行任务并汇报状态；经 task_publish
  与强制审核后由主代理调 pr_merge 合入。一旦调用本 skill，必须按流程跑完。
  Use when the user invokes this skill, local PR worktree flow with gh,
  git worktree, gh pr, 提 PR, 开 PR, 审 PR, 合并 PR, parallel-pr-worktree,
  或提到本 skill。
disable-model-invocation: false
---

# PR 编排开发（worktree + 状态机）

字段枚举见 [manifest.schema.json](manifest.schema.json)。环境隔离 / gh 安装 / 报错表见 [reference.md](reference.md)。Review / Fix 产出规范见 [review-format.md](review-format.md) 与 [fix-format.md](fix-format.md)。

**一旦调用本 skill，即按下文编排跑完。**

**主代理只做流程把控**：起子代理、**独占串行执行**全部 `SCRIPTS/*.py`、向用户确认关键节点、据子代理汇报推进状态机并汇总汇报。

**子代理只执行任务并汇报状态**：勘察、立项方案、开发、修复、审核、合入受阻时的处理等。**禁止**子代理调用任何 `SCRIPTS/*.py`（含 `batch_*` / `task_*` / `pr_merge`）。禁止主代理写业务代码、自行编造审核结论、手写跳过状态机的 `gh pr merge`。

**硬规则：凡修改文件，只能在对应任务 worktree 内改。** 禁止在主工作区修改任何文件（含主代理与任何子代理），除非用户**明确要求**。未要求时：不在主仓路径创建/编辑/删除文件，不对主工作区 `git add` / `commit` / `stash` / `checkout`。

**复杂编排只通过** `python3 <本 skill>/scripts/*.py`；禁止手写等价 git/gh 跳过状态机。这些脚本**仅主代理**可执行。

脚本根目录下文记为 `SCRIPTS`（即本 skill 的 `scripts/` 绝对路径）。下文 `<anchor>` 表示 `--workspace <ws>`（多仓 umbrella）或 `--repo <repo>`（单仓）；**所有脚本调用都必须带 `<anchor>` 与 `--batch <id>`**。`--workspace` 与 `--repo` 二选一。

## 状态机（只按边转移，禁止跳步）

`batch.phase`：`init → planned → developing → integrating → done`（**仅** `batch_advance.py` 推进；`task_plan.py` 只校验依赖并标 `ready`，不改 phase）。全部任务取消时允许从任意未完成 phase 直接 `done`。

任务 `status`：

```mermaid
flowchart TD
  planned --> ready
  ready -->|task_start（含 from_pr 接手）| developing
  done_dev -->|task_start 重开| developing
  published -->|task_start 重开| developing
  approved -->|task_start 重开| developing
  changes_requested -->|task_start| developing
  developing -->|task_finish| done_dev
  done_dev -->|task_publish| published
  published -->|task_review_pass| approved
  published -->|task_review_fail| changes_requested
  approved -->|task_update --base（base 真变）| published
  approved -->|pr_merge| integrating
  integrating -->|merge_ok| merged
  integrating -->|恢复且远端未合| approved
  integrating -->|blocked| blocked
  blocked -->|pr_merge_continue| merged
  blocked -->|pr_merge_abort| approved
  blocked -->|pr_merge_abort 且远端已 MERGED| merged
  planned -->|task_cancel| cancelled
  ready -->|task_cancel| cancelled
  developing -->|task_cancel| cancelled
  done_dev -->|task_cancel| cancelled
  published -->|task_cancel| cancelled
  changes_requested -->|task_cancel| cancelled
  approved -->|task_cancel| cancelled
  blocked -->|task_cancel| cancelled
```

仅 `published` 可审；仅 `approved` 可合入。合入前主代理必须向用户确认（快照 `global.merge.mode=auto` 时除外）。冲突 / checks 失败走 `blocked` → 子代理处理后 `--continue`；需要新提交时先 `--abort` 回 approved，再重开开发并复审。`integrating` 中断后再次运行会查询远端：已 MERGED 则补记 `merged`，否则恢复 `approved`；`--abort` 时若远端已 MERGED 也补记 `merged`。`approved` 任务若 `task_update --base` 真正改变了 base，`approved_head` 立即作废并回退 `published`，必须重开复审（换基见下文 `--fresh`）。`cancelled` 由 `task_cancel.py` 标记，不会自动关闭 PR；`batch_cleanup` 会清理其 worktree/分支。

## 路径约定（workspace umbrella，manifest v2）

- **工作区根**：会话给出的当前工作目录绝对路径，传给 `--workspace`（与 `--repo` 二选一；单仓可用 `--repo` 快捷方式，内部仍写 v2）。
- **workspace 要求**：必须是 git toplevel（单仓）或包含独立一级子仓的 umbrella；在 monorepo 子目录启动通常发现 0 个仓库（或只发现其下独立子仓），请改传仓库根或使用 `--repo`。
- 平行根：`$HOME/.parallel-pr-worktree/<workspace-name>-<path-hash>/`（勿手算；hash 保证 `/a/b-c` 与 `/a/b/c` 这类不同路径不共用平行根）
- 元数据：`batches/<batch-id>-<hash>/manifest.json` + `history/`（batch id 同样带 hash，`batch/a-b` 与 `batch/a/b` 不撞目录）
- 任务 worktree：`repos/<repo_id>/<branch>-<hash>/`（hash 防止 `feat/a-b` 与 `feat/a/b` 撞目录，目录名截断到 60 字符再加 hash）
- 旧布局（无 hash 的平行根/`batches/<batch-id>`）仍可读可跑：find_manifest 自动回退查找，其 worktree 与 history 继续留在原平行根下；旧布局下仍会拒绝映射冲突的 batch id（`batch/a-b` 与 `batch/a/b`）
- `repos[]`：工作区根若是 git toplevel → id=`_root`；一级子目录若是独立 git toplevel → id=目录名（非法字符会 sanitize 为 `-`）；无 `.git` 的子目录忽略（不递归）
- `--base` 是**合入分支**（任务分支的起点与 PR base），统一存分支名（不含 `origin/` 前缀）；省略时逐仓取**当前分支**，多仓可用 `--repo-base` 分别指定
- 合入分支不要求是主干：当前在 `feature/x` 就从 `feature/x` 开任务分支，PR 也合回 `feature/x`
- 禁止建在 `/tmp`（含 `/private/tmp`），禁止建在**该任务所属仓**内部
- v1 单仓 manifest 仍可读可跑；缺 `base` 的旧 manifest 需先用 `task_update.py --base` 补齐（不再默认 `main`）

## 项目配置（config.yaml，仅 global 层级）

每个 workspace 在平行根有自己的 `config.yaml`（示例见 [config.example.yaml](config.example.yaml)），本 skill 只支持 `global` 层级：

```yaml
global:
  commit:
    skill: storage-review   # 可选：字符串或数组；别名 skills
  merge:
    mode: ask               # ask：合入前向用户确认（默认）；auto：授权主代理自行合入
    method: squash          # squash | merge：仅 mode=auto 时作为 pr_merge 缺省
```

- 位置与读取顺序：显式 `--config` > `<平行根>/config.yaml` > `<平行根>/config.yml` > 默认值（`mode=ask`、`method=squash`、无 commit skill）。
- `batch_init` 读取后固化到 `manifest.batch.config` 快照；**立项后以快照为准**，再改 config 不影响本 batch，要变更请新建 batch。旧 manifest 无快照时，首次 `task_start` / `task_finish` / `pr_merge` 自动补快照。
- `global.commit.skill`：任务 worktree 内开发/修复提交（含 blocked 解冲突时新增的提交）写 message 前必须加载该 skill；GitHub 侧 squash/merge 提交信息由平台生成，本 skill 不注入。
- `global.merge.mode=ask`：审核通过后 `pr_merge` 前必须向用户确认（默认）；合入方式由主代理按改动自行决定，配置 `method` **不生效**。`mode=auto`：授权主代理直接合入，不必逐次确认；仍须汇报 PR、摘要与 checks，且不跳过审核、依赖、状态机与冲突处理，禁止裸 `gh pr merge`。
- `global.merge.method` 仅在 `mode=auto` 时作为 `pr_merge` 缺省值；优先级 `--method` > 任务上次尝试（`--continue`/重试沿用）> 快照 > `squash`。`mode=ask` 时快照 method 被忽略，由主代理决定并显式传 `--method`（未传时沿用上次尝试或回退 `squash`）。配置只接受 `squash|merge`，`rebase` 仅可经 `--method` 单次使用。
- 出现 `deliver.*` 或其它未知字段会报错，不静默忽略（本 skill 不兼容 local 版的 `deliver` 段）。

## 阶段 0：勘察

主代理用会话工作区路径采集，再起**勘察子代理**解读。子代理**不**跑 `SCRIPTS`。

```bash
python3 SCRIPTS/workspace_discover.py --workspace <ws>
# 需要显式配置文件时：--config <path>
# 对 discover 出的每个 path（或勘察后候选仓）可加：
git -C <repo> status --short
git -C <repo> worktree list
python3 SCRIPTS/batch_status.py --workspace <ws> --batch <batch-id>   # 若已立项
gh auth status
```

子代理交付：**要修改的 repo 列表（id + path + 理由）**、各仓脏工作区风险、已有 batch 接手建议、`gh` 是否就绪、建议 batch 名，以及**合入分支**（默认各仓当前分支）与**开发分支**（任务 worktree 分支，从合入分支创建）建议。合入分支无法确定（detached HEAD、用户要求统一分支但未给出）时必须向用户确认，禁止猜主干；多仓当前分支不同时按各仓分别记录。勘察子代理还必须**只读**主代理转交的 `workspace_discover` 输出中的 `config:` 路径（不存在则按默认值），交付固定块：

```text
项目配置要求
- 配置来源：<路径 / 未配置，使用默认值>
- global.commit.skill: <skill 列表 / 未配置>
- global.merge.mode: <ask|auto>
- global.merge.method: <squash|merge；仅 mode=auto 时作为缺省>
- 后续约束：开发/修复提交按 skill；ask 时合入方式由主代理决定；auto 时缺省 method 取快照
```

主代理据此决策；立项时把该固定块原样带入配置快照核对。

任一候选仓有未提交改动时，禁止碰其 index。即便干净，**默认仍禁止在主工作区（含各仓检出树）改文件**——只改任务 worktree。

## 阶段 1：立项

主代理起**立项子代理**（不跑脚本）。交付：`batch` 名、**合入分支**（默认各仓当前分支）、**纳入的 `repos` 子集**、任务表（每项含 **`repo_id`**、title/scope/acceptance/depends_on，或 `--from-pr`）、一次拆全确认。每项任务的开发分支由脚本从该仓合入分支创建。

主代理核对后**亲自**执行：

```bash
python3 SCRIPTS/batch_init.py --workspace <ws> --batch batch/<name> --repos '["api","web"]'
# 合入分支默认各仓当前分支；需要统一或逐仓指定时：
#   --base feature/x  或  --repo-base '[["api","feature/api"],["web","feature/web"]]'
# 需要显式配置文件时：--config <path>（默认读 <平行根>/config.yaml）
# 单仓快捷：--repo <path>（可省略 --repos）
python3 SCRIPTS/task_add.py --workspace <ws> --batch batch/<name> --id T1 --repo-id api \
  --title "..." --scope '["path"]' --acceptance '["..."]' --depends-on ""
# stacked 同仓：--depends-on T1（不闸 task_start，影响 stacked 起点/合入顺序/窗口归属；多依赖取最后一个未合入的同仓依赖作起点；跨仓或已合入依赖不作起点，回退 base）
python3 SCRIPTS/task_plan.py --workspace <ws> --batch batch/<name>   # 只校验依赖并标 ready
python3 SCRIPTS/batch_advance.py --workspace <ws> --batch batch/<name> --to planned
python3 SCRIPTS/batch_advance.py --workspace <ws> --batch batch/<name> --to developing
# 未开始任务需改定义：python3 SCRIPTS/task_update.py <anchor> --batch <id> --task T1 --title/--scope/--acceptance/--depends-on/--base
```

**合入分支 `--base`**：省略时**逐仓取当前分支**（不要求是主干）。显式传 `--base` 时作为所有纳入仓的统一合入分支；`--repo-base` 可按仓覆盖。脚本逐仓校验 ref，缺失会报错。用户未指定且当前分支无法确定（detached HEAD 等）时**必须先向用户确认**，不猜 `main` / `develop` / `master`。任务分支从该仓合入分支创建，PR base 与 `pr_merge` 目标也都是它。

**项目配置快照**：`batch_init` 会读取项目配置并固化到 `manifest.batch.config`（`global.commit.skill`、`global.merge.mode/method`）。**立项后以快照为准**：再改 config 不影响本 batch 的提交规范与合入行为；要变更请新建 batch。立项输出与 `batch_status` 都会打印快照要求。

**任务清单一次拆全**：`task_add` 仅允许 `init`/`planned`；进入 `developing` 后冻结。`scope` 为字符串数组（可空），`acceptance` 为非空字符串数组且至少一条；from-pr 也必须提供 acceptance。v2 的 `--repo-id` 必填。被依赖任务必须先 `task_add`（任务表按拓扑序给出）。未开始（`planned`/`ready`）任务可用 `task_update.py` 修改 title/scope/acceptance/depends_on/base；已开始任务仅可用 `--base` 调整合入分支（如 stacked 父任务合并后切回），其它字段冻结，且 **`approved`/`blocked` 任务 base 真变时会作废 `approved_head`**（approved 回退 published，blocked 需先 `--abort`），必须重开复审。放弃任务用 `task_cancel.py` 标 `cancelled`（不自动关 PR）。

**id 规则**：`--id`（任务）只允许字母或数字开头的 `[A-Za-z0-9._-]`，不含 `/`；`--batch` 可用 `/` 分层（如 `batch/auth`），每段同样受限。脚本会拒绝 `../x`、`a//b` 等路径样 id，避免元数据目录逃逸。

**`depends_on`**：不阻止 `task_start`；`pr_merge` 时父任务必须已 `merged`（或 `cancelled`）。依赖未满足的任务属于**下一审核窗口**，不阻塞本轮审核。多个依赖时，`task_start` 仅取**最后一个同仓、尚未合入的依赖**分支作为 stacked 起点，其余依赖只闸合入；跨仓或已合入依赖不作起点。依赖成环会在 `task_add` / `task_update` / `task_plan` 被拒绝。

**任务拆分与统一窗口**：同一功能需求里强耦合、需要一起评审的实现步骤，优先放在**一个 task** 内多次提交；只有可独立验收、可独立合入的并列改动（典型是跨仓或互不依赖的模块）才拆多个 task。`depends_on` 只影响 stacked 起点、合入顺序与**窗口归属**：依赖未全部 `merged`/`cancelled` 的任务属于下一窗口，不阻塞本轮审核；同一窗口内的任务都要先完成开发与发布，再统一审核。

**接手已有 PR**：`task_add --from-pr <n>` 记录 PR 后，`task_start` 会 `gh pr view` 校验状态、`git fetch origin pull/<n>/head` 拉取真实 head 并重建本地分支，不再从 base 新建空分支。

## 阶段 2：统一开发 → 统一发布 → 统一审核 → 统一修复

一个 batch 按**窗口**推进：先把本轮可开发任务（依赖已满足）开发到 `done_dev` 并发布到 `published`，再统一审核；**禁止做完一个任务就审一个**。依赖未全部 `merged`/`cancelled` 的任务属于下一窗口，不阻塞本轮；上游合入后自动进入下一轮开发-审核循环。跨任务共用同一轮审核视角，能提前暴露接口和逻辑冲突，避免逐个任务反复返工。

均由主代理调脚本；子代理只做任务与汇报。以下命令中的 `<anchor>` 必须替换为 `--workspace <ws>` 或 `--repo <repo>`，并补 `--batch <id>`；`<meta_dir>` 取 `batch_status` 的 `meta:` 行。

### 2.1 开发窗口（禁止审核）

1. 对同窗口所有 ready 任务（依赖已满足）逐个 `task_start.py --task <id>`。可并行起开发子代理，但状态脚本仍由主代理串行执行。脚本记录本轮 `start_head`，并复验已有 worktree 的分支、HEAD 和干净区。
2. 开发子代理只改该任务 worktree 并 commit，提交信息必须遵循快照 `global.commit.skill`（如有；写 message 前先加载该 skill）。一个任务可拆多个子任务：子任务在同一任务分支上分别提交，只提交到本地，不逐个发布；全部子任务完成后再结束该任务。
3. 主代理逐个 `task_finish.py --task <id>`（首轮不要带 fix notes）→ 校验本轮起点上有追加提交，记录 `dev_head` → `done_dev`。
4. **开发窗口内不得调用 `task_review.py`**。同窗口仍有 `developing`/`done_dev`，或依赖已满足却仍 `planned`/`ready` 的任务时，审核会被脚本拒绝；依赖未满足的任务归入下一窗口，不阻塞本轮。

### 2.2 发布窗口

1. 对所有 `done_dev` 任务逐个 `task_publish.py --task <id>`：校验本地 HEAD == dev_head，push 后核对 PR `headRefOid` → `published`。
2. 发布失败（push、PR 创建、远端 head 不一致）先在原任务处理到 `published`；仍失败就停在 `done_dev`，不要开始审核。
3. 本轮任务全部 `published` 后才能进入统一审核；脚本会把同窗口内 `developing`/`done_dev` 及依赖已满足却仍 `planned`/`ready` 的任务视为窗口未完成并拒绝审核，依赖未满足的任务自动归入下一窗口。

### 2.3 统一审核窗口

1. 先用 `batch_status.py` 确认本轮任务已全部 `published`。
2. 一次性起审核子代理，覆盖本轮全部 `published` 任务。可按任务、按仓、按维度拆 part；每个任务的 part 必须基于**该任务自己的 Base/Head**，不得跨任务混用。
3. 同窗口多任务时，审核子代理除单任务 diff 外，还必须做跨任务一致性检查：接口/数据契约、命名、重复实现、错误码、迁移顺序、共享配置是否冲突。跨任务问题写入所属任务的 finding；无法归属时写入主要受影响任务，并在 Summary 说明涉及任务。
4. 第 n 轮（各任务自己的 `review_round + 1`）写 `<meta_dir>/review/R<n>-review-part<k>.md`，k 从 1 **连续**，finding ID 用 `R<n>-p<k>-<m>`；所有 part 必须基于同一 `Base`/`Head`，且 `Head` 必须是实际 sha（禁止 `HEAD`）。多个任务同轮时按任务分别准备 part 目录，避免同名文件互相覆盖。
5. 子代理只写自己的 part，只返回路径 + Verdict + finding 数 + blocker/major 数，**禁止返回全文**。
6. 主代理对每个任务串行执行唯一合并命令：

   ```bash
   python3 SCRIPTS/task_review.py <anchor> --batch <id> --task <id> --part-dir <meta_dir>/review
   ```

   脚本先校验统一审核窗口，再自动发现、校验、合并、归档，并按合并 Verdict 自动流转（PASS → `approved`，FAIL → `changes_requested`）。审核前还会校验本地 HEAD == dev_head、远端 headRefOid == 本地 HEAD、`Base` 与任务合入分支一致、任务 acceptance 逐条覆盖；PASS 冻结 approved_head。**不需要主代理预判 `--pass`/`--fail`**；两者仅为可选断言，传错会被拒绝。主代理只读脚本摘要，不读 part/主 review 全文。

### 2.4 统一修复与复审

1. 统一审核后只对 FAIL（`changes_requested`）的任务统一处理：主代理逐个 `task_start.py` 复用 worktree，修复子代理读取各自任务的 `last_review_path`，按 [fix-format.md](fix-format.md) 汇报 Responses（`fixed` 必填 `Test`）；修复提交信息同样遵循快照 `global.commit.skill`（如有）。Fix notes 固定写到 `<meta_dir>/R<n>-fix.md`，`n` 为上轮 `review_round`，**禁止写进任务 worktree 或主工作区**。
2. 修复子代理必须参考同窗口其它任务的已批准实现，避免修一个任务又破坏另一个任务的契约。若修复必须改动其它任务代码，先重开受影响任务并把它也修到 `done_dev`、重新发布，再统一复审；不要只复审判 FAIL 的任务。
3. 主代理逐个 `task_finish.py --fix-notes-file <meta_dir>/R<n>-fix.md` → `task_publish.py` → 统一复审这些任务（R<n+1>）。已 PASS 且未改动的任务保持 `approved`，不重复审。
4. `approved`；合入前必须再向用户确认（快照 `global.merge.mode=auto` 时除外）。
5. 任务无法继续：主代理 `task_cancel.py --task <id> --reason "..."` → `cancelled`（不自动关 PR）。

finish/publish 后又提交时，用 `task_start` 从 done_dev/published 重开，再 finish/publish；approved 后需改动也必须重开。**只有 `changes_requested` 重开才是修复轮**（要求 fix notes），done_dev/published/approved 重开按新一轮开发处理，不会要求重写已归档的 `R<n>-fix.md`。修复轮含 fixed 时必须在 reviewed_head 上追加提交；全部 wontfix/deferred 可零提交。Fix 的所有校验与归档预检必须先于落盘。

**换基 / 历史重写（rebase、reset）后的脱困路径**：旧 `start_head`/`reviewed_head` 已不再是祖先，普通重开会被 `task_finish` 拒绝。步骤：`task_update.py --task <id> --base <新 base>`（如需换 base；approved 会因此作废批准）→ 子代理在任务 worktree 内完成 rebase/merge → 主代理 `task_start.py --task <id> --fresh`（清空全部 HEAD 锚点，developing 状态也可用；blocked 先 `pr_merge --abort`）→ `task_finish`（以 merge-base 为起点）→ `task_publish --force-with-lease`（历史已重写时必须显式带此 flag，禁止裸 `--force`）→ 重新 `task_review`。stacked 父 PR 合并后的完整流程见 [reference.md](reference.md)。

**并行审核规则**：
- 固定目录、命名、格式、连续编号；同一轮所有 part 的 `Base`/`Head` 必须一致。
- 子代理只写 `<meta_dir>/review/R<n>-review-part<k>.md`，不写 history、不写主 review。
- 合并只由 `task_review.py` 执行；**禁止合并子代理、禁止主代理手工合并或编辑主 review**。
- 新流程一律 `--part-dir`；`--part-file` 仅为旧兼容入口保留，不要在编排中使用。
- 脚本合并后做完整性断言（ID 集合、Verdict、Part results、not met）；失败则补审/重跑，不带缺口合并。
- 跨 part 重复 finding 保留全部 ID，不删除；主代理按脚本摘要汇报。
- part 数量建议 2-4 个；同一文件/同一问题不要拆到多个 part，避免重复审。

临时 notes 放 `<meta_dir>/`（即 `batches/<id>/`）下，**禁止放主仓或任务 worktree**；修复 notes 固定 `<meta_dir>/R<n>-fix.md`。

状态机不设审核轮次上限；每轮向用户汇报并附落盘路径。**`review_round ≥ 10` 仍未通过时必须暂停并向用户请示是否继续**。

### Review / Fix 格式（硬性）

[review-format.md](review-format.md) 与 [fix-format.md](fix-format.md) 分别是 Review 与 Fix 的**唯一格式来源**，包含模板、字段、枚举、命名、结论及机器校验规则；本节不再复制。主代理发起子代理时必须在 prompt 中给出对应文档路径，并要求：

- **审核子代理**（含并行 part）必读 `review-format.md`，只写分配的 part 文件。
- **修复子代理**必读 `fix-format.md`，按主 review 的全部 finding ID 输出一份 Fix notes。

语言约定：**字段名英文、正文中文、路径/命令/代码原文**。

### 子代理 prompt 必填

- **勘察**：workspace、`workspace_discover` 原文、转交的 `config:` 路径（子代理只读，不存在则按默认值）、各仓 status/worktree/`gh`/可选 `batch_status`；禁止跑 `SCRIPTS`；交付**要改的 repos（id+path+理由）**、**合入分支**（默认各仓当前分支）与**开发分支**建议、**“项目配置要求”固定块**、立项建议；合入分支不确定时明确要求主代理向用户确认。
- **立项**：workspace、用户目标、discover 列表、建议 batch、**合入分支**（默认各仓当前分支）与 `--repos`；禁止跑 `SCRIPTS`；交付完整任务表（含 **`repo_id`**，或 `--from-pr`）。
- **开发/修复**：workspace、**repo_id**、repo 与 worktree 绝对路径、**开发分支**、**合入分支（base）**、acceptance、scope、隔离要求、**快照中的 `global.commit.skill`**（如有，要求提交前先加载并遵循）；修复必给 `last_review_path`、Fix notes 目标路径 `<meta_dir>/R<n>-fix.md`（`n` = 上轮 `review_round`）和同窗口其它任务的实现摘要，修复子代理必读 [fix-format.md](fix-format.md)，并按其输出 Responses（`fixed` 必填 `Test`，`wontfix/deferred` 必填 `Note`）；**禁止把 notes 写进任务 worktree 或主工作区**；禁止跑 `SCRIPTS`。
- **审核（可并行）**：审核子代理必读 [review-format.md](review-format.md)；worktree、首轮 `git diff <base>...HEAD` / 修复轮 `git diff <reviewed_head>...HEAD` 并附上轮 findings 回归、PR 链接、acceptance、历史路径、**本轮编号 n（= `review_round` + 1）**、**part 编号 k/N 与审核范围 Focus**；同窗口多任务时附同批任务清单（id、repo/worktree、branch、PR、acceptance、diff 范围），要求做跨任务一致性检查；写到 `<meta_dir>/review/R<n>-review-part<k>.md`，finding 用 `R<n>-p<k>-<m>: <短标题>`，`Location` 必须是仓库相对 `path:line`，`Snippet` 必须贴评审时原文代码；所有 part 必须同一 Base/Head，`Head` 必须是实际 sha（禁止 `HEAD`）；**只返回路径 + Verdict + finding 数 + blocker/major 数，禁止返回全文**；禁止跑 `SCRIPTS`、禁止改码。
- **合入受阻**：workspace、**repo_id**/PR、blocked 原因、相关 worktree；只处理冲突/checks 并汇报；禁止自行 `pr_merge` / `gh pr merge`。

## 阶段 3：合入（串行，主代理跑脚本）

```bash
# mode=ask（默认）：先向用户确认 PR 链接、改动摘要与 checks；按改动自行选择 --method（配置 method 不生效）
# mode=auto：可直接执行，无需逐次确认；可省略 --method（缺省取快照），仍须汇报 PR、摘要与 checks
python3 SCRIPTS/batch_advance.py <anchor> --batch <id> --to integrating
# mode=ask：主代理按改动自行决定并显式传入
python3 SCRIPTS/pr_merge.py <anchor> --batch <id> --method squash
# mode=auto：可省略 --method，缺省取快照 global.merge.method
python3 SCRIPTS/pr_merge.py <anchor> --batch <id>
# 失败 → blocked；子代理排除阻塞并汇报后：
python3 SCRIPTS/pr_merge.py <anchor> --batch <id> --continue
# 需要放弃本次合入或解冲突需要新提交、必须复审时：
python3 SCRIPTS/pr_merge.py <anchor> --batch <id> --task <id> --abort
```

`pr_merge` / `gh pr merge` **仅主代理**经脚本执行。同时只推进一个合入。`blocked` 时才起子代理处理，处理完由主代理 `--continue`。合入前是否需用户确认由快照 `global.merge.mode` 决定（`ask` 必须确认；`auto` 可直接执行，但仍须汇报且不得跳过任何状态机闸门）。`mode=auto` 时首次合入缺省 method 来自快照 `global.merge.method`；`mode=ask` 时快照 method 不生效，由主代理按改动自行决定并传入 `--method`。`--continue`/重试缺省**沿用该任务上次尝试的 `--method` 与 `--delete-branch`**（首次不删分支），需改变时显式重传。

`pr_merge` 会校验：PR base 与任务 `base`（合入分支）一致、依赖已 `merged`/`cancelled`、无冲突（`mergeable=CONFLICTING` / `mergeStateStatus=DIRTY` 直接 blocked）；本地 branch/worktree HEAD 与远端 headRefOid 必须都等于 approved_head。**合入方向固定为任务开发分支 → 任务 `base`，不强制主干**。base/HEAD 这类**合入前**校验失败会直接报错、任务停留 `approved`（不进 blocked）；进入合入后的失败才置 `blocked`。`--continue` 同样复核；若需新提交，先 abort 再重开复审。integrating 中断后再次运行会查询远端，已 MERGED 则补记，否则恢复 approved。merge 命令成功后也须再次确认 PR state=MERGED。

同一审核窗口内 `approved` 的任务可逐个 `pr_merge`；尽量等本窗口审核与修复全部收尾（不再有 `done_dev`/`published`/`changes_requested`）后再合入。有 `depends_on` 的任务须等依赖 `merged`/`cancelled` 后才可合。合入后解锁的 ready 任务进入**下一轮窗口**：回到阶段 2 全部开发完再统一审核，不要边合边审。全部 `merged`/`cancelled` 后才 `batch_advance --to done`。

## 阶段 4：收尾

```bash
python3 SCRIPTS/batch_advance.py <anchor> --batch <id> --to done
python3 SCRIPTS/batch_cleanup.py <anchor> --batch <id>
```

cleanup 仅处理 `merged`/`cancelled`：先 prune；空 worktree 跳过，存在的目录必须位于平行根；未注册的目录或 worktree 不干净（有未提交/未跟踪改动）只警告跳过并保留现场，不删除。逐任务保存。`cancelled` 分支仅 `-d`，失败保留并警告；`merged` 分支须先用 gh 确认 PR 已 MERGED，才允许在 `-d` 失败时 `-D`（兼容 squash/rebase）。worktree remove 失败（如脏 worktree）只警告跳过并记入未清理项，不阻断其它任务；结尾列出未清理项，处理后重跑即可（幂等）。**保留** `batches/<id>/` 全部元数据。无 purge flag。仅主代理执行。

## 并行规则

- 多任务可并行开发与发布（各绑 worktree）；但同一窗口内所有任务必须**先全部 `published`**，再进入统一审核，禁止开发一个任务就审一个。依赖未满足的任务不属于本轮窗口。多任务修复也必须先全部修到 `done_dev` 并重新发布，再统一复审。同一任务的审核可拆 part 并行，固定目录/命名/连续编号/同一 `Base`/`Head` 等规则见阶段 2。
- **状态脚本一律由主代理串行调用**：所有 `task_*.py` / `batch_*.py` / `pr_merge.py` 禁止并行，且禁止子代理执行；part 汇总与 `task_review` 也由主代理串行执行。
- **禁止**并行 `git commit` / `gh pr merge`。
- **改文件只在任务 worktree**；主工作区默认只读，除非用户明确要求。

## 交付报告

目录↔分支↔PR↔状态↔`review_round`↔history 路径；并行审核列出每轮 `R<n>-review-part<k>.md` 与主 review 路径；`cancelled` 任务附 `cancel_reason` 与未关闭的 PR；子代理结论原样转述；**配置来源与快照（commit skill、merge mode/method）**；附主工作区 `git status` 证明未触碰；声明 `batches/<id>/` 元数据已保留。
