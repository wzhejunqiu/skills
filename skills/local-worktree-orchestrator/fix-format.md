# Fix 产出规范

适用于 `history/<task-id>/R<n>-fix.md`，与同轮主 Review 逐条闭环。

```markdown
# Fix R1 — T1
- Review: history/T1/R1-review.md
- Overall: complete

## Responses
### R1-1: 空输入触发异常
- Status: fixed
- Commit: <sha>
- Change: 入口增加空值校验
- Test: `pytest tests/test_a.py` — passed

## Unresolved
无

## Verification
- [x] `pytest tests/test_a.py` — 2 passed
```

## 规则

- 字段名/枚举英文，正文中文，代码/路径/命令原文。
- Review 和 Overall 必填；Overall 为 complete/partial/blocked。
- 每个 Review finding 必须有且仅有一个同 ID 回应，不得遗漏或引入额外 ID；并行 ID `R<n>-p<k>-<m>` 原样使用。
- Status 为 fixed/wontfix/deferred；每条 Change 必填。
- fixed 必须有非空 Commit 和 Test，并在上轮 reviewed_head 之上至少追加一个提交。
- wontfix/deferred 必须有 Note，说明理由、owner/deadline/跟踪信息，并逐 ID 列入 `## Unresolved`；无未修项写“无”。
- complete 当且仅当全部 fixed；存在未修项时使用 partial/blocked。
- `## Verification` 必填，汇总实际运行的验证。
- 全部 wontfix/deferred 且无需代码改动时允许零新提交；HEAD 若变化仍须是 reviewed_head 的后代，禁止重写历史。
- Review 的 Location/Snippet 是历史证据，修复后不回改；用 Snippet 和 commit diff 定位新位置。
- 统一修复窗口内，修复必须兼顾同窗口其它已批准任务的契约；若跨任务接口变化，先重开受影响任务并把它也修到 `done_dev`，再统一复审。

`task_finish.py --fix-notes-file` 会先完成全部格式、HEAD、工作区和归档目标预检，再写 Fix/manifest。manifest 的 last_fix_notes 只存 fixed/wontfix/deferred 计数，全文以 history 文件为准。

## 机器校验规则（Fix）

- `Review`/`Overall` 必填；`Overall` 只能是 `complete`/`partial`/`blocked`。
- 上轮主 Review 的每个 finding 必须恰好有一条同 ID 回应；缺项、重复、额外 ID 都会被拒绝。
- 每条回应必须有 `Status`（fixed/wontfix/deferred）和 `Change`。
- `fixed` 必须有非空 `Commit` 与 `Test`；`wontfix`/`deferred` 必须有 `Note`，并逐 ID 列入 `## Unresolved`。
- `Overall=complete` 时不得存在未修项；存在未修项必须为 `partial`/`blocked`。
- 必须有 `## Verification`，汇总本轮实际运行的验证命令与结果。
- 归档前校验 HEAD：含 `fixed` 时必须在 `reviewed_head` 之上追加提交；零提交仅允许全部 wontfix/deferred；HEAD 变化时必须是 `reviewed_head` 的后代。

## 反模式

- 漏回应 finding、回应多余 ID，或同一 ID 写多条。
- `fixed` 缺少 Commit/Test，或只写“已修复”而无可验证命令。
- `wontfix`/`deferred` 缺少理由、owner/deadline，或未列入 `Unresolved`。
- 用 `partial` 掩盖全部 fixed，或用 `complete` 掩盖未修项。
- 回改历史 Review 的 Location/Snippet，或为凑提交重写历史。
