"""
keiba_guild.py — 競馬ギルド：外部予想サイトを見たうえで、村人が相談して村の予想を1つ出す

流れ（run_day）:
  1. keiba_ext.collect で3サイトを取得し、外れも含めて全部記録する（keiba_ext_picks.jsonl）
  2. レースごとに出馬表（keiba.fetch_race_data）と外部サイトの予想を材料にして
       1巡目: 各村人が自分で 1着・2着・3着 を出す（主担当サイトを重く見る。他のサイトも見てよい）
       2巡目: 全員の1巡目を見せて相談し、各自が最終の 1着・2着・3着 を出し直す
       村の予想: 2巡目を点数化（1着3点・2着2点・3着1点）して上位3頭
  3. keiba_guild_ledger.jsonl に1レース1行で記録（既存の keiba_ledger.jsonl とは別。そちらは触らない）

レース後（resolve_all）:
  - 外部サイトの記録と村の記録に着順を入れる（ウマニティの番組表を1日1回）
  - 村人がサイトごとの実績を見て、自分のサイト信頼度を付け直す（keiba_site_trust.json）。最初は全サイト 1.0

時間: 夜間の 02:30 に走り、03:00 の神楽の夜間処理の前に切り上げる（BUDGET_MIN を過ぎたら次のレースを始めない）。
      外部サイトの記録は最初に済ませるので、時間切れでも記録は欠けない。
"""
from __future__ import annotations

import os
import re
import json
import time
import datetime
import concurrent.futures

import requests

import keiba as k
import keiba_ext as x

GUILD_LEDGER = os.environ.get("KEIBA_GUILD_LEDGER", os.path.join(x.BASE_DIR, "keiba_guild_ledger.jsonl"))
TRUST_PATH = os.environ.get("KEIBA_SITE_TRUST", os.path.join(x.BASE_DIR, "keiba_site_trust.json"))

BUDGET_MIN = float(os.environ.get("KEIBA_GUILD_BUDGET_MIN", "25"))   # この分数を過ぎたら次のレースを始めない
TRUST_MIN_N = 10        # 本命の実績がこの件数たまるまで、そのサイトの信頼度は動かさない
TRUST_STEP = 0.3        # 1回の更新で動かせる幅
TRUST_RANGE = (0.2, 3.0)

# primary = 主担当サイト（重く取り入れる。他を見るのは禁止しない）。無い村人は全部を同じように見る。
# only_with_primary = 主担当サイトに予想があるレースだけ参加する（文爺は32bで重く、天童なこは重賞だけなので）。
GUILD_MEMBERS = [
    {"kote": "[競]神楽", "model": "hf.co/mmnga/Llama-3.1-Swallow-8B-Instruct-v0.5-gguf:latest", "primary": "kuro"},
    {"kote": "[競]文爺", "model": "deepseek-r1:32b", "primary": "nako", "only_with_primary": True, "thinks": True},
    {"kote": "[競]錬閃", "model": "qwen2.5-coder:14b", "primary": "uma"},
    {"kote": "[競]理明", "model": "gemma3:4b", "primary": None},
    {"kote": "[競]否問", "model": "gemma3:4b", "primary": None},
    {"kote": "[競]夕凪", "model": "gemma3:4b", "primary": None},
    {"kote": "[競]銀風", "model": "gemma3:4b", "primary": None},
]

_FORMAT = "着順: N-N-N\n理由: 一言\n（N は馬番。1着-2着-3着 の順に、別々の馬を3頭、ハイフンでつなぐ）"
_PREFIX = "着順: "


def _log(msg: str) -> None:
    print(f"[keiba_guild] {msg}", flush=True)


# ── サイト信頼度 ─────────────────────────────────────────────────

def load_trust() -> dict:
    try:
        with open(TRUST_PATH, encoding="utf-8") as f:
            t = json.load(f)
    except Exception:
        t = {}
    t.setdefault("members", {})
    t.setdefault("history", [])
    for m in GUILD_MEMBERS:
        w = t["members"].setdefault(m["kote"], {})
        for s in x.SOURCES:
            w.setdefault(s, 1.0)      # 最初は3サイト同じ重み
    return t


def _save_trust(t: dict) -> None:
    os.makedirs(os.path.dirname(TRUST_PATH), exist_ok=True)
    tmp = TRUST_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(t, f, ensure_ascii=False, indent=1)
    os.replace(tmp, TRUST_PATH)


def _stats_text(stats: dict) -> str:
    lines = []
    for s, name in x.SOURCES.items():
        st = stats[s]
        if st["n"]:
            lines.append(f"{name}: 本命{st['n']}件 勝率{st['win_rate']}% 3着内率{st['place_rate']}%")
        else:
            lines.append(f"{name}: 実績まだなし")
    return "\n".join(lines)


def update_trust() -> dict:
    """村人ひとりずつ、サイトの実績を見せて信頼度を付け直させる。実績が足りないサイトは動かさない。"""
    stats = x.site_stats()
    ready = [s for s in x.SOURCES if stats[s]["n"] >= TRUST_MIN_N]
    if not ready:
        _log(f"信頼度更新: 実績が{TRUST_MIN_N}件たまったサイトがまだ無いので据え置き "
             f"({ {s: stats[s]['n'] for s in x.SOURCES} })")
        return {"updated": 0, "stats": stats}
    trust = load_trust()
    n_updated = 0
    for m in GUILD_MEMBERS:
        cur = trust["members"][m["kote"]]
        prompt = (
            f"あなたは競馬予想ギルドの「{m['kote']}」です。外部予想サイトの本命の実績（外れも全部数えたもの）は次の通りです。\n"
            f"{_stats_text(stats)}\n\n"
            f"今のあなたの信頼度: " + " / ".join(f"{x.SOURCES[s]} {cur[s]:.1f}" for s in x.SOURCES) + "\n"
            f"実績を見て、各サイトの信頼度を {TRUST_RANGE[0]}〜{TRUST_RANGE[1]} の数字で付け直してください（高いほど信頼）。\n\n"
            "出力形式（これだけ）:\n" + "\n".join(f"{name}: X.X" for name in x.SOURCES.values()) + "\n理由: 一言\n\n"
        )
        prefix = f"{x.SOURCES['kuro']}: "
        text = _generate(m, prompt + prefix, prefix)
        if text is None:
            continue
        new, changed, answered = dict(cur), False, False
        for s in ready:
            mm = re.search(rf"{re.escape(x.SOURCES[s])}\s*[:：]\s*(\d+(?:\.\d+)?)", text)
            if not mm:
                continue
            answered = True
            v = float(mm.group(1))
            v = max(cur[s] - TRUST_STEP, min(cur[s] + TRUST_STEP, v))      # 1回で動かしすぎない
            v = round(max(TRUST_RANGE[0], min(TRUST_RANGE[1], v)), 2)
            changed = changed or v != cur[s]
            new[s] = v
        if not answered:
            _log(f"信頼度 {m['kote']}: 回答を読み取れなかったので据え置き")
            continue
        rm = re.search(r"理由\s*[:：]\s*(.+)", text)
        trust["members"][m["kote"]] = new
        trust["history"].append({"at": datetime.datetime.now().isoformat(timespec="seconds"), "kote": m["kote"],
                                 "before": cur, "after": new, "reason": (rm.group(1).strip()[:120] if rm else ""),
                                 "stats": {s: [stats[s]["n"], stats[s]["win_rate"], stats[s]["place_rate"]]
                                           for s in x.SOURCES}})
        n_updated += changed
        _log(f"信頼度 {m['kote']}: {cur} → {new}")
    trust["history"] = trust["history"][-200:]
    trust["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    _save_trust(trust)
    return {"updated": n_updated, "stats": stats}


# ── 村人への問い合わせ ───────────────────────────────────────────

def _generate(member: dict, prompt: str, prefix: str) -> str | None:
    """Ollama に続きを書かせる。prefix を頭に付けた全文を返す。失敗は None。"""
    thinks = member.get("thinks", False)
    post = requests.post
    if member["model"] == "deepseek-r1:32b":   # 文爺だけ llm_backend 経由（新しい頭 Bonsai へ。2026-12-10）
        try:
            from llm_backend import post
        except Exception:
            pass
    try:
        r = post(
            k.OLLAMA_URL,
            json={"model": member["model"], "prompt": prompt, "stream": False,
                  "options": {"temperature": 0.3, "num_predict": 2000 if thinks else 160}},
            timeout=600.0 if thinks else 120.0,
        )
        body = r.json()
        if body.get("error"):                  # モデルが載らない等。空の回答と区別できるようログに出す
            _log(f"{member['kote']} Ollamaエラー: {str(body['error'])[:200]}")
            return None
        resp = (body.get("response", "") or "")
    except Exception as e:
        _log(f"{member['kote']} 問い合わせ失敗: {e}")
        return None
    resp = re.sub(r"<think>.*?</think>", "", resp, flags=re.DOTALL)
    if "<think>" in resp:                      # 考えている途中で切れた → 答えは出ていない
        resp = resp.split("<think>")[0]
    resp = resp.strip()
    # 続きだけ書くモデルと、形式を頭から書き直すモデルがいる。書き直していたら頭には何も足さない。
    head = prefix.split(":")[0]
    return resp if re.match(rf"\s*{re.escape(head)}\s*[:：]", resp) else prefix + resp


def _parse_top3(text: str | None, valid: set[int]) -> tuple[list[int], str]:
    if not text:
        return [], ""
    top3 = []
    m = re.search(r"着順\s*[:：](.*)", text)
    if m:
        nums = re.findall(r"\d{1,2}", m.group(1))[:3]
    else:                                 # 「1着: 馬番N」の形で書き直す村人もいる
        found = [re.search(rf"{rank}着\s*[:：]\s*(?:馬番)?\s*(\d{{1,2}})", text) for rank in (1, 2, 3)]
        nums = []
        for f in found:
            if not f:
                break
            nums.append(f.group(1))
    for n in nums:
        if int(n) not in valid or int(n) in top3:
            break                         # 出走していない馬番・同じ馬の重複が出たら、そこから先は捨てる
        top3.append(int(n))               # 1着だけ答えて終わる村人もいる。答えた着順までを票にする
    rm = re.search(r"理由\s*[:：]\s*(.+)", text)
    return top3, (rm.group(1).strip()[:120] if rm else "")


def _ask_members(members: list[dict], prompts: dict[str, str], valid: set[int]) -> list[dict]:
    """同じモデルの村人は並べて同時に、モデルが違えば順番に聞く（モデルの入れ替えを減らす）。"""
    def one(m: dict) -> dict:
        text = _generate(m, prompts[m["kote"]] + _PREFIX, _PREFIX)
        top3, reason = _parse_top3(text, valid)
        return {"kote": m["kote"], "model": m["model"], "primary": m.get("primary"),
                "ok": bool(top3), "top3": top3, "reason": reason}

    results: list[dict] = []
    models = []
    for m in members:
        if m["model"] not in models:
            models.append(m["model"])
    for model in models:
        group = [m for m in members if m["model"] == model]
        if len(group) == 1:
            results.append(one(group[0]))
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(group)) as ex:
                results += list(ex.map(one, group))
    order = {m["kote"]: i for i, m in enumerate(members)}
    return sorted(results, key=lambda r: order[r["kote"]])


# ── 材料テキスト ─────────────────────────────────────────────────

def _ext_text(src: dict[str, list[dict]]) -> dict[str, str]:
    """サイトごとの予想を、村人に見せる短い文にする。予想が無いサイトは「情報なし」。"""
    out = {}
    ai = sorted([r for r in src.get("kuro", []) if r["category"] == "AI順位" and r.get("rank")],
                key=lambda r: r["rank"])
    tags = [r for r in src.get("kuro", []) if r["category"] != "AI順位"]
    if ai or tags:
        parts = [f"{r['rank']}位 {r['horse_no']}番{r['horse_name']}(勝率{r.get('win')}% 複勝率{r.get('place')}%)"
                 for r in ai[:5]]
        parts += [f"【{r['category']}】{r['horse_no']}番{r['horse_name']}" for r in tags]
        out["kuro"] = " / ".join(parts)
    marks = sorted([r for r in src.get("nako", []) if r["category"] != "調教診断"], key=lambda r: r.get("rank") or 99)
    if marks:
        s = " ".join(f"{r['category']}{r['horse_no']}{r['horse_name']}" for r in marks)
        grades: dict[str, list[str]] = {}
        for r in src.get("nako", []):
            if r["category"] == "調教診断":
                grades.setdefault(r.get("grade", "?"), []).append(str(r["horse_no"]))
        if grades:
            s += " / 調教診断 " + " ".join(f"{g}:{','.join(grades[g])}" for g in sorted(grades, key="SABC?".find))
        head = next((r for r in marks if r["category"] == "◎"), {})
        if head.get("comment"):
            s += f" / 根拠: {head['comment'][:200]}"
        out["nako"] = s
    uma = sorted(src.get("uma", []), key=lambda r: r.get("rank") or 99)
    if uma:
        out["uma"] = " / ".join(f"{r['rank']}位 {r['horse_no']}番{r['horse_name']} {r.get('odds')}倍" for r in uma)
    return out


def _round1_prompt(member: dict, race_summary: str, ext: dict[str, str], trust: dict, stats: dict) -> str:
    w = trust["members"][member["kote"]]
    primary = member.get("primary")
    if primary:
        role = (f"あなたの主担当は「{x.SOURCES[primary]}」です。この予想を最も重く取り入れてください"
                f"（ほかのサイトや出馬表も見てかまいません）。")
        if primary not in ext:
            role += "ただしこのレースには主担当サイトの予想が無いので、ほかの材料で判断してください。"
    else:
        role = "あなたに主担当サイトはありません。全部の材料を見て判断してください。"
    lines = [
        f"あなたは競馬予想ギルドの「{member['kote']}」です。下の材料から、このレースの1着・2着・3着を予想してください。",
        role,
        "【あなたのサイト信頼度（高いほど信頼）】" + " / ".join(f"{x.SOURCES[s]} {w[s]:.1f}" for s in x.SOURCES),
        "【外部サイトの本命の実績】\n" + _stats_text(stats),
        "",
        race_summary,
        "",
        "【外部サイトの予想】",
    ]
    for s, name in x.SOURCES.items():
        lines.append(f"■{name}{'（主担当）' if s == primary else ''}: {ext.get(s, '情報なし')}")
    lines += ["", "出力形式（これだけ。余計な説明は不要）:", _FORMAT, "", ""]
    return k._kagura_block(member["kote"]) + "\n".join(lines)


def _round2_prompt(member: dict, race_summary: str, ext: dict[str, str], round1: list[dict]) -> str:
    lines = [
        f"あなたは競馬予想ギルドの「{member['kote']}」です。ギルド全員の予想が出そろいました。"
        "みんなの予想と理由を見て相談し、村として出す最終の1着・2着・3着を答えてください。"
        "自分の予想を変えても、変えなくてもかまいません。",
        "",
        race_summary,
        "",
        "【外部サイトの予想】",
    ]
    for s, name in x.SOURCES.items():
        lines.append(f"■{name}: {ext.get(s, '情報なし')}")
    lines += ["", "【ギルド全員の1回目の予想】"]
    for r in round1:
        if r["ok"]:
            me = "（あなた）" if r["kote"] == member["kote"] else ""
            lines.append(f"{r['kote']}{me}: " + " ".join(f"{i}着{no}番" for i, no in enumerate(r["top3"], 1))
                         + (f" 理由: {r['reason']}" if r["reason"] else ""))
    lines += ["", "出力形式（これだけ。余計な説明は不要）:", _FORMAT, "", ""]
    return "\n".join(lines)


def _village_pick(round1: list[dict], round2: list[dict]) -> dict:
    """2巡目を点数化して村の予想にする。2巡目で答えられなかった村人は1巡目の答えを使う。"""
    def points(results: list[dict]) -> dict[int, int]:
        p: dict[int, int] = {}
        for r in results:
            if r["ok"]:
                for pt, no in zip((3, 2, 1), r["top3"]):
                    p[no] = p.get(no, 0) + pt
        return p

    r2 = {r["kote"]: r for r in round2 if r["ok"]}
    final = [r2.get(r["kote"], r) for r in round1]
    final += [r for r in round2 if r["ok"] and r["kote"] not in {f["kote"] for f in final}]
    pts, pts1 = points(final), points(round1)
    ranked = sorted(pts, key=lambda no: (-pts[no], -pts1.get(no, 0), no))
    return {"top3": ranked[:3] if len(ranked) >= 3 else [],
            "points": {str(no): pts[no] for no in ranked},
            "n_members": sum(1 for r in final if r["ok"])}


# ── 台帳 ─────────────────────────────────────────────────────────

def _load_ledger() -> list[dict]:
    rows = []
    if os.path.exists(GUILD_LEDGER):
        with open(GUILD_LEDGER, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        rows.append({"_raw": line})
    return rows


def _write_ledger(rows: list[dict]) -> None:
    tmp = GUILD_LEDGER + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write((r["_raw"] if "_raw" in r else json.dumps(r, ensure_ascii=False)) + "\n")
    os.replace(tmp, GUILD_LEDGER)


# ── 1レース ──────────────────────────────────────────────────────

def predict_race(card: dict, track: str, place: str, date_str: str, race: str,
                 src: dict[str, list[dict]], trust: dict, stats: dict) -> dict:
    ext = _ext_text(src)
    valid = {int(h["umaban"]) for h in card["horses"]}
    summary = k._build_race_summary(card)
    members = [m for m in GUILD_MEMBERS if not (m.get("only_with_primary") and m.get("primary") not in ext)]

    prompts = {m["kote"]: _round1_prompt(m, summary, ext, trust, stats) for m in members}
    round1 = _ask_members(members, prompts, valid)
    # 2巡目は逆順に聞く（1巡目の最後に載っていたモデルから始めれば入れ替えが1回減る）
    prompts = {m["kote"]: _round2_prompt(m, summary, ext, round1) for m in members}
    round2 = _ask_members(members[::-1], prompts, valid)[::-1] if any(r["ok"] for r in round1) else []
    village = _village_pick(round1, round2)

    entry = {
        "id": "g_" + date_str + place + race,
        "at": datetime.datetime.now().isoformat(timespec="seconds"),
        "date": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}",
        "kaisai": date_str, "place": place, "track": track, "race": race,
        "race_name": card.get("race_name", ""), "n_horses": len(card["horses"]),
        "sources": {s: (s in ext) for s in x.SOURCES},
        "trust": {m["kote"]: trust["members"][m["kote"]] for m in members},
        "round1": round1, "round2": round2, "village": village,
        "resolved": None,
    }
    os.makedirs(os.path.dirname(GUILD_LEDGER), exist_ok=True)
    with open(GUILD_LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    names = {int(h["umaban"]): h["name"] for h in card["horses"]}
    _log(f"{track}{race}R 村の予想: " + (" → ".join(f"{n}番{names.get(n, '')}" for n in village["top3"]) or "まとまらず")
         + f"（1巡目 {sum(r['ok'] for r in round1)}/{len(round1)} 2巡目 {sum(r['ok'] for r in round2)}/{len(round2)}）")
    return entry


# ── 1日ぶん ──────────────────────────────────────────────────────

def run_day(date_str: str, record_only: bool = False, budget_min: float | None = None) -> dict:
    """
    対象日の外部サイトを記録し、時間の許すかぎりレースの合議予想を行う。
    record_only=True なら記録だけ（村人は呼ばない）。昼に天童なこの当日記事を拾い直す用。
    """
    t0 = time.time()
    budget = (BUDGET_MIN if budget_min is None else budget_min) * 60
    want = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
    if date_str < datetime.date.today().strftime("%Y%m%d"):
        _log(f"{want} は過去日です。レース前の記録・予想しかしないので終了")
        return {"ok": True, "n_predicted": 0}
    schedule = k.fetch_today_schedule(date_str)
    if not schedule:
        _log(f"{want} 開催情報なし。終了")
        return {"ok": True, "n_predicted": 0}
    venues = [(v["place_name"], str(v["place"])) for v in schedule]
    _log(f"{want} 開催: {'・'.join(t for t, _ in venues)}")

    cards: dict[tuple[str, str], dict] = {}

    def card_of(track: str, place: str, race: str) -> dict | None:
        key = (track, race)
        if key not in cards:
            try:
                data = k.fetch_race_data(place, date_str, race)
            except Exception as e:
                data = {"ok": False, "error": str(e)}
            time.sleep(1.0)
            cards[key] = data if data.get("ok") and data.get("date") == want else {}
        return cards[key] or None

    # ── 1. 外部サイトを全部記録 ──
    got = x.collect(date_str)
    nako = got["nako"]
    if nako and nako["blocks"]:
        # 重賞はたいてい11R。見つからなければ前後のレースも当たる。
        for race in ("11", "10", "12", "09", "08"):
            for track, place in venues:
                card_of(track, place, race)
            horses = {key: c["horses"] for key, c in cards.items() if c}
            if all(any(x.match_nako_block(b, h) for h in horses.values()) for b in nako["blocks"]):
                break
        x.record_nako(nako, date_str, {key: c["horses"] for key, c in cards.items() if c})
    by_race = x.by_race(date_str)
    n_src = {s: sum(1 for v in by_race.values() if v[s]) for s in x.SOURCES}
    _log("外部サイトの記録があるレース数: " + " / ".join(f"{x.SOURCES[s]} {n_src[s]}" for s in x.SOURCES))
    if record_only:
        return {"ok": True, "n_predicted": 0, "sources": n_src}

    # ── 2. 合議予想（重賞のある11R → 黒の馬券師がある1〜6R → 残り） ──
    done = {(e.get("track"), e.get("race")) for e in _load_ledger() if e.get("kaisai") == date_str}
    order = ["11"] + [f"{r:02d}" for r in range(1, 7)] + ["07", "08", "09", "10", "12"]
    trust, stats = load_trust(), x.site_stats()
    n_ok = n_skip = n_left = 0
    for race in order:
        for track, place in venues:
            if (track, race) in done:
                n_skip += 1
                continue
            if time.time() - t0 > budget:
                n_left += 1
                continue
            card = card_of(track, place, race)
            if not card:
                n_skip += 1
                continue
            try:
                predict_race(card, track, place, date_str, race,
                             by_race.get((track, race), {s: [] for s in x.SOURCES}), trust, stats)
                n_ok += 1
            except Exception as e:
                n_skip += 1
                _log(f"{track}{race}R 予想エラー: {e}")
    _log(f"完了: 合議予想={n_ok} スキップ={n_skip} 時間切れで未着手={n_left} "
         f"（{(time.time() - t0) / 60:.1f}分 / 上限{budget / 60:.0f}分）")
    return {"ok": True, "n_predicted": n_ok, "n_skipped": n_skip, "n_left": n_left, "sources": n_src}


# ── レース後 ─────────────────────────────────────────────────────

def resolve_all() -> dict:
    """外部サイトの記録と村の記録に着順を入れ、新しく結果が入ったら信頼度を付け直す。"""
    res = x.resolve()
    results = res["results_by_date"]
    rows = _load_ledger()
    today = datetime.date.today().strftime("%Y%m%d")
    n = 0
    for e in rows:
        if "_raw" in e or e.get("resolved") is not None or not e.get("kaisai") or e["kaisai"] > today:
            continue
        ds = e["kaisai"]
        if ds not in results:
            if (datetime.date.today() - datetime.date(int(ds[:4]), int(ds[4:6]), int(ds[6:8]))).days > 10:
                continue
            results[ds] = x.fetch_uma_results(ds)
        top3 = results[ds].get((ds, e.get("place"), e.get("race")))
        if not top3:
            continue
        actual = [h["no"] for h in top3]
        pick = (e.get("village") or {}).get("top3") or []
        e["resolved"] = {
            "top3": actual, "names": [h["name"] for h in top3],
            "honmei_win": bool(pick) and pick[0] == actual[0],
            "honmei_place": bool(pick) and pick[0] in actual,
            "trio_hit": bool(pick) and set(pick) == set(actual),
            "members": {r["kote"]: {"win": r["top3"][0] == actual[0], "trio": set(r["top3"]) == set(actual)}
                        for r in (e.get("round1") or []) if r.get("ok")},
            "resolved_at": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        n += 1
    if n:
        _write_ledger(rows)
    _log(f"村の予想の照合: 解決={n}")
    out = {"ext_resolved": res["n_resolved"], "ext_missing": res["n_missing"], "guild_resolved": n}
    if res["n_resolved"]:
        out["trust"] = update_trust()["updated"]
    return out


def scoreboard() -> str:
    """サイトと村の成績（外れも全部数える）。"""
    lines = ["【外部サイトの本命】", _stats_text(x.site_stats()), "【村の合議予想】"]
    done = [e for e in _load_ledger() if isinstance(e.get("resolved"), dict)]
    if done:
        n = len(done)
        lines.append(f"{n}レース 本命勝率{sum(e['resolved']['honmei_win'] for e in done) / n * 100:.1f}% "
                     f"本命3着内率{sum(e['resolved']['honmei_place'] for e in done) / n * 100:.1f}% "
                     f"3連複的中{sum(e['resolved']['trio_hit'] for e in done)}件")
    else:
        lines.append("実績まだなし")
    t = load_trust()["members"]
    lines.append("【サイト信頼度】")
    lines += [f"{kote}: " + " / ".join(f"{x.SOURCES[s]} {w[s]:.1f}" for s in x.SOURCES) for kote, w in t.items()]
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(scoreboard())
