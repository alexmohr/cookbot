# cookbot

Checks the Samsung Food meals planned for today and tomorrow with Claude Haiku: advance
preparation, missing side dishes and ingredient list mismatches. It only reads your meal plan.

## Requirements

- Python 3.9 or newer, standard library only
- The `claude` CLI, logged in with a subscription

## Usage

```sh
./cookbot.py login      # once: paste your Samsung Food session token
./cookbot.py            # check the planned meals
./cookbot.py --today    # check today only (or --tomorrow)
./cookbot.py --json     # print JSON (message, prep_hours, missing_*, error) instead of text
./cookbot.py --dry-run  # print the collected data without calling Claude
```

What gets checked and how the answer is formatted is defined in [checks.md](checks.md).

## Credentials

The session token is stored in `~/.config/cookbot/session.json` (mode 0600), outside this
repository, and renewed automatically. `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed
from the environment of the `claude` process so that the subscription login is used.

## Limitations

cookbot uses the private API of the Samsung Food web app, which can change without notice.

## License

[MIT](LICENSE)
