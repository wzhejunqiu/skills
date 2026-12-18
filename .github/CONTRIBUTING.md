# 贡献指南

感谢关注并愿意为 [wzhejunqiu/skills](https://github.com/wzhejunqiu/skills) 做贡献。

本仓库发布可通过以下方式安装的 [Agent Skills](https://agentskills.io)：

```bash
npx skills add wzhejunqiu/skills
```

## 可以怎么贡献

- 修复既有 skill 的问题，或改进表述（`SKILL.md`、`references/`、脚本、测试）
- 在 `skills/<skill-name>/` 下提议新 skill
- 完善文档（`README.md`、`README_en.md`、本指南）
- 用清晰的复现步骤报告 Issue

请遵守 [行为准则](CODE_OF_CONDUCT.md)。

## 开发准备

1. Fork 并克隆本仓库。
2. 从 `main` 创建分支。
3. 修改 `skills/<name>/` 下的文件（或仓库根目录的文档）。
4. 验证能否被发现：

   ```bash
   npx skills add . --list
   ```

5. 若 skill 含 Python 脚本，且有测试，请运行，例如：

   ```bash
   python3 -m pytest skills/local-worktree-orchestrator/tests
   python3 -m pytest skills/git-worktree-parallel-prs/tests
   ```

## Skill 编写约定

- 每个 skill 位于 `skills/<skill-name>/SKILL.md`。
- Frontmatter 中的 `name` 必须与目录名一致（仅小写字母、数字与连字符）。
- `description` 应同时说明 **做什么** 以及 **何时使用**。
- `SKILL.md` 保持精炼；长文放到 `references/` 或其它配套 Markdown。
- 不要提交 `__pycache__/`、`.DS_Store`、虚拟环境或密钥（见 `.gitignore`）。

## Pull Request

1. 向 `main` 开 PR，并按 PR 模板填写。
2. 说明动机，以及影响了哪些 skill。
3. 变更尽量聚焦；能拆开时，一个 PR 对应一个 skill 或一类改动。
4. 确认 `npx skills add . --list` 仍能列出预期 skill。

## 安全问题

**不要**用公开 Issue 报告安全漏洞。请参阅 [SECURITY.md](SECURITY.md)。

## 提问

Bug 与功能建议请用 [GitHub Issues](https://github.com/wzhejunqiu/skills/issues)。
若仓库启用了 Discussions，也可在那里讨论。
