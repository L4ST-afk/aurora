# command-compiles

> 卡内命令先编译：python 代码编不过就在花钱前拒
> kind: gate
> proof: 卡内 python 代码编不过要在花钱前拒（红的是语法，不是实现）

## 怎么判

`preflight_refusals` 把卡内 `implement_command`／`fix_command`／`build_command`／`test_command`／
`goal_check`／`feedback_command`／`review_commands[]`／`panel_commands[]` 里能机械取出的
`python -c '<代码>'` 交给 `compile()`（**只编译、不执行**）。抛 `SyntaxError` ⇒ 拒，exit 4，
码 `card_command_syntax_error`，`fix:` 一句写清「先本地单跑一遍再发船」。
取不出代码形态的命令（heredoc、`sh -c` 拼出来的）一律跳过，⛔ 不猜。

## 为什么

真事故：一张卡自带的 `test_command` 是个 `python3 -c` 列表推导，括号从生下来就配不上。
跑到测试阶段必红，失败正文里全是命令原文——**红的是语法，读起来却像实现坏了**。
`validate_task` 只管字段齐备与类型，从来没人验过命令编不编得起来；于是「这张卡永远进不了 ready」
这件事要付掉一整轮实现钱之后才知道。

## 边界

管不了 heredoc、管不了 `sh -c` 拼出来的东西、管不了运行时才炸的错（那是 build/test 的事）。
它只回答一句：「这条命令在语法上有没有可能跑成功」。
