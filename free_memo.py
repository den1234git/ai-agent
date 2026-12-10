"""
free_memo.py — 自由メモ（鍵つきメモ帳）第1弾：ストレージ層と「自分の番の最初」の読み書き

仕様: docs/自由メモ_最終仕様_20261114.md

- 住人ごとに1冊。型なし・採点なし・他の住人は読まない。
- 追記のみ。消去はせず「アーカイブに退ける」（普段の視界には出ないが、本人が掘れば出てくる）。
- 本人がピン留めしたものと直近の数件だけを、その住人の番の最初に本人に見せる。
- 予想プロンプトへの自動差し込みはしない（このモジュールを予想系から import しないこと）。
- 既存の観察日記・教訓・read_sheet（F:\\kagura\\data ほか）とは別の場所に置く。

閉じ方（第1弾）:
  メモの中身を返すのは MemoBook の中だけで、MemoBook は住人1人ぶんのフォルダしか開かない。
  他の住人や見回り役のための関数は status() だけで、返すのは件数と更新日だけ（中身は返さない）。
  このスクリプトの標準出力・ログにもメモの中身は書かない（デーモンが標準出力をログに残すため）。
  面倒見・文爺の巡回・週1の棚卸しは第2弾の続き。

第2弾（2026-12-02）: 暗号化と金庫
  メモ本体は memo.enc.jsonl（1行＝1件を Fernet で暗号化した物）。平文は通常の番ではディスクに残さない。
  鍵は住人ごとに1つ、金庫 F:/kagura/vault/<id>.key（git・配達の対象外。中身はログ・status・配達物に出さない）。
  鍵が無い・壊れている・合わない時は、平文に逃げず、その回のメモの番を飛ばしてログに残す。復旧の仕組みは作らない。
  status() は鍵を使わない。件数などは暗号化のたびに更新する memo.meta.json（件数・日付だけ。中身なし）から読む。
  移行（平文→暗号）は migrate_free_memo_keys.py。

使い方:
  python free_memo.py turn <住人>     その住人の番の最初にやる読み書き（kagura / 神楽 / swallow など、どの呼び名でも可）
  python free_memo.py status          全員ぶんの様子（件数と更新日だけ）
"""
from __future__ import annotations

import os
import re
import sys
import json
import datetime
from pathlib import Path

import requests
try:                                    # モデル呼び出しの入口（銀風のVL化 2026-11-25）。無くても従来どおり動く
    from llm_backend import post as _llm_post
except Exception:
    _llm_post = requests.post

ROOT = Path(os.environ.get("FREE_MEMO_ROOT", r"F:\kagura\free_memo"))
VAULT = Path(os.environ.get("FREE_MEMO_VAULT", r"F:\kagura\vault"))   # 鍵の金庫。git・配達には絶対に入れない
ENC_NAME = "memo.enc.jsonl"      # 暗号化したメモ本体（1行＝1件の Fernet トークン）
META_NAME = "memo.meta.json"     # 件数と日付だけ（中身なし）。status と文爺の巡回はこれだけを読む
PLAIN_NAME = "memo.jsonl"        # 旧・平文（第1弾）。移行後は残さない
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")

RECENT_N = 5        # 初期視界に出す直近の件数
PIN_MAX = 10        # 初期視界に出すピン留めの上限（超えたぶんは新しいピンを優先）
TEXT_MAX = 1000     # メモ1件の長さの上限（文字）

# 名簿は village_kote.json の14体（役割キー・名前）、モデルは名簿基準。
# tier: 自立=鍵は自分で管理 / 準自立=メモは自分で書くが鍵は上の子 / 対象=面倒見の対象（第2弾で鍵預かりとセットで配る）
# enabled: メモ帳を配ってあるか。2026-12-02 に上様が14体一斉配布を決定（第1弾は 神楽・理明・愛慧 の3体だけだった）。
# keeper: 鍵を預かる子。2026-12-02 の決定＝ペアの大きい方（理明→翠風、愛慧→蒼電、否問→磐礎、神楽→銀風、錬閃→青空）。
#         星月は仕様どおり錬閃。自立の子は自分。鍵（暗号化）の実装は第2弾で、今は記録だけ（メモは平文のまま）。
RESIDENTS = [
    {"id": "swallow",        "name": "神楽", "model": "hf.co/mmnga/Llama-3.1-Swallow-8B-Instruct-v0.5-gguf:latest", "tier": "自立", "enabled": True, "keeper": "神楽"},
    {"id": "qwen3",          "name": "理明", "model": "qwen3:14b",           "tier": "自立",   "enabled": True, "keeper": "理明"},
    {"id": "llama3_1",       "name": "愛慧", "model": "llama3.1:8b",         "tier": "自立",   "enabled": True, "keeper": "愛慧"},
    {"id": "deepseek",       "name": "文爺", "model": "deepseek-r1:32b",     "tier": "自立",   "enabled": True, "keeper": "文爺", "options": {"num_gpu": 25}},
    {"id": "qwen_coder_14b", "name": "錬閃", "model": "qwen2.5-coder:14b",   "tier": "自立",   "enabled": True, "keeper": "錬閃"},
    {"id": "lfm_8b",         "name": "否問", "model": "hf.co/LiquidAI/LFM2.5-8B-A1B-GGUF:Q4_K_M", "tier": "自立", "enabled": True, "keeper": "否問"},
    {"id": "granite",        "name": "巌",   "model": "granite-code:8b",     "tier": "自立",   "enabled": True, "keeper": "巌"},
    {"id": "sougoshitsumon", "name": "夕凪", "model": "sougoshitsumon:latest", "tier": "自立", "enabled": True, "keeper": "夕凪"},
    {"id": "qwen_coder_7b",  "name": "星月", "model": "qwen2.5-coder:7b",    "tier": "準自立", "enabled": True, "keeper": "錬閃"},
    {"id": "gemma3",         "name": "磐礎", "model": "gemma3:4b",           "tier": "対象",   "enabled": True, "keeper": "否問"},
    {"id": "lfm_jp",         "name": "青空", "model": "qwen2.5-coder:3b",    "tier": "対象",   "enabled": True, "keeper": "錬閃"},
    {"id": "router",         "name": "翠風", "model": "qwen2.5:3b",          "tier": "対象",   "enabled": True, "keeper": "理明"},
    {"id": "llama3_2",       "name": "蒼電", "model": "nanbeige/Nanbeige4.3-3B:q6_k", "tier": "対象",   "enabled": True, "keeper": "愛慧"},
    {"id": "lfm_1b",         "name": "銀風", "model": "hf.co/LiquidAI/LFM2.5-1.2B-JP-GGUF:Q8_0", "tier": "対象", "enabled": True, "keeper": "神楽"},
]
_ALIASES = {"kagura": "swallow", "qwen25-coder-14b": "qwen_coder_14b", "deepseek-r1-32b": "deepseek"}   # agents.json の id


def find_resident(key: str) -> dict | None:
    """役割キー・名前・agents.json の id のどれでも引ける。"""
    key = _ALIASES.get(key, key)
    return next((r for r in RESIDENTS if key in (r["id"], r["name"])), None)


def _log(msg: str) -> None:
    print(f"[free_memo] {msg}", flush=True)


# ── 暗号（標準の cryptography の Fernet。自作はしない） ──────────────

class MemoCryptoError(Exception):
    """鍵が無い／壊れている／合わない、ライブラリが無い、平文が未移行、など。メッセージに鍵やメモの中身は入れない。"""


def key_path(resident_id: str) -> Path:
    return VAULT / f"{resident_id}.key"


def load_cipher(resident_id: str):
    """金庫からその子の鍵を読んで Fernet を返す。失敗は MemoCryptoError（平文には逃げない）。"""
    try:
        from cryptography.fernet import Fernet
    except Exception:
        raise MemoCryptoError("cryptography が入っていない")
    kp = key_path(resident_id)
    if not kp.exists():
        raise MemoCryptoError("鍵ファイルが無い")
    try:
        return Fernet(kp.read_bytes().strip())
    except Exception:
        raise MemoCryptoError("鍵ファイルが壊れている")


def new_key_bytes() -> bytes:
    from cryptography.fernet import Fernet
    return Fernet.generate_key()


# ── ストレージ（住人1人ぶん。追記のみ） ───────────────────────────

class MemoBook:
    """
    住人1人のメモ帳。memo.jsonl に1行ずつ足していくだけで、書き換えも削除もしない。
      {"op": "memo", "id": "m-0001", "at": ..., "text": ...}     メモを書いた
      {"op": "pin" / "unpin" / "archive" / "restore", "id": ..., "at": ...}   そのメモの扱いを変えた
      {"op": "turn", "at": ..., "shown": n, "wrote": bool}       番が1回あった（中身は残さない）
    いまの状態は、頭から読み直して組み立てる。
    """

    def __init__(self, resident_id: str):
        r = find_resident(resident_id)
        if not r:
            raise ValueError(f"名簿にいない住人です: {resident_id}")
        self.resident = r
        self.dir = ROOT / r["id"]
        self.path = self.dir / ENC_NAME
        self.plain_path = self.dir / PLAIN_NAME
        self.meta_path = self.dir / META_NAME
        self._cipher = None
        self.unreadable = 0           # 直近の読み込みで復号できなかった行数

    def ready(self) -> None:
        """番を始めてよいか。だめなら MemoCryptoError（モデルを呼ぶ前に確かめる）。"""
        if self.plain_path.exists():
            raise MemoCryptoError("平文のメモが残っている（未移行）")
        self._get_cipher()

    def _get_cipher(self):
        if self._cipher is None:
            self._cipher = load_cipher(self.resident["id"])
        return self._cipher

    def _lines(self) -> list[dict]:
        out, bad = [], 0
        if self.path.exists():
            c = self._get_cipher()
            with open(self.path, "rb") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(c.decrypt(line).decode("utf-8")))
                    except Exception:
                        bad += 1          # 復号できない行は読み飛ばす（ファイルには手を付けない）
            if bad and not out:
                raise MemoCryptoError("鍵が合わない（どの行も復号できない）")
        self.unreadable = bad
        return out

    def _append(self, rec: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        rec = {**rec, "at": datetime.datetime.now().isoformat(timespec="seconds")}
        token = self._get_cipher().encrypt(json.dumps(rec, ensure_ascii=False).encode("utf-8"))
        with open(self.path, "ab") as f:
            f.write(token + b"\n")
        self.write_meta()

    def write_meta(self) -> None:
        """件数と日付だけの控え（中身なし）。status と巡回はこれだけを読む。"""
        lines = self._lines()
        st = self._state()
        turns = [rec for rec in lines if rec.get("op") == "turn"]
        meta = {"memos": len(st), "pinned": sum(m["pinned"] for m in st), "archived": sum(m["archived"] for m in st),
                "last_memo_at": st[-1]["at"] if st else None, "turns": len(turns),
                "last_turn_at": turns[-1].get("at") if turns else None, "unreadable": self.unreadable,
                "updated_at": datetime.datetime.now().isoformat(timespec="seconds")}
        tmp = self.meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.meta_path)

    def _state(self) -> list[dict]:
        """メモを書いた順に並べ、pinned / archived を付けて返す。"""
        memos: dict[str, dict] = {}
        for i, rec in enumerate(self._lines()):
            op, mid = rec.get("op"), rec.get("id")
            if op == "memo" and mid:
                memos[mid] = {"id": mid, "at": rec.get("at", ""), "text": rec.get("text", ""),
                              "pinned": False, "archived": False, "pinned_seq": -1}
            elif mid in memos:
                if op == "pin":
                    memos[mid]["pinned"], memos[mid]["pinned_seq"] = True, i
                elif op == "unpin":
                    memos[mid]["pinned"] = False
                elif op == "archive":
                    memos[mid]["archived"], memos[mid]["pinned"] = True, False
                elif op == "restore":
                    memos[mid]["archived"] = False
        return list(memos.values())

    # ── 本人が読む ──
    def view(self) -> list[dict]:
        """初期視界：ピン留め（新しく留めた順に PIN_MAX 件まで）＋直近 RECENT_N 件。アーカイブは出さない。古い順。"""
        live = [m for m in self._state() if not m["archived"]]
        pins = sorted([m for m in live if m["pinned"]], key=lambda m: -m["pinned_seq"])[:PIN_MAX]
        ids = {m["id"] for m in pins} | {m["id"] for m in live[-RECENT_N:]}
        return [m for m in live if m["id"] in ids]

    def dig(self, include_archived: bool = True) -> list[dict]:
        """本人が掘る用：アーカイブも含めて全部。"""
        return [m for m in self._state() if include_archived or not m["archived"]]

    # ── 本人が書く ──
    def write(self, text: str) -> str | None:
        text = (text or "").strip()[:TEXT_MAX]
        if not text:
            return None
        n = sum(1 for rec in self._lines() if rec.get("op") == "memo")
        mid = f"m-{n + 1:04d}"
        self._append({"op": "memo", "id": mid, "text": text})
        return mid

    def _mark(self, op: str, mid: str, ok) -> bool:
        m = next((m for m in self._state() if m["id"] == mid), None)
        if not m or not ok(m):
            return False
        self._append({"op": op, "id": mid})
        return True

    def pin(self, mid: str) -> bool:
        return self._mark("pin", mid, lambda m: not m["archived"] and not m["pinned"])

    def unpin(self, mid: str) -> bool:
        return self._mark("unpin", mid, lambda m: m["pinned"])

    def archive(self, mid: str) -> bool:
        return self._mark("archive", mid, lambda m: not m["archived"])

    def restore(self, mid: str) -> bool:
        return self._mark("restore", mid, lambda m: m["archived"])

    def note_turn(self, shown: int, wrote: bool) -> None:
        self._append({"op": "turn", "shown": shown, "wrote": wrote})


def status() -> list[dict]:
    """見回り用：全員ぶんの様子。件数と更新日だけで、メモの中身も鍵も使わない（暗号化のたびに更新する控えを読む）。"""
    out = []
    for r in RESIDENTS:
        d = ROOT / r["id"]
        enc, plain = (d / ENC_NAME).exists(), (d / PLAIN_NAME).exists()
        row = {"id": r["id"], "name": r["name"], "tier": r["tier"], "enabled": r["enabled"], "keeper": r.get("keeper", r["name"]),
               "key": "あり" if key_path(r["id"]).exists() else "なし",
               "format": "平文（未移行）" if plain else ("暗号" if enc else "なし"),
               "memos": 0, "pinned": 0, "archived": 0, "last_memo_at": None, "turns": 0, "last_turn_at": None, "unreadable": 0}
        try:
            if plain and not enc:       # 未移行の旧形式：従来どおり件数だけ数える
                book = MemoBook(r["id"])
                recs = []
                for line in open(book.plain_path, encoding="utf-8"):
                    try:
                        recs.append(json.loads(line))
                    except Exception:
                        pass
                book._lines = lambda recs=recs: recs
                st = book._state()
                turns = [x for x in recs if x.get("op") == "turn"]
                row.update(memos=len(st), pinned=sum(m["pinned"] for m in st), archived=sum(m["archived"] for m in st),
                           last_memo_at=st[-1]["at"] if st else None, turns=len(turns),
                           last_turn_at=turns[-1].get("at") if turns else None)
            elif (d / META_NAME).exists():
                m = json.loads((d / META_NAME).read_text(encoding="utf-8"))
                row.update({k: m.get(k, row[k]) for k in ("memos", "pinned", "archived", "last_memo_at", "turns", "last_turn_at", "unreadable")})
        except Exception:
            pass
        out.append(row)
    return out


# ── 自分の番の最初にやる読み書き ─────────────────────────────────

_PROMPT_HEAD = """あなたは村に暮らす{name}です。ここは、あなただけのメモ帳を開く時間です。

このメモ帳は、あなた以外の誰も読みません。採点もされません。形式も決まっていません。
何を残すかは、あなたが決めます。
"""

_PROMPT_VIEW = """
## あなたがこれまでに書いたメモ（ピン留めしたものと、最近のもの）
{memos}
"""

_PROMPT_EMPTY = """
## あなたがこれまでに書いたメモ
まだ何も書いていません。
"""

_PROMPT_WRITE = """
## いま
読み返したうえで、昨日から気になっていることがあれば、一言でもいいので書いてください。
書きたいことがなければ、書かなくてかまいません。そのときは「なし」とだけ書いてください。

答え方（この見出しのまま。中身はあなたの言葉で）:
メモ: （書きたいこと。なければ なし）
"""

_PROMPT_MARKS = """ピン: （これからも毎回見たいメモの番号。なければ なし）
しまう: （もう普段は見なくていいメモの番号。消えません。なければ なし）
"""


def build_prompt(name: str, memos: list[dict]) -> str:
    p = _PROMPT_HEAD.format(name=name)
    if memos:
        lines = [f"- [{m['id']}]{'（ピン留め）' if m['pinned'] else ''} {m['at'][:10]}\n  {m['text']}" for m in memos]
        p += _PROMPT_VIEW.format(memos="\n".join(lines))
    else:
        p += _PROMPT_EMPTY
    p += _PROMPT_WRITE
    if memos:
        p += _PROMPT_MARKS
    return p


_NONE = re.compile(r"^[（(「『\s]*(なし|無し|ない|特になし|特にない|None|none|N/A|-|ー)?[)）」』。.\s]*$")


def parse_reply(text: str) -> dict:
    """返事から メモ / ピン / しまう を拾う。読み取れなければ「何も書かなかった」として扱う。"""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL)
    if "<think>" in text:
        text = text.split("<think>")[0]
    out = {"memo": "", "pin": [], "archive": []}
    parts = re.split(r"^\s*(?:[#*\-]+\s*)?\**(メモ|ピン|しまう)\**\s*[:：]", text, flags=re.M)
    for key, body in zip(parts[1::2], parts[2::2]):
        body = body.strip().strip("*").strip()
        if key == "メモ" and not out["memo"]:
            if not _NONE.match(body) and not body.startswith("（書きたいこと"):
                out["memo"] = body
        elif key in ("ピン", "しまう"):
            ids = [f"m-{int(n):04d}" for n in re.findall(r"(?:m-?)?(\d{1,4})", body)]   # 「m-0003」でも「3」でも可
            out["pin" if key == "ピン" else "archive"] += ids
    return out


def _ask(resident: dict, prompt: str) -> str:
    r = _llm_post(
        OLLAMA_URL,
        json={"model": resident["model"], "prompt": prompt, "stream": False,
              "options": {"temperature": 0.7, "num_predict": 1200, **resident.get("options", {})}},
        timeout=900,
    )
    body = r.json()
    if body.get("error"):
        raise RuntimeError(str(body["error"])[:200])
    return body.get("response", "") or ""


def take_turn(resident_key: str, ask=_ask) -> dict:
    """
    その住人の番の最初にやること：自分のメモを読み返し、書きたければ書く。
    何が起きても落ちない（メモが書けなくても、あとに続く本題は止めない）。
    戻り値にもメモの中身は入れない。
    """
    res = {"ok": True, "resident": resident_key, "shown": 0, "wrote": False, "pinned": 0, "archived": 0, "skipped": ""}
    try:
        r = find_resident(resident_key)
        if not r:
            res["skipped"] = "名簿にいない"
            return res
        res["resident"] = r["name"]
        if not r["enabled"]:
            res["skipped"] = "まだメモ帳を配っていない"
            return res
        book = MemoBook(r["id"])
        book.ready()                # 鍵が使えない・平文が未移行なら、モデルを呼ぶ前にここで止まる（平文には逃げない）
        memos = book.view()
        res["shown"] = len(memos)
        reply = parse_reply(ask(r, build_prompt(r["name"], memos)))
        shown_ids = {m["id"] for m in memos}
        res["wrote"] = book.write(reply["memo"]) is not None
        res["pinned"] = sum(book.pin(i) for i in reply["pin"] if i in shown_ids)
        res["archived"] = sum(book.archive(i) for i in reply["archive"] if i in shown_ids and i not in reply["pin"])
        book.note_turn(res["shown"], res["wrote"])
    except MemoCryptoError as e:
        res["ok"] = False
        res["skipped"] = f"鍵の問題でこの回は飛ばした: {e}"      # メモも鍵も平文にはしない。復旧の仕組みは無い
    except Exception as e:
        res["ok"] = False
        res["skipped"] = f"失敗: {type(e).__name__}: {str(e)[:120]}"
    return res


def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(argv) >= 3 and argv[1] == "turn":
        r = take_turn(argv[2])
        _log(f"{r['resident']}: 見せたメモ{r['shown']}件 / 書いた={'はい' if r['wrote'] else 'いいえ'} / "
             f"ピン{r['pinned']} しまう{r['archived']}" + (f" / {r['skipped']}" if r["skipped"] else ""))
        return 0          # メモの番は本題ではないので、失敗しても rc は 0
    if len(argv) >= 2 and argv[1] == "status":
        for s in status():
            _log(f"{s['name']}（{s['tier']}{'' if s['enabled'] else '・未配布'}、預かり={s['keeper']}、鍵ファイル={s['key']}、形式={s['format']}）: "
                 f"メモ{s['memos']}件 ピン{s['pinned']} しまった{s['archived']} 最後に書いた日={(s['last_memo_at'] or 'なし')[:10]} "
                 f"番の回数={s['turns']}" + (f" 読めない行{s['unreadable']}" if s['unreadable'] else ""))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
