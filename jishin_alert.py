"""
jishin_alert.py — 余震予測で「最大震度 5 以上」が出たら、ムスビへ Git で知らせる（走って終わる型）

仕組み:
  1. 余震予測の台帳 jishin_ledger.jsonl を読む（新しい行だけ。見たIDは jishin_alert_state.json に残す）
  2. aggregated.shindo（村の多数決の最大震度予測）が THRESHOLD 以上なら通知を作る
  3. la_deliver.py と同じ配達リポジトリ（den1234git/la-reports）の reports/alerts/ へ
     commit / push する（git の操作はこのスクリプトの仕事。LLM は使わない）

使い方:
  python jishin_alert.py          通常実行（デーモンの SCHEDULE から呼ぶ。jishin ジョブの後ろ）
  python jishin_alert.py dry      送らずに、どの行が通知対象かだけ表示
  python jishin_alert.py test     配達経路の確認用。「テスト通知」を1件だけ送る（震度5の予想ではない）

方針:
  - 失敗しても例外で落ちず rc=0 で終わる（デーモンの後ろの仕事を止めない）。
  - push に失敗したら状態を保存しない → 次回また送る。
  - 同時に2本走っても二重に送らないよう、ロックファイルを使う。
  - 台帳の最初の実行では、直近 LOOKBACK_HOURS 時間より古い行は「見た」ことにするだけで送らない
    （過去の予想を一気に送らない）。
  - 送る内容は「村の予想」であり、確定した地震情報ではない。本文にもそう書く。
"""
import os
import re
import sys
import json
import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

_DIR = os.path.dirname(os.path.abspath(__file__))

LEDGER_PATH = os.environ.get(
    "JISHIN_LEDGER",
    r"C:\Users\USER\workspace\yosouya\jishin_ledger.jsonl",
)
STATE_PATH = os.path.join(_DIR, "jishin_alert_state.json")
LOG_PATH = os.path.join(_DIR, "jishin_alert.log")
LOCK_PATH = os.path.join(_DIR, "jishin_alert.lock")
LOCK_STALE_SEC = 15 * 60

THRESHOLD = 5.0        # この震度以上の予想が出たら通知する
LOOKBACK_HOURS = 36    # 初回・取りこぼし時に、これより古い行は送らない
ALERT_DIR_IN_REPO = "reports/alerts"
SEEN_KEEP = 500        # state に残す「見たID」の最大数


def now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def log_line(text: str) -> None:
    line = f"{now_str()} {text}"
    print(line)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ── 状態・ロック ────────────────────────────────────────────

def load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            st = json.load(f)
        st.setdefault("seen", [])
        return st
    except Exception:
        return {"seen": []}


def save_state(state: dict) -> None:
    state["seen"] = state["seen"][-SEEN_KEEP:]
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_PATH)


def acquire_lock() -> bool:
    try:
        import time
        if os.path.exists(LOCK_PATH) and time.time() - os.path.getmtime(LOCK_PATH) > LOCK_STALE_SEC:
            os.remove(LOCK_PATH)
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False
    except Exception:
        return True  # ロックが作れない環境でも、送ること自体は止めない


def release_lock() -> None:
    try:
        os.remove(LOCK_PATH)
    except Exception:
        pass


# ── 台帳の読み取り ──────────────────────────────────────────

def read_ledger() -> list:
    out = []
    try:
        with open(LEDGER_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if isinstance(e, dict) and e.get("id"):
                    out.append(e)
    except FileNotFoundError:
        log_line(f"台帳がありません: {LEDGER_PATH}")
    except Exception as ex:
        log_line(f"台帳を読めませんでした: {ex}")
    return out


def parse_shindo(value) -> float | None:
    """'5' / '5.5' / 5 / '5弱' などから数字を取り出す。取れなければ None。"""
    if value is None:
        return None
    m = re.search(r"\d+(?:\.\d+)?", str(value))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def entry_time(e: dict) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(e.get("at", ""))
    except Exception:
        return None


def is_recent(e: dict) -> bool:
    t = entry_time(e)
    if t is None:
        return True  # 時刻が読めない行は、見落とすより送る
    if t.tzinfo is not None:
        t = t.astimezone().replace(tzinfo=None)
    return (datetime.datetime.now() - t) <= datetime.timedelta(hours=LOOKBACK_HOURS)


# ── 通知の本文 ──────────────────────────────────────────────

def build_alert_md(e: dict, shindo: float) -> str:
    ms = e.get("mainshock") or {}
    agg = e.get("aggregated") or {}
    probs = agg.get("avg_probs") or {}
    votes = agg.get("shindo_votes") or {}
    lines = [
        f"# 震度{agg.get('shindo')}の予想が出ました（余震予測）",
        "",
        "※ これは村（AIたち）の**予想**です。確定した地震情報ではありません。",
        "",
        f"- 予測ID: {e.get('id')}",
        f"- 予測を出した時刻: {e.get('at')}",
        f"- 村の多数決の最大震度予測: 震度{agg.get('shindo')}（しきい値 震度{THRESHOLD:g} 以上）",
        f"- 票の内訳: " + (", ".join(f"震度{k}: {v}人" for k, v in sorted(votes.items())) or "なし"),
        "",
        "## 元になった本震",
        f"- 規模: M{ms.get('mag')}",
        f"- 場所: {ms.get('area')}",
        f"- 発生: {ms.get('at')}",
        f"- 最大震度: {ms.get('maxi')}",
        f"- 解析した余震数: {e.get('n_aftershocks')}回（{e.get('hours_analyzed')}時間分）",
        "",
        "## 村の確率予想（補正後）",
    ]
    if probs:
        for k, v in probs.items():
            lines.append(f"- {k}: {v}%")
    else:
        lines.append("- （なし）")
    lines += ["", "## 住人ごとの予想"]
    for r in e.get("member_results") or []:
        if r.get("formula"):
            lines.append(f"- {r.get('kote')}: 式の参考値のため震度の予想は出さない")
        elif r.get("ok"):
            lines.append(f"- {r.get('kote')}: 震度{r.get('shindo') or '—'}")
        else:
            lines.append(f"- {r.get('kote')}: 回答なし")
    lines += ["", f"（jishin_alert.py が {now_str()} に作成）", ""]
    return "\n".join(lines)


def build_test_md() -> str:
    return "\n".join([
        "# テスト通知（震度5の予想ではありません）",
        "",
        "jishin_alert.py の配達経路の確認用です。本物の通知は 震度5以上の予想が出たときだけ届きます。",
        "",
        f"（{now_str()} に作成）",
        "",
    ])


# ── Git へ送る（la_deliver.py と同じリポジトリ・同じ手順） ──────

def deliver(files: list, message: str) -> bool:
    """files: [(リポジトリ内の相対パス, 本文)]。成功したら True。"""
    import la_deliver as ld   # REPO_URL / REPO_DIR / git() / ensure_repo() を使い回す
    if not ld.ensure_repo():
        return False
    for rel, body in files:
        dst = os.path.join(ld.REPO_DIR, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
    ld.git(["add", "-A", ALERT_DIR_IN_REPO])
    # 変更が無いとき（前回 commit だけ成功して push が失敗した等）も push は試す
    if ld.git(["diff", "--cached", "--quiet"]).returncode != 0:
        r = ld.git(["commit", "-m", message])
        if r.returncode != 0:
            log_line(f"通知失敗：commit できませんでした ({r.stderr.strip()[:200]})")
            return False
    r = ld.git(["push"])
    if r.returncode != 0:
        log_line(f"通知失敗：push できませんでした ({r.stderr.strip()[:200]})")
        return False
    return True


# ── 本体 ────────────────────────────────────────────────────

def find_targets(state: dict) -> tuple[list, list]:
    """(通知する行, 今回『見た』ことにする全ID) を返す。"""
    seen = set(state["seen"])
    targets, new_ids = [], []
    for e in read_ledger():
        eid = e["id"]
        if eid in seen:
            continue
        new_ids.append(eid)
        if not is_recent(e):
            continue  # 古い行は見たことにするだけ
        s = parse_shindo((e.get("aggregated") or {}).get("shindo"))
        if s is not None and s >= THRESHOLD:
            targets.append((e, s))
    return targets, new_ids


def main(argv: list) -> int:
    mode = argv[1] if len(argv) > 1 else "run"

    if mode == "test":
        rel = f"{ALERT_DIR_IN_REPO}/test_{datetime.datetime.now():%Y%m%d_%H%M%S}.md"
        ok = deliver([(rel, build_test_md())], f"テスト通知 {now_str()}")
        log_line("テスト通知：送信成功" if ok else "テスト通知：送信失敗（理由は上の行）")
        return 0

    state = load_state()
    targets, new_ids = find_targets(state)

    if mode == "dry":
        log_line(f"dry: 新しい行 {len(new_ids)} 件、通知対象 {len(targets)} 件")
        for e, s in targets:
            print(f"  対象: {e['id']} 震度{s:g} 本震M{(e.get('mainshock') or {}).get('mag')}")
        return 0

    if not acquire_lock():
        log_line("別のプロセスが実行中のため何もしません")
        return 0
    try:
        if not targets:
            state["seen"] += new_ids
            save_state(state)
            log_line(f"通知なし（新しい予想 {len(new_ids)} 件、震度{THRESHOLD:g}以上は無し）")
            return 0

        files = []
        for e, s in targets:
            rel = f"{ALERT_DIR_IN_REPO}/{e['id']}.md"
            files.append((rel, build_alert_md(e, s)))
        ok = deliver(files, f"震度{THRESHOLD:g}以上の予想 {now_str()}（{len(files)}件）")
        if not ok:
            return 0  # 状態は保存しない → 次回また送る
        state["seen"] += new_ids
        save_state(state)
        log_line("通知成功：" + "、".join(f"{e['id']}(震度{s:g})" for e, s in targets))
        return 0
    except Exception as ex:
        log_line(f"通知失敗：想定外のエラー {ex}")
        return 0
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
