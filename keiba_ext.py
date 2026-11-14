"""
keiba_ext.py — 外部の競馬予想サイトを取得して、外れも含めて全部記録する（LLMは使わない）

情報源（無料で見える範囲だけ。有料部分・動画・Xは対象外）:
  kuro : 黒の馬券師 https://keiba.love        中央は1〜6Rの全馬AI順位・勝率/連対率/複勝率。7R以降は有料なので無し
  nako : 天童なこ   https://ameblo.jp/nakochinmania/  重賞の調教診断・◎○▲☆△・買い目・根拠文
  uma  : ウマニティ https://umanity.jp        番組表の「予想オッズ」上位3頭（全レース）。着順もここから取る

記録は1頭1行の JSONL（EXT_PATH）。村人の予想（keiba_guild_ledger.jsonl）とは別ファイル。
  date / track / race / source / category / rank / horse_no / horse_name / result（レース後に埋まる）

守ること:
  - レース前にしか記録しない（終わったレース・過去日は記録しない）。当たりだけ拾わない。
  - 取得は1日数回まで。ホストごとの上限を FETCH_CAPS で縛り、超えたら取りに行かない。
  - 対象は中央(JRA)のみ。
"""
from __future__ import annotations

import os
import re
import json
import time
import datetime
import unicodedata
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

BASE_DIR = os.environ.get("YOSOUYA_DIR", r"C:\Users\USER\workspace\yosouya")
EXT_PATH = os.environ.get("KEIBA_EXT_PICKS", os.path.join(BASE_DIR, "keiba_ext_picks.jsonl"))
FETCHLOG_PATH = os.path.join(BASE_DIR, "keiba_ext_fetchlog.json")

SOURCES = {"kuro": "黒の馬券師", "nako": "天童なこ", "uma": "ウマニティ"}

PLACE_CODES = {
    "札幌": "01", "函館": "02", "福島": "03", "新潟": "04",
    "東京": "05", "中山": "06", "中京": "07", "京都": "08",
    "阪神": "09", "小倉": "10",
}
PLACE_NAMES = {v: k for k, v in PLACE_CODES.items()}

# keiba.love の競馬場ページ名 → 場名（中央のみ。地方は対象外）
KURO_SLUGS = {
    "sapporo": "札幌", "hakodate": "函館", "fukushima": "福島", "niigata": "新潟",
    "tokyo": "東京", "nakayama": "中山", "chukyo": "中京", "kyoto": "京都",
    "hanshin": "阪神", "kokura": "小倉",
}

# 1日にそのホストへ取りに行ってよい回数（サイトに負荷をかけない）
FETCH_CAPS = {"keiba.love": 8, "ameblo.jp": 3, "umanity.jp": 4}
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_last_fetch_at = 0.0


def _log(msg: str) -> None:
    print(f"[keiba_ext] {msg}", flush=True)


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").strip()


# ── 取得（回数制限つき） ─────────────────────────────────────────

def _fetch(url: str) -> str | None:
    """1ページ取得。ホストごとの1日上限を超えていたら取りに行かず None。"""
    global _last_fetch_at
    host = urlparse(url).hostname or ""
    cap_key = next((k for k in FETCH_CAPS if host == k or host.endswith("." + k)), None)
    today = datetime.date.today().isoformat()
    log: dict = {}
    try:
        with open(FETCHLOG_PATH, encoding="utf-8") as f:
            log = json.load(f)
    except Exception:
        log = {}
    day = log.get(today, {})
    if cap_key and day.get(cap_key, 0) >= FETCH_CAPS[cap_key]:
        _log(f"取得上限に達したので取りません: {cap_key} ({day.get(cap_key)}回/日)")
        return None
    wait = 2.0 - (time.time() - _last_fetch_at)
    if wait > 0:
        time.sleep(wait)
    try:
        r = requests.get(url, headers={"User-Agent": _UA, "Accept-Language": "ja,en;q=0.8"}, timeout=20)
        _last_fetch_at = time.time()
    except Exception as e:
        _log(f"取得失敗 {url}: {e}")
        return None
    finally:
        if cap_key:
            day[cap_key] = day.get(cap_key, 0) + 1
            os.makedirs(BASE_DIR, exist_ok=True)
            with open(FETCHLOG_PATH, "w", encoding="utf-8") as f:
                json.dump({today: day}, f, ensure_ascii=False)   # 今日ぶんだけ持つ
    if r.status_code != 200:
        _log(f"取得失敗 {url}: HTTP {r.status_code}")
        return None
    r.encoding = "utf-8"
    return r.text


# ── 黒の馬券師 ───────────────────────────────────────────────────

def parse_kuro_index(html: str, date_str: str) -> dict:
    """
    トップページから対象日の中央の競馬場ページと「予想の一覧」（鉄板軸馬/勝負馬/穴馬）を拾う。
    戻り値: {"venues": [{"track", "url"}], "tags": [{"track","race","category","horse_no","horse_name"}]}
    """
    soup = BeautifulSoup(html, "html.parser")
    out = {"venues": [], "tags": []}
    h2 = soup.find("h2", id=f"d{date_str}")
    if not h2:
        return out
    for sib in h2.find_next_siblings():
        if sib.name == "h2":
            break
        cls = sib.get("class") or []
        if "vgrid" in cls:
            for a in sib.find_all("a", href=True):
                m = re.search(rf"{date_str}/([a-z]+)\.html", a["href"])
                if m and m.group(1) in KURO_SLUGS:
                    out["venues"].append({"track": KURO_SLUGS[m.group(1)],
                                          "url": f"https://keiba.love/{date_str}/{m.group(1)}.html"})
        elif "summ" in cls:
            for row in sib.find_all("div", class_="srow"):
                tag = row.find("span", class_="tag")
                category = tag.get_text(strip=True) if tag else ""
                for a in row.find_all("a", href=True):
                    m = re.search(rf"{date_str}/([a-z]+)\.html#r(\d+)", a["href"])
                    if not m or m.group(1) not in KURO_SLUGS:
                        continue   # 地方は対象外
                    for sp in a.find_all("span"):
                        sp.decompose()   # 的中/不的中の表示を除く
                    b = a.find("b")
                    if b:
                        b.decompose()
                    hm = re.match(r"◎?\s*(\d+)\s*(.+)", _norm(a.get_text(" ", strip=True)))
                    if hm:
                        out["tags"].append({"track": KURO_SLUGS[m.group(1)], "race": f"{int(m.group(2)):02d}",
                                            "category": category, "horse_no": int(hm.group(1)),
                                            "horse_name": hm.group(2).strip()})
    return out


def parse_kuro_venue(html: str) -> list[dict]:
    """
    競馬場ページ → [{"race": "01", "finished": bool, "horses": [{no, name, rank, win, quinella, place}]}]
    着順が入っているレースは finished=True（終わったレースなので記録しない）。
    """
    soup = BeautifulSoup(html, "html.parser")
    races = []
    for sec in soup.find_all("section", class_="race"):
        m = re.match(r"r(\d+)$", sec.get("id") or "")
        table = sec.find("table")
        if not m or not table:
            continue
        heads = [th.get_text(strip=True) for th in table.find_all("th")]
        has_finish_col = any("着順" in h for h in heads)
        horses, finished = [], False
        for tr in table.find_all("tr"):
            if not tr.find("td"):
                continue   # 見出し行
            tds = [c.get_text(strip=True) for c in tr.find_all(["td", "th"])]   # AI順位だけ th で入っている
            if len(tds) < 7 or not tds[1].isdigit():
                continue
            def pct(s: str):
                try:
                    return float(s.rstrip("%"))
                except ValueError:
                    return None
            horses.append({
                "no": int(tds[1]), "name": tds[2],
                "rank": int(tds[3]) if tds[3].isdigit() else None,
                "win": pct(tds[4]), "quinella": pct(tds[5]), "place": pct(tds[6]),
            })
            if has_finish_col and len(tds) >= 8 and tds[7]:
                finished = True
        if horses:
            races.append({"race": f"{int(m.group(1)):02d}", "finished": finished, "horses": horses})
    return races


# ── 天童なこ ─────────────────────────────────────────────────────

_CIRCLED = {chr(0x2460 + i): i + 1 for i in range(20)}
_MARKS = {"◎": "◎", "◯": "○", "○": "○", "〇": "○", "▲": "▲", "☆": "☆", "★": "☆", "△": "△"}


def parse_nako(html: str) -> dict:
    """
    ブログのトップ（最新記事が全文載る）→
      {"entry_url", "created"(YYYY-MM-DD), "title",
       "blocks": [{"hint", "marks": [{"mark","no","name"}], "training": {馬番: 評価}, "training_top": [{"grade","name"}],
                   "comment", "bets"}]}
    ◎に馬番が付いている予想ブロックだけ拾う（YouTube誘導だけのレースは予想が無いので出てこない）。
    """
    soup = BeautifulSoup(html, "html.parser")
    out = {"entry_url": "", "created": "", "title": "", "blocks": []}
    a = soup.find("a", href=re.compile(r"/nakochinmania/entry-\d+\.html"))
    if a:
        out["entry_url"] = "https://ameblo.jp" + a["href"] if a["href"].startswith("/") else a["href"]
    m = re.search(r'"entry_created_datetime":"(\d{4}-\d{2}-\d{2})', html)
    if m:
        out["created"] = m.group(1)
    t = soup.find(class_="skin-entryTitle")
    if t:
        out["title"] = t.get_text(" ", strip=True)
    body = soup.find(id="entryBody") or soup.find(class_="skin-entryBody")
    if not body:
        return out
    for h in body.find_all(["h1", "h2", "h3", "h4"]):
        h.string = "§H§" + h.get_text(" ", strip=True)
    for br in body.find_all("br"):
        br.replace_with("\n")
    raw_lines = [l.strip().replace("\u200b", "") for l in body.get_text("\n").split("\n")]
    lines = [l for l in raw_lines if l]

    # 「全頭調教診断」ごとに1レース。次の「全頭調教診断」か見出し(§H§)が来たら終わり。
    starts = [i for i, l in enumerate(lines) if "全頭調教診断" in l]
    for si, start in enumerate(starts):
        end = starts[si + 1] if si + 1 < len(starts) else len(lines)
        for j in range(start + 1, end):
            if lines[j].startswith("§H§"):
                end = j
                break
        hint = ""
        for j in range(start - 1, -1, -1):
            if lines[j].startswith("§H§"):
                hint = lines[j][3:].strip()
                break
        blk = lines[start:end]
        block = {"hint": hint, "marks": [], "training": {}, "training_top": [], "comment": "", "bets": ""}

        text = "\n".join(blk)
        for gm in re.finditer(r"第\s*[１２３123]\s*位\s*([SABCＳＡＢＣ])\s*([^\s第]+)", text):
            block["training_top"].append({"grade": _norm(gm.group(1)), "name": gm.group(2).strip()})
        for l in blk:
            gm = re.match(r"([SABCＳＡＢＣ])\s*評価\s*(.+)", l)
            if gm:
                for ch in gm.group(2):
                    if ch in _CIRCLED:
                        block["training"][_CIRCLED[ch]] = _norm(gm.group(1))

        comment_lines, bet_lines = [], []
        seen_head = seen_marks = False
        for l in blk:
            n = _norm(l)
            mk = _MARKS.get(l[:1])
            if mk and mk != "△":
                mm = re.match(r"(\d{1,2})\s*(.+)", n[1:].strip())
                if mm:
                    block["marks"].append({"mark": mk, "no": int(mm.group(1)), "name": mm.group(2).strip()})
                    seen_marks = True
                elif mk == "◎":
                    seen_head = True       # 「◎馬名」だけの行 = 根拠文の見出し
                continue
            if mk == "△":
                for num in re.findall(r"\d{1,2}", n):
                    block["marks"].append({"mark": "△", "no": int(num), "name": ""})
                seen_marks = True
                continue
            if seen_marks:
                if re.search(r"\d", n) and len(bet_lines) < 6:
                    bet_lines.append(n)
            elif seen_head:
                comment_lines.append(n)
        block["comment"] = " ".join(comment_lines)[:300]
        block["bets"] = " / ".join(bet_lines)[:200]
        if any(mk["mark"] == "◎" for mk in block["marks"]):
            out["blocks"].append(block)
    return out


def match_nako_block(block: dict, horses: list[dict]) -> bool:
    """予想ブロックがこの出馬表のレースか。◎を含めて馬番と馬名が2頭以上一致したら同じレースとみなす。"""
    card = {int(h["umaban"]): _norm(h.get("name", "")) for h in horses if str(h.get("umaban", "")).isdigit()}
    named = [m for m in block["marks"] if m["name"]]
    hits = [m for m in named if card.get(m["no"]) == _norm(m["name"])]
    return len(hits) >= 2 and any(m["mark"] == "◎" for m in hits)


# ── ウマニティ ───────────────────────────────────────────────────

def _uma_code(href: str) -> tuple[str, str, str] | None:
    """race_8.php?code=YYYYMMDDPPKKDDRR → (date, place, race)"""
    m = re.search(r"code=(\d{8})(\d{2})\d{4}(\d{2})", href or "")
    return (m.group(1), m.group(2), m.group(3)) if m else None


def parse_uma_predicted(html: str) -> list[dict]:
    """番組表（これからのレース）→ [{"date","place","race","race_name","top": [{"no","name","odds"}]}]"""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for table in soup.find_all("table", class_="race_list_table_type03"):
        for tr in table.find_all("tr"):
            num = tr.find("td", class_="td_racenum")
            horse = tr.find("td", class_="td_horse")
            if not num or not horse or not num.find("a", href=True):
                continue
            key = _uma_code(num.find("a")["href"])
            if not key or key in seen or key[1] not in PLACE_NAMES:
                continue
            seen.add(key)
            nos = [d.get_text(strip=True) for d in horse.find_all("div", class_="framebox")]
            names = [a.get_text(strip=True) for a in horse.find_all("a")]
            odds_td = tr.find("td", class_="td_odds")
            odds = [s.get_text(strip=True) for s in odds_td.find_all("span")] if odds_td else []
            top = []
            for i, (no, name) in enumerate(zip(nos, names)):
                if not no.isdigit():
                    continue
                try:
                    o = float(odds[i])
                except (IndexError, ValueError):
                    o = None
                top.append({"no": int(no), "name": name, "odds": o})
            rn = tr.find("a", class_="racename")
            out.append({"date": key[0], "place": key[1], "race": key[2],
                        "race_name": rn.get_text(strip=True) if rn else "", "top": top})
    return out


def parse_uma_results(html: str) -> dict[tuple[str, str, str], list[dict]]:
    """番組表（終わった日）→ {(date, place, race): [{"no","name"} を1着,2着,3着の順に]}"""
    soup = BeautifulSoup(html, "html.parser")
    out: dict[tuple[str, str, str], list[dict]] = {}
    for table in soup.find_all("table", class_="race_list_table_type02"):
        for tr in table.find_all("tr"):
            num = tr.find("td", class_="td_racenum")
            if not num or not num.find("a", href=True):
                continue
            key = _uma_code(num.find("a")["href"])
            if not key or key in out:
                continue
            top3 = []
            for td in tr.find_all("td"):
                fb = td.find("div", class_="framebox")
                a = td.find("a")
                if fb and a and fb.get_text(strip=True).isdigit():
                    top3.append({"no": int(fb.get_text(strip=True)), "name": a.get_text(strip=True)})
            if len(top3) >= 3:
                out[key] = top3[:3]
    return out


def fetch_uma_results(date_str: str) -> dict[tuple[str, str, str], list[dict]]:
    html = _fetch(f"https://umanity.jp/racedata/race_5.php?date={date_str[:4]}/{date_str[4:6]}/{date_str[6:8]}")
    return parse_uma_results(html) if html else {}


# ── 記録 ─────────────────────────────────────────────────────────

def load_rows() -> list[dict]:
    rows = []
    if os.path.exists(EXT_PATH):
        with open(EXT_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        pass
    return rows


def _row_key(r: dict) -> tuple:
    return (r.get("date"), r.get("source"), r.get("track"), r.get("race"), r.get("category"),
            r.get("horse_no"), r.get("source_ref") if r.get("track") is None else None)


def _append_rows(rows: list[dict]) -> int:
    """まだ無い行だけ追記する（同じ日に2回走っても二重に記録しない）。"""
    if not rows:
        return 0
    have = {_row_key(r) for r in load_rows()}
    now = datetime.datetime.now().isoformat(timespec="seconds")
    new = []
    for r in rows:
        k = _row_key(r)
        if k in have:
            continue
        have.add(k)
        new.append({**r, "result": None, "recorded_at": now})
    if new:
        os.makedirs(os.path.dirname(EXT_PATH), exist_ok=True)
        with open(EXT_PATH, "a", encoding="utf-8") as f:
            for r in new:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(new)


def _row(date_str, track, race, source, category, rank, no, name, **extra) -> dict:
    return {"date": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}", "track": track, "race": race,
            "source": source, "category": category, "rank": rank, "horse_no": no, "horse_name": name, **extra}


def nako_rows(block: dict, date_str: str, track: str | None, race: str | None, ref: str,
              card: list[dict] | None = None) -> list[dict]:
    names = {}
    for h in card or []:
        try:
            names[int(h["umaban"])] = h.get("name", "")
        except (KeyError, TypeError, ValueError):
            pass
    rows = []
    for i, m in enumerate(block["marks"], 1):
        extra = {"comment": block.get("comment", ""), "bets": block.get("bets", "")} if m["mark"] == "◎" else {}
        rows.append(_row(date_str, track, race, "nako", m["mark"], i, m["no"], m["name"] or names.get(m["no"], ""),
                         source_ref=ref, race_hint=block.get("hint", ""), **extra))
    for no, grade in sorted(block["training"].items()):
        rows.append(_row(date_str, track, race, "nako", "調教診断", None, no, names.get(no, ""),
                         grade=grade, source_ref=ref, race_hint=block.get("hint", "")))
    for t in block["training_top"]:
        no = next((n for n, nm in names.items() if _norm(nm) == _norm(t["name"])), None)
        if no is not None and no not in block["training"]:
            rows.append(_row(date_str, track, race, "nako", "調教診断", None, no, t["name"],
                             grade=t["grade"], source_ref=ref, race_hint=block.get("hint", "")))
    return rows


def collect(date_str: str) -> dict:
    """
    対象日の3サイトを取得して記録する（天童なこは出馬表との突き合わせが要るので、ここでは取得とパースまで）。
    すでにその日・そのサイトの記録があれば取りに行かない。過去日は記録しない。
    戻り値: {"nako": parse_nako の結果 or None, "recorded": {source: 追記した行数}}
    """
    out = {"nako": None, "recorded": {}}
    if date_str < datetime.date.today().strftime("%Y%m%d"):
        _log(f"{date_str} は過去日なので外部サイトは記録しません")
        return out
    iso = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
    have = load_rows()
    have_src = {r["source"] for r in have if r.get("date") == iso}

    # ── 黒の馬券師 ──
    if "kuro" in have_src:
        _log("黒の馬券師: 記録済み（再取得しません）")
    else:
        rows = []
        html = _fetch("https://keiba.love/")
        idx = parse_kuro_index(html, date_str) if html else {"venues": [], "tags": []}
        for v in idx["venues"]:
            vh = _fetch(v["url"])
            for rc in (parse_kuro_venue(vh) if vh else []):
                if rc["finished"]:
                    _log(f"黒の馬券師: {v['track']}{rc['race']}R は着順が入っているので記録しません")
                    continue
                for h in rc["horses"]:
                    rows.append(_row(date_str, v["track"], rc["race"], "kuro", "AI順位", h["rank"], h["no"], h["name"],
                                     win=h["win"], quinella=h["quinella"], place=h["place"], source_ref=v["url"]))
        for t in idx["tags"]:
            rows.append(_row(date_str, t["track"], t["race"], "kuro", t["category"], 1, t["horse_no"],
                             t["horse_name"], source_ref="https://keiba.love/"))
        out["recorded"]["kuro"] = _append_rows(rows)
        _log(f"黒の馬券師: 競馬場{len(idx['venues'])} 記録{out['recorded']['kuro']}行")

    # ── ウマニティ ──
    if "uma" in have_src:
        _log("ウマニティ: 記録済み（再取得しません）")
    else:
        rows = []
        url = f"https://umanity.jp/racedata/race_5.php?date={date_str[:4]}/{date_str[4:6]}/{date_str[6:8]}"
        html = _fetch(url)
        for rc in (parse_uma_predicted(html) if html else []):
            if rc["date"] != date_str:
                continue
            for i, h in enumerate(rc["top"], 1):
                rows.append(_row(date_str, PLACE_NAMES[rc["place"]], rc["race"], "uma", "予想オッズ", i, h["no"],
                                 h["name"], odds=h["odds"], race_name=rc["race_name"], source_ref=url))
        out["recorded"]["uma"] = _append_rows(rows)
        _log(f"ウマニティ: 記録{out['recorded']['uma']}行")

    # ── 天童なこ（取得とパースだけ。記録は record_nako で） ──
    if "nako" in have_src:
        _log("天童なこ: 記録済み（再取得しません）")
        return out
    html = _fetch("https://ameblo.jp/nakochinmania/")
    nako = parse_nako(html) if html else None
    if nako:
        d = datetime.date(int(date_str[:4]), int(date_str[4:6]), int(date_str[6:8]))
        ok_dates = {d.isoformat(), (d - datetime.timedelta(days=1)).isoformat()}
        if nako["created"] not in ok_dates:
            _log(f"天童なこ: 最新記事は {nako['created'] or '日付不明'} のもの。対象日の予想ではないので使いません")
            nako = None
        elif any(r.get("source_ref") == nako["entry_url"] and r.get("track") is None for r in have):
            _log("天童なこ: この記事は対応レース不明として記録済み")
            nako = None
        else:
            _log(f"天童なこ: 予想ブロック{len(nako['blocks'])}件 ({nako['title'][:30]})")
    out["nako"] = nako
    return out


def by_race(date_str: str) -> dict[tuple[str, str], dict[str, list[dict]]]:
    """記録済みの対象日の行を {(場名, レース): {"kuro": [...], "nako": [...], "uma": [...]}} にまとめる。"""
    iso = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
    out: dict[tuple[str, str], dict[str, list[dict]]] = {}
    for r in load_rows():
        if r.get("date") != iso or r.get("track") is None or r.get("source") not in SOURCES:
            continue
        out.setdefault((r["track"], r["race"]), {s: [] for s in SOURCES})[r["source"]].append(r)
    return out


def record_nako(nako: dict | None, date_str: str, cards: dict[tuple[str, str], list[dict]]) -> dict:
    """
    天童なこの予想ブロックを出馬表と突き合わせて記録する。
    cards: {(場名, "11"): 出馬表の馬リスト}
    戻り値: {(場名, レース): ブロック}（記録できたもの）。対応レースが見つからないブロックは track=None で記録する。
    """
    matched: dict[tuple[str, str], dict] = {}
    if not nako:
        return matched
    rows = []
    for block in nako["blocks"]:
        key = next((k for k, horses in cards.items() if match_nako_block(block, horses)), None)
        if key:
            matched[key] = block
            rows += nako_rows(block, date_str, key[0], key[1], nako["entry_url"], cards[key])
        elif nako.get("created") != f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}":
            # 前日の記事で出馬表に合わない = 前日のレースの予想。終わったレースなので記録しない。
            _log(f"天童なこ: 前日の記事のブロック（見出し: {block['hint'] or 'なし'}）は対象日のレースではないので記録しません")
        else:
            _log(f"天童なこ: 対応レース不明のブロック（見出し: {block['hint'] or 'なし'}）。場・レース不明のまま記録します")
            rows += nako_rows(block, date_str, None, None, nako["entry_url"])
    n = _append_rows(rows)
    _log(f"天童なこ: 対応レース{len(matched)}件 記録{n}行")
    return matched


# ── 照合（レース後に result を埋める） ───────────────────────────

def resolve(results_by_date: dict[str, dict] | None = None) -> dict:
    """
    result が空の行に着順を入れる（"1" / "2" / "3" / "着外"）。結果がまだ無いレースは空のまま残す。
    場・レース不明の行は、日付が過ぎたら "照合不可" にする。
    results_by_date: {"YYYYMMDD": parse_uma_results の結果}（渡されなければ必要な日だけ取りに行く）
    """
    rows = load_rows()
    today = datetime.date.today()
    cutoff = (today - datetime.timedelta(days=10)).isoformat()
    pending = sorted({r["date"] for r in rows if r.get("result") is None and r.get("track")
                      and cutoff <= r.get("date", "") <= today.isoformat()})
    results_by_date = dict(results_by_date or {})
    n_resolved = n_missing = 0
    for iso in pending:
        ds = iso.replace("-", "")
        if ds not in results_by_date:
            results_by_date[ds] = fetch_uma_results(ds)
    for r in rows:
        if r.get("result") is not None:
            continue
        iso = r.get("date", "")
        if not r.get("track"):
            if iso < today.isoformat():
                r["result"] = "照合不可"
            continue
        res = results_by_date.get(iso.replace("-", ""), {})
        top3 = res.get((iso.replace("-", ""), PLACE_CODES.get(r["track"], ""), r["race"]))
        if not top3:
            n_missing += 1
            continue
        pos = next((i for i, h in enumerate(top3, 1) if h["no"] == r.get("horse_no")), None)
        r["result"] = str(pos) if pos else "着外"
        n_resolved += 1
    if n_resolved or any(r.get("result") == "照合不可" for r in rows):
        tmp = EXT_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, EXT_PATH)
    _log(f"外部サイト照合: 解決={n_resolved}行 未確定={n_missing}行")
    return {"n_resolved": n_resolved, "n_missing": n_missing, "results_by_date": results_by_date}


# ── 実績 ─────────────────────────────────────────────────────────

def _is_honmei(r: dict) -> bool:
    """そのサイトの本命（採点の対象）。黒=AI順位1位 / なこ=◎ / ウマニティ=予想オッズ1位"""
    s, c = r.get("source"), r.get("category")
    return ((s == "kuro" and c == "AI順位" and r.get("rank") == 1) or (s == "nako" and c == "◎")
            or (s == "uma" and c == "予想オッズ" and r.get("rank") == 1))


def site_stats() -> dict[str, dict]:
    """サイトごとの本命の実績（外れも全部数える）。{source: {"n", "win", "place", "win_rate", "place_rate"}}"""
    stats = {s: {"n": 0, "win": 0, "place": 0, "win_rate": None, "place_rate": None} for s in SOURCES}
    for r in load_rows():
        if not _is_honmei(r) or r.get("result") not in ("1", "2", "3", "着外"):
            continue
        st = stats[r["source"]]
        st["n"] += 1
        st["win"] += r["result"] == "1"
        st["place"] += r["result"] in ("1", "2", "3")
    for st in stats.values():
        if st["n"]:
            st["win_rate"] = round(st["win"] / st["n"] * 100, 1)
            st["place_rate"] = round(st["place"] / st["n"] * 100, 1)
    return stats


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(json.dumps(site_stats(), ensure_ascii=False, indent=1))
