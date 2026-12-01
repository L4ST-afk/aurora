# 外部网关与计量 · 只当旁证

> 从 SKILL.md 下沉（1.30.4，主文件 500 行硬限）。两节同一件事：**外面的数字和外面的服务都不许改判**。

## 一、外部网关接口（magpie 等）

本件不内化任何网关，只把阶段身份放进环境变量，交给命令侧自己决定：

| 变量 | 值 |
|---|---|
| `AURORA_TASK_ID` | 当前卡 id |
| `AURORA_STAGE` | `implement` / `fix` / `build` / `test` / `review` / `acceptance_review` / `goal` / `feedback` / `panel` |
| `AURORA_MODEL_GROUP` | 卡上 `model_group`（未声明则不存在该变量） |

所以一条命令可以写成「按阶段选组」的形式，例如：

```bash
# implement 段用强模型组，review 段固定交给另一家族
[ "$AURORA_STAGE" = review ] && magpie claude group/review && claude -p "$TASK_PROMPT"
```

这样做的好处是**裁决独立从提示词约束升级成路由约束**：实现和审查不仅要求「不是一个代理」，还可以要求「不是同一个模型家族」。但这条仍由你自己保证——本件只看退出码。

⛔ 本件不 import magpie、不调它的 HTTP 接口、不代它做额度轮换：一旦内化，就从一个「可替换的容器」变成「绑死某个网关」，第 7 条区别（无供应商绑定）就没了。要真实成本计量，走「网关记账 + 本件只当旁证」的路，别让它直接改判 `ready`。

## 二、计量（opt-in）

~~并行/长跑时 `cost` 一律传 0，成本闸等于开着的~~ → **口径修正（2026-11-24）**：成本闸现在是**逐轮判**的——每轮开始前查账本累计花费，超了这轮就不启动（`blocked_reason=cost_ceiling`）。并行器不再传 `--cost 0`（那等于把未知写成 0），改为按卡自身上限挡；卡没写正数上限直接拒启。累计花费记在 `.aurora/tasks/<id>/ledger.json`，跨进程有效。想让「花了多少」有据可查，跑计量器：

```bash
python3 scripts/aurora.py meter --repo . --task <id> --log ~/.magpie/usage.jsonl
```

- 只认两样：日志里能对上 `--id-key`（默认 `task_id`）的行、行里有 `--cost-key`（默认 `cost`，也认 `usage.cost` 等常见名）。
- 产物：`evidence/meter.json`（按阶段拆分，观测来源记在 `meter.json.cost_source: gateway-log`）+ `receipt.cost_observed`。
- ⛔ 不写 `state`、不写 `ready`、不覆盖 `cost`，**也不改 `receipt.cost_source`**（那个字段说的是「裁决用成本从哪来」，一次旁证观测不该把它改写成 gateway-log）；超 `cost_ceiling` 只打印警告。理由：让外部服务的数字改判，等于把裁决权交出去。
- 没有 id 字段的日志行默认跳过；确实整份属于这张卡时才用 `--include-untagged`。
- 日志格式不固定，本件不猜：字段对不上就 `--cost-key usage.total_cost` 之类调，或先 `--dry-run` 看命中几条。

## 三、这两条的公共判据

外部读数只进 `evidence/`，不进 `ready` 合取；外部服务只被调用，不被内化。
要判自己有没有越界，只问一句：**「把这个数字删掉，裁决会变吗？」** 会变 ⇒ 越界。

成本/超时缺口的方案与 GitHub 先例另见 [cost-timeout-adapters.md](cost-timeout-adapters.md)（块②产出，2026-11-29）。
