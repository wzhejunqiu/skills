# local-worktree-orchestrator 参考

编排以 [SKILL.md](SKILL.md) 为准；本文收纳环境、隔离、集成分支与排错。Review / Fix 产出规范见 [review-format.md](review-format.md) 与 [fix-format.md](fix-format.md)。

本 skill 不依赖 GitHub / gh：任务分支提交由 `batch_integrate` 线性 cherry-pick 进每仓 batch 集成分支，再由 `batch_deliver` 合回各仓合入分支。

同一 batch 采用**统一开发窗口 → 统一审核窗口**：先把本轮所有可开发任务开发到 `done_dev`，再统一审核；窗口未完成时 `task_review` 会拒绝提前审核单个任务。

## Workspace umbrella（多仓）

- 工作区根 = 会话给出的当前工作目录；传 `--workspace`，单仓可用 `--repo` 快捷方式。
- **workspace 必须是 git toplevel 或包含独立一级子仓的 umbrella**；在 monorepo 子目录（如 `packages/foo`）启动会发现 0 个仓库，请改传仓库根或使用 `--repo`。
- `workspace_discover.py`：根若是 git toplevel → `_root`；仅扫描**一级**子目录中的独立 git toplevel；无 `.git` 忽略；不递归。
- 子仓 id 默认取目录名并 sanitize；重名冲突稳定追加 `-2`；Unicode 目录名保留。
- `batch_init --repos '["api","web"]'` 必须是 discover 结果的子集；多仓未传 `--repos` 会报错。
- `batch_init` 会**逐仓**解析合入分支：省略 `--base` 时取该仓当前分支，作用于所有纳入仓；`--repo-base` 可按仓覆盖。
- 合入分支不要求是主干；当前分支无法确定（detached HEAD）或用户要求统一分支但未给出时，先向用户确认，禁止猜 `main` / `develop` / `master`；多仓当前分支不同时按各仓分别记录。
- `--base` 统一存分支名（自动去掉 `origin/`）；显式传 `origin/<base>` 会先 fetch，fetch 失败直接报错。
- batch 名同时用作分支名（如 `batch/foo`），不能用 `..`、`/a//b` 等路径样 id；元数据目录用 `branch_slug`（slug + hash），不会与 `batch/a-b` 冲突，但仍不要同时创建映射冲突的 batch。
- 任务必须带 `--repo-id`；git 操作在该仓 cwd。

## 路径与隔离

```text
$HOME/.local-worktree-orchestrator/<workspace-name>-<path-hash>/
├── config.yaml                                  # 项目级交付配置（可选）
├── batches/<batch-slug-hash>/{manifest.json,history/,review/,deliver/}
├── repos/<repo_id>/<branch-slug-hash>/          # batch 与任务 worktree
└── deliver/<repo_id>-<base-slug-hash>/          # 临时交付 worktree
```

- 平行根按 workspace 绝对路径哈希；同名不同路径不会共用目录。
- 任务 worktree 按 `repo_id + 分支 slug-hash` 隔离，`feat/a-b` 与 `feat/a/b` 不会撞目录。
- 禁止把 worktree 建到 `/tmp`（含 `/private/tmp`）或**任一本仓内部**；路径越界会直接拒绝。
- worktree 只隔离 git 跟踪文件。以下需单独处理：

| 类别 | 说明 | 处理 |
|---|---|---|
| 依赖目录 | `node_modules` / `.venv` / `vendor` 通常被忽略 | 每个 worktree 各装一次；复用包缓存 |
| 本地配置/凭证 | `.env`、`credentials.json` 多被 gitignore | 从主仓库复制；`ln -s` 时注意共用误改 |
| 开发服务器端口 | 默认端口写死会冲突 | 显式换端口（`PORT=` / `--port`） |
| 容器 | compose 工程名默认取目录名 | 固定了 `container_name` 的需改 `-p` 或覆盖文件 |
| 用户级数据目录 | `~/.config` / `XDG_*` 全局共享 | 环境变量指到 worktree 内；否则串行 |
| IDE | 同窗口切换目录会跟错索引 | 每个 worktree 单独开窗口 |

- **一个分支只能被一个 worktree 签出**。`task_start` 发现任务分支已被其他 worktree 占用会拒绝；`batch_deliver` 若合入分支已被主工作区或其他 worktree 签出，会复用该 worktree，要求其干净。

## 项目配置与 manifest 快照

`<平行根>/config.yaml` 按 workspace 隔离，不同项目互不影响；示例见 [config.example.yaml](config.example.yaml)。配置只在**勘察/立项**读取：勘察子代理读取 `workspace_discover.py` 输出的路径并输出“项目配置要求”，`batch_init` 读取后固化到 `manifest.batch.config`。**立项后一律以快照为准**，再改 config 不影响本 batch；要变更请新建 batch。

快照按配置文件层级保存：

```json
"batch": {
  "config": {
    "meta": {
      "path": "<实际读取的 config 路径；默认值时为 ''>",
      "source": "explicit | parallel-root | default",
      "captured_at": "<UTC ISO-8601>"
    },
    "global": {
      "commit": {
        "skill": ["storage-review"]
      }
    },
    "deliver": {
      "commit": {
        "mode": "default"
      }
    }
  }
}
```

- `meta` 只存快照来源，不属于配置树；`path` 为空、`source=default` 表示立项时未找到配置文件、按默认值固化。
- `global.commit.skill`：全局提交信息规范，不做代码审核。配置中可写字符串或字符串数组，快照统一归一化为数组。开发/修复/合入/交付冲突子代理在写 commit message 前必须加载该 skill；主代理生成交付提交信息时同样遵循。`global.commit.skills` 作为别名同样可用。
- `deliver.commit.mode`
  - `default`：交付保留 batch 分支提交。合入分支未前进时 `merge --ff-only`；无法快进时单次 `merge --no-ff`。
  - `single`：`merge --squash`，本次交付的全部改动在合入分支上只留一个 commit（即使 batch 分支有多个任务/子任务提交）。
- `deliver.commit.skill` 已提升为全局 `global.commit.skill`，继续写在 deliver 段会报错并提示迁移；`deliver.commit` 只保留 `mode`。
- `single` 模式首次交付必须通过 `--message-file` 传入 message（脚本不自动编造提交信息）；message 归档到 `<meta_dir>/deliver/<repo_id>-commit-message.txt`，`--continue` 自动复用。
- `single` 缺少 message 时，脚本会在 `merge --squash` 之前拒绝，不会弄脏合入分支。
- 支持的最小 YAML 子集：嵌套映射、`- ` 列表、`|` / `>` 块文本、引号、`#` 注释；不支持锚点、多文档和复杂 flow 语法。
- 读取顺序：显式 `--config` > `<平行根>/config.yaml` > `<平行根>/config.yml` > 默认值（`deliver.commit.mode=default`，无全局 commit skill）。
- 旧 manifest 没有 `batch.config` 时，首次 `task_start` / `task_finish` / `batch_deliver` 会按当前 config 自动补快照并持久化；此后同样只读快照。`--config` 仅在无快照时生效，有快照时忽略。
- `batch_deliver` 不再重新读取当前 config，也不接受命令行覆盖交付模式；模式与 message 要求全部来自快照。

## 集成分支与交付

- 每仓 `repos[].batch_branch` 从该仓 `repos[].base` 创建；**任务分支从 `batch_branch` 创建**，不是直接从 `base`。
- `task_start` 新任务：`git worktree add -b <task-branch> <wt> <batch_branch>`；已有分支则直接检出，但必须未被其他 worktree 占用。
- `batch_integrate` 在每仓 batch worktree 执行 `git cherry-pick <batch_branch>..<task_branch>`，把任务提交**线性摘取**到 batch 分支，不产生逐任务 merge commit；任务分支保持不动。按依赖拓扑序推进，依赖未 `merged/cancelled` 的任务不会合入。
- 一个任务可在同一任务分支上包含多个子任务提交；这些提交只留在本地任务分支，审核与合入按整个任务一次完成。有代码依赖的实现步骤应放在一个任务内，不要拆成多个 task。
- 统一审核窗口：同 batch 内不允许存在 ready/developing 任务，也不允许依赖已满足却仍 planned 的任务；受 `depends_on` 闸门阻塞的 planned 任务属于后续窗口，不阻塞本轮审核。
- 同一审核窗口内 approved 的任务可按依赖批量线性集成；集成后解锁的新 ready 任务进入**下一个统一开发窗口**，全部开发完再统一审核。
- `batch_integrate` 和 `--continue` 都核对任务分支 tip / 任务 worktree HEAD == `approved_head`；审核后新提交必须重开并复审。开始集成时会记录 `integrating_from_head` 与 `integrating_commits`，用于崩溃恢复、`--continue` 复核和 `--abort` 回滚。
- cherry-pick 冲突时任务 → `blocked`。冲突处理子代理只能在**该仓 batch worktree** 解冲突并执行 `git add . && git cherry-pick --continue`，然后由主代理 `--continue`；`--abort` 会 `git cherry-pick --abort` 并回滚到集成锚点，恢复 `approved`，且要求 batch worktree 干净、没有遗留 `CHERRY_PICK_HEAD`。
- 全部任务 `merged/cancelled` 后，经用户确认执行 `batch_deliver`：逐仓把 `batch_branch` 合入 `repos[].base`，成功后记录 `deliver_mode`、`deliver_pre_head`、`delivered_head`。
- 交付方向固定为 batch 集成分支 → 合入分支，与主干无关。`batch_deliver` 幂等：batch 已是 base 祖先，或 `delivered_head` 已在 base 历史上，直接跳过。
- `--plan` 只输出每仓待交付提交、`base...batch_branch` diff stat、审查命令和快照要求，不改动任何分支，适合先生成提交信息。
- `default` 模式优先 `merge --ff-only`（合入分支未前进则无合并提交），无法快进时退化为单次 `merge --no-ff`；此时可用 `--message-file` 指定 merge commit 信息，快照配置了 `global.commit.skill` 时必须提供。
- `single` 模式用 `merge --squash` 把本次交付压成一个 commit；提交信息由主代理按快照的 `global.commit.skill` 生成，经 `--message-file` 传入。
- 交付只读 `manifest.batch.config` 快照，不读取当前 `config.yaml`，也没有命令行模式覆盖；已有快照时 `--config` 仅打印忽略提示。
- 交付冲突时在该仓交付 worktree 解冲突；`default` 需 commit 后再 `--continue`，`single` 只需 `git add -A`（不要 commit）再 `--continue`，由脚本用归档 message 提交；放弃时 `git reset --hard HEAD`。
- 合入分支被其他 worktree 签出时复用该 worktree；否则创建 `deliver/` 下的临时交付 worktree，成功后移除。

## 任务修改 / 作废

- `task_update` 仅用于未开始任务（`planned`/`ready`）：可改 `--title`、`--scope`、`--acceptance`、`--depends-on`。
- **Local 没有 `task_update --base`**：合入分支属于 `repos[].base`，在 `batch_init` 时固定；batch 集成分支 `batch_branch` 也已从它创建。需要更换交付目标时应重建 batch，不要手工改 manifest。
- `task_cancel` 可标记任意未完成状态为 `cancelled`，会记录 `cancel_reason`；cancelled 满足依赖，但不会自动删除历史或 worktree。
- `blocked` 任务要先 `batch_integrate --abort` 回到 `approved`，再取消或重开。
- `task_start` 可重开 `done_dev` / `changes_requested` / `approved`；重开后 `approved_head` 清空，必须重新 finish/review。重开会让该任务回到 `developing`，整个 batch 的统一审核窗口随之后移；必须先把受影响任务一起修到 `done_dev`，再统一复审。

## Review / Fix 闸门

- **统一审核窗口**：审核前同 batch 内不得存在 `ready` / `developing` 任务，也不得存在依赖已满足却仍 `planned` 的任务；存在则 `task_review` 直接拒绝。受 `depends_on` 阻塞的 planned 任务除外。
- 仅 `done_dev` 可审核；仅 `approved` 可合入。
- 审核前：任务 worktree HEAD == `dev_head`；Review `Base` == 该仓 `batch_branch`；Review `Head` 是实际 sha 且匹配任务分支/HEAD；任务 `acceptance` 每条都在 `## Acceptance check` 中出现。
- PASS 冻结 `approved_head`；FAIL → `changes_requested`。`--pass/--fail` 只是可选断言，写错会被拒绝。
- 并行 part：固定 `<meta_dir>/review/R<n>-review-part<k>.md`，k 从 1 连续，finding 用 `R<n>-p<k>-<m>`，所有 part 同一 `Base`/`Head`。
- 主 Review 由脚本合并/归档；主代理只读脚本摘要。
- `review_round >= 10` 仍未通过时必须暂停并向用户请示。

## 常见报错速查

| 报错 | 常见原因 | 处理 |
|---|---|---|
| `工作区未发现任何 git 仓库` | 传了 monorepo 子目录或非仓库 | 改传仓库根，或用 `--repo` |
| `--repos 选择不在 discover 结果中` | id/path 拼错或未 discover | 先跑 `workspace_discover.py`，用输出中的 id |
| `目标目录已存在` / `分支已存在` | 同 batch 已初始化或目录残留 | 用 `batch_status` 接手；确认废弃后手工清理 |
| `分支 ... 已被 worktree 签出` | 同分支被另一 worktree 占用 | 用 `git worktree list` 定位；先移除或改用其他分支 |
| `合入分支不存在` | base 拼错或远端未 fetch | 检查 ref，或显式传 `--base/--repo-base` |
| `batch worktree 不存在` | 目录被移动/删除 | 恢复目录或重建 batch；不要手改 manifest 路径 |
| `batch worktree 不干净` | 解冲突后未提交或有临时文件 | 提交/丢弃改动后再合入 |
| `统一审核窗口未就绪：同 batch 仍有任务未完成开发` | 同批还有 ready/developing，或依赖已满足却仍 planned 的任务 | 先把这些任务 `task_finish` 到 `done_dev`；有代码依赖的步骤合并为一个 task，或把后续阶段拆独立 batch |
| `任务 worktree 在 task_finish 后又有新提交` | finish 后继续改代码 | `task_start` 重开 → `task_finish` → 重新审核 |
| `任务分支 tip ... 与 approved_head ... 不一致` | 审核后追加了提交 | 重新 `task_review`，不要绕过闸门 |
| `仍有未完成的 cherry-pick` | 冲突未解决或未执行 `git cherry-pick --continue` | 在提示的 batch worktree 解决并 `git add . && git cherry-pick --continue`，再 `--continue`；或 `--abort` |
| `review Base=... 与 batch 集成分支 ... 不一致` | Base 写成了 main/合入分支 | 改为该仓 `batch_branch`（可带 `@<sha>`） |
| `审核未覆盖任务验收项` | Acceptance check 漏列 acceptance | 逐条补齐并给出 met/not met 证据 |
| `review Head 必须是实际 sha` | 写了 `HEAD` 或过短 sha | 写入至少 7 位实际 commit sha |
| `拒绝删除 batch worktree` / `merged_head ... 不在 ... 上` | cleanup 保护或未真正合入 | 先完成 integrate/deliver；不要强删 batch |
| `找不到 manifest` | batch 名错误或工作区不对 | 用 `batch_status --workspace|--repo ... --batch ...` 定位 |
| `缺少交付 commit message` | 快照为 `single` 未传 message，或 `default` 需要 merge commit 且快照配置了 `global.commit.skill` | 先 `--plan` 看 diff，按快照 skill 生成 message 后传 `--message-file` |
| `配置快照 ... 非法` / `缺少 global.commit 或 deliver.commit` | manifest 被手工改坏，或旧快照字段不完整 | 修复快照后重试；无法修复时新建 batch；旧 manifest 首次操作会自动补快照 |
| `deliver.commit.skill 已提升为全局提交规范` | 仍在 deliver 段配置 skill | 移到 `global.commit.skill`；`deliver.commit` 只保留 `mode` |
| `没有待提交的 squash 交付变更` | `--continue` 时尚未 `git add`，或上次交付已完成 | 解决冲突后 `git add -A`；已完成则去掉 `--continue` 重跑（会幂等跳过） |

## worktree 维护

```bash
git -C <repo> worktree list
git -C <repo> worktree prune
git -C <repo> branch -vv
```

- `batch_cleanup` 只处理 `merged`/`cancelled`：先 prune；空 worktree 跳过；存在的目录必须位于平行根且已注册，否则拒绝；worktree 必须干净。
- `merged` 分支须确认已进 batch 集成分支后才允许安全删除；`cancelled` 分支仅 `branch -d`，失败保留并警告。
- 保留 batch worktree/branch、`manifest.json` 与 `history/`，无 purge 参数。
- 手工删除 worktree 前先确认没有未提交改动；删除后 `git worktree prune`，避免 manifest 记录悬空。

## 旧布局兼容

- v1 manifest（顶层 `repo`/`batch.branch`）仍可读；脚本会尝试旧平行根与旧 meta 目录。
- 旧布局的元数据在 batch worktree 内的 `_batch/` 下；新流程写到平行根 `batches/<slug-hash>/`。
- 新旧目录只做兼容读取，不要在同一 batch 上混用两套路径。
