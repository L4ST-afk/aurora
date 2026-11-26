# 选角：随口说、看清单、探真活

`crew` 子命令的细节都在这里。SKILL.md 只留判据行与指针。

## 一、随口说（`--say`，1.22.0）

用户不必记 `provider/model` 全名，也不必拼命令：

```sh
aurora crew assign --say "船长用 gemini" --say "大副随便" --say "水手 deepseek flash"
aurora crew assign --say "船长用 gemini" --dry-run    # 只看「我读成了什么」，不落盘不探活
```

解析器 `crew_resolve.py` 只把**称呼**翻成候选；真落档仍靠探活回执核。
⛔ 不靠名字猜——名字只是「先试这个」，不是「这个能用」。

### 三条判据（内化自本地AI通道 38／45 号档）

| 判据 | 含义 | 后果 |
|---|---|---|
| **在册 ≠ 可调** | 清单里有名字，不代表现在能派 | 真落档只认回执 `contextSnapshot.provider/modelId` |
| **旧 id 漂移** | 死的是名字不是能力 | `longcat-2.5-preview-free` 已改名 `longcat-2.5-free`，给提示不判死 |
| **静默回退** | 有的桥回 `ok:true` 但落档不是你要的 | 必须比对 provider/modelId，⛔ 不看 `ok:true` |

### 「随便」不是错误

`--say "大副随便"` 时按角色给候选，逐个探活，第一个真落档的胜出：

- 评审席（captain／mate／second_mate）：优先跨供应商，避免同源自评
- 实现器（sailor）：优先快且便宜

## 二、看清单（`crew models`，1.22.0）

```sh
aurora crew models                  # 默认按船长视角
aurora crew models --role sailor    # 按实现器视角
aurora crew models --json
```

做三件事：认当前 harness（PATH + 环境变量）、现取该 harness 的模型清单、按角色给推荐。

**为什么现取而不是硬编码**：清单会变（旧 id 漂移）。perch 对未知模型名会把整张可用表
吐在报错里——这是唯一不花钱、不需要登录态就能拿到清单的路子：

```sh
perch run "x" --model __nope__ --json
# → 未知的模型：__nope__。请尝试等级（standard, ...）、auto，或指定名称的模型（a, b, c ...）
```

⛔ **只给候选，不判可用**。清单外的名字照样能填，探活会告诉你落没落档。

## 三、交互选角

`crew assign` 无参数进交互时，先报「你手上有什么」（当前 harness、还装了什么、档位、点名候选），
然后每个角色那一栏可以：

- 填**编号**（从推荐里挑）
- 填**名字**（清单外的也行）
- 说**「随便」**（按角色挑第一个候选）
- 直接**回车**（自己拼命令）

## 四、探活两级

| 级别 | 做什么 | 用在哪 |
|---|---|---|
| 浅 | 查命令第一个词在 PATH 里吗 | `crew show`（快） |
| 深 | 真跑一次最小探活，读回执 `contextSnapshot` 比对声明 | `crew probe`、`run` 前的船员闸（几十秒） |

⛔ 判据不看退出码、不看 `ok:true`——只看落档的 provider/modelId。
2026-11-25 实测：`perch run --model gemini-4-hydrogen` 回 `ok:true`、正文正常，
但回执 `contextSnapshot.provider` 是 `auto`——**模型名被静默回退，命令却成功了**。

## 五、评审席必须能读能跑

`probe_review_capability()` 拦三种情况：`--mode ask` ⇒ 拒；没写 `--mode` ⇒ 拒
（默认档未必带工具）；`--mode agents`／`plan` ⇒ 过。本地脚本类（`python3 scripts/review.py`）
直接放行——它本来就能读文件。

为什么：ask 档的评审席没有读文件与跑命令的工具，它只能说「我看不到，不能判」——
但进程退出码是 0，`legacy_all` 把「进程退出了」读成「评审通过了」。

## 决策权在船内（2026-11-26 教师令）

船的意义是把判断分摊到角色上，不是把判断往上递。凡属**工程内部**的事——体量下沉到一层引用、
references 拆分、判据归位、补自检闸、修死链字面、卡住时换通道——由**当事角色当场判、当场做、
当场记账**（`aurora` 的账本与 `_chg_*.md` 就是账），⛔ **不升给用户**。

只有三类才上呈：① 会动**教师／客户既定口径与对外承诺**的；② 会改**交付范围或发件格式**的；
③ 真缺能力且无法用现成件补（例如需要新账号、新额度、新设备）的。其余一律自己拍板；
拍不准时按「⛔ 不猜、先查现成」办，并把不确定点写进交接件，别用提问换安心。

## 六、实现席：外部手 / 宿主 / 没有（1.29.0）

「谁动手改代码」与「谁当评审」是两件事，⛔ 别拿一个角色全包。三种态：

| 态 | 卡上怎么写 | 循环行为 |
|---|---|---|
| 外部手 | `implement_command` | 正常路径：跑命令，按 `step` 退出码判这轮红绿 |
| 宿主 | `implementer: "host"` | **不跑命令**。停在 `implementing`、退出码 3，等 `evidence/implement.done.json` 到场后 `run --resume` 续 build/test/评审 |
| 都没有 | —— | 预检拒 `adapter_missing`（配 `fix:` 提示补哪个字段） |

**为什么要宿主这一态**：`lescio-metrics-p0` 实测，水手席（Loomy 脑 ＋ oc 手）两次 run 都零落盘，第二次跑满
1800s 被 `-9`。它每回合约 2 分钟，30 分钟走不到「写文件」那一步 ⇒ **慢脑当脑，宿主当手**。
⛔ 别用「把 timeout 加到 5400」来解决：那是拿钱赌它某回合恰好变快，账单是真的，结论仍不可复现。

**交接单三字段**（`evidence/implement.done.json`）：`files_changed`（改了哪些文件，⛔ 不许写「若干」）、
`gates`（跑过哪些闸、各自退出码）、`why_host`（为什么这轮不由外部手做）。缺字段 ⇒ `host_handoff_invalid`，
卡停在 `implementing` 并把缺什么写进 `result.md`，⛔ 不猜、不替他补。

**代价要记账**：宿主代做的卡，评审照旧走外席（两席都 abstain 时通过权仍在船长），事实标签是
「未由卡上实现器产出」——⛔ 不许把宿主实现的卡写成 `implemented_by: <外部模型>`。
