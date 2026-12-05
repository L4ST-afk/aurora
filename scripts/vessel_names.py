#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vessel_names —— 船号的三语显示形（2026-12-04 加）。

`task.vessel` 是**数据**：建卡时写定、⛔ 不因换语言改变、⛔ 不重抽。
这里只管**显示**：同一个船名，三种语言各有一个写法。

三条口径（见 references/i18n.md 10.2）：
1. zh：原样 ＋「号」（`东十四 号`，中西文/汉号之间保留一个空格）。
2. ja：日文新字体 ＋「号」；只有登记过读音的船名才括注（`王希天（おうきてん）号`）。
   ⛔ 用片假名当本体、⛔ 改成日本船的「丸」——中国船是「号」，改丸＝换旗。
3. en：用**当时的拼法**，删「号」，不加编号（⛔ `No. 14`）：
   清末民初的地名/神祇/人名走威妥玛（`Wenchow`、`T'ien-hou`、`Wang Hsi-t'ien`），
   1949 后的船名走拼音（`Minzhu`、`Gongnongbing 19`）。
   未登记的船名**回落汉字**，由 `coverage()` 报出来——⛔ 现编拼法糊过去。

代号口径：`东十四` 的英文正字是 `Tungsisos`（⛔ Dongshisi），日文写 `東十四`。
"""

from __future__ import annotations

# ── en：当时拼法 ────────────────────────────────────────────────
# 旧船名（1949 后）走拼音；旧地名、神祇、人名走威妥玛；外来名用原名。
EN = {
    # 代号
    "东十四": "Tungsisos",
    # 1949 后的实存船名（拼音）
    "民主": "Minzhu", "民主4": "Minzhu 4", "民主18": "Minzhu 18", "民主19": "Minzhu 19",
    "工农兵10": "Gongnongbing 10", "工农兵19": "Gongnongbing 19",
    "长自": "Changzi", "长力": "Changli", "长松": "Changsong", "长柏": "Changbai",
    "长更": "Changgeng", "长生": "Changsheng", "长锦": "Changjin", "长绣": "Changxiu",
    "长山": "Changshan", "长河": "Changhe",
    # 民国船名 / 老船（威妥玛）
    "太平": "T'ai-p'ing", "广济": "Kuang-chi", "百灵": "Pai-ling", "喜鹊": "Hsi-ch'üeh",
    "新上海": "Hsin Shanghai", "海晏": "Hai-yen", "穿山": "Ch'uan-shan",
    "大华": "Ta-hua", "海平": "Hai-p'ing",
    # 地名（威妥玛）
    "温州": "Wenchow", "永宁": "Yung-ning", "南麂": "Nan-chi", "北麂": "Pei-chi",
    "平水": "P'ing-shui", "三港": "San-kang", "横河": "Heng-ho", "龙星": "Lung-hsing",
    "蓝冲": "Lan-ch'ung", "闪龙": "Shan-lung", "天光晓": "T'ien-kuang-hsiao",
    "高昌": "Kao-ch'ang", "楼兰": "Lou-lan", "于阗": "Yü-t'ien", "葱岭": "Ts'ung-ling",
    # 神祇／庙名（音写，不意译）
    "东瓯王": "Tung-ou Wang", "杨府": "Yang-fu", "忠靖": "Chung-ching",
    "临水夫人": "Lady Linshui", "马夫人": "Lady Ma", "天后": "T'ien-hou",
    "日头佛": "Jih-t'ou Fo", "月光佛": "Yüeh-kuang Fo", "响佛": "Hsiang Fo",
    # 人名（威妥玛，与他活动的年代一致）
    "王希天": "Wang Hsi-t'ien",
    # 雅名
    "繁新": "Fan-hsin", "荣新": "Jung-hsin", "昌新": "Ch'ang-hsin", "盛新": "Sheng-hsin",
    "展新": "Chan-hsin", "望新": "Wang-hsin", "茂新": "Mao-hsin", "鸿新": "Hung-hsin",
    "蜜柑": "Mi-kan", "禅院": "Ch'an-yüan", "教院": "Chiao-yüan", "茶院": "Ch'a-yüan",
    "中川": "Chung-ch'uan", "磁石": "Tz'u-shih", "流形": "Liu-hsing", "欧式": "Ou-shih",
    "丰多": "Feng-to", "翡冷翠": "Firenze", "普拉托": "Prato", "华盖": "Hua-kai",
    "墨池": "Mo-ch'ih", "七虹桥": "Ch'i-hung-ch'iao", "谢池": "Hsieh-ch'ih",
    "安澜": "An-lan", "来雪": "Lai-hsüeh", "照月": "Chao-yüeh", "太玉": "T'ai-yü",
    "鸡尾酒": "Cocktail", "水滴": "Shui-ti", "蝶花": "Tieh-hua",
    "蓝色空间": "Blue Space",
}

# ── ja：读音只做资料，不进显示 ────────────────────────────────
# 2026-12-04 用户令：ja 版彩蛋船名一律不标假名。船号是铭牌，不是正文；
# 括注读音属于地名首现的规矩（见 i18n.md 10.1），⛔ 搬到船艏上。
# 读音仍留在这里给文档与人工核对用，⛔ 参与 render()。
JA_READING = {
    "王希天": "おうきてん",   # 日本资料即作「王希天（おう きてん）」；仅资料，不显示
}

# 日文新字体：只收船号池里实际出现的字（⛔ 全表替换，免得把别处的写法带歪）。
SHINJITAI = str.maketrans({
    "东": "東", "农": "農", "广": "広", "济": "済", "灵": "霊", "荣": "栄",
    "长": "長", "锦": "錦", "绣": "繡", "华": "華", "丰": "豊", "鸡": "鶏",
    "蓝": "藍", "龙": "竜", "乌": "烏", "间": "間", "兰": "蘭", "阗": "闐",
    "岭": "嶺", "瓯": "甌", "杨": "楊", "临": "臨", "马": "馬", "头": "頭",
    "响": "響", "闪": "閃", "冲": "沖", "晓": "暁", "鸿": "鴻", "鹊": "鵲",
    "楼": "楼", "盖": "蓋", "澜": "瀾", "宁": "寧", "桥": "橋", "谢": "謝",
    "圣": "聖", "万": "万", "与": "与", "医": "医",
})


def render(name: str, lang: str = "zh") -> str:
    """船号的显示形。`name` 是 `task.vessel` 的核心名（可能已带「号」）。"""
    core = (name or "").strip()
    if core.endswith("号"):
        core = core[:-1].strip()
    if lang == "en":
        return EN.get(core, core)          # 未登记：回落汉字，由 coverage() 报
    if lang == "ja":
        # 船号是铭牌：只写汉字＋空格＋「号」，⛔ 括注假名（2026-12-04 用户令）。
        # 括注是**正文**的规矩（地名首现），船艏上不写字音。
        # 空格与 zh 同款：日文里「号」前留白，免得汉字连成一坨（用户令 2026-12-04）。
        return core.translate(SHINJITAI) + " 号"
    return f"{core} 号"                    # zh：船名与「号」之间留一个空格


def coverage(pool) -> dict:
    """登记率体检：给自检用。en 未登记的船名逐条列出，⛔ 当成小问题略过。"""
    names = []
    for name in pool:
        core = (name or "").strip()
        if core.endswith("号"):
            core = core[:-1].strip()
        if core and core not in EN:
            names.append(core)
    return {"total": len(pool), "unmapped_en": sorted(set(names))}
