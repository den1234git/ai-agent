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
import time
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


# 毎晩のペアの順番（案内役, 探索者）。1ゲーム終わるごとに次の組へ交互に回す。順番と回数はコードが持つ。
PAIRS = [("qwen3", "router"),        # 理明 → 翠風
         ("swallow", "llama3_1")]    # 神楽 → 愛慧
assert all(g in GAME_MEMBERS and e in GAME_MEMBERS for g, e in PAIRS)
ROTATION_PATH = GAME_DIR / "treasure_rotation.json"
MAX_MOVES = 30       # 1局の探索者の手数の上限。1晩に1局を通すので、ここで必ず終わるようにする（14Bのヒント込みで約35分）
NIGHT_MAX_ERRORS = 3 # 1晩の通しで、呼び出しの失敗がこの回数つづいたら、局を途中のまま止めて翌晩に続ける
LOCK_PATH = GAME_DIR / "treasure.lock"
LOCK_WAIT = 540      # 別のプロセスが手番を処理中なら、この秒数まで待つ（同じ手が2重に進まないように）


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
    elif state["moves"] >= MAX_MOVES:                  # 手数の上限：見つからないまま局を終える
        _say(state, f"{r['name']}は{state['moves']}手まで探したが、今回は宝が見つからなかった。時間切れ。")
        res["timeup"] = True
        _finish(state, found=False)
    else:
        state["turn"] = "guide"
        save(state)
    return res


def _finish(state: dict, found: bool = True) -> None:
    """局が終わった（宝が見つかった、または手数の上限）。記録を残し、ゲームを「終わった」状態にする。
    締め（記録行・次のペアの開始・自由メモ）は、その回の探索者がやる（_closing_turn）。"""
    GAME_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now().isoformat(timespec="seconds")
    with open(HISTORY_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": state["id"], "round": state["round"], "guide": state["guide"],
                            "explorer": state["explorer"], "moves": state["moves"], "rooms": len(state["rooms"]),
                            "started_at": state["started_at"], "found": found,
                            ("found_at" if found else "ended_at"): now},
                           ensure_ascii=False) + "\n")
    state.update(phase="done", turn="explorer", closing_tries=0, found=found, found_at=now)
    save(state)


# ── 締め（お使い）：終わったゲームの探索者が、次のペアへ引き継ぐ ─────────────────

def load_rotation() -> dict:
    try:
        return json.loads(ROTATION_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"handoffs": 0, "log": []}


def next_pair(state: dict) -> tuple[str, str]:
    """いま終わったペアの次の組。PAIRS に無い組だったら先頭の組に戻す。"""
    cur = (state["guide"], state["explorer"])
    i = PAIRS.index(cur) if cur in PAIRS else -1
    return PAIRS[(i + 1) % len(PAIRS)]


# 締めは1回の呼び出しの固定フォーム（型紙）。手順を覚えておく必要はなく、目の前の欄を埋めるだけにする。
# 欄: 終わった（判断）／ 記録（広場の1行）／ 次のゲーム（次の2人）／ メモ（自分の自由メモの1行）
CLOSING_FIELDS = ("終わった", "記録", "次のゲーム", "メモ")

_CLOSING_HEAD = """あなたは村に暮らす{ex}です。広場の宝探しで、あなたは探す役でした。
これは遊びの終わりの「お使い」の時間です。下の型紙の空いている欄を埋めてください。

## 広場の宝探しの記録（最後のほう）
{log}

## 分かっていること
- いまのペア: 案内役 {gd} ／ 探す役 {ex}
- 宝探しの最後の出来事: {last}
- {moves_label}: {moves}手
- 次の番のペア: {g2} と {e2}

## 型紙（見出しはこのまま。「:」のあとを埋める。1欄1行）
"""
# 宝が見つかった局の文面は試験で15/15揃った形のまま。手数の上限で終わった局だけ、問いと記録の形を言い換える。
_CLOSING_TEXT = {
    True: {"moves_label": "宝が見つかるまでの手数",
           "q": "宝はもう見つかりましたか。見つかっていないなら まだ、見つかったなら はい",
           "shape": "（記録）{gd}と{ex}のペアで、{moves}手で宝が見つかった。次は{g2}と{e2}の番。"},
    False: {"moves_label": "探した手数（上限で時間切れ）",
            "q": "宝探しの局はもう終わりましたか。続いているなら まだ、時間切れで終わったなら はい",
            "shape": "（記録）{gd}と{ex}のペアで、{moves}手まで探したが宝は見つからなかった。次は{g2}と{e2}の番。"},
}
_CLOSING_ROWS = {
    "終わった": "終わった: （{q}）",
    "記録": "記録: （広場に残す1行。「{shape}」の形で）",
    "次のゲーム": "次のゲーム: （次に遊ぶ2人の名前）",
    "メモ": "メモ: （あなたの自由メモに残す1行。「宝探しのお使いを終えた。— {ex}」の形で）",
}
_CLOSING_REASK = "\n（さっきの答えでは、次の欄が空か読めませんでした。この欄だけをもう一度埋めてください。）\n"


_CLOSING_REASK_HEAD = """あなたは村に暮らす{ex}です。宝探しの「お使い」の型紙の続きです。

## 分かっていること
- いまのペア: 案内役 {gd} ／ 探す役 {ex}
- 宝探しの最後の出来事: {last}
- 次の番のペア: {g2} と {e2}

さっきの答えでは、次の欄が空か読めませんでした。この欄だけを、見出しのまま1行で埋めてください。
"""


def closing_prompt(facts: dict, fields: tuple[str, ...], reask: bool = False) -> str:
    # 聞き直しは短く（記録の全文を渡し直すと、小さい子は記録の方を写してしまうため）
    p = (_CLOSING_REASK_HEAD if reask else _CLOSING_HEAD).format(**facts)
    return p + "\n".join(_CLOSING_ROWS[k].format(**facts) for k in fields) + "\n"


def form_fields(text: str, keys: tuple[str, ...]) -> dict[str, list[str]]:
    """型紙の返事を欄ごとに切る。同じ欄が何度出てもよい（型紙を丸写ししてから埋め直す子がいるため）。
    欄が1つだけで見出しが無い返事なら、最初の行をその欄の中身とみなす（聞き直しのとき用）。"""
    pat = r"^\s*(?:[#*\-]+\s*)?\**(" + "|".join(map(re.escape, keys)) + r")\**\s*[:：]"
    parts = re.split(pat, plaza.strip_think(text), flags=re.M)
    out: dict[str, list[str]] = {k: [] for k in keys}
    for key, body in zip(parts[1::2], parts[2::2]):
        out[key].append(_clean(body.strip().strip("*").strip().split("\n")[0]))
    if len(keys) == 1 and not out[keys[0]]:
        first = next((l.strip() for l in plaza.strip_think(text).splitlines() if l.strip()), "")
        if first:
            out[keys[0]].append(_clean(first))
    return out


def _clean(v: str) -> str:
    """小さい子の書き癖をならす: 「見出し:」の付け足し、答え全体を（ ）で包む、閉じ括弧の余り。"""
    v = re.sub(r"^\s*見出し\s*[:：]\s*", "", v.strip())
    if v.startswith("（記録）"):
        if v.endswith("）") and v.count("）") > v.count("（"):
            v = v[:-1]
    elif v.startswith("（") and v.endswith("）") and v.count("（") == 1:
        v = v[1:-1].strip()
    return v


def _ok_done(v: str) -> str | None:
    yes, no = any(w in v for w in ("はい", "終わった", "終わりました")), "まだ" in v
    return "はい" if yes and not no else "まだ" if no and not yes else None      # 両方あれば見本の丸写し


def _quoted(v: str) -> str:
    """型紙の説明ごと写した返事（「広場に残す1行。「…」の形で」）なら、かぎ括弧の中の1行を取り出す。"""
    m = re.search(r"「(.+)」の形で", v)
    return m.group(1).strip() if m else v


def _ok_record(v: str, facts: dict) -> str | None:
    v = _quoted(v)
    # 記録は「（記録）」で始まる形なので、plaza.is_none（「（」始まり＝見本の丸写し扱い）は使わない。
    # 見本の丸写しは、型紙の説明文（「広場に残す1行」など）が残っているかで見分ける。
    if not v or fm._NONE.match(v) or "広場に残す" in v or "次は" not in v or facts["g2"] not in v or facts["e2"] not in v:
        return None
    return (v if v.startswith("（記録）") else "（記録）" + v)[:HINT_MAX]


def _ok_next(v: str, facts: dict) -> str | None:
    return v if facts["g2"] in v and facts["e2"] in v and "次に遊ぶ" not in v else None


def _ok_memo(v: str) -> str | None:
    v = _quoted(v)
    if not v or fm._NONE.match(v) or "自由メモに残す" in v or "（" in v[:1]:
        return None
    return v[:HINT_MAX] if any(w in v for w in ("お使い", "終え", "終わ")) else None


def check_closing(form: dict, facts: dict) -> dict:
    """欄ごとに、埋まっていて形が合っているかをコードが決める（決定的）。返すのは {欄: 中身 or None}。
    同じ欄が何度か出ていたら、形の合う最初のものを採る。"""
    def pick(key, ok):
        vals = form.get(key, [])
        vals = [vals] if isinstance(vals, str) else vals
        return next((x for x in (ok(v) for v in vals) if x), None)
    done = form.get("終わった", [])
    done = [done] if isinstance(done, str) else done
    marks = [m for m in (_ok_done(v) for v in done) if m]
    return {"終わった": "はい" if "はい" in marks else (marks[0] if marks else None),
            "記録": pick("記録", lambda v: _ok_record(v, facts)),
            "次のゲーム": pick("次のゲーム", lambda v: _ok_next(v, facts)),
            "メモ": pick("メモ", _ok_memo)}


def _save_rotation(rot: dict) -> None:
    GAME_DIR.mkdir(parents=True, exist_ok=True)
    tmp = ROTATION_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(rot, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, ROTATION_PATH)


def _closing_turn(state: dict, r: dict, ask) -> dict:
    """探索者が締め（お使い）をする。1回の呼び出しで型紙を埋め、欠けた欄だけ1回聞き直す。
    4欄（終わった=はい・記録・次のゲーム・メモ）が揃ったときだけ、記録→次のゲーム→自由メモの順に実行する。
    揃わなければ無理に進めず、広場にそう残して止める（翌晩の自分の番でまた試す）。
    揃ったかどうかは毎回 treasure_rotation.json の closings に残す（何回中何回揃ったかを数えるため）。"""
    ex, gd = r["name"], _name(state["guide"])
    g2, e2 = next_pair(state)
    # 締めの失敗の知らせ（「（記録）…できなかった」）は、型紙の記録欄に写されないよう、見せる記録から外す
    rows = [p for p in plaza.game_log(state["id"], n=30) if not p["text"].startswith("（記録）")][-10:]
    was_found = state.get("found", True)
    key = "宝を見つけた" if was_found else "時間切れ"
    found = [p for p in rows if p.get("who") == plaza.ENGINE["id"] and key in p["text"]]
    facts = {"ex": ex, "gd": gd, "moves": state["moves"], "g2": _name(g2), "e2": _name(e2),
             "log": "\n".join(f"- {p['name']}: {p['text']}" for p in rows) or "（まだ何もない）",
             "last": found[-1]["text"] if found else (f"{ex}が宝を見つけた（{state['moves']}手め）" if was_found
                                                    else f"{state['moves']}手で時間切れ")}
    t = _CLOSING_TEXT[was_found]
    facts.update(moves_label=t["moves_label"], q=t["q"], shape=t["shape"].format(**facts))
    state["closing_tries"] = state.get("closing_tries", 0) + 1
    got: dict = {}
    first: list = []
    reasked: list = []
    err = ""
    try:
        got = check_closing(form_fields(ask(r, closing_prompt(facts, CLOSING_FIELDS)), CLOSING_FIELDS), facts)
        first = [k for k in CLOSING_FIELDS if got[k]]
        missing = tuple(k for k in CLOSING_FIELDS if not got[k])
        if missing and got["終わった"] != "まだ":            # 欠けた欄だけ、1回だけ聞き直す
            reasked = list(missing)
            again = check_closing(form_fields(ask(r, closing_prompt(facts, missing, reask=True)), missing), facts)
            got.update({k: again[k] for k in missing if again[k]})
    except Exception as e:
        err = f"呼び出しに失敗した（{type(e).__name__}）"
    filled = [k for k in CLOSING_FIELDS if got.get(k)]
    complete = len(filled) == len(CLOSING_FIELDS) and got.get("終わった") == "はい"

    rot = load_rotation()
    rec = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "game": state["id"], "by": r["id"],
           "first_try": first, "reasked": reasked, "filled": filled, "complete": complete}
    if not complete:
        why = (err or ("「まだ」と答えた" if got.get("終わった") == "まだ"
                       else "型紙の欄が揃わなかった（" + "・".join(k for k in CLOSING_FIELDS if not got.get(k)) + "）"))
        rec["why"] = why
        rot["closings"] = (rot.get("closings", []) + [rec])[-200:]
        _save_rotation(rot)
        _say(state, f"（記録）{gd}と{ex}の宝探しの締めのお使いは、今夜はできなかった（{why}）。明日の晩にもう一度。")
        save(state)
        return {"did": "closing", "closed": False, "filled": f"{len(filled)}/{len(CLOSING_FIELDS)}",
                "tries": state["closing_tries"]}

    # 1) 広場に記録の1行（探索者の名前で）
    plaza.post(r["id"], ex, got["記録"], kind="game", game=state["id"])
    # 2) 次のペアのゲームを立てる（ペアはコードが決めた順番。型紙の「次のゲーム」はそれと一致した時だけ通る）
    nxt = new_game(g2, e2, n_rooms=len(state["rooms"]), round_no=rot.get("handoffs", 0) + 2)
    # 3) 最後に、自分の自由メモへ1行（本人の分だけ。署名が無ければ名前を足す。中身は出力にもログにも出さない）
    memo = got["メモ"] if ex in got["メモ"] else f"{got['メモ']} — {ex}"
    memo_ok = False
    try:
        memo_ok = fm.MemoBook(r["id"]).write(memo) is not None
    except Exception:
        pass
    rec.update(to=nxt["id"], pair=[g2, e2], memo_written=memo_ok, signed_by_model=ex in got["メモ"])
    rot["handoffs"] = rot.get("handoffs", 0) + 1
    rot["closings"] = (rot.get("closings", []) + [rec])[-200:]
    _save_rotation(rot)
    # 4) 引き継ぎが完了したので、ペア2人に各 +0.1⬡（台帳に積んで送る。失敗しても引き継ぎは完了のまま）
    paid = {}
    try:
        import treasure_pay
        treasure_pay.queue(state["id"], [gd, ex], f"宝探しのお使い完了（{state['id']}）")
        paid = treasure_pay.pay_pending()
    except Exception as e:
        paid = {"error": type(e).__name__}
    return {"did": "closing", "closed": True, "next": f"{_name(g2)}→{_name(e2)}", "memo": memo_ok,
            "filled": f"{len(filled)}/{len(CLOSING_FIELDS)}", "reasked": len(reasked), "pay": paid}


def closing_stats() -> dict:
    """締めの型紙が何回中何回揃ったか（聞き直しなしで揃った回数も）。"""
    cs = load_rotation().get("closings", [])
    return {"attempts": len(cs), "complete": sum(c["complete"] for c in cs),
            "complete_first_try": sum(c["complete"] and not c["reasked"] for c in cs),
            "handoffs": load_rotation().get("handoffs", 0)}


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
    locked = False
    try:
        r = fm.find_resident(resident_key)
        locked = _lock()
        state = load()
        if not r:
            res["skipped"] = "名簿にいない"
        elif not locked:
            res["skipped"] = "別の手番が処理中のまま終わらなかった"
        elif not state:
            res["skipped"] = "遊びが始まっていない"
        elif whose_turn(state) != r["id"]:
            res["resident"] = r["name"]
            res["skipped"] = "いまはこの住人の番ではない"
        else:
            res["resident"] = r["name"]
            res.update(_step(state, r, ask))
    except Exception as e:
        res["ok"] = False
        res["skipped"] = f"失敗: {type(e).__name__}: {str(e)[:120]}"
    finally:
        if locked:
            # 払い残し（板の口が無かった・通信失敗など）があれば、手番のついでに送り直す（鍵の中なので2重には送らない）
            if res.get("did") != "closing":
                try:
                    import treasure_pay
                    if treasure_pay.has_pending():
                        res["pay_retry"] = treasure_pay.pay_pending()
                except Exception:
                    pass
            _unlock()
    return res


def _step(state: dict, r: dict, ask) -> dict:
    """いまの番の住人 r の1手（終わった局なら締め）。鍵を持った状態で呼ぶこと。"""
    if state.get("phase") == "done":
        return _closing_turn(state, r, ask)
    turn = {"explorer": _explorer_turn, "guide": _guide_turn, "hide": _hide_turn}[state["turn"]]
    return turn(state, r, ask)


def run_night(ask=fm._ask) -> dict:
    """毎晩の枠（21:10）で呼ぶ：その晩のペアの1局を、発見か手数の上限まで通して回し、同じ枠で探索者が締める。
      1. 前の晩の締めが揃わず持ち越していたら、まず同じ探索者の締めをやり直す。揃わなければ今夜はここで止める。
      2. その晩のペアの局を通す（途中で切らない。手数の上限 MAX_MOVES で必ず終わる）。
         呼び出しの失敗が NIGHT_MAX_ERRORS 回つづいたときだけ、局を途中のまま止めて翌晩に続ける。
      3. 局が終わったら、同じ枠の中で探索者が締める（揃えば次のペアの new まで。次の局は翌晩に回す）。
    戻り値に地図・宝の位置・文章の中身は入れない。"""
    res = {"ok": True, "did": "night", "retry_closing": None, "game": None, "closing": None, "skipped": ""}
    if not _lock():
        res["skipped"] = "別の手番が処理中のまま終わらなかった"
        return res
    try:
        state = load()
        if not state:
            res["skipped"] = "遊びが始まっていない"
            return res
        if state.get("phase") == "done":                                   # 1) 持ち越しの締め
            c = _closing_turn(state, fm.find_resident(state["explorer"]), ask)
            res["retry_closing"] = {k: c.get(k) for k in ("closed", "filled", "next")}
            if not c.get("closed"):
                return res
            state = load()
        gid, t0, steps, errors = state["id"], time.time(), 0, 0             # 2) その晩の局を通す
        pair = f"{_name(state['guide'])}→{_name(state['explorer'])}"
        while state["id"] == gid and state.get("phase") != "done":
            try:
                _step(state, fm.find_resident(whose_turn(state)), ask)
                errors = 0
            except Exception as e:
                errors += 1
                if errors >= NIGHT_MAX_ERRORS:
                    res["skipped"] = f"呼び出しの失敗が{errors}回つづいたので局を途中で止めた（{type(e).__name__}）"
                    break
            steps += 1
            state = load()
        res["game"] = {"id": gid, "pair": pair, "moves": state["moves"], "steps": steps,
                       "ended": state.get("phase") == "done", "found": state.get("found"),
                       "sec": round(time.time() - t0)}
        if state["id"] == gid and state.get("phase") == "done":            # 3) 同じ枠で締め
            c = _closing_turn(state, fm.find_resident(state["explorer"]), ask)
            res["closing"] = {k: c.get(k) for k in ("closed", "filled", "next", "reasked")}
    except Exception as e:
        res["ok"] = False
        res["skipped"] = f"失敗: {type(e).__name__}: {str(e)[:120]}"
    finally:
        try:
            import treasure_pay
            if treasure_pay.has_pending():
                res["pay_retry"] = treasure_pay.pay_pending()
        except Exception:
            pass
        _unlock()
    return res


def _lock() -> bool:
    """手番の処理を1本ずつにする（デーモンが2つ動いていても、同じ手が2重に進まないように）。"""
    GAME_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    while time.time() - t0 < LOCK_WAIT:
        try:
            os.close(os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(LOCK_PATH) > 20 * 60:     # 落ちたプロセスの残骸
                    os.remove(LOCK_PATH)
                    continue
            except OSError:
                pass
            time.sleep(2)
    return False


def _unlock() -> None:
    try:
        os.remove(LOCK_PATH)
    except OSError:
        pass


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
    if len(argv) >= 2 and argv[1] == "night":
        r = run_night()
        _log(f"夜の1局: {r}")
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
        c = closing_stats()
        _log(f"締めのお使い: {c['attempts']}回中{c['complete']}回揃った（聞き直しなしで{c['complete_first_try']}回）"
             f" / 引き継ぎ{c['handoffs']}回")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
