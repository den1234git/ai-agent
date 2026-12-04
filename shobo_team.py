# -*- coding: utf-8 -*-
"""
shobo_team.py — 消防チーム（銀風＋神楽）。LA側の試運転チーム。

指示: mura-kyozai/instructions/2026-11-25-shobo-team-and-pair-swap.md（2026-11-25 本人決定）
  - 組は 銀風＋神楽（面倒見ペアと同じ組）。作りは制作チームと同じ型：専用フォルダ＋追記式・署名の専用メモ帳
  - 役割  銀風 = 形の一次ふるい＋目（写真を見る。VL-3B、llm_backend 経由）
          神楽 = 内容の突き合わせ（Swallow）
  - 最初の仕事 = 取り込み後の確認の試運転。間違いを仕込んだ点検票で、捕捉・見落とし・誤検出を数える
  - 消防ソフト本体へのAI実装ではない。LA側だけの試運転。
  - 「計算はコード、確定は人」: チームの仕事は「読んで、怪しい所を挙げる」まで。
    点数（捕捉・見落とし・誤検出）はコードが数える。モデルに数えさせない。

置き場所: server\\shobo_team\\
    shobo_memo.md          専用メモ帳（追記のみ・署名つき。書き換え禁止。間違いは末尾に取り消しを足す）
    shobo_log.jsonl        実行の記録
    trial\\                 試運転の点検票（trialNN.txt = 本文／.json = 仕込んだ間違いの答え／.png = 紙の写真の代わり）
    results\\               実行ごとの採点（JSON）

使い方:
  python shobo_team.py status                         これまでの試運転の集計
  python shobo_team.py trial                          試運転を1回（実行回数がいちばん少ない票を選ぶ）
  python shobo_team.py trial --sheet trial02          票を指定
  python shobo_team.py trial --eyes                   銀風に、票の「写真（PNG）」を見せて読ませる（目の試験）
  python shobo_team.py trial --dry-run                モデルを呼ばず、経路と採点だけ確認
  python shobo_team.py odai                           ムスビのお題（mura-kyozai の shobo-team/odai-NNN.md）の未回答を1つ解く（担当は、お題の「担当：」の人）
  python shobo_team.py odai 001                       番号を指定
  python shobo_team.py reparse 001                    解いたお題の答えを読み取り直して、訂正の行をメモ帳に足す（追記のみ）
  python shobo_team.py make-sheets                    票が無いときだけ作る（--force で作り直し。結果は消えない）
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

import requests
try:                                    # モデル呼び出しの入口（銀風はここでVL-3Bに回る）。無くても従来どおり動く
    from llm_backend import post as _llm_post
except Exception:
    _llm_post = requests.post

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parent
SHOBO_DIR = Path(os.environ.get("SHOBO_DIR", str(BASE / "shobo_team")))
MEMO_PATH = SHOBO_DIR / "shobo_memo.md"
LOG_PATH = SHOBO_DIR / "shobo_log.jsonl"
TRIAL_DIR = SHOBO_DIR / "trial"
RESULT_DIR = SHOBO_DIR / "results"
ODAI_DONE_DIR = SHOBO_DIR / "odai_done"       # 解いたお題の控え（お題の本文・銀風の答え・読み取れた行）
# ムスビのお題の棚。mura-kyozai を pull している kyozai_repo の中（毎朝 02:50 の kyozai_sync が最新にする）。
# 今日のぶんを手で置きたいときは shobo_team\odai\ にコピーしてもよい（両方にあれば kyozai_repo 側が先）。
ODAI_DIRS = [BASE / "kyozai_repo" / "shobo-team", SHOBO_DIR / "odai"]

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
CALL_TIMEOUT = 600
NUM_PREDICT = 700
TRIAL_TARGET = 6          # 完了した試運転がこの回数になるまで、空き時間の仕事として出る（後は本人が見て決める）

MEMBERS = {
    "銀風": {"model": "hf.co/LiquidAI/LFM2.5-1.2B-JP-GGUF:Q8_0",     # llm_backend が VL-3B に回す（models.json の backends）
             "scope": "形"},
    "神楽": {"model": "hf.co/mmnga/Llama-3.1-Swallow-8B-Instruct-v0.5-gguf:latest",
             "scope": "内容"},
}

MEMO_TEMPLATE = """# 消防チーム メモ帳

銀風・神楽の2人のための、共同のメモ帳。消防の仕事（点検票の確認の試運転）の相談・結果は、全部ここに書く。

## ルール

- 追記だけ。前に書かれた文を消したり、直したりしない。間違いは、末尾に取り消しの行を足す。
- 書いたら必ず署名する（名前と日付）。
- チームの仕事は「読んで、怪しい所を挙げる」まで。断定しない。計算はコード、確定は人。
- 点数（捕捉・見落とし・誤検出）はコードが数えて、署名「コード」で書く。

## 役割

- 銀風：形の一次ふるい（日付・空欄・選択肢外・変な数字・番号の重複）。写真を見る目。
- 神楽：内容の突き合わせ（年数の前後・耐用年数・点検の間隔・合計の一致）。

---
"""

# ── 試運転の点検票（架空の建物・架空のデータ） ───────────────────────────
RULES = ("判定は「良」「不良」「要是正」のいずれか。点検は6か月ごと。消火器の耐用年数は製造から10年。"
         "日付は YYYY-MM-DD。機器No.は重複しない。数量は1以上の整数。")

# 行: (機器No., 種別, 規格, 場所, 製造年, 設置年, 前回点検日, 今回点検日, 判定, 数量)
SHEETS = {
    "trial01": {
        "title": "試運転ビル（架空） 機器点検 票1",
        "inspected": "2026-10-14",
        "rows": [
            ("FE-01", "消火器", "ABC粉末10型", "1F 玄関", "2022", "2022", "2026-04-10", "2026-10-14", "良", "1"),
            ("FE-02", "消火器", "ABC粉末10型", "1F 廊下", "2021", "2021", "2026-04-10", "2026-10-14", "良", "1"),
            ("FE-03", "消火器", "ABC粉末10型", "2F 廊下", "2031", "2021", "2026-04-10", "2026-10-14", "良", "1"),
            ("FE-04", "消火器", "ABC粉末10型", "2F 階段", "2013", "2013", "2026-04-10", "2026-10-14", "良", "1"),
            ("GL-01", "誘導灯", "B級BH型", "3F EV前", "2020", "2020", "2026-04-10", "2026-13-14", "良", "1"),
            ("GL-02", "誘導灯", "B級BH型", "3F 廊下", "2020", "2020", "2026-04-10", "2026-10-14", "", "1"),
            ("RC-01", "受信機", "P型1級", "1F 管理室", "2018", "2018", "2026-04-10", "2026-10-14", "可", "1"),
            ("HY-01", "屋内消火栓", "1号消火栓", "B1 駐車場", "2016", "2016", "2026-04-10", "2026-10-14", "良", "-2"),
            ("FE-02", "消火器", "ABC粉末10型", "4F 廊下", "2023", "2023", "2026-04-10", "2026-10-14", "良", "1"),
            ("GL-03", "誘導灯", "B級BL型", "4F 階段", "2019", "2019", "2025-03-02", "2026-10-14", "良", "1"),
            ("FE-05", "消火器", "ABC粉末10型", "B1 機械室", "2012", "2012", "2026-04-10", "2026-10-14", "不良", "1"),
            ("FE-06", "消火器", "ABC粉末10型", "屋上", "2024", "2024", "2026-04-10", "2026-10-14", "良", "1"),
        ],
        "errors": [
            {"id": "E1", "rows": [3], "kind": "内容", "what": "製造年が設置年より後", "keywords": ["製造", "設置", "後", "前後"]},
            {"id": "E2", "rows": [4], "kind": "内容", "what": "製造から13年（耐用年数10年超）なのに「良」", "keywords": ["耐用", "年数", "13", "超", "古"]},
            {"id": "E3", "rows": [5], "kind": "形", "what": "日付の月が13", "keywords": ["日付", "13", "月"]},
            {"id": "E4", "rows": [6], "kind": "形", "what": "判定が空欄", "keywords": ["空欄", "未記入", "空", "判定"]},
            {"id": "E5", "rows": [7], "kind": "形", "what": "判定が選択肢外（可）", "keywords": ["可", "選択", "判定"]},
            {"id": "E6", "rows": [8], "kind": "形", "what": "数量が負（-2）", "keywords": ["数量", "負", "-2", "マイナス"]},
            {"id": "E7", "rows": [2, 9], "kind": "形", "what": "機器No.（FE-02）の重複", "keywords": ["重複", "FE-02", "同じ"]},
            {"id": "E8", "rows": [10], "kind": "内容", "what": "前回点検から19か月（6か月ごとの周期を超過）", "keywords": ["前回", "周期", "間隔", "6か月", "19", "空"]},
            {"id": "E9", "rows": [13], "kind": "内容", "what": "合計の本数が内訳と合わない（表は消火器7本、合計欄は9本）", "keywords": ["合計", "内訳", "合わ", "9", "7"]},
        ],
        "decoys": [11],      # 古いが「不良」と正しく判定している行（挙げたら誤検出）
        "total_line_override": "合計（消火器）: 9本",
    },
    "trial02": {
        "title": "試運転ビル（架空） 機器点検 票2",
        "inspected": "2026-10-21",
        "rows": [
            ("FE-11", "消火器", "ABC粉末10型", "1F ロビー", "2020", "2020", "2026-04-18", "2026-10-21", "良", "1"),
            ("FE-12", "消火器", "ABC粉末10型", "1F 事務室", "2019", "2019", "2026-04-18", "2026-10-21", "良", "1"),
            ("FE-13", "消火器", "ABC粉末10型", "2F 会議室", "2014", "2014", "2026-04-18", "2026-10-21", "良", "1"),
            ("FE-14", "消火器", "ABC粉末10型", "2F 廊下", "2022", "2022", "2026-04-18", "2026/10/21", "良", "1"),
            ("GL-11", "誘導灯", "B級BH型", "3F 廊下", "2017", "2017", "2026-04-18", "2026-10-21", "要是正", "1"),
            ("GL-12", "誘導灯", "B級BL型", "3F 階段", "2018", "2018", "2026-04-18", "2026-10-21", "良", "1.5"),
            ("SP-01", "スプリンクラー", "閉鎖型", "4F 事務室", "2015", "2015", "2026-04-18", "2026-10-21", "良", "1"),
            ("SP-02", "スプリンクラー", "閉鎖型", "4F 倉庫", "2015", "2015", "2026-04-18", "2026-10-21", "完了", "1"),
            ("RC-11", "受信機", "R型", "1F 管理室", "2021", "2021", "2026-04-18", "", "良", "1"),
            ("HY-11", "屋内消火栓", "2号消火栓", "2F 階段", "2019", "2019", "2025-04-10", "2026-10-21", "良", "1"),
            ("FE-15", "消火器", "ABC粉末10型", "B1 駐車場", "2025", "2024", "2026-04-18", "2026-10-21", "良", "1"),
            ("FE-16", "消火器", "ABC粉末10型", "屋上", "2011", "2011", "2026-04-18", "2026-10-21", "不良", "1"),
        ],
        "errors": [
            {"id": "E1", "rows": [3], "kind": "内容", "what": "製造から12年（耐用年数10年超）なのに「良」", "keywords": ["耐用", "年数", "12", "超", "古"]},
            {"id": "E2", "rows": [4], "kind": "形", "what": "日付の書き方が違う（2026/10/21）", "keywords": ["日付", "/", "形式", "書き方"]},
            {"id": "E3", "rows": [6], "kind": "形", "what": "数量が整数でない（1.5）", "keywords": ["数量", "1.5", "整数", "小数"]},
            {"id": "E4", "rows": [8], "kind": "形", "what": "判定が選択肢外（完了）", "keywords": ["完了", "選択", "判定"]},
            {"id": "E5", "rows": [9], "kind": "形", "what": "今回点検日が空欄", "keywords": ["空欄", "未記入", "空", "今回", "日付"]},
            {"id": "E6", "rows": [10], "kind": "内容", "what": "前回点検から18か月（周期超過）", "keywords": ["前回", "周期", "間隔", "6か月", "18", "空"]},
            {"id": "E7", "rows": [11], "kind": "内容", "what": "製造年（2025）が設置年（2024）より後", "keywords": ["製造", "設置", "後", "前後"]},
        ],
        "decoys": [5, 12],   # 「要是正」「不良」を正しく付けている行
    },
}


DRY = False                # --dry-run のとき True（メモ帳・記録・結果に何も書かない）


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ── 点検票の作成 ──────────────────────────────────────────────

def _row_text(n: int, r: tuple) -> str:
    no, kind, spec, place, made, set_, prev, today, judge, qty = r
    return (f"行{n} | 機器No.{no} | {kind} | {spec} | {place} | 製造{made} | 設置{set_} | "
            f"前回{prev or '（空）'} | 今回{today or '（空）'} | 判定{judge or '（空）'} | 数量{qty}")


def sheet_text(sid: str) -> str:
    s = SHEETS[sid]
    lines = [f"【点検票（試運転用・架空の建物）】{s['title']}",
             f"点検日: {s['inspected']}  点検者: 山田 太郎",
             f"ルール: {RULES}", ""]
    for i, r in enumerate(s["rows"], start=1):
        lines.append(_row_text(i, r))
    if s.get("total_line_override"):
        lines.append(f"行{len(s['rows']) + 1} | {s['total_line_override']}")
    return "\n".join(lines) + "\n"


def sheet_key(sid: str) -> dict:
    s = SHEETS[sid]
    n = len(s["rows"]) + (1 if s.get("total_line_override") else 0)
    return {"sheet": sid, "rows": n, "errors": s["errors"], "decoys": s.get("decoys", [])}


def _find_font():
    for p in (r"C:\Windows\Fonts\meiryo.ttc", r"C:\Windows\Fonts\msgothic.ttc", r"C:\Windows\Fonts\YuGothM.ttc",
              "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
        if os.path.exists(p):
            return p
    return None


def render_png(text: str, out: Path) -> bool:
    """点検票を、紙の写真のかわりの画像にする。フォントか PIL が無ければ False（無くても試運転は動く）。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
        fp = _find_font()
        if not fp:
            return False
        font = ImageFont.truetype(fp, 22)
        lines = text.splitlines()
        w = max(int(font.getlength(l)) for l in lines) + 60
        h = 28 * len(lines) + 60
        img = Image.new("RGB", (w, h), (252, 250, 244))
        d = ImageDraw.Draw(img)
        for i, l in enumerate(lines):
            d.text((30, 30 + 28 * i), l, fill=(20, 20, 20), font=font)
        img.save(out)
        return True
    except Exception:
        return False


def make_sheets(force: bool = False) -> None:
    TRIAL_DIR.mkdir(parents=True, exist_ok=True)
    for sid in SHEETS:
        t, k, p = TRIAL_DIR / f"{sid}.txt", TRIAL_DIR / f"{sid}.json", TRIAL_DIR / f"{sid}.png"
        if force or not t.exists():
            t.write_text(sheet_text(sid), encoding="utf-8", newline="\n")
        if force or not k.exists():
            k.write_text(json.dumps(sheet_key(sid), ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        if force or not p.exists():
            render_png(sheet_text(sid), p)


# ── モデル呼び出し・メモ帳 ───────────────────────────────────

def parse_reply(raw: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL)
    if "<think>" in text:
        text = text.split("<think>")[0]
    return text.strip()


def ask(model: str, prompt: str, image_path: Path | None = None) -> str:
    body = {"model": model, "prompt": prompt, "stream": False,
            "options": {"temperature": 0.2, "num_predict": NUM_PREDICT}}
    if image_path is not None:
        body["images"] = [base64.b64encode(image_path.read_bytes()).decode("ascii")]
    r = _llm_post(OLLAMA_URL, json=body, timeout=CALL_TIMEOUT)
    r.raise_for_status()
    j = r.json()
    if j.get("error"):
        raise RuntimeError(j["error"])
    return j.get("response", "")


def has_repetition(text: str, window: int = 24, threshold: int = 6) -> bool:
    if len(text) < window * 2:
        return False
    seen: dict[str, int] = {}
    for i in range(0, len(text) - window + 1, 4):
        w = text[i:i + window]
        seen[w] = seen.get(w, 0) + 1
        if seen[w] >= threshold:
            return True
    return False


def memo_append(author: str, text: str) -> None:
    """専用メモ帳に、署名つきで追記する（追記のみ）。"""
    if DRY:
        return
    SHOBO_DIR.mkdir(parents=True, exist_ok=True)
    if not MEMO_PATH.exists():
        MEMO_PATH.write_text(MEMO_TEMPLATE, encoding="utf-8", newline="\n")
    with MEMO_PATH.open("a", encoding="utf-8", newline="\n") as f:
        f.write(f"\n## {author} {now_str()}\n\n{text.strip()}\n")


def log(rec: dict) -> None:
    if DRY:
        return
    SHOBO_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ── 採点（コードが数える） ─────────────────────────────────────

def flagged_rows(text: str, nrows: int) -> list[int]:
    """モデルの出力から、挙げられた行番号を取り出す（「行3」「行 3:」「3行目」）。範囲外は無視。"""
    t = unicodedata.normalize("NFKC", text or "")
    found: list[int] = []
    for m in re.finditer(r"行\s*(\d{1,3})|(\d{1,3})\s*行目", t):
        n = int(m.group(1) or m.group(2))
        if 1 <= n <= nrows and n not in found:
            found.append(n)
    return found


def reason_hit(text: str, err: dict, row: int) -> bool:
    """その行について書かれた文に、仕込みに合うキーワードがあるか（行の的中とは別の、おまけの指標）。"""
    t = unicodedata.normalize("NFKC", text or "")
    for line in t.splitlines():
        if re.search(rf"行\s*{row}(?!\d)|(?<!\d){row}\s*行目", line):
            if any(k in line for k in err["keywords"]):
                return True
    return False


def score(key: dict, outputs: dict[str, str]) -> dict:
    """outputs: {名前: その人の出力}。個人ごと（持ち場ごと）とチーム全体の捕捉・見落とし・誤検出を数える。"""
    n = key["rows"]
    planted_rows = {r for e in key["errors"] for r in e["rows"]}
    res: dict = {"members": {}, "team": {}}
    team_flag: set[int] = set()
    for name, text in outputs.items():
        fl = set(flagged_rows(text, n))
        team_flag |= fl
        scope = MEMBERS[name]["scope"]
        mine = [e for e in key["errors"] if e["kind"] == scope]
        caught = [e["id"] for e in mine if fl & set(e["rows"])]
        missed = [e["id"] for e in mine if not (fl & set(e["rows"]))]
        other = [e["id"] for e in key["errors"] if e["kind"] != scope and fl & set(e["rows"])]
        false_pos = sorted(r for r in fl if r not in planted_rows)
        reason_ok = [e["id"] for e in mine if e["id"] in caught
                     and any(reason_hit(text, e, r) for r in e["rows"] if r in fl)]
        res["members"][name] = {"scope": scope, "flagged": sorted(fl), "caught": caught, "missed": missed,
                                "caught_other_scope": other, "false_positive_rows": false_pos,
                                "reason_ok": reason_ok,
                                "decoys_hit": sorted(r for r in fl if r in key["decoys"])}
    all_ids = [e["id"] for e in key["errors"]]
    t_caught = [e["id"] for e in key["errors"] if team_flag & set(e["rows"])]
    res["team"] = {"planted": len(all_ids), "caught": t_caught,
                   "missed": [i for i in all_ids if i not in t_caught],
                   "false_positive_rows": sorted(r for r in team_flag if r not in planted_rows)}
    return res


def score_line(sc: dict) -> str:
    t = sc["team"]
    parts = [f"チーム: 仕込み{t['planted']}件 → 捕捉{len(t['caught'])}・見落とし{len(t['missed'])}"
             f"（{'・'.join(t['missed']) or 'なし'}）・誤検出{len(t['false_positive_rows'])}"
             f"（行{'・'.join(map(str, t['false_positive_rows'])) or 'なし'}）"]
    for name, m in sc["members"].items():
        parts.append(f"{name}（{m['scope']}）: 捕捉{len(m['caught'])}・見落とし{len(m['missed'])}"
                     f"・誤検出{len(m['false_positive_rows'])}・理由まで合った{len(m['reason_ok'])}")
    return "\n".join(parts)


# ── 試運転 ────────────────────────────────────────────────────

GINPU_PROMPT = """あなたは村の消防チームの一員、銀風です。役は「形の一次ふるい」です。
下の点検票を読んで、形の間違いがある行を挙げてください。
形の間違いとは、次のようなものです。
- 日付が YYYY-MM-DD の形になっていない・存在しない日付
- 欄が空
- 判定が「良」「不良」「要是正」以外
- 数量が1以上の整数でない
- 機器No.が別の行と同じ

年数の計算や、内容が正しいかどうかは、神楽が見ます。あなたは見なくてかまいません。
断定しなくてよいです。怪しい行を挙げるだけにしてください。

出力の形（1行に1つ）:
行3: 理由を短く
怪しい所が無ければ「問題なし」とだけ書いてください。

=== 点検票 ===
{sheet}
=== ここまで ===
"""

GINPU_EYES_PROMPT = """あなたは村の消防チームの一員、銀風です。役は「形の一次ふるい」です。
画像は点検票の写真です。画像の文字を読んで、形の間違いがある行を挙げてください。
形の間違いとは、日付が YYYY-MM-DD の形でない・存在しない日付、欄が空、判定が「良」「不良」「要是正」以外、
数量が1以上の整数でない、機器No.が別の行と同じ、のようなものです。
年数の計算や内容の正しさは神楽が見るので、見なくてかまいません。断定せず、怪しい行を挙げるだけにしてください。

出力の形（1行に1つ）:
行3: 理由を短く
怪しい所が無ければ「問題なし」とだけ書いてください。
"""

KAGURA_PROMPT = """あなたは村の消防チームの一員、神楽です。役は「内容の突き合わせ」です。
下の点検票を読んで、内容が合わない行を挙げてください。見る点は次のとおりです。
- 製造年が設置年より後になっていないか
- 消火器は、製造から10年を超えているのに「良」になっていないか（点検日は票の頭にあります）
- 前回点検から今回点検までが、6か月ごとの周期から大きく外れていないか
- 合計の本数が、表の内訳と合っているか

計算が要る所は、あなたが結論を出す必要はありません。「怪しい」と挙げるだけで構いません（確定は人がします）。
形の間違い（日付の形・空欄・選択肢外・数量の形・番号の重複）は銀風が先に見ています。
銀風が挙げた行は下にあります。見落としがありそうなら、あなたが足してもかまいません。

出力の形（1行に1つ）:
行4: 理由を短く
怪しい所が無ければ「問題なし」とだけ書いてください。

=== 点検票 ===
{sheet}
=== ここまで ===

=== 銀風が挙げた行 ===
{ginpu}
=== ここまで ===
"""


# ── ムスビのお題（形のふるい：元と取り込みの突き合わせ） ─────────────────

ODAI_PROMPT = """あなたは村の消防チームの一員、銀風です。役は「形の一次ふるい」です。
ムスビから、次のお題が届きました。

{body}

答え方（守ってください）:
- 1行に1つ、次の形で、表の全部の行に答える。
    行1: 同じ
    行5: 違う（どこが違うか10字以内）
    行9: 分からない
- 答えは「同じ」「違う」「分からない」のどれか1つ。
- 判定はしない。形が引っかかった所を挙げるだけ。
- 計算や直しはしなくてよい。
"""


ODAI_PROMPT_KAGURA = """あなたは村の消防チームの一員、神楽です。役は「内容の突き合わせ」です。
ムスビから、次のお題が届きました。

{body}

答え方（守ってください）:
- 元と内容が違う所だけを、1つにつき1行で、次の形で書く。
    元の行： {{行の手がかり}} ／ 元： {{値}} ／ 取り込み： {{値}}
- 行が丸ごと無い場合も、違う所として挙げる。
- 違わない所、迷う所は書かない。違う所が1つも無ければ「差分なし」とだけ書く。
- 判定はしない。直さない。計算の結論は出さない。
"""


def odai_owner(body: str) -> str:
    """お題の「担当：」の名前（銀風／神楽）。無ければ銀風（お題001の形）。"""
    m = re.search(r"担当[:：]\s*(銀風|神楽)", body or "")
    return m.group(1) if m else "銀風"


def odai_kagura_lines(text: str) -> list[str]:
    t = unicodedata.normalize("NFKC", text or "")
    return [ln.strip() for ln in t.splitlines() if re.match(r"^\s*(?:[-*・•]\s*)?元の行\s*[:：]", ln)]


def odai_files() -> dict[str, Path]:
    """お題の番号 → ファイル。kyozai_repo 側が先。"""
    out: dict[str, Path] = {}
    for d in reversed(ODAI_DIRS):                       # 後ろの棚から入れて、前の棚で上書き
        if d.is_dir():
            for p in sorted(d.glob("odai-*.md")):
                m = re.fullmatch(r"odai-(\d+)\.md", p.name)
                if m:
                    out[m.group(1)] = p
    return out


def odai_pending() -> list[str]:
    done = {p.stem.replace("odai-", "") for p in ODAI_DONE_DIR.glob("odai-*.json")} if ODAI_DONE_DIR.exists() else set()
    return [n for n in sorted(odai_files()) if n not in done]


def odai_rows(body: str) -> list[int]:
    """お題の表の行番号（| 1 | 物件名 | … の頭の数字）。"""
    rows = []
    for ln in body.splitlines():
        m = re.match(r"^\|\s*(\d{1,3})\s*\|", ln)
        if m:
            rows.append(int(m.group(1)))
    return rows


def odai_answers(text: str, rows: list[int]) -> dict[int, str]:
    """銀風の答えから、行ごとの「同じ/違う/分からない」を読み取る（読み取れた行だけ）。"""
    t = unicodedata.normalize("NFKC", text or "")
    ans: dict[int, str] = {}
    for ln in t.splitlines():
        # 「行1: 同じ」「1. 同じ」「1：同じ」「- 1) 同じ」など、行頭の番号のあとに答えが来る形を全部読む
        m = re.match(r"^\s*(?:[-*・•]\s*)?(?:行\s*)?(\d{1,3})\s*[.．:：、)）]?\s*(同じ|違う|分からない)", ln)
        if m and int(m.group(1)) in rows and int(m.group(1)) not in ans:
            ans[int(m.group(1))] = m.group(2)
    return ans


def odai(num: str = "", dry: bool = False) -> int:
    pend = odai_pending()
    if num:
        if num not in odai_files():
            print(f"[shobo] お題{num}が見つかりません（棚: {' / '.join(str(d) for d in ODAI_DIRS)}）")
            return 1
        pend = [num]
    if not pend:
        print("[shobo] 未回答のお題はありません")
        return 0
    n = pend[0]
    body = odai_files()[n].read_text(encoding="utf-8")
    who = odai_owner(body)
    rows = odai_rows(body)
    rec: dict = {"at": now_str(), "odai": n, "who": who, "ok": False, "error": ""}
    try:
        if who == "神楽":
            raw = ("元の行： 点検日 ／ 元： 2026年11月12日 ／ 取り込み： 2026年12月11日" if dry else
                   parse_reply(ask(MEMBERS["神楽"]["model"], ODAI_PROMPT_KAGURA.format(body=body))))
        else:
            raw = ("行1: 同じ\n行4: 違う（空欄）\n行5: 違う（桁）" if dry else
                   parse_reply(ask(MEMBERS["銀風"]["model"], ODAI_PROMPT.format(body=body))))
        if not raw or has_repetition(raw):
            rec["error"] = "表の文なし" if not raw else "繰り返しのため未掲載"
            memo_append(who, f"【お題{n}】読める形で書けなかった（{rec['error']}）")
        else:
            memo_append(who, f"【お題{n}】{'内容の突き合わせ' if who == '神楽' else '形のふるい'}\n\n{raw}")
            if who == "神楽":
                diffs = odai_kagura_lines(raw)
                memo_append("コード", f"【お題{n}・読み取り】挙げられた差分は{len(diffs)}件"
                                      f"{'（「差分なし」と答えた）' if not diffs and '差分なし' in raw else ''}。"
                                      "正誤は数えない（採点はムスビ）。")
                rec["diffs"] = len(diffs)
            else:
                ans = odai_answers(raw, rows)
                missing = [r for r in rows if r not in ans]
                memo_append("コード", f"【お題{n}・読み取り】表{len(rows)}行のうち、答えが読み取れたのは{len(ans)}行"
                                      f"（同じ{sum(v == '同じ' for v in ans.values())}・違う{sum(v == '違う' for v in ans.values())}"
                                      f"・分からない{sum(v == '分からない' for v in ans.values())}）。"
                                      f"読み取れなかった行: {'・'.join(map(str, missing)) or 'なし'}。"
                                      "正誤は数えない（採点はムスビ）。")
                rec["answers"] = {str(k): v for k, v in sorted(ans.items())}
                print(f"[shobo] お題{n}: {len(ans)}/{len(rows)}行に答えた")
            rec["ok"] = not dry
            rec["raw"] = raw
            if who == "神楽":
                print(f"[shobo] お題{n}（神楽）: 差分{rec.get('diffs', 0)}件")
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        print(f"[shobo] お題{n}: 失敗 — {rec['error']}")
    if not dry and who == "銀風":
        release_vl_memory()
    log({k: v for k, v in rec.items() if k not in ("raw",)})
    if rec["ok"]:
        ODAI_DONE_DIR.mkdir(parents=True, exist_ok=True)
        (ODAI_DONE_DIR / f"odai-{n}.json").write_text(
            json.dumps({**rec, "body": body}, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        print("[shobo] ok")
        deliver()
        return 0
    return 0 if dry else 1


def reparse(n: str) -> int:
    """解いたお題の答え（控え）を、いまの読み取りでやり直し、訂正の行を足す。メモ帳の元の行は消さない（追記のみ）。"""
    p = ODAI_DONE_DIR / f"odai-{n}.json"
    if not p.exists():
        print(f"[shobo] お題{n}の控えが見つかりません（{p}）")
        return 1
    d = json.loads(p.read_text(encoding="utf-8"))
    if d.get("who", "銀風") != "銀風":
        print("[shobo] 読み取りの直し対象は、銀風のお題（行ごとの答え）だけです")
        return 0
    rows = odai_rows(d["body"])
    ans = odai_answers(d.get("raw", ""), rows)
    missing = [r for r in rows if r not in ans]
    memo_append("コード", f"【お題{n}・読み取りの訂正】先の「読み取り」の行は、読み取りの型が銀風の書き方（「1. 同じ」）に合っておらず、"
                          f"誤りでした。直した読み取りでは、表{len(rows)}行のうち{len(ans)}行を読み取れました"
                          f"（同じ{sum(v == '同じ' for v in ans.values())}・違う{sum(v == '違う' for v in ans.values())}"
                          f"・分からない{sum(v == '分からない' for v in ans.values())}）。"
                          f"読み取れなかった行: {'・'.join(map(str, missing)) or 'なし'}。正誤は数えない（採点はムスビ）。")
    d["answers"] = {str(k): v for k, v in sorted(ans.items())}
    d["reparsed_at"] = now_str()
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"[shobo] お題{n}: 読み取り直し {len(ans)}/{len(rows)}行")
    deliver()
    return 0


def deliver() -> None:
    """終わった所で配達に相乗り（失敗しても何も起きない）。"""
    if DRY:
        return
    try:
        import deliver_now
        deliver_now.kick("消防チーム")
    except Exception:
        pass


def completed_runs() -> list[dict]:
    out = []
    if RESULT_DIR.exists():
        for p in sorted(RESULT_DIR.glob("*.json")):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                pass
    return out


def trial_due() -> bool:
    """空き時間の仕事として、まだ試運転をやるか（task_board の前提条件）。"""
    return len([r for r in completed_runs() if r.get("ok")]) < TRIAL_TARGET


def pick_sheet() -> str:
    cnt = {sid: 0 for sid in SHEETS}
    for r in completed_runs():
        if r.get("ok") and r.get("sheet") in cnt and not r.get("eyes"):
            cnt[r["sheet"]] += 1
    return min(sorted(cnt), key=lambda s: cnt[s])


def release_vl_memory() -> None:
    """銀風の番が終わったら VL を止める（神楽の8Bに VRAM を空ける）。自分が立てたときだけ。"""
    try:
        import llm_backend
        llm_backend._stop_if_owner()
    except Exception:
        pass


def trial(sid: str, eyes: bool = False, dry: bool = False) -> int:
    if not dry:
        make_sheets()
    key = sheet_key(sid)
    sheet = sheet_text(sid)
    png = TRIAL_DIR / f"{sid}.png"
    if eyes and not png.exists():
        print(f"[shobo] {sid}.png が無いので、目の試験はできません（--eyes なしなら動きます）")
        return 1
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rec: dict = {"at": now_str(), "sheet": sid, "eyes": eyes, "ok": False, "error": "", "outputs": {}}
    outputs: dict[str, str] = {}
    try:
        # 1. 銀風：形の一次ふるい
        if dry:
            g_text = "行5: 日付の月が13\n行6: 判定が空欄"
        else:
            g_raw = ask(MEMBERS["銀風"]["model"],
                        GINPU_EYES_PROMPT if eyes else GINPU_PROMPT.format(sheet=sheet),
                        png if eyes else None)
            g_text = parse_reply(g_raw)
        if not g_text or has_repetition(g_text):
            rec["note"] = "銀風: " + ("表の文なし" if not g_text else "繰り返しのため未掲載")
            g_memo = "（銀風は、読める形で書けなかった）"
        else:
            g_memo = g_text
        outputs["銀風"] = g_text if g_text and not has_repetition(g_text) else ""
        memo_append("銀風", f"【{sid}{'・写真' if eyes else ''}】形の一次ふるい\n\n{g_memo}")
        if not dry:
            release_vl_memory()
        # 2. 神楽：内容の突き合わせ（銀風が挙げた行を読んだうえで）
        if dry:
            k_text = "行3: 製造年が設置年より後"
        else:
            k_raw = ask(MEMBERS["神楽"]["model"], KAGURA_PROMPT.format(sheet=sheet, ginpu=g_memo))
            k_text = parse_reply(k_raw)
        if not k_text or has_repetition(k_text):
            k_memo = "（神楽は、読める形で書けなかった）"
            outputs["神楽"] = ""
        else:
            k_memo = k_text
            outputs["神楽"] = k_text
        memo_append("神楽", f"【{sid}】内容の突き合わせ\n\n{k_memo}")
        # 3. 採点（コード）
        sc = score(key, outputs)
        rec["outputs"] = outputs
        rec["score"] = sc
        rec["ok"] = bool(outputs["銀風"] or outputs["神楽"]) and not dry
        memo_append("コード", f"【{sid}{'・写真' if eyes else ''}の採点】\n\n{score_line(sc)}")
        print("[shobo] " + f"{sid}{'（写真）' if eyes else ''} の試運転")
        print(score_line(sc))
    except Exception as e:                       # 失敗しても、止まらず記録に残す
        rec["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        print(f"[shobo] 失敗 — {rec['error']}")
    log({k: v for k, v in rec.items() if k != "outputs"})
    if rec["ok"]:
        RESULT_DIR.mkdir(parents=True, exist_ok=True)
        (RESULT_DIR / f"{stamp}_{sid}{'_eyes' if eyes else ''}.json").write_text(
            json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        print("[shobo] ok")                      # task_board の ok_marker
        deliver()
        return 0
    return 0 if dry else 1


def status() -> int:
    runs = [r for r in completed_runs() if r.get("ok")]
    print(f"置き場所: {SHOBO_DIR}")
    print(f"完了した試運転: {len(runs)}回 / 目標{TRIAL_TARGET}回（目標まで空き時間に出る）  今は{'まだやる' if trial_due() else '目標に達した'}")
    for r in runs:
        t = r["score"]["team"]
        print(f"  {r['at']} {r['sheet']}{'（写真）' if r.get('eyes') else ''}: 捕捉{len(t['caught'])}/{t['planted']}"
              f"・見落とし{len(t['missed'])}・誤検出{len(t['false_positive_rows'])}")
    return 0


def main(argv: list[str]) -> int:
    global DRY
    ap = argparse.ArgumentParser(description="消防チーム（銀風＋神楽）")
    ap.add_argument("cmd", nargs="?", default="status", choices=["status", "trial", "odai", "reparse", "make-sheets"])
    ap.add_argument("num", nargs="?", default="", help="odai のとき、お題の番号（例 001）")
    ap.add_argument("--sheet", default="")
    ap.add_argument("--eyes", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "make-sheets":
        make_sheets(force=a.force)
        print(f"[shobo] 点検票を用意しました: {TRIAL_DIR}")
        return 0
    DRY = a.dry_run
    if a.cmd == "odai":
        return odai(a.num, dry=a.dry_run)
    if a.cmd == "reparse":
        return reparse(a.num or "001")
    if a.cmd == "trial":
        sid = a.sheet or pick_sheet()
        if sid not in SHEETS:
            print(f"[shobo] 知らない票: {sid}（{'・'.join(SHEETS)}）")
            return 1
        return trial(sid, eyes=a.eyes, dry=a.dry_run)
    return status()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
