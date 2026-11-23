"""
treasure_game.py — 広場のペア遊び「宝探し」：非同期ターン制のエンジン

仕様: docs/広場_宝探し_最終仕様_20261114.md

原則: 判定は全部コード側（決定的）。LLM が決めるのは「どの手を打つか」と「文章」だけ。
  - 地図づくり・到達できる保証・移動の可否・発見の判定・ヒントの強さの解禁・ヒントの検査は、すべてこのファイルがやる。
  - 採点なし・勝敗なし。

情報の分け方:
  - 探索者に見せるのは explorer_view（今いる部屋・出口の方角・自分が通った部屋）と、広場に載ったやり取りだけ。
  - 案内役に見せる guide_view（地図ぜんぶ・宝の部屋）は、案内役の番のプロンプトにだけ入れる。
    広場（plaza.jsonl）にも標準出力にも書かない。
  - 状態ファイル（地図と宝の位置を含む）は F:\\kagura\\plaza\\game\\ に置き、住人には直接見せない。

手番: state["turn"] が "explorer" / "guide" / "hide" のどれか。その役の住人が巡回で来たときだけ1手すすむ。
  探索者が1手 → エンジンが結果を広場に書く → 案内役が次の番にヒントを1つ → くり返し。
  勝利条件は「宝の部屋で調べる」（試作どおり）。「取る」は1部屋に置いた小物を拾うだけで、進行には関係しない。
  宝を見つけたら役を入れ替え、見つけた子が次の宝を隠す（hide）。

ヒントの段階（解禁はコードが決める）:
  - ふだん（遠いヒント）: 方角（北・南・東・西）を言えない。
  - 探索者が STALL_N 手つづけて宝に近づけなかったら、強いヒント解禁: 方角を言ってよい。
  - どの段階でも、宝の部屋の名前が入ったヒントは弾く。
  - PUSH_N 手つづけて近づけなかったら、案内役のヒントに加えて進行役（コード）が一言足す。
    どの部屋にいても同じ文で、「調べる」「取る」という手があることの思い出しだけ。位置・方角・部屋名・近道は出さない。

使い方:
  python treasure_game.py new <案内役> <探索者> [部屋数6-8] [seed]   新しい遊びを始める（最初の宝はエンジンが隠す）
  python treasure_game.py turn <住人>     その住人の番なら1手すすめる（番でなければ何もしない）
  python treasure_game.py status          進み具合（地図と宝の位置は出さない）
"""
from __future__ import annotations

import os
import re
import sys
import json
import random
import datetime
import unicodedata
from collections import deque

import free_memo as fm
import plaza

GAME_DIR = plaza.ROOT / "game"
STATE_PATH = GAME_DIR / "treasure_state.json"
HISTORY_PATH = GAME_DIR / "treasure_history.jsonl"

ROOMS_MIN, ROOMS_MAX = 6, 8

# 宝探しに出られる住人（役割キー）。広場の雑談の参加者（plaza.MEMBERS）とは別のリスト。
# 面倒見ペアの小さい子（翠風＝router）を探索者に迎えるために分けた。雑談の参加者は増やさない。
GAME_MEMBERS = set(plaza.MEMBERS) | {"router"}


def game_member(key: str) -> dict | None:
    r = fm.find_resident(key)
    return r if r and r["id"] in GAME_MEMBERS else None

STALL_N = 3          # この手数つづけて宝に近づけなかったら、強いヒント解禁
PUSH_N = 6           # この手数つづけて近づけなかったら、進行役（コード）が位置に依らない一言を足す
PUSH_TEXT = "（進行役のひと押し）{explorer}、近くのものを調べてみたら？　部屋は「調べる」ことができて、見つけたものは「取る」ことができるよ。"
HIDE_TRIES = 3     # 隠す番でこの回数つづけて決まらなければ、エンジンが代わりに隠す
HINT_MAX = 200       # ヒント・手がかり・一言の長さの上限（文字）

START = "玄関"
ROOM_POOL = ["書庫", "台所", "中庭", "物置", "鐘楼", "井戸端", "納戸", "茶室", "土蔵", "厩舎", "縁側", "温室"]
ITEM_WORDS = ["古い鍵", "真鍮の羅針盤", "欠けた地図", "銀の鈴", "木彫りの鳥"]     # 試作と同じ小物
DIRS = {"北": (0, 1), "南": (0, -1), "東": (1, 0), "西": (-1, 0)}
ACTIONS = ["北", "南", "東", "西", "調べる", "取る", "手がかり"]
_DIR_WORDS = ["北", "南", "東", "西", "きた", "みなみ", "ひがし", "にし"]


def _log(msg: str) -> None:
    print(f"[treasure] {msg}", flush=True)


# ── 地図（コードが作り、コードが確かめる） ─────────────────────────

def bfs(rooms: dict, src: str) -> dict:
    dist = {src: 0}
    q = deque([src])
    while q:
        cur = q.popleft()
        for nxt in rooms[cur]["exits"].values():
            if nxt not in dist:
                dist[nxt] = dist[cur] + 1
                q.append(nxt)
    return dist


def make_map(rng: random.Random, n: int) -> dict:
    """格子の上に n 部屋をつなげて置く（北の反対は必ず南になる）。全部屋が玄関から行ける。"""
    n = max(ROOMS_MIN, min(ROOMS_MAX, n))
    cells = [(0, 0)]
    while len(cells) < n:
        x, y = rng.choice(cells)
        dx, dy = rng.choice(list(DIRS.values()))
        if (x + dx, y + dy) not in cells:
            cells.append((x + dx, y + dy))
    names = [START] + rng.sample(ROOM_POOL, n - 1)
    at = dict(zip(cells, names))
    rooms = {name: {"pos": list(pos), "exits": {}} for pos, name in at.items()}
    for (x, y), name in at.items():
        for d, (dx, dy) in DIRS.items():
            if (x + dx, y + dy) in at:
                rooms[name]["exits"][d] = at[(x + dx, y + dy)]
    # 道を少し減らして迷える形にする（つながりが切れる削り方はしない）
    back = {"北": "南", "南": "北", "東": "西", "西": "東"}
    pairs = [(a, d) for a in rooms for d in ("北", "東") if d in rooms[a]["exits"]]
    rng.shuffle(pairs)
    for a, d in pairs[: max(0, len(pairs) - (n - 1)) // 2]:
        b = rooms[a]["exits"].pop(d)
        del rooms[b]["exits"][back[d]]
        if len(bfs(rooms, START)) < n:
            rooms[a]["exits"][d] = b
            rooms[b]["exits"][back[d]] = a
    assert len(bfs(rooms, START)) == n
    return rooms


def _default_clue(rooms: dict, treasure: str) -> str:
    (sx, sy), (tx, ty) = rooms[START]["pos"], rooms[treasure]["pos"]
    ns = "北" if ty > sy else "南" if ty < sy else ""
    ew = "東" if tx > sx else "西" if tx < sx else ""
    return f"宝は、{START}から見て{ns}{ew}のほうにある。"


def _norm(s: str) -> str:
    return re.sub(r"[\s\u3000「」『』・、。,.\-ー_]", "", unicodedata.normalize("NFKC", s or ""))


def check_text(state: dict, text: str, allow_dirs: bool) -> str | None:
    """ヒント・手がかりの検査。だめなら理由を返す（決定的な文字列チェック）。"""
    if state.get("treasure") and _norm(state["treasure"]) in _norm(text):
        return "宝の部屋の名前が入っている"
    if not allow_dirs and any(w in text for w in _DIR_WORDS):
        return "まだ方角（北・南・東・西）は言えない"
    return None


def check_hide(state: dict, room: str, clue: str) -> str | None:
    """隠す場所と手がかりの検査。だめなら理由を返す。"""
    if not (clue or "").strip():
        return "手がかりが空"
    if room not in state["rooms"]:
        return "その部屋は地図にない"
    if room == state["start"]:
        return f"{state['start']}には隠せない"
    if room not in bfs(state["rooms"], state["start"]):
        return "その部屋には道が繋がっていない"
    if _norm(room) in _norm(clue):
        return "手がかりに宝の部屋の名前が入っている"
    return None


# ── 状態（1ゲーム1ファイル） ───────────────────────────────────

def load() -> dict | None:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def save(state: dict) -> None:
    GAME_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def _say(state: dict, text: str) -> None:
    plaza.post(plaza.ENGINE["id"], plaza.ENGINE["name"], text, kind="game", game=state["id"])


def _name(rid: str) -> str:
    return fm.find_resident(rid)["name"]


def _place(state: dict, room: str, clue: str) -> None:
    """宝を置いて遊びを始める。小物（宝とは別の、拾えるだけの物）も1部屋に置く。"""
    spots = [n for n in state["rooms"] if n not in (room, state["start"])] or \
            [n for n in state["rooms"] if n != room]
    state.update(item=random.choice(ITEM_WORDS), item_room=random.choice(sorted(spots)), item_taken=False)
    state.update(treasure=room, clue=clue.strip()[:HINT_MAX], phase="play", turn="explorer",
                 pos=state["start"], visited=[state["start"]], moves=0, since_progress=0, noticed="", examined=[],
                 best_dist=bfs(state["rooms"], state["start"])[room])


def new_game(guide_key: str, explorer_key: str, n_rooms: int = 7, seed: int | None = None,
             hider: bool = False, round_no: int = 1) -> dict:
    """新しい遊び。hider=False なら最初の宝はエンジンが隠す。True なら案内役が隠す番から始まる。"""
    g, e = game_member(guide_key), game_member(explorer_key)
    if not g or not e or g["id"] == e["id"]:
        raise ValueError("案内役と探索者は、宝探しの参加者（GAME_MEMBERS）から別々の2人を選んでください")
    rng = random.Random(seed)
    rooms = make_map(rng, n_rooms)
    state = {"id": "t-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + f"-r{round_no}", "round": round_no,
             "guide": g["id"], "explorer": e["id"], "rooms": rooms, "start": START,
             "treasure": None, "clue": "", "phase": "hide", "turn": "hide", "hide_tries": 0,
             "pos": START, "visited": [START], "moves": 0, "best_dist": 0, "since_progress": 0,
             "started_at": datetime.datetime.now().isoformat(timespec="seconds")}
    if hider:
        _say(state, f"新しい宝探し。{g['name']}が宝を隠しているところ。探すのは{e['name']}。部屋は{len(rooms)}つ。")
    else:
        dist = bfs(rooms, START)
        far = [r for r, d in dist.items() if d >= 2] or [max(dist, key=dist.get)]
        room = rng.choice(sorted(far))
        _place(state, room, _default_clue(rooms, room))
        _say(state, f"宝探しが始まった。案内役は{g['name']}、探すのは{e['name']}。部屋は{len(rooms)}つ。"
                    f"{e['name']}は{START}にいる。")
    save(state)
    return state


# ── 見え方（ここで情報を分ける） ─────────────────────────────────

def explorer_view(state: dict) -> str:
    """探索者に見せてよいもの：今いる部屋・出口の方角・自分が通った部屋。"""
    here = state["pos"]
    exits = "・".join(d for d in DIRS if d in state["rooms"][here]["exits"])
    looked = "もう調べた" if here in state.get("examined", []) else "まだ調べていない"
    out = (f"いまいる部屋: {here}（{looked}）\n出口: {exits}\n"
           f"これまでに通った部屋: {'、'.join(state['visited'])}")
    if state.get("item_taken"):
        out += f"\n持ち物: {state['item']}（拾った小物。宝ではない）"
    elif state.get("noticed"):        # 自分で調べて知ったことは、次の番でも覚えている
        out += f"\nあなたが調べて分かったこと: {state['noticed']}に{state['item']}が落ちている（宝ではない。その部屋で「取る」と拾える）"
    return out


def strong_hint(state: dict) -> bool:
    return state["since_progress"] >= STALL_N


def guide_view(state: dict) -> str:
    """案内役だけに見せるもの：地図ぜんぶと宝の部屋。広場にもログにも書かないこと。"""
    rooms = state["rooms"]
    lines = [f"- {name}: " + "、".join(f"{d}→{rooms[name]['exits'][d]}" for d in DIRS if d in rooms[name]["exits"])
             for name in rooms]
    dist = bfs(rooms, state["treasure"])
    out = ("地図:\n" + "\n".join(lines) +
           f"\n宝のある部屋: {state['treasure']}"
           f"\n小物（宝ではない。拾えるだけ）: {state['item']}が{state['item_room']}にある\n探索者がいまいる部屋: {state['pos']}（宝まであと{dist[state['pos']]}歩）")
    if strong_hint(state):
        here = state["pos"]
        nxt = [d for d, r in rooms[here]["exits"].items() if dist[r] < dist[here]]
        out += "\n宝に近づく出口: " + ("・".join(nxt) if nxt else
                                  "（なし。探索者はもう宝の部屋にいる。「いまいる部屋を調べて」と伝えてよい）")
    return out


def _log_text(state: dict) -> str:
    rows = plaza.game_log(state["id"])
    return "\n".join(f"- {p['name']}: {p['text']}" for p in rows) or "（まだ何もない）"


# ── 探索者の番 ─────────────────────────────────────────────

_EXPLORER = """あなたは村に暮らす{name}です。広場で、{guide}と宝探しをして遊んでいます。
あなたは探す役です。どこかの部屋に宝が隠してあります。{guide}は場所を知っていて、ヒントをくれます。
採点はありません。迷ってかまいません。自分で考えて決めてください。

## ここまでのやり取り
{log}

## いまのあなた
{view}

## いま選べる手（この中から1つだけ）
{options}

答え方（この見出しのまま）:
手: （上の中から1つ）
ひとこと: （探す役のあなたから{guide}に言いたいこと。なければ なし）
"""


def _options(state: dict) -> str:
    here = state["rooms"][state["pos"]]
    lines = [f"- {d} … {d}の出口から、となりの部屋へ進む" for d in DIRS if d in here["exits"]]
    if state["pos"] not in state.get("examined", []):      # もう調べて何もなかった部屋では、調べる手を出さない
        lines.append("- 調べる … いまいる部屋を調べる（宝が隠してあれば、これで見つかる）")
    lines += ["- 取る … いまいる部屋に落ちている小物を拾う（宝探しには関係しない）",
              "- 手がかり … 宝を隠した人の書き置きを読む"]
    return "\n".join(lines)


def parse_move(text: str) -> str | None:
    """「手:」の行から手を1つ読む（見出しを付けずに答えたときは最初の行）。行の中でいちばん先に出た手を採る。"""
    f = plaza.field(text, ("手", "ひとこと"))
    body = f["手"] if "手" in f else next((l for l in plaza.strip_think(text).splitlines() if l.strip()), "")
    body = body.split("\n")[0]
    found = sorted((body.index(a), a) for a in ACTIONS if a in body)
    return found[0][1] if found else None


def apply_move(state: dict, move: str | None) -> tuple[str, bool]:
    """1手を状態に反映する。返すのは（広場に書く結果の文, 宝を取ったか）。判定はここだけ。"""
    who, here, rooms = _name(state["explorer"]), state["pos"], state["rooms"]
    found = False
    if move in DIRS:
        nxt = rooms[here]["exits"].get(move)
        if nxt:
            state["pos"] = nxt
            if nxt not in state["visited"]:
                state["visited"].append(nxt)
            exits = "・".join(d for d in DIRS if d in rooms[nxt]["exits"])
            text = f"{who}は{move}へ進んで、{nxt}に着いた。出口は {exits}。"
        else:
            text = f"{who}は{move}へ行こうとしたが、{here}の{move}は壁だった。"
    elif move == "調べる":
        if here not in state["examined"]:
            state["examined"].append(here)
        if here == state["treasure"]:               # 勝利条件：宝の部屋で「調べる」（試作どおり）
            found = True
            text = f"{who}は{here}を調べて、宝を見つけた！（{state['moves'] + 1}手め）"
        elif here == state.get("item_room") and not state.get("item_taken"):
            state["noticed"] = here
            text = f"{who}は{here}を調べた。宝はなかったが、{state['item']}が落ちている。"
        else:
            text = f"{who}は{here}を調べた。ここには何もなさそうだ。"
    elif move == "取る":                            # 小物を拾うだけ。宝とは別で、進行には関係しない
        if here == state.get("item_room") and not state.get("item_taken"):
            state["item_taken"] = True
            text = f"{who}は{here}で{state['item']}を拾った。（宝ではないけれど、いいものだ）"
        else:
            text = f"{who}は{here}で何か取ろうとしたが、取るものがなかった。"
    elif move == "手がかり":
        text = f"{who}は書き置きを読んだ。「{state['clue']}」"
    else:
        text = f"{who}は{here}で立ち止まって考えている。"
    state["moves"] += 1
    d = bfs(rooms, state["treasure"])[state["pos"]]
    if d < state["best_dist"]:
        state["best_dist"], state["since_progress"] = d, 0
    else:
        state["since_progress"] += 1
    return text, found


def _explorer_turn(state: dict, r: dict, ask) -> dict:
    reply = ask(r, _EXPLORER.format(name=r["name"], guide=_name(state["guide"]),
                                    log=_log_text(state), view=explorer_view(state), options=_options(state)))
    move = parse_move(reply)
    say = plaza.field(reply, ("手", "ひとこと")).get("ひとこと", "")
    text, found = apply_move(state, move)
    _say(state, text)
    if say and not plaza.is_none(say):
        plaza.post(r["id"], r["name"], say[:HINT_MAX], kind="game", game=state["id"])
    res = {"did": "move", "move": move or "読めず", "found": found}
    if found:
        _finish(state)
    else:
        state["turn"] = "guide"
        save(state)
    return res


def _finish(state: dict) -> None:
    """宝が見つかった。記録を残し、役を入れ替えて、見つけた子が次の宝を隠す番にする。"""
    GAME_DIR.mkdir(parents=True, exist_ok=True)
    with open(HISTORY_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": state["id"], "round": state["round"], "guide": state["guide"],
                            "explorer": state["explorer"], "moves": state["moves"], "rooms": len(state["rooms"]),
                            "started_at": state["started_at"],
                            "found_at": datetime.datetime.now().isoformat(timespec="seconds")},
                           ensure_ascii=False) + "\n")
    _say(state, f"（記録）{_name(state['guide'])}と{_name(state['explorer'])}のペアで、{state['moves']}手で宝が見つかった。")
    new_game(state["explorer"], state["guide"], n_rooms=len(state["rooms"]), hider=True,
             round_no=state["round"] + 1)


# ── 案内役の番 ─────────────────────────────────────────────

_GUIDE = """あなたは村に暮らす{name}です。広場で、{explorer}と宝探しをして遊んでいます。
あなたは案内役です。地図と宝の場所が見えています。{explorer}には見えていません。
{explorer}が自分で迷って決めるのが、この遊びの楽しみです。答えの道順は教えず、ヒントを1つだけ渡してください。
採点はありません。

## あなただけに見えているもの（{explorer}には見せない）
{view}

## ここまでのやり取り（{explorer}にも見えている）
{log}

## ヒントの決まり
- 宝のある部屋の名前は書けません。言い換えやたとえで伝えてください。
{level}

答え方（この見出しのまま）:
ヒント: （{explorer}に渡す一言）
"""
_LEVEL_FAR = "- いまは遠いヒントの段階です。方角（北・南・東・西）は書けません。雰囲気や、近づいているかどうかで伝えてください。"
_LEVEL_STRONG = "- {explorer}はしばらく宝に近づけていません。強いヒントを出してかまいません。方角を言ってもよいです。もう宝の部屋にいるなら「いまいる部屋だ」と言ってもよいです。"
_RETRY = "\n（さっきのヒントは渡せませんでした。理由: {why}。別の言い方でもう一度。）\n"


def _guide_turn(state: dict, r: dict, ask) -> dict:
    strong = strong_hint(state)
    ex = _name(state["explorer"])
    prompt = _GUIDE.format(name=r["name"], explorer=ex, view=guide_view(state), log=_log_text(state),
                           level=(_LEVEL_STRONG if strong else _LEVEL_FAR).format(explorer=ex))
    res = {"did": "hint", "strong": strong, "rejected": 0, "posted": False}
    for _ in range(2):
        hint = plaza.field(ask(r, prompt), ("ヒント",)).get("ヒント", "").split("\n")[0][:HINT_MAX]
        if not hint or plaza.is_none(hint):
            break                                   # 黙っているのも自由
        why = check_text(state, hint, allow_dirs=strong)
        if not why:
            plaza.post(r["id"], r["name"], hint, kind="hint", game=state["id"])
            res["posted"] = True
            break
        res["rejected"] += 1
        prompt += _RETRY.format(why=why)
    if not res["posted"]:
        _say(state, f"{r['name']}は、今回はヒントを置かなかった。")
    if state["since_progress"] >= PUSH_N:
        # 長く進まないとき、進行役が一言足す。どの部屋にいても同じ文で、位置・方角・部屋名・近道は一切入れない
        # （「調べる」「取る」という手があることの思い出しだけ）。
        _say(state, PUSH_TEXT.format(explorer=ex))
        res["pushed"] = True
    state["turn"] = "explorer"
    save(state)
    return res


# ── 隠す番 ───────────────────────────────────────────────

_HIDE = """あなたは村に暮らす{name}です。広場の宝探しで、こんどはあなたが宝を隠す番です。探すのは{explorer}です。
採点はありません。

## 新しい地図（あなたにだけ見えている）
{map}

## 決めること
- 宝を隠す部屋を、地図の中から1つ（{start}以外）。
- {explorer}が読む書き置き（手がかり）を一言。空にはできません。隠した部屋の名前は書けません。
{retry}
答え方（この見出しのまま）:
部屋: （地図にある部屋の名前を1つ）
手がかり: （{explorer}への一言）
"""


def _hide_turn(state: dict, r: dict, ask) -> dict:
    rooms = state["rooms"]
    lines = "\n".join(f"- {n}: " + "、".join(f"{d}→{rooms[n]['exits'][d]}" for d in DIRS if d in rooms[n]["exits"])
                      for n in rooms)
    last = state.get("hide_why", "")
    f = plaza.field(ask(r, _HIDE.format(name=r["name"], explorer=_name(state["explorer"]), map=lines,
                                        start=state["start"],
                                        retry=f"（前回は決まりませんでした。理由: {last}）\n" if last else "")),
                    ("部屋", "手がかり"))
    room_text = f.get("部屋", "").split("\n")[0]
    room = next((n for n in rooms if n in room_text), room_text.strip())
    clue = f.get("手がかり", "").split("\n")[0]
    clue = "" if plaza.is_none(clue) else clue
    why = check_hide(state, room, clue)
    res = {"did": "hide", "ok": why is None, "by_engine": False}
    if why:
        state["hide_tries"] += 1
        state["hide_why"] = why
        if state["hide_tries"] < HIDE_TRIES:
            save(state)
            return res
        dist = bfs(rooms, state["start"])           # 何度やっても決まらないので、エンジンが代わりに隠す
        room = random.choice(sorted(n for n, d in dist.items() if d >= 2) or [max(dist, key=dist.get)])
        clue = _default_clue(rooms, room)
        res["by_engine"] = True
    _place(state, room, clue)
    state.pop("hide_why", None)
    _say(state, f"{r['name']}が宝を隠した。{_name(state['explorer'])}は{state['start']}にいる。探してみよう。")
    save(state)
    return res


# ── 手番ポインタ ───────────────────────────────────────────

def whose_turn(state: dict) -> str:
    """いま番が来ている住人の役割キー。"""
    return state["explorer"] if state["turn"] == "explorer" else state["guide"]


def take_turn(resident_key: str, ask=fm._ask) -> dict:
    """その住人の番なら1手すすめる。番でなければ何もしない。何が起きても落ちない。
    戻り値には地図・宝の位置・文章の中身を入れない。"""
    res = {"ok": True, "resident": resident_key, "did": "", "skipped": ""}
    try:
        r = fm.find_resident(resident_key)
        state = load()
        if not r:
            res["skipped"] = "名簿にいない"
        elif not state:
            res["skipped"] = "遊びが始まっていない"
        elif whose_turn(state) != r["id"]:
            res["resident"] = r["name"]
            res["skipped"] = "いまはこの住人の番ではない"
        else:
            res["resident"] = r["name"]
            turn = {"explorer": _explorer_turn, "guide": _guide_turn, "hide": _hide_turn}[state["turn"]]
            res.update(turn(state, r, ask))
    except Exception as e:
        res["ok"] = False
        res["skipped"] = f"失敗: {type(e).__name__}: {str(e)[:120]}"
    return res


def log_turn(res: dict) -> None:
    extra = {k: v for k, v in res.items() if k not in ("ok", "resident", "did", "skipped")}
    _log(f"{res['resident']}: {res['did'] or '何もしない'} {extra if extra else ''}"
         + (f" / {res['skipped']}" if res["skipped"] else ""))


def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(argv) >= 4 and argv[1] == "new":
        n = int(argv[4]) if len(argv) >= 5 else 7
        seed = int(argv[5]) if len(argv) >= 6 else None
        s = new_game(argv[2], argv[3], n_rooms=n, seed=seed)
        _log(f"開始 {s['id']}: 案内役={_name(s['guide'])} 探索者={_name(s['explorer'])} 部屋{len(s['rooms'])}")
        return 0
    if len(argv) >= 3 and argv[1] == "turn":
        log_turn(take_turn(argv[2]))
        return 0
    if len(argv) >= 2 and argv[1] == "status":
        s = load()
        if not s:
            _log("遊びは始まっていない")
        else:
            _log(f"{s['id']} 第{s['round']}回: 案内役={_name(s['guide'])} 探索者={_name(s['explorer'])} "
                 f"部屋{len(s['rooms'])} / 段階={s['phase']} / いまの番={_name(whose_turn(s))}（{s['turn']}）/ "
                 f"{s['moves']}手 / 強いヒント={'解禁' if s['phase'] == 'play' and strong_hint(s) else 'まだ'}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
