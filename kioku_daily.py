"""記憶力ゲーム「さっきの足あと」を村の日課として回す（2026-12-11、上様の判断・ムスビの依頼）。

使い方（デーモンから）:
    python kioku_daily.py daily      … その曜日の番の子が1回ずつ遊ぶ。日曜は全員。日曜は最後に週のまとめも書く
    python kioku_daily.py summary    … 週のまとめだけ書き直す（手で回す用）
    python kioku_daily.py daily --who 夕凪,星月   … 試しに指定の子だけ

回し方:
    制作チーム（夕凪・星月・巌）は毎日1回。そのほかの11人は月〜土に1〜2人ずつ（各自週1回）、日曜は14人全員がそろう日。
    遊ぶのは統合版 seisaku/kioku/tougou/tadori.py（問4の「実物の見分け」あり）。
    実物の見分けの材料は、その子が感想文リレー（kansou_relay/）で実際に書いた文から1つ、別の子の文から1つ取る。
    自由メモ（中身は非公開）は材料に使わない。

記録:
    kioku_daily/scores.jsonl  … 1回＝1行（日付・子・RESULT・種類ごとの内訳・所要時間・画面のファイル名）
    kioku_daily/logs/         … 遊んだ画面
    kioku_daily/weekly/<日付>.md … 週のまとめ（日曜に書く。22:30 の配達で reports/kioku_daily/ へ）

守り:
    子を1人ずつ順に呼び、終わるたびに頭をおろす（Ollama は keep_alive 0、llama-server の頭は止める）。
    空きメモリが 3GB を切っていたら、少し待ってもだめならその子は飛ばして記録に残す。
    失敗しても rc=0 で返し、デーモンの後ろの予定を止めない。モデルの出力はゲームへの答えとして渡すだけで、実行はしない。
"""
from __future__ import annotations

import ctypes
import json
import queue
import random
import re
import subprocess
import sys
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent
GAME = ROOT / "seisaku" / "kioku" / "tougou" / "tadori.py"
KANSOU = ROOT / "kansou_relay"
OUT = ROOT / "kioku_daily"
SCORES = OUT / "scores.jsonl"
LOGS = OUT / "logs"
WEEKLY = OUT / "weekly"
OLLAMA = "http://localhost:11434/api/generate"

try:
    import llm_backend
    _post = llm_backend.post
except Exception:            # llm_backend が読めなくても Ollama 直通で回す
    llm_backend = None
    _post = requests.post

# 名簿とモデルは free_memo.py の RESIDENTS と同じ（巌・文爺・銀風は llm_backend が llama-server へ回す）
MODELS = {
    "神楽": "hf.co/mmnga/Llama-3.1-Swallow-8B-Instruct-v0.5-gguf:latest", "理明": "qwen3:14b", "愛慧": "llama3.1:8b",
    "文爺": "deepseek-r1:32b", "錬閃": "qwen2.5-coder:14b", "否問": "hf.co/LiquidAI/LFM2.5-8B-A1B-GGUF:Q4_K_M",
    "巌": "granite-code:8b", "夕凪": "sougoshitsumon:latest", "星月": "qwen2.5-coder:7b", "磐礎": "gemma3:4b",
    "青空": "qwen2.5-coder:3b", "翠風": "qwen2.5:3b", "蒼電": "nanbeige/Nanbeige4.3-3B:q6_k", "銀風": "hf.co/LiquidAI/LFM2.5-1.2B-JP-GGUF:Q8_0",
}
TEAM = ["夕凪", "星月", "巌"]
# 月=0 … 日=6。日曜は全員。文爺は1回が長いので土曜に1人で。
ROTA = {0: ["神楽", "磐礎"], 1: ["理明", "青空"], 2: ["愛慧", "翠風"], 3: ["錬閃", "蒼電"], 4: ["否問", "銀風"], 5: ["文爺"]}
ORDER = list(MODELS)          # 日曜の順番（名簿順）。制作チームは最後にまとめる
RULE = "返事は答えだけを1行で書いてください。説明はいりません。"
KINDS = ["そのまま", "見分ける", "順番", "実物"]


def log(msg: str) -> None:
    print(f"[kioku_daily {datetime.now():%H:%M:%S}] {msg}", flush=True)


def free_ram_gb() -> float:
    class M(ctypes.Structure):
        _fields_ = [("l", ctypes.c_ulong), ("m", ctypes.c_ulong), ("t", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong),
                    ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong), ("tv", ctypes.c_ulonglong),
                    ("av", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
    m = M(); m.l = ctypes.sizeof(M)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.a / 2**30


# ── 実物の見分けの材料（感想文リレーの本文から、その子が書いた一文） ─────────────
def _sentences(text: str) -> list[str]:
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith(("#", "-", "*", ">", "|", "【", "（", "(")):
            continue
        for s in re.split(r"(?<=[。！？])", ln):
            s = s.strip()
            if 15 <= len(s) <= 60 and s.endswith(("。", "！", "？")) and not re.search(r"[A-Za-zＡ-Ｚａ-ｚ]|\*\*|`", s):
                out.append(s)
    return out


def writings() -> dict[str, list[str]]:
    pool: dict[str, list[str]] = defaultdict(list)
    for f in KANSOU.glob("*/*.md"):
        if ".part" in f.name:
            continue
        who = re.sub(r"^\d+-", "", f.stem).replace("-reply", "")
        if who in MODELS:
            pool[who] += _sentences(f.read_text(encoding="utf-8", errors="ignore"))
    return pool


# ── 1回遊ぶ ─────────────────────────────────────────────────
def first_line(s: str) -> str:
    s = re.sub(r"<think>.*?</think>", "", s or "", flags=re.DOTALL).split("<think>")[0]
    return next((ln.strip()[:120] for ln in s.splitlines() if ln.strip()), "わからない")


def ask(model: str, screen: str) -> str:
    prompt = ("あなたはテキストのゲームを遊んでいます。これまでの画面：\n" + screen[-3000:]
              + "\n\n今聞かれていることに答えてください。" + RULE)
    for _ in range(3):
        r = _post(OLLAMA, json={"model": model, "prompt": prompt, "stream": False,
                                "options": {"temperature": 0.7, "num_predict": 600, "num_ctx": 4096}}, timeout=900)
        if r.status_code < 500:
            break
        time.sleep(5)
    return first_line((r.json() or {}).get("response", ""))


def unload(model: str) -> None:
    try:
        hit = llm_backend._find(model) if llm_backend else None
        if hit:
            llm_backend.stop_server(hit[1])
        else:
            requests.post(OLLAMA, json={"model": model, "keep_alive": 0}, timeout=60)
    except Exception as e:
        log(f"頭をおろせなかった（{model}）: {type(e).__name__}")


def play(who: str, pool: dict[str, list[str]]) -> tuple[str, bool]:
    own = pool.get(who) or []
    others = [s for k, v in pool.items() if k != who for s in v]
    args = [random.choice(own), random.choice(others)] if own and others else []
    p = subprocess.Popen([sys.executable, "-u", "-X", "utf8", str(GAME), *args], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    q: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [q.put(c) for c in iter(lambda: p.stdout.read(1), "")], daemon=True).start()
    screen = ""
    for _ in range(12):
        quiet = time.time()
        while time.time() - quiet < 1.5:
            try:
                screen += q.get(timeout=0.1); quiet = time.time()
            except queue.Empty:
                if p.poll() is not None:
                    break
        if p.poll() is not None:
            break
        a = ask(MODELS[who], screen)
        screen += a + "\n"
        p.stdin.write(a + "\n"); p.stdin.flush()
    try:
        p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
    time.sleep(0.3)
    while not q.empty():
        screen += q.get()
    return screen, bool(args)


def record(who: str, screen: str, secs: float, real: bool, note: str = "") -> dict:
    res = re.findall(r"RESULT:\s*(\d+)/(\d+)", screen)
    parts = {k: [int(a), int(b)] for k, a, b in re.findall(r"(そのまま|見分ける|順番|実物) (\d+)/(\d+)", screen)}
    word = re.search(r"好きな言葉を1つ書いてください[:：]\s*([^\n]*)", screen)
    now = datetime.now()
    logname = ""
    if screen:
        logname = f"{now:%Y%m%d-%H%M%S}_{who}.txt"
        (LOGS / logname).write_text(screen, encoding="utf-8")
    rec = {"date": now.strftime("%Y-%m-%d"), "ts": now.astimezone().isoformat(timespec="seconds"), "player": who,
           "model": MODELS[who], "result": "/".join(res[-1]) if res else None, "parts": parts, "real": real,
           "word_line": (word.group(1).strip()[:80] if word else None), "secs": round(secs), "log": logname}
    if note:
        rec["note"] = note
    with SCORES.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def today_players(d: date) -> list[str]:
    if d.weekday() == 6:
        return [w for w in ORDER if w not in TEAM] + TEAM
    return ROTA.get(d.weekday(), []) + TEAM


def run_daily(who_list: list[str] | None) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    players = who_list or today_players(date.today())
    log(f"今日の番: {'・'.join(players)}")
    pool = writings()
    for who in players:
        waited = 0
        while free_ram_gb() < 3.0 and waited < 600:
            time.sleep(30); waited += 30
        if free_ram_gb() < 3.0:
            record(who, "", 0, False, note=f"空きメモリ不足で飛ばした（{free_ram_gb():.1f}GB）")
            log(f"{who}: 空きメモリ不足で飛ばした"); continue
        t = time.time()
        try:
            screen, real = play(who, pool)
            rec = record(who, screen, time.time() - t, real)
            log(f"{who}: RESULT {rec['result']} {rec['parts']} {rec['secs']}秒")
        except Exception as e:
            record(who, "", time.time() - t, False, note=f"失敗: {type(e).__name__}: {str(e)[:120]}")
            log(f"{who}: 失敗 {type(e).__name__}: {str(e)[:120]}")
        finally:
            unload(MODELS[who])


# ── 週のまとめ ──────────────────────────────────────────────
def load_scores() -> list[dict]:
    if not SCORES.exists():
        return []
    return [json.loads(ln) for ln in SCORES.read_text(encoding="utf-8").splitlines() if ln.strip()]


def week_start(dstr: str) -> date:
    d = date.fromisoformat(dstr)
    return d - timedelta(days=d.weekday())


def preamble(rec: dict) -> bool:
    """言葉の欄に、答えだけでなく文（前置き・説明）を書いた回。『答えだけを1行で』の読み違いの目安。"""
    w = rec.get("word_line") or ""
    return len(w) > 12 or bool(re.search(r"[。です]|申し訳|私は", w))


def write_summary(end: date | None = None) -> Path:
    WEEKLY.mkdir(parents=True, exist_ok=True)
    end = end or date.today()
    start = end - timedelta(days=6)
    allrec = [r for r in load_scores() if r.get("result")]
    week = [r for r in allrec if start.isoformat() <= r["date"] <= end.isoformat()]
    L = [f"# 記憶力ゲームの日課 週のまとめ（{start}〜{end}）", "",
         "遊んだゲーム：統合版「さっきの足あと」（問4に実物の見分けあり。材料は感想文リレーの本人の文）。",
         "「読み違い」は、言葉の欄に答えだけでなく文（前置き・説明）を書いた回の数。", "",
         "## 子ごとの合計（この週）", "",
         "| 子 | 回数 | 合計 | そのまま | 見分ける | 順番 | 実物 | 読み違い |", "|---|---|---|---|---|---|---|---|"]
    by = defaultdict(list)
    for r in week:
        by[r["player"]].append(r)
    for who in ORDER:
        rs = by.get(who)
        if not rs:
            L.append(f"| {who} | 0 | – | – | – | – | – | – |"); continue
        s = {k: [0, 0] for k in KINDS}
        for r in rs:
            for k, (a, b) in r["parts"].items():
                s[k][0] += a; s[k][1] += b
        tot = [sum(v[0] for v in s.values()), sum(v[1] for v in s.values())]
        cells = [f"{s[k][0]}/{s[k][1]}" if s[k][1] else "–" for k in KINDS]
        L.append(f"| {who} | {len(rs)} | {tot[0]}/{tot[1]} | " + " | ".join(cells)
                 + f" | {sum(preamble(r) for r in rs)}/{len(rs)} |")
    skipped = [r for r in load_scores() if not r.get("result") and start.isoformat() <= r["date"] <= end.isoformat()]
    if skipped:
        L += ["", "飛ばした・失敗した回： " + "、".join(f"{r['date']} {r['player']}（{r.get('note', '')}）" for r in skipped)]
    # 推移：週ごとの順番当てと読み違い
    weeks = sorted({week_start(r["date"]) for r in allrec})
    L += ["", "## 推移（週ごと）", "", "順番当て（正解/問題数）：", "",
          "| 子 | " + " | ".join(f"{w:%m/%d}〜" for w in weeks) + " |", "|---|" + "---|" * len(weeks)]
    for who in ORDER:
        row = []
        for w in weeks:
            rs = [r for r in allrec if r["player"] == who and week_start(r["date"]) == w]
            a = sum(r["parts"].get("順番", [0, 0])[0] for r in rs); b = sum(r["parts"].get("順番", [0, 0])[1] for r in rs)
            row.append(f"{a}/{b}" if b else "–")
        L.append(f"| {who} | " + " | ".join(row) + " |")
    L += ["", "読み違い（回/遊んだ回）：", "", "| 子 | " + " | ".join(f"{w:%m/%d}〜" for w in weeks) + " |",
          "|---|" + "---|" * len(weeks)]
    for who in ORDER:
        row = []
        for w in weeks:
            rs = [r for r in allrec if r["player"] == who and week_start(r["date"]) == w]
            row.append(f"{sum(preamble(r) for r in rs)}/{len(rs)}" if rs else "–")
        L.append(f"| {who} | " + " | ".join(row) + " |")
    out = WEEKLY / f"{end}.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    log(f"週のまとめ: {out}")
    return out


def main(argv: list[str]) -> int:
    try:
        cmd = argv[0] if argv else "daily"
        if cmd == "daily":
            who = None
            if "--who" in argv:
                who = [w for w in argv[argv.index("--who") + 1].split(",") if w in MODELS]
            run_daily(who)
            if who is None and date.today().weekday() == 6:
                write_summary()
        elif cmd == "summary":
            write_summary()
        else:
            print(__doc__)
    except Exception as e:
        log(f"止まった: {type(e).__name__}: {str(e)[:200]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
