<p align="center"><a href="README.md">中文</a> · <a href="README_en.md">English</a></p>

# wzhejunqiu/skills

A collection of reusable [Agent Skills](https://agentskills.io) for coding assistants that support Agent Skills, including Cursor, Claude Code, and Codex.

Install into the current project or globally with `npx skills add`.

## Install

Requires Node.js ≥ 22.20.

```bash
# Interactive install (lists all skills and prompts for selection)
npx skills add wzhejunqiu/skills

# List skills without installing
npx skills add wzhejunqiu/skills --list

# Install specific skills
npx skills add wzhejunqiu/skills --skill local-worktree-orchestrator
npx skills add wzhejunqiu/skills --skill git-worktree-parallel-prs
npx skills add wzhejunqiu/skills --skill project-document
npx skills add wzhejunqiu/skills --skill llm-writing

# Install multiple at once
npx skills add wzhejunqiu/skills \
  --skill local-worktree-orchestrator \
  --skill project-document \
  --skill llm-writing

# Install globally (available in every project)
npx skills add wzhejunqiu/skills -g --skill local-worktree-orchestrator

# Target specific agents (recommended in scripts and docs)
npx skills add wzhejunqiu/skills \
  --skill local-worktree-orchestrator \
  -a cursor claude-code \
  -y
```

You can also use a full URL or a local path:

```bash
npx skills add https://github.com/wzhejunqiu/skills
npx skills add ./skills   # local clone
```

After install, each skill lands under `.agents/skills/<name>/` (or the agent directories you chose). Agents load a skill when its `SKILL.md` description matches the task.

## Available Skills

| Skill | Description |
|-------|-------------|
| [local-worktree-orchestrator](skills/local-worktree-orchestrator/) | Local git worktree + manifest state-machine orchestration; linear cherry-pick integration; no GitHub/`gh` dependency |
| [git-worktree-parallel-prs](skills/git-worktree-parallel-prs/) | Same orchestration model, aimed at GitHub PRs: publish, review, `gh pr merge` |
| [project-document](skills/project-document/) | Write six requirement docs to a fixed template (research, threat model, HLD/LLD, delivery plan, test cases) |
| [llm-writing](skills/llm-writing/) | Style rules for LLM-written Chinese prose: remove AI-flavored phrasing, translationese, jargon and template formatting; fix literal translations; unify terminology |

Inside each skill directory:

- `SKILL.md` — instructions for the agent (required reading)
- `README.md` — human-oriented quick start (some skills)
- `LICENSE` — license for that skill (MITNC-1.0)
- `scripts/` — orchestration scripts (worktree skills)
- `references/` — on-demand detail (for `project-document`, `llm-writing`)

## Repository Layout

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

Follows the [Agent Skills](https://agentskills.io) convention: skills live under the standard container path `skills/<name>/SKILL.md`. `npx skills add` discovers them there first.

## Dependencies

| Skill | Extra requirements |
|-------|--------------------|
| `local-worktree-orchestrator` | Python 3, `git` |
| `git-worktree-parallel-prs` | Python 3, `git`, [GitHub CLI `gh`](https://cli.github.com/) (authenticated) |
| `project-document` | None (documentation conventions only) |
| `llm-writing` | None (writing conventions only) |

See each skill’s `reference.md` / `README.md` for environment details and troubleshooting.

## Usage

1. Install with `npx skills add` into the project or globally (see above).
2. In chat, name the skill or describe a matching scenario, for example:
   - “Use local-worktree-orchestrator to run these stories in parallel”
   - “Open PRs with git-worktree-parallel-prs”
   - “Create requirement docs with project-document”
   - “Check this text with llm-writing”
3. The agent reads the corresponding `SKILL.md` and follows the workflow.

## Contributing

See [.github/CONTRIBUTING.md](.github/CONTRIBUTING.md). Also:
[Code of Conduct](.github/CODE_OF_CONDUCT.md) · [Security policy](.github/SECURITY.md).

- Add a skill under `skills/<skill-name>/SKILL.md`; keep `name` identical to the directory (lowercase, hyphens).
- Verify discovery locally:

  ```bash
  npx skills add . --list
  ```

- Do not commit `__pycache__/`, `.DS_Store`, virtualenvs, etc. (see `.gitignore`).

## License

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE): MIT-style permissive terms for everyone except Anthropic, PBC and its affiliates, against which all rights are reserved.

See <https://github.com/the-shop/mitnc> for the license definition. Each skill directory ships an identical `LICENSE` copy.
