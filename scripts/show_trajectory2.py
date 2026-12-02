import json, sys

row = json.loads(open(sys.argv[1]).readline())
p = row["payload"]

def brief(v, n=400):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s.replace("\n", "\\n")[:n]

print("== task ==")
print("Q:", p["task"]["data"]["prompt"])
print("A(expected):", p["task"]["data"]["answer"])

for k in ("nodes", "calls", "rewards", "metrics", "info"):
    v = p.get(k)
    size = len(v) if hasattr(v, "__len__") else ""
    print(f"\n== {k} == ({type(v).__name__}, {size})")
    if isinstance(v, list):
        for i, item in enumerate(v[:40]):
            print(f"[{i}]", brief(item, 500))
    elif isinstance(v, dict):
        print(brief(v, 1500))
    else:
        print(brief(v, 500))
