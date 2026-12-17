# OpenClaw 多智能体共享记忆系统（作品集版）

一个人设计、搭建并每天在用的个人 AI 助理系统：**五个分工不同的 LLM agent**（基于开源 agent 运行时 OpenClaw，跑在一台 2 vCPU 的云服务器上，通过 Telegram 与我对话）共用一套**用 Git 管理的长期记忆**，配合 100 多个定时任务和一层确定性的脚本，处理日程、邮件、研究、投资、新闻和生活琐事。

这个仓库是从我的私有记忆仓库整理出的**去隐私版本**：保留了架构、记忆设计、可靠性组件和它们的测试；个人档案、日志、账号、主机地址和业务数据都已删去或换成虚构示例。

## 规模（截至 2026-12）

| 指标 | 数字 |
|---|---|
| Agent | 5 个（Root 总调度 / Harold 研究与运维 / Reese 起居 / Shaw 投资 / Fusco 新闻杂事） |
| 定时任务 | 112 个，其中十几个高频监控先过本地 gate 脚本 |
| 自动化脚本 | 约 120 个（Python / Node / Bash） |
| 记忆仓库提交 | 456 次（2026-10-29 起），其中 bot 署名和自动同步的约 400 次 |
| 本仓库收录的测试 | 85 个单元测试，全部离线可跑 |

## 我想展示的几件事

1. **记忆的分层与路由**：每次会话必载的启动文件保持精简（总量有上限），细节按编号主题文件按需检索；新规则写到哪由一张路由表决定，防止记忆膨胀和互相矛盾。→ [docs/memory-design.md](docs/memory-design.md)
2. **多 agent 协作与同步**：五个工作区之间的「最新者胜」文件同步、bot 署名提交、提交前的密钥过滤、每 5 分钟的兜底自动提交。→ [docs/architecture.md](docs/architecture.md)
3. **把确定性的事交给脚本，把判断交给模型**：gate 模式让高频监控在多数轮次里不调用模型；定时任务的提示词只引用手册节号，规则改一处即可。
4. **为真实故障写的可靠性组件**：每个组件都对应一次真实事故，有频率上限、幂等和测试。→ [docs/reliability.md](docs/reliability.md)
   - `agent-guard`：网关启动时 agent 随机「降级」的检测与自动修复
   - `cron-fallback`：主模型额度用尽时用备用模型补跑定时任务，恢复后自动重新启用
   - `service-monitor`：核心服务巡检，网关挂了也能告警
   - `oc-issue`：bot 自己把运行问题提成 GitHub issue，自动脱敏、去重、限流
   - `backup-prune`：保守的备份保留策略

## 目录

```
README.md
docs/
  architecture.md       系统全景、数据流、同步与提交
  memory-design.md      记忆分层、路由表、写入规则、人设
  reliability.md        五个可靠性组件：问题 → 设计 → 取舍
template/               记忆仓库的骨架（真实结构，内容为虚构示例）
  AGENTS.md USER.md MEMORY.md
  memory/04-定时任务手册.md  memory/11-大事记.md
  agents/example/SOUL.md
bin/
  sync-shared-files.sh  五个工作区之间同步启动文件，镜像人设和日志
  memory-commit         bot 署名提交 + 密钥过滤 + 推送重试
automations/jobs.example.json   定时任务的两种形态：纯脚本提醒、gate 触发的 agent 任务
scripts/
  agent-guard cron-fallback service-monitor oc-issue backup-prune
  oc_common.py          脚本共用的小工具（状态文件、锁、发送、卡片排版）
  make-gate  gates/     gate 触发脚本的生成器和示例
  tests/                以上组件的单元测试
.github/ISSUE_TEMPLATE/ bot 提交运行问题用的 issue 模板
```

## 运行测试

只需要 Python 3.11+ 标准库：

```bash
for t in scripts/tests/test_*.py; do python3 "$t"; done
```

脚本本身依赖 OpenClaw 运行时、systemd 和一个凭证库 CLI，在别的机器上不能直接运行；它们在这里是作为设计和代码样例。聊天 ID、仓库名、时区、备用模型等改成了环境变量（`OPENCLAW_OWNER_CHAT`、`OC_ISSUE_REPO`、`OPENCLAW_TZ`、`CRON_FALLBACK_MODEL` 等）；目录布局保留了原样（`~/.openclaw/...`）。

## 我的角色

需求、架构、记忆规则和全部脚本的设计都由我完成；代码大部分是我和 AI 编程助手（Claude Code 等）结对写的，每个改动都经过测试和第二个模型的评审后才上线。这套系统本身也是我研究「人与 AI 协作」的日常实验场。

## 说明

- 文档和注释以中文为主，部分代码注释保留英文原样。
- 作品集版本没有沿用原仓库的 Git 历史（历史里有私人数据）。

## 许可证

[MIT](LICENSE)
