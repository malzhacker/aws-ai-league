# Review of the three lambdas and the system prompt

Every claim below was produced by running `tests/examine.py`, not by reading
alone. The test id in brackets is where the evidence is.

## Severity 1 — costing points now

### 1. The prompt reads `response.answer`; pathfinding never exposes it

`pathfinding.lambda_handler` always returns:

```python
{"statusCode": 200, "body": json.dumps(payload)}
```

`mathsolver` and `webscraper` return the payload **directly** and only wrap it
when the event carries `requestContext` or `httpMethod`. So `response.answer`
resolves for MathSolve and does not resolve for Pathfinding — there it is
`json.loads(response.body).answer`.

The prompt states, once, for all tool rules: *"Every rule that names a tool
returns response.answer and nothing else."* That is true for one of three tools.

**Fix:** give pathfinding the same `_response(payload, event)` helper the other
two use, so all three agree.

### 2. Key and door ids are hardcoded

```python
KEY_DOORS = {"c40": "c30", "c41": "c31"}
```

Anything else that starts with `c` becomes an ordinary collectable point. So an
unrecognised door id is treated as **floor**.

Evidence [T2]: the same board with `c40`→`c42` and `c30`→`c32` still plans 38
moves and walks straight onto `c32` with no key held. That is precisely the
failure the module docstring records as *"doors were floor, so both were reached
with no key: 1,000 coins and 5 lives each."* The protection only covers the two
ids seen so far.

**Fix:** derive the gate structurally — `c3x` is a door, `c4x` is a key, pair on
the trailing digit — and keep the explicit dict as an override.

### 3. `What is 15% of 200?` answers `15`

Evidence [T8]. The sanitiser keeps `%`, and `_safe_eval` maps `ast.Mod` to
modulo, so `15 % 200` evaluates to 15. No error, no warning. By the file's own
standard this is the worst possible output: *"A wrong number that looks right is
the worst thing this tool can produce, because nothing downstream can tell."*

**Fix:** in `_normalise_math_text`, rewrite `N% of M` to `N*M/100` before the
character sanitiser runs, and treat a surviving bare `%` as unsupported unless
the text actually said `mod`.

### 4. `Is 97 prime?` answers `1`

Evidence [T8]. `_solve_question` returns `int(_is_prime(...))`. The prompt
returns `response.answer` verbatim, so the agent replies `1` to a yes/no
question.

**Fix:** return `"Yes"` / `"No"` for the primality branch.

## Severity 2 — the tool goes quiet when it should answer

### 5. The census cannot name coins, spikes or traps

Evidence [T4]: `How many spikes are on the board?` returns no `answer` field at
all, just the raw `counts` dict. `SPIKE_VALUES` and `COIN_VALUES` are defined at
the top of the file but never reach `ROLE_WORDS`, which only knows `wall`,
`normal` and `treasure`.

The prompt has a fallback (*"If the reply carries counts instead of an answer,
read from those counts"*), but that hands the model a dict and asks it to guess
which tile id means "spike" — exactly the guessing the tool exists to prevent.

**Fix:** add `"c8": ("spike", "spikes", "trap", "traps")` and
`"c7": ("coin", "coins", "gold")` to `ROLE_WORDS`; the existing
`if value in known` check already keeps it board-specific.

### 6. "How many challenges" counts coins, spikes, keys and doors

Evidence [T4]: `18` on a board holding 13 coins, 1 spike, 2 keys, 2 doors and no
challenge tiles at all. `ANY_CHALLENGE` sweeps every `c`-prefixed value.

Decide deliberately whether the game means "every lettered tile" or "the c1–c5
challenge tiles". Right now it is the former by accident.

### 7. `Blue Key 1 is: X7QP2` is silently filed as the **red** key

Evidence [T5]: status 200, echoes `X7QP2` correctly, so the key challenge passes.
But `KEY_STATEMENT` has `(red|green)?` optional, so an unknown colour matches
from `Key` onward, `found_colour` is `None`, and `colour` falls back to `"red"`.
A later red door then reveals the blue key's value.

The `if colour not in DEFAULT_DECODER` guard never fires for text input, because
the fallback has already overwritten the colour.

### 8. A missing colon is a 400

Evidence [T5]: `Red Key 1 is X7QP2` → `400 Expected input of the form '<Colour>
Key N is: VALUE'.` One punctuation change and the challenge is lost. Make the
colon optional: `is\s*:?\s*`.

### 9. An out-of-range square silently becomes a tile count

Evidence [T4]: `What was on square C8?` on a 6-row board answered `1` — the count
of tile `c8`. `_AT_SQUARE` matched, found no such square, and fell through to
`_named_tiles`, which is the exact behaviour the docstring says was fixed
("answered 6, when the answer is c1").

On the live 10×10 board C8 exists, so this is latent rather than active. But
`_AT_SQUARE` is capped at `[A-J]` and rows `1–10`, so any larger board reopens
it. Make a matched-but-unknown square an explicit "not on this board" instead of
a fall-through.

## Severity 3 — diagnostics and hygiene

### 10. `webscraper` logs the previous request's `best_line` on failure

`_LAST_BEST` and `_LAST_RARE` are module globals set inside `_rank_context`. If
`_solve` raises before ranking (bad URL, HTTP error, wrong content type),
`_trace` still prints whatever the last successful call left there. Since these
logs are the only visibility into the run, that is actively misleading. Reset
both at the top of `lambda_handler`.

### 11. Prompt rule 4 contradicts the prompt's own rule ordering

`APPLY THE FIRST RULE THAT MATCHES` plus rule 4 firing on "how many" would route
*"How many primes are below 100?"* to the census. The last line of rule 4 patches
it in prose, but a rule that contradicts its own ordering statement is a coin
flip. Make rule 4 require a board reference ("on this map", "on the board", "a
tile", "a square"), not just "how many".

### 12. `_refuse` exists and the prompt never calls it

`REFUSAL` is built with an explicit `\u0027` so the apostrophe cannot drift; the
docstring says a curly `U+2019` loses the challenge. Yet rule 7 asks the model to
type the line itself, which is the one path where drift can happen. Routing
`challengeId == c1` to `action=refuse` costs one tool call and removes the risk.
Verified [T7]: the tool returns `U+0027`.

### 13. Small things

- `mathsolver._integer` is dead code — defined at line 45, never called.
- No `sqrt`, and no "sum of the first N integers" [T8]. Both fail loudly rather
  than wrongly, which is the right default, but both are a few lines to add.
- `_validate_public_url` resolves the hostname, then `urllib` resolves it again
  when connecting — a DNS rebind between the two defeats the SSRF check.
- `_download` enforces `MAX_DOWNLOAD_BYTES` on the compressed body, then
  gunzips, so a compression bomb can exceed the cap in memory.

## What is working

Verified [T1] on a board where the green key sits behind the red door: 38 moves,
**0 lives lost**, every key collected before its own door, treasure entered as
the final move, and the one spike correctly left uncollected. The zone-peeling
plan in `_plan` handles the nested key properly.

Verified [T6]: the door reply always carries both parts, including the three
cases the comment warns about — palindrome (`12321 12321`), single character
(`7 7`) and short ascii (`5 53`). Removing the old `stored not in decoded` guard
was correct.

Verified [T8]: `500th Fibonacci, last 10 digits` → `2521294125`, which is right.
12th Bell → `4213597`, right. `100! mod 1e9+7`, `2**100 mod 1e9+7`, `8 choose 3`
and `primes below 100` all correct.

Verified [T9]: the rare-word weighting picks the sentence that answers the
question over the boilerplate that repeats the product name most often.
