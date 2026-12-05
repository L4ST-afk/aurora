#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""i18n —— 用户可见文案的唯一出口（2026-12-04 加，en 先落列，ja 预留）。

为什么要有这一层：中文原本散在 400+ 个 `print(` 里，没有出口。任何人想给这套引擎
换一门语言，都只能全库替换，于是顺手把注释、docstring、自检断言一起翻，正本分叉、
自检红一片。**文案必须能换，判据不能动。**

三层判据（⛔ 混了就出事）：
1. **可译**：给人读的话。状态标签、提示、fix 的**人话部分**。走 `tr()`。
2. **禁译（协议）**：机器读的 token。`refusals[].code`、`state`、`reason`、`resume_kind`、
   `waiting_on` 的键、`reviewer_id`、`__AUR_LANDING__`、`fix：` 这个**前缀**、退出码。
   列在 `PROTOCOL_TOKENS`，`audit()` 会盯着表里别混进来。
3. **不该进表**：代码注释、docstring、selftest 用例名、日志正文。它们跟着代码走。

加一门语言 = 往 CATALOG 每行补一列，⛔ 不改代码；缺列自动回落 `zh`。
选语言：只认 `AURORA_LANG=zh|en|ja`（⛔ 不跟 `LANG` 走，否则默认行为会变）。
"""

from __future__ import annotations

import os
import re
import sys

SUPPORTED = ("zh", "en", "ja")
DEFAULT = "zh"
LANG_ENV = "AURORA_LANG"

# 机器读的 token：出现在文案里也一律照抄，⛔ 不翻、不改大小写、不加空格。
PROTOCOL_TOKENS = (
    "fix：", "refusals", "resume_kind", "waiting_on", "reviewer_id",
    "__AUR_LANDING__", "ready_to_commit", "attempts_exhausted", "lane_unavailable",
    "crew_unassigned", "host_handoff_invalid", "channel_fault", "reviewer_unavailable",
)

CATALOG = {
    # ── 开行情况板（status_emoji.py）────────────────────────────────
    "board.title": {"zh": "⚓ 天明渡 · 开行情况 · {stamp}",
                    "en": "⚓ AURORA · crossing report · {stamp}",
                        "ja": "⚓ 天明渡　運航概況　{stamp}"},
    "board.fleet": {"zh": "🗺 船队 {n} 张", "en": "🗺 Fleet: {n} cards",
                        "ja": "🗺 船団　カード {n} 枚"},
    "board.empty": {"zh": "⚓ 天明渡 · 还没有任务卡（先 `init --file <卡集>`）",
                    "en": "⚓ AURORA · No cards on file (run `init --file <set>`)",
                        "ja": "⚓ 天明渡　カードはまだなか（先に `init --file <カードセット>` ば回して）"},
    "board.sailing": {"zh": "🚢 在跑", "en": "🚢 Under way",
                        "ja": "🚢 航行中"},
    "board.idle": {"zh": "   ⛵ 现在没有船在航（引擎进程 0）",
                   "en": "   ⛵ No vessel under way (0 engines)",
                        "ja": "⛵ 航行中の船はなか（機関 0）"},
    "board.more_running": {"zh": "   … 另有 {n} 张同批在跑",
                           "en": "   … {n} more in this batch",
                        "ja": "… 他 {n} 枚　同一括に航行中"},
    "board.awaiting": {"zh": "✍️ 可提交签字 {n} 张（仅 ready_to_commit）",
                       "en": "✍️ Ready for commit signature: {n} (ready_to_commit only)",
                        "ja": "✍️ コミット署名可能 {n} 枚（ready_to_commit のみ）"},
    "board.host_review": {"zh": "🧾 待宿主复核 {n} 张（未签 ≠ 可过；仍须核硬门与其他评审票）",
                          "en": "🧾 Host review pending: {n} (unsigned does not mean approved; gates and other votes still apply)",
                        "ja": "🧾 船主レビュー待ち {n} 枚（未署名は合格と違う。機械判定と他席の票も要確認）"},
    "board.external_wait": {"zh": "🕐 等前置／外部 {n} 张（⛔ 不计入待签字）",
                            "en": "🕐 Waiting on prerequisites or external input: {n} (not signature-ready)",
                        "ja": "🕐 前提・外部待ち {n} 枚（署名待ちに含めない）"},
    "board.stuck": {"zh": "🔴 抛锚 {n} 张 · 按停因",
                    "en": "🔴 Aground: {n} · by cause",
                        "ja": "🔴 座礁 {n} 枚　停止理由別"},
    "board.crew": {"zh": "🩺 船员", "en": "🩺 Crew",
                        "ja": "🩺 船員"},
    "board.probe_ok": {"zh": "   ✅ 探活 绿", "en": "   ✅ Probe: passing",
                        "ja": "   ✅ 疎通確認　正常"},
    "board.probe_fail": {"zh": "   ⚠️ 探活 未过", "en": "   ⚠️ Probe: failing",
                        "ja": "   ⚠️ 疎通確認　不成立"},
    "board.probe_age": {"zh": " · {age}前", "en": " · {age} ago",
                        "ja": " · {age}前"},
    "board.and_more": {"zh": "等 {n} 张", "en": "+{n} more",
                        "ja": "他 {n} 枚"},

    # 状态标签
    "state.committed": {"zh": "已提交", "en": "Committed",
                        "ja": "コミット済"},
    "state.pending": {"zh": "待发", "en": "Pending",
                        "ja": "出航待ち"},
    "state.running": {"zh": "在跑", "en": "Running",
                        "ja": "航行中"},
    "state.external": {"zh": "等外部", "en": "External",
                        "ja": "外部待ち"},
    "state.stuck": {"zh": "抛锚", "en": "Aground",
                        "ja": "座礁"},
    "state.cancelled": {"zh": "取消", "en": "Cancelled",
                        "ja": "取消済"},
    "state.sign": {"zh": "待签字", "en": "To Sign",
                        "ja": "署名待ち"},

    # 停因（人话标题；code 本身禁译）
    "reason.attempts_exhausted": {"zh": "烧完轮次", "en": "attempts exhausted",
                        "ja": "試行回数上限到達"},
    "reason.waiting_host_signature": {"zh": "待宿主复核", "en": "host review pending",
                        "ja": "船主レビュー待ち"},
    "reason.lane_unavailable": {"zh": "航道没排上", "en": "no lane available",
                        "ja": "航路空きなし"},
    "reason.channel_fault_persistent": {"zh": "通道反复坏", "en": "recurring channel fault",
                        "ja": "チャネル障害の反復"},
    "reason.host_handoff_invalid": {"zh": "交接单不合格", "en": "handoff sheet invalid",
                        "ja": "引継書不備"},
    "reason.review_identity_mismatch": {"zh": "评审身份不符", "en": "reviewer identity mismatch",
                        "ja": "レビュアーID不一致"},
    "reason.preflight_refused": {"zh": "预检就拒", "en": "refused at preflight",
                        "ja": "事前検査で拒否"},
    "reason.tests_fail": {"zh": "测试红", "en": "tests failed",
                        "ja": "テスト失敗"},
    "reason.reviews_vote": {"zh": "评审没过", "en": "review vote failed",
                        "ja": "レビュー否決"},
    "reason.acceptance_vote": {"zh": "验收没过", "en": "acceptance vote failed",
                        "ja": "受入審査否決"},
    "reason.goal": {"zh": "目标没达", "en": "goal not met",
                        "ja": "目標未達"},

    # 船员席位
    "role.captain": {"zh": "船长", "en": "Captain",
                        "ja": "船長"},
    "role.sailor": {"zh": "水手", "en": "Sailor",
                        "ja": "船員"},
    "role.mate": {"zh": "大副", "en": "First Mate",
                        "ja": "一等航海士"},
    "role.second_mate": {"zh": "二副", "en": "Second Mate",
                        "ja": "二等航海士"},
    "crew.host": {"zh": "宿主", "en": "Host",
                        "ja": "船主"},

    # ── 通用人话（CLI 落点）──────────────────────────────────────────
    "cli.no_aurora": {"zh": "⚓ 这个目录没有 .aurora：{path}",
                      "en": "⚓ No .aurora in this directory: {path}",
                        "ja": "⚓ このディレクトリに .aurora はなか：{path}"},
    "cli.no_aurora_hint": {
        "zh": "   ⛔ 这不是「船队空」，是走错门。把 `--repo` 指到仓根（含 .aurora 的那一层）：\n"
              "      python3 {script} --repo /绝对路径/仓根\n"
              "   从仓根跑也可以：python3 skills/天明渡Aurora/scripts/status_emoji.py",
        "en": "   ⛔ Not an empty fleet — wrong directory. Point --repo at the repo root (the dir with .aurora):\n"
              "      python3 {script} --repo /abs/path/to/repo\n"
              "   From the repo root: python3 skills/天明渡Aurora/scripts/status_emoji.py",
                        "ja": "   ⛔ 「船団が空」と違う、ディレクトリば間違えとる。--repo でリポジトリルート（.aurora のある階層）ば指定して：\n      python3 {script} --repo /絶対パス/リポジトリルート\n   リポジトリルートから回すのも可：python3 skills/天明渡Aurora/scripts/status_emoji.py"},
    "cli.resume_hint": {"zh": "要续跑：`run --task {task_id} --resume`",
                        "en": "To resume: `run --task {task_id} --resume`",
                        "ja": "再開するには：`run --task {task_id} --resume`"},
    "cli.commit_hint": {"zh": "跑完了在等你签字：`commit --task {task_id} --yes`",
                        "en": "Done, awaiting signature: `commit --task {task_id} --yes`",
                        "ja": "署名するには：`commit --task {task_id} --yes`"},
    "cli.refused_n": {"zh": "预检拒了 {n} 条（下面逐条给 fix）",
                      "en": "Preflight refused on {n} counts; remedy for each below",
                        "ja": "事前検査で {n} 件拒否（以下に個別の fix を表示）"},
    # 协议前缀：`fix：` 是机器可解析的字段名，⛔ 不翻译（全角冒号也不许换半角）。
    "cli.fix_prefix": {"zh": "fix：", "en": "fix：",
                        "ja": "fix："},
    "cli.lane": {"zh": "航道", "en": "lane",
                        "ja": "航路"},
}


def lang() -> str:
    """当前语言：**只认 `AURORA_LANG`**。

    ⛔ 不跟 `LANG`／`LC_ALL` 走：本机终端常年是 `en_US.UTF-8`，一旦跟着走，
    中文用户会毫无预兆地看到英文输出——那是「默认行为变了」，不是「多了一门语言」。
    要英文/日文就显式 `AURORA_LANG=en`。
    """
    raw = (os.environ.get(LANG_ENV) or "").strip()
    if not raw:
        return DEFAULT
    code = raw.replace("-", "_").split(".")[0].split("_")[0].lower()
    if code in SUPPORTED:
        return code
    print(f"[i18n] 不认识的语言 {raw!r} ⇒ 回落 {DEFAULT}", file=sys.stderr)
    return DEFAULT


def tr(key: str, **kwargs) -> str:
    """取一条文案。缺键抛 KeyError（写错键名要立刻暴露，⛔ 不静默回显键名）。"""
    row = CATALOG[key]
    text = row.get(lang()) or row[DEFAULT]
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError):
        raise


# 专名禁译形态：地名／船名一旦被「英文罗马化」混进 ja 列，就是把手写语感当成了译文。
# ⛔ 这不是在查「译得好不好」——语义质量机检查不了，这里只堵一个具体事故：
# 日文列里冒出 `Wenzhou`／`Ou River` 这种拼音或英文地名。
PROPER_LATIN_FORBIDDEN = (
    "Wenzhou", "Oujiang", "Ou River", "Shanghai", "Shiliupu", "Zhoushan",
    "Donghai", "Zhejiang",
)


# ── 语体配分（「漢文 ↔ 西洋现代感」的可判部分）──────────────────────
# 立场不是「折中混合」，是**按语义层分工**：
#   世界层（船／海／人／时）走漢語・和語：船団・航行中・座礁・署名待ち。
#   装置层（机械／通信／记录）走現代技術語：エンジンプロセス・チャネル・カード・コミット。
# 片假名只许出现在装置层，且必须先在下面登记。新词进来不登记 ⇒ audit 报，
# 挡的是「把 カード 写成 カルテ」「把 座礁 写成 ストップ」这类无声的风格漂移。
KATAKANA_OK = (
    "カード", "タスクカード", "エンジンプロセス", "バッチ", "ホスト",
    "コミット", "チャネル", "レビュアー", "レビュー",
    "テスト", "ディレクトリ", "リポジトリルート", "カードセット", "パス",
)
# ⛔ 敬体不进表：全表一律常体・体言止め。混进「です・ます・ください」= 客服腔，
# 与「船団 139 枚」这种板面标签不同调。

# ── 日文的土地：博多・北九州，不是東京 ──────────────────────────────
# 这条航线（博多津・門司 ⇄ 明州・温州）讲话的是九州北部的人，不是江戸っ子。
# 方言只许进**人话层**（提示、空状态、错误提示）；⛔ 标签层（state／reason／role）一律标准語，
# 否则「座礁ばい 23 枚」会变成段子，板子就不像告示了。
HAKATA = ("ばい", "やけん", "ばってん", "なか", "とる", "ば", "っちゃ")
TOKYO_BANNED = ("じゃん", "だよね", "めっちゃ", "とりま", "っぽい", "おつかれ", "すごい")
DIALECT_LABEL_PREFIX = ("state.", "reason.", "role.", "crew.")

# ── 日文里这块牌子写汉字 ────────────────────────────────────────────
# 日本語の読者に「Aurora」と書くのは、船に英語の船名を塗るのと同じ——通るが、他所の船に見える。
# 日文列的品牌一律「天明渡」（てんめいと、音読み）。⛔ 片假名「テンメイトー」も⛔ 英字 Aurora も不可。
# 例外は**機械が読む文字列**だけ：`aurora.py`／`.aurora`／`skills/天明渡Aurora/…` は原文のまま。
BRAND_JA = "天明渡"

# ── 英文里这块牌子只在**铭牌位**全大写 ────────────────────────────────
# 船名漆在船艏、写在告示头行，是 all caps——那是铭牌位；正文与提示仍写 Aurora。
# 所以 board.* 一律 AURORA，其余一律 Aurora。⛔ 反过来（正文全大写）= 喊叫。
BRAND_EN_PLATE = ("board.",)
POLITE = ("です", "ます", "ください", "でしょう", "ましょう", "ござい")

# ── 英文的年代窗：1940–1999 的商業・海事英語 ──────────────────────────
# 英文没有「漢文／外来語」两层：commit／batch／channel／process 本来就是二十世纪词，
# 所以它不靠分层，靠**两头掐**——下界防二战前的法律腔，上界防 2000 年后的产品腔。
EN_BANNED = (  # 2000 年后的产品／客服腔（一出现就是年代穿帮）
    "let's", "oops", "all set", "seamless", "actionable", "leverage",
    "onboarding", "reach out", "at a glance", "point(s)", "feel free",
    "no worries", "fyi", "awesome", "just click", "you're good",
)
EN_ARCHAIC = (  # 二战前的法律腔（比 1940 更老，同样是穿帮）
    "hereby", "thereof", "wherein", "whilst", "whence", "aforementioned",
    "heretofore", "pursuant", "said vessel",
)
# 收缩形：四十年代商函不缩写（it's / don't / you're），一律写全。
EN_CONTRACTION = re.compile(
    r"\b(?:it|that|here|let|what|who|there|he|she|we|you|they)'(?:s|re|ll|ve|d|m)\b"
    r"|\b\w+n't\b", re.IGNORECASE)


def audit() -> dict:
    """体检用：缺哪些语言的哪些键、表里是否混进协议 token。"""
    missing = {}
    for code in SUPPORTED:
        gaps = [k for k, row in CATALOG.items() if code not in row]
        if gaps:
            missing[code] = gaps
    # 判据看**值**不看键：键名里出现 code（reason.attempts_exhausted）是正常的，
    # 出事的是「中文里有这个 token，英文版把它翻了/改了大小写/加了空格」。
    drifted = {}
    for key, row in CATALOG.items():
        zh = row.get(DEFAULT, "")
        for code in SUPPORTED:
            text = row.get(code)
            if text is None:
                continue
            for tok in PROTOCOL_TOKENS:
                if tok in zh and tok not in text:
                    drifted.setdefault(key, []).append(f"{code}:{tok}")
    # ja 列的「英文地名泄漏」：只对填了的语言查，缺列不报（缺列已在 missing 里）。
    latin_leak = {}
    for key, row in CATALOG.items():
        text = row.get("ja")
        if not text:
            continue
        hit = [word for word in PROPER_LATIN_FORBIDDEN if word in text]
        if hit:
            latin_leak[key] = hit
    # 语体漂移：日文（敬体／未登记片假名）＋ 英文（年代穿帮／收缩形）。
    polite, kana_out = {}, {}
    for key, row in CATALOG.items():
        text = row.get("ja")
        if not text:
            continue
        bad = [w for w in POLITE if w in text]
        if bad:
            polite[key] = bad
        stray = [run for run in re.findall(r"[ァ-ヶー]{2,}", text) if run not in KATAKANA_OK]
        if stray:
            kana_out[key] = stray
    style = {k: v for k, v in (("politeness", polite), ("kana_outside", kana_out)) if v}
    en_bad, en_old, en_ctr = {}, {}, {}
    for key, row in CATALOG.items():
        text = row.get("en")
        if not text:
            continue
        low = text.lower()
        hit = [w for w in EN_BANNED if w in low]
        if hit:
            en_bad[key] = hit
        old = [w for w in EN_ARCHAIC if w in low]
        if old:
            en_old[key] = old
        ctr = EN_CONTRACTION.findall(text)
        if ctr:
            en_ctr[key] = ctr
    hougen_in_label, tokyo = {}, {}
    for key, row in CATALOG.items():
        text = row.get("ja")
        if not text:
            continue
        if key.startswith(DIALECT_LABEL_PREFIX):
            hit = [w for w in HAKATA if w in text]
            if hit:
                hougen_in_label[key] = hit
        tk = [w for w in TOKYO_BANNED if w in text]
        if tk:
            tokyo[key] = tk
    brand_latin = {}
    for key, row in CATALOG.items():
        text = row.get("ja")
        if not text:
            continue
        for line in text.splitlines():
            # 命令行／路径里出现 Aurora 是正常的（skills/天明渡Aurora/…），不算穿帮。
            if "Aurora" in line and not any(t in line for t in ("/", "python3", ".aurora", "{script}")):
                brand_latin.setdefault(key, []).append(line.strip()[:40])
    if brand_latin:
        style["ja_brand_latin"] = brand_latin
    en_brand = {}
    for key, row in CATALOG.items():
        text = row.get("en")
        if not text:
            continue
        plate = key.startswith(BRAND_EN_PLATE)
        if plate and "Aurora" in text:          # 铭牌位却写了大小写混排
            en_brand[key] = "plate wants AURORA"
        elif not plate and "AURORA" in text:     # 正文里全大写 = 喊叫
            en_brand[key] = "body wants Aurora"
    if en_brand:
        style["en_brand_case"] = en_brand
    if hougen_in_label:
        style["ja_dialect_in_label"] = hougen_in_label
    if tokyo:
        style["ja_tokyo"] = tokyo
    if en_bad:
        style["en_modern"] = en_bad
    if en_old:
        style["en_archaic"] = en_old
    if en_ctr:
        style["en_contraction"] = en_ctr
    return {"keys": len(CATALOG), "missing": missing, "protocol_drift": drifted,
            "latin_leak": latin_leak, "style_drift": style, "current_lang": lang()}


if __name__ == "__main__":
    import json
    print(json.dumps(audit(), ensure_ascii=False, indent=2))
