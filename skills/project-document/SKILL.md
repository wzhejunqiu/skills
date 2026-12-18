---
name: project-document
description: >-
  新建或改写需求文档（六份：调研、威胁建模、概要设计、详细设计、研发计划、测试用例）。
  Use when the user asks to 新建需求、写/改 调研/需求调研/威胁建模/概要设计/详细设计/研发计划/测试用例、
  更新 projects 进度状态、建 projects/<slug>/ 目录，or mentions 六份文档 / 五份文档 / STRIDE / 威胁建模 / projects 文档规范。
---

# projects 需求文档

`projects/` **只放过程文档，不放产品源码**。本 skill 是唯一规范来源，不要再去读或对齐其他文档约定。

存量英文文件名或单文件需求：**不必**为对齐本文而重命名、拆分。存量只有五份（无威胁建模）的需求，除非本次改动涉及鉴权、身份、信任边界，否则不强制补。

## 怎么用这份 skill

本文件只放索引与跨文档约定，每份文档的规则在 `references/` 下单独成篇。**按需读取**：写哪份读哪份，再加 `references/common-rules.md`，不要一次全部载入。

| 文档 | 规则 |
|------|------|
| 通用（文风、Document History、Confluence 字符、待定、状态符号） | [`references/common-rules.md`](references/common-rules.md) |
| 调研 | [`references/requirement-research.md`](references/requirement-research.md) |
| 威胁建模 | [`references/threat-model.md`](references/threat-model.md) |
| 概要设计 | [`references/high-level-design.md`](references/high-level-design.md) |
| 详细设计 | [`references/detailed-design.md`](references/detailed-design.md) |
| 研发计划 | [`references/dev-plan.md`](references/dev-plan.md) |
| 测试用例 | [`references/test-cases.md`](references/test-cases.md) |
| 措辞（生造词、直译词、一物两名） | [`references/wording-glossary.md`](references/wording-glossary.md) |

## 何时读什么

| 场景 | 动作 |
|------|------|
| 新建需求 | 建目录 + 六份骨架，再按节填写 |
| 写/改某一份 | 读该份规则 + `references/common-rules.md`；待定项按 `common-rules.md`「关于待定」 |
| 成稿前通读措辞 | 按 `references/wording-glossary.md` 扫描直译词、术语碰撞、一物两名 |
| 涉及鉴权 / 身份 / 跨租户 / 外部输入 / 密码学 / 网络暴露 | **先写威胁建模**，再定概要设计与详细设计 |
| 写测试用例的安全节 | 必须回溯威胁建模台账的威胁 ID |
| 写详细设计的失败路径 / 默认值 / 上限 | 先查威胁建模的 `Reduce` 措施，逐条落实 |
| 编码推进 / 续做 / 收尾 | 先读研发计划状态表 → 对照详细设计与测试用例 → 同步改研发计划 |
| 标任务完成 | 对应用例已闭合，或显式 `❌` 并写不做理由；lint/测试未闭合不能 `✅` |

## 目录与六份文档

一个需求一个文件夹，kebab-case（如 `feature-rate-limit`）。**禁止**在 `projects/` 根目录散落单篇需求稿。

```text
projects/<requirement-slug>/
  <需求短名>-调研.md
  <需求短名>-威胁建模.md
  <需求短名>-概要设计.md
  <需求短名>-详细设计.md
  <需求短名>-研发计划.md
  <需求短名>-测试用例.md
  threat-model/                       # 威胁建模配图（可选，有多张图时才建）
                                      # 内容：<短名>-威胁建模.drawio 原件 + 按页导出的 <短名>-<图名>.png
```

每篇文首写 `[TOC]`。可另加验证记录、附件，**不替代**这六份。

| 文件 | 写什么 |
|------|--------|
| 调研 | 文档控制、调研概述、方法与来源、现状与流程、需求主体、约束依赖假设、风险与待澄清、结论与后续动作；未决项留在这里 |
| 威胁建模 | 范围与安全要求、DFD 与信任边界、STRIDE 威胁台账、ERTA 对策；**安全设计的上游依据** |
| 概要设计 | 总体架构、模块划分、接口、数据、运行、非功能、部署、异常与风险 |
| 详细设计 | 逐模块的实现规格：内部逻辑、物理结构、签名、错误码、上限、**类型与模块边界（UML）**、模块级用例；不整篇复制概要设计 |
| 研发计划 | 阶段、任务、里程碑、依赖、风险；**进度以这份为准** |
| 测试用例 | 对照详细设计验收；安全节对照威胁台账 |

## 文档间依赖

`调研` → `威胁建模`（安全相关时）→ `概要设计` → `详细设计` → `测试用例`；`研发计划` 承接详细设计拆分出的任务，进度以它为准。

- 威胁建模在概要设计**定稿前**完成；台账有 `⬜` 或无落点措施时，详细设计不得定稿
- 概要设计的 `功能模块划分（Functional Modules）` 模块编号（M-n）决定详细设计章节顺序
- 测试用例的期望值以详细设计为准；安全节回溯威胁 ID
- 进度只在研发计划里维护，其他文档不写任务状态

## 通用约定（细节见 `references/common-rules.md`）

- `projects/` 下文档**只写规格**：短句、一句一个事实，不用修辞制造深度感；禁「不是…而是…」「不仅…而且…更…」等句式
- 六份文档的一级标题统一用「中文（English）」形式（如 `# 引言（Introduction）`），顺序固定不改；正文引用章节时用同一写法
- 文首引用块：需求名、状态（初稿 / 评审中 / 已定稿）、分支、更新日期
- 状态符号只用 `✅` `◐` `⬜` `❌`；不用补充平面 Emoji（Confluence 存不下）
- `文档变更记录（Document History）` 只记重大内容变更，最新一行在最前
- 不用「拍板」类措辞；待定项写清内容与跟踪位置，进入详细设计前必须闭合
- 引用代码位置一律写**符号**（类型、方法、字段名，必要时贴片段），不写行号：行号随任何一次改动漂移，符号不会

## 附录（Appendix）

- [参考词表：生造词与直译词](references/wording-glossary.md)　成稿前的措辞自查表。收两类：中文查不到这个用法的直译词（单飞、搭便车、在途、墙钟、两随机），以及中文已有该词但指别的东西的碰撞词（字节序、主路径、冷 miss）。每条给英文原文、问题与替换写法，末尾附 `rg` 扫描命令与自检清单。代码符号、命令行参数、协议字段不在此列，保持英文。
