# llm_backend.after.py を、偽の llama-swap で確かめる（本物の頭・GPU・models.json には触らない）
import json, os, shutil, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

GPU_BOX = Path(sys.argv[1])
tmp = Path(tempfile.mkdtemp(prefix="after_test_"))
shutil.copy(GPU_BOX / "llm_backend.after.py", tmp / "llm_backend.py")
(tmp / "gpu_box").mkdir()
shutil.copy(GPU_BOX / "gpu_lock.py", tmp / "gpu_box" / "gpu_lock.py")
os.environ["GPU_LOCK_DIR"] = str(tmp / "lockstate")

seen = []
running = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/running":
            self._send({"running": [{"model": m, "state": "ready"} for m in running]})
        else:
            self._send({}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n))
        seen.append(body)
        time.sleep(0.5)
        running[:] = [body["model"]]
        self._send({"choices": [{"message": {"content": "こんにちは（偽の銀風）"}}]})


srv = HTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

cfg = {"backends": {"lfm_1b": {"enabled": True, "type": "llama_swap", "match_model": "ginpu-test",
                               "ollama_model": "ginpu-test-ollama", "url": f"http://127.0.0.1:{port}",
                               "swap_model": "lfm_1b", "vram_mib": 999999, "fallback_to_ollama": False}}}
(tmp / "models.json").write_text(json.dumps(cfg), encoding="utf-8")

sys.path.insert(0, str(tmp))
import llm_backend as lb
import gpu_lock

results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("OK  " if cond else "NG  ") + name)


# 1) まだ乗っていない＋空きが足りない → exclusive で（偽の）Ollama おろしをしてから頼む
freed = []
lb._free_ollama_only = lambda need, s: (freed.append(need) or {"unloaded": ["(fake)"]})
r = lb.post("http://localhost:11434/api/generate", json={"model": "ginpu-test", "prompt": "やあ", "stream": False,
                                                         "options": {"num_predict": 20}}, timeout=10)
check("返事が Ollama 形式で返る", r.json().get("response") == "こんにちは（偽の銀風）")
check("llama-swap に swap_model の名前で頼んだ", seen and seen[-1]["model"] == "lfm_1b")
check("乗っていない時は Ollama をおろす段を通った", freed == [999999])

# 2) もう乗っている → おろさずに shared で頼む
freed.clear()
r = lb.post("http://localhost:11434/api/chat", json={"model": "ginpu-test", "messages": [{"role": "user", "content": "x"}]})
check("chat 形式も返る", r.json()["message"]["content"] == "こんにちは（偽の銀風）")
check("乗っている時はおろさない", freed == [])

# 3) 重い道具が順番を持っている間は待つ
t_done = {}


def heavy():
    with gpu_lock.exclusive("draw", need_mib=0):
        time.sleep(2)
        t_done["heavy"] = time.time()


th = threading.Thread(target=heavy)
th.start()
time.sleep(0.3)
r = lb.post("http://localhost:11434/api/generate", json={"model": "ginpu-test", "prompt": "x"})
t_done["llm"] = time.time()
th.join()
check("重い道具が終わってから頭を呼んだ", t_done["llm"] >= t_done["heavy"])

# 4) llama-swap が落ちていて fallback なし → エラーになる（勝手に別の所へ行かない）
srv.shutdown()
srv.server_close()
try:
    lb.post("http://localhost:11434/api/generate", json={"model": "ginpu-test", "prompt": "x"}, timeout=3)
    check("llama-swap が答えない時はエラー", False)
except Exception:
    check("llama-swap が答えない時はエラー", True)

ok = sum(c for _, c in results)
print(f"{ok}/{len(results)}")
sys.exit(0 if ok == len(results) else 1)
