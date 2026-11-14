"""
yosouya_jobs.py — 予想屋の定時ジョブ（village_daemon.py から直接起動される）

サーバー(app.py)を立てずに、スクリプト単体で走って終わったら閉じる。
必要なのは Ollama だけ。

使い方:
  python yosouya_jobs.py precursor           前震モニタリング
  python yosouya_jobs.py precursor_resolve   前震の答え合わせ
  python yosouya_jobs.py jishin              直近24hのM4以上を最大3件、余震予測
  python yosouya_jobs.py jishin_resolve      余震予測の答え合わせ
  python yosouya_jobs.py keiba_predict       翌日ぶんの競馬を予想（前日情報を拾う）
  python yosouya_jobs.py keiba_predict today      当日ぶんの競馬を予想（朝の定時ジョブ用）
  python yosouya_jobs.py keiba_predict 20261114   日付を指定して予想
  python yosouya_jobs.py keiba_resolve       競馬の答え合わせ（外部サイトと競馬ギルドの照合・信頼度更新も行う）
  python yosouya_jobs.py keiba_guild today        外部予想サイトを記録し、競馬ギルドの合議予想を出す（夜間の定時ジョブ用）
  python yosouya_jobs.py keiba_guild 20261115     日付を指定
  python yosouya_jobs.py keiba_guild today record 外部予想サイトの記録だけ（村人は呼ばない）
  python yosouya_jobs.py scoreboard          村人と式の成績表を出す
"""
from __future__ import annotations

import os
import sys
import json
import time
import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
if BASE not in sys.path:
    sys.path.insert(0, BASE)

# デーモンは子プロセスの出力を UTF-8 で読むので、出力側も UTF-8 に揃える
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _log(msg: str) -> None:
    print(f"[yosouya_jobs] {msg}", flush=True)


# ── 地震 ──────────────────────────────────────────────────────

def job_precursor() -> int:
    import jishin_precursor as p
    result = p.run_precursor_monitor()
    if result.get("ok"):
        _log(f"前震モニタリング完了: 活発地域={result.get('alert_regions') or 'なし'}")
        return 0
    _log(f"前震モニタリング失敗: {result.get('error')}")
    return 1


def job_precursor_resolve() -> int:
    import jishin_precursor as p
    result = p.resolve_precursor_past(days_back=7)
    _log(f"前震照合完了: 解決={result.get('n_resolved')} 未確定={result.get('n_missing')}")
    print(p.scoreboard(), flush=True)
    return 0


def job_jishin() -> int:
    """直近24h以内のM4以上を最大3件、余震予測する（app.py の朝6時ジョブと同じ内容）。"""
    import jishin as j
    quakes = j.fetch_recent_quakes(200)
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    cutoff = now - datetime.timedelta(hours=24)
    jst = datetime.timezone(datetime.timedelta(hours=9))
    targets = []
    for q in quakes:
        try:
            qt = datetime.datetime.fromisoformat(q["at"])
            if qt.tzinfo is None:
                qt = qt.replace(tzinfo=jst)
            if qt >= cutoff and q["mag"] >= 4.0:
                targets.append(q)
        except Exception:
            continue
    _log(f"直近24h M4以上 {len(targets)}件")
    rc = 0
    for q in targets[:3]:
        _log(f"予測実行: M{q['mag']} {q.get('area', '')} eid={q['eid']}")
        try:
            j.run(q["eid"])
        except Exception as e:
            _log(f"予測エラー: {e}")
            rc = 1
    return rc


def job_jishin_resolve() -> int:
    import jishin as j
    result = j.resolve_past(limit=50)
    _log(f"地震答え合わせ完了: 解決={result.get('n_resolved')}")
    print(j.scoreboard(), flush=True)
    return 0


def job_scoreboard() -> int:
    """村人と式の成績表を出す（AIが式に勝てているかを見る）。"""
    import jishin as j
    import jishin_precursor as p
    print(j.scoreboard(), flush=True)
    print(p.scoreboard(), flush=True)
    return 0


# ── 競馬 ──────────────────────────────────────────────────────

def _ledger_keys(path: str) -> set[tuple[str, str, str]]:
    """台帳に記録済みの (場所, 開催日, レース番号)。同じレースの二重予想を防ぐ。"""
    keys: set[tuple[str, str, str]] = set()
    if not os.path.exists(path):
        return keys
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            keys.add((str(e.get("place")), str(e.get("kaisai")), str(e.get("race"))))
    return keys


def job_keiba_predict(date_str: str | None = None) -> int:
    """
    対象日（省略時は翌日）の全開催場・全レースを予想して台帳に記録する。

    取得したデータが「対象日のレース」でなければ予想しない。
      - ページの開催日が対象日と違う      → スキップ（開催なし／古いページ）
      - この回ですでに予想したのと同じ出走表 → スキップ（別レースなのに同じページが返った）
      - 台帳に同じ 場所/開催日/レース がある  → スキップ（再実行時の二重記録防止）
    """
    import keiba as k

    if date_str is None:
        date_str = (datetime.date.today() + datetime.timedelta(days=1)).strftime("%Y%m%d")
    want = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
    _log(f"競馬予想 対象日={want}")

    schedule = k.fetch_today_schedule(date_str)
    if not schedule:
        _log("開催情報なし。終了")
        return 0

    done = _ledger_keys(k.LEDGER_PATH)
    seen_cards: set[tuple] = set()
    n_ok = n_skip = 0
    reasons: dict[str, int] = {}

    def skip(reason: str) -> None:
        nonlocal n_skip
        n_skip += 1
        reasons[reason] = reasons.get(reason, 0) + 1

    for venue in schedule:
        place, pname = venue["place"], venue["place_name"]
        for r in range(1, 13):
            race = f"{r:02d}"
            if (str(place), date_str, race) in done:
                skip("台帳に記録済み")
                continue
            try:
                data = k.fetch_race_data(place, date_str, race)
            except Exception as e:
                skip(f"取得エラー")
                _log(f"{pname} {race}R 取得エラー: {e}")
                continue
            time.sleep(1.0)
            if not data.get("ok"):
                skip("データなし")
                continue
            if data.get("date") != want:
                skip(f"開催日が違う({data.get('date') or '不明'})")
                continue
            card = (data.get("race_name"),
                    tuple(h.get("name") for h in (data.get("horses") or [])[:6]))
            if card in seen_cards:
                skip("同じ出走表が返った")
                continue
            seen_cards.add(card)

            _log(f"予想: {pname}({place}) {race}R {data.get('race_name', '')}")
            try:
                result = k.run(place, date_str, race)
            except Exception as e:
                skip("予想エラー")
                _log(f"{pname} {race}R 予想エラー: {e}")
                continue
            if result.get("ok"):
                n_ok += 1
            else:
                skip("予想失敗")

    _log(f"競馬予想 完了: 予想={n_ok} スキップ={n_skip} 内訳={reasons}")
    return 0


def job_keiba_resolve() -> int:
    import keiba as k
    result = k.resolve_past(limit=300)
    _log(f"競馬答え合わせ完了: 解決={result.get('n_resolved')} 未確定={result.get('n_missing')}")
    # 外部サイトと競馬ギルドの照合。ここで失敗しても、上の答え合わせは済んでいるので rc は変えない。
    try:
        import keiba_guild as g
        r = g.resolve_all()
        _log(f"外部サイト照合: 解決={r['ext_resolved']}行 未確定={r['ext_missing']}行 / ギルド照合: {r['guild_resolved']}レース")
        print(g.scoreboard(), flush=True)
    except Exception as e:
        _log(f"外部サイト・ギルドの照合に失敗: {e}")
    return 0


def job_keiba_guild(date_str: str | None = None, record_only: bool = False) -> int:
    """外部予想サイトを全部記録し、競馬ギルドの合議予想を出す（対象日省略時は当日）。"""
    import keiba_guild as g
    if date_str is None:
        date_str = datetime.date.today().strftime("%Y%m%d")
    result = g.run_day(date_str, record_only=record_only)
    _log(f"競馬ギルド完了: 合議予想={result.get('n_predicted')} 時間切れ={result.get('n_left', 0)} "
         f"外部サイト={result.get('sources')}")
    return 0


JOBS = {
    "precursor":         job_precursor,
    "precursor_resolve": job_precursor_resolve,
    "jishin":            job_jishin,
    "jishin_resolve":    job_jishin_resolve,
    "keiba_predict":     job_keiba_predict,
    "keiba_resolve":     job_keiba_resolve,
    "keiba_guild":       job_keiba_guild,
    "scoreboard":       job_scoreboard,
}


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in JOBS:
        print(__doc__)
        return 2
    name = argv[1]
    _log(f"開始: {name}")
    try:
        if name in ("keiba_predict", "keiba_guild") and len(argv) > 2:
            day = argv[2]
            if day == "today":
                day = datetime.date.today().strftime("%Y%m%d")
            elif not (len(day) == 8 and day.isdigit()):
                _log(f"日付は today か YYYYMMDD で指定してください: {day}")
                return 2
            if name == "keiba_guild":
                return job_keiba_guild(day, record_only="record" in argv[3:])
            return job_keiba_predict(day)
        return JOBS[name]()
    except Exception as e:
        import traceback
        traceback.print_exc()
        _log(f"失敗: {name}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
