---
name: commit-pr-title-format
description: "Use when Codex is asked to create or name a Git branch, commit code, draft or create a pull request, choose a commit message, choose a PR title, summarize local changes for version control, or otherwise produce Git/GitHub/GitCode branch or title text. Enforce the user's preferred type prefixes: feat, fix, docs, style, refactor, test, chore, and perf."
---

# Commit, PR, and Branch Title Format

## Overview

Use the user's version-control naming convention whenever producing Git branch names, commit titles, or PR titles. Prefer a short Chinese subject after the type prefix for commit and PR titles unless the surrounding repository or user request clearly uses another language.

## Commit and PR Title Format

Use:

```text
<type>: <简短说明>
```

Choose exactly one of these types:

- `feat`: 新增功能
- `fix`: 修复 bug
- `docs`: 文档变更
- `style`: 代码格式调整，不影响功能
- `refactor`: 代码重构，不新增功能也不修复 bug
- `test`: 测试相关修改
- `chore`: 杂项任务、构建、依赖、配置、维护类修改
- `perf`: 性能优化

## Branch Name Format

Use:

```text
<type>/<short-slug>
```

Use the same type selection rules as commit and PR titles. Write `<short-slug>` in short lowercase English words joined by hyphens when possible, unless the repository or user request clearly uses another convention.

Examples:

```text
feat/pooling-deploy
fix/node-config-parse
docs/install-guide
style/format-deploy-scripts
refactor/resource-pool-scheduler
test/scheduler-policy
chore/build-config
perf/model-load-time
```

## Selection Rules

- Use `feat` for new user-facing or system behavior.
- Use `fix` for correcting incorrect behavior, crashes, regressions, or broken docs links.
- Use `docs` when only documentation changes.
- Use `style` only for formatting, whitespace, lint formatting, or cosmetic code style changes that do not alter behavior.
- Use `refactor` when behavior is intended to stay the same but implementation structure changes.
- Use `test` when adding, updating, or fixing tests without production behavior changes.
- Use `chore` for maintenance that does not fit the other categories.
- Use `perf` when the main purpose is improving speed, memory use, throughput, latency, or resource consumption.

## Usage

Before creating a branch, committing, or creating a PR, inspect the actual change summary and pick the most specific type. If a change spans multiple categories, choose the type that best describes the primary intent.

For commit and PR titles, keep the subject concise and avoid trailing punctuation. For branch names, keep the slug concise, lowercase, and filesystem-safe.

Commit and PR title examples:

```text
feat: 新增推理三级池化部署能力
fix: 修复节点配置解析异常
docs: 更新推理三级池化安装部署指南
style: 格式化部署脚本
refactor: 调整资源池调度逻辑
test: 补充调度策略单元测试
chore: 更新构建配置
perf: 优化模型加载耗时
```
