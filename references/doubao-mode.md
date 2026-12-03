# 豆包模式（doubao-mode）

宿主是豆包（Doubao 桌面 App）时，天明渡可以整船跑在豆包上：船长、水手、部分评审席都走本机豆包。
这份文件说清两条通道的分工、档位从哪来、落档怎么核、以及出事怎么退。

> 一句话：**CLI 管通不通，GUI 管哪一档。** CLI 一条命令一档（全局那档）；GUI 一席一会话，各选各档。

## 一、两条通道

| | `doubao`（CLI 通道） | `doubao_gui`（GUI 通道） |
|---|---|---|
| 入口 | `cli-anything-doubao ask --mode work --marker __AUR_EOF__ "…"` | `AUR_GUI=1 AUR_SEAT=AUR-CAP AUR_TIER=kimi-pro` + 同一条 CLI 命令 |
| 档位 | App 全局当前那档，命令侧**无** `--model` | 每会话在界面里自选，可并存 Kimi Pro 与「自动」 |
| 派活 | 子进程直接发 | 宿主用 `general_computer_use` 点界面发 |
| 落档 | 回执只有正文与用时 ⇒ `landing_unverifiable` | 会话头部模型标签 ⇒ 写进 `__AUR_LANDING__`，**可核** |
| 速度 | 30–40 秒一次 | 每席 4–6 次交互 + 等渲染 |
| 干扰 | 几乎不占界面 | 会切走用户当前会话（前台可见） |
| 适用 | 单席、同档多席、断网兜底 | 一船多档、需要核档位的正式出航 |

实测依据（2026-11-26）：

- **档位选择器就在每会话的输入区里**。只读 AX 观察（`gcu.get_app('豆包')`，只看不点）拿到：
  输入区容器内有一枚 `按钮 自动`（元素 1089，`弹出式按钮 全部允许`／`技能`／`插件` 同排），
  它属于当前会话的 composer，不是全局设置 ⇒ 一席一会话、各读各的标签成立。
- 开新会话的入口也见到了：`按钮 新工作任务 ⌘N`（33）、`按钮 新对话 ⇧⌘K`（39），侧栏会话条目是
  `link Description: <标题> … Value: chrome://doubao-chat/chat/<conversation_id>`。
  ⇒ 会话锚可以按 `<conversation_id>` 认，比认标题稳（标题会被用户改、会重名）。
- `cli-anything-doubao doctor`：`app_installed 2.37.16` / `app_running` / `cdp_port 未监听` / `backend applescript` / `page_state inConv:true,hasEditor:true`，硬失败 0、告警 1。
- `~/.cli-anything-doubao/session.json`：当日三次 `ask --mode work` 全通（AppleScript 后端，32.5s／39.3s／39.9s，回 42／272／141 字）⇒ CLI 化可用。
- `ask --help`：只有 `--mode work|chat`、`--marker`、`--out`、`--raw`、`--keep`，**没有档位或模型参数**；`session.json` 不记模型。
  ⇒ CLI 只能证明「这一席连得上」，证明不了「这一席是哪一档」。这就是要 GUI 通道的原因。

## 二、GUI 席怎么派活

角色命令里带 `AUR_GUI=1` 就按 GUI 席处理（`crew.py` 的 `_harness_of` 认这枚前缀）。
命令本体仍是 `cli-anything-doubao ask`：浅探活查可执行文件、界面卡死时降级 CLI，都还走得通。

一席一轮的步骤：

0. **先把 App 停在「工作」首页**（2026-11-27 实测，硬约束）。`cli-anything-doubao ask` 起手会去点侧栏
   「新工作任务／新对话」回首页；**App 不在这页、侧栏没有这个入口时，它不会自己导航，直接退**：
   ```
   ⛔ 找不到「新工作任务」按钮（导航项与叶子文本都没命中）   EXIT=2
   ```
   实测重复三次都一样，与档位、与提示词无关。所以 GUI 席**只能靠接管**：人或宿主用 `general_computer_use`
   点一次「新工作任务」，或把窗口切回工作首页，然后才开始派活。
   🔁 用户正在操作该 App 时，`general_computer_use` 会被 `USER_CONTROL_ACTIVE` 挡下——这时不要抢窗口，
   直接告诉用户「把 App 停在『工作』首页」即可。整船在航期间这一页也不要被人切走。
1. **认锚**：`AUR_SEAT` 是会话锚（如 `AUR-CAP`／`AUR-SL`）。优先按侧栏链接里的
   `conversation_id` 认（`chrome://doubao-chat/chat/<id>`），标题只作人眼校验；标题会被改、会重名。
2. **开/切会话**：宿主用 `general_computer_use` 取 App 的 AX；侧栏已有锚就切过去，没有就新建并改名。
3. **选档**：点会话头部的模型选择器，选 `AUR_TIER` 指的那一档；**选完先读标签**，标签对不上就停手报错，不许硬发。
4. **发**：粘贴角色命令里的任务文本（含 `__AUR_EOF__` 分隔标记），回车。
5. **收**：轮询等回答落定，按 `__AUR_EOF__` 切正文；**读回前再核一次标题**。
6. **落档**：把第 3 步读到的模型标签写进读回文件末行
   `__AUR_LANDING__{"provider":"doubao","model":"Kimi Pro"}`。
7. **复核**：`crew.py._landing_from_output("doubao_gui", 读回文本)` 会按这一行核 ——
   标签与声明逐字比对，前缀可放宽、名字不许放宽；写进账本，别只在嘴上说核过了。

⛔ 不许用坐标点控件（分辨率与缩放一漂就点空）；一律走 AX 索引。
⛔ 不许把 `crew.json` 里写的 `tier` 当落档证据 —— 那正是「写了就当中了」。

## 三、探活三态

`probe_model` 对 GUI 席返回 `needs_gui_probe: True`，不是 ok、也不是死：

| 态 | 含义 | 处置 |
|---|---|---|
| `ok: true` | 回执里读到了模型名且与声明一致 | 放行 |
| `landing_unverifiable` | 跑通了，但 harness 回执不带模型身份（通用 CLI 宿主／CLI 豆包） | 放行并记账 |
| `needs_gui_probe` | 档位只能由宿主读界面 | 放行并标「待核」，宿主补一轮读标签 |
| 其它 `ok: false` | 真不可用（找不到 exe、上游 401、超时） | 拦，不许出航 |

`needs_reassign` 已按这张表分档：前两态进警告，末态进拦截。

## 四、失败模式与处置

- **串台**（读回到别的会话）：症状是正文与锚点任务不符。处置：读回前核标题；对不上就重开该席会话，别把错读当票。
- **焦点被抢**：并行席轮着点会让用户眼前的窗口乱跳。处置：串行派活，一席做完再做下一席；正式出航前跟用户约时间。
- **档位被人手改**：界面是共用的，用户随时可能点回去。处置：派活前必读标签（第 3 步），读不到就报「档位待核」而不是照发。
- **CLI 找不到「新工作任务」入口**（`EXIT=2`）：App 不在「工作」首页，或侧栏被收起。处置：接管点一次「新工作任务」再派活；⛔ 不是重试能好的，也不是档位问题。
- **App 重启／掉登录**：会话列表会变。处置：开航前跑一次 `doctor`，看 `app_running` 与 `page_state`。
- **CDP 未开**（`cdp_port 未监听`）：走 AppleScript 兜底，能用但更慢更脆。要主路得自己跑 `cli-anything-doubao start --cdp --yes`（**会重启 App**，天明渡不得擅自执行）。
- **同档自评**：船长与水手若都在豆包且只有一档，等于实现器给自己投票。GUI 通道正是为了拆掉这个 —— 两席各选一档才成立。

## 五、降级链

`doubao_gui` 失败 ⇒ 去掉 `AUR_GUI=1` 前缀退回 `doubao`（兜底，记 `landing_unverifiable`）
⇒ 仍不通就换别家 harness（本地 IDE 桥 桥 `:8993` 的 `qwen4-max`／`deepseek-flash` 是现成的可核替补）
⇒ 全断则按 `crew.md` 的三态表拦下，不出航。

⛔ 降级不是换掉证据链：降到 CLI 那一刻起，这一席的档位就只能记「不可自证」。

## 六、能力边界：豆包 CLI 席没有「本地电脑」（2026-11-27 复验）

正本记在本地通道档（⛔ 不进公开树），这里只留判据：

- **`ask` 走的是 App 里的浏览器/网页形态**（AppleScript 后端对着 `Doubao Browser` 的 doubao.com 标签页；
  CDP 主路连的是同一个渲染进程）。这一面**拿不到「本地电脑」**：读不到 worktree、写不了文件、跑不了 git。
- ⇒ **豆包 CLI 席不能当实现器（水手）**，也不能当要读 diff 的评审席。它只能做纯文本判定：
  材料由本地脚本读好、拼进 prompt，回话只当意见。要改文件必须是**桌面 App 的会话窗口**由宿主点。
- ⟹ 卡上 `implementer: crew` 而 `implement_command` 含 `cli-anything-doubao` ⇒ 预检报
  `doubao_no_local_computer`：这一轮改文件不会发生，别等超时才发现。
- 例外只有一条：`implementer: host`（宿主代实现）——宿主用 `general_computer_use` 在**桌面 App 会话**里派活，
  再把 `__AUR_HANDOFF__` 交接单交给引擎。这是「接管」的唯一合法形态，⛔ 不是把 CLI 当手。

### 六·补：云电脑→本地电脑的唯一门道（2026-11-28 作者口径 + 实测）

§六 说的「拿不到本地电脑」不是死路，但要按人家给的顺序走：

1. **网页形态点不进「本地电脑」**——那一栏点不动，点不出任何东西。
2. 先在**这个会话里开好「云电脑」**。
3. 再在对话中**明确写一句**「切到本地电脑，然后<要做的事>」，触发豆包自带的「云电脑 → 本地电脑」自动切换。
4. 命令里把这句写进去之后，CLI 不再报错，agent 自己回「已落到本地电脑」。

**但换到本地电脑 ≠ 能当实现器**（同日三张卡实测）：工作档 agent 一轮只回一句规划就收尾
（原话样本：「已落到本地电脑。现在读取任务定义并进入 worktree。」），**不落盘、不 bash、不提交**，
worktree 四分钟后仍然一条 diff 都没有。⇒ 判据不变：`implementer: crew` + 豆包 CLI = 这一轮不会有改动。

### 六·补二：`$` 是硬雷（2026-11-28 定位，三次复现）

`implement_command` 经 `/bin/sh -c` 展开。**多字节字符紧贴 `$VAR` 时 sh 会把它切坏**，
CLI 拿到孤立代理码位，落盘时抛：

```
⛔ 'utf-8' codec can't encode characters in position 996-997: surrogates not allowed
```

位置恒在 996 附近（＝ `fill_js` 前缀 980 字之后的第一个坏码位），**实现器秒挂、exit=2**，
看起来像「模型没回话」，其实是命令文本在进 CLI 前就烂了。处置：

- 变量**一律写花括号** `${AURORA_TASK_ID}`／`${AURORA_REPO}`（2026-12-03 定位：`$VAR` 后面紧跟中文必炸，sh 咬字节）。字面值也行，但花括号更通用；存量卡跑 `aurora.py normalize` 一次批改。
- 预检两条：`shell_var_multibyte`（`$VAR` 紧贴中文 ⇒ **拒**，fix 带 `${VAR}` 写法）＋`implement_command_shell_var`（有 `$` 未贴中文 ⇒ 温和提醒）。
- 真要传参就把值落进文件，让实现器自己读，别过 shell。

