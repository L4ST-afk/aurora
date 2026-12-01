# paths-outside-repo

> 改动落在 worktree 之外，就说清哪几类证据不覆盖
> kind: notice
> proof: allowed_paths 出仓要警告「diff 与指纹不覆盖它」，且不拦（build/test 照样真验）

## 怎么判

`preflight_refusals(task, repo)` 拿到 `repo` 时，对 `allowed_paths` 里**绝对路径**的那几条做
`realpath` 比较：不在 `repo` 内 ⇒ 警告 `allowed_paths_outside_repo`，正文点名条数与路径，
写明「这些改动永不进 worktree」。⛔ 不拦——跨仓的卡确实存在。

## 为什么

真事故：一张卡改的是 `--repo` 之外的另一个目录。活干完、build/test/goal 全过，
回执却写「改动 0 个文件（无）」，指纹是空集的 sha256——因为 worktree 里本来就什么都没有。
**「只改了允许路径」与「被测指纹」这两类证据对它全瞎**，而它们正是仲裁「有没有越界」的那两类。
不拦是承认这类卡有正当用途（改另一个仓的文档），但要让人在花钱之前就知道自己在拿哪几类证据。

## 边界

只查 `allowed_paths`，⛔ 不追命令里出现的路径（那条路追不完）；相对路径一律按仓内算，
所以「出仓」只报得准绝对路径那一种写法。
