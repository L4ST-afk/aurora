#!/usr/bin/env python3
"""琐碎失败识别器（trivial_failure）——闸红了，但红的是「登记手续」不是「活干错了」。

为什么要有它（2026-11-27 用户令）：
「跑完但因为琐碎事项而显示搁浅，这些都应该是 agent 在后端尽力达成 DX 体验的细节。」

现场（github-mirror-skills-refit-p1 / 航次 61127LC）：五个项目的新模块、测试、CHANGELOG
全都落了，四个项目测试全绿；只有 vudgio 的 4 条**自洽闸**红：
  - test_every_test_runs_in_ci       新测试件没进 CI 配置
  - test_readme_lists_all            新测试件没进 README 清单
  - test_subprocess_text_calls_declare_utf8   6 处 text=True 缺 encoding='utf-8'
  - test_every_taught_script_is_authorized    正文教跑但 SKILL.md 没授权

这四条**不是功能缺陷**，是「新件没走完登记手续」。机器完全能自己判、自己修，
却因为 STUCK_META 把 tests_fail 一律映射成 rework（人接手），整张卡停在 stuck。
用户看到「搁浅」，以为活没干完——实际活早干完了。

判据：**闸红 ≠ 活错。** 先分诊，再决定停不停。

分类（按「机器能不能自己修」排）：
  registration  登记类：新件没进 CI/README/授权清单。可自动修。
  encoding      编码类：subprocess 缺 encoding='utf-8'。可自动修（加参数）。
  real          真失败：断言不符、功能错、超时。⛔ 不自动修，交人。

用法：
    python3 trivial_failure.py --output <闸输出文件> [--json]
    python3 trivial_failure.py --text "<闸输出>" [--json]

退出码：
    0  识别完成（结果在 stdout）
    2  参数错 / 读不到输入
"""
import argparse
import json
import re
import sys

# 每类：匹配闸输出的特征 + 机器能给的修法提示
PATTERNS = [
    {
        "kind": "registration",
        "why": "新件没进登记清单（CI／README／授权），不是功能缺陷",
        "signals": [
            (r"CI 没跑的测试件[：:]\s*(.+)", "补 CI 配置里的模块清单"),
            (r"漏列[：:]\s*(.+)", "补 README（中英两版都要）的测试清单"),
            (r"正文教跑但未授权[：:]\s*(.+)", "补 SKILL.md frontmatter 的 allowed-tools 授权"),
        ],
        "auto_fixable": True,
    },
    {
        "kind": "encoding",
        "why": "subprocess 用了 text=True 但没声明 encoding，Windows 会按本地编码解码",
        "signals": [
            (r"子进程按本地编码解码[^：:]*[：:]\s*(.+)", "给每处 text=True 补 encoding='utf-8'"),
        ],
        "auto_fixable": True,
    },
]


def classify(text):
    """把闸输出分诊成 {kind, items, why, fix, auto_fixable}。

    ⛔ 认不出就落 real——宁可让人看一眼，也不要把真失败当琐碎事自动放过。

    2026-11-27 修：第一版正则 `(.+)` 会跨行吞到 traceback 里的代码片段
    （实测抓到 `%s" % , .join(missing))` 这种噪声）。改成只取**同一行**冒号后的内容，
    并丢掉含引号/百分号/join( 的片段——那些是断言语句，不是件名。
    """
    hits = []
    for pat in PATTERNS:
        items = []
        for rx, fix in pat["signals"]:
            for m in re.finditer(rx, text):
                raw = m.group(1).strip()
                for piece in re.split(r"[,，、]\s*", raw):
                    piece = piece.strip().strip("'\"")
                    # 丢掉代码噪声：件名是 filename 或 filename:line，不含这些记号
                    if not piece or any(t in piece for t in ('%s', '% ', 'join(', '"', "'", '))')):
                        continue
                    if piece not in items:
                        items.append(piece)
        if items:
            hits.append({
                "kind": pat["kind"],
                "why": pat["why"],
                "fix": pat["signals"][0][1],
                "auto_fixable": pat["auto_fixable"],
                "items": items,
            })

    if hits:
        return {
            "trivial": all(h["auto_fixable"] for h in hits),
            "kinds": hits,
            "verdict": "trivial" if all(h["auto_fixable"] for h in hits) else "mixed",
        }
    return {"trivial": False, "kinds": [], "verdict": "real"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", help="闸输出文件路径")
    ap.add_argument("--text", help="直接给闸输出文本")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.text is not None:
        text = args.text
    elif args.output:
        try:
            text = open(args.output, encoding="utf-8", errors="replace").read()
        except OSError as exc:
            print(f"读不到闸输出：{exc}", file=sys.stderr)
            return 2
    else:
        print("要么给 --output，要么给 --text", file=sys.stderr)
        return 2

    result = classify(text)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result["verdict"] == "real":
            print("真失败：闸红且不是登记/编码类，交人看")
        else:
            print(f"琐碎失败（{result['verdict']}）：活没干错，是登记手续没走完")
            for h in result["kinds"]:
                print(f"  · {h['kind']}：{h['why']}")
                print(f"    修法：{h['fix']}")
                print(f"    涉及：{', '.join(h['items'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
