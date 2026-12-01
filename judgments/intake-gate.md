# intake-gate

> 卡要收进库，先过字段与可行性两检；收不进来就当场说，⛔ 不等到花完一轮模型钱
> kind: gate
> proof: intake 拒收永远到不了 ready 的卡（缺 test_command），且不写进库

## 怎么判

`intake` 一张一卡：先用 `validate_task` 验字段，再用 `preflight_refusals` 验「这张卡有没有可能 ready」。
任一硬拒即不入库（`tasks.json` 与 `.aurora/tasks/<id>/` 都不动），并把 `code：detail` 印在 stderr。
id 已在库也拒；例外只有「库里那张仍是 pending ＋ 显式 `--force`」。

## 为什么

卡过去只能整批 `init --file` 或 `setup --interview`，中间没有收件口——别的会话替人拟的卡
要么手改大 JSON，要么绕过天明渡。「到不了 ready 的卡」以前要等实现＋测试都跑完才被发现，
那是先付钱后拒收。收件口把这两件事都挪到花钱之前。

## 边界

⛔ 不判命令好不好用（`implement_command` 建不了目录这类事 intake 不知道），
⛔ 不替你补字段，⛔ 不覆盖跑过或签过字的卡。
