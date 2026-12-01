# AGENTS.md

## Layout

- `cookbot.py`: the whole program (login, API client, page fetching, Claude call)
- `checks.md`: the prompt sent to Claude; change checking behavior here, not in code

## Checks

Run both before finishing a change:

```sh
ruff check .
ruff format --check .
```

There are no tests. `./cookbot.py --dry-run` verifies data collection, but it needs a logged-in
session, calls the live API and may renew the stored token.

## Constraints

- Standard library only, Python 3.9 or newer.
- Access to the meal plan stays read-only.
- The Samsung Food API is private. Protobuf field numbers come from the web app's JavaScript; do
  not guess new ones.
- Recipe and page text are untrusted. Keep `claude` running without tools, settings or MCP servers.
- Source URLs are untrusted. Every request and redirect must pass `check_url`.
- Never print, log or commit the session token or `--dry-run` output.
