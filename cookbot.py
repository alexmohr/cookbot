#!/usr/bin/env python3
"""Check planned Samsung Food meals with Claude Haiku. Read-only, standard library only."""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import http.client
import ipaddress
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

# Private web app API: field numbers below come from its JavaScript and can change without notice.
APP = "https://app.samsungfood.com/api/grpc-web/"
LOGIN = "https://login.whisk.com/api/grpc-web/"
TOKEN_FILE = Path.home() / ".config" / "cookbot" / "session.json"
RENEW_BELOW = 7 * 86400
PAGE_BYTES = 3_000_000
PAGE_CHARS = 20_000


def varint(n: int) -> bytes:
    out = bytearray()
    while n > 0x7F:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def enc(field: int, value) -> bytes:
    if isinstance(value, int):
        return varint(field << 3) + varint(value)
    if isinstance(value, str):
        value = value.encode()
    return varint(field << 3 | 2) + varint(len(value)) + value


def read_varint(data: bytes, i: int):
    result = shift = 0
    while True:
        byte = data[i]
        i += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, i
        shift += 7


def decode(data: bytes) -> dict:
    fields: dict = {}
    i = 0
    while i < len(data):
        key, i = read_varint(data, i)
        wire = key & 7
        if wire == 0:
            value, i = read_varint(data, i)
        else:
            if wire == 2:
                size, i = read_varint(data, i)
            elif wire in (1, 5):
                size = 8 if wire == 1 else 4
            else:
                raise ValueError(f"unsupported wire type {wire}")
            value, i = data[i : i + size], i + size
            if len(value) != size:
                raise ValueError("truncated response")
        fields.setdefault(key >> 3, []).append(value)
    return fields


def sub(msg: dict, field: int) -> dict:
    return decode(msg[field][-1]) if field in msg else {}


def subs(msg: dict, field: int) -> list:
    return [decode(v) for v in msg.get(field, [])]


def text(msg: dict, field: int) -> str:
    return msg[field][-1].decode("utf-8", "replace") if field in msg else ""


def num(msg: dict, field: int) -> int:
    return msg[field][-1] if field in msg else 0


def call(rpc: str, body: bytes, token: str, base: str = APP) -> dict:
    request = urllib.request.Request(
        base + rpc,
        data=b"\x00" + len(body).to_bytes(4, "big") + body,
        headers={
            "Content-Type": "application/grpc-web+proto",
            "X-Grpc-Web": "1",
            "X-Whisk-App-Name": "webapp",
            "Authorization": f"Bearer {token}",
            "User-Agent": "cookbot",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        status = response.headers.get("grpc-status")
        error = response.headers.get("grpc-message", "")
    message = b""
    i = 0
    while i + 5 <= len(raw):
        end = i + 5 + int.from_bytes(raw[i + 1 : i + 5], "big")
        chunk = raw[i + 5 : end]
        if raw[i] & 0x80:
            for line in chunk.decode("utf-8", "replace").split("\r\n"):
                name, _, value = line.partition(":")
                if name.strip().lower() == "grpc-status":
                    status = value.strip()
                elif name.strip().lower() == "grpc-message":
                    error = value.strip()
        else:
            message = chunk
        i = end
    if status != "0":
        hint = " - run: cookbot.py login" if status == "16" else ""
        raise SystemExit(f"{rpc} failed with status {status} {urllib.parse.unquote(error)}{hint}")
    return decode(message)


def save_session(session: dict) -> None:
    TOKEN_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = TOKEN_FILE.with_suffix(".tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump(session, handle)
    tmp.replace(TOKEN_FILE)


def login() -> None:
    print("1. Log in at https://app.samsungfood.com")
    print("2. Open the browser console and run:")
    print("   copy(document.cookie.match(/whisk\\.USER_TOKEN=([^;]+)/)[1])")
    token = urllib.parse.unquote(getpass.getpass("3. Paste the token (hidden): ").strip())
    call("whisk.x.user.v1.UserAPI/GetMe", b"", token)
    save_session({"token": token, "expires": 0})
    print(f"Saved to {TOKEN_FILE}")


def session_token() -> str:
    if not TOKEN_FILE.exists():
        raise SystemExit("Not logged in - run: cookbot.py login")
    session = json.loads(TOKEN_FILE.read_text())
    token = session["token"]
    if session["expires"] - time.time() > RENEW_BELOW:
        return token
    # Tokens last about 14 days; exchange them early so scheduled runs keep working.
    try:
        auth = "whisk.x.user.v1.AuthAPI/"
        code = text(call(auth + "IssueAuthCode", b"", token, LOGIN), 1)
        fresh = sub(sub(call(auth + "UseAuthCode", enc(1, code), token, LOGIN), 1), 1)
        new_token = text(fresh, 1)
        if not new_token:
            raise ValueError("no token returned")
        save_session({"token": new_token, "expires": time.time() + (num(fresh, 3) or 14 * 86400)})
        return new_token
    except (SystemExit, OSError, ValueError, IndexError) as err:
        print(f"warning: token renewal failed: {err}", file=sys.stderr)
        return token


def enc_date(day: dt.date) -> bytes:
    return enc(1, day.year) + enc(2, day.month) + enc(3, day.day)


def planned_meals(token: str, start: dt.date, end: dt.date) -> list:
    period = enc(1, enc_date(start)) + enc(2, enc_date(end))
    mask = enc(1, "recipe.name") + enc(1, "food.title")
    response = call("whisk.x.mealplan.v2.MealPlanV2API/GetMealSchedule", enc(2, period) + enc(3, mask), token)
    meals = []
    for meal in subs(response, 1):
        scheduled = sub(sub(meal, 2), 1)
        day = sub(scheduled, 1)
        if not day:
            continue  # unscheduled meals have no date
        for content in subs(meal, 4):
            recipe, food = sub(content, 1), sub(content, 2)
            meals.append(
                {
                    "date": dt.date(num(day, 1), num(day, 2), num(day, 3)).isoformat(),
                    "name": text(recipe, 2) or text(food, 2),
                    "recipe_id": text(recipe, 1),
                }
            )
    return sorted(meals, key=lambda m: m["date"])


def get_recipe(token: str, recipe_id: str) -> dict:
    body = enc(1, recipe_id) + enc(2, enc(1, "instructions"))
    recipe = sub(call("whisk.x.recipe.v1.RecipeAPI/GetRecipe", body, token), 1)
    durations = sub(recipe, 10)
    return {
        "name": text(recipe, 2),
        "description": text(recipe, 3),
        "servings": num(recipe, 9),
        "prep_minutes": num(durations, 2),
        "cook_minutes": num(durations, 1),
        "source_url": text(sub(recipe, 8), 3),
        "ingredients": [text(i, 1) for i in subs(recipe, 4)],
        "steps": [text(s, 1) for s in subs(sub(recipe, 5), 1)],
    }


def check_url(url: str) -> None:
    # Source URLs are untrusted: they must not reach local files or the local network.
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("not a web address")
    for *_, address in socket.getaddrinfo(parts.hostname, None):
        if not ipaddress.ip_address(address[0]).is_global:
            raise ValueError("not a public address")


class PublicRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.text: list = []
        self.json_ld: list = []
        self.hidden = ""
        self.is_json_ld = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = tag
            self.is_json_ld = dict(attrs).get("type") == "application/ld+json"

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = ""
            self.is_json_ld = False

    def handle_data(self, data):
        if self.is_json_ld:
            self.json_ld.append(data.strip())
        elif not self.hidden and data.strip():
            self.text.append(data.strip())


def extract_page(html: str) -> str:
    page = PageText()
    page.feed(html)
    page.close()
    # Structured recipe data is complete and free of menus, ads and comments.
    structured = [block for block in page.json_ld if '"recipeInstructions"' in block]
    return "\n".join(structured or page.text)[:PAGE_CHARS]


def fetch_page(url: str) -> str:
    try:
        check_url(url)
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; cookbot)"})
        with urllib.request.build_opener(PublicRedirects).open(request, timeout=30) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            raw = response.read(PAGE_BYTES)
        return extract_page(raw.decode(charset, "replace"))
    except (OSError, ValueError, LookupError, http.client.HTTPException) as err:
        print(f"warning: could not read {url}: {err}", file=sys.stderr)
        return ""


class Failure(Exception):
    """A failure to report in the JSON error field."""


def json_answer(answer: str) -> str:
    # The model may wrap the object in a Markdown fence despite the instructions.
    start, end = answer.find("{"), answer.rfind("}")
    try:
        data = json.loads(answer[start : end + 1])
        message, hours = str(data["message"]).strip(), float(data["prep_hours"])
    except (KeyError, TypeError, ValueError) as err:
        raise ValueError("unexpected answer format") from err
    if message.rstrip(".").lower() == "nothing to do":
        return ""
    hours = int(hours) if hours == int(hours) else hours
    result = {"message": message, "prep_hours": hours}
    # Absent rather than empty when nothing is missing.
    for key in ("missing_ingredients", "missing_sides"):
        items = data.get(key)
        if isinstance(items, list) and items:
            result[key] = [str(item) for item in items]
    return json.dumps(result, ensure_ascii=False)


def ask_claude(prompt: str, as_json: bool = False) -> int:
    env = os.environ.copy()
    # An API key would take precedence over the subscription login and be billed separately.
    env.pop("ANTHROPIC_API_KEY", None)
    env.pop("ANTHROPIC_AUTH_TOKEN", None)
    # No tools: recipe text is untrusted and must not be able to trigger any action.
    command = ["claude", "-p", "--model", "haiku", "--tools", ""]
    command += ["--setting-sources", "", "--strict-mcp-config"]
    result = subprocess.run(command, input=prompt, text=True, env=env, capture_output=True)
    # The CLI warns about its own sign-in expiry on every run; that is noise for scheduled jobs.
    expiry = "Warning: this sign-in ends"
    errors = [line for line in result.stderr.splitlines() if not line.startswith(expiry)]
    if as_json and result.returncode != 0:
        raise Failure("claude failed: " + ("; ".join(errors) or f"exit code {result.returncode}"))
    for line in errors:
        print(line, file=sys.stderr)
    # Stay silent when there is nothing to report, so scheduled runs send no notification.
    answer = result.stdout.strip()
    if as_json and answer:
        try:
            answer = json_answer(answer)
        except ValueError as err:
            raise Failure(f"claude gave an unusable answer: {err}") from err
    if answer and answer.rstrip(".").lower() != "nothing to do":
        print(answer)
    return result.returncode


def check(dry_run: bool, days: str, as_json: bool) -> int:
    token = session_token()
    now = dt.datetime.now()
    start = now.date() + dt.timedelta(days=1 if days == "tomorrow" else 0)
    end = now.date() + dt.timedelta(days=0 if days == "today" else 1)
    meals = planned_meals(token, start, end)
    if not meals:
        return 0
    ids = {m["recipe_id"] for m in meals if m["recipe_id"]}
    recipes = {i: get_recipe(token, i) for i in sorted(ids)}
    for recipe in recipes.values():
        if not recipe["steps"] and recipe["source_url"]:
            recipe["page_text"] = fetch_page(recipe["source_url"])
    data = json.dumps({"meals": meals, "recipes": recipes}, indent=2, ensure_ascii=False)
    if dry_run:
        print(data)
        return 0
    rules = Path(__file__).with_name("checks.md").read_text()
    scope = {"today": "today only", "tomorrow": "tomorrow only", "both": "today and tomorrow"}[days]
    stamp = f"{now:%A %Y-%m-%d %H:%M}"
    fmt = "Output format: JSON\n" if as_json else ""
    prompt = f"{rules}\n{fmt}Days in the JSON: {scope}\nCurrent date and time: {stamp}\n\n{data}\n"
    return ask_claude(prompt, as_json)


def main() -> int:
    parser = argparse.ArgumentParser(prog="cookbot.py", description="Check planned Samsung Food meals.")
    parser.add_argument("command", nargs="?", choices=["login"], help="log in and store a session token")
    parser.add_argument("--dry-run", action="store_true", help="print the data, do not ask Claude")
    parser.add_argument("--json", action="store_true", help="print message and prep_hours as JSON")
    day = parser.add_mutually_exclusive_group()
    for name in ("today", "tomorrow"):
        day.add_argument(f"--{name}", dest="days", action="store_const", const=name, help=f"{name} only")
    parser.set_defaults(days="both")
    args = parser.parse_args()
    if args.command == "login":
        login()
        return 0
    if not args.json:
        return check(args.dry_run, args.days, False)
    try:
        return check(args.dry_run, args.days, True)
    except (Failure, SystemExit, OSError, ValueError, http.client.HTTPException) as err:
        # SystemExit carries the message of a failed Samsung Food call.
        detail = err.code if isinstance(err, SystemExit) else err
        if not isinstance(detail, str):
            detail = str(detail) if detail else "failed"
        error = {"message": "", "prep_hours": 0, "error": " ".join(detail.split())[:300]}
        print(json.dumps(error, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
