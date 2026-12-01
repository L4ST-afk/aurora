# ready-conjunction

> 任一条必需证据失败即 stuck，⛔ PASS 不许抵消 FAIL
> kind: gate
> proof: failing goal_check blocks ready_to_commit

## 怎么判

放行是合取：build／test／review／goal 逐条为真才算到岸。任一条红就 stuck，哪怕其余三条都绿。

## 为什么

闸门最容易腐化的地方是「这次先放过」。一旦允许用别的绿灯抵一条红，闸门就退化成计分板。
