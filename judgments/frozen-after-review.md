# frozen-after-review

> 评审之后内容一变，票即作废
> kind: gate
> proof: commit refuses content changed after review

## 怎么判

commit 前重算 worktree 指纹，与评审那一刻不符就拒。

## 为什么

评审的是那一刻的文件。改了不回评，票就是对另一份东西的背书。
