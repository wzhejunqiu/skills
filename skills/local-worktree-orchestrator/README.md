# local-worktree-orchestrator

本地编排开发（git worktree + manifest 状态机），**不依赖 GitHub / gh**。Agent 执行以 [SKILL.md](SKILL.md) 和 scripts 为准；Review/Fix 格式见对应规范，环境与排错见 [reference.md](reference.md)。

## 要点

- Workspace umbrella v2：发现根仓 `_root` 与一级子仓，任务绑定 repo_id，每仓有独立 batch worktree。
- 主代理独占串行运行 scripts；子代理负责勘察、立项方案、开发、修复、只读审核和 batch 合入冲突处理。
- Local 依赖在 merged/cancelled 后才 ready/start；合入一批后解锁下一批，解锁的任务作为新的统一开发窗口。
- **统一开发窗口 + 统一审核**：同一 batch 先把本轮所有可开发任务开发到 `done_dev`，再统一审核；禁止开发一个任务就审一个。
- 有代码依赖的实现步骤放在一个任务内，在同一任务分支上分别本地 commit，不逐个合入；提交信息遵循快照中的 `global.commit.skill`（如有）。审核与合入以整个任务为单位一次完成。无依赖的并列任务（典型跨仓）才拆多个 task，并先全部开发完再统一审核。
- 每仓合入分支默认取该仓当前分支（不要求主干）；batch 集成分支从合入分支起步，任务开发分支从 batch 集成分支创建；`batch_integrate` 用 `git cherry-pick` 把任务提交线性摘取进 batch 集成分支（无逐任务 merge commit），最终由 `batch_deliver` 合回合入分支（优先 fast-forward）。

## 流程

```bash
SCRIPTS=<本 skill>/scripts
python3 $SCRIPTS/workspace_discover.py --workspace <ws>
python3 $SCRIPTS/batch_init.py --workspace <ws> --batch batch/foo \
  --repos '["api","web"]'
# 合入分支默认各仓当前分支；可 --base 统一指定或 --repo-base 逐仓指定
python3 $SCRIPTS/task_add.py --workspace <ws> --batch batch/foo --id T1 --repo-id api \
  --title "..." --scope '["src"]' --acceptance '["..."]' --depends-on ""
python3 $SCRIPTS/task_add.py --workspace <ws> --batch batch/foo --id T2 --repo-id api \
  --title "..." --scope '["src"]' --acceptance '["..."]' --depends-on ""
python3 $SCRIPTS/task_plan.py --workspace <ws> --batch batch/foo
python3 $SCRIPTS/batch_advance.py --workspace <ws> --batch batch/foo --to planned
python3 $SCRIPTS/batch_advance.py --workspace <ws> --batch batch/foo --to developing
# 统一开发窗口：所有 ready 任务先 task_start，子代理完成后逐个 finish 到 done_dev
python3 $SCRIPTS/task_start.py --workspace <ws> --batch batch/foo --task T1
python3 $SCRIPTS/task_start.py --workspace <ws> --batch batch/foo --task T2
# 子代理在各自任务 worktree 开发并 commit
python3 $SCRIPTS/task_finish.py --workspace <ws> --batch batch/foo --task T1
python3 $SCRIPTS/task_finish.py --workspace <ws> --batch batch/foo --task T2
# 统一审核：审核子代理为每个任务写 part；本轮可开发任务全部 done_dev 后才允许审核
# （受 depends_on 阻塞、仍未 planned 的任务属于后续窗口，不阻塞本轮）
python3 $SCRIPTS/task_review.py --workspace <ws> --batch batch/foo --task T1 \
  --part-dir <meta_dir>/review
python3 $SCRIPTS/task_review.py --workspace <ws> --batch batch/foo --task T2 \
  --part-dir <meta_dir>/review
python3 $SCRIPTS/batch_advance.py --workspace <ws> --batch batch/foo --to integrating
# 每次合入一个 approved 任务；按依赖顺序重复调用
# 冲突时在该 batch worktree 解决后 git add . && git cherry-pick --continue，
# 再 batch_integrate --task <id> --continue
python3 $SCRIPTS/batch_integrate.py --workspace <ws> --batch batch/foo
python3 $SCRIPTS/batch_integrate.py --workspace <ws> --batch batch/foo
# 全部 merged/cancelled 后，查看交付计划并按快照的 global.commit.skill 生成 message
python3 $SCRIPTS/batch_deliver.py --workspace <ws> --batch batch/foo --plan
# 把 batch 分支合入各仓合入分支（按 manifest 快照的 deliver.commit.mode 执行）
python3 $SCRIPTS/batch_deliver.py --workspace <ws> --batch batch/foo \
  --message-file /tmp/commit-message.txt
python3 $SCRIPTS/batch_advance.py --workspace <ws> --batch batch/foo --to done
python3 $SCRIPTS/batch_cleanup.py --workspace <ws> --batch batch/foo
```

单仓可用 `--repo <path>` 代替 `--workspace`；`--base` / `--repo-base` 省略时取该仓当前分支。`task_plan` 不改 phase，必须显式 advance planned。

## 修改、取消与重开

- 未开始任务：`task_update.py --task T1 --title/--scope/--acceptance/--depends-on`。
- 取消：`task_cancel.py --task T1 --reason "..."`；cancelled 可满足依赖，不自动删除历史。
- done_dev/changes_requested/approved 可用 task_start 重开。blocked 必须先 `batch_integrate --abort`，再取消或重开。
- 修复：`task_finish.py --fix-notes-file <path>`；fixed 必须在 reviewed_head 上追加提交，全部 wontfix/deferred 可零提交。

## 审核与 HEAD 闸门

- 统一审核窗口：同 batch 仍有 ready/developing，或依赖已满足却仍 planned 的任务时，`task_review` 拒绝提前审核；先把本轮可开发任务全部 finish 到 done_dev（受 depends_on 阻塞的 planned 任务除外）。
- 并行审核固定 `<meta_dir>/review/R<n>-review-part<k>.md`，finding 为 `R<n>-p<k>-<m>`；单文档审核用 `--notes-file`。多任务同轮时按任务分别准备 part 目录。
- task_review 自动按 Verdict 流转并记录 reviewed_head；PASS 冻结 approved_head，不需要主代理预判 `--pass/--fail`。
- 审核闸门要求 Review `Base` 等于该仓 batch 分支、`Head` 为实际 sha、Acceptance check 逐条覆盖任务 acceptance；缺项直接拒绝归档。
- finish 后、审核后或 approved 后的新提交都必须重开并重新 finish/review；batch_integrate 和 continue 都核对 approved_head。
- 线性集成用 `CHERRY_PICK_HEAD` 判定冲突：冲突时任务 → `blocked`，在 batch worktree 解冲突并 `git cherry-pick --continue` 后再 `--continue`；`--abort` 回滚到集成锚点并恢复 `approved`。
- Review/Fix 完整字段见 [review-format.md](review-format.md) 与 [fix-format.md](fix-format.md)。

## 项目配置

每个 workspace 在平行根有自己的 `config.yaml`，不同项目互不影响；可直接参考 [config.example.yaml](config.example.yaml)：

```yaml
global:
  commit:
    skill: storage-review      # 可选；任务 worktree 提交与交付提交都遵循
deliver:
  commit:
    mode: single               # default（默认）| single
```

配置只在**勘察/立项**读取，立项时按 `global` / `deliver` 层级固化到 `manifest.batch.config` 快照；**立项后一律以快照为准**，再改 config 不影响本 batch，要变更需新建 batch。

- `global.commit.skill` 是全局提交信息规范：子代理在任务 worktree 内开发/修复/合入提交、主代理生成交付提交信息时都要加载遵循（不做代码审核），通常提供 commit message 规范。
- `deliver.commit.mode=default`：交付保留 batch 分支全部提交（优先 ff，无法快进时单次 merge commit；merge commit 信息可用 `--message-file` 指定）。
- `deliver.commit.mode=single`：`merge --squash`，本次交付在合入分支只留一个 commit；首次交付必须由主代理按快照的 `global.commit.skill`（如有）生成 message 并经 `--message-file` 传入并归档，`--continue` 自动复用。
- `batch_deliver` 只读快照，不读取当前 config，也不接受命令行覆盖交付模式。
- 读取顺序：`--config` > `<平行根>/config.yaml` > `<平行根>/config.yml` > 默认值；`--config` 仅用于立项或旧 manifest 补快照。详见 [reference.md](reference.md)。

## 目录与清理

```text
$HOME/.local-worktree-orchestrator/<workspace-normalized-hash>/
├── config.yaml                                   # 项目级配置（立项时固化为 manifest 快照）
├── batches/<batch-slug-hash>/{manifest.json,history/,review/,deliver/}
└── repos/<repo_id>/<branch-slug-hash>/
```

cleanup 只处理 merged/cancelled，逐任务幂等保存。merged 分支须确认 `merged_head` 已在 batch 集成分支上（旧布局兼容任务分支祖先判定）；cancelled 分支只安全 `-d`。保留 batch worktree/branch、manifest 和 history，无 purge。

## 测试

```bash
python3 -m unittest discover -s tests -v
```
