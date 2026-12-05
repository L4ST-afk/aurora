#!/usr/bin/env python3
"""天明渡只读 GUI 的显示逻辑回归；不启动浏览器、不改真实仓库。"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import io
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

# ── 通道夹具（2026-12-02）：与 selftest.py 同一套中性 id ────────────────────────
# 为什么必须有：`aurora_view._command_identity` 现在只从**本机通道表**认执行器名
# （2026-12-01 引擎级中性化，仓里不再写厂商名）。测试若读作者本机那份
# `~/.aurora/channels.json`，夹具里的 `sx` 不在表里 ⇒ harness 落到兜底的
# `card_command` ⇒ 断言 `sx/auto` 必红。这不是产品缺陷，是测试没隔离环境。
# `channels.CONFIG_PATH` 认 `AURORA_CHANNELS_HOME`，这里指到临时目录。
_CHANNEL_HOME = Path(tempfile.mkdtemp(prefix="aurora-view-channels-"))
(_CHANNEL_HOME / "channels.json").write_text(json.dumps({
    "channels": {
        "ide": {"endpoint": "http://127.0.0.1:9/v1/chat/completions", "auth": {"mode": "none"}},
        "gui": {"endpoint": "http://127.0.0.1:9/v1/chat/completions", "auth": {"mode": "none"}},
        "gui2": {"endpoint": "http://127.0.0.1:9/v1/chat/completions", "auth": {"mode": "none"}},
        "cli": {"endpoint": "http://127.0.0.1:9/messages", "auth": {"mode": "none"}},
    },
    "harnesses": {
        # `sx` 是 view 用例里用的夹具执行器名（`sx run ... --model auto`）。
        "sx": {"kind": "json_snapshot", "name": "夹具·快照型",
               "tiers": ["standard", "standard 1m", "pro", "pro 1m", "auto"],
               "capability": {"flag": "--mode", "allow": ["agents", "plan"], "deny": ["ask"]}},
        "hx": {"kind": "json_cli", "name": "夹具·结构化流"},
        "hy": {"kind": "plain", "name": "夹具·纯正文"},
        "hz": {"kind": "marked", "name": "夹具·标记型"},
    },
}, ensure_ascii=False), encoding="utf-8")
os.environ["AURORA_CHANNELS_HOME"] = str(_CHANNEL_HOME)

import aurora_view


class ViewLogicTest(unittest.TestCase):
    def setUp(self):
        aurora_view._clear_state_cache()
        self.tmp = tempfile.TemporaryDirectory(prefix="aurora-view-test-")
        self.repo = Path(self.tmp.name)
        self.directory = self.repo / ".aurora" / "tasks" / "demo"
        self.evidence = self.directory / "evidence"
        self.evidence.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_log_first_paint_takes_tail_not_whole_file(self):
        """首屏只取尾部：切到跑了很多轮的卡不许把整份日志搬给浏览器。

        现场（2026-12-05）：61202QC 那张卡 loop.log 3.3 MB ⇒ offset=0 回 7.4 MB
        JSON、三万行 DOM，切卡卡好几秒。闸认三件：① tail 只回最后 N 条；
        ② next 直接给到 total（后续增量从尾接上）；③ omitted 报出省略条数。
        """
        log = self.directory / "loop.log"
        log.write_text("\n".join("line %d" % i for i in range(5000)) + "\n", encoding="utf-8")
        full = aurora_view.collect_log(self.repo, "demo", 0)
        tail = aurora_view.collect_log(self.repo, "demo", 0, 600)
        self.assertGreater(full["total"], 4000)
        self.assertEqual(len(tail["lines"]), 600)
        self.assertEqual(tail["next"], full["total"])
        self.assertEqual(tail["omitted"], full["total"] - 600)
        self.assertEqual(tail["lines"][-1], full["lines"][-1])
        inc = aurora_view.collect_log(self.repo, "demo", tail["next"])
        self.assertEqual(inc["lines"], [])

    def test_stream_waits_for_first_paint_anchor(self):
        """SSE 不许从 offset=0 起全量重推（2026-12-05 第二处卡顿）。

        上一轮只修了 REST 首屏 tail，但切卡时 switchTo 把 S.offset 清 0 后
        poll() 同步就调 streamOpen()，EventSource 带 offset=0 连上 ⇒ 服务端
        一次推 33,442 行 / 7.4 MB，前端 JSON.parse + appendLog 三万行，
        CPU profile 里 appendLog 占 82%、单条长任务 16 秒。
        闸认四件：① 首屏未定锚不开流；② 切卡/首屏把定锚置 false；
        ③ tail fetch 落定后才置 true 并开流；④ 服务端首帧与单推送都有行数上限。
        """
        html = aurora_view.HTML
        self.assertIn("if(!S.logAnchored)return;", html)
        self.assertIn("S.logAnchored=false", html)
        self.assertIn("S.logAnchored=true;streamOpen();", html)
        self.assertGreater(aurora_view.STREAM_TAIL_ON_CONNECT, 0)
        self.assertGreater(aurora_view.STREAM_MAX_LINES_PER_PUSH, 0)
        self.assertLess(aurora_view.STREAM_MAX_LINES_PER_PUSH, 5000)

    def test_elapsed_counts_all_external_ledger_stages(self):
        (self.evidence / "loop.jsonl").write_text(
            json.dumps({"elapsed": {"step": 5}}) + "\n",
            encoding="utf-8",
        )
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8",
        )
        (self.directory / "task.json").write_text(
            json.dumps({"id": "demo", "state": "ready_to_commit"}), encoding="utf-8",
        )
        rows = [
            {"stage": "implement", "elapsed_seconds": 5},
            {"stage": "review", "elapsed_seconds": 7},
            {"stage": "goal", "elapsed_seconds": 2},
        ]
        (self.evidence / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8",
        )
        result = aurora_view.collect_state(self.repo)["tasks"][0]
        self.assertEqual(result["elapsed"], 14.0)

    def test_state_uses_one_process_snapshot_and_short_cache(self):
        """30 张卡只许一次 ps；TTL 内复用同一份聚合，⛔ 每卡各扫进程表。"""
        for index in range(30):
            d = self.repo / ".aurora" / "tasks" / ("card-%02d" % index)
            d.mkdir(parents=True)
            (d / "task.json").write_text(json.dumps({"id": d.name, "state": "pending"}), encoding="utf-8")
        lines = ["123 python3 aurora.py --repo %s run --task card-00" % self.repo]
        with patch.object(aurora_view.subprocess, "run", return_value=type("PS", (), {"stdout": "\n".join(lines)})()) as ps:
            first = aurora_view.collect_state(self.repo)
            second = aurora_view.collect_state(self.repo)
        ps_calls = [c for c in ps.call_args_list if c.args and c.args[0][:2] == ["ps", "-axo"]]
        self.assertEqual(len(ps_calls), 1)
        self.assertIs(first, second)
        self.assertTrue(first["tasks"][0]["run_alive"] is not None)

    def test_process_commands_replace_non_utf8_bytes(self):
        """进程名可能不是 UTF-8；ps 输出不能把整个 /api/state 打断。"""
        fake = type("PS", (), {"stdout": "123 python3 aurora.py\n", "returncode": 0})()
        with patch.object(aurora_view.subprocess, "run", return_value=fake) as ps:
            self.assertEqual(aurora_view._process_snapshot(), ["123 python3 aurora.py"])
        self.assertEqual(ps.call_args.kwargs.get("encoding"), "utf-8")
        self.assertEqual(ps.call_args.kwargs.get("errors"), "replace")

        import patrol
        with patch.object(patrol.subprocess, "run", return_value=fake) as ps:
            self.assertEqual(patrol._run(["ps", "-axo"]), fake.stdout)
        self.assertEqual(ps.call_args.kwargs.get("encoding"), "utf-8")
        self.assertEqual(ps.call_args.kwargs.get("errors"), "replace")

    def test_state_cache_singleflight_and_failure_releases_waiter(self):
        """过期只许一个请求重算；失败必须唤醒等待者，⛔ 返回 None 或永久卡住。"""
        calls = []
        def slow(repo):
            calls.append(1)
            return {"tasks": [], "ok": True}
        with patch.object(aurora_view, "_collect_state_uncached", side_effect=slow):
            one = aurora_view.collect_state(self.repo)
            two = aurora_view.collect_state(self.repo)
        self.assertIs(one, two)
        self.assertEqual(len(calls), 1)
        aurora_view._clear_state_cache()
        with patch.object(aurora_view, "_collect_state_uncached", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                aurora_view.collect_state(self.repo)
        self.assertEqual(aurora_view._STATE_CACHE, {})

    def test_actual_sailor_comes_from_ledger_not_current_crew(self):
        """本航次的水手以账本最后一次实现或修复为准。"""
        catalog = self.repo / "channels.json"
        catalog.write_text(json.dumps({"harnesses": {"sx": {"kind": "json_snapshot"}}}),
                           encoding="utf-8")
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8")
        (self.directory / "task.json").write_text(json.dumps({
            "id": "demo", "state": "stuck", "implementer": "crew",
            "implement_command": "sx run --model planned --json",
            "sailor_model": {"provider": "sx", "model": "planned"},
        }), encoding="utf-8")
        ledger = [
            {"stage": "implement", "command": "sx run --model first --json",
             "at": "2026-11-29T00:41:36Z", "elapsed_seconds": 2},
            {"stage": "fix", "command": "sx run --model repaired --json",
             "at": "2026-11-29T00:42:36Z", "elapsed_seconds": 2},
        ]
        (self.evidence / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in ledger),
            encoding="utf-8")
        current = [{"key": "sailor", "provider": "current-cli", "model": "current"}]
        with patch.object(aurora_view.channels, "CONFIG_PATH", catalog), patch.object(
                aurora_view, "collect_crew", return_value=current):
            result = aurora_view.collect_state(self.repo)["tasks"][0]
        self.assertEqual(result["declared_sailor"], "sx/planned")
        self.assertEqual(result["actual_sailor"], "sx/repaired")
        self.assertEqual(result["actual_sailor_stage"], "fix")
        self.assertEqual(result["current_sailor"], "current-cli/current")
        self.assertEqual(result["actual_sailor_source"], "ledger")
        self.assertTrue(result["sailor_differs_from_current"])
        # 2026-11-30 教师令：卡头那行「本航次水手：…」冗余已删（船员区／报告里已有），
        # ⛔ 但 state 的四个字段仍必须对——显示删了，判据不能删。

    def test_independence_is_a_tag_not_a_stat_cell(self):
        """独立性从 stats 格移到卡名旁小 tag，只在独立性不足时显示。"""
        html = aurora_view.HTML
        self.assertIn('id="indep-tag"', html)
        self.assertIn('独立性不足', html)
        self.assertIn('class="nameline"', html)
        # stats 里不再有「独立」格（常年 — 无信息量）
        self.assertNotIn("['独立',t.independence", html)
        # 触发条件：同源票 / 单模型串行（含运行时的 advisory_single_model）
        self.assertIn("weak==='same_vendor'", html)
        self.assertIn("weak==='single_model_serial'", html)
        self.assertIn("weak==='advisory_single_model'", html)

    def test_tabs_show_short_cn_name_and_stats_omit_state(self):
        """航次 tab 显示中文卡名缩略（前10字+…），id 留 title；stats 删「状态」格。"""
        html = aurora_view.HTML
        self.assertIn("chars.slice(0,10).join('')+'…'", html)
        self.assertIn("var fullName=String(x.name||x.id||'')", html)
        self.assertIn("b.title='航次 '+x.id", html)  # id 留在 title
        self.assertNotIn("['状态',shortState[t.state]", html)

    def test_coordination_is_separate_page_and_default_stays_log(self):
        """协调视图独立页；默认首页仍是现有日志，双向链接可来回。"""
        import coordination_view
        self.assertIn('id="coord-open"', aurora_view.HTML)
        # 2026-12-01 用户令：协图从顶栏降级到日志标题栏，与「气象／原文」同档
        # （对轻度用户作用不大，顶栏那个胶囊比荧屏还醒目）。位置判据随之改成「在 #logmode 里」。
        html = aurora_view.HTML
        logmode = html.index('<span id="logmode">')
        end = html.index('</span>', logmode)
        self.assertIn('id="coord-open"', html[logmode:end])               # 在日志标题栏里
        stripwrap = html.index('<div id="strip-wrap">')
        strip_end = html.index('<div class="tabrail', stripwrap)
        self.assertNotIn('id="coord-open"', html[stripwrap:strip_end])    # ⛔ 再回顶栏
        self.assertIn('#logmode #coord-open{color:var(--accent-3)', html)
        self.assertNotIn('id="quick"', aurora_view.HTML)
        self.assertIn("window.openCoordination=function(){openFrame('协调视图','/coordination',null,$('coord-open'));};", aurora_view.HTML)
        self.assertNotIn('class="card coord-link"', aurora_view.HTML)
        self.assertIn('href="/"', coordination_view.HTML)
        self.assertIn("body.embedded header{display:none}", coordination_view.HTML)
        self.assertIn("--bg:#05060a", coordination_view.HTML)
        self.assertNotIn("background:#071018", coordination_view.HTML)
        self.assertIn('u.path in ("/coordination", "/coordination.html")',
                      Path(aurora_view.__file__).read_text(encoding="utf-8"))
        result = aurora_view.collect_state(self.repo)
        self.assertEqual(result["coordination"]["authority"], "coordination_only")
        self.assertIn("board", result["coordination"])

    def test_patrol_and_adaptive_summary_are_kept_but_quiet(self):
        """巡狩与自适应读数仍在，但只在「有异常」时上屏（2026-12-01 用户令：
        旧版常驻「异常 0 项 · 只读；自适应总…」，读者从中得不到任何决定）。
        闸认三件——数据仍在 state 里；异常时出「轻巡狩 · 异常 N 项」；无异常整行 hidden。"""
        result = aurora_view.collect_state(self.repo)
        self.assertIn("patrol", result)
        self.assertTrue(result["patrol"]["read_only"])
        self.assertIn("adaptive", result["lanes"])
        html = aurora_view.HTML
        self.assertIn('id="patrol-note" hidden', html)
        self.assertIn("轻巡狩 · 异常 ", html)
        self.assertIn("pn.hidden=!findings.length", html)
        # 免责与自适应口径下沉到悬停，⛔ 再拼回屏上那行
        self.assertNotIn("'轻巡狩 · 异常 '+findings.length+' 项 · 只读；'", html)
        self.assertIn("用户活动未知：不猜", html)

    def test_identity_and_stats_share_one_card(self):
        """卡名与读数合成一张证件卡（2026-12-01 用户令）：
        #head 收 #stats，中间一条内高光线；⛔ 不再有独立的 stats 卡。
        反向项：成本未知不叫「未读数」——那是顶栏取件牌的字。"""
        html = aurora_view.HTML
        self.assertIn('<div class="head-stats"><div class="stats" id="stats"></div></div>', html)
        self.assertIn(".head-stats{margin-top:.55em;padding-top:.55em;border-top:1px solid rgba(226,244,255,.10)}", html)
        self.assertNotIn('<div class="card"><div class="stats" id="stats"></div></div>', html)
        self.assertNotIn("String(currentCost):'未读数'", html)
        self.assertIn("String(currentCost):'未报'", html)


    def test_inbox_pill_demoted_to_one_time_hint(self):
        """取件提示（2026-12-01 用户令）：顶栏那个「未读 N」按了没反应、动态也看不出变化，
        摆着没意义——撤掉常驻胶囊，改成载入时一条可关的提示；未读数留在 document.title。"""
        html = aurora_view.HTML
        self.assertNotIn('id="inbox-pill"', html)
        self.assertNotIn("#inbox-pill{", html)
        self.assertIn("return {id:'inbox-hint',title:'取件'", html)
        self.assertIn("renderNotices([].concat(inboxHint?[inboxHint]:[],d.notices||[])", html)
        self.assertIn("document.title=n>0?(base+' · '+n+' 未读'):base;", html)
        self.assertIn("S.inboxHinted", html)                              # 每页最多一次，⛔ 轮询反复弹

    def test_coord_button_sits_with_log_mode_toggles(self):
        """协图（2026-12-01 用户令）：对轻度用户作用不大、顶栏太醒目，降到「气象／原文」同一档。
        反向项：⛔ 再回顶栏当胶囊卡。"""
        html = aurora_view.HTML
        self.assertIn('<button id="coord-open" type="button"', html)
        self.assertIn('<button data-m="raw" title="切到机器原文（命令、退出码、JSON）">原文</button><button id="coord-open"', html)
        self.assertNotIn('id="coord-open" class="card"', html)
        self.assertIn("#logmode #coord-open{color:var(--accent-3)", html)

    def test_mobile_locks_horizontal_and_keeps_voyage_visible(self):
        """手机（2026-12-01 用户报图）：①页面能左右滑；②「荧屏」位置奇怪；③航次号被截。
        病根三条都在窄屏分支：#strip-wrap 用 wrap 把荧屏挤成单独一行；desktop 那圈 padding-left:22vw
        没被清掉；日志里长 JSON 没断点，把卡片撑宽。"""
        html = aurora_view.HTML
        self.assertIn("html,body{max-width:100%;overflow-x:hidden;overscroll-behavior-x:none}", html)
        self.assertIn("#strip-wrap{order:3;align-self:stretch;justify-self:auto;flex-wrap:nowrap;align-items:stretch;gap:.5em;max-width:100%;min-width:0}", html)
        self.assertIn("#strip-wrap{padding-left:0}", html)                 # ⛔ 窄屏别再给横幅让位
        # 2026-12-01 竖版用户令：荧屏不再跟执航条同排，改钉到标题行右侧
        self.assertIn("#crt-toggle{position:absolute;top:12px;right:12px;font-size:1.05em;", html)
        self.assertIn("#banner{order:1;align-self:flex-start;max-width:calc(100% - 5.6em)}", html)
        self.assertIn("#strip{order:1;flex:1 1 auto;min-width:0;overflow:hidden", html)
        self.assertIn("min-height:0;min-width:0;padding:1.1em 1.3em}", html)   # #log 不许被长行撑宽
        self.assertIn("overflow-wrap:anywhere", html)                       # 长 JSON 一律可断

    def test_mobile_bars_match_and_flap_keeps_width(self):
        """手机（2026-12-01 用户报图，两轮）：①执航牌在窄屏被压塌（20px）；②翻动期宽度不按最长船名全域固定。
        定稿口径：牌子宽度**只由全池最长船名决定**（--vessel-w），桌面与窄屏同读一条；
        量宽必须在「同名不翻」的早退之前，否则首屏 max-content、第一次翻动才跳；
        `.flap-inline` 不许再 max-width:100%（那会让牌变成可缩 flex item）。"""
        html = aurora_view.HTML
        # 两条顶栏同高
        self.assertIn(":root{--bar-h:3.02em}", html)
        self.assertIn("#strip{height:var(--bar-h)}", html)
        self.assertIn("#tabrail{order:4;top:0;padding:0 .5em 0 .7em;height:var(--bar-h);display:flex;align-items:stretch}", html)
        self.assertNotIn("min-height:44px;", html)                     # ⛔ 别再让 tab 自己撑高
        # 牌宽：全域固定，窄屏也读 --vessel-w
        self.assertIn("width:var(--vessel-w,max-content);max-width:none;min-width:1.2em;flex:0 0 auto", html)
        self.assertIn("#strip .seg.ident .flap-inline{max-width:none;overflow:visible;flex:0 0 auto}", html)
        self.assertNotIn("#strip .seg.ident .flap-card.flap-whole{width:auto", html)
        # 量宽在早退之前（首屏就钉住）
        body = html.split("function playFlapWhole")[1].split("function playFlapChars")[0]
        self.assertLess(body.index("card.style.setProperty('--vessel-w'"),
                        body.index("String(fromText)===finalText"))

    def test_backdrop_rebuilds_after_rotation(self):
        """移动端（2026-12-01 用户报）：「来回竖版、横版切换后，背景动效被拉伸」。
        `resize()` 只挂 window.resize，iOS 转屏那一下常在布局换完前就来，量的还是旧 clientWidth，
        之后不补发 ⇒ canvas 位图停在旧比例，CSS 再拉满新盒子 = 位图被抻开。"""
        html = aurora_view.HTML
        self.assertIn("function resizeSettled(){", html)
        self.assertIn("addEventListener('resize',resizeSettled);", html)
        self.assertIn("addEventListener('orientationchange',resizeSettled);", html)
        self.assertIn("visualViewport.addEventListener('resize',resizeSettled);", html)
        self.assertIn("if(canvas.clientWidth!==w||canvas.clientHeight!==h){resize();}", html)   # 自愈

    def test_stage_height_follows_visual_viewport(self):
        """iPad「作为网页应用打开」时画面偏上、底部一条黑边（2026-12-01 用户报图）。
        独立应用（black-translucent + viewport-fit:cover）里 position:fixed 按载入时的 layout viewport 结算，
        状态栏／home indicator 让出后 fixed 层不跟着长 ⇒ 底下露 body 底色。
        判据：高度取 visualViewport.height（退回 innerHeight），⛔ 不用 100vh 顶。"""
        html = aurora_view.HTML
        self.assertIn("if(h>0)root.style.setProperty('--stage-h',h+'px');", html)
        self.assertIn("visualViewport.addEventListener('resize',set)", html)
        self.assertIn("@media (min-width:960px) and (min-height:620px){#stage{height:var(--stage-h,100%)}}", html)
        self.assertNotIn("#stage{height:100vh}", html)                     # ⛔ 100vh 在 iOS 就是那个偏大的盒子
        self.assertIn("#ui{padding-bottom:calc(clamp(12px,3vmin,28px) + env(safe-area-inset-bottom,0px))}", html)
        self.assertIn(".tabrail.open #tabs{max-height:min(46vh,300px);overflow-y:auto}", html)

    def test_tabcount_straddles_rail_height(self):
        """总埭数入口（2026-12-01 用户令：「字体没有和左边的标签们上下居中对齐」）。
        旧版固定 top:.32em + height:1.6em，比左边 tab（约 22.3px）矮 6px、还小一号字，看着浮在上沿。
        改法：top/bottom 各钉 .32em 拉满这一条，再 flex 居中。实测两者中心线同为 y=105.4。"""
        html = aurora_view.HTML
        self.assertIn(".tabcount{position:absolute;top:.32em;bottom:.32em", html)
        self.assertIn("display:inline-flex;align-items:center", html)
        self.assertNotIn("height:1.6em;padding:0 .45em 0 .7em", html)     # ⛔ 别再用固定高度对
        # 2026-12-01 用户令：只保收起态对齐；展开时位置不许跟着长高往下漂。
        # 展开态改回「只钉顶 + 第一行高度」，并把 #tabs 自己的 .2em 上内边距算进去（实测中心线 108.1 vs 107.9）。
        self.assertIn(".tabrail.open .tabcount{top:calc(.32em + .28em);bottom:auto;height:1.94em}", html)

    def test_banner_fill_glows_with_state_hue(self):
        """状态胶囊的内部填色也要有荧光感（2026-12-01 用户令）。
        它是一块实心亮色，text-shadow 罩不住；光得用 box-shadow 按状态色（--state-halo）画，
        四态各一份，⛔ 拿一个通用白晕糊过去（那会把橙/绿/灰都洗成同一种光）。"""
        html = aurora_view.HTML
        self.assertIn("--state-halo:rgba(74,138,232,.40)", html)
        self.assertIn("--state-halo:rgba(26,169,119,.42)", html)
        self.assertIn("--state-halo:rgba(242,112,63,.44)", html)
        self.assertIn("0 0 16px var(--state-halo),0 0 34px var(--state-halo)", html)
        self.assertIn("html.crt-on:not(.glow-off) #banner::before{background:linear-gradient(180deg,rgba(255,255,255,.60)", html)

    def test_glow_hue_follows_text_hue(self):
        """字光配色（2026-12-01 用户令）：「荧屏开着，橙色的字却有冷色调的辉光」。
        暖字必须走暖档；状态字随状态换光；按钮填色用 box-shadow 出光（text-shadow 亮不了填色）。"""
        html = aurora_view.HTML
        self.assertIn("--textglow-warm:0 0 3px rgba(255,228,182,.55)", html)
        self.assertIn("--textglow-warm-sm:", html)
        self.assertIn("#logmode button.on,.ln .m .tag", html)
        for st in ("ready", "stuck", "idle"):
            self.assertIn('--state-glow', html)
        self.assertIn("text-shadow:var(--state-glow,var(--textglow))", html)
        self.assertIn('#crt-toggle[aria-pressed="true"]{box-shadow:inset 0 0 0 1px rgba(150,195,255,.65),inset 0 0 20px rgba(74,138,232,.42),0 0 22px rgba(74,138,232,.34)', html)
        self.assertIn("#logmode button.on{box-shadow:inset 0 0 10px rgba(232,177,92,.18),0 0 14px rgba(232,177,92,.32)}", html)

    def test_mobile_voyage_flap_not_shaved_by_ident_arc(self):
        """2026-12-01 用户报（iPhone）：「航次翻页动画右侧被切成一个弧形」。

        弧来自 `.seg.ident`：基类圆角 999px + 窄屏 overflow:hidden，等于给这一串套了个圆角裁切容器；
        而它宽度恒等于内容宽，最后一张航次牌必然压在弧上被削角（实测两侧右缘同为 321）。
        判据：窄屏 ident 不留圆角裁切（退回 0），并让出与条高一半等量的尾部内边距。
        """
        html = aurora_view.HTML
        self.assertIn("#strip .seg.ident{flex:0 1 auto;min-width:0;overflow:hidden;border-radius:0;"
                      "padding-right:calc(var(--bar-h,3.02em) / 2)}", html)

    def test_crt_button_off_wears_pending_banner_bone(self):
        """2026-12-01 用户令：「荧屏」缩成「荧」，且关态要和「待命」胶囊同一副骨头。

        待命胶囊的形全在 `#banner` 自己的伪元素里（顶部高光面 + 锥形亮边）加三条阴影；
        荧屏钮原来只有 .card 的玻璃底与 --cardhalo 外晕。关态必须把这套重画一遍，
        并把外晕归零——外晕一在，「硬边亮牌」就变回「散光软块」，两个胶囊并排就不像一个体系。
        """
        html = aurora_view.HTML
        # 标签收成一个字，全名退到 aria-label / title（读屏与悬停仍看得见全称）
        self.assertIn('aria-label="荧屏"', html)
        self.assertIn(">荧</button>", html)
        self.assertIn('[aria-pressed="false"]{border-color:rgba(226,244,255,.16);--cardhalo:0 0 0 0 rgba(0,0,0,0);', html)
        self.assertIn('[aria-pressed="false"]{border-color:rgba(226,244,255,.16);--cardhalo:0 0 0 0 rgba(0,0,0,0);\n'
                      "  box-shadow:inset 0 1px 0 rgba(255,255,255,.50),inset 0 -2px 0 rgba(0,0,0,.45),0 8px 20px rgba(0,0,0,.45)}", html)
        self.assertIn('#crt-toggle[aria-pressed="false"]::before{content:""', html)
        self.assertIn('#crt-toggle[aria-pressed="false"]::after{content:""', html)
        # 锥形亮边与待命胶囊同一串停点（换一套色就不再是同一块牌）
        self.assertIn("conic-gradient(from 200deg,#bfe0ff,#4a8ae8 30%,#e8b15c 66%,#fff 86%,#bfe0ff)", html)

    def test_switch_uses_existing_snapshot_and_drops_stale_response(self):
        html = aurora_view.HTML
        self.assertIn("if(S.lastState)renderState(S.lastState);", html)
        self.assertIn("var requested=S.sel;", html)
        self.assertIn("if(requested!==S.sel)return;", html)
        self.assertIn("if(S.sel!==t.id)return;", html)

    def test_snapshot_declares_source_ttl_and_cost_lanes(self):
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo", "cost_ceiling": 2}]}), encoding="utf-8")
        (self.directory / "task.json").write_text(
            json.dumps({"id": "demo", "state": "stuck", "cost_ceiling": 2}), encoding="utf-8")
        (self.evidence / "receipt.json").write_text(json.dumps({
            "state": "stuck", "cost_measured": 0.25, "cost_observed": 0.5,
            "cost_source": "caller"}), encoding="utf-8")
        state = aurora_view.collect_state(self.repo)
        task = state["tasks"][0]
        self.assertEqual(task["cost_measured"], 0.25)
        self.assertEqual(task["cost_observed"], 0.5)
        self.assertEqual(task["cost_observed_source"], "gateway-log")
        self.assertNotEqual(task["cost_observed_source"], task["cost_source"])
        self.assertEqual(state["snapshot"]["ttl_seconds"], aurora_view._STATE_TTL_S)
        self.assertIn("ledger.jsonl", state["snapshot"]["source"])
        self.assertIn("cost_observed", aurora_view.HTML)
        self.assertIn("网关观测", aurora_view.HTML)

    def test_voyage_code_prefers_frozen_task_identity(self):
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo", "voyage_code": "61128VF"}]}), encoding="utf-8")
        (self.directory / "task.json").write_text(
            json.dumps({"id": "demo", "state": "stuck", "voyage_code": "61128VF"}), encoding="utf-8")
        with patch("aurora.voyage_code", return_value="61128VE"):
            state = aurora_view.collect_state(self.repo)["tasks"][0]
            report = aurora_view.report_data(self.repo, "demo")
        self.assertEqual(state["code"], "61128VF")
        self.assertEqual(report["code"], "61128VF")

    def test_process_snapshot_tolerates_non_utf8_bytes(self):
        class Result:
            stdout = "123 python3 aurora.py run --task demo\ufffd"
        with patch.object(aurora_view.subprocess, "run", return_value=Result()) as run:
            lines = aurora_view._process_snapshot()
        self.assertEqual(len(lines), 1)
        self.assertEqual(run.call_args.kwargs["errors"], "replace")

    def test_snapshot_cache_is_bounded_per_repo(self):
        original = aurora_view._STATE_CACHE_LIMIT
        aurora_view._STATE_CACHE_LIMIT = 2
        try:
            for index in range(3):
                repo = self.repo / str(index)
                with patch.object(aurora_view, "_collect_state_uncached", return_value={"tasks": []}):
                    aurora_view.collect_state(repo)
            self.assertLessEqual(len(aurora_view._STATE_CACHE), 2)
        finally:
            aurora_view._STATE_CACHE_LIMIT = original

    def test_bad_receipt_is_reported_not_rendered_as_empty(self):
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8",
        )
        (self.evidence / "receipt.json").write_text("{broken", encoding="utf-8")
        result = aurora_view.collect_state(self.repo)["tasks"][0]
        self.assertTrue(any("receipt.json" in item for item in result["read_errors"]))

    def test_font_is_internal(self):
        self.assertEqual(aurora_view.DEFAULT_FONT.parent.parent, aurora_view.SKILL_ROOT / "assets")
        self.assertTrue(aurora_view.DEFAULT_FONT.is_file())
        self.assertGreater(aurora_view.DEFAULT_FONT.stat().st_size, 100000)
    def test_pending_card_marks_previous_receipt_as_history(self):
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8",
        )
        (self.directory / "task.json").write_text(
            json.dumps({"id": "demo", "state": "pending"}), encoding="utf-8",
        )
        (self.evidence / "receipt.json").write_text(
            json.dumps({"state": "ready_to_commit", "attempts_used": 2, "cost_measured": 0.3,
                        "reason": "old_reason", "blocking_stage": "old_stage",
                        "blocked_reason": "old_block", "resume_kind": "rework",
                        "waiting_for": "old_wait", "waiting_on": "old_wait"}),
            encoding="utf-8",
        )
        result = aurora_view.collect_state(self.repo)["tasks"][0]
        self.assertTrue(result["evidence_stale"])
        self.assertEqual(result["receipt_state"], "ready_to_commit")
        report = aurora_view.report_data(self.repo, "demo")
        for data in (result, report):
            for field in ("reason", "blocking_stage", "blocked_reason", "resume_kind",
                          "waiting_for", "waiting_on"):
                self.assertIsNone(data[field], field)

    def test_same_state_receipt_from_other_run_or_episode_is_history(self):
        current_run = {"run_id": "run-current", "episode": 2, "started_at": "2026-11-29T10:00:00Z"}
        stop_fields = {"reason": "old_reason", "blocking_stage": "old_stage",
                       "blocked_reason": "old_block", "resume_kind": "rework",
                       "waiting_for": "old_wait", "waiting_on": "old_wait"}
        cases = (
            ("run_id", {"run_id": "run-previous"}),
            ("episode", {"episode": 1}),
            ("task_id", {"task_id": "other-task"}),
        )
        for label, mismatch in cases:
            with self.subTest(label=label):
                aurora_view._clear_state_cache()
                (self.repo / ".aurora" / "tasks.json").write_text(
                    json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8")
                (self.directory / "task.json").write_text(json.dumps({
                    "id": "demo", "state": "stuck", "current_run": current_run,
                }), encoding="utf-8")
                receipt = {"task_id": "demo", "run_id": "run-current", "episode": 2,
                           "state": "stuck", **stop_fields, **mismatch}
                (self.evidence / "receipt.json").write_text(
                    json.dumps(receipt), encoding="utf-8")
                result = aurora_view.collect_state(self.repo)["tasks"][0]
                report = aurora_view.report_data(self.repo, "demo")
                self.assertTrue(result["evidence_stale"])
                self.assertEqual(result["state"], "stuck")
                self.assertEqual(result["receipt_state"], "stuck")
                self.assertEqual(report["state"], "stuck")
                self.assertEqual(report["receipt_state"], "stuck")
                for data in (result, report):
                    for field in stop_fields:
                        self.assertIsNone(data[field], field)
                for rendered in (aurora_view.render_report(self.repo, "demo"),
                                 aurora_view.render_report_html(self.repo, "demo")):
                    for stale in stop_fields.values():
                        self.assertNotIn(stale, rendered)

    def test_same_state_receipt_without_identity_is_conservatively_history(self):
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8")
        (self.directory / "task.json").write_text(json.dumps({
            "id": "demo", "state": "stuck",
            "current_run": {"run_id": "run-current", "episode": 2,
                            "started_at": "2026-11-29T10:00:00Z"},
        }), encoding="utf-8")
        (self.evidence / "receipt.json").write_text(json.dumps({
            "state": "stuck", "reason": "legacy_reason", "blocking_stage": "legacy_stage",
            "blocked_reason": "legacy_block", "resume_kind": "rework",
            "waiting_for": "legacy_wait", "waiting_on": "legacy_wait",
        }), encoding="utf-8")
        result = aurora_view.collect_state(self.repo)["tasks"][0]
        self.assertTrue(result["evidence_stale"])
        self.assertEqual(result["receipt_state"], "stuck")
        report = aurora_view.report_data(self.repo, "demo")
        for field in ("reason", "blocking_stage", "blocked_reason", "resume_kind",
                      "waiting_for", "waiting_on"):
            self.assertIsNone(result[field], field)
            self.assertIsNone(report[field], field)

    def test_matching_run_identity_keeps_current_receipt_stop_fields(self):
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8")
        (self.directory / "task.json").write_text(json.dumps({
            "id": "demo", "state": "stuck",
            "current_run": {"run_id": "run-current", "episode": 2,
                            "started_at": "2026-11-29T10:00:00Z"},
        }), encoding="utf-8")
        stop_fields = {"reason": "current_reason", "blocking_stage": "tests_fail",
                       "blocked_reason": "current_block", "resume_kind": "rework",
                       "waiting_for": "current_wait", "waiting_on": "current_wait"}
        (self.evidence / "receipt.json").write_text(json.dumps({
            "task_id": "demo", "run_id": "run-current", "episode": 2,
            "state": "stuck", **stop_fields,
        }), encoding="utf-8")
        result = aurora_view.collect_state(self.repo)["tasks"][0]
        report = aurora_view.report_data(self.repo, "demo")
        self.assertFalse(result["evidence_stale"])
        self.assertFalse(report["evidence_stale"])
        for data in (result, report):
            for field, value in stop_fields.items():
                self.assertEqual(data[field], value, field)
        for rendered in (aurora_view.render_report(self.repo, "demo"),
                         aurora_view.render_report_html(self.repo, "demo")):
            self.assertIn("current_reason", rendered)

    def test_auto_open_reuses_repo_without_opening_again(self):
        out = io.StringIO()
        # 2026-12-02 改口径：临时仓（本测试的 self.repo 就在 tempdir 下）走 8890 段，
        # ⛔ 不再固定 8870——固定口只归正本仓，短命页不与人收藏的地址争。
        # 所以期望值要跟 `preferred_port_for()` 现算，⛔ 写死 PORT_RANGE.start。
        expect_port, _ = aurora_view.preferred_port_for(self.repo, None)
        with patch.dict(os.environ, {"AURORA_VIEW": ""}, clear=False), \
                patch.object(aurora_view, "_probe_view", return_value={"repo": str(self.repo)}), \
                patch.object(aurora_view.webbrowser, "open", return_value=True) as opened, \
                patch.object(aurora_view.sys, "stdout", out):
            url = aurora_view.ensure_view(self.repo, "demo")
        self.assertEqual(url, "http://127.0.0.1:%d/?task=demo" % expect_port)
        self.assertIn("本机：http://127.0.0.1:%d/?task=demo" % expect_port,
                      out.getvalue().splitlines())
        opened.assert_not_called()

    def test_json_stream_keeps_links_out_of_stdout(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(aurora_view, "_lan_ip", return_value="127.0.0.1"), \
                patch.object(aurora_view.sys, "stdout", out), \
                patch.object(aurora_view.sys, "stderr", err):
            aurora_view.print_view_links(8870, "demo", bind_host="127.0.0.1", stream=err)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("本机：http://127.0.0.1:8870/?task=demo", err.getvalue().splitlines())

    def test_startup_probe_uses_lightweight_health(self):
        calls = []
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
        def fake_urlopen(url, timeout):
            calls.append((url, timeout))
            return Response()
        with patch.object(aurora_view, "urlopen", fake_urlopen), \
                patch.object(aurora_view.json, "load", return_value={"ok": True, "repo": str(self.repo)}):
            self.assertEqual(aurora_view._probe_view(self.repo, 8870)["repo"], str(self.repo))
        self.assertEqual(calls, [("http://127.0.0.1:8870/api/health", 2.0)])
        self.assertIn('u.path == "/api/health"', Path(aurora_view.__file__).read_text())

    def test_run_links_are_standalone_and_clickable(self):
        """本机／局域网／固定名各占一行，URL 后不接说明文字。"""
        out = io.StringIO()
        with patch.object(aurora_view, "_lan_ip", return_value="192.168.1.9"), \
                patch.object(aurora_view, "_local_hostname", return_value="studio.local"):
            aurora_view.print_view_links(8870, "demo", reused=True, stream=out)
        lines = out.getvalue().splitlines()
        self.assertIn("本机：http://127.0.0.1:8870/?task=demo", lines)
        self.assertIn("局域网：http://192.168.1.9:8870/?task=demo", lines)
        self.assertIn("固定名：http://studio.local:8870/?task=demo", lines)
        self.assertTrue(any("未新开标签页" in line for line in lines))
        for line in lines:
            if "http://" in line:
                self.assertNotIn("（", line)

    def test_local_only_does_not_print_fake_lan_or_mdns(self):
        out = io.StringIO()
        with patch.object(aurora_view, "_local_hostname") as hostname:
            aurora_view.print_view_links(8870, "demo", bind_host="127.0.0.1", stream=out)
        self.assertIn("本机：http://127.0.0.1:8870/?task=demo", out.getvalue().splitlines())
        self.assertNotIn("局域网：", out.getvalue())
        hostname.assert_not_called()

    def test_lan_address_is_used_when_bound_to_any(self):
        """绑 0.0.0.0 ⇒ 给人看的是局域网地址；探活与本机打开仍走 127.0.0.1。

        为什么要这两句：地址只印一只，印错就点不开；把两只塞同一行，
        宿主界面又会只认第一只。所以「对外地址」与「本机地址」必须分开算。
        """
        with patch.object(aurora_view, "_lan_ip", return_value="192.168.1.9"):
            lan, local = aurora_view._urls(8765, "demo", "0.0.0.0")
        self.assertEqual(lan, "http://192.168.1.9:8765/?task=demo")
        self.assertEqual(local, "http://127.0.0.1:8765/?task=demo")
        with patch.object(aurora_view, "_lan_ip", return_value="192.168.1.9"):
            self.assertEqual(aurora_view._display_host("127.0.0.1"), "127.0.0.1")

    def test_view_binds_all_interfaces_by_default(self):
        """不传 --host 时绑 0.0.0.0（局域网可访问）；AURORA_VIEW_HOST 可改回本机。"""
        with patch.dict(os.environ, {"AURORA_VIEW_HOST": ""}, clear=False), \
                patch.object(aurora_view.sys, "argv", ["aurora_view.py"]), \
                patch.object(aurora_view, "ThreadingHTTPServer") as srv, \
                patch.object(aurora_view, "_is_scratch_repo", return_value=False), \
                patch.object(aurora_view, "find_repo", return_value=self.repo):
            # main() 正常进入 serve_forever；测试只验绑定参数，⛔ 不能在 8870 真起服务，
            # 否则后续端口用例会被这只真实进程污染。
            srv.return_value.serve_forever.side_effect = KeyboardInterrupt
            aurora_view.main()
            self.assertEqual(srv.call_args[0][0][0], "0.0.0.0")
            srv.return_value.serve_forever.assert_called_once_with()

    def test_scratch_repo_binds_loopback_only(self):
        """临时仓的页只给自己看（2026-12-04 补）：绑 0.0.0.0 会和一个 *:8890 的实例抢口，
        127.0.0.1 那只被悄悄盖住。判据是仓根在系统临时目录下，⛔ 不靠端口猜。"""
        with patch.dict(os.environ, {"AURORA_VIEW_HOST": ""}, clear=False), \
                patch.object(aurora_view.sys, "argv", ["aurora_view.py"]), \
                patch.object(aurora_view, "ThreadingHTTPServer") as srv, \
                patch.object(aurora_view, "_is_scratch_repo", return_value=True), \
                patch.object(aurora_view, "find_repo", return_value=self.repo):
            srv.return_value.serve_forever.side_effect = KeyboardInterrupt
            aurora_view.main()
            self.assertEqual(srv.call_args[0][0][0], "127.0.0.1")

    def test_explicit_disable_does_not_open_or_start(self):
        with patch.dict(os.environ, {"AURORA_VIEW": "0"}), \
                patch.object(aurora_view.webbrowser, "open") as opened, \
                patch.object(aurora_view.subprocess, "Popen") as spawned:
            self.assertIsNone(aurora_view.ensure_view(self.repo, "demo"))
        opened.assert_not_called()
        spawned.assert_not_called()


class ViewLifecycleTest(unittest.TestCase):
    def test_view_process_matches_only_direct_python_script(self):
        commands = [
            (101, "/Library/Frameworks/Python.framework/Versions/3.10/Resources/Python.app/Contents/MacOS/Python "
                  "/fixture/aurora_view.py --repo /fixture"),
            (102, "/opt/python3.12 /fixture/aurora_view.py --repo /fixture"),
            (103, '"/opt/Python Env/python3" "/fixture with spaces/aurora_view.py" --repo "/fixture with spaces"'),
            (104, "/bin/grep aurora_view.py"),
            (105, "/bin/zsh -c python3 /fixture/aurora_view.py"),
            (106, "/opt/python3 /fixture/other.py /fixture/aurora_view.py"),
            (107, "/opt/python3 /fixture/not_aurora_view.py"),
            (108, "/opt/python-tool /fixture/aurora_view.py"),
            (109, "/opt/python3 /fixture/aurora_view.py/"),
            (110, '"/opt/Python /nested/O\'Brien/python3" "/fixture with spaces/aurora_view.py" --repo /fixture'),
        ]
        snapshot = subprocess.CompletedProcess(
            ["ps"], 0, stdout="\n".join(f"{pid} {command}" for pid, command in commands),
        )
        with patch.object(aurora_view.subprocess, "run", return_value=snapshot):
            self.assertEqual(aurora_view._view_pids(), [
                (101, "/fixture", commands[0][1]),
                (102, "/fixture", commands[1][1]),
                (103, "/fixture with spaces", commands[2][1]),
                (110, "/fixture", commands[9][1]),
            ])

    def test_darwin_view_process_uses_pid_for_ambiguous_absolute_paths(self):
        executable = "/opt/python environment/bin/python3"
        viewer = f"{executable} /fixture/aurora_view.py --repo /fixture"
        cases = [
            (viewer, executable, "/fixture"),
            (f"/bin/zsh -c {viewer}", "/bin/zsh", None),
            (f"{executable} /fixture/helper.py /fixture/aurora_view.py", executable, None),
            (viewer, "/opt/Other Interpreter/python3", None),
        ]
        for directory in ("/tmp/O'Brien", '/tmp/double"quote', r"/tmp/literal\backslash"):
            python_path = f"{directory}/python3"
            script_path = f"{directory}/aurora_view.py"
            cases.extend([
                (f"{python_path} /fixture/aurora_view.py --repo /fixture", python_path, "/fixture"),
                (f"/opt/python3 {script_path} --repo /fixture", "/opt/python3", "/fixture"),
                (f"/opt/python3 {script_path} --repo {directory}", "/opt/python3", directory),
                (f"/opt/python3 {directory}/helper.py {script_path}", "/opt/python3", None),
            ])

        def process_snapshot(args, **kwargs):
            if "-p" in args:
                output = cases[int(args[args.index("-p") + 1]) - 201][1]
            else:
                output = "\n".join(f"{pid} {command}" for pid, (command, _, _) in enumerate(cases, 201))
            return subprocess.CompletedProcess(args, 0, stdout=output)

        with (patch.object(aurora_view.sys, "platform", "darwin"),
              patch.object(aurora_view.subprocess, "run", side_effect=process_snapshot)):
            self.assertEqual(aurora_view._view_pids(), [
                (pid, repo, command) for pid, (command, _, repo) in enumerate(cases, 201)
                if repo is not None
            ])

    def test_linux_view_process_reads_actual_script_after_spaced_interpreter(self):
        executable = "/opt/Spaced Interpreter/python3"
        command = f"{executable} /fixture/aurora_view.py --repo /fixture"
        fields = f"{executable}\0/fixture/aurora_view.py\0--repo\0/fixture\0".encode()
        with (patch.object(aurora_view.sys, "platform", "linux"),
              patch.object(Path, "open", return_value=io.BytesIO(fields))):
            self.assertTrue(aurora_view._view_script_matches(301, command))
        other_script = fields.replace(b"/fixture/aurora_view.py", b"/fixture/helper.py")
        with (patch.object(aurora_view.sys, "platform", "linux"),
              patch.object(Path, "open", return_value=io.BytesIO(other_script))):
            self.assertFalse(aurora_view._view_script_matches(301, command))

    def test_view_command_survives_launcher_exit(self):
        with tempfile.TemporaryDirectory(prefix="aurora-view-lifecycle-") as tmp:
            repo = Path(tmp)
            (repo / ".aurora").mkdir()
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            aurora = Path(aurora_view.__file__).with_name("aurora.py")
            base = [sys.executable, str(aurora), "--repo", str(repo), "view"]
            env = dict(os.environ)
            env["AURORA_VIEW"] = "1"
            launched = subprocess.run(
                [*base, "--task", "demo", "--port", str(port), "--host", "127.0.0.1", "--no-browser"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, timeout=25,
            )
            self.assertEqual(launched.returncode, 0, launched.stderr)
            pid = None
            try:
                with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
                    health = json.loads(response.read())
                self.assertTrue(health["ok"])
                self.assertEqual(health["repo"], str(repo.resolve()))
                with urlopen(f"http://127.0.0.1:{port}/?task=demo", timeout=3) as response:
                    self.assertEqual(response.status, 200)
                matches = [candidate for candidate, candidate_repo, command in aurora_view._view_pids()
                           if candidate_repo and Path(candidate_repo).resolve() == repo.resolve()
                           and f"--port {port}" in command]
                self.assertEqual(len(matches), 1)
                pid = matches[0]
                parent = subprocess.run(
                    ["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=3,
                )
                self.assertEqual(parent.stdout.strip(), "1")
                self.assertEqual(os.getsid(pid), pid)
            finally:
                subprocess.run(
                    [*base, "--stop", "--port", str(port)], stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, env=env, timeout=10,
                )
            if pid is not None:
                self.assertFalse(any(candidate == pid for candidate, _, _ in aurora_view._view_pids()))


class ViewReaperTest(unittest.TestCase):
    """残留查看器回收：只动「仓已不在」或「仓在临时目录」的，别人正在看的真仓一律不碰。"""

    def test_port_pool_is_twenty_ports_from_8870(self):
        # 2026-11-27 挪段：8765–8784 与别的 skill 的自检预览页撞车，详见 aurora_view.PORT_RANGE 注释
        self.assertEqual(aurora_view.PORT_RANGE.start, 8870)
        self.assertEqual(len(aurora_view.PORT_RANGE), 20)

    def test_reap_kills_only_gone_or_temp_repos(self):
        repo = Path(tempfile.mkdtemp(prefix="aurora-view-test-keep-"))
        gone = "/tmp/aurora-selftest-gone/repo"
        temp_view = str(repo / "child")
        # 用本仓真实根当「别人的真仓」样本，⛔ 不写死某台机器的家目录
        real_view = str(Path(__file__).resolve().parents[3])
        procs = [
            (101, "aurora_view.py --repo " + gone + " --port 8766", gone),
            (102, "aurora_view.py --repo /tmp/aurora-selftest-x/repo --port 8767", "/tmp/aurora-selftest-x/repo"),
            (103, "aurora_view.py --repo " + real_view + " --port 8765", real_view),
            (104, "aurora_view.py --repo " + str(repo) + " --port 8768", str(repo)),
        ]
        with patch.object(aurora_view, "_view_pids", return_value=[(p, r, c) for p, c, r in procs]), \
                patch.object(aurora_view.os, "kill") as kill, \
                patch.object(aurora_view.time, "sleep"):
            killed = aurora_view.reap_stale_views(str(repo))
        self.assertIn(101, killed)   # 仓已不在磁盘
        self.assertIn(102, killed)   # 仓在系统临时目录但在 keep 之外
        self.assertNotIn(103, killed)  # 别人正在看的真仓
        self.assertNotIn(104, killed)  # 本次要用的仓
        self.assertEqual(kill.call_count, 4)  # 2 只 × (SIGTERM + SIGKILL)

    def test_all_ports_busy_raises_with_hint(self):
        with tempfile.TemporaryDirectory(prefix="aurora-view-test-") as tmp:
            with patch.dict(os.environ, {"AURORA_VIEW": ""}, clear=False), \
                    patch.object(aurora_view, "_probe_view", return_value=None), \
                    patch.object(aurora_view, "_port_listening", return_value=True), \
                    patch.object(aurora_view, "reap_stale_views", return_value=[]), \
                    patch.object(aurora_view.webbrowser, "open") as opened:
                with self.assertRaises(RuntimeError) as caught:
                    aurora_view.ensure_view(tmp)
        self.assertIn("已被其他仓库或程序占用", str(caught.exception))
        self.assertIn("不自动换端口", str(caught.exception))
        opened.assert_not_called()


    def test_tab_rail_is_navigation_not_card_child(self):
        """航次切换必须是导航层（1.30.12）：role=tablist 站在航卡外面，⛔ 不再蜷在 #head 里当字段。"""
        html = aurora_view.HTML
        self.assertIn('role="tablist"', html)
        self.assertIn('aria-selected', html)
        self.assertIn('aria-controls', html)
        self.assertNotIn('id="tasks"', html)          # 旧容器必须消失，否则等于又缩回卡里
        self.assertNotIn('.tasks-more', html)          # ⛔ 不再用「更多 ▾」把入口藏进二级菜单
        self.assertLess(html.index('id="tabrail"'), html.index('id="head"'))
        self.assertIn('scroll-snap-type:x proximity', html)
        self.assertIn("ArrowRight", html)

    def test_narrow_screen_pins_backdrop_instead_of_scaling(self):
        """窄屏（1.30.12）：背景与水面钉在视口，⛔ 整页 transform:scale，⛔ 位图随页面高度拉伸。"""
        html = aurora_view.HTML
        self.assertIn('@media (max-width:959px), (max-height:619px)', html)  # 1.30.21：宽或矮都算窄
        self.assertIn('#still,#live{position:fixed', html)
        self.assertIn('#stage{position:static;width:100%', html)
        # 窄屏那一段里⛔ 不许出现任何 transform（整体缩放的另一种写法都算违规）
        start = html.index('@media (max-width:959px), (max-height:619px){')
        depth = 0
        for i in range(start, len(html)):
            if html[i] == '{':
                depth += 1
            elif html[i] == '}':
                depth -= 1
                if depth == 0:
                    block = html[start:i]
                    break
        self.assertNotIn('transform', block)
        # 动效按视口封顶，且不写 localStorage（不是「这台机器跑不动」，是「这块屏不需要」）
        self.assertIn('function capTier', html)
        self.assertIn('capTier', html)

    def test_backdrop_survives_unreadable_floor_asset(self):
        """底图读不出来（云盘占位文件）时背景不许整片消失（1.30.13）：
        #still 自带兜底色、shader 有 onerror 兜底纹理、服务端读失败不许把连接打断。"""
        html = aurora_view.HTML
        self.assertIn("url('/assets/floor.jpg') center/contain no-repeat", html)
        self.assertIn('#still{background:var(', html)       # 底色先铺（取自位图的边缘色），图来不来都不留黑
        self.assertIn('img.onerror', html)                   # 加载失败也要走一套上屏流程
        self.assertIn('function fallbackFloor', html)
        # ⛔ 不许只在 onload 里 resize/start：那就是「素材缺＝背景静默消失」的原始写法
        self.assertNotIn("img.onload=function(){gl.bindTexture", html)
        src = Path(aurora_view.__file__).read_text(encoding="utf-8")
        floor_branch = src[src.index('u.path == "/assets/floor.jpg"'):]
        self.assertIn("except OSError", floor_branch[:400])  # EDEADLK 走 404，不抛栈

    def test_default_floor_is_bundled_not_cloud(self):
        """底图必须内化在技能里（1.30.13）：默认素材路径⛔ 指向云盘或家目录，且文件确实在仓内。"""
        floor = Path(aurora_view.DEFAULT_FLOOR)
        self.assertTrue(floor.is_file(), f"内置底图缺失：{floor}")
        self.assertIn(aurora_view.SKILL_ROOT.resolve(), floor.resolve().parents)
        self.assertNotIn("CloudStorage", str(floor))
        self.assertGreater(floor.stat().st_size, 20_000)  # 太小说明存成了占位／缩略图

    def test_floor_bitmap_keeps_aspect_and_bleeds_into_edge_color(self):
        """位图不许拉伸（1.30.13）：1:1 位图按原比例落在最短边那一格，出界用从位图取的四边主色渐变补。"""
        html = aurora_view.HTML
        self.assertIn("center/contain no-repeat", html)         # 海报层不 cover：cover 就是拉伸
        self.assertIn("url('/assets/floor.jpg')", html)
        self.assertIn("--floor-edge", html)                      # 补色由位图自己取，⛔ 手写死 hex
        for name in ("uEdgeT", "uEdgeB", "uEdgeL", "uEdgeR"):
            self.assertIn(name, html)
        self.assertIn("function edgeTint", html)
        self.assertIn("smoothstep(-0.36,0.02,sEdge)", html)    # 过渡带压进位图内侧（1.30.18）
        self.assertNotIn("texture2D(uFloor,uv).rgb", html)        # 旧写法：出界靠 CLAMP 拉丝＝拉伸观感

    def test_mobile_targets_and_boot_state(self):
        """浮龟评审的 P1（1.30.14）：触控目标 44px、字号 12px 起、底部避安全区、首帧不许喊空仓。"""
        html = aurora_view.HTML
        self.assertIn('min-height:44px', html)                       # 窄屏标签触控高度
        self.assertIn('font-size:max(12.5px,.86em)', html)
        self.assertIn('font-size:max(12px,.8em)', html)               # 桌面标签字号不再被 em 缩到 9.9px
        self.assertIn('env(safe-area-inset-bottom)', html)            # 错误条不压手势条
        self.assertIn('正在读取 .aurora', html)                       # 首帧加载态
        self.assertIn("S.boot=1", html)                               # 首次取数成功才允许说「空仓」
        self.assertIn('(l[0]+r[0])/2', html)                          # 左右边色并成一个，宽屏两侧不再一深一浅
        self.assertIn('deepCol', html)                                # 补色区向外沉到四边均色（1.30.16）


    def test_pinch_zoom_does_not_resize_stage(self):
        """1.30.46（2026-12-02）：移动端双指放大不许改舞台高度、不许重排背景位图。

        用户报「放大后画面闪跳、容器闪缩、右上角露黑」。根因是判据：pinch 时
        visualViewport.height = 布局高度 ÷ scale，一放大就掉出 150px 的「工具栏伸缩」窗口，
        被当成真尺寸变化，--stage-h 与 canvas 位图跟着重写。修法是加一条 scale 判据，
        三处（舞台高度、canvas 重排、pan 守卫）都让路。这条只锁住「别把让路删掉」。"""
        html = aurora_view.HTML
        self.assertIn("function zooming()", html)
        self.assertIn("if(vv&&vv.scale>1.005)return true;", html)
        self.assertIn("_pinchHold=performance.now()+500", html)   # 收手后留 500ms 等 scale 归位
        self.assertIn("if(zooming())return;", html)              # 舞台 set 与 resizeSettled 各一处
        self.assertEqual(html.count("if(zooming())return;"), 2)
        self.assertIn("if(coarse&&zooming())return true;", html)  # pan 守卫：缩放中也不写 last
        self.assertIn("if(!zooming())stageSet()", html)           # 收手后补一拍

    def test_crt_toggle_highlight_follows_the_circle(self):
        """1.30.48（2026-12-03）：按钮缩到接近圆形时，顶部高光不许再是一块横条。

        用户报「胶囊缩成圆时，顶部高光还是一条横贯的片，两端顶到肩上，像扣了块盖板」，
        并给了 Aqua 玻璃钮做参照。修法是让高光面比钮大、上探出界，由 overflow 裁出上弧，
        宽度交给圆的曲率决定。这条锁住三件事：裁圆在、弧光在、旧的定宽胶囊不许回来。"""
        html = aurora_view.HTML
        self.assertRegex(html, r'#crt-toggle\{[^}]*overflow:hidden')   # 高光顶部靠裁切走弧
        self.assertIn('top:-20%;height:58%;border-radius:50%', html)    # 圆形面，上探出界
        self.assertIn('radial-gradient(ellipse 30% 26% at 50% 30%,rgba(255,255,255,.92)', html)  # 核
        self.assertIn('radial-gradient(ellipse 58% 46% at 50% 34%,rgba(255,255,255,.40)', html)  # 晕
        # ⛔ 旧横条不许回来。只查这颗钮自己的规则段：#banner 的待命胶囊仍是宽条、那条高光是对的。
        i = html.index('#crt-toggle[aria-pressed="false"]::before{')
        seg = html[i:i + 800]
        self.assertNotIn('linear-gradient(180deg', seg[seg.index('{') + 1:seg.index('pointer-events')])

    def test_dots_reading_appears_once(self):
        """1.30.47（2026-12-03）：同一行读数只说一次。

        用户报「验收票 ▣▣□ 2 / 3」里那个 span 与前面的方块是同一件事。判据不是删，
        而是「方块画得出就由方块说，画不出（total>10）才由数字说」：.cnt 不再 margin-left:auto
        推到行尾，bar()/dotsHTML() 也不再在行尾追加数字。⛔ 删掉数字会让 >10 的卡没有读数。"""
        html = aurora_view.HTML
        self.assertNotIn('.dots .cnt{margin-left:auto', html)                            # 数字不再被推到行尾
        self.assertIn("else body='<span class=\"cnt\">'+u+' / '+t+'</span>';", html)     # >10 才由数字说
        self.assertIn("if(max>10)body='<span class=\"cnt\">'+d.used+' / '+max+'</span>';", html)
        self.assertNotIn("+body+(t?'<span class=\"cnt\">'", html)                        # 行尾复述已删
        self.assertNotIn("+body+pad+(max?'<span class=\"cnt\">'", html)

    def test_ultrawide_side_panel_is_capped(self):
        """1.30.15：2560 下侧栏原本按 34% 长到 870px、卡内一半是空，改 clamp 封顶 460px。"""
        html = aurora_view.HTML
        self.assertIn('clamp(300px,26vw,460px)', html)
        self.assertNotIn('minmax(230px,34%)', html)


    def test_blank_area_is_flat_color_gradient(self):
        """1.30.16：位图以外只许纯色渐变——边界按未形变的 p 判、空白区回落到 edgeCol，⛔ 不叠焦散/噪声。"""
        html = aurora_view.HTML
        self.assertIn('float sx=max(abs(p.x)-2.0,0.0)', html)   # 边界不吃水波位移
        self.assertIn('vec3 deepCol=', html)                     # 四边均色的深档
        self.assertIn('float blank=smoothstep(', html)           # 空白区整体回落
        self.assertIn('col=mix(col,flatCol,blank)', html)
        self.assertIn('1.0-smoothstep(0.0,0.05,out_)', html)     # 噪声只留在位图内
        self.assertIn('min-height:clamp(200px,30vh,340px)', html)  # 窄屏日志卡不再空出 44vh


    def test_laptop_keeps_two_columns_and_cards_never_squeeze(self):
        """1.30.19/1.30.20：1280–1512 的正常笔记本留在两栏；侧栏卡片不许被 flex 压扁；跑完的航次标签压后。"""
        html = aurora_view.HTML
        self.assertIn('max-width:959px', html)           # 1.30.20：门槛退回 960，正常笔记本仍吃两栏
        self.assertNotIn('max-width:1599px', html)
        self.assertIn('#side>*{flex:0 0 auto}', html)    # 卡片先不缩，宁可侧栏自己滚
        self.assertIn('function tabRank', html)          # 标签排序
        self.assertIn("if(st==='committed'||st==='cancelled')return 4", html)

    def test_short_wide_window_stacks_instead_of_squeezing(self):
        """1.30.21：「宽而矮」的窗口（1064×420 那类）也算窄屏。
        ⛔ 只看宽度会把这种窗口放进四行栅格，日志卡与侧栏各剩两百来像素，正文挤成一团。"""
        html = aurora_view.HTML
        self.assertIn('@media (max-width:959px), (max-height:619px)', html)
        self.assertIn("@media (max-width:959px), (max-height:619px){\n  html,body{height:auto}", html)
        # 动效封顶同样要看高度：矮窗口的 canvas 再开满档只是白烧显卡
        self.assertIn("(w<960||h<620)?'still'", html)

    def test_page_reloads_itself_when_server_build_changes(self):
        """1.30.22：改完 CSS 只重启服务，已开着的标签页⛔ 不许一直停在旧文档上（「看着没生效」的真因）。
        页面每 10s 拿 /api/ver 的构建指纹对表，不一致就自载；指纹由服务端按 HTML 现算，⛔ 写死。"""
        html = aurora_view.HTML
        src = Path(aurora_view.__file__).read_text(encoding="utf-8")
        self.assertIn("var BUILD='__BUILD__'", html)               # 占位符原样下发，由服务端替换
        self.assertIn('self._send(200, HTML.replace("__BUILD__", BUILD)', src)
        self.assertIn('elif u.path == "/api/ver":', src)
        self.assertIn("BUILD = hashlib.sha1(HTML.encode", src)      # 指纹现算，不写死
        self.assertIn("d.build!==BUILD", html)
        self.assertIn("location.reload()", html)
        # 探针只在带参数时出现：⛔ 常驻读数进生产界面
        self.assertIn("if(!/[?&]probe/.test(location.search))return;", html)
        self.assertIn("display==='flex'", html)                     # 读 display 判单列，⛔ 读 gridTemplateColumns

    def test_stage_fills_viewport_without_ancestor_height_chain(self):
        """1.30.23：舞台⛔ 靠 `height:100%` 挂 body 的 grid auto 行来撑高。
        ego lite 实测同一份码里 #stage 只有 395px（视口 791），下半屏整片黑；桌面 Chrome 却撑满。
        钉成 position:fixed，直接对 视口 结算，与祖先盒模型无关。"""
        html = aurora_view.HTML
        self.assertIn('#stage{position:fixed;inset:0;width:100%;height:100%;aspect-ratio:auto;overflow:hidden;background:#2a6f86;', html)
        self.assertNotIn('#stage{position:relative;width:100%;height:100%', html)
        # 窄屏分支仍要把它改回文档流，否则整页不能滚
        self.assertIn('#stage{position:static;width:100%', html)

    def test_fx_downgrade_is_not_a_ratchet(self):
        """1.30.24：降档记录⛔ 永不过期。一次卡顿（后台标签被节流、舞台塌成半屏）会把「关」写进
        localStorage 永久钉住，用户看到的是「动效暂停了」。记录改为「档位|时间戳」，只认 10 分钟内的，
        裸字符串一概不认；判据也只在有焦点、可见时生效；降过档还会定期试着升回来。"""
        html = aurora_view.HTML
        self.assertIn("var FXKEY='aurora.fx.v1',FXTTL=600000", html)
        self.assertIn("localStorage.setItem(FXKEY,t+'|'+Date.now())", html)
        self.assertIn("if(p.length!==2)return ''", html)          # 旧裸格式不认，自愈
        self.assertIn("Date.now()-ts>FXTTL", html)
        # 后台/失焦标签的帧间隔不许当降档依据
        self.assertIn("document.hidden||!document.hasFocus()", html)
        self.assertIn("if(raw>200)", html)
        # 回档探针：降过档要能升回来
        self.assertIn("if(performance.now()-lastDemote<180000)return;", html)
        self.assertIn("setTier(tier==='still'?'half':'full')", html)
        # ⛔ 不许再出现「裸字符串写回」的老写法
        self.assertNotIn("localStorage.setItem(FXKEY,t);", html)

    def test_voice_bar_hides_all_but_two_lines_until_expanded(self):
        """气象栏默认只露船位与星位（1.30.25）：⛔ 不是删句——.open 展开全显，入口看得见。"""
        html = aurora_view.HTML
        self.assertIn("#voice .vline{display:none}", html)
        self.assertIn("#voice.open .vline{display:flex}", html)
        self.assertIn("#voice .vline:first-child,#voice .vline:nth-child(2){display:flex}", html)
        self.assertIn("#voice .vline .a{display:none}", html)       # 锚点默认隐
        self.assertIn("#voice.open .vline .a{display:inline}", html)
        self.assertIn("el.setAttribute('aria-expanded'", html)      # 键盘／读屏可达
        self.assertIn('<button id="wx" aria-expanded="false"', html)      # 1.30.33：开关进卡头，⛔ 不寄生于星位行尾
        self.assertNotIn("className='vg'", html)
        self.assertNotIn("#voice .vg{", html)
        self.assertIn("$('logmode').querySelector('button[data-m]')", html)  # 卡头两枚按钮：手记切换 ⛔ 认错「气象」
        self.assertNotIn("#still,#live{filter:brightness(.60)", html)      # 底图压暗 .60 过暗（用户 1.30.33 反馈）

    def test_notices_merge_same_prefix_into_one(self):
        """同前缀告警并一条（1.30.25）：⛔ 不是把 info 藏掉——其余正文进 .ds 与 title。"""
        html = aurora_view.HTML
        self.assertIn("var key=n.title.split(' · ')[0];", html)
        self.assertIn("merged[bucket[key]].more.push(n.title+'：'+n.desc)", html)
        self.assertIn("n.more.join(' ｜ ')", html)

    def test_notices_realign_after_breakpoint_changes(self):
        """桌面↔移动端切换后，横幅要么回流内，要么重新贴齐日志下缘。"""
        html = aurora_view.HTML
        self.assertIn("var noticeCompact=matchMedia('(max-width:959px), (max-height:619px)');", html)
        self.assertIn("el.style.removeProperty('right');el.style.removeProperty('bottom');el.style.removeProperty('max-height');return;", html)
        self.assertIn("noticeCompact.addEventListener('change',queueAlignNotices)", html)

    def test_condition_chips_are_one_line_without_toggle_or_symbol(self):
        """航况芯片一行读数（1.30.26）：色块表三态、名表对象。
        ⛔ 不叠 ✓ 字符（重复编码）；⛔ 不做展开（展开态零信息增益）。"""
        html = aurora_view.HTML
        self.assertIn(".cond-body{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))", html)  # 九项一个三列网格
        self.assertIn('<span class="cl">\'+lab+\'</span>', html)   # 名后不再跟符号
        self.assertNotIn("' '+sym+", html)
        self.assertNotIn("#evid.expanded", html)
        self.assertNotIn(".sec::after", html)                       # 卡头不再是按钮
        self.assertNotIn("$('cond-title').onclick", html)

    def test_crew_is_one_seat_one_line(self):
        """船员一席一行（1.30.25）：职责／备注／探活句进 title，⛔ 不常驻三行。"""
        html = aurora_view.HTML
        self.assertIn(".crew .seat{display:grid;grid-template-columns:auto 1fr auto", html)
        self.assertIn('" title="\'+esc(full||', html)         # 职责/备注/探活句整段进 title（含未选角兜底）

    def test_log_header_has_one_toggle_and_shows_drafts_in_keeper_mode(self):
        """日志卡头一枚切换（1.30.25）；撰稿行在手记态照常出、只留最近 6 条（1.32.x 教师令 2026-11-30）。"""
        html = aurora_view.HTML
        self.assertEqual(html.count('<button data-m='), 1)         # 双按钮收成一枚
        # 1.30.25 曾整行隐掉旁白，实测「维护员自己的话」几乎见不到 ⇒ 改为可见但限量。
        self.assertIn("body:not(.log-raw) #stream .ln.draft{display:block", html)
        self.assertNotIn("body:not(.log-raw) #stream .ln.draft{display:none}", html)
        self.assertIn("drafts.length-6", html)                      # 只留最近 6 条
        self.assertIn("document.body.classList.toggle('log-raw',raw)", html)

    def test_dots_row_is_never_clipped(self):
        """航迹行独占一行且 ⛔ 不裁——读数件被 overflow 切掉等于说谎。"""
        html = aurora_view.HTML
        self.assertIn(".dots{display:flex;align-items:center;gap:.32em;flex-wrap:nowrap;margin-top:.15em;min-width:0;flex:0 0 100%}", html)
        self.assertNotIn("flex-wrap:nowrap;margin-top:.15em;min-width:0;overflow:hidden}", html)


    def test_strip_is_single_line_without_clock(self):
        """执航胶囊不显示时钟；身份段可收，耗时保留，整条强制单行。"""
        html = aurora_view.HTML
        self.assertNotIn('id="clock"', html)
        self.assertIn('id="elapsed-pill"', html)
        self.assertIn('<b id="elapsed">0s</b>', html)
        # 2026-12-01 用户令：耗时不是重点，从顶栏胶囊挪进「航况」标题行靠右，排版照「航道」那行
        self.assertIn('<div class="cond-head">', html)
        self.assertIn(".lane-head,.cond-head{display:flex;align-items:baseline;justify-content:space-between", html)
        self.assertIn('<div id="elapsed-pill" title="ledger.jsonl 已记录的外部命令执行耗时', html)
        self.assertNotIn('<div id="elapsed-pill" class="card"', html)      # ⛔ 不再是顶栏那张小卡
        self.assertNotIn("#elapsed-pill{flex:0 0 auto;align-self:stretch", html)
        self.assertIn('<div id="strip" class="card">', html)
        self.assertIn("#strip .seg.ident{flex:0 1 auto;min-width:0;cursor:pointer;border-radius:999px}", html)
        self.assertIn("flex-wrap:nowrap;white-space:nowrap", html)
        strip_rule = next(l for l in html.splitlines() if l.startswith("#strip{") and "border-radius:999px" in l)
        self.assertIn("flex-wrap:nowrap", strip_rule)                       # 执航条永远一行
        self.assertIn("min-width:0", strip_rule)                            # 窄屏可让位给荧屏钮

    def test_report_and_coordination_open_in_page_dialog(self):
        """报告与协调视图共用页内 <dialog>＋iframe；Esc／×／遮罩可关，关即清空。"""
        html = aurora_view.HTML
        self.assertIn("<dialog id=\"report\"", html)
        self.assertIn("<iframe id=\"rp-frame\"", html)
        self.assertIn("function openFrame(title,url,md,trigger)", html)
        self.assertIn("window.openReport=function()", html)
        self.assertIn("$('banner').addEventListener('click',function(){window.openReport();})", html)
        self.assertIn("$('coord-open').addEventListener('click',function(){window.openCoordination();})", html)
        self.assertIn("window.openCoordination=function(){openFrame('协调视图','/coordination',null,$('coord-open'));};", html)
        self.assertNotIn("window.open('/report/'+encodeURIComponent(S.sel),'_blank','noopener');\n});", html.split("window.openReport=function()")[0])
        self.assertIn("if(typeof d.showModal!=='function'){window.open(url,'_blank','noopener');return;}", html)
        self.assertIn("d.addEventListener('close',function(){f.src='about:blank'", html)
        self.assertIn("f.title=title+'内容';f.src=url+(url.indexOf('?')>=0?'&':'?')+'embed=1';", html)
        self.assertIn("d.dataset.kind=url.indexOf('/coordination')===0?'coordination':'report';", html)
        self.assertIn("body.embedded header{display:none}", __import__('coordination_view').HTML)
        self.assertIn("#report[data-kind=\"coordination\"] .rp-links a{display:none}", html)

    def test_report_shows_task_content(self):
        """航次报告要把任务／验收提炼成要点（用户令 2026-11-28）：
        ⛔ 不照搬长段；md 与 HTML 共用同一份提炼；执航胶囊⛔ 不用状态色块。"""
        import json as _json
        import tempfile as _tempfile
        from pathlib import Path as _Path
        repo = _Path(_tempfile.mkdtemp())
        directory = repo / ".aurora" / "tasks" / "demo"
        directory.mkdir(parents=True)
        (directory / "task.json").write_text(_json.dumps({
            "id": "demo", "name": "演示", "state": "stuck",
            "description": "把动效机制筛进浮龟：A 组＝机制清单（含细节枚举）；B 组＝出处核对。",
            "acceptance": ["机制清单齐", "每条有出处"],
            "vessel": "东十四 号", "branch": "b", "cost_ceiling": 1.0,
        }), encoding="utf-8")
        html = aurora_view.render_report_html(repo, "demo")
        md = aurora_view.render_report(repo, "demo")
        # 提炼成要点：列表结构 + 每条独立
        self.assertIn('<ul class="pts">', html)
        self.assertIn("把动效机制筛进浮龟", html)
        self.assertIn("A 组＝机制清单", html)
        self.assertIn("B 组＝出处核对", html)
        self.assertIn("机制清单齐", html)
        # 括号里的细节枚举不进要点（提炼而非照搬）
        self.assertNotIn("含细节枚举", html)
        # 每行只能有一个点：全局 li::before 画的是橙色实心圆（width/height/background 都有），
        # 光改 content 不够——必须用更高优先级把整个盒子重置掉，⛔ 否则叠成两个点。
        self.assertIn(".pts li.top::before,.pts li.sub::before", html)
        self.assertIn("background:none;border-radius:0", html)
        self.assertIn("width:auto;height:auto", html)
        # 层级：带编号的条目是子项，缩进一层
        self.assertIn('<li class="sub">A 组＝机制清单</li>', html)
        self.assertIn('<li class="top">把动效机制筛进浮龟</li>', html)
        # 验收没有父项时，第一条就是顶层（⛔ 不让整组都缩进）
        self.assertIn('<li class="top">机制清单齐</li>', html)
        # md 与 HTML 同源（子项多缩两格）
        self.assertIn("  - 把动效机制筛进浮龟", md)
        self.assertIn("    - A 组＝机制清单", md)
        self.assertIn("  - 机制清单齐", md)
        # 执航不用状态色块
        self.assertNotIn("cap hi", html)
        self.assertNotIn(".cap.hi", html)

    def test_report_state_colour_matches_gui(self):
        """报告页的状态配色必须与主 GUI 的 stateClass() 逐字一致。

        实测踩过：报告页漏了 ready_to_commit，它落到默认 run（蓝），
        而主 GUI 是 ready（绿）——同一状态两个颜色，读的人会以为不是一回事。
        """
        import json as _json
        import re as _re
        import tempfile as _tempfile
        from pathlib import Path as _Path

        def gui_state_class(st):
            """主 GUI `stateClass()` 的 Python 对照（JS 源码在 aurora_view.HTML 里）。"""
            if st in ("ready_to_commit", "committed"):
                return "ready"
            if st == "stuck":
                return "stuck"
            if st in ("pending", "cancelled"):
                return "idle"
            return "run"

        # 先把 JS 源码里的映射抄出来核对，防止两边各写一份后漂移
        js = aurora_view.HTML
        self.assertIn("st==='ready_to_commit'||st==='committed'", js)

        repo = _Path(_tempfile.mkdtemp())
        directory = repo / ".aurora" / "tasks" / "demo"
        directory.mkdir(parents=True)
        states = ("pending", "planning", "implementing", "fixing", "testing",
                  "reviewing", "ready_to_commit", "committed", "stuck", "cancelled")
        mismatched = []
        for st in states:
            aurora_view._clear_state_cache()
            (directory / "task.json").write_text(_json.dumps({
                "id": "demo", "name": "x", "state": st,
                "vessel": "v", "branch": "b",
            }), encoding="utf-8")
            html = aurora_view.render_report_html(repo, "demo")
            got = _re.search(r'<body data-state="([^"]+)"', html).group(1)
            if got != gui_state_class(st):
                mismatched.append((st, got, gui_state_class(st)))
        self.assertEqual(mismatched, [], "报告页与主 GUI 的状态配色不一致：%r" % (mismatched,))

    def test_vessel_switch_tracks_full_voyage_within_one_second(self):
        """最新用户令：航次完整滚动不收束，执航结束差必须 <1s。

        执航页数由航次真实起止字符与错峰时间推导，⛔ 不再写死 1–4
        或 30–38 页；短航次可只翻目标页，长航次才增加中间页。
        """
        html = aurora_view.HTML
        self.assertIn("function playFlapWhole(el, text, fromText, voyageDurationMs)", html)
        self.assertIn("var voyageMs=playFlapChars($('voyage'), _yNow, S.lastCode);", html)
        self.assertIn("playFlapWhole($('vessel'), _vNow, S.lastVessel, voyageMs);", html)
        self.assertIn("var steps=(CHARS.indexOf(tgt)-CHARS.indexOf(cur)+CHARS.length)%CHARS.length", html)
        self.assertIn("idx*20+steps*110", html)
        self.assertIn("var maxMid=Math.max(0,Math.floor((voyageMs-250-250)/110))", html)
        self.assertIn("var minMid=Math.max(0,Math.ceil((voyageMs-650-250)/110))", html)
        self.assertIn("var signature=JSON.stringify(pool)", html)
        self.assertIn("if(!state||state.signature!==signature)", html)
        self.assertIn("var n=Math.max(minMid,Math.min(maxMid,parseInt(shuffleBagValues('vessel-page-count',choices),10)||0));", html)
        self.assertNotIn("shuffleBagValues('vessel-page-count',[1,2,3,4])", html)
        self.assertNotIn("shuffleBagValues('vessel-page-count',[30,31,32,33,34,35,36,37,38])", html)
        self.assertIn("航次优先：保持逐格完整滚动", html)
        self.assertIn("return voyageDurationMs;", html)
        self.assertIn("if(fromText!==undefined && String(fromText)===finalText){ return; }", html)   # 早退前已 renderStatic＋钉宽
        self.assertIn("if(typeof effTier==='function' && effTier()==='still'){ return; }", html)

    def test_report_shows_state_once(self):
        """航次报告状态只出现一次（用户令 2026-11-28）：
        标题 badge 已有状态，胶囊里⛔ 不再重复一枚「状态 xxx」。"""
        import json as _json
        import tempfile as _tempfile
        from pathlib import Path as _Path
        repo = _Path(_tempfile.mkdtemp())
        directory = repo / ".aurora" / "tasks" / "demo"
        directory.mkdir(parents=True)
        (directory / "task.json").write_text(_json.dumps({
            "id": "demo", "name": "演示", "state": "stuck",
            "vessel": "东十四 号", "branch": "b", "cost_ceiling": 1.0,
        }), encoding="utf-8")
        html = aurora_view.render_report_html(repo, "demo")
        self.assertEqual(html.count('class="badge"'), 1)
        self.assertNotIn('<span class="k">状态</span>', html)
        self.assertEqual(html.count(">stuck<"), 1)
        self.assertIn('<span class="k">航次号</span>', html)

    def test_tabrail_shows_unfinished_and_folds_finished_voyages(self):
        """航次标签条（1.30.30）：壳与 #strip 同一个 .card 胶囊；
        只平铺未完的（rank ≤ 3）＋当前选中，已入港／停航收成「已收 N ▾」并在原条内换行列出。"""
        html = aurora_view.HTML
        self.assertIn('<div class="tabrail card" id="tabrail" hidden>', html)
        self.assertIn("var done=function(x){return (tabRank(x.state)>=4||oldPend[x.id])&&x.id!==S.sel;};", html)
        # 2026-12-04 折叠：默认平铺最近 7 天／至多 12 张，更早的待命一并收起（⛔ 按天数判死）。
        self.assertIn("var PEND_DAYS=7, PEND_MAX=12;", html)
        self.assertIn("i>=PEND_MAX||_age(x)>PEND_DAYS)oldPend[x.id]=1;", html)
        # 耗时口径（2026-12-04）：跨埭写「本埭 · 累计」，单埭收成一段 ⛔ 并排两个相同的数。
        self.assertIn("'本埭 '+fmtDur(_er)+' · 累计 '+fmtDur(_et)", html)
        self.assertIn("_et>_er+1", html)
        # 2026-11-28 用户令：去掉第二入口，总埭数自己就是展开／收起按钮。
        self.assertIn("var count=$('tabcount');", html)
        self.assertIn("count.textContent=S.tasks.length+' 埭';", html)
        self.assertIn("count.onclick=function(){if(rest.length){S.tabMore=!S.tabMore;renderState(S.lastState);}};", html)
        self.assertNotIn("m.className='tabmore';", html)
        self.assertIn("rail.classList.toggle('open',!!(S.tabMore&&rest.length));", html)
        self.assertIn(".tabrail.open #tabs{flex-wrap:wrap;overflow:visible", html)
        self.assertIn("tabMore:false", html)
        self.assertIn("#tabs.ovf{", html)                                 # 滚动只作未完项溢出时的兜底


    def test_cost_moves_to_task_card_and_unknown_is_not_zero(self):
        """成本（1.30.31）：是卡级读数（cost_ceiling 是卡字段），⛔ 不站在会话级的 #strip；
        只有调用方自报（cost_source=caller）才算读数，来源未知显「未报」，⛔ 不把 0 画成「花了 0」（SKILL 规则 16）。
        词用「未报」不叫「未读数」：后者与顶栏取件牌「未读 18」撞词（2026-12-01 用户令）。"""
        html = aurora_view.HTML
        self.assertNotIn('id="cost"', html)                               # strip 不再有成本段
        self.assertIn("var costKnown=currentCost!=null&&t.cost_source==='caller'", html)
        self.assertIn("(costKnown?String(currentCost):'未报')", html)
        self.assertNotIn("'未读数'", html)                                # 撞顶栏取件牌的字，禁用
        self.assertIn('<div class="stat cost', html)
        self.assertIn(".stat.cost{grid-column:span 2}", html)             # 读数不被省略号裁
        self.assertIn("⛔ 未知不画成 0", html)

    def test_idle_line_has_single_writer(self):
        """「静默」行单真源（1.30.35）：轮询与秒针都只许调 paintIdle()。
        以前两处各写一次 hidden，stuck 卡上 1s 隐、1.8s 显，窄屏日志卡按内容定高，整页随之跳。"""
        html = aurora_view.HTML
        self.assertEqual(html.count("function paintIdle(){"), 1)
        self.assertEqual(html.count("el.hidden=!show;"), 1)
        self.assertNotIn("$('idle').hidden", html)                          # ⛔ 秒针/轮询再直接写 hidden
        self.assertEqual(html.count("paintIdle();"), 2)                      # 轮询换卡后一次、秒针一次
        self.assertIn("var show=waiting||dead||(running&&idle>45);", html)  # 停船等接手常驻；run 进程没了显「没在走」；在航静默 >45s 才显
        self.assertIn("var RESUME_KIND={fix_card:{label:'改卡'", html)      # 接船决策结构化：stuck 亮 resume_kind 标签 + waiting_on + 下一步（⛔ 只读不写盘）
        self.assertNotIn('id="idleN"', html)                                # 读数并进 idleTxt，不留空壳 span
        self.assertNotIn("#still,#live{filter:", html)                      # 1.30.36：底图压暗整条退场（用户：全去了也可以）

    def test_poll_timer_id_is_not_used_as_object(self):
        """定时器 id 不许当对象用（1.33.2）：浏览器里 setInterval 返回**数字**，
        外层脚本块又是 "use strict" ⇒ `_pollTimer._pace=pace` 每次都抛
        TypeError: Cannot create property '_pace' on number 'N'；异常发生在排程之后、
        赋值之前，下一次比较读到 undefined ⇒ 每次鼠标移动都清掉刚建的 interval，
        poll 永远等不到第一次，GUI 卡在「正在读取／容量读取中」。
        闸只认定时器语义：变量名带 timer 的，一律不许出现属性赋值。"""
        import re as _re
        bad = _re.findall(r'\b(_?[A-Za-z_$][\w$]*[Tt]imer[\w$]*)\s*\.\s*[A-Za-z_$][\w$]*\s*=',
                          aurora_view.HTML)
        self.assertEqual(bad, [], '定时器 id 上挂属性（严格模式必抛）：%r' % bad[:3])
        self.assertIn('_pollTimerPace', aurora_view.HTML)

    def test_frame_glow_is_tiered_per_page(self):
        """弹窗字光按页分档（1.34.2，用户报「协图文字可读性很差、报告页却好」）：
        text-shadow 会继承，`html.tglow body` 一铺就是整页每粒字都罩 22px 空气层；
        协图是 12px 密排小字，晕盖到邻行，笔画粘成一片。闸认三件——
        ① 注入样式里有 coordination 减档（去 22px）；② 小字名单含 .muted／.refs；
        ③ syncFrameGlow 给帧内 documentElement 写 data-kind（分档的凭据）。
        ⛔ 只测「有 glow」不测分档，等于没闸：报告页与协图页会再被同一份整页三层罩住。"""
        html = aurora_view.HTML
        self.assertIn('html.tglow[data-kind="coordination"]', html)
        self.assertIn('.muted,.refs,.sub,.tag,.metric,small,code', html)
        self.assertIn("setAttribute('data-kind'", html)
        coord_rule = html.split('html.tglow[data-kind="coordination"]')[1].split('\n')[0]
        self.assertNotIn('22px', coord_rule, '协图减档里又出现 22px 空气层：小字会再糊成一片')


    def test_stage_height_ignores_toolbar_shrink(self):
        """2026-12-01 用户报（移动端）：「手指滑动页面右侧，左侧容器的高度跟着变」。

        链条：iOS 滚动 → 工具栏／地址栏伸缩 → visualViewport.resize 连发 → 既重排背景 canvas，
        又把 `--stage-h` 写成新的可视高度 → `#ui` 的 grid 第三行（1fr）重算 → 左栏 `#log` 高度跳。

        判据：宽度没变且高度变化 < 150px ⇒ 工具条在动，不算尺寸变化（转屏必改宽度）。
        闸认五件——① 两个使用者都拦；② `visualViewport` 的 scroll 监听必须没有（滚动不改可见区高度）；
        ③ 阈值在；④ 两份独立 last（共用一份会让后判的把同一件事认成真变化）；
        ⑤ 触摸设备才启用（桌面拖窗口是真变化）。
        """
        html = aurora_view.HTML
        self.assertIn("if(panCanvas())return;", html, "resizeSettled 没有拦工具条伸缩：跑步时每滚一下重排三次 canvas")
        self.assertIn("if(panStage())return;", html, "syncStageH 没有拦工具条伸缩：--stage-h 会被滚动改写，左栏跟着跳")
        self.assertNotIn("visualViewport.addEventListener('scroll'", html,
                         "又挂了 visualViewport 的 scroll 监听：滚动只改偏移，跟着它算高度就一定误判")
        self.assertIn("Math.abs(h-lastH)<150", html, "工具条伸缩的判据（同宽 + 高度变化 <150）被改了")
        self.assertIn("var panCanvas=makePanGuard(),panStage=makePanGuard();", html,
                      "两份 last 必须各持一份：共用会让第二个判定的把变化吃掉")
        self.assertIn("(navigator.maxTouchPoints||0)>0", html, "触摸设备开关没了：桌面拖窗口会被当成工具条伸缩")


    def test_page_layer_does_not_scroll(self):
        """2026-12-01 用户报（移动端）：「整个页面都被上下滑动，理应除了左侧的部分容器之外，整个画面固定」。

        三层都要钉（缺一层就会漏）：
        ① 文档层不许滚：`html,body{overflow:hidden}` + `overscroll-behavior:none`（挡住 iOS 橡皮筋）；
        ② 滚动链不许外传：内滚容器 `overscroll-behavior:contain`，否则滚到底继续拖＝整页回弹；
        ③ 桌面这一档的间距与字号不许吃 vmin：vmin 跟「宽高中的小者」走，视口一矮就缩，
           顶栏两条（em 定高）跟着矮、`1fr` 行把它吃回去——实测左栏高度差 4px，正是两道 em 的差。
           改成 vw 后只随宽度变，1194 宽下与旧值差 <0.1px（25.07／25.02、15.04／15.01、12.90／12.93）。
        """
        html = aurora_view.HTML
        self.assertIn("html,body{height:100%;overflow:hidden;overscroll-behavior:none}", html,
                      "文档层又允许滚动了：舞台是 fixed 的，滚只该发生在 #log 的流与 #side 里")
        self.assertIn("#log,#stream,#side{overscroll-behavior:contain}", html,
                      "内滚容器缺 overscroll-behavior:contain：滚到底会链式传给文档，整页回弹")
        self.assertIn("#ui{padding:clamp(12px,2.1vw,28px);gap:clamp(10px,1.26vw,18px)}", html,
                      "桌面档的 #ui 间距又写成 vmin：视口一矮，左栏高度就跟着变")
        self.assertIn(":root{--fs:clamp(11px,1.08vw,15px)}", html,
                      "桌面档的 --fs 又写成 vmin：字号缩，顶栏两条跟着矮，1fr 行把差额全给左栏")


if __name__ == "__main__":
    unittest.main(verbosity=2)
