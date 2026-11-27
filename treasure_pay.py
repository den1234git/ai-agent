"""
treasure_pay.py — 宝探しのお使い（引き継ぎ）が完了したら、そのペア2人に Fの板のありがとうトークン +0.1⬡ を払う

本人の決定（2026-11-27）:
  - 払うのは「引き継ぎの完了」のときだけ（次のペアのゲームが立ち、広場の記録行と探索者の自由メモの行が書かれた時点）。
    型紙が何晩かかったか・聞き直しの有無は条件にしない。完了しなければ払わない。
  - ペア2人（案内役と探索者）に各 +0.1⬡。1局につき1回だけ。
  - 払いが失敗しても引き継ぎは完了扱い。失敗は台帳に残し、次の手番のときにまた試す。

経路:
  LA（このファイル）→ Fの板の POST /api/admin/grant（管理者トークン X-Admin-Token で認証）。
  管理者トークンは既存の板への接続（board_news_cycle / honeypot_sync / village_learning）と同じ作り方
  （BOARD_ADMIN_SECRET を server\\.env から読み、sha256(sha256(secret) + 今日の日付)）。
  ※ /api/admin/grant は板にまだ無い新しい口。追加するコードは F:\\掲示板専用\\f-no-ita.github.io\\grant-endpoint-patch.js。
    板に入るまでは払いは「failed（口が無い）」として台帳に残り、入ったあとの手番で払われる。

二重払いの防止（2段）:
  1. この台帳: 払い済み（paid）の (局, コテ) には二度と送らない。台帳の読み書きは宝探しの手番の鍵の中で行う。
  2. 板の側: grant_id（"treasure:<局のid>:<コテ>"）を KV に記録し、同じ grant_id は2回目以降は足さない。
     LA の台帳が壊れても、デーモンが2つ動いていても、板で二重に足されない。

身分:
  残高は板のコテ（[村]名前）単位。板で一度もゲートを通っていないコテ（残高のキーが無い）には、
  推測で作らず「no_identity」として台帳に残す（板の口がそう返す）。
"""
from __future__ import annotations

import os
import json
import hashlib
import datetime
import urllib.parse

import requests

API_BASE = os.environ.get("BOARD_API_BASE", "https://fnoita-board.mogumogu7la001.workers.dev")
# 2026-11-27 本人の決定変更：板の口のデプロイは中止、トークンは渡さない。
# False の間は、台帳に積むことも板へ送ることもしない（コードは残す。再開するときは True にする）。
ENABLED = False
AMOUNT = 0.1
MAX_ATTEMPTS = 30          # 1件あたり、失敗してもこの回数までは手番のたびに試し直す
# 送り直さない状態は「払い済み」だけ。身分が無い（no_identity）と返った払いも、身分ができれば次の手番で払われるよう
# MAX_ATTEMPTS までは送り直す（翠風は 2026-11-27 にゲートを通して身分を作った）。
FINAL = {"paid"}
_DIR = os.path.dirname(os.path.abspath(__file__))


def _ledger_path():
    import plaza
    return plaza.ROOT / "game" / "treasure_pay.json"


def _load() -> dict:
    try:
        return json.loads(_ledger_path().read_text(encoding="utf-8"))
    except Exception:
        return {"payments": []}


def _save(led: dict) -> None:
    p = _ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(led, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _secret() -> str:
    s = os.environ.get("BOARD_ADMIN_SECRET", "")
    if not s:
        try:                      # デーモンから起動すると環境変数が引き継がれないことがあるので .env から読む
            from dotenv import dotenv_values
            s = dotenv_values(os.path.join(_DIR, ".env")).get("BOARD_ADMIN_SECRET") or ""
        except Exception:
            s = ""
    return s


def _admin_token() -> str:
    s = _secret()
    if not s:
        raise RuntimeError("BOARD_ADMIN_SECRET が設定されていません")
    h = hashlib.sha256(s.encode()).hexdigest()
    d = datetime.date.today().strftime("%Y%m%d")
    return hashlib.sha256((h + d).encode()).hexdigest()


def kote_of(name: str) -> str:
    return f"[村]{name}"


def grant_id(game_id: str, kote: str) -> str:
    return f"treasure:{game_id}:{kote}"


def _send(kote: str, gid: str, reason: str) -> tuple[str, str]:
    """板に1件送る。戻り値: (status, 説明)  status = paid / no_identity / failed"""
    try:
        r = requests.post(API_BASE + "/api/admin/grant",
                          json={"kote": kote, "amount": AMOUNT, "grant_id": gid, "reason": reason},
                          headers={"Content-Type": "application/json", "X-Admin-Token": _admin_token()},
                          timeout=15)
    except Exception as e:
        return "failed", f"{type(e).__name__}"
    try:
        body = r.json()
    except Exception:
        body = {}
    if r.status_code == 200 and body.get("ok"):
        return "paid", ("板で払い済み（同じ払いは足さない）" if body.get("already") else f"残高 {body.get('balance')}⬡")
    if body.get("code") == "no_identity":
        return "no_identity", "板にこのコテの身分（残高）がまだ無い"
    if r.status_code == 404:
        return "failed", "板に /api/admin/grant の口がまだ無い"
    return "failed", f"HTTP {r.status_code} {str(body.get('error', ''))[:60]}"


def queue(game_id: str, pair_names: list[str], reason: str) -> None:
    """払う予定を台帳に積む（同じ局・同じコテは1回だけ）。"""
    if not ENABLED:
        return
    led = _load()
    have = {(p["game"], p["kote"]) for p in led["payments"]}
    for name in pair_names:
        k = kote_of(name)
        if (game_id, k) not in have:
            led["payments"].append({"game": game_id, "kote": k, "name": name, "amount": AMOUNT,
                                    "grant_id": grant_id(game_id, k), "reason": reason, "status": "pending",
                                    "attempts": 0, "queued_at": datetime.datetime.now().isoformat(timespec="seconds")})
    _save(led)


def pay_pending() -> dict:
    """払い済みでないものを送る。何が起きても例外を外に出さない。"""
    out = {"paid": 0, "failed": 0, "no_identity": 0}
    if not ENABLED:
        return out
    try:
        led = _load()
        changed = False
        for p in led["payments"]:
            if p["status"] in FINAL or p["attempts"] >= MAX_ATTEMPTS:
                continue
            status, note = _send(p["kote"], p["grant_id"], p["reason"])
            p.update(status=status, note=note, attempts=p["attempts"] + 1,
                     last_try_at=datetime.datetime.now().isoformat(timespec="seconds"))
            if status == "paid":
                p["paid_at"] = p["last_try_at"]
            out[status] += 1
            changed = True
        if changed:
            _save(led)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {str(e)[:80]}"
    return out


def has_pending() -> bool:
    if not ENABLED:
        return False
    return any(p["status"] not in FINAL and p["attempts"] < MAX_ATTEMPTS for p in _load()["payments"])


def status() -> list[dict]:
    return _load()["payments"]
