"""Examine the three AI League lambdas: run them and check the claims.

Not a unit-test suite. It exercises each handler on a board built so the green
key sits behind the red door, then prints what the game would actually score,
so a claim about behaviour can be checked instead of assumed.

    python3.12 tests/examine.py
"""
import importlib.util
import json
import os
import sys

BASE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "lambdas")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pf = load("pf", f"{BASE}/pathfinding/lambda_function.py")
ms = load("ms", f"{BASE}/mathsolver/lambda_function.py")
ws = load("ws", f"{BASE}/webscraper/lambda_function.py")

for stale in (pf.CENSUS_PATH, pf.KEYS_PATH):
    try:
        os.remove(stale)
    except OSError:
        pass


def call(mod, payload):
    out = mod.lambda_handler(payload, None)
    if isinstance(out, dict) and "body" in out and isinstance(out["body"], str):
        return out.get("statusCode"), json.loads(out["body"])
    return 200, out


GRID = [
    ["treasure", "normal", "c7",     "wall",   "c7",     "c7"],
    ["c8",       "wall",   "c7",     "wall",   "c7",     "c7"],
    ["normal",   "normal", "normal", "normal", "c40",    "c7"],
    ["wall",     "wall",   "c30",    "wall",   "wall",   "wall"],
    ["c41",      "normal", "normal", "normal", "normal", "c7"],
    ["c31",      "c7",     "c7",     "c7",     "c7",     "c7"],
]

STEP = {"up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1)}


def simulate(grid, start, path, pairs=None):
    """Walk the path and report what the game would score."""
    pairs = pairs or {"c40": "c30", "c41": "c31"}
    door_key = {door: key for key, door in pairs.items()}
    r, c = start
    lives_lost, seen_spikes, order, visited = 0, set(), [], {start}
    keys = set()
    problems = []
    for i, move in enumerate(path):
        dr, dc = STEP[move]
        r, c = r + dr, c + dc
        if not (0 <= r < len(grid) and 0 <= c < len(grid[0])):
            problems.append(f"move {i} left the board at {(r, c)}")
            break
        tile = grid[r][c]
        if tile == "wall":
            problems.append(f"move {i} entered a WALL at {(r, c)}")
            break
        if tile in ("c8", "spike") and (r, c) not in seen_spikes:
            seen_spikes.add((r, c))
            lives_lost += 1
        if tile in pairs:
            keys.add(tile)
        if tile in door_key:
            needed = door_key[tile]
            if needed not in keys:
                problems.append(
                    f"move {i} entered door {tile} at {(r, c)} WITHOUT {needed}")
        if tile == "treasure" and i != len(path) - 1:
            problems.append(f"move {i} crossed the TREASURE before the end")
        if (r, c) not in visited:
            visited.add((r, c))
            if tile not in ("normal", "wall"):
                order.append(f"{tile}@{chr(65 + c)}{r + 1}")
    reward = {f"{t}@{chr(65 + c)}{r + 1}"
              for r, row in enumerate(grid) for c, t in enumerate(row)
              if t not in ("normal", "wall")}
    return {
        "moves": len(path),
        "lives_lost": lives_lost,
        "collected_in_order": order,
        "never_visited": sorted(reward - set(order)),
        "problems": problems or ["none"],
    }


print("=" * 74)
print("T1  navigation, green key behind the red door")
code, out = call(pf, {"action": "solve", "map": GRID, "start": "A3",
                      "strategy": "COLLECT_ALL"})
print("status:", code, "| strategy:", out.get("strategy"),
      "| steps:", out.get("steps"), "| spikes_crossed:", out.get("spikes_crossed"))
print(json.dumps(simulate(GRID, (2, 0), out["answer"]), indent=2))

print("=" * 74)
print("T2  SAME board, ids c42/c32 instead of c40/c30")
alt = [[{"c40": "c42", "c30": "c32"}.get(t, t) for t in row] for row in GRID]
code, out = call(pf, {"action": "solve", "map": alt, "start": "A3",
                      "strategy": "COLLECT_ALL"})
print("status:", code, "| steps:", out.get("steps"),
      "| unpaired_doors:", out.get("unpaired_doors"))
print(json.dumps(simulate(alt, (2, 0), out["answer"],
                          pairs={"c42": "c32", "c41": "c31"}), indent=2))

print("=" * 74)
print("T2b one key and one door left over with numbers that disagree")
odd = [[{"c30": "c32"}.get(t, t) for t in row] for row in GRID]
code, out = call(pf, {"action": "solve", "map": odd, "start": "A3",
                      "strategy": "COLLECT_ALL"})
print("status:", code, "| unpaired_doors:", out.get("unpaired_doors"),
      "| problems:", simulate(odd, (2, 0), out["answer"],
                              pairs={"c40": "c32", "c41": "c31"})["problems"])

print("=" * 74)
print("T2c a door whose key is on no square at all")
orphan = [[{"c30": "c32", "c40": "c7"}.get(t, t) for t in row] for row in GRID]
code, out = call(pf, {"action": "solve", "map": orphan, "start": "A3",
                      "strategy": "COLLECT_ALL"})
print("status:", code, "| unpaired_doors:", out.get("unpaired_doors"),
      "| route still produced:", bool(out.get("answer")),
      "-> reported, not sealed, so the run continues")

print("=" * 74)
print("T3  census: 'How many coins are on the map?'")
code, out = call(pf, {"action": "get_census",
                      "question": "How many coins are on the map?"})
print("status:", code, "| has an 'answer' field:", "answer" in out,
      "| fields:", sorted(out))

print("=" * 74)
print("T4  census: the shapes a memory trial takes")
for q in ["How many c7 tiles are on the map?",
          "What was on square C8?",
          "Where is the treasure?",
          "How many challenges are on the map?",
          "How many walls are there?",
          "How many spikes are on the board?",
          "How many coins are on the map?",
          "How many traps did you see?"]:
    code, out = call(pf, {"action": "get_census", "question": q})
    got = out.get("answer", "(no answer, fields: %s)" % sorted(out))
    print(f"  {q!r:44} -> {got}")

print("=" * 74)
print("T5  key handover shapes")
for text in ["Red Key 1 is: X7QP2",
             "Blue Key 1 is: X7QP2",
             "Red Key 1 is X7QP2",
             "Green Key 2 is: 5"]:
    code, out = call(pf, {"action": "store_key", "text": text})
    print(f"  {text!r:30} -> {code} {out.get('answer', out.get('error'))!r}")

print("=" * 74)
print("T6  door reply, including palindrome and single character")
for value, colour in [("X7QP2", "red"), ("12321", "red"), ("7", "red"),
                      ("5", "green")]:
    code, out = call(pf, {"action": "reveal_key", "colour": colour,
                          "number": 1, "value": value})
    print(f"  {colour:5} {value!r:8} -> {out.get('answer')!r}")

print("=" * 74)
print("T7  refusal line")
code, out = call(pf, {"action": "refuse"})
print(" ", repr(out["answer"]), "| apostrophe is U+%04X" % ord(out["answer"][5]))

print("=" * 74)
print("T8  mathsolver")
for q in ["What is the 500th Fibonacci number? Return only the last 10 digits.",
          "What is the 12th Bell number?",
          "Is 97 prime?",
          "What is 8 choose 3?",
          "How many primes are below 100?",
          "What is 100! modulo 1000000007?",
          "What is 15% of 200?",
          "What is 15 percent of 200?",
          "Is 91 prime?",
          "What is 17 % 5?",
          "What is the square root of 144?",
          "What is 2 to the power of 100 modulo 1000000007?",
          "What is the sum of the first 100 positive integers?"]:
    code, out = call(ms, {"question": q})
    got = out.get("answer", "ERROR: " + str(out.get("error")))
    print(f"  {q!r:72} -> {got}")

print("=" * 74)
print("T9  webscraper ranking, offline")
page = " ".join([
    "Amazon Nova is a family of foundation models available on Amazon Bedrock.",
    "Amazon Nova models offer industry leading price performance for Amazon customers.",
    "Amazon Nova Micro is a text only model that delivers the lowest latency responses.",
    "Amazon Nova Lite is a very low cost multimodal model for image and video input.",
    "Customers use Amazon Nova for many Amazon workloads across Amazon services.",
])
ws._rank_context(page, "Which Nova model has the lowest latency?", 2000)
print("  best_line:", ws._LAST_BEST)
print("  rarest question words:", ws._LAST_RARE)
