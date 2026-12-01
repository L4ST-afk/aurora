#!/usr/bin/env python3
"""GUI 席：宿主替你敲字，你出活。

为什么是这么一条「什么都不干」的命令（1.30.41）：这一类席只有桌面应用，
没有可编程入口——云端 POST 实测 90 秒无响应。要让它们真出活，只有一条路：
宿主用 general_computer_use 打开窗口，把卡的要点敲进去，读回它的产出，
再由宿主落盘（回执里 why_host 写明「脑＝桌面档位，手＝宿主」）。

所以这一席必须显式声明三件事，⛔ 不许含糊：
  ① 它是 GUI 席（`AUR_GUI=1`）⇒ 探活记「待核」，档位由宿主读界面核，不冒充通过；
  ② 被引擎当实现器调用时**立刻失败并说明原因**——⛔ 不能静默退 0 让回执写
     「改动 0 个文件」然后一路绿灯；
  ③ 真跑时卡要声明 `implementer: host`，不走这条命令。
"""
from __future__ import annotations

import json
import os
import sys

MESSAGE = (
    "水手席＝GUI 席（{tier}）。本命令不写盘：这一席只有桌面入口，\n"
    "真活由宿主用 general_computer_use 驱动它出方案，再由宿主落盘，\n"
    "回执 why_host 里写明「脑＝桌面档位 {tier}，手＝宿主」。\n"
    "→ 要发船就把卡声明成 \"implementer\": \"host\"，别把这条当实现器。"
)


def main() -> int:
    tier = os.environ.get("AUR_TIER", "")
    if "--probe" in sys.argv or os.environ.get("AUR_PROBE") == "1":
        # 探活只报「这一席是 GUI 席」：档位靠宿主读界面，⛔ 不从 --tier 冒充落档。
        print("__AUR_LANDING__" + json.dumps(
            {"provider": "gui", "model": "", "seat": "sailor", "requested": tier,
             "why": "GUI 席：档位由宿主读窗口里的模型标签核，子进程核不到"},
            ensure_ascii=False))
        return 0
    print(MESSAGE.format(tier=tier))
    return 3


if __name__ == "__main__":
    sys.exit(main())
