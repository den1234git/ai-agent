"""plaza.py / treasure_game.py の確認。Ollama は呼ばず、一時フォルダだけを使う。  python test_plaza_treasure.py"""
import os
import sys
import json
import random
import tempfile

_TMP = tempfile.mkdtemp(prefix="plaza_test_")
os.environ["PLAZA_ROOT"] = _TMP
os.environ["FREE_MEMO_ROOT"] = os.path.join(_TMP, "free_memo")
import plaza
import treasure_game as tg

assert str(plaza.ROOT) == _TMP and str(tg.STATE_PATH).startswith(_TMP), "本物の置き場を触らないこと"


def says(reply):
    return lambda resident, prompt: reply


def test_plaza():
    assert plaza.posts() == [] and plaza.post("swallow", "神楽", "  ") is None and not plaza.PATH.exists()
    r = plaza.visit("神楽", says("ひとこと: こんばんは。だれかいる？\n返信先: なし"))
    assert r["ok"] and r["wrote"] and r["unread"] == 0
    seen = []
    r = plaza.visit("愛慧", lambda res, p: seen.append(p) or "ひとこと: いるよ。\n返信先: p-1")
    assert r["unread"] == 1 and r["wrote"] and "こんばんは" in seen[-1]
    assert plaza.posts()[-1]["reply_to"] == "p-000001"
    assert plaza.visit("愛慧", says("ひとこと: なし"))["unread"] == 0                # 自分の発言は未読にならない
    r = plaza.visit("神楽", says("ひとこと: （書きたいこと。なければ なし）"))       # 見本の丸写しは書かない
    assert r["unread"] == 1 and not r["wrote"]
    assert plaza.visit("神楽", says("形式を無視した文章"))["unread"] == 0            # 読んだら既読になる
    assert plaza.visit("文爺", says("ひとこと: わしも"))["skipped"] and len(plaza.posts()) == 2   # 参加者以外は書けない
    assert plaza.visit("だれか", says("x"))["skipped"] == "名簿にいない"

    def boom(res, p):
        raise RuntimeError("Ollama が落ちた")
    assert not plaza.visit("理明", boom)["ok"]                                      # 落ちない
    # 3日より前は視界から外れるが、消えない
    with open(plaza.PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps({"op": "say", "id": "p-old", "at": "2020-01-01T00:00:00", "who": "qwen3",
                            "name": "理明", "text": "むかしの話"}, ensure_ascii=False) + "\n")
    assert "むかしの話" not in [p["text"] for p in plaza.posts()]
    assert "むかしの話" in [p["text"] for p in plaza.dig()]
    assert "こんばんは" not in json.dumps(plaza.status(), ensure_ascii=False)        # 見回りには中身を出さない
    assert plaza.status()["today"] == 2
    for i in range(20):
        plaza.post("qwen3", "理明", f"連投{i}")
    assert len(plaza.unread("swallow")) == plaza.UNREAD_MAX                          # 未読の上限


def test_map():
    for seed in range(200):
        rng = random.Random(seed)
        n = rng.randint(4, 12)
        rooms = tg.make_map(rng, n)
        assert tg.ROOMS_MIN <= len(rooms) <= tg.ROOMS_MAX
        assert len(tg.bfs(rooms, tg.START)) == len(rooms)                            # 全部屋に行ける
        back = {"北": "南", "南": "北", "東": "西", "西": "東"}
        for a, room in rooms.items():
            for d, b in room["exits"].items():
                assert rooms[b]["exits"][back[d]] == a                               # 行った道は戻れる


def plaza_text(game_id):
    return "\n".join(p["text"] for p in plaza.dig() if p.get("game") == game_id)


def test_game():
    s = tg.new_game("神楽", "愛慧", n_rooms=7, seed=3)
    gid, treasure = s["id"], s["treasure"]
    assert s["turn"] == "explorer" and treasure != tg.START and tg.bfs(s["rooms"], tg.START)[treasure] >= 2
    assert treasure not in plaza_text(gid)                                           # 開始の知らせに宝の場所は無い
    try:
        tg.new_game("神楽", "文爺")
        assert False
    except ValueError:
        pass

    # 番でない住人は何もしない
    assert tg.take_turn("神楽", says("ヒント: x"))["skipped"] == "いまはこの住人の番ではない"
    assert tg.take_turn("理明", says("手: 北"))["skipped"] and tg.load()["moves"] == 0

    # 探索者に見せるものに、地図と宝は入らない
    seen = []
    wall = next(d for d in tg.DIRS if d not in s["rooms"][tg.START]["exits"])
    r = tg.take_turn("愛慧", lambda res, p: seen.append(p) or f"手: {wall}\nひとこと: なし")
    assert r["did"] == "move" and "壁だった" in plaza_text(gid) and tg.load()["pos"] == tg.START
    assert "宝のある部屋" not in seen[-1] and "地図" not in seen[-1] and "→" not in seen[-1]
    assert tg.load()["turn"] == "guide"                                              # 状態はファイルに残り、番が移る

    # 案内役だけに地図と宝が見える。ヒントの検査
    r = tg.take_turn("神楽", lambda res, p: seen.append(p) or f"ヒント: {treasure}にあるよ")
    assert f"宝のある部屋: {treasure}" in seen[-1] and "方角（北・南・東・西）は書けません" in seen[-1]
    assert r["rejected"] == 2 and not r["posted"] and "渡せませんでした" in seen[-1]   # 部屋名入りは弾く（言い直しも1回だけ）
    assert f"{treasure}にあるよ" not in plaza_text(gid) and "ヒントを置かなかった" in plaza_text(gid)
    spaced = "　".join(treasure)
    assert tg.check_text(tg.load(), f"「{spaced}」だよ", True)                       # 空白をはさんでも弾く
    assert tg.check_text(tg.load(), "北へ行くといい", False) and not tg.check_text(tg.load(), "北へ行くといい", True)

    # 停滞 → 強いヒント解禁（解禁はコードが決める）
    tg.take_turn("愛慧", says("手: 調べる"))
    r = tg.take_turn("神楽", says("ヒント: 北のほうだよ"))
    assert not r["strong"] and r["rejected"] == 2                                    # まだ方角は言えない
    tg.take_turn("愛慧", says("手: うーん、どうしよう"))                                     # 読めない手は「立ち止まる」
    assert "立ち止まって" in plaza_text(gid) and tg.strong_hint(tg.load())
    r = tg.take_turn("神楽", lambda res, p: seen.append(p) or "ヒント: 遠回りせず、近づく出口へ")
    assert r["strong"] and r["posted"] and "宝に近づく出口" in seen[-1] and "強いヒント" in seen[-1]

    # 小物：宝とは別の部屋に1つ。調べると気づき、取ると拾える。拾っても宝探しは進まない
    st = tg.load()
    assert st["item"] in tg.ITEM_WORDS and st["item_room"] in st["rooms"]
    assert st["item_room"] not in (st["treasure"], tg.START) and not st["item_taken"]
    assert st["item"] not in plaza_text(gid) and st["item"] not in tg.explorer_view(st)
    it = json.loads(json.dumps(st))
    it["pos"] = it["item_room"]
    text, found = tg.apply_move(it, "取る")                                          # 調べる前でも拾える
    assert it["item_taken"] and not found and it["item"] in text
    assert "取るものがなかった" in tg.apply_move(it, "取る")[0]                       # 2度は拾えない
    it = json.loads(json.dumps(st))
    it["pos"] = it["item_room"]
    text, found = tg.apply_move(it, "調べる")
    assert not found and it["item"] in text and it["item"] in tg.explorer_view(it) and "調べる" not in tg._options(it)
    assert f"{st['item']}が{st['item_room']}にある" in tg.guide_view(st)
    it = json.loads(json.dumps(st))
    it["pos"] = it["treasure"]
    assert tg.apply_move(it, "取る")[1] is False and tg.apply_move(it, "調べる")[1] is True

    # 長い停滞のひと押しは、どの部屋にいても同じ文。方角・部屋名・近道は入らない
    pushes = set()
    for pos in s["rooms"]:
        st = tg.load()
        st.update(pos=pos, since_progress=tg.PUSH_N, turn="guide")
        tg.save(st)
        before = len(plaza.dig())
        assert tg.take_turn("神楽", says("ヒント: なし"))["pushed"]
        pushes |= {p["text"] for p in plaza.dig()[before:] if "ひと押し" in p["text"]}
    assert len(pushes) == 1
    push = pushes.pop()
    assert not any(w in push for w in list(s["rooms"]) + tg._DIR_WORDS + ["近道", "出口"])
    st = tg.load()
    st.update(pos=tg.START, since_progress=tg.STALL_N, turn="explorer")
    tg.save(st)

    # 宝まで歩く（試験なので状態を覗いて最短で進む）。途中の広場に宝の場所は出ない
    for _ in range(30):
        st = tg.load()
        if st["id"] != gid:
            break
        if st["turn"] == "guide":
            tg.take_turn("神楽", says("ヒント: なし"))
            continue
        dist = tg.bfs(st["rooms"], st["treasure"])
        here = st["pos"]
        if here == st["treasure"]:
            assert tg.take_turn("愛慧", says("手: 取る"))["found"] is False        # 「取る」では見つからない
            assert "取るものがなかった" in plaza_text(gid)
            tg.take_turn("神楽", says("ヒント: そこだよ、よく見て"))
            r = tg.take_turn("愛慧", says("手: 調べる\nひとこと: あった！"))        # 宝の部屋で「調べる」＝発見
            assert r["found"]
        else:
            d = next(d for d, room in st["rooms"][here]["exits"].items() if dist[room] < dist[here])
            tg.take_turn("愛慧", says(f"手: {d}"))
    text = plaza_text(gid)
    assert "宝を見つけた" in text and "あった！" in text and "宝のある部屋" not in text and "→" not in text

    # 見つけたら役が入れ替わり、見つけた子が隠す番になる
    st = tg.load()
    assert st["id"] != gid and st["round"] == 2 and st["turn"] == "hide" and st["treasure"] is None
    assert st["guide"] == "llama3_1" and st["explorer"] == "swallow" and tg.whose_turn(st) == "llama3_1"
    assert len([l for l in open(tg.HISTORY_PATH, encoding="utf-8")]) == 1
    assert tg.take_turn("神楽", says("手: 北"))["skipped"]                           # 隠している間、探索者は動けない

    # 隠す番の検査：空の手がかり・無い部屋・玄関・部屋名入りの手がかりは通らない
    far = next(n for n in st["rooms"] if n != tg.START)
    assert tg.check_hide(st, far, " ") and tg.check_hide(st, "宝物殿", "ここ") and tg.check_hide(st, tg.START, "ここ")
    assert tg.check_hide(st, far, f"{far}を見て") and tg.check_hide(st, far, "静かな場所") is None
    cut = json.loads(json.dumps(st))
    for room in cut["rooms"].values():                                               # 道を切った地図では通らない
        room["exits"] = {d: b for d, b in room["exits"].items() if far not in (b,)}
    cut["rooms"][far]["exits"] = {}
    assert tg.check_hide(cut, far, "静かな場所") == "その部屋には道が繋がっていない"
    r = tg.take_turn("愛慧", says(f"部屋: {far}\n手がかり: なし"))
    assert not r["ok"] and tg.load()["turn"] == "hide" and tg.load()["hide_tries"] == 1
    r = tg.take_turn("愛慧", lambda res, p: seen.append(p) or f"部屋: {far}\n手がかり: 静かで涼しい場所")
    assert r["ok"] and "前回は決まりませんでした" in seen[-1]
    st = tg.load()
    assert st["turn"] == "explorer" and st["treasure"] == far and st["clue"] == "静かで涼しい場所"
    assert far not in plaza_text(st["id"])
    tg.take_turn("神楽", says("手: 手がかり"))
    assert "静かで涼しい場所" in plaza_text(st["id"])

    # 何度も決まらなければエンジンが隠す。失敗しても落ちない。戻り値に地図や宝は入らない
    s2 = tg.new_game("理明", "神楽", n_rooms=6, seed=1, hider=True)
    for _ in range(tg.HIDE_TRIES):
        r = tg.take_turn("理明", says("よくわからない"))
    assert r["by_engine"] and tg.load()["turn"] == "explorer" and tg.load()["treasure"]

    def boom(res, p):
        raise RuntimeError("Ollama が落ちた")
    r = tg.take_turn("神楽", boom)
    assert not r["ok"] and tg.load()["moves"] == 0 and tg.load()["turn"] == "explorer"
    assert tg.load()["treasure"] not in json.dumps(r, ensure_ascii=False)
    assert tg.main(["treasure_game.py", "status"]) == 0 and tg.main(["treasure_game.py", "turn", "だれか"]) == 0
    assert tg.parse_move("手: （上の中から1つ）") is None and tg.parse_move("") is None
    assert tg.parse_move("西") == "西" and tg.parse_move("南 … 南の出口から、となりの部屋へ進む\nひとこと: なし") == "南"
    assert tg.parse_move("手: 手がかり") == "手がかり" and tg.parse_move("手: 取る（調べる前に）") == "取る"
    assert tg.parse_move("<think>南かな</think>\n**手**: 東へ進む\nひとこと: なし") == "東"


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    for t in (test_plaza, test_map, test_game):
        t()
        print("OK", t.__name__)
    print("全部OK（一時フォルダ:", _TMP, "）")
