# 安全策略

## 支持的版本

安全修复会合入本仓库的默认分支（`main`）。
Skill 没有单独维护的版本线；若需要稳定快照，安装时请钉到具体 commit 或 tag。

## 如何报告漏洞

请 **不要** 通过公开的 GitHub Issue 报告安全漏洞。

请优先使用以下私密渠道：

1. **GitHub Security Advisories**（推荐）：  
   [报告漏洞](https://github.com/wzhejunqiu/skills/security/advisories/new)
2. 若无法创建安全公告，请通过仓库所有者的 GitHub 主页私下联系。

报告时请尽量包含：

- 受影响的 skill 名称与路径（例如 `skills/foo/SKILL.md` 或某个脚本）
- 问题描述与潜在影响
- 复现步骤或概念验证（如有）
- 建议的修复方案（如有）

## 处理预期

- 收到报告后会予以确认
- 会对严重程度与范围做初步评估
- 确认后会在 `main` 上修复或缓解；若拒绝或超出范围，会说明原因

## 范围说明

本仓库主要为面向 AI 编码助手的 Markdown 说明与辅助脚本。请像对待其它可执行指引一样审查第三方 skill 的 `SKILL.md` 与脚本，再在敏感环境中使用。
