# AWS AI League — dungeon agent

Three Lambda tools plus the agent system prompt for the AWS AI League grid game.

## Layout

```
agent/system_prompt.md            the agent instructions (routing rules)
lambdas/pathfinding/              route planning, census, keys, doors, refusal
lambdas/mathsolver/               arithmetic and number-theory challenges
lambdas/webscraper/               fetch a page and rank the sentences
tests/examine.py                  runs all three handlers and prints behaviour
```

Each Lambda entry point is `lambda_function.lambda_handler`. No third-party
dependencies — standard library only, so each deploys as a plain zip.

## Running the examination locally

```
python3.12 tests/examine.py
```

It builds a board where the green key sits behind the red door, plans a route,
then walks that route and reports moves, lives lost, collection order, and
whether any door was entered without its key.

## Response shapes

The three handlers do not agree, which matters when the agent is told to read
`response.answer`:

| Lambda      | Returns                                                  |
|-------------|----------------------------------------------------------|
| pathfinding | always `{"statusCode": ..., "body": "<json string>"}`     |
| mathsolver  | the payload directly, unless the event looks like API Gateway |
| webscraper  | the payload directly, unless the event looks like API Gateway |

See `FINDINGS.md` for the full review.
