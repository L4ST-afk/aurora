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

**为什么现取而不是硬编码**：清单会变（旧 id 漂移）。快照型执行器对未知模型名会把整张可用表
吐在报错里——这是唯一不花钱、不需要登录态就能拿到清单的路子：

```sh
<exe> run "x" --model __nope__ --json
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
2026-11-25 实测：`<exe> run --model <名>` 回 `ok:true`、正文正常，
但回执 `contextSnapshot.provider` 是 `auto`——**模型名被静默回退，命令却成功了**。

## 五、评审席必须能读能跑

`probe_review_capability()` 拦三种情况：`--mode ask` ⇒ 拒；没写 `--mode` ⇒ 拒
（默认档未必带工具）；`--mode agents`／`plan` ⇒ 过。本地脚本类（`python3 scripts/review.py`）
直接放行——它本来就能读文件。

为什么：ask 档的评审席没有读文件与跑命令的工具，它只能说「我看不到，不能判」——
但进程退出码是 0，`legacy_all` 把「进程退出了」读成「评审通过了」。

### 5.1 评审席按角色专精分工（建议默认，2026-12-01 补）

现在 panel 是泛化 2–3 席，每席都只回 `pass` / `fail` / `split`。**泛化席的毛病是：三席都在
判同一件事**（「这活干成没有」），于是同一个盲区被复读三遍，票数看着多、覆盖面没变宽。

建议按**判什么**分席，而不是按「第几席」分：

| 席位 | 专找什么 | 典型问法 |
| :--- | :--- | :--- |
| **挑刺席** | 缺陷：边界没处理、错误路径没测、日志没说清、断言写成了恒真 | 「这段在什么输入下会错？」 |
| **唱反调席** | 证伪：结论的反面能不能立住、证据是否只挑了支持自己的那半边 | 「如果这个结论是错的，会看到什么？」 |
| **审计席** | 证据链：每个数字/结论能不能追到工具结果、行号、文件 | 「这条读数出自哪次运行？」 |

**为什么比泛化三席全**：三个维度（缺陷面 / 反证面 / 证据面）互不重叠，合起来才是一张网；
三席都判「过没过」只是同一张网叠三层。

**落地约束**：
- 席位专精只改**问法与判据**，不改 `pass` / `fail` / `split` 三档语义，也不动合票规则。
- 席位名写进 panel 配置或卡上 `panel_commands` 的说明里，让回执能看出「这票是谁投的、投的哪个维度」。
- ⛔ 别把专精席当成「加闸」：它不新增拦截条件，只是把同一轮评审的注意力分开。
- 席数不够时（只有 2 席）优先留**挑刺 + 审计**：缺陷面与证据面是硬伤，反证面可以由挑刺席兼。

### 5.2 评审不得自拟验收（2026-12-04，航次 61203NE）

一张卡的验收是**有限条文的合取**，「哪里还不够好」是**开集**。不设边界的评审席会稳定地滑向后者，
而它引用的确实还是卡面上的字——只是把禁令的**作用对象**换了。

现场：卡面写「⛔ 不许把默认路径**改成**环境变量或可写配置」，基线里的库根定位函数本来就读
`AURORA_LIBRARY`（作为「显式声明」），本卡没动它。三席连续三轮判 fail，理由都是「默认路径受该变量控制，
违反禁项」——即把「不许把 A 改成 B」读成了「文件里不许出现 A」。补了三组机器事实仍 fail，
最后由人裁定「按卡面：默认行为不变」才转 pass，分歧本身烧掉约四小时。

落地（⛔ 写进提示包，别写在文档里指望评审自觉）：`review_bridge.py` 在「验收条款」块尾固定三行边界句——

- 只能按卡面条文判；卡面没写的额外要求（含对既有基线的改写要求）**一律不得**作为 fail 依据。
- 引 `⛔` 类禁令先做二选一：它禁的是「把既有 A **改成** B」的改动，还是「A **不得出现**」的存在？
  被判对象在基线里已有 A 且本卡未触碰 ⇒ 不构成违反。
- 指不到一条原文的 fail 票，等于审查方自拟标准 ⇒ 该票应记 abstain。

**身份同源（同一轮的第二个缺口）**：换席时 `crew assign` 只换了 `command`，`reviewer_id` 仍是旧的 ⇒
票面自报新 id、注册仍旧 id ⇒ `review_invalid`，白烧一轮。修法：命令里声明 `--reviewer-id` 就刷新注册，
没声明就清空（⛔ 拿上一次的 id 当这次口径）；落卡时 `reviewer_ids` **命令优先**；不符的票面多带
`identity_expected`／`identity_reported`，让人一眼看出是哪一头没同步。

**falsifier**：① 卡面写禁令 A，基线已存在 A、本卡未改 ⇒ 三席都必须 pass 或 abstain，⛔ 不得 fail；
② 真把 A 改成 B ⇒ 必须 fail；③ `crew assign` 换到一个命令里带新 `--reviewer-id` 的席位后，
`~/.config/aurora/crew.json` 的 slot 与落卡 `reviewer_ids` 都必须等于新 id；④ 命令里不带 id ⇒
注册值必须被清空而不是继承旧值。

## 决策权在船内（2026-11-26 用户令）

船的意义是把判断分摊到角色上，不是把判断往上递。凡属**工程内部**的事——体量下沉到一层引用、
references 拆分、判据归位、补自检闸、修死链字面、卡住时换通道——由**当事角色当场判、当场做、
当场记账**（`aurora` 的账本与 `_chg_*.md` 就是账），⛔ **不升给用户**。

只有三类才上呈：① 会动**教师／客户既定口径与对外承诺**的；② 会改**交付范围或发件格式**的；
③ 真缺能力且无法用现成件补（例如需要新账号、新额度、新设备）的。其余一律自己拍板；
拍不准时按「⛔ 不猜、先查现成」办，并把不确定点写进交接件，别用提问换安心。

**分界线补一条：可逆性**（2026-11-27 用户令「减少批复，能自己判的先做」）。
上面三类管「该不该上呈」，这条管「上呈之前先看能不能撤」：

| 情形 | 做法 |
| :--- | :--- |
| 有判据、可逆（改文件、补证据、重跑闸、修死链、提预算重试） | **直接做**，做完在回执里写「做了什么、依据哪条判据」 |
| 有判据、不可逆（commit／push／删数据／对外发送／花钱越过上限） | 停下等人——这是 `--yes` 与 `AURORA_MANUAL_COMMIT` 存在的理由 |
| 无判据（验收标准本身要改、两个方案都自洽） | 停下等人，并把「缺哪条判据」写进 `waiting_on` |

**反例（2026-11-27，github-l4st-account-refit-p1）**：大副席连判十轮都点到「README 版权行
`../LICENSE` 是断链」。宿主核了、确认属实、也知道怎么改（去掉 `../`），却停下来问用户
「要我修吗，还是另开一张卡」。这是**把有判据的可逆动作推回给人**——正确做法是直接改、
重跑两道闸、把回执追加进 `gates.txt`，然后在报告里说一句「顺手修了断链，闸已重跑」。

**判据**：停下之前问自己一句——「这一步改坏了能不能撤？」能撤、且我知道怎么判对错 ⇒ 做。
⛔ 不拿「等用户点头更保险」当默认；那会让无人值守退化成逐条请示。

## 六、实现席：外部手 / 宿主 / 没有（1.29.0）

「谁动手改代码」与「谁当评审」是两件事，⛔ 别拿一个角色全包。三种态：

| 态 | 卡上怎么写 | 循环行为 |
|---|---|---|
| 外部手 | `implement_command` | 正常路径：跑命令，按 `step` 退出码判这轮红绿 |
| 宿主 | `implementer: "host"` | **不跑命令**。停在 `implementing`、退出码 3，等 `evidence/implement.done.json` 到场后 `run --resume` 续 build/test/评审 |
| 都没有 | —— | 预检拒 `adapter_missing`（配 `fix:` 提示补哪个字段） |

### 6.0 任何角色都可以是宿主（2026-12-02 用户令）

上面那张表说的是**卡面**。同一件事还有一层**全局默认**：席位本身可以不是一条命令。

⚠️ **「宿主」是相对概念**（用户 2026-12-02 明确纠正，且语义**扩到全席**）：
谁在跑这张航卡，谁就是宿主——**不是某个固定的人、机器或模型**。
所以这一态只声明「不跑外部命令、由当前执行者动手」，⛔ 不写死任何 agent 的名字。
换一个 agent 接手，宿主就换了人；判据不变。

```
aurora crew assign --sailor-host          # 水手（实现席）＝宿主
aurora crew assign --captain-host         # 船长（唯一通过权）＝宿主
aurora crew assign --mate-host            # 大副（无通过权）＝宿主
aurora crew assign --second-mate-host     # 二副（无通过权）＝宿主
```

#### 但四个角色的「亲自做」落地形态不同，⛔ 不能一刀切

| 角色 | 被指定为宿主时落成什么 | 为什么 |
|---|---|---|
| sailor（实现席） | 卡上 `implementer: "host"`，⛔ 不写 `implement_command` | 不跑命令＝等人动手，引擎停在 `implementing` 等交接单 |
| captain／mate／second_mate（评审席） | 跑 `host_seat.py --role <角色>` | 评审席**必须有人投票**，不跑命令会让 `reviews_pass` 恒 False、ready 永不成立 |

这是最容易搞错的一处：把评审席也做成「空命令」看起来对称，实际会把整船卡死在
`reviews_never_pass`。评审席的宿主态不是「不跑」，而是「跑 host_seat，它不替人判，
只看 `evidence/host-verdict.json` 有没有当前宿主的签字；没签就 abstain」。

写进 `~/.config/aurora/crew.json` 的形状：

```json
"sailor": {
  "kind": "host",
  "command": "",
  "model": {"provider": "host", "model": "宿主"},
  "scope": "实现席＝宿主（当前运行这张航卡的 agent 亲自改文件）：⛔ 不跑命令，等 evidence/implement.done.json 后 run --resume"
}
```

评审席的宿主态则带命令（`host_seat.py`）与 `reviewer_id`（缺省 `<角色>-host`）。

引擎在 `crew.apply_to_task` 里把这一态落成卡上的 `implementer: "host"`，⛔ 不写 `implement_command`。
三条边界：

| 情形 | 处置 |
|---|---|
| 卡上没写 `implementer`、也没写 `implement_command` | 继承全局 ⇒ `implementer: host`，等交接单 |
| 卡上写死了自己的 `implement_command` | **尊重卡**：那张卡明确要用的实现器，⛔ 不静默夺走 |
| 卡上已声明 `implementer` | 尊重卡 |

配套三处同时认这一态，否则会自相矛盾：

- `crew.missing_roles`：没有 command **不算**「必填角色未定」（否则 crew 闸把整船拦在发船前）。
- `crew.probe_role`／`crew.probe`：放行并标 `host: true`，⛔ 不报「命令为空」；且**分角色说清在等什么**——实现席等 `implement.done.json`，评审席等 `host-verdict.json`。
- `crew.validate_card_crew`：`kind=host` 又写 `command` 的卡级 `crew` 段**直接拒**——谁动手不能说两话。

**为什么要有这一态**：外部通道反复零落盘。实测四类：缺凭据 502、两次 run 零落盘、
perch auto 进卡会话后 implementing 约 22 分钟 worktree `git status` 全空、豆包 CLI 工作档一轮只回一句规划。
而「谁动手」本来就有全局默认，⛔ 不该只藏在卡面——否则换一次水手要改 20+ 张卡。

**代价照旧记账**：宿主代做的卡，评审照旧走外席，事实标签是「未由卡上实现器产出」；
⛔ 不许写成 `implemented_by: <外部模型>`。交接单三字段（`files_changed`／`gates`／`why_host`）缺一不可，
坏单记 `host_handoff_invalid` 并停 `stuck`。
**为什么要宿主这一态**：`lescio-metrics-p0` 实测，水手席（GUI 通道 脑 ＋ oc 手）两次 run 都零落盘，第二次跑满
1800s 被 `-9`。它每回合约 2 分钟，30 分钟走不到「写文件」那一步 ⇒ **慢脑当脑，宿主当手**。
⛔ 别用「把 timeout 加到 5400」来解决：那是拿钱赌它某回合恰好变快，账单是真的，结论仍不可复现。

### 6.0.2 卡的 `allowed_paths` 写绝对路径，等于把水手请去改正本（2026-12-04 复现）

钉死 cwd 只能管住「命令从哪儿起」，管不住「卡里告诉它改哪儿」。实测：卡上
`allowed_paths` 写成 `/Users/nath/dia-skills/skills/禅院塔Zojuta/SKILL.md`，水手照卡里的
绝对路径 Read／Edit，改动全落正本，worktree 零改动——`repo_dirty` 抓到了，但这一轮照样白跑。

写卡一律用**相对仓根**的路径（`skills/禅院塔Zojuta/SKILL.md`）。存量卡改法：
`task.json` 里把 `allowed_paths` 的 `$AURORA_REPO/` 前缀去掉，`evidence/repo_dirty.json` 里
记着的路径就是该改的那几条。

### 6.0.1 评审席脚本要放仓外固定路径（2026-12-04 实测）

引擎会把评审命令里的**主仓路径一律改写指向本卡 worktree**（「测的与改的是同一棵树」）。
窄卡（比如只含 `skills/禅院塔Zojuta`）的 worktree 里没有 `skills/天明渡Aurora/scripts/`，
于是 `python3 …/oc_review.py` 直接 `can't open file` ⇒ 两票 unknown ⇒ `reviewer_unavailable`
停卡，而日志把它记成「评审通道不可用」，很容易误判成模型坏了。

修法：把评审桥脚本放**仓外固定路径**（`~/.aurora/bin/oc_review.py`），crew 里写绝对路径。
判据：`grep oc_review ~/.config/aurora/crew.json` 的路径前缀不在仓内。

同一轮实测的档位口径：
- MiniMax relay（`--provider cli`）401 = App 那边的 OAuth token 过期（TTL ~1h）。
  relay 只读不刷新（刷新会 rotate refresh_token 把 App 踢下线），要人打开 MiniMax Code 让它自己刷。
- perch 快照（`--provider snapshot`）当下 `snapshot_command_failure`／长时间挂住，不可作评审席。
- opencode（`oc_review.py`）三档都真落档：`loomy156/GLM-5.3-Flash`、`Hy4-Flash`、`DeepSeek-V4.1-Flash`。
- perch 模型清单最高到 `glm-5.3`／`glm-5.3-flash`／`glm-5.2`；`glm-5.4` 只在 `qoder/glm-5.4`，`perch --model glm-5.4` 会报未知模型。

### 6.0 装具（有手的实现席）必须钉死工作区（2026-12-04 事故）

外部实现席（`opencode`／`perch` 这类带工具的 CLI）靠提示词里的路径决定改哪棵树。提示词里
一旦只给 `${AURORA_REPO}/.aurora/tasks/<id>/`，模型很可能顺着这个绝对路径把 `skills/<技能>/`
的文件改在**正本**上——worktree 一动不动，卡自己的测试（跑在 worktree）必然红，而红的原因
读起来像「实现坏了」。

两条一起做，缺一不可：

1. **命令里先 `cd ${AURORA_WORKTREE}`**，再起 CLI；提示词写明「只准在 `${AURORA_WORKTREE}` 这棵树里改文件，⛔ 绝不改 `${AURORA_REPO}` 下的正本」。
2. **引擎侧立账**：`main_repo_dirty_paths()` 在实现／修复阶段前后各取一次「属本卡 `allowed_paths` 且在正本里变脏」的路径，新增的写 `evidence/repo_dirty.json`、落 `repo_dirty_by_seat` 事件。⛔ 不自动回滚，搬进 worktree 还是丢由人判。

### 6.1 规划席用强模型、执行席用快模型（推荐默认，2026-12-01 补）

天明渡 crew 已支持**每席单独指定模型**（`crew models` 现取清单、按角色给推荐）。补一条默认建议：

| 席位 | 默认档 | 为什么 |
| :--- | :--- | :--- |
| 规划席（拆任务、定验收、判该不该做） | **强模型** | 一次判错，后面全错；这里的 token 花得最值 |
| 执行席（改文件、跑命令、补证据） | **快模型** | 动作明确、可回读验证；慢模型只会把等待时间拉长 |
| 评审席 | 强模型，且**跨供应商** | 见 §一「优先跨供应商，避免同源自评」 |

**判据**：这一步的产出是**判断**还是**动作**？判断给强模型，动作给快模型。

**反例**：拿快模型做规划——它会把「验收标准」写得含糊，于是执行席干得再快也白干，
评审席只能判 `split`；拿强模型做纯执行——每回合多等两分钟，30 分钟的活拖成一小时，
而它并没有比快模型改得更好。

⚠️ 这是**默认建议**，不是硬规则：卡上已写死 `seat_pin` 或指定了模型的，按卡上走。

**交接单三字段**（`evidence/implement.done.json`）：`files_changed`（改了哪些文件，⛔ 不许写「若干」；
单仓用文件名字符串数组，多仓用「仓名→文件名字符串数组」对象，空数组／空对象合法）、
`gates`（跑过哪些闸、各自退出码）、`why_host`（为什么这轮不由外部手做）。缺字段或类型不对 ⇒
`host_handoff_invalid`，卡停在 `stuck`，⛔ 不猜、不替他补。校验发生在决定跳过实现器航道之前：
坏单不享受收尾直通，仍走正常容量与航道预检，再保留旧回执并明确停卡。可附 `worktree_fingerprint`：
声明了就必须与当前工作树一致，否则不许跳过实现器航道；旧交接未声明时仍可走，但日志必须记
`fingerprint_verified=false`，后续 build/test 会重新钉本轮指纹。

**代价要记账**：宿主代做的卡，评审照旧走外席（两席都 abstain 时通过权仍在船长），事实标签是
「未由卡上实现器产出」——⛔ 不许把宿主实现的卡写成 `implemented_by: <外部模型>`。

## 七、宿主席（`host_seat.py`，1.30.41）

`captain` 填宿主时，命令只做一件事：把宿主**已经签下的**判词递上去。

```
python3 <skill>/scripts/host_seat.py --role captain --reviewer-id captain-host            # 递票（评审阶段用）
python3 <skill>/scripts/host_seat.py --role captain --reviewer-id captain-host \
    --sign pass --reason "逐条核过 acceptance 七条"                                        # 宿主签字
```

| 情形 | 票 |
|---|---|
| 没签字文件 | `abstain`，正文打印签字命令（⛔ 不替人判） |
| 签了 pass/fail | 原样递上，`reason` 截 80 字 |
| 签字里 `reviewer_id` 与本席不符 | `abstain`（别人的票不算自己的：同源自评的变体） |

签字文件：`.aurora/tasks/<id>/evidence/host-verdict.json`（`AURORA_TASK_ID` 定位，逐级上溯找仓）。

## 八、本地 CLI 席 席（1.30.41）

本地 CLI 席 的可用姿势只有一条，写在这里免得下次重试死路：

```
provider:  custom_provider:provider-255348
base-url:  http://127.0.0.1:8994/mavis/api/v1/llm/v1     # 本机 OAuth 桥，吃 云端模型 Code App 的额度
node:      /opt/homebrew/opt/node@26/bin/node             # node22/24 起不来（better-sqlite3 ABI）
调用:      node26 cli.js exec --cwd <dir> --prompt-mode work --model custom_provider:.../云端模型档位 "<提示>"
```

- ⛔ 直连 `云端 provider/*` 恒 401（本地 CLI 席 自己没登录）；⛔ 用 `本地 CLI 席 login` 之外的方式假装登录。
- 评审走桥：`review_bridge.py --provider 本地 CLI 席 --model 云端模型档位 …`（提示走 argv，不经 shell）。
- 回执**不带模型身份** ⇒ 探活记 `landing_unverifiable`（放行并记账），⛔ 不写 `ok:true`。

### 8.1 本地 CLI 席 席的长提示只能直发 relay（2026-11-27 实测，v1.30.42）

| 通路 | 提示长度 | 结果 |
| :--- | :--- | :--- |
| `本地 CLI 席 exec`（custom provider） | < 30 字 | 15s 内回话（能用） |
| `本地 CLI 席 exec` | 8k / 26k 字符 | 60s 后 502／`The run failed: BYOK provider`，重试三次不回 |
| `POST :8994 /mavis/api/v1/llm/v1/messages` | 36k 字符 | **4.6s** 回话，`model` 字段带 `云端模型档位` |

⇒ 评审提示 12k 级是常态，默认直发 relay；CLI 只做「relay 挂了 + 提示 ≤4000 字符」的兜底。
坏的不是桥与额度，是 本地 CLI 席 那层 BYOK 包装对长 payload 不成立。

## 九、GUI 通道 水手席（`gui_seat.py`，1.30.41）

GUI 通道 只有 GUI（`/Applications/GUI 通道.app`），`GUI 通道一号/GUI 通道二号` 的云端 POST 实测 90 秒无响应。
所以这一席的写盘只能由宿主代笔：宿主用 `general_computer_use` 打开 GUI 通道、下发任务、读回正文，
再把正文落成文件，并在 `implement.done.json` 的 `why_host` 里写明「脑＝GUI 通道 GLM，手＝宿主」。
`gui_seat.py` 被当实现器调用时退 3 并说明原因，⛔ 不静默退 0。

## 通道降级链（`fallback`，2026-11-28 用户令）

**起因**：2026-11-28 实测三条通道坏两条——豆包 `no_doubao_tab`、relay OAuth 过期。
`crew.json` 里每个角色**只有一个 command**，于是「一个通道坏 = 一张卡死」。
当天两张卡（61127LA / 61127MA）都这么死的，而它们的活**其实早干完了**。

`seat_pin` 是**防止换席**（修复沿用实现席），方向正好相反：它是「别换」，
不是「换不了就换下一个」。本条补的是后者。

### 写法

```json
"sailor": {
  "command": "<首选命令>",
  "model": {"provider": "...", "model": "..."},
  "fallback": [
    {"command": "<次选>", "model": {"provider": "...", "model": "..."}},
    {"command": "<三选>"}
  ]
}
```

### 判据

1. **首选探活通过 ⇒ 原样用**，⛔ 不碰 fallback（省时间，也不制造无谓的换席记录）。
2. 首选失败 ⇒ **按序试 fallback，第一个探活通过的胜出**。
3. 全失败 ⇒ 停因记 `no_channel`（⛔ 不是 `step_fail`）——两者指向的修法完全不同：
   `no_channel` 要修通道或补 fallback；`step_fail` 要查实现器为什么退出非零。
4. **换席是事实**：胜出的那条落 `_fallback_used` / `_fallback_from` / `_fallback_reason`，
   日志与回执都看得见。⛔ 静默换席。
5. **fallback 候选没声明 `model` 时必须真跑验**（2026-11-28 实测踩到）：
   `probe_role` 在没声明 model 时只查可执行文件存在、不真跑（省钱设计），
   于是 `python3 -c "exit(3)"` 会被判 ok=True，选中一条必坏的通道。
   判据：没 model ⇒ 追加一次真跑，退出码非 0 即判不可用。

### 与 `seat_pin` 的分工

| 字段 | 管什么 |
| :--- | :--- |
| `seat_pin: true`（默认） | **修复轮沿用实现席**——别因为换了模型把上下文与缓存全丢 |
| `fallback: [...]` | **首选不可用时换下一个**——通道坏了别让整张卡死 |

两者不冲突：`seat_pin` 管「同一轮内换不换」，`fallback` 管「这条通道还能不能用」。

## 七之前：四档独立性，一页对照（2026-12-03）

「船长／大副与实现器同模型能不能跑」这个问题，现在有四档答案，⛔ 别互相顶替：

| 档位 | 同源席怎么算 | 放行阈值 | 能不能声称「独立评审」 |
| :--- | :--- | :--- | :--- |
| `cross_vendor`（默认） | 整卡拦：`review_identity_mismatch` | ≥2/3 有效票 | 能 |
| `multi_session` | 保留，票打 `same_vendor` | **全票一致**（有同源席就升级） | 不能，回执写明「不含跨厂商证据」 |
| `advisory_same_source` | 降为**建议票**：pass 不占 quorum，**fail 仍能拦** | **仍 2/3**，只按跨源席算 | 不能，回执打 `advisory_mixed` 并写明席数 |
| `single_model_serial` | 全席同模型，票只作建议 | 不设阈值，放行靠人签字 | 不能 |

一句话记住第四档：**能拦不能放**。它存在的理由是「只有一两个模型的人不该被逼着凑三席」，
⛔ 不是把评审变松：一张 split 或一个同源 fail 照样停船。
全席同源时它不救场——那种情形请换一席外部模型，或走 `single_model_serial` 让人签字。
