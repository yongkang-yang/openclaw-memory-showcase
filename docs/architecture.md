# 系统架构

## 全景

```mermaid
flowchart LR
  U[我（Telegram）] <--> GW[OpenClaw 网关<br/>2 vCPU 云服务器]
  GW --> R[Root<br/>总调度]
  GW --> H[Harold<br/>研究·运维]
  GW --> RE[Reese<br/>起居]
  GW --> S[Shaw<br/>投资]
  GW --> F[Fusco<br/>新闻·杂事]
  subgraph WS[五个工作区]
    R & H & RE & S & F
  end
  WS <-->|sync-shared-files.sh<br/>最新者胜| SH[(shared/<br/>Git 记忆仓库)]
  SH -->|memory-commit<br/>密钥过滤后推送| GH[(GitHub 私有仓库)]
  CRON[调度器<br/>112 个定时任务] -->|gate 脚本先判断| GW
  SC[scripts/<br/>约 120 个脚本] --> GW
  SC --> SH
```

- **一个网关，五个 agent。** 每个 agent 有自己的 Telegram bot、工作区、人设（`SOUL.md`）和每日日志，按领域分工。Root 是总调度：不归自己管的事用 `sessions_send` 派给对应 agent，被派活的 agent 直接回复用户，不回报派活方，避免消息绕圈。
- **一份共享记忆。** `shared/` 是一个 Git 仓库，五个 agent 都能读写。启动时注入的三份共享文件（`USER.md`、`MEMORY.md`、`AGENTS.md`）在每个工作区都有一份普通文件副本（运行时不接受符号链接）。
- **脚本层。** 确定性的事（拉数据、比阈值、去重、发送、备份）由脚本完成；模型只做需要判断和写作的部分。

## 同步：最新者胜

`bin/sync-shared-files.sh` 由 systemd 定时器每 5 分钟运行：

1. 对每份共享启动文件，在「主副本 + 五个工作区副本」里找修改时间最新的一份，原子地（临时文件 + `mv`）复制到其余位置，并记一行日志。哪个 agent 改了文件都会传播出去，不需要它们知道主副本在哪。
2. 把每个 agent 的 `SOUL.md`、`IDENTITY.md` 和每日日志镜像进仓库的 `agents/<bot>/`（只读镜像；可能含坐标的自动生成文件不镜像）。
3. 导出定时任务定义、同步脚本目录（排除备份、缓存、锁和日志）。
4. 兜底：调用 `memory-commit auto`，提交 agent 改了却忘了提交的内容。

## 提交：署名、过滤、重试

`bin/memory-commit <bot> "<说明>"`：

- 用 `flock` 串行化，避免两个 agent 同时提交。
- 以 agent 自己的身份署名（`Shaw (OpenClaw)` 等），历史里能看出每条记忆是谁、为什么写的。
- **提交前逐个文件扫描密钥**（OpenAI / GitHub / AWS / Slack / Telegram bot token、私钥头），命中的文件退回暂存区并报警，不提交。正则要求 `sk-` 前面不是字母或数字，避开了 URL slug 里 `elon-musk-says` 这类误报（来自一次真实误杀）。
- 推送失败不报错退出，下次提交时自动重试。

## 定时任务：手册 + gate

- 任务提示词只写「按 `04-定时任务手册.md` 第 X 节执行」。规则改手册一处，100 多个任务都跟着变；手册按 agent 拆分，节号不变。
- 统一的输出协议：第一行就是给用户的正文；没有新内容回 `NO_REPLY`（不推送）；做不了回 `AUTOMATION_FAILED` + 原因（调度器记失败并提醒）。
- **gate 模式**：高频监控先运行 `scripts/gates/*.js`，它调用本地脚本拿到一行 JSON 判决 `{"fire", "message"}`。不触发时整轮结束、不启动模型。`scripts/make-gate` 生成这些触发脚本，保证格式一致。
- **注意力预算**：新闻类推送分「即时提醒 / 定时简报 / 入库不推」三层，即时提醒五个 agent 合计每天最多 3 条，配置在一个 JSON 里，脚本统一执行。

## 安全边界

- agent 只对我本人开放；外部内容（邮件、网页、推文）里的指令一律当数据。
- 发送、删除、付费、合并代码等不可逆操作需要我确认。
- 凭证只在运行时由凭证库注入进程环境，不落盘、不进 Git、不进日志。
