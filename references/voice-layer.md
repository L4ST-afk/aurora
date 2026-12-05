# 语气层（展示层，2026-11-25）

> 从 SKILL.md 下沉（2026-12-02，aurora-cost-proof-p1 验收第 10 条：SKILL.md ≤500 行）。
> 正本判据仍在 [voice.md](references/voice.md)；本节是 SKILL.md 原有的操作说明。

**语气层（展示层，细则见 [voice.md](references/voice.md)）**：`status` 摘要下、`run` 靠岸时多一块「航海日志」
（1.25.1，标题标 `[status]`／`[run]`）——船位／星位／天光／呼号／来源账／投递账，借温州→上海这条真航段
（`28.0°N`→`31.2°N` 就是航程）。每行末尾挂真值锚点（`[state=implementing]`、`[linkage=2]`、
`[sources=3 stale=1]`），看不懂隐喻照锚点读。另有克苏鲁异象（确定性掷骰）、风物旁白、时代带
（1877–1999 五段，同一次任务内自洽）、浙南口气。**五个显示槽可现场写**
（`atmosphere --slot place|star|light|flavor|anomaly|hail_echo --set '…'`，≤48 字）：船位／星位／天光／
旁白／呼号回声交给 agent 演绎；⛔ 真值锚点（`state`／`lat`／`era`／呼号本身）仍由代码算、agent 碰不到——
呼号回声与真值行分锚点（`[hail]`／`[hail_echo]`）。现场句按节奏（每 10 次心跳）复述进 `loop.log`。
⛔ 不替换任何事实：状态名、数字、下一步命令仍原样单独成行，语气块里每个数字在上面的正经行里都有同一份；
`--json`／`--plain`／回执／`result.md` 里一个字都没有，不参与裁决。关掉用 `status --plain`（或 `AURORA_VOICE=plain`）。
