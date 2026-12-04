# tool_adapter.py - モデルの言葉を tool_layer の呼び出しに変える配線
# モデルは道具を直接触らない。モデルが決まった形のJSONを書いたら、
# このアダプタが拾って tool_layer.call_tool に渡し、結果を短い文にして返す。
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tool_layer import TOOLS, call_tool

RESULT_LIMIT = 2000

FORMAT_HINT = (
    "道具を使いたい時は、他の文を書かずに、次の形のJSONだけを書いてください。\n"
    '{"tool": "道具の名前", "args": {引数}}'
)


def tools_text():
    lines = ["使える道具："]
    for name, t in TOOLS.items():
        lines.append(f"- {name}：{t['desc']}")
    lines.append("")
    lines.append(FORMAT_HINT)
    return "\n".join(lines)


def extract_tool_request(text):
    if not text:
        return None
    blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidates = blocks + [text]
    for cand in candidates:
        start = cand.find("{")
        while start != -1:
            try:
                obj, _end = json.JSONDecoder().raw_decode(cand[start:])
                if isinstance(obj, dict) and "tool" in obj:
                    args = obj.get("args") or {}
                    if not isinstance(args, dict):
                        args = {}
                    return str(obj["tool"]), args
            except Exception:
                pass
            start = cand.find("{", start + 1)
    return None


def run_tool_request(caller, text):
    req = extract_tool_request(text)
    if req is None:
        return None
    tool, args = req
    r = call_tool(caller, tool, args)
    if r.get("ok"):
        head = f"道具 {tool} の結果："
        body = json.dumps(r["result"], ensure_ascii=False)
    else:
        head = f"道具 {tool} は使えませんでした。"
        body = "エラー：" + str(r.get("error"))
    out = head + "\n" + body
    if len(out) > RESULT_LIMIT:
        out = out[:RESULT_LIMIT] + "\n（結果が長いので途中まで）"
    return out


def chat_with_tools(caller, ask_func, prompt, max_rounds=3):
    current = prompt + "\n\n" + tools_text()
    last = ""
    for _round in range(max_rounds + 1):
        last = ask_func(current)
        result_text = run_tool_request(caller, last)
        if result_text is None:
            return last
        current = (
            "道具の結果が返ってきました。\n" + result_text + "\n\n"
            "この結果を踏まえて、続けてください。まだ道具が必要なら同じ形のJSONだけを、終わりなら最終的な答えを書いてください。"
        )
    return last


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "list":
        print(tools_text())
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "selftest":
        fake = '調べます。\n```json\n{"tool": "pdf_read_fields", "args": {"pdf": "___missing___.pdf"}}\n```'
        print(run_tool_request("selftest", fake))
        print("selftest OK（存在しないPDFのエラーが、文として返れば正常）")
        return
    print("usage: tool_adapter.py {list|selftest}")


if __name__ == "__main__":
    main()
