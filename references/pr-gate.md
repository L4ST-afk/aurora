# 外部 PR 准入闸（pr_gate）

公开镜像仓一旦收外部 PR，「这条能不能合」就变成每轮都要重做一遍的判断：拉分支、看改了
哪些文件、试合看冲突、跑自检、看有没有把本机路径与凭据带进公开面。判断每次都一样，却
没有载体——换个人或换个 agent 接手，全靠记忆。

本卷把这段收成一处可机判的闸：**同一套判据，CI 与本地维护者共用**。判据住在
`scripts/pr_gate.py`，CI 只负责把它跑起来，⛔ 不在 workflow 里再写一份标准。

## 身份闸：新面孔判人签，联署直接拦

公开仓的 Contributors 只由两处推导：**提交邮箱**映射账号，以及提交末尾的 **`Co-authored-by`**。所以「删除某个 Contributor」只有两条路——重写历史，或把它加进白名单不判。前者会抹掉真实署名，本闸默认不做。

- **新贡献者**（作者／提交者未在白名单）→ `HUMAN`。⛔ 不拒之门外：任何人的 PR 都进闸，只是要人签一次。
- **未登记的 `Co-authored-by`** → `BLOCK`。外部贡献者请自己提交；「人提交、机器挂联署」没有正当场景，而这正是陌生账号混进 Contributors 的唯一口子。
- 人签认可后登记：`python3 scripts/pr_gate.py trust --email <邮箱>`。它只改 `pr-policy.json` 的白名单，⛔ 不碰历史、不改署名；策略文件本身列在人签前缀里，改它要人过。

## 三档裁决

| 裁决 | 含义 | 后续动作 |
|---|---|---|
| `PASS` | 机判全绿 | 可进合并队列；真合仍要显式 `merge` |
| `HUMAN` | 机判不反对，但碰了人签路径 | ⛔ 不自动合；人工看过再合 |
| `BLOCK` | 冲突或实质风险 | 退回作者改，写明命中项 |

人签路径是「改门槛本身」的那一类：`.github/`、`LICENSE*`、`NOTICE`、
`scripts/selftest.py`、`scripts/selftest-baseline.txt`。改了它们，机判就失去了裁判资格。

`scripts/selftest.py` 另有一条细化：**只加用例（增 ≥ 删）降为提示，不算改门槛**——修一处
bug 顺带补一条回归用例是正常写法；删行、放宽断言、改基线才判人签。判据落在行数上，不靠
人读标题猜意图。

## 五道闸

1. **合入闸**：在临时 worktree 里真合一遍，冲突逐条点名；stack 模式按 PR 序号累积合入，
   后面的被前面挤冲突就单列「被挤冲突」，不当作坏 PR。
2. **路径闸**：只认策略允许的前缀；符号链接与文件模式改动一律拦——它们能绕过前缀判断。
3. **体量闸**：文件数与增删行数上限。超了判「该拆成堆叠 PR」，而不是硬审一个大补丁。
4. **编译闸**：改动过的 `.py` 与 `scripts/*.py` 全量 `py_compile`；再验 CLI 契约
   （`--help` 必须绿，缺参必须报用法错）。
5. **公开面闸**：只看新增行；本机绝对路径、私钥头、GitHub/AWS/API 令牌形状命中即拦。
   `someone`／`user`／`runner` 这类占位名不算泄漏——夹具本来就该这么写。

## 用法

```sh
# 看队列
python3 scripts/pr_gate.py list --repo <owner/name>

# 审一条 / 审子集 / 审全部；--stack 按序累积试合；--full 末态跑全量自检（慢，多条自动含 stack）
python3 scripts/pr_gate.py review --repo <owner/name> --pr 18 --full
python3 scripts/pr_gate.py review --repo <owner/name> --prs 3,5,8 --stack --full \
    --tmp-root ~/some/nested/dir
python3 scripts/pr_gate.py review --repo <owner/name> --all --stack --full

# 合并：只认同 head SHA 的最新 PASS 裁决；默认要求跑过全量自检
python3 scripts/pr_gate.py merge --repo <owner/name> --pr 18 --yes

# CI 里对一棵已检出的树做同一套快检
python3 scripts/pr_gate.py check --root . --base origin/main
```

批量快检逐条试合到各自的目标分支。`--stack` 和 `--full` 需要同一目标分支。
如果所选 PR 同时面向 `main` 和维护分支，命令在写入裁决前退出 2，并按目标分支列出可直接执行的 `--prs` 命令。

**full 档的语义**：`--full` 在试合后的树上跑一次全量自检。单条验证该 PR，多条验证按序合入后的组合。
全量自检失败时 `review` 以非零码退出。绿了才把**按序合入且 PASS** 的裁决升为
`full` 档（证据是组合末态，每条 PR 都是它的前缀，且全部可回滚）。HUMAN、BLOCK、被挤冲突的
不升档。⛔ 逐条单跑全量自检不是默认——9 条 × 15 分钟不现实，组合末态才是真正要上线的树。

**`--tmp-root` 决定临时工作树的位置。** 主自检按 `SKILL_ROOT.parents[1]` 推根的用例需要两级嵌套，
推出来的根还要命中脱敏指纹（含 `/Users/`、`dia-skills` 或日期形状），否则「仓外路径」「脱敏指纹」
用例会误判。可使用 `<tmp>/prgate-<日期>/`。

产物落 `.aurora/pr-review/pr-<n>.json` 与同名 `.md`（人读版），`stack.json` 记堆叠结果。
`.aurora/` 已进 `.gitignore`：裁决是过程件，不随仓发布。

## 边界（⛔ 不做什么）

- ⛔ **不判代码写得好不好**：那归评审席与人；本件只判「合不合得上、越不越界、公开面干不干净」。
- ⛔ **不 push、不改 PR**：它只读远端、只写本地裁决；把裁决贴回 PR 要显式 `--comment`。
- ⛔ **不替代全量自检**：快检只挡住明显坏件；`merge` 默认要求 `--full` 跑过，要跳过得显式
  `--allow-fast`，并在回执里留痕。
- ⛔ **不裁定作者资格**：白名单、标签策略都没写进默认策略；要加是维护者的决定，不是闸的默认。

## 已知短板

- 全量自检单轮十几分钟，九条 PR 逐条跑不现实；因此默认「快检逐条 + stack 末态跑一次」，
  接受「中间某条单独合会红、按序合才绿」的可能——真要单条合，就对那一条跑 `--full`。
- `gh` 与 `git` 是外部依赖；无网或未登录时 `review` 直接退出 2，⛔ 不假装审过。
- 占位用户名表是显式白名单，新增占位写法要么加表，要么会被当成泄漏拦下（宁可误拦）。
