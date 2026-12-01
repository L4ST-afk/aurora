# 收卡与批次门（intake · preflight）

> 1.30.9 按用户令加：**任何进天明渡的活，发船前都得有一张合规的卡**。
> 这张卡可以是你自己写的，也可以是另一个 agent 会话按天明渡格式生成的——
> 后者尤其重要：写卡 agent 默认只写工作与验收，角色字段留空并继承本机全局 `crew.json`；只有用户明确指定这一趟的席位，才让角色配置跟着卡走。

## 一、为什么要有「收卡」这一步

以前卡只有两个入口：`init --file tasks.json`（整批导入，顺手把状态全冲一遍）
和 `setup --interview`（生成草卡，不并库）。于是「别的会话替我拟了一张卡」只剩两条歪路：
手改那个大 JSON，或者干脆不经天明渡直接干。**没有收件口，就没有出处，也没有校验。**

`intake` 补的正是这一段：一张卡一个文件，校验通过才进库，并把「这卡哪来的」记在卡上。

## 二、一张卡长什么样

两种格式都收，⛔ 不做自由文本解析：

```markdown
# 航 fix-login

> 出处：另一会话按天明渡格式拟的卡（未指定角色，继承全局）

```json
{"id": "fix-login", "description": "…", "acceptance": ["…"], "allowed_paths": ["src/"],
 "protected_paths": [], "max_attempts": 1, "timeout_seconds": 5400, "cost_ceiling": 2.0,
 "build_command": "…", "test_command": "…",
 "approval_policy": "none"}
```

`> 出处：` 那一行是人读的；机器读围栏里那份 JSON。纯 `.json` 文件也认（围栏可省）。
出处缺省时 `origin.note` 留空，⛔ 不替人编一句「来自某会话」。

## 三、硬拒的三条

1. **字段校验**（`validate_task`）——缺什么当场点名，⛔ 不等到发船。
2. **可行性**（`preflight_refusals`）——「`ready` 合取永远不可能成立」的卡收不进来：
   没有 `test_command`、`review_commands` 为空又没声明 `approval_policy: none`、
   评审命令被放进一个明确没有工具的档位（`reviewer_capability_missing`）等。
   以前这类卡要跑到实现＋测试都做完才说不行，等于先付一整轮模型钱。
3. **id 不覆盖**——已在库就拒。唯一的例外：库里那张**仍是 pending** 且你显式给了 `--force`。
   跑过、签过字的卡连 `--force` 也拒（重收会把它 push 回 pending，等于把证据账撕了）。

入库后每张卡多一段 `origin`：

```json
{"file": "cards/fix-login.md", "note": "另一会话按天明渡格式拟的卡",
 "sha256": "bb95a37959ddbdb1", "ingested_at": "2026-11-27T01:35:56Z"}
```

`sha256` 是收进来那一刻那份文件的指纹（前 16 位），用来回答「这卡自收进来后被改过没有」。

## 四、卡级船员（默认不写，用户明确指定才写）

**默认空缺**：`implement_command`、`fix_command`、`review_commands`、`sailor_model`、`reviewer_models`、`panel_commands` 与 `crew` 都不写，收卡、预检和发船时在内存中继承全局，⛔ 不把默认值写回卡面。只有用户明确要求这张卡的角色／模型／命令时才覆盖；⛔ 写卡 agent 不根据当前会话或历史航次自行选席。

`crew` 只认四席：`sailor`／`captain`／`mate`／`second_mate`，每席是命令串或
`{"command": …, "model": {"provider": …, "model": …}}`。

- **整席覆盖，⛔ 不半合并**：卡上写了 `captain`，就以卡上那一席为准（含模型），
  免得造出「命令取自卡、模型取自全局」这种两边都不存在的组合。没写的席仍用全局那份。
- **⛔ 不写回全局**：卡级船员的探活结果不进 `~/.config/aurora/crew.json`——
  那是另一条船的账。`probe_cached` 见到 `_card_override` 就不写缓存。
- `run` 的 `loop.log` 会记一行「船员：卡上覆盖了 captain（全局那份不动）」，事后能追。

## 五、批次门：`preflight --all`

```bash
aurora.py preflight                 # 全部 pending
aurora.py preflight --tasks a,b,c   # 只问这几张
```

**只读**：不改 state、不写回卡、不发船。一次把四件事问清：

- 逐卡：`ready` 合取的闸门齐不齐（复用 `preflight_refusals`，⛔ 不另立裁决）。
- 船员：这一张合出来的四席缺谁、哪席的可执行文件探不通
  （**只查可执行文件在不在**；模型落档留到发船时深探，⛔ 不在这里花 76 秒）。
- 批次：`cost_ceiling` 之和（够不够你的预算）。
- 同坞：按「处」聚簇，给出自动串行组与「疑似同一件事」的并卡候选。

退出码：`0` 全过；`4` 有硬伤（和发船前的预检拒绝同一个码）。
撞坞扫不出来时印「这轮没扫」，⛔ 不写成「没冲突」——缺席式断言在空域上恒真。

## 六、坑

- **收卡不查命令跑不跑得动**：`implement_command` 建不了目录（`Path('src')` 不存在）这种事，
  intake 不知道，发船后卡会停在 stuck。要拦这种，只能让卡自己的 `build_command` 里去建目录。
- **`--dir` 是相对仓根的**：`--dir cards` 读 `<repo>/cards`，⛔ 不读当前工作目录。
- **`init --file` 仍会冲状态**：急着整批导入用 `init`，要留出处、要逐张校验就用 `intake`。
