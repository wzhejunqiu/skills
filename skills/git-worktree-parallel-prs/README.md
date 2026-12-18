# git-worktree-parallel-prs

按编排流程用 git worktree + manifest 状态机落地 **GitHub PR**。依赖 `gh`。

Agent 执行以 [SKILL.md](SKILL.md) 与 `scripts/` 为准；本文给人快速上手。调用本 skill 即按编排流程完成。详情与排错见 [reference.md](reference.md)。Review / Fix 产出规范见 [review-format.md](review-format.md) 与 [fix-format.md](fix-format.md)。

## 1. 这是什么

按编排把工作拆成任务（每个对应一条分支 / 一个 PR）并落地。强耦合、需要一起评审的步骤放在一个 task 内多次提交；只有可独立验收/合入的并列改动才拆多个 task：

- **Workspace umbrella（v2）**：以会话工作区为锚，`workspace_discover` 发现根仓/`_root` 与一级子仓；任务绑 `repo_id`
- 各建独立 **git worktree**（落在 `~/.parallel-pr-worktree/<ws>/repos/<repo_id>/…`）
- **主代理独占** `scripts/*.py`；**子代理**执行勘察/立项方案/开发/审核/修复等并汇报
- **依赖窗口 + 统一开发/发布/审核**：同一 batch 按 `depends_on` 划分窗口；本轮可开发任务全部完成开发与 PR 发布（`published`）后统一审核，禁止开发一个任务就审一个。依赖未满足的任务属于下一窗口，不阻塞本轮
- 审核通过并经用户确认后，由主代理执行 **`pr_merge.py`**（内部 `gh pr merge`，按任务仓）；`mode=ask` 时由主代理按改动决定合入方式，`mode=auto` 时无需逐次确认且缺省 method 取快照。合入解锁的任务进入下一轮窗口
- **项目配置**（可选）：`<平行根>/config.yaml` 的 `global.commit.skill` 与 `global.merge.mode/method` 在立项时固化为 `manifest.batch.config` 快照

与 Local 版（local-worktree-orchestrator）的差异见 [reference.md](reference.md) 的 Workspace umbrella / 合入说明：本 skill 走 GitHub 发布与远端 PR 合入（`gh pr merge`），Local 版用 `batch_integrate`/`batch_deliver` 本地合并；本 skill 的 `depends_on` 不闸 `task_start` 且支持同仓 stacked 起点，Local 版在 `task_start` 就做依赖闸。两边都按依赖划分统一审核窗口（本地：`done_dev`；PR：`published`），依赖未满足的任务都不阻塞本轮。通用 Review/Fix、HEAD 闸门、update/cancel 和 cleanup 契约一致。

## 2. 角色分工

| 角色 | 做什么 |
|------|--------|
| 主代理 | 编排：独占串行跑全部 `SCRIPTS/*.py`、起子代理、确认合入、据汇报推进状态机 |
| 勘察子代理 | 解读 discover + 各仓状态，汇报**要改哪些 repo**（不跑脚本） |
| 立项子代理 | 给出 `repos` 子集 + 含 `repo_id` 的任务表（不跑脚本） |
| 开发子代理 | 在任务 worktree 写代码并提交，汇报完成状态 |
| 修复子代理 | 按落盘 review 修改并提交，汇报 fix |
| 审核子代理 | 只读审 diff；可多个 part 并行，各写 `<meta_dir>/review/R<n>-review-part<k>.md` |
| 脚本合并 | `task_review.py --part-dir` 校验并合并 part，按 Verdict 自动流转 |
| 合入处理子代理 | 仅 `blocked` 时排除冲突/checks 阻塞并汇报（不跑 `pr_merge`） |

**凡修改文件只在任务 worktree 内；Fix notes 写 `<meta_dir>/R<n>-fix.md`，不写进 worktree 或主工作区。** 默认禁止改主工作区任何文件，除非用户明确要求。

任务定义的修改（`task_update.py`）与作废（`task_cancel.py`）同样只由主代理执行；`cancelled` 不会自动关闭 PR。

## 3. 端到端流程

```mermaid
flowchart TD
  survey[勘察子代理汇报] --> initPlan[立项子代理方案]
  initPlan --> initScripts["主代理 batch_init / task_add / task_plan / advance planned+developing"]
  initScripts --> devWindow["统一开发窗口：本轮任务（依赖已满足）task_start → 开发 → task_finish 到 done_dev"]
  devWindow --> pubWindow["统一发布窗口：逐个 task_publish 到 published"]
  pubWindow --> review[统一审核子代理（本轮全部 published 后，可拆 part 并行）]
  review --> taskReview[主代理逐个 task_review --part-dir 脚本合并]
  taskReview -->|fail| fix[统一修复：仅 changes_requested 任务]
  fix --> fixPub["task_finish --fix-notes-file + task_publish"]
  fixPub --> review
  taskReview -->|pass| userConfirm[用户确认合入]
  userConfirm --> merge[主代理 pr_merge 串行]
  merge -->|blocked| unblock[合入处理子代理]
  unblock --> mergeContinue[主代理 pr_merge --continue]
  mergeContinue --> merge
  merge -->|全部 merged| donePhase[主代理 advance done + cleanup]
```

## 4. 目录约定

```text
$HOME/.parallel-pr-worktree/<workspace-name>-<path-hash>/
├── config.yaml                          # 项目级配置（立项时固化为 manifest 快照）
├── batches/<batch-id>-<hash>/
│   ├── manifest.json
│   ├── manifest.lock
│   └── history/<task-id>/R<n>-review.md | R<n>-fix.md
└── repos/<repo_id>/<branch>-<hash>/    # 任务 worktree（hash 防同名分支撞目录）
```

平行根与 batch 目录都带 hash：不同路径（`/a/b-c` vs `/a/b/c`）、不同 batch id（`batch/a-b` vs `batch/a/b`）不会撞目录。旧的无 hash 布局仍可读可跑，其 worktree/history 留在原平行根下。

## 4.1 项目配置（config.yaml）

每个 workspace 在平行根有独立 `config.yaml`（可选，示例见 [config.example.yaml](config.example.yaml)），只支持 `global` 层级：

```yaml
global:
  commit:
    skill: storage-review   # 可选：任务 worktree 提交前须加载的提交信息规范
  merge:
    mode: ask               # ask：合入前向用户确认（默认）；auto：授权主代理自行合入
    method: squash          # squash | merge：仅 mode=auto 时作为 pr_merge 缺省
```

`batch_init` 读取并固化到 `manifest.batch.config` 快照，立项后以快照为准；旧 manifest 首次 `task_start`/`task_finish`/`pr_merge` 会自动补快照。读取顺序：`--config` > `<平行根>/config.yaml` > `config.yml` > 默认值。`mode=auto` 仅免除逐次确认，不跳过审核、依赖与状态机；`method` 仅在 `mode=auto` 时作为缺省，`mode=ask` 时由主代理按改动决定并通过 `pr_merge --method` 传入；非 `global` 字段（如 `deliver`）会报错。

## 5. 常用命令

`<anchor>` 为 `--workspace <ws>` 或 `--repo <path>`（二选一）；所有脚本调用都必须带 `<anchor>` 与 `--batch <id>`。

```bash
SCRIPTS=<本 skill>/scripts
python3 $SCRIPTS/workspace_discover.py --workspace <ws>
# 需要显式配置文件时：--config <path>
python3 $SCRIPTS/batch_init.py --workspace <ws> --batch batch/foo --repos '["api","web"]'
# 合入分支默认各仓当前分支，不要求是主干；可 --base 统一指定或 --repo-base 逐仓指定
# 项目配置默认读 <平行根>/config.yaml；显式指定：--config <path>
python3 $SCRIPTS/task_add.py --workspace <ws> --batch batch/foo --id T1 --repo-id api \
  --title "..." --scope '["src"]' --acceptance '["..."]'
python3 $SCRIPTS/task_add.py --workspace <ws> --batch batch/foo --id T2 --repo-id api \
  --title "..." --scope '["src"]' --acceptance '["..."]'
python3 $SCRIPTS/task_plan.py --workspace <ws> --batch batch/foo
python3 $SCRIPTS/batch_advance.py --workspace <ws> --batch batch/foo --to planned
python3 $SCRIPTS/batch_advance.py --workspace <ws> --batch batch/foo --to developing
# 统一开发窗口：本轮可开发任务（依赖已满足）start → 开发 → finish 到 done_dev
python3 $SCRIPTS/task_start.py --workspace <ws> --batch batch/foo --task T1
python3 $SCRIPTS/task_start.py --workspace <ws> --batch batch/foo --task T2
python3 $SCRIPTS/task_finish.py --workspace <ws> --batch batch/foo --task T1
python3 $SCRIPTS/task_finish.py --workspace <ws> --batch batch/foo --task T2
# 统一发布窗口：本轮全部 done_dev 后逐个 task_publish 到 published
python3 $SCRIPTS/task_publish.py --workspace <ws> --batch batch/foo --task T1
python3 $SCRIPTS/task_publish.py --workspace <ws> --batch batch/foo --task T2
# 统一审核：本轮全部 published 后，子代理为每个任务写 part，脚本逐个合并
python3 $SCRIPTS/task_review.py --workspace <ws> --batch batch/foo --task T1 \
  --part-dir <meta_dir>/review
python3 $SCRIPTS/task_review.py --workspace <ws> --batch batch/foo --task T2 \
  --part-dir <meta_dir>/review
python3 $SCRIPTS/batch_status.py --workspace <ws> --batch batch/foo
# 单仓快捷仍可用 --repo <path>（与 --workspace 二选一）
```

`task_review --part-dir` 不需要 `--pass`/`--fail`：脚本先校验统一审核窗口（本轮仍有 `developing`/`done_dev`，或依赖已满足却仍 `planned`/`ready` 时拒绝；依赖未满足的任务属于下一窗口，不阻塞），再校验 part 目录必须是 `<meta_dir>/review`、本地 dev_head、远端 headRefOid、Review Head、Base 与任务合入分支一致、任务 acceptance 逐条覆盖，最后按合并后的 Verdict 自动流转（PASS → approved 并冻结 approved_head，FAIL → changes_requested），主代理只读摘要。多任务同轮时按任务分别准备 part 目录，避免同名文件互相覆盖。

**合入分支与开发分支**：勘察时确定合入分支（默认各仓当前分支）与开发分支（任务 worktree 分支，从合入分支创建）；合入方向固定为开发分支 → 合入分支，不要求主干。任务分支起点本地 ref 优先，其次 `origin/<base>`；合入分支需在远端存在才能开 PR。当前分支无法确定（detached HEAD）或用户要求统一分支但未给出时，先向用户确认；多仓当前分支不同时按各仓分别记录。

finish/publish/approve 后的新提交不得沿用旧结果：done_dev/published/approved 均可由 task_start 重开；pr_merge 同时核对本地与远端 approved_head。blocked 若需新提交，先 `pr_merge --abort` 再重开复审；只有 `changes_requested` 重开才是修复轮（要 fix notes），其余重开按新一轮开发处理。

rebase/reset/换基改写历史后：`task_update --base <新 base>`（如需；approved 会作废批准并回退 published）→ 子代理在任务 worktree 完成 rebase/merge → `task_start --task T1 --fresh` 清空 HEAD 锚点 → `task_finish`（merge-base 起点）→ `task_publish --force-with-lease` → 重新 review。详见 reference.md 的 Stacked PR 一节。

未开始任务改定义：`python3 $SCRIPTS/task_update.py <anchor> --batch batch/foo --task T1 --title/--scope/--acceptance/--depends-on/--base`；已开始任务仅可改 base，且 approved/blocked 改 base 会作废批准。
放弃任务：`python3 $SCRIPTS/task_cancel.py <anchor> --batch batch/foo --task T1 --reason "..."`（标记 `cancelled`，不自动关闭 PR）。
合入重试：`pr_merge --continue` 缺省沿用上次 `--method`/`--delete-branch`。
合入：`python3 $SCRIPTS/pr_merge.py <anchor> --batch <id>`。`mode=ask` 时先向用户确认，并由主代理按改动选择 `--method`；`mode=auto` 可直接执行，省略 `--method` 时取快照 `global.merge.method`。

## 6. 测试

```bash
python3 -m unittest discover -s tests -v
```
