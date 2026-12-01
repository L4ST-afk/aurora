# cost-ceiling

> 超支的那一轮不许开工
> kind: gate
> proof: cost ceiling stops task

## 怎么判

每轮起跑前比对 cost_ceiling，超了记 blocked_reason 与 skipped_reason，不开命令。

## 为什么

事后记账只能证明超支，不能阻止超支。
