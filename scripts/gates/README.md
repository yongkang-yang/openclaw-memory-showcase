# gates

定时任务的「触发脚本」。调度器每次运行任务前先执行这里的 JS：它调用一个本地 gate 脚本，取最后一行 JSON
`{"fire": bool, "message": "..."}`。`fire` 为假，这一轮直接结束，不启动模型；为真才把 `message` 交给 bot。

用 `scripts/make-gate <gate 脚本> [参数...] > gates/<名字>.js` 生成。示例见 `repo-commits.example.js`。
