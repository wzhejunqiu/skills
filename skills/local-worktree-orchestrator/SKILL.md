---
name: local-worktree-orchestrator
description: >
  按本 skill 的编排流程完成任务：git worktree + manifest 状态机；主代理只做流程把控并独占执行
  scripts/*.py；勘察/立项/开发/修复/审核/合入冲突处理由子代理执行；按依赖由主代理调
  batch_integrate 将任务分支提交线性摘取进集成分支（不产生逐任务 merge commit），再由
  batch_deliver 合入各仓合入分支（默认当前分支），不依赖 GitHub/gh。工作项类型不限
  （story / task / feature 等均可）。一旦调用本 skill，必须按流程跑完。
  Use when the user invokes this skill, local worktree orchestration without PRs,
  local parallel dev, story/feature merge, 多 agent 编排, parallel-worktree,
  或提到本 skill。
disable-model-invocation: false
---

# 本地编排开发（worktree + 状态机）

字段见 [manifest.schema.json](manifest.schema.json)；Review/Fix 规范见 [review-format.md](review-format.md) 与 [fix-format.md](fix-format.md)；环境、集成分支与排错见 [reference.md](reference.md)。

**主代理只做流程把控**：起子代理、独占串行执行全部 `SCRIPTS/*.py`、确认关键节点并汇报。子代理只执行勘察、立项方案、开发、修复、审核和合入解冲突，禁止运行脚本。主代理不得写业务代码、编造审核结论或手写绕过状态机的 merge。

**凡修改文件只能在对应 worktree**：开发/修复在任务 worktree，解冲突在该仓 batch worktree。主工作区默认只读，不对主工作区 add/commit/stash/checkout，除非用户明确要求。

下文 `SCRIPTS` 指本 skill 的 `scripts/` 绝对路径。

## 状态机

`batch.phase`：`init → planned → developing → integrating → done`，仅 `batch_advance.py` 修改。`task_plan` 只校验依赖和计算 ready。全部任务 cancelled 时允许从任意未完成 phase 直接 done。

```mermaid
flowchart TD
  planned -->|依赖 merged/cancelled| ready
  ready -->|task_start| developing
  done_dev -->|task_start 重开| developing
  changes_requested -->|task_start| developing
  approved -->|task_start 重开| developing
  developing -->|task_finish| done_dev
  done_dev -->|task_review PASS| approved
  done_dev -->|task_review FAIL| changes_requested
  approved -->|batch_integrate| integrating
  integrating -->|linear_ok| merged
  integrating -->|conflict| blocked
  blocked -->|batch_integrate --continue| merged
  blocked -->|batch_integrate --abort| approved
  planned -->|task_cancel| cancelled
  ready -->|task_cancel| cancelled
  developing -->|task_cancel| cancelled
  done_dev -->|task_cancel| cancelled
  changes_requested -->|task_cancel| cancelled
  approved -->|task_cancel| cancelled
```

仅 done_dev 可审，仅 approved 可合入。blocked 若要取消，先 `--abort` 回 approved，避免遗留 CHERRY_PICK_HEAD。

## 路径约定（workspace umbrella，manifest v2）

- `--workspace` 为会话工作区绝对路径，与单仓快捷 `--repo` 二选一。
- 平行根：`$HOME/.local-worktree-orchestrator/<workspace-normalized-hash>/`。
- 项目配置：勘察阶段由 `workspace_discover` 输出路径，立项时固化为 `manifest.batch.config` 快照；此后提交与交付以快照为准。字段与示例见 [reference.md](reference.md)。
- 元数据：`batches/<batch-branch-slug-hash>/manifest.json` + `history/`；part 工作目录为 `<meta_dir>/review/`。
- 每仓 batch worktree：`repos/<repo_id>/<batch-branch-slug-hash>/`；任务 worktree 同样按 repo/branch 隔离。
- 每仓 `repos[].base` 是合入分支（默认创建时当前分支）；`batch_branch` 以它为起点，最终由 `batch_deliver` 合回。
- 根仓 id 为 `_root`，一级子仓保留 Unicode；冲突 id 稳定追加 `-2`，不递归发现。
- 禁止 `/tmp`、仓内 worktree 和平行根外路径；旧 v1/旧目录仅作兼容读取。

## 阶段 0：勘察

```bash
python3 SCRIPTS/workspace_discover.py --workspace <ws>
git -C <repo> branch --show-current
git -C <repo> status --short
git -C <repo> worktree list
python3 SCRIPTS/batch_status.py --workspace <ws> --batch <batch-id>  # 若已立项
```

勘察子代理不跑状态机脚本。主代理先执行 `workspace_discover.py`（可加 `--config`），把输出中的 `parallel_root` 与 `config` 路径交给勘察子代理；勘察子代理**只读**该配置文件（不存在则记录默认值），并交付：

- **项目配置要求**（固定块，供立项固化快照）：
  ```text
  项目配置要求
  - 配置来源：<路径 / 未配置，使用默认值>
  - global.commit.skill: <skill 列表 / 未配置>
  - deliver.commit.mode: <default|single>
  - 后续约束：开发/修复/合入提交按 skill；交付由 batch_deliver 按快照 mode 执行
  ```
- 要修改的 repo（id/path/理由）、脏区风险、接手建议。
- **合入分支**：默认以该仓当前分支为准；当前不在主干也可以。
- **开发分支**：任务 worktree 上的分支，从合入分支创建；batch 集成分支同样以合入分支为起点。
- 两个分支无法确定（detached HEAD、用户要求统一分支但未给出）时，**向用户确认**，禁止猜主干；多仓各自当前分支不同时按各仓当前分支分别记录。
- 候选仓有未提交改动时禁止碰其 index。

## 阶段 1：立项

立项子代理交付 batch 名、`--repos` 子集、**合入分支**（默认各仓当前分支）和一次拆全的任务表。拆表时按“任务拆分与统一开发窗口”规则：有代码依赖的实现步骤合并进一个 task，只把无依赖、可独立合入的并列任务拆成多个 task。主代理执行：

```bash
python3 SCRIPTS/batch_init.py --workspace <ws> --batch batch/<name> --repos '["api","web"]'
# 默认各仓当前分支为合入分支；需要统一或逐仓指定时：
#   --base feature/x  或  --repo-base '[["api","feature/api"],["web","feature/web"]]'
# 需要显式配置文件时：--config <path>
python3 SCRIPTS/task_add.py --workspace <ws> --batch batch/<name> --id T1 --repo-id api \
  --title "..." --scope '["path"]' --acceptance '["..."]' --depends-on ""
python3 SCRIPTS/task_plan.py --workspace <ws> --batch batch/<name>
python3 SCRIPTS/batch_advance.py --workspace <ws> --batch batch/<name> --to planned
python3 SCRIPTS/batch_advance.py --workspace <ws> --batch batch/<name> --to developing
```

单仓可用 `--repo <path>`。`--base` / `--repo-base` 省略时逐仓取当前分支（不要求主干）；显式值会校验 ref，`origin/` ref fetch 失败会直接报错。scope/acceptance 必须是非空字符串数组，acceptance 至少一条。

`batch_init` 会读取项目配置并写入 `manifest.batch.config` 快照。**立项后以快照为准**：再改 config 不影响本 batch 的提交规范与交付模式；要变更请新建 batch。

进入 developing 后 `task_add` 冻结；未开始的 planned/ready 任务可用 `task_update.py --task <id>` 修改 title/scope/acceptance/depends_on。Local 的合入分支是 `repos[].base`，由 `batch_init` 固定，**不支持** `task_update --base`；需要更换交付目标时重建 batch。放弃任务用 `task_cancel.py --task <id> --reason "..."`。

**依赖语义（Local 特有）**：`depends_on` 闸 `task_start` 和合入；依赖 merged/cancelled 才满足。依赖合入或取消后，planned 会解锁为 ready。task_start 在 developing/integrating 均可执行。

**任务拆分与统一开发窗口**：同一功能需求里存在代码依赖的实现步骤必须放在**一个 task**，在任务分支上多次提交（子任务），不要用 `depends_on` 拆成多个 task。`depends_on` 表示“上游合入后才能开发”的串行阶段，这类任务属于后续开发窗口，不与本轮共用统一审核窗口。只有无代码依赖的并列任务（典型是跨仓任务）才拆多个 task，并全部在本轮开发窗口内开发完。

## 阶段 2：统一开发 → 统一审核 → 统一修复

一个 batch 就是一个统一窗口：先把本轮所有可开发任务开发到 `done_dev`，再统一审核；**禁止做完一个任务就审一个**。跨任务共用同一轮审核视角，能提前暴露接口和逻辑冲突，避免逐个任务反复返工。

**全局提交规范**：以 `manifest.batch.config.global.commit.skill` 快照为准（如有）；`task_start` 与 `task_finish` 会打印快照要求及本轮提交。写提交前必须加载对应 skill。

### 2.1 开发窗口（禁止审核）

1. 对同 batch 所有 ready 任务逐个 `task_start.py --task <id>`。可并行起开发子代理，但状态脚本仍由主代理串行执行。
2. 开发子代理只改自己的任务 worktree。一个任务内的子任务在同一任务分支上分别 commit，**只提交到本地，不逐个合入**；全部子任务完成后再结束该任务。审核与合入都以整个任务为单位一次完成。提交信息必须遵循快照中的 `global.commit.skill`（如有），子代理提交前先加载该 skill。
3. 主代理逐个 `task_finish.py --task <id>`：验证分支、干净区、本轮 `start_head` 之上有追加提交，记录 `dev_head` → `done_dev`。
4. **开发窗口内不得调用 `task_review.py`**。同 batch 还有 ready/developing，或依赖已满足却仍 planned 的任务时，审核会被脚本拒绝。
5. 受 `depends_on` 闸门阻塞、仍为 planned 的任务不属于本轮窗口；等上游 merged/cancelled 解锁后，再作为下一个窗口开发与审核。

### 2.2 统一审核窗口

1. 先用 `batch_status.py` 确认本轮任务已全部 `done_dev`。脚本会把同 batch 内 ready、developing，以及依赖已满足却仍 planned 的任务视为未完成开发；存在这些任务时拒绝任何 `task_review`。
2. 一次性起审核子代理，覆盖本轮全部 `done_dev` 任务。可按任务、按仓、按维度拆 part；每个任务的 part 必须基于**该任务自己的 Base/Head**，不得跨任务混用。
3. 同窗口多任务时，审核子代理除单任务 diff 外，还必须做跨任务一致性检查：接口/数据契约、命名、重复实现、错误码、迁移顺序、共享配置是否冲突。跨任务问题写入所属任务的 finding；无法归属时写入主要受影响任务，并在 Summary 说明涉及任务。
4. 第 n 轮（各任务自己的 `review_round + 1`）写 `<meta_dir>/review/R<n>-review-part<k>.md`，k 从 1 连续，finding 为 `R<n>-p<k>-<m>`。多个任务同轮时按任务分别准备 part 目录，避免同名文件互相覆盖。
5. 子代理只写自己的 part，只返回路径、Verdict、finding 数和 blocker/major 数，不返回全文。
6. 主代理对每个任务串行执行唯一合并入口：

   ```bash
   python3 SCRIPTS/task_review.py --workspace <ws> --batch <id> --task <id> \
     --part-dir <meta_dir>/review
   ```

   脚本先校验统一审核窗口，再校验实际 HEAD == dev_head、Review Base 等于该仓 batch 分支、任务 acceptance 逐条覆盖、Review Head 为实际 sha 且匹配任务分支/HEAD，以及 part 一致性；确定性合并并归档。PASS 自动 approved 并冻结 approved_head；FAIL 自动 changes_requested。`--pass/--fail` 仅作可选断言。单文档审核使用 `--notes-file`，不可与 part 参数混用。

### 2.3 统一修复与复审

1. 统一审核后只对 FAIL（`changes_requested`）的任务统一处理：主代理逐个 `task_start.py` 复用 worktree，修复子代理读取各自任务的 `last_review_path` 并输出 Fix。修复提交信息同样遵循快照中的 `global.commit.skill`（如有）。
2. 修复子代理必须参考同窗口其它任务的已批准实现，避免修一个任务又破坏另一个任务的契约。若修复必须改动其它任务代码，先重开受影响任务并把它也修到 `done_dev`，再统一复审；不要只复审判 FAIL 的任务。
3. 主代理逐个 `task_finish.py --fix-notes-file <path>` → 统一复审这些任务（R<n+1>）。已 PASS 且未改动的任务保持 approved，不重复审。
4. finish 后又提交或 approved 后需改动时，先用 task_start 重开（PR 的 published 对应规则不适用于 Local），再 finish/review；禁止沿用旧批准。

修复轮含 fixed 项时，HEAD 必须在 reviewed_head 上追加至少一个提交；全部 wontfix/deferred 可零提交。所有校验和归档目标预检通过后才写 Fix/manifest。临时 notes 放 `$TMPDIR` 或 meta/history，禁止放主仓。

每轮汇报路径；某个任务的 `review_round >= 10` 仍未通过必须暂停请示用户。

### Review / Fix 硬性格式

完整规范见链接文档。字段名/枚举英文，正文中文，路径/命令/代码原文。Review 必须有 Summary、Findings、Acceptance check、Verification，以及 Verdict/Base/Head/Scope/Acceptance。finding 必须含 Severity、Category、Location（带行号）、Snippet（原文）、Summary、Detail、Suggestion。

- FAIL 当且仅当存在 blocker/major 或任一 acceptance 为 `: not met`；FAIL 至少一条 finding。
- 仅 minor/nit 且验收全 met → PASS；无 finding 写 `Findings` 下 `none`。
- Fix 必须逐 ID 回应，含 Review、Overall、Responses、Verification；fixed 必填 Commit/Test，所有回应必填 Change，wontfix/deferred 必填 Note 且列入 Unresolved。
- 主 review 只由脚本生成，禁止主代理或合并子代理手工编辑。

### 子代理 prompt 必填

- 开发/修复：repo_id、repo/worktree 绝对路径、开发分支、batch_branch、合入分支、acceptance、scope、隔离要求、**快照中的 `global.commit.skill`**（如有，要求提交前先加载并遵循编写 commit message）；修复另给 last_review_path 和同窗口其它任务的实现摘要。说明子任务在同一任务分支上分别 commit，只提交到本地，不 merge 其他分支、不推送。
- 审核：worktree、`git diff <batch_branch>...HEAD`、实际 HEAD、acceptance、历史路径、本轮 n、part k/N 和 Focus；同窗口多任务时附同批任务清单（id、repo/worktree、branch、acceptance、diff 范围），要求做跨任务一致性检查。要求 Base 写该仓 batch 分支、Head 写实际 sha（禁止 `HEAD`）、Acceptance check 逐条覆盖任务 acceptance；写固定 part 路径并遵守格式。
- 合入受阻：该仓 batch worktree、任务 id/分支和 blocked 原因、**快照中的 `global.commit.skill`**（如有）；只能在那里解冲突并执行 `git add . && git cherry-pick --continue`，只做冲突消解、不夹带无关改动，禁止自行 integrate。`cherry-pick --continue` 保留原提交信息，不得借冲突改写历史；若确需新增提交，message 按 skill 规范编写。
- 交付冲突：交付 worktree、base、batch_branch、**快照中的 `global.commit.skill`**（如有）；`default` 模式解冲突后按 skill 规范提交再继续，`single` 模式只 `git add -A`、不要 commit，由脚本用归档 message 提交；merge commit / squash message 由主代理按 skill 生成。
- 所有子代理禁止运行 `SCRIPTS`。

## 阶段 3：合入

```bash
python3 SCRIPTS/batch_advance.py --workspace <ws> --batch <id> --to integrating
python3 SCRIPTS/batch_integrate.py --workspace <ws> --batch <id>
python3 SCRIPTS/batch_integrate.py --workspace <ws> --batch <id> --task <id> --continue
python3 SCRIPTS/batch_integrate.py --workspace <ws> --batch <id> --task <id> --abort
```

主代理串行执行，按 repo_id 在该仓 batch worktree 用 `git cherry-pick <batch_branch>..<task_branch>` 把任务分支提交**线性摘取**到 batch 分支，不产生逐任务 merge commit；任务分支本身保持不动。合入和 continue 都校验任务 branch tip/worktree HEAD == approved_head；审核后新提交必须重开并复审。continue 要求 cherry-pick 已全部完成，且 batch 分支相对集成锚点新增的提交数与登记值一致。

同一审核窗口内 approved 的任务可按依赖批量线性集成；尽量等本窗口审核与修复全部收尾（不再有 done_dev/changes_requested）后再集成。若必须先合入以解锁依赖，未审核完的任务顺延到下一个统一窗口。每次集成后查看 batch_status；若解锁新 ready，回到阶段 2 作为**新的统一开发窗口**，全部开发完再统一审核，随后继续合入。这一阶段把**任务开发分支的提交合入该仓 batch 集成分支**；batch 分支以勘察确定的合入分支为起点，不要求主干。

全部任务 `merged`/`cancelled` 后，经用户确认，把 batch 集成分支合入各仓**合入分支**。交付模式与提交规范来自 `manifest.batch.config` 快照（阶段 1 固化）：`batch_deliver` 只按快照的 `deliver.commit.mode` 与 `global.commit.skill` 执行，不读取当前 config，也不接受命令行覆盖交付模式；已有快照时 `--config` 不改变行为。模式行为与冲突处理细节见 [reference.md](reference.md)。

交付流程：

```bash
# 1. 只读查看待交付提交、diff 与快照要求
python3 SCRIPTS/batch_deliver.py --workspace <ws> --batch <id> --plan
# 2. 主代理读取交付 diff，按快照 global.commit.skill（如有）生成提交信息文件
# 3. 交付（快照要求 message 时必填；single 必须 message）
python3 SCRIPTS/batch_deliver.py --workspace <ws> --batch <id> --message-file <path>
# 合入冲突：在提示的 worktree 解冲突并 git add -A（不要 commit）后
python3 SCRIPTS/batch_deliver.py --workspace <ws> --batch <id> --continue
```

`batch_deliver` 逐仓把 `batch_branch` 合入 `repos[].base`，方向固定为开发分支成果 → 合入分支，可与主干无关。

- `single` 首次交付必须由主代理按快照 skill 生成 message 并通过 `--message-file` 传入；缺少 message 时脚本会在改动工作区前拒绝。
- `default` 需要 merge commit 且快照有 `global.commit.skill` 时必须提供 message。
- 合入分支已被主工作区或其他 worktree 签出时直接复用该 worktree（要求干净），否则创建临时交付 worktree；成功后记录 `deliver_mode`、`deliver_pre_head`、`delivered_head`，幂等可重跑。

## 阶段 4：收尾

```bash
python3 SCRIPTS/batch_advance.py --workspace <ws> --batch <id> --to done
python3 SCRIPTS/batch_cleanup.py --workspace <ws> --batch <id>
```

先完成 `batch_deliver` 再 `--to done`。cleanup 仅处理 merged/cancelled：空 worktree 跳过，已有目录必须在平行根且已注册；逐任务保存、幂等。merged 分支须确认 `merged_head`（或旧布局下任务分支）已进 batch 集成分支；cancelled 仅 `branch -d`，失败保留并警告。保留 batch worktree/branch、manifest、history，无 purge。

## 并行与交付

多任务开发可并行，同一任务的审核 part 可并行；但同一开发窗口内所有任务必须**先全部 `done_dev`**，再进入统一审核，禁止开发一个任务就审一个。多任务修复也必须先全部修到 `done_dev`，再统一复审。所有状态脚本、commit、线性集成和交付由主代理串行执行。报告目录/分支/状态/review_round/各 HEAD/history、子代理结论、主工作区 status，并声明元数据已保留。

与 PR skill 的保留差异仅为：目录/旧布局、gh 与合入适配、上述依赖语义、合入分支默认当前分支、线性 cherry-pick 集成与最终 batch_deliver；通用 Review/Fix、HEAD 闸门、update/cancel 和 cleanup 契约一致。
