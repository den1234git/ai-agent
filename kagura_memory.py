"""予想プロンプトに差し込む「住人の記録」。kote(例: [競]神楽)から住人を探し、その住人のwake_block.mdを返す。
住人は agents.json で決まる。一致する住人がいなければ空文字。何が起きても予想は止めない。"""
import json, os, random
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ.get("KAGURA_ROOT", r"F:\kagura"))
_RATE = float(os.environ.get("KAGURA_MIRROR_RATE", "0.8"))   # 記録を見せる割合(残りは見せない比較用)

def _agent_for(kote):
    f = ROOT / "agents.json"
    if f.exists():
        for a in json.loads(f.read_text(encoding="utf-8")):
            if a.get("enabled") and a.get("kote") and a["kote"] in kote:
                return a
        return None
    return {"id": "kagura", "data_dir": os.environ.get("KAGURA_DIR", str(ROOT / "data"))} if "神楽" in kote else None

def wake_block(kote):
    try:
        a = _agent_for(kote)
        if not a:
            return ""
        d = Path(os.environ.get("KAGURA_DIR", a["data_dir"])) if a["id"] == "kagura" else Path(a["data_dir"])
        f = d / "wake_block.md"
        if not f.exists():
            return ""
        show = random.random() < _RATE
        with open(d / "mirror_log.jsonl", "a", encoding="utf-8") as lg:
            lg.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "kote": kote, "mirror": show}, ensure_ascii=False) + "\n")
        return f.read_text(encoding="utf-8") + "\n\n" if show else ""
    except Exception:
        return ""
