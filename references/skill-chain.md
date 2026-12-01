# 技能连锁（skill chain）

> 1.30.11 按用户令加：发船前先看「这张卡该读哪几卷技能」，写进卡上的建议位，递给实现器。
> ⛔ 本件只递位置：不读技能正文、不跑技能脚本、不进 `ready` 合取。

## 一、为什么不是「一条卡挂一串技能」

把「相关」压成一张扁平清单，一条卡很容易挂上五六件互相无关的卷——实现器读到的上下文里
一半是噪音，还每件要几千 token。所以要先把关系拆开：

| 关系 | 判据 | 该挂什么 |
|---|---|---|
| `touches` | 卡的 `allowed_paths` 落在这个技能目录里 | 该技能**自己的闸**（`selftest.py`／`check_limits.py`…），⛔ 不是它的正文 |
| `applies` | 卡里点了这个技能的名（中文名／拉丁名） | 该技能正文 |
| `mentions` | 名字出现过但判不出用途 | 本版并入 `applies`，`why` 写清「卡里提到」 |

典型反例（别照抄）：一张改 `来雪亭/scripts/check-shape-parity.py` 的卡，产出物是“一个校验脚本的改动”，
不是排版产物——挂罗蛇／浮龟的正文不适用，该挂的是来雪亭自己的自检。

## 二、匹配只做确定的事

1. **路径段命中**：`allowed_paths` 里出现 `skills/<目录>/`（`./skills/X`、`X/a.py` 也算），
   ⛔ 不用裸子串比（`X` 会误吃 `XX`）。
2. **名字命中**：卡的 `id`／`description`／`acceptance`／`forbidden` 里出现该技能的别名
   （目录名拆中文段与拉丁段：`来雪亭Lesciotia` → 来雪亭／Lesciotia）。
3. 最多 **3 件**，`applies` 排前。⛔ 不猜「产出物类型该用哪卷」——那要模型判断，属于另一档 opt-in；
   误报代价不对称：多带一卷＝几千 token＋把实现器带偏，漏带＝它自己也会翻技能目录。

## 三、索引来自磁盘，⛔ 不是常量

```bash
aurora.py skills --list                       # 看索引（名字／目录／kind）
aurora.py skills --build                      # 扫库 → chain.manifest.json（发布用）
aurora.py skills --build --root ~/other/skills
```

- `scan`（本地默认）：扫 `<技能库>/*/SKILL.md` 的 front matter（`name`／`description`），
  别名由目录名推。**加一个技能目录＝自动进索引，不用改代码。**
- `manifest`（公开版）：只认随包走的 `chain.manifest.json`。清单由 `--build` 生成，
  加技能到 GitHub 就是「放目录 → 重跑 build → 提交清单」。
- `off`：一件不挂。

`AURORA_CHAIN_MODE`／`AURORA_SKILLS_ROOT` 可覆盖；前者只认这三个值，写错直接拒。

**跳过符号链接**：库里可能有指向另一技能的别名目录（`agent-playbook` 那种），跟着扫会把同一个技能
算成两件、名字还跟目录对不上。

## 四、写在哪、递到哪

卡上（建议位，⛔ 不是裁决）：

```json
"skills": [{"name": "罗蛇Rassarpa", "path": "skills/罗蛇Rassarpa",
            "relation": "applies", "why": "卡里提到「罗蛇」"}]
```

发船时只拼成环境变量，一行一件：

```
罗蛇Rassarpa｜skills/罗蛇Rassarpa｜applies｜卡里提到「罗蛇」
```

⛔ 不塞正文：读哪卷、读多少由实现器决定。这与 `AURORA_FORBIDDEN`／`AURORA_SOURCES` 同一口径——
本件递事实，命令侧决定怎么用。

## 五、边界与开关

- `intake --no-chain`：收卡时一件不挂。
- 卡上已经写了 `skills`：⛔ 不覆盖，自动只填空位（人写的优先）。
- `preflight`：卡上有连锁就印出来；没有就算一份**建议**（`--skills-mode off` 不算），⛔ 不写卡。
  `touches` 还会列出该技能自带的闸，`⛔ 本件不代跑`。
- 形状错（不是列表、缺 `name`／`path`、`relation` 乱写）由 `validate_task` 当场拒。

## 六、坑

- **别拿技能名当关键词猜**：`来雪亭` 出现在卡里只说明它被提到，不说明这活要排版规范。
- **公开版别扫用户的全库**：那会把无关技能灌进索引。清单优先，缺了才回落磁盘并在日志里说明边界。
- **清单要跟随技能正文**：每条带 `sha256`，正文改了就要重跑 `--build`，否则匹配还按旧描述走。
