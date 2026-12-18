# 代码审核产出 Markdown 规范（Review）

版本：v1.0
适用范围：本 skill 的 `R<n>-review.md`，以及需要人工或 AI 代码审核产出物的仓库。
配套文档：Fix 产出见 [fix-format.md](fix-format.md)。

目标：**人可快速决策，机器可稳定校验，多轮可追溯，行号漂移不影响取证。**

---

## 1. 设计原则

1. **先结论，后细节**：读者 30 秒内能判断能否合入。
2. **一条 finding 只描述一个问题**：可定位、可复现、可验证。
3. **结论必须有证据**：命令、测试输出、代码位置；禁止“感觉有问题”。
4. **固定字段、固定枚举**：便于脚本解析与统计。
5. **双锚点取证**：`Location` 记录评审时行号，`Snippet` 保存原文代码；修复后行号漂移时以 `Snippet` 为准。
6. **多轮可追溯**：`R<n>` 与 `manifest.review_round` 对齐，历史不覆盖。
7. **安全**：不贴密钥、token、个人信息；必要时脱敏。

---

## 2. 文件与命名

| 产出 | 路径 | 说明 |
|---|---|---|
| Review（主） | `history/<task-id>/R<n>-review.md` | 第 n 轮最终审核，状态机唯一输入 |
| Review Part（工作） | `<meta_dir>/review/R<n>-review-part<k>.md` | 子代理写，固定目录 |
| Review Part（归档） | `history/<task-id>/R<n>-review-part<k>.md` | 脚本合并时归档 |
| Fix | `history/<task-id>/R<n>-fix.md` | 第 n 轮修复，格式见 [fix-format.md](fix-format.md) |
| 可选机器可读 | `history/<task-id>/R<n>-review.json` | 供 CI/看板消费，未来扩展 |

- `n` 从 1 开始，等于任务当时的 `review_round + 1`。
- 编码 UTF-8，换行 LF，文件末尾保留一个换行。
- 不使用日期或随机串命名，轮次编号是唯一索引。

---

## 3. 语言约定

- **字段名、枚举值、文件名、ID 用英文**：`Verdict`、`Severity`、`correctness`、`R1-1`。
- **正文、Summary、Detail、Suggestion 用中文**；跨团队仓库可整篇英文，但同一仓库内保持一致。
- **路径、命令、代码、报错信息保持原文**，不翻译、不改写。
- 中文与英文/数字之间加空格；代码用反引号包裹。

---

## 4. Review 文档结构

````markdown
# Review R1 — T1

- Verdict: FAIL
- Round: R1
- Task: T1
- PR: #123 https://github.com/org/repo/pull/123
- Base: feature/target@3f2a1c9
- Head: feat/login@8b7d4e0
- Scope: src/auth/login.py, tests/test_login.py
- Acceptance: 登录失败返回 401；并发 100 请求无重复扣款
- Reviewer: review-agent
- Date: 2026-12-04T09:56:09+08:00

## Summary

登录失败分支存在空指针，且并发验收缺少测试；当前不可合入。blocker 1 个，major 1 个。

## Findings

### R1-1: 空密码输入触发 AttributeError

- Severity: blocker
- Category: correctness
- Location: src/auth/login.py:42
- Snippet: `password = password.strip()`
- Summary: 空密码输入触发 AttributeError
- Detail: `password` 为 `None` 时直接调用 `.strip()`，导致 500；已在测试中复现。
- Evidence: `pytest tests/test_login.py -k empty_password` → AttributeError: 'NoneType' object has no attribute 'strip'
- Suggestion: 入口处统一校验 `password` 非空并返回 401，补充空字符串与 None 两个用例。
- Verification: `pytest tests/test_login.py -k empty_password` 通过，且接口返回 401。

### R1-2: 并发扣款验收缺少测试

- Severity: major
- Category: test
- Location: tests/test_login.py:1
- Snippet: `def test_login_failure():`
- Summary: 并发扣款验收缺少测试
- Detail: acceptance 要求 100 并发无重复扣款，但当前只有串行用例。
- Evidence: `rg "concurrent|thread|parallel" tests/` 无结果
- Suggestion: 增加线程池并发用例，断言最终余额与扣款次数。
- Verification: 新增用例在 CI 稳定通过 10 次。

## Acceptance check

- [x] 登录失败返回 401: met — `pytest tests/test_login.py`
- [ ] 并发 100 请求无重复扣款: not met — 缺少并发测试

## Verification

- [x] `pytest` — 12 passed
- [ ] `ruff check` — 未运行

## Follow-ups

- 无

## Appendix

- Diff: `git diff feature/target...HEAD`
- 相关 issue: #120
````

### 4.1 顶层元数据（必填）

| 字段 | 必填 | 说明 |
|---|---|---|
| `Verdict` | 是 | `PASS` 或 `FAIL`，必须单独一行 |
| `Base` | 是 | `<ref>@<sha>` 或 `<ref>`；用于确认评审范围 |
| `Head` | 是 | 评审时实际提交的完整/短 sha 或 `<branch>@<sha>`；**禁止写 `HEAD`**，sha 至少 7 位；脚本核对本地 dev_head、远端 headRefOid 与任务分支 |
| `Scope` | 是 | 评审涉及的文件/目录，逗号分隔 |
| `Acceptance` | 是 | 验收标准摘要，与任务 acceptance 对齐 |
| `Round` | 建议 | `R<n>`，与文件名一致 |
| `Task` | 建议 | 任务 id |
| `PR` | 建议 | PR/MR 编号与链接 |
| `Reviewer` | 可选 | 人或 agent 名称 |
| `Date` | 可选 | ISO 8601 时间 |

### 4.2 章节顺序（固定）

1. `## Summary`：一句话结论 + blocker/major 数量 + 主要风险。
2. `## Findings`：按严重级别降序，同级按文件/行号升序。
3. `## Acceptance check`：逐条 `met` / `not met`，附证据。
4. `## Verification`：实际运行过的命令与结果。
5. `## Follow-ups`：本轮不修但需要跟踪的事项。
6. `## Appendix`（可选）：diff 摘要、相关链接、环境信息。

---

## 5. Finding 结构

标题允许短标题，格式固定为 `### R<n>-<k>: <短标题>`；为兼容旧产出，`### R<n>-<k>` 也接受。

```markdown
### R1-1: 空密码输入触发 AttributeError
```

字段：

| 字段 | 必填 | 说明 |
|---|---|---|
| `Severity` | 是 | `blocker` / `major` / `minor` / `nit` |
| `Category` | 是 | 见 5.2 |
| `Location` | 是 | 评审时仓库相对 `path:line` 或 `path:start-end`；**禁止绝对路径** |
| `Snippet` | 是 | **评审时原文代码**，1-3 行，作为稳定锚点 |
| `Summary` | 是 | 一句话说明问题，不写修复方案 |
| `Detail` | 是 | 问题、触发条件、影响；可引用代码片段 |
| `Suggestion` | 是 | 可执行的修复建议；允许给多个选项 |
| `Evidence` | 建议 | 命令、测试输出、日志、截图链接 |
| `Verification` | 建议 | 修复后如何验证；Fix 阶段按 fix-format 要求 |
| `Status` | 可选 | Review 阶段默认 `open`，不写也可 |

### 5.1 Location 与 Snippet 取证规则

- `Location` 是**评审时快照**，只用于人和工具快速跳转。
- `Snippet` 是**稳定锚点**，必须是原文代码，不能改写、不能省略。
- 修复同文件导致行号漂移时，**不回改历史 Review**；用 `Snippet` 搜索定位，必要时在 Fix 的 `Change` 中说明新旧位置。
- 同一文件有多个 finding 时，按 `Snippet` 区分，不把行号作为唯一依据。
- 一个 finding 只对应一个 `Location`；多处同类问题拆成多个 finding。
- `Snippet` 单行示例：`- Snippet: \`password = password.strip()\``。
- 多行示例：

  ````markdown
  - Snippet: |
      ```python
      if password is None:
          return 401
      ```
  ````

### 5.2 Category（12 类）

`correctness`、`security`、`api`、`concurrency`、`performance`、`reliability`、`maintainability`、`test`、`observability`、`compatibility`、`style`、`docs`。

映射参考：OWASP/CWE（security）、ISO/IEC 25010（reliability、performance、maintainability、compatibility）。

### 5.3 严重级别

| 级别 | 定义 | 结论影响 | Conventional Comments 近似 |
|---|---|---|---|
| `blocker` | 安全漏洞、数据损坏、崩溃、无法发布、关键路径失败 | 必须 `FAIL` | issue (blocking) |
| `major` | 明显功能/可靠性/可维护性缺陷，发布前应修复 | 必须 `FAIL` | issue |
| `minor` | 非阻断改进，建议修复 | 可 `PASS` | suggestion |
| `nit` | 风格、措辞、微优化 | 可 `PASS` | nitpick |

### 5.4 写作要求

- 先写“用户/系统会怎样”，再写“代码哪里不对”，最后写“怎么改”。
- 避免“可能”“建议优化”“不太好”等无法验证的表述。
- 一条 finding 不混合多个独立问题；需要时拆成 `R1-2`、`R1-3`。
- 代码片段不超过 15 行；大段 diff 放 Appendix 或链接。
- 不在 finding 里贴密钥、token、真实用户数据。

---

## 6. 结论规则

| 条件 | Verdict |
|---|---|
| 无 `blocker`/`major`，且所有 acceptance 为 `met` | `PASS` |
| 存在 `blocker` 或 `major` | `FAIL` |
| 任一 acceptance 为 `not met` | `FAIL` |
| 仅有 `minor`/`nit`，acceptance 全 `met` | `PASS` |

- 不设“有条件 PASS”。需要后续处理的事项写入 `Follow-ups`，由下一轮验证。
- `Verdict` 必须与 Findings/Acceptance 一致；脚本对**两个方向**都做校验：`PASS` 不允许 blocker/major 或未达标验收；`FAIL` 必须含 blocker/major 或未达标验收，仅 minor/nit 且验收全 met 时不得判 `FAIL`。
- `FAIL` 必须至少包含一条 finding：验收未达标本身也要落成 finding（例如 `Category: test`），否则修复轮没有可逐条回应的对象。
- 验收是否未达标只看验收行 `- [ ] <item>: not met` 中的状态标记（中英文冒号均可，也认 `未满足`/`未达成`）；证据描述里出现的 `: not met` 不会误判。
- `PASS` 且无任何 finding 时写 `## Findings` 下 `none`，不生成 Fix。

---

## 7. 机器校验规则（Review）

| 规则 | 要求 |
|---|---|
| 标题 ID 格式 | `^### R<n>-<k>(?:: .+)?$`，兼容无短标题 |
| Verdict 合法 | `PASS` 或 `FAIL` |
| 顶层字段 | `Base`/`Head`/`Scope`/`Acceptance` 非空 |
| Head 格式 | 实际 sha（≥7 位）或 `<branch>@<sha>`；禁止 `HEAD` |
| Base 对齐 | `Base` 的分支必须等于任务合入分支（纯 sha 除外） |
| Acceptance 覆盖 | 任务 `acceptance` 每条都必须出现在 `## Acceptance check` 中 |
| Finding 必填字段 | `Severity`/`Category`/`Location`/`Snippet`/`Summary`/`Detail`/`Suggestion` |
| Location 格式 | 仓库相对 `path:line` 或 `path:start-end`；禁止绝对路径 |
| Snippet | 非空，含评审时原文代码 |
| Severity 枚举 | `blocker`/`major`/`minor`/`nit` |
| Category 枚举 | 12 类之一，见 5.2 |
| 枚举写法 | 只写一个值，禁止 `blocker \| major` 这类占位串 |
| PASS 一致性 | 无 blocker/major，且验收行无 `: not met` 状态标记（证据文本提到 not met 不计） |
| FAIL 一致性 | 至少一条 finding，且含 blocker/major 或验收行 `: not met` |
| Part 章节 | 必须含 `## Summary`、`## Findings`、`## Acceptance check`、`## Verification` |
| ID 对齐 | 同一轮内唯一；Fix 覆盖全部 ID |
| Part 文档 | 固定目录 `<meta_dir>/review/`、命名 `R<n>-review-part<k>.md`；`k` 连续 `1..N`；脚本校验 `--part-dir` 必须等于该目录 |
| Part 元数据 | `- Part: <k>/<N>`、`Focus` 必填；文件名、Part、finding 前缀三者一致 |
| Part finding ID | `R<n>-p<k>-<m>`（k=part 编号，m=part 内序号）；禁止单审核 ID |
| Part 一致性 | 同轮所有 part 的 `Base`/`Head` 必须完全一致 |
| 合并正确性 | 主 review ID 集合 == 全部 part 并集；Verdict 符合规则；Part results 覆盖全部 part；not met 不丢失 |

现有 `task_review.py` 已按上述规则校验；`Evidence`/`Verification`/`Status` 为可选，不阻断。

---

## 8. 多轮评审

- 首轮审 `git diff <base>...HEAD`；修复轮只审 `git diff <reviewed_head>...HEAD` 的增量，外加对上一轮 findings 的回归检查。
- 每轮 `Summary` 必须说明上一轮 blocker/major 是否闭环。
- 历史文件只追加，不覆盖；`--force` 仅用于纠正误写，且需在 Note 说明。
- `review_round >= 10` 仍未通过时暂停，向用户请示是否继续。

### 8.1 并行审核 Part 文档

适用：单轮范围大、维度多或时间紧时，主代理按维度/文件组拆 `2-4` 个 part 并行审核。part 数量不设硬上限，但同一问题不要拆到多个 part。part 文档固定目录、固定命名、连续编号，合并只由脚本执行。

分工建议：

| Part 示例 | Focus | 关注点 |
|---|---|---|
| 1 | correctness | 业务逻辑、边界条件、错误处理 |
| 2 | security | 认证授权、注入、敏感信息、依赖风险 |
| 3 | concurrency | 竞态、锁、事务、幂等、资源释放 |
| 4 | tests | 覆盖度、断言质量、可重复性、回归 |
| 5 | api / performance | 兼容性、契约、复杂度、热点路径 |

Part 文档结构：

````markdown
# Review R1 Part 1 — T1 — security

- Part: 1/3
- Focus: security, concurrency
- Verdict: FAIL
- Base: feature/target@3f2a1c9
- Head: feat/login@8b7d4e0
- Scope: src/auth, src/db
- Acceptance: 登录失败返回 401；并发无重复扣款
- Reviewer: security-agent

## Summary

发现 1 个 blocker，集中在令牌校验。

## Findings

### R1-p1-1: 令牌校验可绕过

- Severity: blocker
- Category: security
- Location: src/auth/token.py:88
- Snippet: `if token == None:`
- Summary: 空令牌被当作有效
- Detail: ...
- Suggestion: ...
- Evidence: `pytest tests/test_token.py -k empty` → failed
- Verification: 新增空令牌用例并通过

## Acceptance check

- [ ] 空令牌返回 401: not met — 当前返回 200

## Verification

- [x] `pytest tests/test_token.py` — 4 passed, 1 failed
````

规则：

- 固定目录 `<meta_dir>/review/`，文件名 `R<n>-review-part<k>.md`，`k` 从 1 **连续**到 `N`。
- 每个 part 只审自己的 `Focus` 范围；只读，不改代码、不 commit。
- 统一审核窗口内多任务时，审核子代理还要做跨任务一致性检查：接口/数据契约、命名、重复实现、错误码、迁移顺序、共享配置是否冲突。跨任务问题归入所属任务的 finding；无法归属时写入主要受影响任务，并在 Summary 说明涉及任务。
- 同一轮所有 part 的 `Base`/`Head` 必须**完全一致**；主代理在起子代理前固定 commit sha。
- finding ID 用 `R<n>-p<k>-<m>`，`k` 与 `- Part: <k>/<N>` 一致，`m` 在 part 内递增；禁止单审核 ID `R<n>-<m>`。
- 子代理只写自己的 part 文件，不写主 review、不写其他 part、不写 history。
- 合并只由脚本执行（`<anchor>` = `--workspace <ws>` 或 `--repo <repo>`）：
  ```bash
  python3 <本 skill>/scripts/task_review.py <anchor> --batch <id> --task <id> --part-dir <meta_dir>/review
  ```
  不需要 `--pass`/`--fail`；脚本按合并 Verdict 自动流转（PASS → `approved`，FAIL → `changes_requested`）。
- 合并 Verdict：任一 part `FAIL` → `FAIL`；否则 `PASS`。
- 主 review 必须包含 `## Part results` 表，并保留所有 part finding ID；重复内容保留，不删除 ID。
- 合并正确性断言：主 review ID 集合 == 全部 part 并集；Verdict == 规则结果；`Part results` 覆盖全部 part；`not met` 行不丢失；任一失败不落盘、不改状态。
- 主代理只读脚本摘要，不读 part/主 review 全文；人工汇总仅用于异常排查，不进入常规流程。

主 review 的 `## Part results`：

```markdown
## Part results

| Part | Focus | Verdict | Findings | Document |
|---|---|---|---|---|
| 1 | security | FAIL | 1 | R1-review-part1.md |
| 2 | tests | PASS | 0 | R1-review-part2.md |
```

---

## 9. 与业界规范映射

| 来源 | 采纳点 |
|---|---|
| Google Engineering Practices（Code Review） | 关注设计、功能、复杂度、测试、命名、注释、风格、文档；评论具体、可操作、解释原因 |
| Conventional Comments | `blocker/major/minor/nit` 与 issue/suggestion/nitpick 的语义映射 |
| GitHub / GitLab Review | Summary + 行级评论 + 明确结论（approve / request changes） |
| OWASP Code Review Guide / CWE | security 类 finding 的分类与证据要求 |
| ISO/IEC 25010 | reliability/performance/maintainability/compatibility 分类 |
| SARIF 2.1.0 | CI 静态分析结果作为 Evidence 引用；不替代人工 Review 文档 |

参考链接：

- https://google.github.io/eng-practices/review/
- https://conventionalcomments.org/
- https://docs.github.com/en/pull-requests
- https://owasp.org/www-project-code-review-guide/
- https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html
- https://iso25000.com/index.php/en/iso-25000-standards/iso-25010

---

## 10. 反模式

- 一条 finding 混合多个问题，或只写结论不写证据。
- 只写 `Location` 不写 `Snippet`，或 Location 写“某处”“相关代码”。
- 严重级别通胀：所有问题都是 blocker。
- Review 与 Fix 编号不一致，或 Fix 漏掉 finding。
- 直接粘贴大段 diff/日志，或泄露密钥、token、个人信息。

---

## 11. 与 Fix 的衔接

- Fix 产出格式单独见 [fix-format.md](fix-format.md)。
- Review 的 finding ID 是 Fix 的唯一对齐键；Fix 必须覆盖本轮全部 ID。
- `Snippet` 是跨轮次的稳定锚点：行号变化时以 `Snippet` 和 commit diff 复核。
- Review 阶段 `Status` 默认 `open`；是否修复由 Fix 的 `Status` 决定。

---

## 12. 未启用项

- 不使用 YAML front matter；未来可用 `R<n>-review.json` 作为机器可读 sidecar。
- 结论保持 `PASS`/`FAIL` 二元；讨论类问题放 `Follow-ups`。
- 不单独引入 Conventional Comments 的 `Type`；Reviewer 签名可选。
