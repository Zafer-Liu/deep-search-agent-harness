import json, sys

path = sys.argv[1]
rows = [json.loads(l) for l in open(path)]
print(f"rows: {len(rows)}")
row = rows[0]

def brief(v, n=200):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = str(s).replace("\n", "\\n")
    return s[:n] + ("..." if len(s) > n else "")

def show(r):
    for k, v in r.items():
        if isinstance(v, list):
            print(f"- {k}: list[{len(v)}]")
        elif isinstance(v, dict):
            print(f"- {k}: dict keys={list(v.keys())[:12]}")
        else:
            print(f"- {k}: {brief(v, 160)}")

show(row)

msgs = None
for key in ("messages", "conversation", "trajectory", "steps", "transcript"):
    if isinstance(row.get(key), list):
        msgs = row[key]
        print(f"\n== {key}: {len(msgs)} entries ==")
        for i, m in enumerate(msgs):
            if isinstance(m, dict):
                role = m.get("role") or m.get("type") or "?"
                content = m.get("content") or m.get("text") or ""
                tools = m.get("tool_calls") or m.get("tool_call") or ""
                print(f"[{i}] {role}: {brief(content, 300)}")
                if tools:
                    print(f"    tool_calls: {brief(tools, 300)}")
            else:
                print(f"[{i}] {brief(m, 200)}")
        break

if msgs is None:
    print("\n== no message list found; top-level dump ==")
    print(brief(json.dumps(row, ensure_ascii=False), 4000))
