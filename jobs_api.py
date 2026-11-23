# -*- coding: utf-8 -*-
"""
jobs_api.py — 「村の仕事ボード」の画面とAPI（空き時間にやってもらう仕事を、人間が入れる／見る）

  http://127.0.0.1:8765/jobs        画面
  GET  /jobs/api/status             今の判定・次の仕事・常設の仕事・待ち・最近の実行・依頼メモ
  POST /jobs/api/add                {template, params}  型にある仕事だけ入れられる
  POST /jobs/api/cancel             {id}                待ちの依頼を取り消す
  POST /jobs/api/memo               {text}              型にない文章。残るだけで、実行されない

書き込みは、この画面と同じ場所（Origin が 127.0.0.1:8765 / localhost:8765）からのものだけ受け付ける。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import idle_gate
import task_board

router = APIRouter(prefix="/jobs", tags=["jobs"])
_ALLOWED_ORIGINS = {"http://127.0.0.1:8765", "http://localhost:8765"}
_cache = {"at": 0.0, "gate": None}


def _guard(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None or origin not in _ALLOWED_ORIGINS:
        raise HTTPException(status_code=403, detail="この画面からだけ受け付けます")


def _gate():
    if time.time() - _cache["at"] > 20 or _cache["gate"] is None:
        _cache["gate"], _cache["at"] = idle_gate.check(), time.time()
    return _cache["gate"]


class AddReq(BaseModel):
    template: str
    params: dict = {}


class CancelReq(BaseModel):
    id: str


class MemoReq(BaseModel):
    text: str


@router.get("/api/status")
def status():
    g = _gate()
    nxt = task_board.pick_next(idle_min=g["idle_min"] or 0)
    return {
        "gate": {"ok": g["ok"], "reasons": g["reasons"], "idle_min": g["idle_min"], "gpu": g["gpu"]},
        "next": ({"title": nxt["title"], "source": nxt["source"]} if nxt else None),
        "hourly": task_board.hourly_count(), "hourly_cap": task_board.HOURLY_CAP,
        "standing": task_board.standing_status(),
        "queue": [j for j in task_board.load_queue() if j["status"] in ("waiting", "failed")][-20:],
        "runs": task_board.recent_runs(12),
        "memos": task_board.memos(10),
        "templates": {k: {"title": v["title"], "params": v["params"], "min_idle_min": v["min_idle_min"]}
                      for k, v in task_board.TEMPLATES.items()},
    }


@router.post("/api/add")
def add(req: AddReq, request: Request):
    _guard(request)
    ok, msg = task_board.add_job(req.template, req.params, by="本人（画面）")
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "id": msg}


@router.post("/api/cancel")
def cancel(req: CancelReq, request: Request):
    _guard(request)
    return {"ok": task_board.cancel_job(req.id)}


@router.post("/api/memo")
def memo(req: MemoReq, request: Request):
    _guard(request)
    if not task_board.add_memo(req.text, by="本人（画面）"):
        raise HTTPException(status_code=400, detail="空のメモは残せません")
    return {"ok": True}


PAGE = """<!DOCTYPE html>
<html lang="ja"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>村の仕事ボード</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Segoe UI','Yu Gothic',sans-serif;background:#1a1a2e;color:#e0e0e0;padding:18px 22px;font-size:14px;line-height:1.7}
h2{font-size:15px;color:#a0a8c0;margin:22px 0 8px;border-bottom:1px solid #0f3460;padding-bottom:4px}
.card{background:#16213e;border:1px solid #0f3460;border-radius:6px;padding:10px 14px}
.ok{color:#6fdc8c}.ng{color:#f0a060}.dim{color:#7080a0;font-size:12px}
table{width:100%;border-collapse:collapse}td,th{padding:4px 8px;border-bottom:1px solid #0f3460;text-align:left;vertical-align:top;font-size:13px}
select,input,textarea,button{background:#0f3460;color:#e0e0e0;border:1px solid #1d4f91;border-radius:4px;padding:5px 9px;font-size:13px;font-family:inherit}
textarea{width:100%;height:70px}button{cursor:pointer}button:hover{background:#1d4f91}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:6px}
#msg{margin-top:8px;min-height:20px}
</style></head><body>
<h1 style="font-size:18px;color:#e94560">村の仕事ボード</h1>
<div class="dim">空き時間（無操作15分以上・ゲーム中でない）に、LAがやってくれる仕事。入れられるのは「型」だけです。</div>
<h2>いまの判定</h2><div class="card" id="gate"></div>
<h2>仕事を入れる（型から選ぶ）</h2>
<div class="card"><div class="row"><select id="tpl"></select><span id="pwrap"></span><button id="add">入れる</button></div>
<div class="dim" id="tplnote"></div><div id="msg"></div></div>
<h2>待っている依頼</h2><div class="card" id="queue"></div>
<h2>常設の仕事（優先順）</h2><div class="card" id="standing"></div>
<h2>最近の実行</h2><div class="card" id="runs"></div>
<h2>依頼メモ（型にない文章。残るだけで、実行されません）</h2>
<div class="card"><textarea id="memo" placeholder="例：こういう仕事もやってほしい／気づいたこと（クロードやムスビが読むためのメモ）"></textarea>
<div class="row"><button id="memobtn">メモを残す</button></div><div id="memos" class="dim" style="margin-top:8px"></div></div>
<script>
const $=id=>document.getElementById(id); let ST=null;
function el(tag,text,cls){const e=document.createElement(tag); if(text!==undefined) e.textContent=text; if(cls) e.className=cls; return e;}
async function post(path,body){const r=await fetch('/jobs/api/'+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}); const j=await r.json().catch(()=>({})); if(!r.ok) throw new Error(j.detail||r.status); return j;}
function setMsg(t,ok){const m=$('msg'); m.textContent=t; m.className=ok?'ok':'ng';}
function renderParams(){
  const t=ST.templates[$('tpl').value]; const w=$('pwrap'); w.textContent='';
  for(const [k,v] of Object.entries(t.params)){
    if(Array.isArray(v)){const s=el('select'); s.dataset.k=k; v.forEach(x=>{const o=el('option',x); o.value=x; s.appendChild(o);}); w.appendChild(s);}
    else{const i=el('input'); i.dataset.k=k; i.placeholder=v; i.size=18; w.appendChild(i);}
  }
  $('tplnote').textContent=t.min_idle_min?('長い仕事です。無操作が'+t.min_idle_min+'分以上のときだけ走ります。'):'';
}
async function load(){
  ST=await (await fetch('/jobs/api/status')).json(); const g=ST.gate;
  const gate=$('gate'); gate.textContent='';
  gate.appendChild(el('div',g.ok?'空いています（今ならやれます）':'今は見送り',g.ok?'ok':'ng'));
  g.reasons.forEach(r=>gate.appendChild(el('div','・'+r,'dim')));
  gate.appendChild(el('div','無操作: '+(g.idle_min==null?'不明':Math.round(g.idle_min)+'分')+' ／ GPU: '+(g.gpu==null?'不明':g.gpu+'%')+' ／ 直近1時間の実行: '+ST.hourly+'/'+ST.hourly_cap,'dim'));
  gate.appendChild(el('div','次にやる仕事: '+(ST.next?ST.next.title+'（'+(ST.next.source==='queue'?'依頼':'常設')+'）':'なし'),'dim'));
  const sel=$('tpl'); if(!sel.options.length){Object.entries(ST.templates).forEach(([k,v])=>{const o=el('option',v.title); o.value=k; sel.appendChild(o);}); sel.onchange=renderParams; renderParams();}
  const q=$('queue'); q.textContent='';
  if(!ST.queue.length) q.appendChild(el('div','（待ちはありません）','dim'));
  ST.queue.forEach(j=>{const row=el('div'); const t=ST.templates[j.template]; row.textContent=(t?t.title:j.template)+' '+JSON.stringify(j.params)+'  ['+j.status+'] '+j.added_at+' ';
    if(j.status==='waiting'){const b=el('button','取り消す'); b.onclick=async()=>{await post('cancel',{id:j.id}); load();}; row.appendChild(b);} q.appendChild(row);});
  const s=$('standing'); s.textContent=''; const tb=el('table');
  ST.standing.forEach(r=>{const tr=el('tr'); tr.appendChild(el('td',r.prio)); tr.appendChild(el('td',r.title)); tr.appendChild(el('td',r.eligible?'やれる':r.why,r.eligible?'ok':'dim')); tr.appendChild(el('td',r.last?('前回 '+r.last):'','dim')); tb.appendChild(tr);}); s.appendChild(tb);
  const ru=$('runs'); ru.textContent=''; if(!ST.runs.length) ru.appendChild(el('div','（まだ実行はありません）','dim'));
  ST.runs.forEach(r=>ru.appendChild(el('div',r.at+'  '+(r.ok?'成功':'失敗')+'  '+r.title+'（'+r.secs+'秒）'+(r.note?'  '+r.note:''),r.ok?'':'ng')));
  const m=$('memos'); m.textContent=''; ST.memos.forEach(x=>m.appendChild(el('div',x.at+'  '+x.text)));
}
$('add').onclick=async()=>{const params={}; $('pwrap').querySelectorAll('[data-k]').forEach(e=>params[e.dataset.k]=e.value);
  try{const r=await post('add',{template:$('tpl').value,params}); setMsg('入れました',true); load();}catch(e){setMsg(String(e.message),false);}};
$('memobtn').onclick=async()=>{try{await post('memo',{text:$('memo').value}); $('memo').value=''; load();}catch(e){alert(e.message);}};
load(); setInterval(load,30000);
</script></body></html>
"""


@router.get("", response_class=HTMLResponse)
def page():
    return PAGE
