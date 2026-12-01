# state-gate

> 已结案的卡不许被再一次 run 重开
> kind: gate
> proof: state gate refuses re-run of a finished task

## 怎么判

ready_to_commit／stuck／committed 上再 run 直接拒，要改走 resume／--rework。

## 为什么

静默重跑会让「已签字」的结论失去可追溯性——签的是哪一版说不清。
