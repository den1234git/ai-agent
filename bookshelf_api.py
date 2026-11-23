# -*- coding: utf-8 -*-
"""
bookshelf_api.py — 本棚を、人間がブラウザで開いて読むための画面とAPI（読み取り専用）

  http://localhost:8000/bookshelf          本棚の画面（教材の一覧 → クリックで本文）
  GET /bookshelf/api/books                 教材の一覧
  GET /bookshelf/api/book/{id}             教材1冊（本文・読み助け・承認済みの覚え書き・読んだ人）

読み取り専用。承認待ちの覚え書き、ペアメモ、読んだ記録の書き込みは、この画面からはできない／見せない。
（人間が読んだことは「読んだ記録」に残さない。村の子の記録を汚さないため。）
app.py には app.include_router(bookshelf_api.router) の1か所だけ足す。
"""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

import bookshelf

router = APIRouter(prefix="/bookshelf", tags=["bookshelf"])


def _readers(no: str) -> list[str]:
    return sorted({r["who"] for r in bookshelf._jsonl(bookshelf.READS) if r.get("id") == no})


@router.get("/api/books")
def api_books():
    return [{"id": b["id"], "title": b["title"], "has_guide": b["has_guide"],
             "readers": _readers(b["id"]), "notes": len(bookshelf.notes_for(b["id"]))}
            for b in bookshelf.books()]


@router.get("/api/book/{no}")
def api_book(no: str):
    if not re.fullmatch(r"\d{3}", no):
        raise HTTPException(status_code=400, detail="教材番号は3桁の数字")
    hit = [b for b in bookshelf.books() if b["id"] == no]
    if not hit:
        raise HTTPException(status_code=404, detail="その教材は棚に無い")
    b = hit[0]
    guide = ""
    if b["has_guide"]:
        guide = (bookshelf.LIBRARY_DIR / f"{no}-guide.md").read_text(encoding="utf-8")
    return {"id": no, "title": b["title"], "text": bookshelf.read_book(no), "guide": guide,
            "notes": bookshelf.notes_for(no), "readers": _readers(no)}


PAGE = """<!DOCTYPE html>
<html lang="ja"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>村の本棚</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Segoe UI','Yu Gothic',sans-serif;background:#1a1a2e;color:#e0e0e0;height:100vh;display:flex}
#side{width:300px;min-width:300px;background:#16213e;border-right:1px solid #0f3460;overflow-y:auto}
#side h2{padding:16px;font-size:14px;color:#a0a8c0;border-bottom:1px solid #0f3460}
.book{display:block;width:100%;padding:12px 16px;border:none;border-left:3px solid transparent;background:none;color:#c0c8e0;text-align:left;cursor:pointer;font-size:14px}
.book:hover{background:#0f3460}.book.active{background:#0f3460;border-left-color:#e94560;color:#fff}
.book small{display:block;margin-top:3px;font-size:11px;color:#7080a0}
#main{flex:1;overflow-y:auto;padding:24px 32px}
#main h1{font-size:20px;color:#e94560;margin-bottom:6px}
.meta{font-size:12px;color:#7080a0;margin-bottom:18px}
#text{white-space:pre-wrap;line-height:1.95;font-size:16px;max-width:42em}
.box{margin-top:26px;max-width:42em;padding:14px 16px;background:#16213e;border:1px solid #0f3460;border-radius:6px;font-size:14px;line-height:1.8;white-space:pre-wrap}
.box h3{font-size:13px;color:#a0a8c0;margin-bottom:8px}
button.t{margin-top:22px;padding:6px 14px;background:#0f3460;border:1px solid #1d4f91;color:#c0c8e0;border-radius:4px;cursor:pointer}
#empty{color:#7080a0;margin-top:40px}
@media(max-width:820px){body{flex-direction:column;height:auto;min-height:100vh}#side{width:100%;min-width:0;max-height:36vh;border-right:none;border-bottom:1px solid #0f3460}#main{padding:16px}}
</style></head><body>
<div id="side"><h2>村の本棚</h2><div id="list"></div></div>
<div id="main"><div id="empty">左の棚から、読みたい教材を選んでください。</div>
<div id="view" style="display:none"><h1 id="title"></h1><div class="meta" id="meta"></div><div id="text"></div>
<button class="t" id="gbtn" style="display:none">読み助けを開く</button>
<div class="box" id="guide" style="display:none"><h3>読み助け</h3><div id="gtext"></div></div>
<div class="box" id="notes" style="display:none"><h3>覚え書き（承認済み）</h3><div id="ntext"></div></div></div></div>
<script>
const $=id=>document.getElementById(id);
async function load(){
  const r=await fetch('/bookshelf/api/books'); const bs=await r.json(); const list=$('list'); list.textContent='';
  bs.forEach(b=>{const el=document.createElement('button'); el.className='book';
    el.textContent=b.id+'  '+b.title;
    const s=document.createElement('small'); s.textContent='読んだ子: '+(b.readers.join('・')||'まだ誰も')+(b.notes?'  覚え書き'+b.notes+'件':''); el.appendChild(s);
    el.onclick=()=>open_(b.id,el); list.appendChild(el);});
}
async function open_(id,el){
  document.querySelectorAll('.book').forEach(x=>x.classList.remove('active')); el.classList.add('active');
  const r=await fetch('/bookshelf/api/book/'+id); const b=await r.json();
  $('empty').style.display='none'; $('view').style.display='block';
  $('title').textContent=b.id+'  '+b.title;
  $('meta').textContent='読んだ子: '+(b.readers.join('・')||'まだ誰も');
  $('text').textContent=b.text;
  $('guide').style.display='none'; $('gbtn').style.display=b.guide?'inline-block':'none'; $('gtext').textContent=b.guide;
  $('gbtn').onclick=()=>{const g=$('guide'); g.style.display=g.style.display==='none'?'block':'none';};
  $('notes').style.display=b.notes.length?'block':'none'; $('ntext').textContent=b.notes.join('\\n');
  $('main').scrollTop=0;
}
load();
</script></body></html>
"""


@router.get("", response_class=HTMLResponse)
def page():
    return PAGE
