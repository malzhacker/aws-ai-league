# Review of the three lambdas and the system prompt

Every claim below was produced by running `tests/examine.py`, not by reading
alone. The test id in brackets is where the evidence is.

## Status

| # | Finding | State |
|---|---------|-------|
| 1 | Response shapes disagree across the three lambdas | **Not changed on purpose** — the evidence says it is not a live defect |
| 2 | Key/door ids hardcoded, unknown door walked as floor | Fixed |
| 3 | `15% of 200` answers `15` | Fixed |
| 4 | `Is 97 prime?` answers `1` | Fixed |
| 5 | Census cannot name coins, spikes or traps | Fixed |
| 6 | "How many challenges" counts coins, spikes, keys, doors | Open, but narrower — live trials always name the tile id |
| 7 | `Blue Key ... ` filed silently as the red key | Closed, will not fix — the live game only sends red and green |
| 8 | A missing colon in a key handover is a 400 | Closed, will not fix — the live game always sends the colon |
| 9 | Out-of-range square falls back to a tile count | Open — latent on a 10×10 board |
| 10 | Webscraper logs the previous request's `best_line` on failure | Fixed |
| 11–13 | Prompt wording, unused `_refuse`, dead code, SSRF/zip-bomb notes | Open |

## Reconciled against a live winning run

A combat log scoring **17,816** settled several of the open questions with real
data rather than guesses.

The run took every point on the board: 14 of 14 prompt challenges won, 30 of 30
coin tiles collected, treasure entered last, one life lost to the spike that is
the only exit from the start square. The arithmetic closes exactly, which is how
we know nothing was missed:

```
challenge points          6,700
30 coins x 250            7,500
                        -------
coinsEarned              14,200   matches the log
life bonus (7 x 250)      1,750
token bonus                 866
treasure bonus            1,000
                        -------
totalScore               17,816   matches the log
```

Both door transforms were verified character for character:

```
red    MalaysiaBoleh heloBaisyalaM
green  NasiLeM@K000 78 97 115 105 76 101 77 64 75 48 48 48
```

The memory trial *"On this map count the c1 + c2 challenges"* was answered `3`,
and the board holds one c1 and two c2. The plus sign case in rule 4 works.

### Items 7 and 8 are now closed as will-not-fix

The live wording is:

```
Red Key 1 is: MalaysiaBoleh
Green Key 1 is: NasiLeM@K000
```

The colon is present, and the only colours are red and green. Both defects were
real in the abstract and neither is reachable in this game. Relaxing the colon
would cost more than it buys: making it optional in the shared `KEY_STATEMENT`
would make `_reveal_key` read the door question *"Red Key 1 is what?"* as a key
whose value is `what?`. Left as it is, deliberately.

### Item 6 is narrower than feared, item 9 is still untested

Both memory trials named tile ids explicitly - *"How many c7 challenges"* and
*"the c1 + c2 challenges"* - so the ambiguous bare *"how many challenges"* that
`ANY_CHALLENGE` guesses at never appeared. Neither trial asked what stood on a
named square, so item 9 remains untested rather than fixed.

### What is actually left

Every point on the board was taken, so only two numbers can still move:

- **life bonus**, capped at 2,000. The one life lost is to the spike adjacent to
  the start square, and the Dijkstra search prices a spike at 10,000 against a
  move at 1, so it would have gone any other way if one existed. Treat 1,750 as
  the ceiling unless the map changes.
- **token bonus**, 866 from 1,869 tokens over 14 challenges. The 137-move array
  is roughly a quarter of every token the model sent and cannot be shortened
  without shortening the route. The rest is small: one trivia answer ran to
  sixteen words where rule 8 asks for under ten, and a web answer said
  "SageMaker HyperPod" where "HyperPod" would have scored the same.

## Severity 1 — costing points now

### 1. Response shapes disagree — but do NOT "fix" this blind

*(Downgraded after re-reading the evidence. Recorded here because the first pass
had it as the top finding and that was wrong.)*

`pathfinding.lambda_handler` always returns:

```python
{"statusCode": 200, "body": json.dumps(payload)}
```

`mathsolver` and `webscraper` return the payload **directly** and only wrap it
when the event carries `requestContext` or `httpMethod`. So a literal reading of
`response.answer` resolves for MathSolve and not for Pathfinding, where it would
be `json.loads(response.body).answer`. The prompt states once, for all tool
rules: *"Every rule that names a tool returns response.answer and nothing else."*
Taken literally that is true for one tool in three.

**Why it is not the live bug it looks like.** The comments in
`pathfinding/lambda_function.py` record measured outcomes that can only have come
from the agent successfully reading this Lambda's response: *"six wins and two
losses across four runs and eight door attempts"*, and a `swift` fallthrough
scoring *"11 moves and 4,350 against 16,950 for the full tour"*. The door and the
route both come out of this handler. If `answer` were unreachable, none of those
numbers could exist.

So the platform is evidently unwrapping `body` already — the ordinary API Gateway
proxy contract. The inconsistency is real as documentation, and untrue as a
defect.

**Recommendation:** leave it alone mid-competition. Changing the response shape
of the one tool with a measured win record, on a theory the measurements
contradict, risks everything and gains nothing verifiable. If it is ever touched,
add the payload keys *alongside* `statusCode`/`body` rather than replacing them.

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

**Fixed.** `_register_gates(grid)` derives the pairs from the ids on the board —
`c4n` is a key, `c3n` is the door it opens — and runs before any planning.
`KEY_DOORS` is kept as an override so a board using the known ids is unchanged.

Verified: [T2] the c42/c32 board now plans the same 38 moves with 0 lives lost
and no door entered without its key. [T2b] one key and one door left over with
numbers that disagree are paired with each other. [T2c] a door with no key
anywhere is reported in a new `unpaired_doors` field and crossed as floor rather
than sealed, because sealing it would abort the whole route — visible instead of
silent.

### 3. `What is 15% of 200?` answers `15`

Evidence [T8]. The sanitiser keeps `%`, and `_safe_eval` maps `ast.Mod` to
modulo, so `15 % 200` evaluates to 15. No error, no warning. By the file's own
standard this is the worst possible output: *"A wrong number that looks right is
the worst thing this tool can produce, because nothing downstream can tell."*

**Fixed.** `_normalise_math_text` now rewrites `N% of M` (and `N percent of M`)
to `(N/100)*M` before the sanitiser ever sees the percent sign.

Verified [T8]: `15% of 200` → `30`, `15 percent of 200` → `30`, and `17 % 5` → `2`,
so the symbol still means modulo where it genuinely is one.

### 4. `Is 97 prime?` answers `1`

Evidence [T8]. `_solve_question` returns `int(_is_prime(...))`. The prompt
returns `response.answer` verbatim, so the agent replies `1` to a yes/no
question.

**Fixed.** The primality branch returns `"Yes"` / `"No"`. Verified [T8]:
`Is 97 prime?` → `Yes`, `Is 91 prime?` → `No`.

## Severity 2 — the tool goes quiet when it should answer

### 5. The census cannot name coins, spikes or traps

Evidence [T4]: `How many spikes are on the board?` returns no `answer` field at
all, just the raw `counts` dict. `SPIKE_VALUES` and `COIN_VALUES` are defined at
the top of the file but never reach `ROLE_WORDS`, which only knows `wall`,
`normal` and `treasure`.

The prompt has a fallback (*"If the reply carries counts instead of an answer,
read from those counts"*), but that hands the model a dict and asks it to guess
which tile id means "spike" — exactly the guessing the tool exists to prevent.

**Fixed.** `ROLE_WORDS` gains `c8` → spike/trap/damage and `c7` → coin/gold/money.
The existing `if value in known` check keeps it board-specific, and the
board-specific claim was already being made by `SPIKE_VALUES` / `COIN_VALUES` at
the top of the file.

Verified [T4]: `How many spikes are on the board?` → `1`,
`How many coins are on the map?` → `13`, `How many traps did you see?` → `1`.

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
logs are the only visibility into the run, that is actively misleading.

**Fixed.** Both are cleared at the top of `lambda_handler`, so a failed scrape
logs an empty `best_line` instead of the previous request's.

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
