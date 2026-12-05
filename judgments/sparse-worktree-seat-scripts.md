# sparse-worktree-seat-scripts

> 稀疏 worktree 里没有的评审／自检脚本，命令里保持主仓路径，不许改写成不存在的路径
> kind: gate
> proof: B4 rebase 对 worktree 里没有的脚本保持主仓并记账（否则 exit 2 → 全席 unknown）

## 怎么判

`_rebase_to_worktree()` 把命令里写死的主仓绝对路径改指向 worktree 时，**先判该路径在
worktree 里存不存在**：存在才改写；不存在就保持主仓那份，并记进 `_REBASE_SKIPS`，
由 `run_stage_command` 落一行 `rebase_skipped_missing_in_worktree` 日志。
`_sparse_scope()` 无条件把 `skills/天明渡Aurora`（7 MB 级）纳入每个 worktree 的稀疏范围。

## 为什么

2026-12-01 航次 61128VG 实测：卡改的是 `cli-anything/*`，worktree 稀疏检出只含那两个子树，
`skills/` 整个不在里面；而 crew 的评审席命令写的是
`python3 <库根>/skills/天明渡Aurora/scripts/review_bridge.py`——
无条件改写后指向不存在的路径，`python3` 0.025 秒 exit 2、输出 1 行，
两席 verdict 全 `unknown`，引擎判 `reviewer_unavailable` **停船**。
表象是「通道坏了」，真因是路径改写自杀：同一批 panel 席用主仓路径跑了 10.9 秒、正常出票。

## 失败模式

- ⛔ 只看「改写成功了没有」，不看「改写后那东西在不在」——`exit 2` 会被误读成通道故障。
- ⛔ 静默回退：回退不打日志，下一个人还得从头查一遍这个坑。
- ⛔ worktree 开在主仓内部时，多形态匹配会把已改写路径再改一次，白记一条假跳过。
