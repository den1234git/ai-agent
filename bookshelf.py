# -*- coding: utf-8 -*-
"""
bookshelf.py — LA側の本棚（村の子が自分で読む棚）

棚に並ぶもの
  1. 教材       server\\kyozai\\library\\NNN-*.md（ムスビが毎朝足す。目録は kyozai\\shelf.md）
  2. 覚え書き   教材ごとの「事実の1行」。蒸留した教訓や、数えた結果の事実だけ。
                点数・順位は載せない。書き換え禁止（間違いは取り消しの行を足す）。
                機械が提案 → 人（本人かムスビ）が承認 → 棚に並ぶ。承認前は村の子から見えない。
  3. 読んだ記録  誰がどの教材を読んだか（点は付けない）

小さいモデルに増える役割＝「棚から次の1冊を読む」:
  bookshelf.next_for("翠風")  → まだ読んでいない次の教材（無ければ None）
  bookshelf.read_book("003")  → 本文
  bookshelf.mark_read("翠風", "003")   ← 読み終えた後だけ。長い教材は next_part_for / finish_part で1部ずつ

置き場所: F:\\kagura\\bookshelf\\（git の外。環境変数 BOOKSHELF_DIR で変更可）
la_deliver（配達）の対象にしない。

コマンド（本人・ムスビ用）:
  python bookshelf.py list              棚の一覧と、誰がどれを読んだか
  python bookshelf.py propose 001 「文」 覚え書きの候補を、承認待ちに入れる（引用符で囲む）
  python bookshelf.py pending           承認待ちの覚え書き（否問の事実チェックの結果つき）
  python bookshelf.py approve N         N番を承認して棚に並べる
  python bookshelf.py reject N          N番を取り下げる
  python bookshelf.py notes 003         教材003の覚え書き（承認済み）
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
SHELF_DIR = Path(os.environ.get("BOOKSHELF_DIR", r"F:\kagura\bookshelf"))
LIBRARY_DIR = Path(os.environ.get("BOOKSHELF_LIBRARY", str(HERE / "kyozai" / "library")))
SHELF_MD = LIBRARY_DIR.parent / "shelf.md"
READS = "reads.jsonl"
PENDING = "pending.jsonl"
NOTES_DIR = "notes"


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def _one_line(t: str) -> str:
    return " ".join((t or "").split())


def _titles() -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in SHELF_MD.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\|\s*(\d{3})\s*\|\s*(.+?)\s*\|", line)
            if m:
                out[m.group(1)] = m.group(2)
    except Exception:
        pass
    return out


def books() -> list[dict]:
    """棚の教材の一覧。読み助け（-guide.md）は教材には数えず、has_guide で示す。"""
    titles = _titles()
    out = []
    try:
        files = sorted(LIBRARY_DIR.glob("[0-9][0-9][0-9]-*.md"))
    except Exception:
        return out
    for p in files:
        if p.name.endswith("-guide.md"):
            continue
        no = p.name[:3]
        out.append({"id": no, "title": titles.get(no, p.stem), "path": p,
                    "has_guide": (LIBRARY_DIR / f"{no}-guide.md").exists()})
    return out


def read_book(no: str, with_guide: bool = False) -> str:
    """教材の本文（冒頭の目録は --- の行まで除く）。with_guide=True で読み助けを後ろに付ける。"""
    for b in books():
        if b["id"] == no:
            text = b["path"].read_text(encoding="utf-8")
            lines = text.splitlines()
            for i, l in enumerate(lines):
                if l.strip() == "---":
                    text = "\n".join(lines[i + 1:]).strip()
                    break
            if with_guide and b["has_guide"]:
                text += "\n\n" + (LIBRARY_DIR / f"{no}-guide.md").read_text(encoding="utf-8")
            return text
    return ""


def _jsonl(name: str) -> list[dict]:
    p = SHELF_DIR / name
    if not p.exists():
        return []
    rows = []
    for l in p.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(l))
        except Exception:
            pass
    return rows


def _append(name: str, rec: dict) -> bool:
    try:
        SHELF_DIR.mkdir(parents=True, exist_ok=True)
        with open(SHELF_DIR / name, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False


# ── 長い教材の分割（小さい子が一括で読めない長さ向け） ──
PART_MAX_CHARS = 2800


def split_parts(text: str, max_chars: int = PART_MAX_CHARS) -> list[str]:
    """段落の切れ目で、1部が max_chars 以内になるように分ける。
    1段落が max_chars を超えるときは、その段落だけ文の切れ目（。）で刻む。"""
    paras = [x for x in re.split(r"\n\s*\n", text) if x.strip()]
    pieces: list[str] = []
    for para in paras:
        if len(para) <= max_chars:
            pieces.append(para)
            continue
        cur = ""
        for sent in re.split(r"(?<=。)", para):
            if cur and len(cur) + len(sent) > max_chars:
                pieces.append(cur)
                cur = ""
            cur += sent
        if cur:
            pieces.append(cur)
    parts, cur = [], ""
    for pc in pieces:
        if cur and len(cur) + len(pc) + 2 > max_chars:
            parts.append(cur)
            cur = ""
        cur = (cur + "\n\n" + pc) if cur else pc
    if cur:
        parts.append(cur)
    return parts or [text]


def book_parts(no: str, max_chars: int = PART_MAX_CHARS) -> list[str]:
    body = read_book(no)
    return split_parts(body, max_chars) if body else []


PARTS = "parts.jsonl"


def _done_parts(resident: str, no: str) -> set[int]:
    return {r["part"] for r in _jsonl(PARTS) if r.get("who") == resident and r.get("id") == no}


def next_part_for(resident: str):
    """次に読む1部を返す。{id,title,part,total,text}。全部読み終えていれば None。
    途中まで読んだ教材は、その続きから返す。"""
    done_books = read_ids(resident)
    for b in books():
        if b["id"] in done_books:
            continue
        parts = book_parts(b["id"])
        if not parts:
            continue
        done = _done_parts(resident, b["id"])
        for i, t in enumerate(parts, 1):
            if i not in done:
                return {"id": b["id"], "title": b["title"], "part": i, "total": len(parts), "text": t}
    return None


def finish_part(resident: str, no: str, part: int, total: int) -> bool:
    """その部を『読み終えた』ときだけ呼ぶ（落ちた・空の返答のときは呼ばない）。
    最後の部を終えたとき、はじめて教材を『読んだ』に数える。"""
    if not (1 <= part <= total):
        return False
    if not _append(PARTS, {"at": _now(), "who": resident, "id": no, "part": part, "total": total}):
        return False
    if len(_done_parts(resident, no)) >= total:
        return mark_read(resident, no)
    return True


# ── 読む役割 ──
def mark_read(resident: str, no: str) -> bool:
    if no not in {b["id"] for b in books()}:
        return False
    return _append(READS, {"at": _now(), "who": resident, "id": no})


def read_ids(resident: str) -> set[str]:
    return {r["id"] for r in _jsonl(READS) if r.get("who") == resident}


def next_for(resident: str):
    done = read_ids(resident)
    for b in books():
        if b["id"] not in done:
            return b
    return None


# ── 覚え書き（提案 → 人が承認 → 棚に並ぶ） ──
def propose_note(no: str, text: str, source: str = "") -> bool:
    """機械・クロード・ムスビが提案する。承認されるまで村の子には見えない。"""
    text = _one_line(text)
    if not text or no not in {b["id"] for b in books()}:
        return False
    return _append(PENDING, {"at": _now(), "id": no, "text": text, "source": source,
                             "status": "pending"})


def _pending_all() -> list[dict]:
    return _jsonl(PENDING)


def approve(n: int, by: str = "本人") -> bool:
    rows = _pending_all()
    if not (1 <= n <= len(rows)) or rows[n - 1].get("status") != "pending":
        return False
    r = rows[n - 1]
    try:
        d = SHELF_DIR / NOTES_DIR
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{r['id']}.md"
        new = not p.exists()
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            if new:
                f.write(f"# 教材{r['id']}の覚え書き\n\n事実の1行だけ。書き換え禁止（間違いは取り消しの行を足す）。\n\n")
            f.write(f"- [{_now()}] {r['text']}（承認: {by}）\n")
        rows[n - 1]["status"] = "approved"
        _rewrite_pending(rows)
        return True
    except Exception:
        return False


def reject(n: int) -> bool:
    rows = _pending_all()
    if not (1 <= n <= len(rows)) or rows[n - 1].get("status") != "pending":
        return False
    rows[n - 1]["status"] = "rejected"
    _rewrite_pending(rows)
    return True


def _rewrite_pending(rows: list[dict]) -> None:
    p = SHELF_DIR / PENDING
    tmp = p.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                   encoding="utf-8", newline="")
    tmp.replace(p)


def retract_note(no: str, stamp: str, reason: str, by: str = "本人") -> bool:
    """承認済みの覚え書きを取り消す（元の行は残し、取り消しの行を足す）。"""
    try:
        p = SHELF_DIR / NOTES_DIR / f"{no}.md"
        if not p.exists():
            return False
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"- [{_now()}] （取り消し）[{stamp}] の行は取り消す。理由: {_one_line(reason)}（{by}）\n")
        return True
    except Exception:
        return False


def notes_for(no: str) -> list[str]:
    """村の子が読める覚え書き（承認済みのみ）。"""
    p = SHELF_DIR / NOTES_DIR / f"{no}.md"
    if not p.exists():
        return []
    return [l for l in p.read_text(encoding="utf-8").splitlines() if l.startswith("- [")]


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "list":
        print(f"棚: {SHELF_DIR}   教材: {LIBRARY_DIR}")
        reads = _jsonl(READS)
        for b in books():
            who = sorted({r["who"] for r in reads if r["id"] == b["id"]})
            print(f"  {b['id']} {b['title'][:30]}  読んだ人: {'・'.join(who) or 'まだ誰も'}  覚え書き{len(notes_for(b['id']))}件")
        return 0
    if cmd == "pending":
        for i, r in enumerate(_pending_all(), 1):
            if r.get("status") == "pending":
                print(f"{i}. [教材{r['id']}] {r['text']}  （{r.get('source') or '出どころ不明'}）")
                try:  # 否問の事実チェック（コードの照合）。承認するのは人のまま
                    import bookshelf_check
                    c = bookshelf_check.get_check(r)
                    if c:
                        mark = "本文にあった" if c.get("verdict") == "ok" else "要確認"
                        print(f"     ↳ 否問の確認［{mark}］{c.get('report', '')}")
                    else:
                        print("     ↳ 否問の確認：まだ")
                except Exception:
                    pass
        return 0
    if cmd == "propose" and len(argv) > 3:
        ok = propose_note(argv[2], argv[3], source="人が提案")
        print("承認待ちに入れた" if ok else "入れられなかった（教材番号か本文を確認）")
        return 0
    if cmd in ("approve", "reject") and len(argv) > 2 and argv[2].isdigit():
        ok = (approve if cmd == "approve" else reject)(int(argv[2]))
        print("OK" if ok else "できなかった（番号か状態を確認）")
        return 0
    if cmd == "notes" and len(argv) > 2:
        print("\n".join(notes_for(argv[2])) or "（承認済みの覚え書きなし）")
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
