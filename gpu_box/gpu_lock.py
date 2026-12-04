# -*- coding: utf-8 -*-
"""
gpu_lock.py — GPU の順番待ち（2026-11-30 下書き。まだどこにもつないでいない）

なぜ要るか:
  GPU は1枚（例: 12GB）。大きい頭が1つ乗ると、ほぼ埋まる。絵・3D・OCR のような重い道具は、
  頭をおろしてから動かないと、メモリが足りずに落ちる。逆に、重い道具が動いている間に
  頭が呼ばれて立ち上がると、また落ちる。そこで「GPU を使う前に順番を取る」決まりを1つ置く。

2種類の順番:
  shared(誰が)      … 頭を1回呼ぶとき（短い）。何人でも同時に入れる。
                       重い道具が順番を持っている間・待っている間は、空くまで待つ。
  exclusive(誰が, need_mib=…)
                    … 重い道具。1人だけ。入る前に、
                       1) 新しい shared を止め、動いている shared が終わるのを待つ
                       2) 空きメモリが need_mib に足りなければ、頭を順におろす（どの頭からかは設定）
                       3) それでも足りなければ、何もせずにエラー（GpuBusy）
                       出るときに、おろした頭を戻すことはしない（次に呼ばれたときに、それぞれが立てる）。

  - 待つ側が優先されるのは重い道具（exclusive が待ち始めたら、新しい shared は入れない）。
  - 処理が落ちても順番は残らない（OS のファイルロックなので、プロセスが消えれば外れる）。
  - 同じスレッドの中では入れ子にできる（exclusive の中から頭を呼んでも、自分を待たない）。
    同じ処理でも別のスレッドは、ふつうに待つ。

頭のおろし方（free_vram）:
  - Ollama の頭 … /api/ps で乗っている物を見て、keep_alive: 0 で1つずつおろす（大きい順）
  - llama-swap の頭 … /running で見て、POST /api/models/unload/<名前> で1つずつおろす
  - 順番は設定の unload_order（先に書いた名前からおろす）。書いていない物は Ollama → llama-swap の順。
  - 1つおろすごとに nvidia-smi で空きを測り、足りたらそこで止める（要らない頭まではおろさない）。

設定: 同じフォルダの gpu_box.json（無ければ既定値）。家ごとのパスや名前はここに書き、コードには書かない。

使い方（PowerShell、このフォルダで）:
  python gpu_lock.py status            今の順番の持ち主・待っている数・GPU の空き（読むだけ）
  python gpu_lock.py plan --need 8000  8000MiB 空けるなら、どの頭をおろすことになるか（読むだけ。おろさない）
  python gpu_lock.py selftest          順番の決まりだけを確かめる（一時フォルダを使う。GPU・頭には触らない）

プログラムから:
  import gpu_lock
  with gpu_lock.exclusive("draw_tool", need_mib=8000) as report:   # 重い道具
      ...
  with gpu_lock.shared("granite-code:8b"):                         # 頭を1回呼ぶ
      ...
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "gpu_box.json"

DEFAULTS = {
    "lock_dir": str(HERE / "gpu_lock_state"),   # 順番のファイルを置く場所
    "log_file": str(HERE / "gpu_lock.log"),
    "ollama_url": "http://127.0.0.1:11434",
    "llama_swap_url": "http://127.0.0.1:8090",
    "shared_wait_sec": 1800,      # 頭を呼ぶ側が、重い道具を待つ上限
    "exclusive_wait_sec": 600,    # 重い道具が、動いている頭の呼び出しを待つ上限
    "unload_settle_sec": 30,      # 1つおろしてから、メモリが空くのを待つ上限
    "unload_order": [],           # おろす順（名前）。例: ["qwen3:14b", "granite", "lfm_1b"]
    "never_unload": [],           # おろさない頭（例: 小さくて常駐させたい物）
}

_LOCK_OFFSET = 1 << 20            # 本文（持ち主の情報）を読めるように、ロックは離れた位置の1バイトにかける


class GpuBusy(RuntimeError):
    """待ちの上限を超えた、または頭をおろしてもメモリが足りない。"""


# ── 設定と記録 ─────────────────────────────────────────────

def settings() -> dict:
    s = dict(DEFAULTS)
    try:
        s.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except Exception as e:
        _log({"event": "config_error", "error": str(e)[:200]}, s)
    env_dir = os.environ.get("GPU_LOCK_DIR")      # selftest 用
    if env_dir:
        s["lock_dir"] = env_dir
        s["log_file"] = str(Path(env_dir) / "gpu_lock.log")
    return s


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log(entry: dict, s: dict | None = None) -> None:
    s = s or settings()
    try:
        entry = {"time": _now(), "pid": os.getpid(), **entry}
        with open(s["log_file"], "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ── ファイルロック（プロセスが消えれば外れる） ───────────────────

if sys.platform == "win32":
    import msvcrt

    def _try_lock(f) -> bool:
        try:
            f.seek(_LOCK_OFFSET)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(f) -> None:
        try:
            f.seek(_LOCK_OFFSET)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _try_lock(f) -> bool:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)   # 開いたファイルごとのロック（同じ処理の別スレッドも待つ）
            return True
        except OSError:
            return False

    def _unlock(f) -> None:
        try:
            fcntl.flock(f, fcntl.LOCK_UN)
        except OSError:
            pass


class _FileLock:
    def __init__(self, path: Path):
        self.path = path
        self.f = None

    def try_acquire(self, info: dict | None = None) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")
        if not _try_lock(f):
            f.close()
            return False
        self.f = f
        if info is not None:
            f.seek(0)
            f.truncate()
            f.write(json.dumps(info, ensure_ascii=False).encode("utf-8"))
            f.flush()
        return True

    def acquire(self, timeout: float, info: dict | None = None, poll: float = 0.2) -> float:
        t0 = time.time()
        while not self.try_acquire(info):
            if time.time() - t0 > timeout:
                raise GpuBusy(f"順番が {timeout:.0f}秒 空きませんでした（持ち主: {read_info(self.path)}）")
            time.sleep(poll)
        return time.time() - t0

    def release(self, delete: bool = False) -> None:
        if self.f is None:
            return
        _unlock(self.f)
        self.f.close()
        self.f = None
        if delete:
            with contextlib.suppress(OSError):
                self.path.unlink()


def read_info(path: Path):
    try:
        t = path.read_bytes()[:4000].decode("utf-8", "replace").strip()
        return json.loads(t) if t else None
    except Exception:
        return None


def _is_held(path: Path) -> bool:
    """他の誰かがロックしているか。持ち主がいない（落ちた）ファイルは消す。"""
    try:
        f = open(path, "a+b")
    except OSError:
        return True
    if _try_lock(f):
        _unlock(f)
        f.close()
        with contextlib.suppress(OSError):
            path.unlink()
        return False
    f.close()
    return True


# ── 同じ処理の中の入れ子 ─────────────────────────────────────

_tl = threading.local()           # このスレッドが exclusive を持っている深さ（スレッドごと）
_proc_mutex = threading.Lock()
_counter = [0]


def _depth() -> int:
    return getattr(_tl, "depth", 0)


def _paths(s: dict):
    d = Path(s["lock_dir"])
    return d / "gate.lck", d / "users"


@contextlib.contextmanager
def shared(holder: str, wait_sec: float | None = None):
    """頭を1回呼ぶ間の順番。重い道具が持っている・待っている間は、空くまで待つ。"""
    if _depth() > 0:              # このスレッドが重い道具の順番を持っている → 自分は待たない
        yield {"waited_sec": 0.0, "nested": True}
        return
    s = settings()
    gate_p, users_d = _paths(s)
    users_d.mkdir(parents=True, exist_ok=True)
    with _proc_mutex:
        _counter[0] += 1
        n = _counter[0]
    me = _FileLock(users_d / f"{os.getpid()}-{threading.get_ident()}-{n}.lck")
    gate = _FileLock(gate_p)
    waited = gate.acquire(wait_sec if wait_sec is not None else float(s["shared_wait_sec"]))
    try:
        if not me.try_acquire({"holder": holder, "pid": os.getpid(), "since": _now()}):
            raise GpuBusy("自分の順番ファイルをロックできませんでした")
    finally:
        gate.release()
    if waited > 1:
        _log({"event": "shared_waited", "holder": holder, "waited_sec": round(waited, 1)}, s)
    try:
        yield {"waited_sec": round(waited, 1), "nested": False}
    finally:
        me.release(delete=True)


def active_shared(s: dict | None = None) -> list:
    s = s or settings()
    _, users_d = _paths(s)
    out = []
    if users_d.exists():
        for p in sorted(users_d.glob("*.lck")):
            if _is_held(p):
                out.append(read_info(p) or {"file": p.name})
    return out


@contextlib.contextmanager
def exclusive(holder: str, need_mib: int = 0, wait_sec: float | None = None, free=None):
    """重い道具の順番。need_mib 空くまで頭をおろす。free は差し替え用（selftest など）。"""
    if _depth() > 0:
        _tl.depth += 1
        try:
            yield {"nested": True}
        finally:
            _tl.depth -= 1
        return
    s = settings()
    gate_p, _ = _paths(s)
    limit = wait_sec if wait_sec is not None else float(s["exclusive_wait_sec"])
    gate = _FileLock(gate_p)
    t0 = time.time()
    gate.acquire(limit, {"holder": holder, "pid": os.getpid(), "since": _now(),
                         "need_mib": need_mib, "state": "waiting_shared"})
    try:
        while active_shared(s):                    # 動いている頭の呼び出しが終わるのを待つ
            if time.time() - t0 > limit:
                raise GpuBusy(f"頭の呼び出しが {limit:.0f}秒 終わりませんでした: {active_shared(s)}")
            time.sleep(0.3)
        report = {"holder": holder, "waited_sec": round(time.time() - t0, 1), "need_mib": need_mib}
        if need_mib > 0:
            report.update((free or free_vram)(need_mib, s))
        _rewrite(gate, {"holder": holder, "pid": os.getpid(), "since": _now(),
                        "need_mib": need_mib, "state": "running"})
        _log({"event": "exclusive_start", **report}, s)
        _tl.depth = 1
        t_run = time.time()
        try:
            yield report
        finally:
            _tl.depth = 0
            _log({"event": "exclusive_end", "holder": holder, "seconds": round(time.time() - t_run, 1)}, s)
    finally:
        gate.release()


def _rewrite(lock: _FileLock, info: dict) -> None:
    with contextlib.suppress(Exception):
        lock.f.seek(0)
        lock.f.truncate()
        lock.f.write(json.dumps(info, ensure_ascii=False).encode("utf-8"))
        lock.f.flush()


# ── GPU の空きと、頭のおろし方 ──────────────────────────────────

def vram() -> dict:
    """nvidia-smi で 使用・全体・空き（MiB）。測れなければ空の dict。"""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             timeout=15).stdout.strip().splitlines()[0]
        used, total = (int(x.strip()) for x in out.split(","))
        return {"used_mib": used, "total_mib": total, "free_mib": total - used}
    except Exception:
        return {}


def loaded_heads(s: dict | None = None) -> list:
    """乗っている頭の一覧（読むだけ）。[{"name", "where": "ollama"|"llama_swap", "vram_mib"}]"""
    import requests
    s = s or settings()
    heads = []
    try:
        r = requests.get(s["ollama_url"].rstrip("/") + "/api/ps", timeout=5).json()
        for m in r.get("models") or []:
            heads.append({"name": m.get("name") or m.get("model"), "where": "ollama",
                          "vram_mib": int((m.get("size_vram") or 0) / 1048576)})
    except Exception:
        pass
    try:
        r = requests.get(s["llama_swap_url"].rstrip("/") + "/running", timeout=5).json()
        for m in r.get("running") or []:
            if m.get("state", "ready") in ("ready", "starting"):
                heads.append({"name": m.get("model"), "where": "llama_swap", "vram_mib": None})
    except Exception:
        pass
    return heads


def unload_plan(heads: list, s: dict) -> list:
    """おろす順に並べる。unload_order に書いた物が先、残りは Ollama（大きい順）→ llama-swap。"""
    keep = set(s.get("never_unload") or [])
    order = list(s.get("unload_order") or [])
    heads = [h for h in heads if h["name"] not in keep]

    def key(h):
        if h["name"] in order:
            return (0, order.index(h["name"]), 0)
        return (1, 0 if h["where"] == "ollama" else 1, -(h["vram_mib"] or 0))
    return sorted(heads, key=key)


def _unload_one(h: dict, s: dict) -> None:
    import requests
    if h["where"] == "ollama":
        requests.post(s["ollama_url"].rstrip("/") + "/api/generate",
                      json={"model": h["name"], "keep_alive": 0}, timeout=30)
    else:
        requests.post(s["llama_swap_url"].rstrip("/") + "/api/models/unload/" + h["name"], timeout=60)


def free_vram(need_mib: int, s: dict | None = None) -> dict:
    """空きが need_mib になるまで、計画の順に頭をおろす。足りなければ GpuBusy。"""
    s = s or settings()
    before = vram()
    if not before:
        raise GpuBusy("nvidia-smi で GPU の空きを測れませんでした")
    unloaded = []
    cur = before
    for h in unload_plan(loaded_heads(s), s):
        if cur["free_mib"] >= need_mib:
            break
        try:
            _unload_one(h, s)
        except Exception as e:
            _log({"event": "unload_failed", "head": h, "error": str(e)[:200]}, s)
            continue
        unloaded.append(h["name"])
        deadline = time.time() + float(s["unload_settle_sec"])
        prev = cur["used_mib"]
        while time.time() < deadline:            # メモリが実際に空くまで少し待つ
            time.sleep(1.0)
            cur = vram() or cur
            if cur["used_mib"] < prev - 200 or cur["free_mib"] >= need_mib:
                break
    rep = {"free_mib_before": before["free_mib"], "free_mib_after": cur["free_mib"], "unloaded": unloaded}
    if cur["free_mib"] < need_mib:
        _log({"event": "not_enough_vram", "need_mib": need_mib, **rep}, s)
        raise GpuBusy(f"頭をおろしても空きが {cur['free_mib']}MiB で、{need_mib}MiB に足りません"
                      f"（おろした頭: {unloaded or 'なし'}。他のアプリが使っている分かもしれません）")
    return rep


# ── 状態の表示 ────────────────────────────────────────────────

def status() -> dict:
    s = settings()
    gate_p, _ = _paths(s)
    gate_held = gate_p.exists() and _is_held(gate_p)
    return {"exclusive": read_info(gate_p) if gate_held else None,
            "shared_active": active_shared(s), "vram": vram(), "heads": loaded_heads(s)}


# ── 自己テスト（一時フォルダだけを使う。GPU・頭には触らない） ───────

_CHILD = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
import gpu_lock
mode, sec = sys.argv[2], float(sys.argv[3])
cm = gpu_lock.shared("child") if mode == "shared" else gpu_lock.exclusive("child", free=lambda n, s: {})
with cm:
    print("IN", flush=True)
    if sec < 0:
        os._exit(9)          # 順番を持ったまま落ちる
    time.sleep(sec)
print("OUT", flush=True)
"""


def _child(mode: str, sec: float, env: dict):
    p = subprocess.Popen([sys.executable, "-I", "-c", _CHILD, str(HERE), mode, str(sec)],
                         stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout.readline().strip() == "IN"
    return p


def selftest() -> int:
    tmp = tempfile.mkdtemp(prefix="gpu_lock_test_")
    os.environ["GPU_LOCK_DIR"] = tmp
    env = dict(os.environ)
    fake = lambda n, s: {"unloaded": ["(fake)"]}       # noqa: E731
    ok = 0
    tests = []

    def t(name, fn):
        try:
            fn()
            tests.append((name, True, ""))
        except Exception as e:
            tests.append((name, False, f"{type(e).__name__}: {e}"))

    def t1():   # shared 同士は同時に入れる
        p = _child("shared", 2, env)
        with shared("me", wait_sec=1) as r:
            assert r["waited_sec"] < 1
        p.wait()

    def t2():   # exclusive は、動いている shared が終わるまで待つ
        p = _child("shared", 2, env)
        t0 = time.time()
        with exclusive("me", wait_sec=10, free=fake):
            assert time.time() - t0 > 1.5, "shared を待たずに入った"
        p.wait()

    def t3():   # shared は、exclusive が持っている間は待つ／上限で GpuBusy
        p = _child("exclusive", 3, env)
        try:
            with shared("me", wait_sec=1):
                raise AssertionError("exclusive の最中に入れた")
        except GpuBusy:
            pass
        with shared("me", wait_sec=10) as r:
            assert r["waited_sec"] > 1
        p.wait()

    def t4():   # 持ったまま落ちても、順番は残らない
        p = _child("exclusive", -1, env)
        p.wait()
        with shared("me", wait_sec=3):
            pass
        p = _child("shared", -1, env)
        p.wait()
        with exclusive("me", wait_sec=3, free=fake):
            pass
        assert not active_shared(), "落ちた shared の札が残っている"

    def t5():   # 入れ子: exclusive の中から頭を呼んでも詰まらない
        with exclusive("me", wait_sec=3, free=fake):
            with shared("me-inner", wait_sec=1) as r:
                assert r["nested"]
            with exclusive("me-inner2", wait_sec=1, free=fake) as r2:
                assert r2["nested"]

    def t6():   # 待っている exclusive がいる間は、新しい shared は入れない（重い道具が優先）
        p = _child("shared", 3, env)
        res = {}

        def heavy():
            with exclusive("heavy", wait_sec=10, free=fake):
                res["t"] = time.time()
        th = threading.Thread(target=heavy)
        th.start()
        time.sleep(0.8)
        with shared("late", wait_sec=10):
            res["late"] = time.time()
        th.join()
        p.wait()
        assert res["t"] <= res["late"], "後から来た shared が重い道具を追い越した"

    def t8():   # 同じ処理でも、別スレッドの shared は exclusive を待つ
        res = {}

        def other():
            time.sleep(0.5)
            try:
                with shared("other-thread", wait_sec=1):
                    res["in"] = True
            except GpuBusy:
                res["in"] = False
        th = threading.Thread(target=other)
        with exclusive("me", wait_sec=3, free=fake):
            th.start()
            th.join()
        assert res["in"] is False, "別スレッドが待たずに入った"

    def t7():   # おろす順の計画
        s = dict(DEFAULTS, unload_order=["granite"], never_unload=["lfm_1b"])
        heads = [{"name": "lfm_1b", "where": "llama_swap", "vram_mib": None},
                 {"name": "small", "where": "ollama", "vram_mib": 2000},
                 {"name": "big", "where": "ollama", "vram_mib": 9000},
                 {"name": "granite", "where": "llama_swap", "vram_mib": None}]
        got = [h["name"] for h in unload_plan(heads, s)]
        assert got == ["granite", "big", "small"], got

    for name, fn in [("shared 同士は同時", t1), ("exclusive は shared を待つ", t2),
                     ("shared は exclusive を待つ・上限でエラー", t3), ("落ちても順番が残らない", t4),
                     ("同じ処理の入れ子", t5), ("別スレッドは待つ", t8), ("重い道具が優先", t6), ("おろす順の計画", t7)]:
        t(name, fn)
    for name, good, err in tests:
        ok += good
        print(("OK  " if good else "NG  ") + name + ("" if good else "  " + err))
    print(f"{ok}/{len(tests)}")
    return 0 if ok == len(tests) else 1


def main(argv=None) -> int:
    with contextlib.suppress(Exception):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    pl = sub.add_parser("plan")
    pl.add_argument("--need", type=int, required=True)
    sub.add_parser("selftest")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "plan":
        s = settings()
        v = vram()
        plan = unload_plan(loaded_heads(s), s)
        print(json.dumps({"need_mib": a.need, "vram": v, "unload_in_this_order_until_enough": plan,
                          "note": "読むだけ。何もおろしていません"}, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "selftest":
        return selftest()
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
