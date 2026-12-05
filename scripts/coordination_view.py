#!/usr/bin/env python3
"""独立协调视图；默认首页仍是 aurora_view.HTML。只读，不另算裁决。"""
from __future__ import annotations

import json


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#05060a"><link rel="icon" href="/favicon-32.png">
<title>天明渡 · 协调视图</title>
<style>
:root{--bg:#05060a;--text-1:#f1f5f8;--text-2:#b6c2ce;--text-3:#8b98a6;--accent-2:#e8b15c;--accent-3:#a9cff5;--spectrum:linear-gradient(90deg,#ff6f91,#ffb968 20%,#f4ef8f 38%,#7fe4bd 56%,#6cc8ff 74%,#a98bff);--glass-veil:linear-gradient(rgba(0,0,0,.14),rgba(0,0,0,.14));--shadow:0 18px 50px rgba(0,0,0,.55),0 2px 8px rgba(0,0,0,.45)}
@font-face{font-family:ShanWeiZhouHei;src:url('/assets/font.ttf')}*{box-sizing:border-box}html,body{margin:0;min-height:100%;background:var(--bg)}/* 2026-12-05 用户令：字号规范与航次报告统一——基准 14px、行高 1.6，其余一律 em 相对台阶。 */
body{color:var(--text-1);font-family:ShanWeiZhouHei,'PingFang SC',sans-serif;font-size:14px;line-height:1.6}header{position:sticky;top:0;z-index:2;background:rgba(7,11,17,.96);border-bottom:1px solid rgba(214,236,255,.14);padding:14px 22px;display:flex;gap:18px;align-items:center}h1{font-size:1.5em;margin:0;color:var(--text-1)}header a{color:var(--accent-3);text-decoration:none;border:1px solid rgba(226,244,255,.22);border-radius:999px;padding:6px 12px;margin-left:auto}body.embedded header{display:none}.sub{color:var(--text-3);font-size:.85em}.wrap{max-width:980px;margin:auto;padding:18px}/* 2026-12-05 用户令：更表 63 条 / 依赖 1 条并列必失衡——改单列，与报告同宽（980）。 */.grid{display:grid;grid-template-columns:1fr;gap:14px}/* 长列表不再卡内滚动（会看着像被截断）：改为前 N 条常显 + 原生 details 折叠其余。 *//* 2026-12-05 用户令：更表条目本身极短（id + 指纹两行），单列流式浪费宽度→自适应多列。980 宽＝3 列、800 以下＝2 列、再窄＝1 列；折叠项整行跨列，展开后逐条竖排。 */#plan-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:0 18px;align-content:start}#plan-list .row{min-width:0;overflow-wrap:anywhere}#plan-list details.more{grid-column:1/-1;margin-top:4px}/* 展开后内部同样多列。⚠ Chrome 把 details 的展开内容包进 ::details-content，details 自己设 display:grid 管不到内容（2026-12-05 实测：列宽算出 3 列但条目仍竖排）⇒ 必须再加一层 .more-grid 自己成网格。 */.pl-sum{grid-column:1/-1;color:var(--text-3);font-size:.9em;padding:2px 0 10px}
.more-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:0 18px;align-content:start}details.more{margin-top:4px}details.more summary{cursor:pointer;color:var(--accent-3);font-size:.85em;padding:6px 0;list-style:none}details.more summary::-webkit-details-marker{display:none}details.more summary::before{content:'\25B8  ';color:var(--accent-2)}details.more[open] summary::before{content:'\25BE  '}.card{position:relative;background-image:var(--spectrum),var(--glass-veil),linear-gradient(180deg,rgba(255,255,255,.13) 0 1px,rgba(255,255,255,.035) 2px,rgba(7,11,17,.52) 38%,rgba(4,7,11,.60) 100%);background-size:100% 1px,auto,auto;background-repeat:no-repeat,repeat,repeat;border:1px solid rgba(226,244,255,.22);border-radius:16px;box-shadow:inset 0 1px 0 rgba(255,255,255,.35),inset 0 -1px 0 rgba(255,255,255,.08),0 0 0 1px rgba(0,0,0,.55),var(--shadow);padding:18px;min-width:0}.wide{grid-column:1/-1}h2{font-size:.9em;color:var(--accent-3);margin:0 0 12px}.metric{display:inline-block;margin-right:20px;color:var(--text-2)}.metric b{color:var(--text-1);font-size:1.6em}.row{border-top:1px solid rgba(130,170,195,.16);padding:10px 0}.row:first-child{border-top:0}.tag{display:inline-block;border:1px solid #52748a;border-radius:6px;padding:1px 6px;color:var(--accent-2);font-size:.85em;margin-right:7px}.muted{color:var(--text-3)}.msg{display:grid;grid-template-columns:150px 1fr;gap:10px}.refs{font-size:.85em;color:var(--text-3);word-break:break-all}.warn{color:#ffc857}.good{color:#7fe4bd}@media(max-width:800px){.grid{grid-template-columns:1fr}.msg{grid-template-columns:1fr}.wrap{padding:12px}header{padding:14px}}
</style></head><body>
<header><div><h1>协调视图</h1><div class="sub">更表轮值 · 部署表全员上手 · 依赖等待；只读，不产生裁决</div></div><a href="/">← 返回航海日志</a></header>
<div class="wrap"><div class="grid">
<section class="card wide"><span class="metric">计划 <b id="plans">—</b></span><span class="metric">消息 <b id="messages">—</b></span><span class="metric">等待 <b id="waiting">—</b></span><span class="metric">可唤醒 <b id="wake">—</b></span></section>
<section class="card"><h2>更表版本</h2><div id="plan-list" class="muted">读取中</div></section>
<section class="card"><h2>依赖与唤醒</h2><div id="dep-list" class="muted">读取中</div></section>
<section class="card wide"><h2>全员号令板</h2><div id="board" class="muted">读取中</div></section>
</div></div>
<script>
'use strict';if(new URLSearchParams(location.search).get('embed')==='1')document.body.classList.add('embedded');
const $=id=>document.getElementById(id);const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let lastSig='';
function render(d){const sig=JSON.stringify(d.coordination||{});if(sig===lastSig)return;lastSig=sig;
 const keep={};['plan-list','board'].forEach(id=>{const e=$(id).querySelector('details.more');if(e)keep[id]=e.open;});
 const c=d.coordination||{},counts=c.counts||{},deps=c.dependencies||{};$('plans').textContent=counts.plans||0;$('messages').textContent=counts.messages||0;$('waiting').textContent=counts.waiting||0;$('wake').textContent=counts.wake||0;
const fold=(arr,one,n,gcls)=>{const h=arr.slice(0,n).map(one).join(''),r=arr.slice(n);return h+(r.length?'<details class="more"><summary>展开其余 '+r.length+' 条</summary><div class="'+(gcls||'')+'">'+r.map(one).join('')+'</div></details>':'');};
/* 2026-12-05 用户令：更表对人只有异常意义——常态压成一行摘要，只常显重规划（v>=2），v1 全量折叠。 */
const plans=c.plans||[],re=plans.filter(p=>Number(p.version)>1),v1=plans.filter(p=>!(Number(p.version)>1)),oneP=p=>'<div class="row"><span class="tag">v'+esc(p.version)+'</span><b>'+esc(p.task_id)+'</b><div class="muted">'+esc(p.reason)+' · '+esc(p.plan_fingerprint)+'</div></div>';
$('plan-list').innerHTML=plans.length?('<div class="pl-sum">'+plans.length+' 项计划已记账 · '+(re.length?'重规划 '+re.length+' 项':'全部 v1')+' · 指纹可展开核验</div>'+re.map(oneP).join('')+(v1.length?'<details class="more"><summary>展开 '+v1.length+' 项 v1 计划</summary><div class="more-grid">'+v1.map(oneP).join('')+'</div></details>':'')):'<span class="muted">尚无计划；新航次进入 planning 后生成。</span>';
const rows=[].concat(deps.waiting||[],deps.wake||[],deps.unresolved||[]);$('dep-list').innerHTML=rows.length?rows.map(x=>'<div class="row"><span class="tag">'+esc(x.satisfied?'可唤醒':'等待')+'</span>'+esc(x.dependent)+' ← '+esc(x.task)+'<div class="muted">条件 '+esc(x.key)+' · 当前 '+esc(x.target_state)+'</div></div>').join(''):'<span class="muted">没有显式依赖。卡上 depends_on 未声明时不猜。</span>';
$('board').innerHTML=(c.board||[]).length?(fold(c.board.slice().reverse(),m=>'<div class="row msg"><div><span class="tag">'+esc(m.kind)+'</span><div class="muted">'+esc(m.sender)+'</div></div><div>'+esc(m.summary)+'<div class="muted">→ '+esc((m.recipients||[]).join(', '))+'</div>'+((m.evidence_refs||[]).length?'<div class="refs">证据：'+esc(m.evidence_refs.join(' · '))+'</div>':'')+'</div></div>',12)):'<span class="muted">号令板还没有消息。</span>';
 /* 重建后把展开态补回去：否则轮询一刷，展开的内容立刻收起（用户 2026-12-05 报「闪一下就收」）。 */
 ['plan-list','board'].forEach(id=>{const e=$(id).querySelector('details.more');if(e&&keep[id])e.open=true;});}
fetch('/api/state').then(r=>r.json()).then(render).catch(e=>{$('board').textContent='读取失败：'+e});setInterval(()=>fetch('/api/state').then(r=>r.json()).then(render).catch(()=>{}),3000);
</script></body></html>"""
