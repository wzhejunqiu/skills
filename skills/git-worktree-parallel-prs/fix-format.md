# 代码审核产出 Markdown 规范（Fix）

版本：v1.0
适用范围：本 skill 的 `R<n>-fix.md`，以及需要逐条回应代码审核结论的仓库。
配套文档：Review 产出见 [review-format.md](review-format.md)。

目标：**逐条闭环、状态可审计、未修项有归属，且不依赖会漂移的行号。**

---

## 1. 设计原则

1. **一条 finding 一条回应**：ID 与 Review 一一对齐，不合并、不遗漏。
2. **状态明确**：`fixed` / `wontfix` / `deferred`，不允许模糊表述。
3. **修复可验证**：`fixed` 必须给出 `Test`；`wontfix`/`deferred` 必须给出 `Note`。
4. **锚点稳定**：引用 Review 的 `Snippet` 或 commit diff，不把旧行号当作唯一证据。
5. **不改历史**：Review 文件不因修复而回改；Fix 只追加本轮回应。
6. **机器可校验**：固定标题、固定字段、固定枚举。

---

## 2. 文件与命名

| 产出 | 路径 |
|---|---|
| Fix | `history/<task-id>/R<n>-fix.md` |
| 对应 Review | `history/<task-id>/R<n>-review.md` |

- 临时 Fix notes 写 `<meta_dir>/R<n>-fix.md`，由 `task_finish --fix-notes-file` 归档到 `history/<task-id>/R<n>-fix.md`；不要写进任务 worktree 或主工作区。

- `n` 必须与 Review 的轮次一致。
- 编码 UTF-8，换行 LF，文件末尾保留一个换行。

---

## 3. 语言约定

- 字段名、枚举值、文件名、ID 用英文。
- 正文、Change、Test、Note 用中文；跨团队仓库可整篇英文，但同一仓库内保持一致。
- 路径、命令、代码、报错信息保持原文。

---

## 4. Fix 文档结构

````markdown
# Fix R1 — T1

- Review: history/T1/R1-review.md
- Overall: partial
- Base: feature/target@3f2a1c9
- Head: feat/login@c1d2e3f
- Date: 2026-12-04T11:20:00+08:00

## Responses

### R1-1: 空密码输入触发 AttributeError

- Status: fixed
- Commit: 9a8b7c6
- Change: 入口增加空值校验，空字符串与 None 均返回 401；原 Snippet 已改为提前返回。
- Test: `pytest tests/test_login.py -k empty_password` → passed
- Note: 无

### R1-2: 并发扣款验收缺少测试

- Status: deferred
- Commit: -
- Change: 未修改
- Test: 未运行
- Note: 依赖压测环境，已建 issue #456，owner=@alice，deadline=2026-12-15

## Unresolved

| ID | Status | Owner | Deadline | Tracking |
|---|---|---|---|---|
| R1-2 | deferred | @alice | 2026-12-15 | #456 |

## Verification

- [x] `pytest` — 13 passed
- [ ] 并发验收 — 待 R2
````

### 4.1 顶层元数据

| 字段 | 必填 | 说明 |
|---|---|---|
| `Review` | 是 | 对应 Review 文件路径 |
| `Overall` | 是 | `complete` / `partial` / `blocked` |
| `Base` | 建议 | 修复前 base 与 sha |
| `Head` | 建议 | 修复后 head 与 sha |
| `Date` | 可选 | ISO 8601 时间 |

`Overall` 定义：

- `complete`：本轮所有 finding 均为 `fixed`。
- `partial`：存在 `wontfix`/`deferred`，但已明确归属与期限。
- `blocked`：存在无法继续处理的外部阻塞，需在 `Unresolved` 说明。

### 4.2 Responses（固定章节）

每个 Review finding 对应一个 `### R<n>-<k>: <短标题>` 小节；并行审核时使用 `### R<n>-p<k>-<m>: <短标题>`。短标题可省略，但 ID 必须保留且原样使用。

| 字段 | 必填 | 说明 |
|---|---|---|
| `Status` | 是 | `fixed` / `wontfix` / `deferred` |
| `Commit` | `fixed` 必填 | 修复提交 sha |
| `Change` | 是 | 改了什么；不改代码时说明原因 |
| `Test` | `fixed` 必填 | 验证命令与结果，必须非空 |
| `Note` | `wontfix`/`deferred` 必填 | 理由；`wontfix` 应含批准人，`deferred` 应含 owner/deadline/跟踪链接；脚本只强制非空 |

### 4.3 Unresolved（固定章节）

列出所有未 `fixed` 的 finding：

| ID | Status | Owner | Deadline | Tracking |
|---|---|---|---|---|
| R1-2 | deferred | @alice | 2026-12-15 | #456 |

- `wontfix` 的 Note 应说明批准人；`deferred` 的 Note 应说明 owner 与 deadline。脚本只强制 Note 非空，归属信息由审核方复核。
- 没有未修项时写 `无`。

### 4.4 Verification（固定章节）

汇总本轮实际运行的验证命令：

```markdown
## Verification

- [x] `pytest` — 13 passed
- [ ] 并发验收 — 待 R2
```

---

## 5. 对齐与行号漂移处理

- Fix 必须覆盖本轮 Review 的**全部** finding ID，不得遗漏。
- 不允许 Fix 引入 Review 中不存在的 `R<n>-<k>` 或 `R<n>-p<k>-<m>`。
- 并行审核时，主 Review 的 finding ID 形如 `R<n>-p<k>-<m>`；Fix **原样使用**该 ID，不重编号、不按 part 拆成多个 Fix 文档。
- 可在 `Note` 中标注来源 part（如 `Part 1 / security`），便于追溯。
- Review 的 `Location` 是评审时快照；修复导致行号变化时：
  1. 用 Review 的 `Snippet` 在修复后的代码中搜索原位置；
  2. 在 `Change` 中说明“原 Snippet 已移动/删除/改写”；
  3. 引用 commit sha 或 diff 作为新证据；
  4. **不回改历史 Review 文件**。
- 同一文件多个 finding 时，按 `Snippet` 与 `Commit` 区分，不按旧行号排序。

---

## 6. 机器校验规则（Fix）

| 规则 | 要求 |
|---|---|
| 标题 ID 格式 | `R<n>-<k>` 或 `R<n>-p<k>-<m>`，后接可选 `: 短标题` |
| 顶层字段 | `Review`、`Overall` 必填 |
| ID 覆盖 | 覆盖 Review 全部 ID，且不引入额外 ID |
| ID 唯一 | 同一 finding 不得重复回应 |
| Status 枚举 | `fixed` / `wontfix` / `deferred` |
| Change | 每条回应必填（不改代码时说明原因） |
| fixed 必填 | `Commit`、`Test` 非空 |
| wontfix/deferred 必填 | `Note` 非空（理由/owner/deadline） |
| Unresolved | 存在未 `fixed` 项时必须有该章节，且每个未修 ID 都在表中出现 |
| Verification | 必须有 `## Verification` 章节，汇总本轮实际运行的验证命令 |
| Overall 一致性 | `complete` 当且仅当全部 `fixed`；存在 `wontfix`/`deferred` 时必须为 `partial`/`blocked` |

现有 `task_finish.py --fix-notes-file`（需 `<anchor> --batch <id> --task <id>`）已按上表校验：`Review`/`Overall` 必填、ID 覆盖与唯一、Status 枚举、`Change` 必填、`fixed` 的 `Commit`/`Test`、`wontfix`/`deferred` 的 `Note`、未修项的 `## Unresolved` 归属、`## Verification` 章节，以及 `Overall` 与 Status 的一致性。含 `fixed` 项时必须相对上轮 `reviewed_head` 追加至少一个提交；全部 `wontfix`/`deferred` 且无代码改动时允许零提交。所有格式、HEAD、工作区和归档目标预检通过后才会写 Fix/manifest。

---

## 7. 反模式

- 用“已处理”“应该没问题”代替 `Status` 与 `Test`。
- 把多个 finding 合并成一条回应。
- `fixed` 不写 commit 或 Test。
- `wontfix` 不写理由/批准人；`deferred` 不写 owner/deadline（脚本只校验 Note 非空，审核方仍需复核）。
- 修复后回改历史 Review 的行号或 Snippet，导致跨轮证据不一致。
- 用旧行号声称“已修复”，但未给出 commit 或新 Snippet。

---

## 8. 与 Review 的衔接

- Review 定义问题与验收；Fix 定义处理结果与证据。
- `R<n>-<k>` 是唯一对齐键。
- Fix 子代理只读 `last_review_path` 指向的主 review 文件；不要依赖 manifest 的 `last_review_notes`，它只是短摘要。
- 主 review 由 `task_review.py --part-dir` 合并生成；Fix 不需要逐个读取 part 文档，除非需要追溯某个 finding 的来源 part。
- 统一修复窗口内，修复必须兼顾同窗口其它已批准任务的契约；若跨任务接口变化，先重开受影响任务并重新 finish/publish，再统一复审。
- 下一轮 Review 应复核 Fix 中 `wontfix`/`deferred` 的合理性，以及 `fixed` 的回归情况。
- 连续多轮未闭环时，按 Review 规范暂停并向用户请示。

---

## 9. 未启用项

- 不使用 YAML front matter；未来可用 `R<n>-fix.json` 作为机器可读 sidecar。
- `task_cancel` / Fix 不自动关闭或操作 PR。
