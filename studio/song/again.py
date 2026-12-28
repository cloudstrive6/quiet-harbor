"""Between two plays of a sung score: again.py <score.json> <try> <heard.json>. Exit code 0: every line was understood; 10: play it again.
A lost line is first sung louder (after the first play), then left out. Three clear lines are still a song; with fewer the engine stops."""
import json
import sys

path, turn = sys.argv[1], int(sys.argv[2])
with open(sys.argv[3], encoding="utf-8") as f:
    lost = json.load(f)["lost"]
if not lost:
    sys.exit(0)
with open(path, encoding="utf-8") as f:
    s = json.load(f)
v = s["voice"]
if turn == 1:
    v["level"], v["duck"] = min(9, float(v.get("level", 3)) + 2), min(4, float(v.get("duck", 2)) + 1)
else:
    rows = sorted(v["lines"], key=lambda x: x[1])       # the render reports the lines in order of time
    v["lines"], v["left_out"] = [x for i, x in enumerate(rows) if i not in lost], True
with open(path, "w", encoding="utf-8") as f:
    json.dump(s, f)
sys.exit(10)
