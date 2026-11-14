"""free_memo.py の確認。Ollama は呼ばず、一時フォルダだけを使う。  python test_free_memo.py"""
import os
import sys
import json
import tempfile

_TMP = tempfile.mkdtemp(prefix="free_memo_test_")
os.environ["FREE_MEMO_ROOT"] = _TMP
import free_memo as fm

assert str(fm.ROOT) == _TMP, "本物の置き場を触らないこと"


def test_storage():
    b = fm.MemoBook("神楽")
    assert b.view() == [] and b.write("   ") is None and not b.path.exists()      # 空は書かない
    ids = [b.write(f"メモ{i}") for i in range(1, 9)]
    assert ids[0] == "m-0001" and ids[-1] == "m-0008"
    assert [m["id"] for m in b.view()] == ids[-fm.RECENT_N:]                       # 直近だけ
    assert b.pin("m-0001") and not b.pin("m-0001") and not b.pin("m-9999")
    v = b.view()
    assert v[0]["id"] == "m-0001" and v[0]["pinned"] and len(v) == fm.RECENT_N + 1  # ピン＋直近
    assert b.archive("m-0008") and "m-0008" not in [m["id"] for m in b.view()]     # 退けたら視界から消える
    assert "m-0008" in [m["id"] for m in b.dig()]                                  # 掘れば出てくる
    assert b.archive("m-0001") and not any(m["pinned"] for m in b.view())          # 退けたらピンも外れる
    assert b.restore("m-0001") and b.unpin("m-0001") is False
    lines = b.path.read_text(encoding="utf-8").splitlines()
    assert sum(json.loads(l)["op"] == "memo" for l in lines) == 8                  # 追記のみ。メモの行は減らない
    assert len(b.write("あ" * 5000) and b.dig()[-1]["text"]) == fm.TEXT_MAX


def test_closed():
    a, k = fm.MemoBook("愛慧"), fm.MemoBook("kagura")
    a.write("愛慧だけのメモ")
    assert a.dir != k.dir and "愛慧だけのメモ" not in json.dumps(k.dig(), ensure_ascii=False)
    assert "愛慧だけのメモ" not in json.dumps(fm.status(), ensure_ascii=False)      # 見回りには中身を出さない
    st = {s["name"]: s for s in fm.status()}
    assert st["愛慧"]["memos"] == 1 and st["文爺"]["memos"] == 0 and len(st) == 14
    try:
        fm.MemoBook("朶風")
        assert False
    except ValueError:
        pass


def test_parse():
    p = fm.parse_reply
    assert p("メモ: なし")["memo"] == "" and p("")["memo"] == "" and p("メモ:")["memo"] == ""
    assert p("メモ: （書きたいこと。なければ なし）")["memo"] == ""                 # 見本の丸写しは書かない
    assert p("メモ: 特になし。\nピン: なし\nしまう: なし") == {"memo": "", "pin": [], "archive": []}
    r = p("<think>考え中</think>\nメモ: 昨日の予想は早合点だった。\n次はゆっくり見る。\nピン: m-0002、3\nしまう: [m-0001]")
    assert r["memo"] == "昨日の予想は早合点だった。\n次はゆっくり見る。"
    assert r["pin"] == ["m-0002", "m-0003"] and r["archive"] == ["m-0001"]
    assert p("**メモ**: 太字でも読める")["memo"] == "太字でも読める"
    assert p("形式を無視した自由な文章")["memo"] == ""                              # 読み取れなければ書かない
    assert p("<think>閉じない考え")["memo"] == ""


def test_turn():
    seen = []

    def ask(reply):
        def _ask(resident, prompt):
            seen.append(prompt)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return _ask

    r = fm.take_turn("理明", ask("メモ: はじめてのメモ"))
    assert r["ok"] and r["wrote"] and r["shown"] == 0
    assert "ピン:" not in seen[-1] and "まだ何も書いていません" in seen[-1]          # 初回はピンの欄を出さない
    r = fm.take_turn("理明", ask("メモ: なし\nピン: m-0001\nしまう: m-0001"))
    assert r["ok"] and not r["wrote"] and r["shown"] == 1 and r["pinned"] == 1 and r["archived"] == 0
    assert "はじめてのメモ" in seen[-1] and "（ピン留め）" not in seen[-1]
    r = fm.take_turn("理明", ask("メモ: なし\nピン: m-0777"))                        # 見せていない番号は無視
    assert r["pinned"] == 0 and "（ピン留め）" in seen[-1]
    r = fm.take_turn("理明", ask(RuntimeError("Ollama が落ちた")))                   # 落ちない
    assert not r["ok"] and "失敗" in r["skipped"] and not r["wrote"]
    n = len(seen)
    assert fm.take_turn("文爺", ask("メモ: 書きたい"))["skipped"] and len(seen) == n  # 未配布の住人は呼ばない
    assert fm.take_turn("だれか", ask("x"))["skipped"] == "名簿にいない"
    assert "はじめてのメモ" not in json.dumps(r, ensure_ascii=False)                 # 戻り値に中身を入れない
    assert not any(ch.isdigit() for ch in fm.build_prompt("神楽", []))              # 見本に具体的な数字を入れない
    assert fm.main(["free_memo.py", "turn", "だれか"]) == 0 and fm.main(["free_memo.py", "status"]) == 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    for t in (test_storage, test_closed, test_parse, test_turn):
        t()
        print("OK", t.__name__)
    print("全部OK（一時フォルダ:", _TMP, "）")
