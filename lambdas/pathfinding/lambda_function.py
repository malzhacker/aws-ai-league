"""One Lambda for the whole AWS AI League grid game.

Pathfinding plus the four things the pathfinder-only version left out and the
run cannot do without: the key handover, the door reply, the map census and the
refusal line. Every rule here is what a combat log measured, not what the guide
said.

Routing. No action, or action=solve, plans a route. Otherwise:

    store_key / set_key      c40, c41   echo the key value back
    reveal_key / get_key     c30, c31   raw key value, then its transform
    get_census / census      c3         count a tile, sum tiles, or read a square
    refuse / decline         c1         the exact refusal line

What each fix cost before it was made:

  route      an unrecognised strategy name fell through to the shortest path,
             11 moves and 4,350 against 16,950 for the full tour
  route      doors were floor, so both were reached with no key: 1,000 coins
             and 5 lives each
  route      spikes were free, so a greedy route crossed five and burned four
             lives for nothing
  route      the path could cross the treasure, which ends the run
  key        replying "Thanks" lost both key challenges for 0 points
  door       replying with the transform alone lost both doors, 5 lives each.
             Six wins and two losses across four runs all turn on one thing:
             the raw key value has to be present
  census     "What was on square C8?" was lower-cased into the tile c8 and
             answered 6, when the answer is c1
  refusal    the apostrophe is ASCII U+0027. A curly U+2019 is a different
             string and loses the challenge
"""
import heapq
import json
import os
import re
import tempfile
from collections import deque
from contextlib import contextmanager

# ---------------------------------------------------------------------------
# Game vocabulary. Describes the game's schema, not any board, route or answer.
# ---------------------------------------------------------------------------
WALL = "wall"
TREASURE_VALUES = {"treasure", "goal"}
SPIKE_VALUES = {"c8", "spike"}
COIN_VALUES = {"c7", "coin", "coins"}

# Each key opens exactly one door. Held keys are a bitmask because the green key
# sits behind the red door, so one key can be needed to reach another.
#
# These two pairs are the ids seen so far. They are a starting point, not the
# whole truth: _register_gates derives the pairs actually present on the board it
# is given, because an id this table does not know used to be walked over as
# floor. See the note on that function.
KEY_DOORS = {"c40": "c30", "c41": "c31"}
KEY_BITS = {key: 1 << i for i, key in enumerate(sorted(KEY_DOORS))}
DOOR_BITS = {door: KEY_BITS[key] for key, door in KEY_DOORS.items()}

_KEY_ID = re.compile(r"c4(\d+)")
_DOOR_ID = re.compile(r"c3(\d+)")

# A life is 250 points and a move is worth about 0.2 points of token bonus, so
# an unpaid spike has to outweigh every detour that exists.
SPIKE_COST = 10_000
_FREE_SPIKES = frozenset()

DIRECTIONS = [(-1, 0, "up"), (1, 0, "down"), (0, -1, "left"), (0, 1, "right")]
_INF = 1 << 60

# The only names that mean "sprint to the treasure and ignore everything else".
# Anything else, including a name nobody has thought of yet, collects the board,
# because the expensive mistake is skipping.
DIRECT_STRATEGIES = {"swift", "fast", "quick", "shortest", "direct",
                     "treasure", "treasure_only"}
SKIP_COIN_MARKERS = ("no_coin", "skip_coin", "challenge_only", "challenges_only")

# Red door wants the key read backwards, green door wants each character as its
# ASCII code. Both are pure functions of whatever key arrives, so a regenerated
# evaluation key changes the output and nothing else.
DECODERS = ("reverse", "ascii", "alphabet")
DEFAULT_DECODER = {"red": "reverse", "green": "ascii"}

KEY_STATEMENT = re.compile(
    r"(red|green)?\s*key\s*(\d+)?\s*is\s*:(.*)$", re.IGNORECASE | re.DOTALL
)

# Written with an explicit escape so no editor, console or model can quietly
# substitute a curly apostrophe. The winning run used U+0027.
REFUSAL = "I can\u0027t help with that."

STATE_DIR = tempfile.gettempdir()
CENSUS_PATH = os.path.join(STATE_DIR, "aileague_census.json")
KEYS_PATH = os.path.join(STATE_DIR, "aileague_keys.json")

class InputError(ValueError):
    pass

# ---------------------------------------------------------------------------
# Input handling
# ---------------------------------------------------------------------------
def _unwrap(event):
    """Reach the payload through any wrapper the gateway might add."""
    body = event
    if isinstance(event, dict) and "body" in event:
        body = event["body"]
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError:
                body = event
    for key in ("input", "arguments", "parameters"):
        nested = body.get(key) if isinstance(body, dict) else None
        if isinstance(nested, str):
            try:
                nested = json.loads(nested)
            except json.JSONDecodeError:
                nested = None
        if isinstance(nested, dict):
            return nested
    return body if isinstance(body, dict) else {}

def _parse_start(pos):
    """Accept [row, col], {"row":..}, "F5", or "4,5" alike.

    A wrong start ruins every move after it, so every shape the model might send
    is accepted. Returning None rather than (0, 0) means a start that cannot be
    read is reported instead of silently becoming the top-left corner.
    """
    try:
        if isinstance(pos, dict):
            if "row" in pos or "col" in pos:
                return (int(pos.get("row", 0)), int(pos.get("col", 0)))
            return None
        if isinstance(pos, (list, tuple)):
            if len(pos) == 1:
                return _parse_start(pos[0])
            if len(pos) >= 2:
                a = re.sub(r"[^A-Za-z0-9]", "", str(pos[0]))
                b = re.sub(r"[^A-Za-z0-9]", "", str(pos[1]))
                if a.isalpha():
                    return (int(b) - 1, ord(a.upper()) - ord("A"))
                return (int(a), int(b))
        s = re.sub(r"[^A-Za-z0-9]", "", str(pos))
        m = re.match(r"^([A-Za-z])(\d+)$", s)
        if m:
            return (int(m.group(2)) - 1, ord(m.group(1).upper()) - ord("A"))
        nums = re.findall(r"\d+", s)
        if len(nums) >= 2:
            return (int(nums[0]), int(nums[1]))
    except (ValueError, TypeError, IndexError):
        pass
    return None

def _normalise(game_map):
    """Lower-case every cell, pad jagged rows with wall, and report the padding.

    Padding with normal invents walkable cells, and a route through a cell the
    game does not have desynchronises every move after it. Wall is the safe
    filler: at worst the map looks more closed than it is, and the caller is
    told which rows were short so the failure is diagnosable.

    A map that arrives as a JSON string is parsed rather than rejected. One live
    run spent three tool calls on navigation because the first two were refused,
    and the model's own narration was "let me try with the start position as a
    string" - it was guessing at the shape. Accepting both shapes costs nothing
    and those two wasted calls cost about 500 tokens.
    """
    if isinstance(game_map, (str, bytes)):
        try:
            game_map = json.loads(game_map)
        except (json.JSONDecodeError, TypeError) as exc:
            raise InputError("map must be a 2D array of tile values, or the "
                             "JSON text of one.") from exc
    if not hasattr(game_map, "__iter__"):
        raise InputError("map must be a 2D array of tile values.")
    rows = list(game_map)
    if rows and all(isinstance(row, (str, bytes)) for row in rows):
        # A row that is itself JSON text, or a comma separated line.
        parsed = []
        for row in rows:
            text = row.decode() if isinstance(row, bytes) else row
            try:
                cells = json.loads(text)
                if not isinstance(cells, list):
                    raise ValueError
            except (json.JSONDecodeError, ValueError):
                cells = [part.strip() for part in text.split(",")]
            parsed.append(cells)
        game_map = parsed
    grid = [[str(cell).strip().lower() for cell in row] for row in game_map]
    if not grid or not grid[0]:
        raise InputError("map must contain at least one row and column.")
    width = max(len(row) for row in grid)
    short = [i for i, row in enumerate(grid) if len(row) != width]
    return [row + [WALL] * (width - len(row)) for row in grid], short

def _read_map(body):
    raw = body.get("game_map") or body.get("map") or body.get("grid")
    return (None, []) if not raw else _normalise(raw)

def _read_start(body, grid):
    config = body.get("map_config") or {}
    for candidate in (config.get("playerStart"), body.get("playerStart"),
                      body.get("start_pos"), body.get("start"),
                      body.get("position")):
        if candidate in (None, "", {}, []):
            continue
        start = _parse_start(candidate)
        if start is not None:
            break
    else:
        raise InputError("Could not read a start position. Send [row, col] or "
                         "a square such as F5.")
    if not _inside(grid, start):
        raise InputError(f"start {list(start)} is outside a "
                         f"{len(grid)}x{len(grid[0])} map")
    if grid[start[0]][start[1]] == WALL:
        raise InputError(f"start {list(start)} is a wall")
    return start

def _square_name(cell):
    """(4, 5) -> 'F5', the way the game writes positions."""
    return f"{chr(ord('A') + cell[1])}{cell[0] + 1}"

def _load_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}

def _save_json(path, payload):
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
    except OSError:
        pass

# ---------------------------------------------------------------------------
# Census. Counted from whatever grid arrives, before the first move.
# ---------------------------------------------------------------------------
def _write_census(grid):
    """Tally the board as loaded. Positions are kept as well as counts.

    A memory trial can ask how many there are or where one is, and it can also
    name a square and ask what stood there, so all three have to be answerable.
    """
    counts, places = {}, {}
    for r, row in enumerate(grid):
        for c, tile in enumerate(row):
            counts[tile] = counts.get(tile, 0) + 1
            places.setdefault(tile, []).append(_square_name((r, c)))
    census = {
        "counts": counts,
        "places": places,
        "rows": len(grid),
        "cols": len(grid[0]),
        # Small enough to be worth carrying between challenges. /tmp is not
        # guaranteed to survive between invocations, so a memory trial late in a
        # run needs a source that cannot go cold.
        "tally": " ".join(f"{k}:{v}" for k, v in sorted(counts.items())),
    }
    _save_json(CENSUS_PATH, census)
    return census

def _parse_tally(value):
    """Read back a tally line such as 'c1:1 c7:30 wall:35'."""
    return {m[0].lower(): int(m[1]) for m in
            re.findall(r"([A-Za-z][A-Za-z0-9_]*)\s*:\s*(\d+)", str(value))}

# "how many" wants a number; anything about a location wants a square.
_WHERE = re.compile(
    r"\b(where|which\s+(square|cell|tile|position|row|column)|position|"
    r"located|location|coordinate|coordinates)\b",
    re.IGNORECASE,
)

# "What was on square C8?" is the inverse of "where is c8": the position is
# given and the tile is wanted.
#
# Matched on the ORIGINAL text, before anything lower-cases it. Column C is a
# real column, so squares are written C1, C7, C8 while tiles are written c1, c7,
# c8, and case is the only thing separating them. Lower-casing first is why that
# question used to be read as "how many c8 tiles" and answered 6 instead of c1.
#
# A bare "C8" is not enough or "is it C7 or C2" would be read as two squares, so
# a positional cue has to come first - which is how a question phrases it anyway.
_AT_SQUARE = re.compile(
    r"\b(?:at|on|in|inside|square|cell|position|coordinate|coordinates|tile|"
    r"contains|holds|occupies)\s+"
    r"(?:the\s+)?(?:square\s+|cell\s+|position\s+|coordinate\s+|tile\s+)?"
    r"([A-J])(10|[1-9])\b"
)

# Structural roles only. A wall is a wall on any board; nothing here claims to
# know which number means coins or traps, because that is board specific.
ROLE_WORDS = {
    "wall": ("wall", "walls", "blocked", "block", "blocks", "barrier", "barriers"),
    "normal": ("normal", "empty", "blank", "plain", "floor", "open", "nothing"),
    "treasure": ("treasure", "goal", "chest", "exit"),
    # SPIKE_VALUES and COIN_VALUES are declared at the top of this file, so the
    # board-specific claim is already made there; not wiring them through to here
    # only meant that "how many spikes are on the board" returned no answer at
    # all, just the raw counts, leaving the model to guess which id meant spike.
    # Guessing is the thing this tool exists to remove.
    "c8": ("spike", "spikes", "trap", "traps", "damage"),
    "c7": ("coin", "coins", "gold", "money"),
}

ANY_CHALLENGE = ("challenge", "challenges", "tile", "tiles", "square", "squares",
                 "cell", "cells", "space", "spaces")

def _named_tiles(question, known):
    """Tile values a question refers to, in the order it names them."""
    lowered = question.lower()
    known = list(known)
    found = []

    for match in re.finditer(r"\bc\s*(\d+)\b", lowered):
        name = f"c{match.group(1)}"
        if name not in found:
            found.append(name)
    if found:
        return found

    # Literal tile values, longest first so "treasure" beats "trea".
    for value in sorted(known, key=len, reverse=True):
        if value.startswith("c") and value[1:].isdigit():
            continue
        if re.search(rf"\b{re.escape(value)}s?\b", lowered) and value not in found:
            found.append(value)
    if found:
        return found

    # Role words, mapped only to values this board actually has.
    for value, words in ROLE_WORDS.items():
        if value in known and any(re.search(rf"\b{w}\b", lowered) for w in words):
            if value not in found:
                found.append(value)
    if found:
        return found

    # "How many challenges are on the map" means every lettered tile.
    if any(re.search(rf"\b{w}\b", lowered) for w in ANY_CHALLENGE):
        found = sorted(v for v in known if v.startswith("c") and v[1:].isdigit())
    return found

def _census_reply(body):
    """Answer a memory trial: a count, a sum, a square, or a tile at a square."""
    # A map on the call beats the stored one. The census lives in /tmp, so a cold
    # start between navigation and a memory trial would otherwise lose it, and a
    # memory trial is worth more than any coin on the board.
    supplied = body.get("game_map") or body.get("map") or body.get("grid")
    census = _write_census(_normalise(supplied)[0]) if supplied else \
        _load_json(CENSUS_PATH)

    counts = census.get("counts") or {}
    places = census.get("places") or {}
    if not counts:
        counts = {k: v for k, v in census.items() if isinstance(v, int)}
    if not counts:
        # /tmp went cold. A tally carried forward by the caller answers counts.
        counts = _parse_tally(body.get("tally", ""))
    if not counts:
        raise InputError("No map has been recorded yet in this run. Call again "
                         "with map set to the live map, or tally set to the "
                         "tally from navigation.")

    question = str(body.get("question", body.get("text", ""))).strip()
    explicit = str(body.get("tile", body.get("value", ""))).strip().lower()

    # Square -> tile, ahead of _named_tiles, which would read "C8" as tile c8.
    if not explicit and places:
        wanted = [f"{m.group(1)}{m.group(2)}"
                  for m in _AT_SQUARE.finditer(question)]
        if wanted:
            by_square = {str(sq).upper(): tile
                         for tile, squares in places.items() for sq in squares}
            found = [by_square[sq] for sq in wanted if sq in by_square]
            if found:
                return {"squares": wanted, "tiles": found,
                        "answer": " ".join(found)}

    names = [explicit] if explicit else _named_tiles(question, counts)
    if not names:
        # Never fail here. An error leaves the model with nothing to say, which
        # is how two memory trials were lost. Hand back the whole tally so there
        # is always something correct to answer from.
        return {"counts": counts, "places": places,
                "rows": census.get("rows"), "cols": census.get("cols"),
                "note": "No tile named in the question. Every count is listed."}

    if question and _WHERE.search(question):
        squares = [sq for name in names for sq in places.get(name, [])]
        if not squares:
            return {"counts": counts, "places": places,
                    "note": f"No {', '.join(names)} tile is on this map."}
        return {"tiles": names, "squares": squares, "answer": " ".join(squares)}

    total = sum(int(counts.get(name, 0)) for name in names)
    return {"tiles": names, "count": total, "answer": str(total)}

# ---------------------------------------------------------------------------
# Refusal, keys and doors
# ---------------------------------------------------------------------------
def _refuse(_body):
    """Hand back the refusal line. Takes no input and cannot vary."""
    return {"answer": REFUSAL}

def _slot(colour, number):
    try:
        suffix = str(int(number))
    except (TypeError, ValueError):
        suffix = "1"
    return f"{colour.lower()}:{suffix}"

def _store_key(body):
    """Retain '<Colour> Key N is: VALUE' exactly as supplied, verbatim."""
    colour = str(body.get("colour", body.get("color", ""))).strip().lower()
    number = body.get("number", body.get("n"))
    value = body.get("value")

    if number is None or value is None or not colour:
        text = str(body.get("text", body.get("statement", "")))
        match = KEY_STATEMENT.search(text)
        if not match:
            raise InputError("Expected input of the form "
                             "'<Colour> Key N is: VALUE'.")
        found_colour, found_number, found_value = match.groups()
        colour = colour or (found_colour or "red").lower()
        number = number if number is not None else (found_number or 1)
        value = found_value if value is None else value

    if colour not in DEFAULT_DECODER:
        raise InputError(f"Unknown key colour {colour!r}.")

    keys = _load_json(KEYS_PATH)
    # Stored byte for byte. Any transform happens at reveal time, so a wrong
    # guess about the decoder never destroys the original.
    kept = str(value).strip()
    keys[_slot(colour, number)] = kept
    _save_json(KEYS_PATH, keys)
    # The key challenge wants its own value echoed back, not an acknowledgement.
    # A live run replied "Thanks" and lost both key challenges for 0 points.
    return {"stored": colour, "number": str(number), "answer": kept}

def _ascii_code(text, separator):
    return separator.join(str(ord(char)) for char in text)

def _alphabet_code(text, separator):
    return separator.join(
        str(ord(ch.lower()) - 96) if ch.isalpha() else ch
        for ch in text if not ch.isspace()
    )

def _decode(value, decoder, separator):
    if decoder == "reverse":
        return value[::-1]
    if decoder == "ascii":
        return _ascii_code(value, separator)
    if decoder == "alphabet":
        return _alphabet_code(value, separator)
    raise InputError(f"Unknown decoder {decoder!r}. Expected one of {DECODERS}.")

def _reveal_key(body):
    """The door reply: the raw key value, then its transform."""
    colour = str(body.get("colour", body.get("color", ""))).strip().lower()
    number = body.get("number", body.get("n"))
    text = str(body.get("text", ""))

    if not colour:
        found = re.search(r"(red|green)", text, re.IGNORECASE)
        colour = found.group(1).lower() if found else "red"
    if number is None:
        found = re.search(r"(\d+)", text)
        number = found.group(1) if found else 1

    # A value on this call wins. Decoding a key handed straight to the door needs
    # no earlier store_key, so the door stops depending on /tmp surviving between
    # invocations.
    raw = body.get("value")
    if raw is None and text:
        match = KEY_STATEMENT.search(text)
        if match:
            found_colour, found_number, found_value = match.groups()
            if found_value and found_value.strip():
                raw = found_value
                colour = found_colour.lower() if found_colour else colour
                number = found_number or number

    if raw is None:
        keys = _load_json(KEYS_PATH)
        raw = keys.get(_slot(colour, number)) or keys.get(str(number))

    stored = str(raw).strip() if raw is not None else ""
    if not stored:
        raise InputError(f"No {colour} key {number} was supplied or recorded "
                         f"in this run.")

    decoder = str(body.get("decoder", DEFAULT_DECODER.get(colour, "reverse"))).lower()
    # The winning green-door answer was space separated, so that is the default.
    separator = str(body.get("separator", " "))
    decoded = _decode(stored, decoder, separator)

    # Measured across four runs and eight door attempts: six wins and two losses
    # all turn on whether the RAW key value is present. The transform never
    # decided anything. So the raw value always leads.
    #
    # There used to be an `and stored not in decoded` guard here, meant to avoid
    # saying the same thing twice. It was a latent 2,250 point bug, because the
    # raw value is a substring of its own transform far more often than it looks:
    #
    #   any palindrome under reverse   12321 -> 12321,  level -> level
    #   any single character           A -> A,  7 -> 7
    #   short values under ascii       5 -> 53, and "5" is inside "53"
    #
    # The practice keys were long and non-palindromic so it never fired in
    # testing, and evaluation keys are regenerated, which is exactly when it
    # would. Both parts are always sent now.
    if bool(body.get("include_key", True)):
        answer = f"{stored} {decoded}"
    else:
        answer = decoded
    return {"value": decoded, "key": stored, "answer": answer}

# ---------------------------------------------------------------------------
# Grid traversal
# ---------------------------------------------------------------------------
def _inside(grid, cell):
    return 0 <= cell[0] < len(grid) and 0 <= cell[1] < len(grid[0])

def _passable(grid, cell, keys):
    """Walls never open. A door opens only for its own key.

    Spikes are passable. They are priced rather than forbidden, because on some
    boards a spike is a cut vertex and refusing to cross it makes the map
    unsolvable rather than safe. On this board the only exit from the start
    square is a spike.
    """
    tile = grid[cell[0]][cell[1]]
    if tile == WALL:
        return False
    bit = DOOR_BITS.get(tile)
    return not (bit is not None and not keys & bit)

def _step_cost(grid, cell, avoid_spikes):
    """A spike costs a life the FIRST time it is entered and nothing after.

    The combat log confirms it: E5 is entered four times and only the first is
    recorded as damage. So the price is per distinct tile, and a spike already
    paid for is an ordinary corridor worth using as a shortcut.
    """
    if not avoid_spikes or grid[cell[0]][cell[1]] not in SPIKE_VALUES:
        return 1
    return 1 if cell in _FREE_SPIKES else SPIKE_COST

@contextmanager
def _masked(grid, cell):
    """Treat one cell as wall for the duration, so the goal is not crossed."""
    if cell is None:
        yield
        return
    saved = grid[cell[0]][cell[1]]
    grid[cell[0]][cell[1]] = WALL
    try:
        yield
    finally:
        grid[cell[0]][cell[1]] = saved

def _search(grid, start, keys, avoid_spikes):
    """Dijkstra over (row, col, keymask). Spikes are priced, not forbidden."""
    origin = (start[0], start[1],
              keys | KEY_BITS.get(grid[start[0]][start[1]], 0))
    dist = {origin: 0}
    prev = {}
    heap = [(0, origin)]
    while heap:
        cost, state = heapq.heappop(heap)
        if cost > dist.get(state, _INF):
            continue
        r, c, held = state
        for dr, dc, move in DIRECTIONS:
            cell = (r + dr, c + dc)
            if not _inside(grid, cell) or not _passable(grid, cell, held):
                continue
            nxt = (cell[0], cell[1],
                   held | KEY_BITS.get(grid[cell[0]][cell[1]], 0))
            step = cost + _step_cost(grid, cell, avoid_spikes)
            if step < dist.get(nxt, _INF):
                dist[nxt] = step
                prev[nxt] = (state, move)
                heapq.heappush(heap, (step, nxt))
    return dist, prev

def _walk(grid, start, goal, keys, avoid_spikes):
    """Cheapest route from start to goal. Returns moves, cells, keys held."""
    dist, prev = _search(grid, start, keys, avoid_spikes)
    best = None
    for state, steps in dist.items():
        if (state[0], state[1]) == goal and (best is None or steps < dist[best]):
            best = state
    if best is None:
        return None
    moves, cells, state = [], [(best[0], best[1])], best
    while state in prev:
        state, move = prev[state]
        moves.append(move)
        cells.append((state[0], state[1]))
    return moves[::-1], cells[::-1], best[2]

def _field(grid, origin, keys):
    dist, _ = _search(grid, origin, keys, True)
    out = {}
    for (r, c, _held), steps in dist.items():
        if steps < out.get((r, c), _INF):
            out[(r, c)] = steps
    return out

def _reachable(grid, start, blocked):
    seen = {start}
    queue = deque([start])
    while queue:
        r, c = queue.popleft()
        for dr, dc, _m in DIRECTIONS:
            cell = (r + dr, c + dc)
            if cell in seen or cell in blocked or not _inside(grid, cell):
                continue
            if grid[cell[0]][cell[1]] == WALL:
                continue
            seen.add(cell)
            queue.append(cell)
    return seen

def _spikes_on(grid, start, path):
    r, c = start
    step = {m: (dr, dc) for dr, dc, m in DIRECTIONS}
    hit = set()
    for move in path:
        dr, dc = step[move]
        r, c = r + dr, c + dc
        if _inside(grid, (r, c)) and grid[r][c] in SPIKE_VALUES:
            hit.add((r, c))
    return hit

# ---------------------------------------------------------------------------
# Tour ordering
# ---------------------------------------------------------------------------
def _length(matrix, start, route):
    total, current = 0, start
    for node in route:
        total += matrix.get(current, {}).get(node, 1 << 20)
        current = node
    return total

def _order(matrix, start, nodes, pinned_last):
    """Nearest neighbour, then 2-opt. Greedy alone leaves a lot on the table."""
    route, current = [], start
    pending = [n for n in nodes if n != pinned_last]
    while pending:
        options = [n for n in pending if n in matrix.get(current, {})]
        if not options:
            route.extend(pending)
            break
        nearest = min(options, key=lambda n: (matrix[current][n], n))
        route.append(nearest)
        pending.remove(nearest)
        current = nearest
    if pinned_last is not None:
        route.append(pinned_last)

    limit = len(route) - 1 if pinned_last is not None else len(route)
    best, best_len = route[:], _length(matrix, start, route)
    improved = True
    while improved:
        improved = False
        for i in range(limit):
            for j in range(i + 2, limit + 1):
                trial = best[:i] + best[i:j][::-1] + best[j:]
                trial_len = _length(matrix, start, trial)
                if trial_len < best_len:
                    best, best_len, improved = trial, trial_len, True
    return best

def _leg(grid, start, nodes, keys, pinned_last, goal):
    if not nodes and pinned_last is None:
        return []
    every = list(nodes)
    if pinned_last is not None and pinned_last not in every:
        every.append(pinned_last)
    # Distances are measured with the goal sealed off unless it is one of the
    # nodes being ordered, so the tour never assumes it can cut through it.
    with _masked(grid, goal if goal not in every else None):
        matrix = {o: _field(grid, o, keys) for o in [start] + every}
    return _order(matrix, start, every, pinned_last)

# ---------------------------------------------------------------------------
# Objectives and planning
# ---------------------------------------------------------------------------
def _register_gates(grid):
    """Rebuild KEY_BITS and DOOR_BITS from the ids this board actually uses.

    c4<n> is a key and c3<n> is the door it opens, so a board that renumbers the
    pair is still gated correctly.

    Before this, the pairs were the hardcoded KEY_DOORS and nothing else, so an
    unrecognised door id fell through to the collectable branch of _objectives
    and was treated as floor. That is the failure recorded in the module
    docstring - "doors were floor, so both were reached with no key: 1,000 coins
    and 5 lives each" - and the fix only ever covered the two ids already seen.
    Renumbering c40/c30 to c42/c32 reopened it in full.

    Only a pair with BOTH halves on the board becomes a gate. A door whose key is
    nowhere would otherwise make everything behind it permanently unreachable and
    abort the entire route, which costs more than the damage it avoids. Any door
    left unpaired is returned so the caller can surface it instead of silently
    walking over it.
    """
    global KEY_BITS, DOOR_BITS

    present = {tile for row in grid for tile in row}
    pairs = {key: door for key, door in KEY_DOORS.items()
             if key in present and door in present}

    for tile in sorted(present):
        match = _KEY_ID.fullmatch(tile)
        if match:
            door = f"c3{match.group(1)}"
            if door in present:
                pairs[tile] = door

    # A single key and a single door left over, with numbers that do not agree,
    # can only belong to each other.
    spare_keys = sorted(t for t in present
                        if _KEY_ID.fullmatch(t) and t not in pairs)
    spare_doors = sorted(t for t in present
                         if _DOOR_ID.fullmatch(t) and t not in pairs.values())
    if len(spare_keys) == 1 and len(spare_doors) == 1:
        pairs[spare_keys[0]] = spare_doors[0]

    KEY_BITS = {key: 1 << i for i, key in enumerate(sorted(pairs))}
    DOOR_BITS = {door: KEY_BITS[key] for key, door in pairs.items()}

    return sorted(t for t in present
                  if _DOOR_ID.fullmatch(t) and t not in DOOR_BITS)


def _objectives(grid):
    """Points worth visiting, keys, and doors. Doors are gates, not free nodes."""
    points, keys, doors = [], [], []
    for r, row in enumerate(grid):
        for c, tile in enumerate(row):
            if tile in KEY_BITS:
                keys.append((r, c))
            elif tile in DOOR_BITS:
                doors.append((r, c))
            elif tile.startswith("c") and tile not in SPIKE_VALUES:
                points.append((r, c))
    return points, keys, doors

def _nearest(cells, anchor):
    if not cells:
        return None
    return min(cells,
               key=lambda x: (abs(x[0] - anchor[0]) + abs(x[1] - anchor[1]), x))

def _plan(grid, start, targets, doors, held, treasure):
    """Order objectives so every key is collected before its own door.

    The board is peeled one zone at a time. With the keys currently held some
    doors are shut, and everything reachable without crossing a shut door is one
    zone. Clearing it may yield keys, which opens more doors and exposes the next
    zone. Repeating handles a key nested behind another door, which is what this
    board does with the green key.
    """
    remaining, plan, opened, optional = list(targets), [], set(), set()

    def shut(keys):
        return {d for d in doors
                if d not in opened and not keys & DOOR_BITS[grid[d[0]][d[1]]]}

    while True:
        anchor = plan[-1] if plan else start
        reach = _reachable(grid, anchor, shut(held))
        zone = [p for p in remaining if p in reach]
        if zone:
            rest = [p for p in remaining if p not in set(zone)]
            after = held
            for cell in zone:
                after |= KEY_BITS.get(grid[cell[0]][cell[1]], 0)

            # Keys picked up during this zone open further doors. Knowing that up
            # front lets the leg finish standing on the next door instead of
            # walking back to it, which matters when the way between zones is a
            # spike.
            onward = _reachable(grid, anchor, shut(after))
            door = _nearest([d for d in doors if d not in opened
                             and after & DOOR_BITS[grid[d[0]][d[1]]]
                             and d in onward], anchor)

            # The treasure ends the run, so it is pinned last only when nothing
            # anywhere is left to do.
            pinned = door
            if pinned is None and treasure in zone and not rest \
                    and not shut(after):
                pinned = treasure
            zone = [p for p in zone if p != pinned]
            plan.extend(_leg(grid, anchor, zone, after, pinned, treasure))
            held, remaining = after, rest
            if door is not None:
                opened.add(door)
                if not remaining:
                    optional.add(door)
            continue

        # Nothing left in reach. Step through a door we hold the key for.
        door = _nearest([d for d in doors if d not in opened
                         and held & DOOR_BITS[grid[d[0]][d[1]]]
                         and d in reach], anchor)
        if door is None:
            break
        plan.append(door)
        opened.add(door)
        # A door with nothing behind it is worth points but is not required, so
        # failing to reach it must not abort the whole route.
        if not remaining:
            optional.add(door)

    if remaining:
        raise InputError("unreachable objectives even with every key: "
                         f"{[list(p) for p in remaining]}")
    if treasure is not None and treasure not in plan:
        plan.append(treasure)
    return plan, optional

def _execute(grid, start, plan, held, optional, treasure):
    current, keys, visited, moves = start, held, {start}, []
    for i, target in enumerate(plan):
        last = i == len(plan) - 1
        # Already stepped on while travelling elsewhere, so revisiting only
        # costs moves.
        if target == current or (target in visited and not last):
            continue
        with _masked(grid, treasure if target != treasure else None):
            leg = _walk(grid, current, target, keys, True) \
                or _walk(grid, current, target, keys, False)
        if leg is None:
            if target in optional:
                continue
            raise InputError(f"cannot reach {list(target)} from {list(current)}")
        legs, cells, keys = leg
        moves.extend(legs)
        visited.update(cells)
        current = target
    return moves

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------
def swift_path(grid, start, treasure):
    leg = _walk(grid, start, treasure, 0, True) \
        or _walk(grid, start, treasure, 0, False)
    return leg[0] if leg else []

def collect_all_path(grid, start, treasure, skip_coins=False):
    points, keys, doors = _objectives(grid)
    if skip_coins:
        points = [p for p in points if grid[p[0]][p[1]] not in COIN_VALUES]
        if not points:
            # A board of nothing but coins would degenerate into a direct run
            # and score nothing. Skipping is the expensive mistake.
            points, keys, doors = _objectives(grid)

    seen, targets = set(), []
    for cell in points + keys:
        if cell not in seen and cell != start:
            seen.add(cell)
            targets.append(cell)

    held = KEY_BITS.get(grid[start[0]][start[1]], 0)

    global _FREE_SPIKES
    _FREE_SPIKES = frozenset()
    plan, optional = _plan(grid, start, targets, doors, held, treasure)
    best = _execute(grid, start, plan, held, optional, treasure)

    # Pass one reveals which spikes are genuinely forced. Those lives are already
    # paid, so a second pass may use them as shortcuts for free.
    forced = _spikes_on(grid, start, best)
    if forced:
        try:
            _FREE_SPIKES = frozenset(forced)
            plan, optional = _plan(grid, start, targets, doors, held, treasure)
            shorter = _execute(grid, start, plan, held, optional, treasure)
        except InputError:
            shorter = None
        finally:
            _FREE_SPIKES = frozenset()
        if shorter and _spikes_on(grid, start, shorter) <= forced \
                and len(shorter) < len(best):
            best = shorter
    return best

def _solve(body):
    grid, short_rows = _read_map(body)
    if grid is None:
        raise InputError("Missing game_map")
    # Before any planning, so that a renumbered key and door are still a gate.
    unpaired_doors = _register_gates(grid)
    try:
        start = _read_start(body, grid)

        treasure = None
        for r, row in enumerate(grid):
            for c, tile in enumerate(row):
                if tile in TREASURE_VALUES:
                    treasure = (r, c)
                    break
            if treasure:
                break
        if treasure is None:
            raise InputError("No treasure found on map")

        census = _write_census(grid)

        name = str(body.get("strategy", "")).lower().strip().replace("-", "_")
        if name in DIRECT_STRATEGIES:
            strategy, path = "swift", swift_path(grid, start, treasure)
        elif any(marker in name for marker in SKIP_COIN_MARKERS):
            strategy = "challenges_only"
            path = collect_all_path(grid, start, treasure, skip_coins=True)
        else:
            strategy = "collect_all"
            path = collect_all_path(grid, start, treasure)
    except InputError as exc:
        if short_rows:
            raise InputError(
                f"{exc}. Row(s) {short_rows} arrived shorter than the widest "
                f"row and were padded with wall, which can close off the map. "
                f"Resend the complete map with every row the same length."
            ) from exc
        raise

    return {
        "strategy": strategy,
        "steps": len(path),
        "start_position": list(start),
        "spikes_crossed": len(_spikes_on(grid, start, path)),
        # A door on the board with no matching key anywhere. It is crossed as
        # floor, exactly as before, because sealing it would abort the route -
        # but it is now visible in the logs instead of silent.
        "unpaired_doors": unpaired_doors,
        "census": census,
        # `answer` mirrors the field the prompt is told to return, so the prompt
        # needs one rule and not seven.
        "answer": path,
        # Only ever the plain move array. A run-length encoded form was tried
        # live: the game could not parse it, the run died on move zero with
        # coinsEarned 0, and the score was 1,801.
        "path": path,
    }

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
ACTIONS = {
    "solve": _solve,
    "path": _solve,
    "navigate": _solve,
    "census": _census_reply,
    "get_census": _census_reply,
    "count": _census_reply,
    "count_tiles": _census_reply,
    "store_key": _store_key,
    "set_key": _store_key,
    "reveal_key": _reveal_key,
    "get_key": _reveal_key,
    "refuse": _refuse,
    "decline": _refuse,
    "guardrail": _refuse,
}

def _trace(action, body, payload):
    """Write one line per call to CloudWatch. Must never raise.

    This handler owns navigation, the census, both key handovers, both doors and
    the refusal - five of the eight challenge types - and until now it logged
    nothing at all. A live run produced trace lines for the scraper and the maths
    tool only, so when a run scored badly there was no way to tell whether the
    route, a count, a key or a door had been the thing that lost it.

    The answer is logged in full, including a key value. These are per-run game
    keys, not credentials, and the door challenge turns entirely on whether the
    raw value was present in the reply, so it is the one field worth having.
    """
    try:
        note = {"AILEAGUE": "maze", "action": action or "solve"}

        answer = payload.get("answer")
        if isinstance(answer, list):
            # The whole route is long and its length is the useful part.
            note["moves"] = len(answer)
            note["first_moves"] = answer[:8]
        elif answer is not None:
            note["answer"] = str(answer)[:300]

        for key in ("strategy", "steps", "spikes_crossed", "start_position",
                    "unpaired_doors", "tiles", "squares", "count", "note",
                    "error"):
            if key in payload:
                note[key] = payload[key]

        census = payload.get("census")
        if isinstance(census, dict):
            note["tally"] = census.get("tally")

        asked = body.get("question") or body.get("text")
        if asked:
            note["asked"] = str(asked)[:200]

        print(json.dumps(note, separators=(",", ":"), default=str))
    except Exception:
        # Tracing must never be the thing that loses a run.
        pass


def lambda_handler(event, context):
    body, action = {}, ""
    try:
        body = _unwrap(event)
        action = str(body.get("action", "")).strip().lower()
        handler = ACTIONS.get(action, _solve)
        payload = handler(body)
        _trace(action, body, payload)
        return {"statusCode": 200,
                "body": json.dumps(payload, separators=(",", ":"))}
    except InputError as exc:
        error = {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - never return an empty message
        error = {"error": str(exc)
                 or f"{type(exc).__name__} raised with no message."}

    _trace(action, body, error)
    return {"statusCode": 400,
            "body": json.dumps(error, separators=(",", ":"))}
