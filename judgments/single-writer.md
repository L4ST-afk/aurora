# single-writer

> 同一张卡同一刻只许一个进程跑
> kind: gate
> proof: concurrent run is refused by lock

## 怎么判

sololock 抢不到就拒第二进程（rc=2），并说清锁被谁持有。

## 为什么

两个进程同写一个 worktree，指纹、账本、回执会互相踩；这类损坏事后查不出来。
