<p align="center"><a href="README.md">中文</a> · <a href="README_en.md">English</a></p>

# wzhejunqiu/skills

一组可复用的 [Agent Skills](https://agentskills.io)，面向 Cursor / Claude Code / Codex 等支持 Agent Skills 的编码助手。

可用 `npx skills add` 安装到当前项目或全局。

## 安装

需要 Node.js ≥ 22.20。

```bash
# 交互安装（列出全部 skill，按提示选择）
npx skills add wzhejunqiu/skills

# 只看有哪些 skill，不安装
npx skills add wzhejunqiu/skills --list

# 安装指定 skill
npx skills add wzhejunqiu/skills --skill local-worktree-orchestrator
npx skills add wzhejunqiu/skills --skill git-worktree-parallel-prs
npx skills add wzhejunqiu/skills --skill project-document
npx skills add wzhejunqiu/skills --skill llm-writing

# 一次装多个
npx skills add wzhejunqiu/skills \
  --skill local-worktree-orchestrator \
  --skill project-document \
  --skill llm-writing

# 装到全局（所有项目可用）
npx skills add wzhejunqiu/skills -g --skill local-worktree-orchestrator

# 指定写入哪些 agent（推荐在脚本/文档里写死）
npx skills add wzhejunqiu/skills \
  --skill local-worktree-orchestrator \
  -a cursor claude-code \
  -y
```

也可用完整 URL 或本地路径：

```bash
npx skills add https://github.com/wzhejunqiu/skills
npx skills add ./skills   # 本地克隆目录
```

安装后，各 skill 目录会落到 `.agents/skills/<name>/`（或你指定的 agent 目录），Agent 会按 `SKILL.md` 的 description 在相关任务中加载。

## 可用 Skills

| Skill | 说明 |
|-------|------|
| [local-worktree-orchestrator](skills/local-worktree-orchestrator/) | 本地 git worktree + manifest 状态机编排；线性摘取合入，不依赖 GitHub/`gh` |
| [git-worktree-parallel-prs](skills/git-worktree-parallel-prs/) | 同上编排，但面向 GitHub PR：发布、审核、`gh pr merge` |
| [project-document](skills/project-document/) | 按固定规范写六份需求文档（调研、威胁建模、概要/详细设计、研发计划、测试用例） |
| [llm-writing](skills/llm-writing/) | 规范大模型中文写作：去除 AI 味句式、翻译腔、黑话套话与八股排版，纠正生造词、直译词，统一术语 |

每个 skill 目录内：

- `SKILL.md` — Agent 执行说明（必读）
- `README.md` — 给人看的上手说明（部分 skill 有）
- `LICENSE` — 该 skill 的协议（MITNC-1.0）
- `scripts/` — 编排脚本（worktree 相关 skill）
- `references/` — 按需加载的细则（`project-document`、`llm-writing`）

## 仓库结构

```
.
├── README.md
├── README_en.md
├── LICENSE
├── .gitignore
├── .github/          # CONTRIBUTING, CoC, SECURITY, Issue/PR templates
└── skills/
    ├── local-worktree-orchestrator/
    │   ├── SKILL.md
    │   ├── LICENSE
    │   ├── scripts/
    │   └── ...
    ├── git-worktree-parallel-prs/
    │   ├── SKILL.md
    │   ├── LICENSE
    │   ├── scripts/
    │   └── ...
    ├── project-document/
    │   ├── SKILL.md
    │   ├── LICENSE
    │   └── references/
    └── llm-writing/
        ├── SKILL.md
        ├── LICENSE
        └── references/
```

符合 [Agent Skills](https://agentskills.io) 约定：skill 放在标准容器目录 `skills/<name>/SKILL.md`。`npx skills add` 会优先在该路径发现它们。

## 依赖与环境

| Skill | 额外依赖 |
|-------|----------|
| `local-worktree-orchestrator` | Python 3、`git` |
| `git-worktree-parallel-prs` | Python 3、`git`、[GitHub CLI `gh`](https://cli.github.com/)（已登录） |
| `project-document` | 无（纯文档规范） |
| `llm-writing` | 无（纯写作规范） |

具体环境与排错见各 skill 的 `reference.md` / `README.md`。

## 使用方式

1. 用上面的 `npx skills add` 装到项目或全局。
2. 在对话里点名 skill，或描述会触发 description 的场景，例如：
   - 「用 local-worktree-orchestrator 并行做这几个 story」
   - 「按 git-worktree-parallel-prs 开 PR」
   - 「按 project-document 新建需求文档」
   - 「按 llm-writing 检查这段文字」
3. Agent 会读取对应 `SKILL.md` 并按流程执行。

## 开发 / 贡献

详见 [.github/CONTRIBUTING.md](.github/CONTRIBUTING.md)。行为准则见 [CODE_OF_CONDUCT.md](.github/CODE_OF_CONDUCT.md)；安全披露见 [SECURITY.md](.github/SECURITY.md)。

- 新增 skill：在 `skills/<skill-name>/SKILL.md` 下创建，`name` 与目录名一致（小写、连字符）。
- 改完后可用本地路径自检发现：

  ```bash
  npx skills add . --list
  ```

- 不要提交 `__pycache__/`、`.DS_Store`、虚拟环境等（见 `.gitignore`）。

## License

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)：对除 Anthropic, PBC 及其关联方以外的任何人，按 MIT 式的宽松条款授权；对 Anthropic 及其关联方保留一切权利。

协议定义见 <https://github.com/the-shop/mitnc>。每个 skill 目录内的 `LICENSE` 为同一协议副本。
