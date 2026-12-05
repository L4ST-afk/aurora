# 提示词装配账（aurora-ledger-p1）

**目录**：[三问](#三问) ｜ [一段递不递](#一段递不递) ｜ [账的形状](#账的形状) ｜ [确定性](#确定性) ｜ [落点与入口](#落点与入口) ｜ [反向用例](#反向用例) ｜ [溯源两戳](#溯源两戳) ｜ [错误两层](#错误两层)

## 三问

给执行器的提示词若是一股脑递过去的（`stage_env` 把十几条环境变量拼好就发走），
出了偏差只能翻流水猜「哪段起了作用」。本卷把那一份装配**只读派生**成一张账，
逐段回答三个问题：

| 问题 | 账里的字段 | 判据 |
|---|---|---|
| **这段给没给** | `delivered`（`true`／`false`） | 三件共同决定，见下节 |
| **为什么没给** | `reason` | 只认词表里那五个值，⛔ 「按需」「优化」这类空话 |
| **这段是哪一版写的** | `prompt_version` ＋ 卡与回执上的同名字段 | 值从 `prompt_ledger.PROMPT_VERSION` 取，⛔ 手写、⛔ 从文档抄 |

## 一段递不递

由**三件共同决定**，缺一不可。⛔ 一律全塞（把没声明的东西也递进去），
也 ⛔ 为省 token 静默丢段。

| 决定项 | 取值来源 | 不满足时记 |
|---|---|---|
| **本卡声明** | `allowed_paths`／`references`／`skills`／`sources` | `card_not_declared` |
| **执行器能力** | 通道形状（有无读文件工具）、上下文窗口粗档 | `capability_no_tools` |
| **仓库现状** | 文件在不在、是否已 committed | `file_missing`／`not_committed` |

原因词表（`REASON_TEXT`，⛔ 加值要同时改人话层）：

| 值 | 人话 | 什么时候用 |
|---|---|---|
| `card_not_declared` | 卡未声明这一段 | 卡上根本没点名 |
| `capability_no_tools` | 执行器没有读文件/跑命令的工具，递路径它也读不到 | `--mode ask`、纯正文／标记型通道 |
| `no_content` | 这一段本身没有内容可递 | 空文件、空字段、没有 `plan.json` |
| `file_missing` | 卡上点名了这个文件，但仓库里没有 | 路径折不进仓库、或文件真不在 |
| `not_committed` | 文件在工作区但没进版本库，换一棵树就找不到 | `git ls-files` 里没有它 |

**能力画像的窗口档只有粗档**（大／中／小）：本仓没有统一能力表，⛔ 为此新建模型能力注册表
（那是另一张卡的事）。粗档按命令里声明的档位词判，⛔ 点厂商。

## 账的形状

```json
{
  "schema": 1,
  "prompt_version": 1,
  "capability": {"tools": true, "tools_known": true, "window": "小", "harness_kind": "unknown"},
  "segments": [
    {"segment": "card.description", "delivered": true, "status": "delivered", "reason": null, "chars": 319},
    {"segment": "references/executor.md", "delivered": false, "status": "withheld",
     "reason": "not_committed", "chars": 0, "detail": {"path": "skills/天明渡Aurora/references/executor.md"}}
  ],
  "summary": {"total": 52, "delivered": 51, "withheld": 1, "chars_delivered": 190182},
  "ledger_hash": "sha256:…"
}
```

- 段名按字典序排，⛔ 按发现顺序——顺序一变，逐字可比就废了。
- `chars` 是**字符数**，⛔ token 估算：猜出来的数不可复算。
- 卡上点一个**目录**（`.../references/`）时展开成逐卷一行。只记一行 `references/`
  等于没记——「这一趟到底递了哪几卷」才是真问题。
- `ledger_hash` 是整份账的确定性摘要，供复算比对。

## 确定性

同一输入两次生成**逐字相同**。为此：

- 账里 ⛔ 时间戳、⛔ 随机 ID、⛔ 请求 ID。
- 路径一律折成仓库相对写法；折不成的段记 `file_missing`，⛔ 把绝对路径写进账。
- 序列化走 `_canonical`（键排序、无多余空白）。
- 账与原文分开存：账只记段名、字数、原因，⛔ 存正文。

## 落点与入口

| 入口 | 出什么 |
|---|---|
| `aurora status --task <id>` | 一行读数：`提示词  52 段：给 51 / 没给 1，约 190182 字（v1）` |
| `aurora status --task <id> --json` | 原始卡 ＋ 独立只读键 `prompt_ledger`（⛔ 混进 state／evidence） |
| `aurora run --task <id>` | 计划落定后写 `<task>/evidence/prompt-ledger.json`，日志记一行 `prompt_ledger` 事件 |

**账是只读派生**：⛔ 成为任何判定依据。`ready` 合取、评审票、回执既有字段一律不依赖它。
算不出来只记一行日志，⛔ 拦开航。

## 反向用例

闸要有牙：⛔ 只测「账存在」，要测「账说真话」。`prompt_ledger.validate()` 查五件：

1. 未交付的段必须给原因，且原因在词表里；
2. 交付的段不许带原因；
3. 段名不重复；
4. 摘要计数与段清单一致；
5. **给了卡就查覆盖**：卡上点名的段整行消失即报红。

第 5 条是核心。前四条拿账验账——把漏掉的那行删掉、把摘要改圆，四条全过。
必须拿**卡当参照系**（`declared_segments()`）才验得出「账悄悄少了一段」。

自检：

```bash
python3 scripts/prompt_ledger.py     # 15 条，含三条反向用例
```

## 溯源两戳

卡与回执各带两项，值必须与代码常量同源：

| 字段 | 常量 | 落点 |
|---|---|---|
| `card_schema` | `card_upgrade.CARD_SCHEMA_VERSION` | 卡（`save_task` 写）＋ 回执（`write_receipt` 写） |
| `prompt_version` | `prompt_ledger.PROMPT_VERSION` | 卡（`save_task` 写）＋ 回执（`write_receipt` 写） |

⛔ 手写、⛔ 从文档抄。回执里能看出这趟用的是哪一版。
两个常量是两件事，⛔ 合成一个数：一个是「卡怎么写」，一个是「卡怎么变成递给执行器的那份提示词」。

## 错误两层

拒绝／警告／失败各给一句人话（不含 `path:line`、不含栈）＋ 一份机器可读 `details`。

- `AuroraError.message`／`fix` 是人话层，GUI 默认只显这个。
- `AuroraError.details` 是机器可读那份，`--json` 时随 `payload()` 出。
- ⛔ 人话层塞机器信息，⛔ details 改既有键语义——`payload()` 是错误体的独立形状。
