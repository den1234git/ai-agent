# tool_layer.py - 道具の層（AIOS的な受け口） v1
# 村のAIが道具を使うための入口。登録された道具だけを、記録つきで実行する。
# 置き場所: F:\ai_agent\server（llm_backend.py の隣）
# 必要なもの: pip install acroforge
#
# 使い方（動作確認用CLI）:
#   python tool_layer.py list
#   python tool_layer.py call --caller test --tool pdf_detect --args "{\"pdf\": \"in.pdf\"}"
#   python tool_layer.py call --caller test --tool pdf_read_fields --args "{\"pdf\": \"in.pdf\"}"
#
# プログラムからの呼び出し:
#   from tool_layer import call_tool
#   r = call_tool("ginpu", "pdf_detect", {"pdf": "form.pdf"})
#   r = {"ok": True/False, "result": ..., "error": ...}

import argparse
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
LOG_PATH = BASE / "tool_log.jsonl"


def _log(entry):
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _read_pdf(path):
    p = Path(path)
    if not p.is_absolute():
        p = BASE / p
    return p.read_bytes()


def _write_pdf(path, data):
    p = Path(path)
    if not p.is_absolute():
        p = BASE / p
    p.write_bytes(data)
    return str(p)


# ---------- 道具の実体（acroforge） ----------

def tool_pdf_detect(args):
    import acroforge as af
    data = _read_pdf(args["pdf"])
    manifest = af.detect(data)
    out = []
    for f in manifest.fields:
        out.append({
            "type": f.type.value,
            "name": f.name,
            "page": f.page,
            "rect": [round(v, 1) for v in f.rect],
            "confidence": f.confidence,
        })
    return {"count": len(out), "fields": out}


def tool_pdf_build(args):
    import acroforge as af
    from acroforge import FieldSpec, FieldType
    data = _read_pdf(args["pdf"])
    specs = []
    for s in args["fields"]:
        specs.append(FieldSpec(
            type=FieldType(s["type"]),
            page=int(s.get("page", 0)),
            rect=tuple(float(v) for v in s["rect"]),
            name=s["name"],
            options=s.get("options"),
            maxlen=s.get("maxlen"),
            export_value=s.get("export_value"),
        ))
    fillable = af.build(data, specs)
    path = _write_pdf(args["out"], fillable)
    return {"out": path, "fields": len(specs)}


def tool_pdf_read_fields(args):
    import acroforge as af
    data = _read_pdf(args["pdf"])
    specs = af.read_fields(data)
    out = []
    for s in specs:
        out.append({
            "type": s.type.value,
            "name": s.name,
            "page": s.page,
            "rect": [round(v, 1) for v in s.rect],
        })
    return {"count": len(out), "fields": out}


def tool_pdf_fill(args):
    import acroforge as af
    data = _read_pdf(args["pdf"])
    filled = af.fill(data, args["values"])
    path = _write_pdf(args["out"], filled)
    return {"out": path, "values": len(args["values"])}


def tool_pdf_flatten(args):
    import acroforge as af
    data = _read_pdf(args["pdf"])
    flat = af.flatten(data)
    path = _write_pdf(args["out"], flat)
    return {"out": path}


# ---------- 登録表 ----------

TOOLS = {
    "pdf_detect": {
        "desc": "PDFの記入欄の候補を推測して返す（下書きレベル）",
        "func": tool_pdf_detect,
    },
    "pdf_build": {
        "desc": "座標指定で本物の入力フィールドを注入する",
        "func": tool_pdf_build,
    },
    "pdf_read_fields": {
        "desc": "記入可能PDFのフィールド配置を読み取る",
        "func": tool_pdf_read_fields,
    },
    "pdf_fill": {
        "desc": "フィールドに名前で値を入れる",
        "func": tool_pdf_fill,
    },
    "pdf_flatten": {
        "desc": "値を焼き込んで確定する（日本語の描画は要フォント処理）",
        "func": tool_pdf_flatten,
    },
    "translate": {
        "desc": "日本語と英語を訳す。args: text, src(ja/en), tgt(ja/en), engine(任意), out(任意・保存名)",
        "func": lambda args: __import__("translate_tool").translate(args),
    },
}


# ---------- 受け口 ----------

def call_tool(caller, tool, args):
    started = time.time()
    entry = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "caller": caller,
        "tool": tool,
        "args_keys": sorted(args.keys()) if isinstance(args, dict) else None,
    }
    if tool not in TOOLS:
        entry["ok"] = False
        entry["error"] = "unknown tool"
        _log(entry)
        return {"ok": False, "error": "unknown tool: " + str(tool)}
    try:
        result = TOOLS[tool]["func"](args)
        entry["ok"] = True
        entry["seconds"] = round(time.time() - started, 2)
        _log(entry)
        return {"ok": True, "result": result}
    except Exception as e:
        entry["ok"] = False
        entry["error"] = type(e).__name__ + ": " + str(e)[:300]
        entry["seconds"] = round(time.time() - started, 2)
        _log(entry)
        return {"ok": False, "error": entry["error"]}


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    c = sub.add_parser("call")
    c.add_argument("--caller", default="manual")
    c.add_argument("--tool", required=True)
    c.add_argument("--args", default="{}")
    a = ap.parse_args()
    if a.cmd == "list":
        for name, t in TOOLS.items():
            print(name, "-", t["desc"])
        return
    if a.cmd == "call":
        args = json.loads(a.args)
        r = call_tool(a.caller, a.tool, args)
        print(json.dumps(r, ensure_ascii=False, indent=1)[:4000])
        return
    ap.print_help()


if __name__ == "__main__":
    main()
