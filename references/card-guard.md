# 改卡前三条（2026-12-01，aurora-guard-p1）

> 从 SKILL.md 下沉（2026-12-02，aurora-cost-proof-p1 验收第 10 条：SKILL.md ≤500 行）。


2026-12-01 两件事：宿主把**已入港**的 `mutual-learning-operations-p1` 当未竟卡改了卡面，改动只能整件回滚；
同时两张卡撞同一个航次码 `61128VF`，而 `status` 照常显示、没人报错。两条都不是「不知道规矩」，
是**规矩没落成闸**。所以动手改任何卡面之前，先过这三条：

1. **先查状态**：`aurora cardcheck --path cards/<卡面>.md`。
   `rc=0` pending 可改；`rc=3` **已入港，改卡面无效**，走 supersede；`rc=4` 卡面本身不成立或库里没这张卡。
2. **再查撞号**：`aurora codes`。`rc=2` 先修号（`codes --fix` 只动 pending 未发船的卡）再谈改卡。
3. **committed 卡面只读**：改动以 `<id>-p2` 形式开新卡并引用旧卡（`origin` 里写清「supersede <旧 id>」），
   ⛔ 不改旧卡卡面、⛔ 不改旧卡 `state`。

`intake` 撞已存在非 pending id 时复述**同一套话术**（不再只说「已在库」），且 `--force` 对它无效。
三状态写面表、supersede 命名、撞号处置四步（发现→`codes --fix`→`codes` 复扫→CHANGELOG 留痕）
见 [references/card-lifecycle.md](references/card-lifecycle.md)。
