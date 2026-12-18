# Review 产出规范

适用于 `history/<task-id>/R<n>-review.md` 与 `<meta_dir>/review/R<n>-review-part<k>.md`。目标：固定格式、机器可校验、多轮可追溯。

## 命名与语言

- n = 当前 `review_round + 1`；主 Review 和 Fix 使用同一 n。
- part 编号 k 从 1 连续到 N；part finding ID 为 `R<n>-p<k>-<m>`，单审核为 `R<n>-<k>`。
- 字段名、枚举、文件名和 ID 用英文；正文用中文；路径、命令、代码、报错保持原文。
- UTF-8/LF；历史不覆盖，`--force` 仅用于明确纠正误写。

## 主 Review

```markdown
# Review R1 — T1
- Verdict: FAIL
- Base: batch/foo@<sha>
- Head: batch-foo-t1@<sha>
- Scope: src/a.py
- Acceptance: 登录失败返回 401

## Summary
发现 1 个 blocker。

## Findings
### R1-1: 空输入触发异常
- Severity: blocker
- Category: correctness
- Location: src/a.py:42
- Snippet: `password = password.strip()`
- Summary: 空输入触发异常
- Detail: None 上调用 strip
- Suggestion: 校验并返回 401
- Evidence: 可选，实际复现证据
- Verification: 可选，修复后的验证方式

## Acceptance check
- [ ] 登录失败返回 401: not met — 当前返回 500

## Verification
- [x] `pytest tests/test_a.py` — 1 failed
```

顶层 Verdict/Base/Head/Scope/Acceptance 和 Summary/Findings/Acceptance check/Verification 均必填，Acceptance check 至少一条。

- `Base` 必须是该任务所在仓的 batch 集成分支（`repos[].batch_branch`，通常为 `batch/<name>`）。可写 `<batch_branch>`、`<batch_branch>@<sha>` 或纯 sha；脚本会核对 ref 名与 batch 分支一致。
- `Head` 必须是评审时的实际 commit sha（至少 7 位）或 `<branch>@<sha>`，禁止写 `HEAD`；脚本会核对任务 HEAD 与分支。
- `Acceptance check` 必须逐条覆盖任务的 acceptance（归一化空白后逐项包含）；缺项会被脚本拒绝。

Finding 必填 Severity、Category、Location、Snippet、Summary、Detail、Suggestion。Location 为 `path:line` 或 `path:start-end`，必须是仓库相对路径；Snippet 是评审时原文，修复导致行号漂移时不回改历史。

Severity：`blocker`/`major`/`minor`/`nit`。Category：`correctness`、`security`、`api`、`concurrency`、`performance`、`reliability`、`maintainability`、`test`、`observability`、`compatibility`、`style`、`docs`。

## Verdict 规则

- 存在 blocker/major，或验收项有 `: not met`/`: 未满足`/`: 未达成` → FAIL。
- FAIL 至少一条 finding；验收缺口本身也应落成 finding。
- 仅 minor/nit 且验收全 met → PASS；PASS 无 finding 时 Findings 写 `none`。
- 证据文本中提到历史“not met”不算当前未达标；只看验收项冒号后的标记。
- 脚本按 Verdict 自动流转；`--pass/--fail` 仅是可选断言。

## 并行 part

```markdown
# Review R1 Part 1 — T1 — security
- Part: 1/2
- Focus: security
- Verdict: PASS
- Base: batch/foo@<sha>
- Head: batch-foo-t1@<sha>
- Scope: src/auth
- Acceptance: 空令牌返回 401

## Summary
未发现阻断问题。

## Findings
none

## Acceptance check
- [x] 空令牌返回 401: met — 测试通过

## Verification
- [x] `pytest tests/test_token.py` — 4 passed
```

- 所有 part 必须同一 Base/Head；文件名、Part 和 finding 前缀中的 k 必须一致。
- 统一审核窗口内多任务时，审核子代理还要做跨任务一致性检查：接口/数据契约、命名、重复实现、错误码、迁移顺序、共享配置是否冲突。跨任务问题归入所属任务的 finding；无法归属时写入主要受影响任务，并在 Summary 说明涉及任务。
- 子代理只写自己的 part，不写 history/主 Review，不改代码。
- 唯一合并入口：`task_review.py --part-dir <meta_dir>/review`；禁止手工或子代理合并。
- 脚本保留全部 ID 和 not met 行，生成 Part results；任一 part FAIL 则主 Review FAIL。
- 归档前统一预检，manifest 仅存短摘要；主代理只读脚本摘要。

第 n 轮复核上轮 findings 和增量 diff。`review_round >= 10` 仍未通过时暂停请示用户。

## 机器校验规则（Review）

`task_review.py` 在归档前依次校验，任一失败即拒绝并保留原状态：

- 任务状态必须为 `done_dev`，任务 worktree HEAD 必须等于 `dev_head`。
- 顶层 `Verdict` 只能是 `PASS`/`FAIL`；`Base`/`Head`/`Scope`/`Acceptance` 与 `Summary`/`Findings`/`Acceptance check`/`Verification` 均必填。
- `Acceptance check` 至少一条 `- [ ]`/`- [x]`；任务 `acceptance` 每项都必须出现在该段。
- finding 标题轮次必须为当前 `R<n>`，ID 不重复；必填 Severity/Category/Location/Snippet/Summary/Detail/Suggestion；`Location` 匹配 `path:line`/`path:start-end`；`Severity`/`Category` 必须在枚举内。
- `FAIL` 至少一条 finding，且至少一个 `blocker`/`major` 或验收 `not met`；`PASS` 不得含 `blocker`/`major` 或 `not met`，无 finding 时 `Findings` 写 `none`。
- `Base` 解析出的 ref 必须等于该仓 `batch_branch`；纯 sha 仅作为等价写法。
- `Head` 必须是实际 sha（至少 7 位），且与任务分支/HEAD 匹配。
- part 模式：文件名、`Part: k/N`、finding 前缀 `R<n>-p<k>-` 必须一致；k 从 1 连续；所有 part 的 `Base`/`Head` 必须相同；合并后再次断言 finding 集合、`not met` 行与 Part results 行。
- 并行模式的主 Review 只能由脚本合并生成；单文档模式由脚本校验后归档。主代理或子代理不得手工编辑主 Review。

## 反模式

- 用 `Head: HEAD` 或 1-2 位短 sha 逃避锁定提交。
- `Base` 写成 `main`/合入分支，而不是该仓 batch 分支。
- 多条 acceptance 只写一行“全部通过”，导致覆盖校验失败或漏审。
- FAIL 却没有 blocker/major 且验收全 met；或 PASS 却保留 not met。
- part 间 Base/Head 不一致、跳号、finding 前缀错位。
- 重复 finding ID 或把多个问题塞进同一条 finding。
- 审核子代理改代码、写 history/主 review，或主代理手工合并 part。
