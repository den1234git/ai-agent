# -*- coding: utf-8 -*-
"""
llm_backend.py — モデル呼び出しの入口（Ollama と llama-server の振り分け）

目的（2026-11-25）: 銀風の頭を LFM2.5-VL-3B（llama-server で動かす）に乗り換える。
村のコードには「Ollama に requests.post する場所」が10か所以上あるので、その post を
このモジュールの post() に差し替えて、振り分けを1か所に集めた。

仕組み:
  - 呼び出し側は今まで通り Ollama 形式（/api/generate か /api/chat）で呼ぶ。名前もモデル名も変えない。
  - models.json の "backends" に、「この Ollama モデル名で呼ばれたら llama-server へ回す」と書いておく。
      match_model … 呼び出し側が渡してくる Ollama のモデル名（銀風なら LFM2.5-1.2B-JP の名前）
  - 回す先が llama-server のときは、Ollama 形式の依頼を OpenAI 互換の形（/v1/chat/completions）に
    直して送り、返事をまた Ollama 形式に戻す。呼び出し側は違いに気づかない。
  - 画像（Ollama 形式の "images": [base64...]）も渡せる。
  - 該当しないモデルは、そのまま requests.post（従来どおり）。

戻れる形:
  - models.json の backends.lfm_1b.enabled を false にすれば、銀風は元の Ollama の LFM2.5-1.2B-JP に戻る
    （再起動不要。次に走るジョブから効く）。Ollama 側のモデルは消していない。
  - llama-server が立たない・落ちたときは、自動で Ollama に戻して続ける（fallback_to_ollama、既定 true）。
    戻した回は llm_backend.log に1行残す（比較・測定のとき、どちらの頭が答えたかが分かるように）。

llama-server は「使う時だけ」立てる:
  - 最初の呼び出しで、立っていなければ自動で立てる。立てた処理が終わるとき（atexit）に止める。
  - 立てた処理が途中で殺されて残った場合は、次に使った処理が持ち主を引き継いで、終わるときに止める。
  - 手で立てたもの（vl_start.bat）は、vl_stop.bat で止めるまで残る。

llama-swap 経由（2026-12-01 以降の予定。backends の "type": "llama_swap"）:
  - llama-server を立てない・止めない・持ち主を持たない。llama-swap の入口（url）に swap_model の名前で頼むだけ。
    出し入れ（立てる・ttl でおろす・頭の入れ替え）は llama-swap がする。
  - 頭の呼び出しは全部（Ollama 行きも）gpu_box/gpu_lock.py の順番（shared）に入る。重い道具が GPU を使っている間は待つ。
  - "vram_mib" を書いた頭は、まだ乗っていなくて空きが足りない時だけ、順番を exclusive で取り、
    Ollama の頭を大きい順におろしてから立てる（Ollama の頭が乗ったまま立てるとあふれるため）。
  - 戻し方: "type" を "llama_server" に戻す（再起動不要）。llama-swap が答えない時は ollama_model で頼み直す。

使い方（PowerShell、F:\\ai_agent\\server で）:
  python llm_backend.py status             設定と、llama-server が立っているか
  python llm_backend.py start              手で立てる（vl_start.bat から呼ばれる）
  python llm_backend.py stop               止める（vl_stop.bat と同じ）
  python llm_backend.py test [画像]        銀風の頭に1回話しかける（画像があれば見せる）。経路ごと確かめる
  python llm_backend.py compare "質問" [画像]  同じ質問を VL（llama-server）と元の Ollama に投げて並べて表示
"""
from __future__ import annotations

import atexit
import datetime
import json as _json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

try:                                         # GPU の順番待ち（無ければ順番なしで今まで通り）
    sys.path.insert(0, str(Path(__file__).resolve().parent / "gpu_box"))
    import gpu_lock as _gpu_lock
except Exception:                            # pragma: no cover
    _gpu_lock = None

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "models.json"
PID_FILE = BASE / "vl_server.pid"        # llama-server のPID（vl_start/stop.bat と共通。数字だけ）
OWNER_FILE = BASE / "vl_server.owner"    # 立てた処理（python）のPID。手で立てたときは作らない
SERVER_LOG = BASE / "vl_server.log"      # llama-server の出力
LOG_FILE = BASE / "llm_backend.log"      # このモジュールの記録（フォールバックなど）

OLLAMA_GENERATE = "http://localhost:11434/api/generate"
DEFAULT_ARGS = ["-c", "8192", "-np", "1", "--jinja", "-ngl", "99"]

_LOCK = threading.Lock()
_i_own_server: set = set()               # この処理が持ち主になった llama-server（PIDファイルのパス）


def _files(b: dict):
    """その行き先の (PIDファイル, 持ち主ファイル, サーバーログ)。書いていなければ銀風VLと同じ既定。"""
    def _p(key, default):
        v = b.get(key)
        return (BASE / v) if v else default
    return _p("pid_file", PID_FILE), _p("owner_file", OWNER_FILE), _p("server_log", SERVER_LOG)
_atexit_registered = False


# ── 記録 ───────────────────────────────────────────────────────

def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log(msg: str) -> None:
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{_now()} {msg}\n")
    except Exception:
        pass


# ── 設定（models.json の backends） ─────────────────────────────

_cfg_cache: tuple[float, dict] = (0.0, {})


def backends() -> dict:
    """models.json の "backends"。ファイルが変わったら読み直す（再起動不要）。読めなければ前回の内容。"""
    global _cfg_cache
    try:
        mtime = CONFIG_PATH.stat().st_mtime
        if mtime != _cfg_cache[0]:
            data = _json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            _cfg_cache = (mtime, data.get("backends") or {})
    except Exception:
        pass
    return _cfg_cache[1]


def _find(model: str):
    for name, b in backends().items():
        if (isinstance(b, dict) and b.get("enabled") and b.get("type") in ("llama_server", "llama_swap")
                and b.get("match_model") == model):
            return name, b
    return None


# ── 返事の入れ物（requests.Response のふりをする） ───────────────

class _Resp:
    def __init__(self, data: dict, status: int = 200):
        self.status_code = status
        self.ok = status < 400
        self._data = data
        self.text = _json.dumps(data, ensure_ascii=False)
        self.content = self.text.encode("utf-8")
        self.headers: dict = {}

    def json(self, **kw):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)


# ── Ollama 形式 → OpenAI 互換（llama-server） ────────────────────

_OPT_MAP = {
    "temperature": "temperature", "top_p": "top_p", "top_k": "top_k", "min_p": "min_p",
    "repeat_penalty": "repeat_penalty", "seed": "seed", "stop": "stop",
    "presence_penalty": "presence_penalty", "frequency_penalty": "frequency_penalty",
}


def _image_part(b64: str) -> dict:
    url = b64 if b64.startswith("data:") else "data:image/jpeg;base64," + b64
    return {"type": "image_url", "image_url": {"url": url}}


def _content(text, images):
    if not images:
        return text or ""
    return [_image_part(i) for i in images] + [{"type": "text", "text": text or ""}]


def _payload(b: dict, url: str, body: dict) -> dict:
    opts = body.get("options") or {}
    msgs: list[dict] = []
    if url.endswith("/api/chat"):
        for m in body.get("messages") or []:
            msgs.append({"role": m.get("role", "user"), "content": _content(m.get("content", ""), m.get("images"))})
    else:
        if body.get("system"):
            msgs.append({"role": "system", "content": body["system"]})
        msgs.append({"role": "user", "content": _content(body.get("prompt", ""), body.get("images"))})
    sp = b.get("system_prompt")                         # 行き先ごとの頭の指示（任意。例: 日本語だけで答える）
    if sp:
        if msgs and msgs[0]["role"] == "system" and isinstance(msgs[0]["content"], str):
            msgs[0]["content"] = sp + "\n" + msgs[0]["content"]
        else:
            msgs.insert(0, {"role": "system", "content": sp})
    p: dict = {"messages": msgs, "stream": False}
    for k, v in (b.get("sampling") or {}).items():      # 設定で決めた既定（任意）
        p[k] = v
    for ok, pk in _OPT_MAP.items():                      # 呼び出し側の指定が優先
        if ok in opts:
            p[pk] = opts[ok]
    n = opts.get("num_predict")
    if isinstance(n, int) and n > 0:
        p["max_tokens"] = n + int(b.get("think_tokens", 0))   # 考える頭は、考える分を上乗せ（行き先ごとに任意）
    return p                                             # num_ctx / num_gpu / keep_alive は Ollama 専用なので渡さない


def _text_of(data: dict) -> str:
    msg = ((data.get("choices") or [{}])[0].get("message") or {})
    c = msg.get("content") or ""
    if isinstance(c, list):
        c = "".join(x.get("text", "") for x in c if isinstance(x, dict))
    return c


def _via_llama_server(name: str, b: dict, url: str, body: dict, timeout) -> _Resp:
    ensure_server(b)
    r = requests.post(b["url"].rstrip("/") + "/v1/chat/completions", json=_payload(b, url, body),
                      timeout=timeout or 600)
    if r.status_code >= 400:
        raise RuntimeError(f"llama-server {r.status_code}: {r.text[:200]}")
    text = _text_of(r.json())
    if url.endswith("/api/chat"):
        out = {"model": b["match_model"], "message": {"role": "assistant", "content": text}, "done": True}
    else:
        out = {"model": b["match_model"], "response": text, "done": True}
    return _Resp(out)


# ── llama-swap 経由 ────────────────────────────────────────────

def _swap_running(b: dict) -> list:
    try:
        r = requests.get(b["url"].rstrip("/") + "/running", timeout=5).json()
        return [m.get("model") for m in (r.get("running") or [])]
    except Exception:
        return []


def _needs_room(b: dict) -> bool:
    """この頭がまだ乗っていなくて、GPU の空きが vram_mib に足りないか。"""
    need = int(b.get("vram_mib") or 0)
    if not need or _gpu_lock is None or b.get("swap_model") in _swap_running(b):
        return False
    v = _gpu_lock.vram()
    return bool(v) and v["free_mib"] < need


def _free_ollama_only(need_mib: int, s: dict) -> dict:
    """Ollama の頭だけをおろす（llama-swap の頭の入れ替えは llama-swap に任せる）。"""
    s2 = dict(s, llama_swap_url="http://127.0.0.1:9")     # llama-swap 側は一覧に出さない
    return _gpu_lock.free_vram(need_mib, s2)


def _via_llama_swap(name: str, b: dict, url: str, body: dict, timeout) -> _Resp:
    p = _payload(b, url, body)
    p["model"] = b.get("swap_model") or name
    r = requests.post(b["url"].rstrip("/") + "/v1/chat/completions", json=p, timeout=timeout or 600)
    if r.status_code >= 400:
        raise RuntimeError(f"llama-swap {r.status_code}: {r.text[:200]}")
    text = _text_of(r.json())
    if url.endswith("/api/chat"):
        out = {"model": b["match_model"], "message": {"role": "assistant", "content": text}, "done": True}
    else:
        out = {"model": b["match_model"], "response": text, "done": True}
    return _Resp(out)


def _turn(holder: str):
    """頭を1回呼ぶ間の順番。gpu_lock が無ければ何もしない。"""
    if _gpu_lock is None:
        import contextlib
        return contextlib.nullcontext()
    return _gpu_lock.shared(holder)


def post(url, json=None, timeout=None, **kw):
    """requests.post の差し替え口。順番を取ってから、Ollama 形式の依頼を必要なら llama-server／llama-swap へ回す。"""
    body = json
    holder = body.get("model") if isinstance(body, dict) and isinstance(body.get("model"), str) else "llm"
    if (isinstance(body, dict) and isinstance(body.get("model"), str)
            and (str(url).endswith("/api/generate") or str(url).endswith("/api/chat"))):
        hit = _find(body["model"])
        if hit and hit[1].get("type") == "llama_swap":
            name, b = hit
            try:
                if _needs_room(b):
                    with _gpu_lock.exclusive(f"load:{name}", need_mib=int(b["vram_mib"]), free=_free_ollama_only):
                        return _via_llama_swap(name, b, str(url), body, timeout)
                with _turn(holder):
                    return _via_llama_swap(name, b, str(url), body, timeout)
            except Exception as e:
                fb = b.get("fallback_to_ollama", True)
                _log(f"[{name}] llama-swap で失敗 → {'ollama_model で頼み直す' if fb else 'そのまま失敗にする'}: "
                     f"{type(e).__name__}: {str(e)[:200]}")
                if not fb:
                    raise
                json = dict(body, model=b.get("ollama_model") or body["model"])
            with _turn(holder):
                return requests.post(url, json=json, timeout=timeout, **kw)
    with _turn(holder):
        return _post_direct(url, json, timeout, **kw)


def _post_direct(url, json=None, timeout=None, **kw):
    """今までの post（llama_server 型と、そのままの Ollama）。順番は post() で取ってある。"""
    body = json
    if (isinstance(body, dict) and isinstance(body.get("model"), str)
            and (str(url).endswith("/api/generate") or str(url).endswith("/api/chat"))):
        hit = _find(body["model"])
        if hit:
            name, b = hit
            try:
                return _via_llama_server(name, b, str(url), body, timeout)
            except Exception as e:
                fb = b.get("fallback_to_ollama", True)
                _log(f"[{name}] llama-server で失敗 → {'Ollamaに戻して続ける' if fb else 'そのまま失敗にする'}: "
                     f"{type(e).__name__}: {str(e)[:200]}")
                if not fb:
                    raise
    return requests.post(url, json=json, timeout=timeout, **kw)


# ── llama-server の起動・停止 ───────────────────────────────────

def _health(b: dict, t: float = 2.0) -> bool:
    try:
        return requests.get(b["url"].rstrip("/") + "/health", timeout=t).status_code == 200
    except Exception:
        return False


def _read_int(p: Path) -> int:
    try:
        return int(p.read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def _unlink(p: Path) -> None:
    try:
        p.unlink()
    except Exception:
        pass


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if sys.platform == "win32":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                                 text=True, timeout=10).stdout
            return str(pid) in out.split()
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wait_ready(b: dict, proc=None) -> None:
    deadline = time.time() + float(b.get("start_timeout_sec", 180))
    while time.time() < deadline:
        if _health(b, 2.0):
            return
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"llama-server が起動の途中で終了しました（終了コード {proc.returncode}）。"
                               f"{_files(b)[2]} を見てください。")
        time.sleep(1.0)
    raise TimeoutError(f"llama-server が {b.get('start_timeout_sec', 180)}秒以内に準備できませんでした。")


def start_server(b: dict, owner: bool = False) -> None:
    """llama-server を立てて、準備ができるまで待つ。owner=True なら、この処理が終わるときに止める。"""
    global _i_own_server, _atexit_registered
    pid_file, owner_file, server_log = _files(b)
    exe, model, mmproj = b["exe"], b["model_path"], b.get("mmproj_path")   # mmproj は画像を読む頭だけ
    for p in (exe, model) + ((mmproj,) if mmproj else ()):
        if not os.path.exists(p):
            raise FileNotFoundError(f"見つかりません: {p}")
    old = _read_int(pid_file)
    if old and _pid_alive(old):                       # すでに立ちかけている（読み込み中）→ 待つだけ
        _wait_ready(b)
        return
    _unlink(pid_file)
    _unlink(owner_file)
    u = urlparse(b["url"])
    cmd = [exe, "-m", model] + (["--mmproj", mmproj] if mmproj else [])
    cmd += ["--host", u.hostname or "127.0.0.1", "--port", str(u.port or 8081)]
    cmd += [str(a) for a in (b.get("args") or DEFAULT_ARGS)]
    kw: dict = {}
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    log = open(server_log, "ab")
    log.write(f"\n===== {_now()} start: {' '.join(cmd)}\n".encode("utf-8"))
    log.flush()
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            cwd=os.path.dirname(exe) or None, **kw)
    pid_file.write_text(str(proc.pid), encoding="utf-8")
    if owner:
        owner_file.write_text(str(os.getpid()), encoding="utf-8")
        _i_own_server.add(str(pid_file))
        if not _atexit_registered:
            atexit.register(_stop_if_owner)
            _atexit_registered = True
    try:
        _wait_ready(b, proc)
    except Exception:
        stop_server(b)
        raise
    _log(f"llama-server を起動（PID {proc.pid}、{'この処理が持ち主' if owner else '手で起動'}）")


def stop_server(b: dict | None = None) -> bool:
    pid_file, owner_file, _ = _files(b or {})
    pid = _read_int(pid_file)
    stopped = False
    if pid and _pid_alive(pid):
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"], capture_output=True, timeout=30)
            else:
                os.kill(pid, signal.SIGTERM)
            stopped = True
        except Exception as e:
            _log(f"llama-server を止められませんでした（PID {pid}）: {e}")
    _unlink(pid_file)
    _unlink(owner_file)
    _i_own_server.discard(str(pid_file))
    return stopped


def _stop_if_owner() -> None:
    for b in list(backends().values()):
        if isinstance(b, dict) and b.get("type") == "llama_server" and str(_files(b)[0]) in _i_own_server:
            if stop_server(b):
                _log(f"llama-server を停止（持ち主の処理が終わったため）: {b.get('url')}")


def ensure_server(b: dict) -> None:
    """立っていなければ立てる。持ち主が死んだまま残っているものは、引き継いで終わりに止める。"""
    global _i_own_server, _atexit_registered
    with _LOCK:
        if _health(b):
            pid_file, owner_file, _ = _files(b)
            owner = _read_int(owner_file)
            if owner and owner != os.getpid() and not _pid_alive(owner) and str(pid_file) not in _i_own_server:
                owner_file.write_text(str(os.getpid()), encoding="utf-8")
                _i_own_server.add(str(pid_file))
                if not _atexit_registered:
                    atexit.register(_stop_if_owner)
                    _atexit_registered = True
                _log("持ち主を失った llama-server を引き継いだ")
            return
        start_server(b, owner=True)


# ── コマンドライン ──────────────────────────────────────────────

def _pick_backend(argv: list[str]):
    """--name=<backends の名前> で選ぶ。書かなければ最初のもの（今まで通り銀風VL）。"""
    want = next((a.split("=", 1)[1] for a in argv if a.startswith("--name=")), None)
    for name, b in backends().items():
        if isinstance(b, dict) and b.get("type") in ("llama_server", "llama_swap") and (want is None or name == want):
            return name, b
    return None


def _b64_of(path: str) -> str:
    import base64
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    picked = _pick_backend(argv)
    argv = [a for a in argv if not a.startswith("--name=")]
    cmd = argv[1] if len(argv) > 1 else "status"
    if not picked:
        print("models.json に llama_server の backends がありません。")
        return 2
    name, b = picked

    if b.get("type") == "llama_swap" and cmd in ("status", "start", "stop"):
        running = _swap_running(b)
        print(f"設定: {name}  enabled={b.get('enabled')}  type=llama_swap  match_model={b.get('match_model')}")
        print(f"入口: {b['url']}  頼む名前: {b.get('swap_model') or name}  vram_mib={b.get('vram_mib', '-')}")
        print(f"llama-swap に乗っている頭: {running or 'なし（または llama-swap が答えない）'}")
        if cmd != "status":
            print("[INFO] llama_swap 型は、llama-server を自分で立てたり止めたりしません（llama-swap の仕事です）。")
        return 0

    if cmd == "status":
        print(f"設定: {name}  enabled={b.get('enabled')}  match_model={b.get('match_model')}")
        print(f"頭:   {b.get('label', '')}")
        print(f"モデル: {b.get('model_path')}  {'あり' if os.path.exists(b.get('model_path', '')) else '【無い】'}")
        print(f"mmproj: {b.get('mmproj_path')}  {'あり' if os.path.exists(b.get('mmproj_path', '')) else '【無い】'}")
        print(f"実行:  {b.get('exe')}  {'あり' if os.path.exists(b.get('exe', '')) else '【無い】'}")
        pid_file, owner_file, _ = _files(b)
        pid = _read_int(pid_file)
        print(f"PID:   {pid or '-'}（{'生きている' if _pid_alive(pid) else '動いていない'}）  持ち主: {_read_int(owner_file) or '手で起動／なし'}")
        print(f"llama-server: {'応答あり（準備できている）' if _health(b) else '応答なし'}  {b['url']}")
        return 0

    if cmd == "start":
        if _health(b):
            print("[INFO] すでに動いています。")
            return 0
        print("[INFO] llama-server を起動しています（モデルの読み込みに少しかかります）...")
        start_server(b, owner=False)
        print(f"[OK] 起動しました。{b['url']}")
        return 0

    if cmd == "stop":
        print("[OK] 止めました。" if stop_server(b) else "[INFO] 動いていませんでした。")
        return 0

    if cmd in ("test", "compare"):
        rest = argv[2:]
        prompt = "あなたの名前と、いま何ができるかを、日本語で2文で教えてください。"
        image = None
        if cmd == "test":
            image = rest[0] if rest else None
            if image:
                prompt = "この画像に何が写っていますか。日本語で2文で説明してください。"
        else:
            if rest:
                prompt = rest[0]
            image = rest[1] if len(rest) > 1 else None
        body = {"model": b["match_model"], "prompt": prompt, "stream": False,
                "options": {"temperature": 0.3, "num_predict": 300}}
        if image:
            body["images"] = [_b64_of(image)]
        t0 = time.time()
        r = post(OLLAMA_GENERATE, json=body, timeout=300)
        text = (r.json().get("response") or "").strip()
        print(f"── {name} の頭（llama-server / {b.get('label', '')}）{time.time() - t0:.1f}秒・{len(text)}文字 ──")
        print(text)
        if cmd == "compare":
            ob = {"model": b.get("ollama_model") or b["match_model"], "prompt": prompt, "stream": False,
                  "options": {"temperature": 0.3, "num_predict": 300}}
            t0 = time.time()
            try:
                o = requests.post(OLLAMA_GENERATE, json=ob, timeout=300).json()
                otext = (o.get("response") or o.get("error") or "").strip()
            except Exception as e:
                otext = f"（Ollama に聞けませんでした: {e}）"
            print(f"\n── 元の頭（Ollama / {ob['model']}）{time.time() - t0:.1f}秒・{len(otext)}文字 ──")
            print(otext)
            if image:
                print("\n※ 元の頭は画像を読めないので、画像は渡していません（文字の質問だけ）。")
        return 0

    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
