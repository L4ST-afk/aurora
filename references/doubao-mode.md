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
| `landing_unverifiable` | 跑通了，但 harness 回执不带模型身份（opencode／CLI 豆包） | 放行并记账 |
| `needs_gui_probe` | 档位只能由宿主读界面 | 放行并标「待核」，宿主补一轮读标签 |
| 其它 `ok: false` | 真不可用（找不到 exe、上游 401、超时） | 拦，不许出航 |

`needs_reassign` 已按这张表分档：前两态进警告，末态进拦截。

## 四、失败模式与处置

- **串台**（读回到别的会话）：症状是正文与锚点任务不符。处置：读回前核标题；对不上就重开该席会话，别把错读当票。
- **焦点被抢**：并行席轮着点会让用户眼前的窗口乱跳。处置：串行派活，一席做完再做下一席；正式出航前跟用户约时间。
- **档位被人手改**：界面是共用的，用户随时可能点回去。处置：派活前必读标签（第 3 步），读不到就报「档位待核」而不是照发。
- **App 重启／掉登录**：会话列表会变。处置：开航前跑一次 `doctor`，看 `app_running` 与 `page_state`。
- **CDP 未开**（`cdp_port 未监听`）：走 AppleScript 兜底，能用但更慢更脆。要主路得自己跑 `cli-anything-doubao start --cdp --yes`（**会重启 App**，天明渡不得擅自执行）。
- **同档自评**：船长与水手若都在豆包且只有一档，等于实现器给自己投票。GUI 通道正是为了拆掉这个 —— 两席各选一档才成立。

## 五、降级链

`doubao_gui` 失败 ⇒ 去掉 `AUR_GUI=1` 前缀退回 `doubao`（兜底，记 `landing_unverifiable`）
⇒ 仍不通就换别家 harness（qoder 桥 `:8993` 的 `qwen4-max`／`deepseek-flash` 是现成的可核替补）
⇒ 全断则按 `crew.md` 的三态表拦下，不出航。

⛔ 降级不是换掉证据链：降到 CLI 那一刻起，这一席的档位就只能记「不可自证」。
