# test-target-worktree

> build/test 命令里的主仓绝对路径，跑的时候指向被验的 worktree
> kind: gate
> proof: 命令改指 worktree：主仓路径存在才重写，系统路径、相对路径、worktree 缺项都不动

## 怎么判

卡在 worktree 里跑 build/test 时，命令中写死的主仓绝对路径改写成该 worktree 路径；
`/usr/bin/...` 等系统路径、相对路径、以及「主仓是另一路径前缀」的情况一律不动。
没有 worktree 时原样返回。环境另递 `AURORA_WORKTREE` 给命令侧。

## 为什么

`test_command` 写成 `python3 <库根>/.../selftest.py` 时，
测的是主仓、改的是 worktree：worktree 的改动没被自己的自检覆盖，
主仓别的会话一动，卡就莫名其妙红。测的和改的必须是同一棵树。
