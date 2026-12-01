# index-sync

> 判据与索引不同步即红
> kind: rule
> proof: 判据索引与 judgments/ 不同步就红，同步时 --check 通过

## 怎么判

判据一条一个文件，references/judgments.md 由 scripts/gen_index.py 单向生成；--check 比对全文。

## 为什么

手抄的目录一定会漂。漂了以后，人按目录理解系统，代码按别的意思跑。
