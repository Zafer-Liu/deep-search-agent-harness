import json, sys
from collections import Counter

row = json.loads(open(sys.argv[1]).readline())
p = row["payload"]
nodes = p["nodes"]
calls = p["calls"]

counts = Counter()
for n in nodes:
    for tc in (n.get("message", {}).get("tool_calls") or []):
        counts[tc.get("name")] += 1

prompt_tokens = sum((c.get("usage") or {}).get("prompt_tokens", 0) for c in calls)
completion_tokens = sum((c.get("usage") or {}).get("completion_tokens", 0) for c in calls)

print("question:", p["task"]["data"]["prompt"])
print("expected:", p["task"]["data"].get("answer"))
print("model turns:", len(calls))
print("tool calls:", dict(counts))
print("tokens: prompt", prompt_tokens, "/ completion", completion_tokens)
print("rewards:", p.get("rewards") or "(not graded)")

for n in reversed(nodes):
    m = n.get("message", {})
    if m.get("role") == "assistant" and m.get("content"):
        print("\nFINAL ANSWER:\n" + m["content"])
        break
