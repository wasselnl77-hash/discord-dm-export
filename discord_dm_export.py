#!/usr/bin/env python3
# Copyright 2026 tortina
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Export Discord direct messages (DMs and group DMs) to readable .txt files.

Run with no arguments for the interactive terminal app:

    ./discord_dm_export.py

Or use the plain CLI (good for scripts / cron):

    ./discord_dm_export.py list
    ./discord_dm_export.py help                  # how to get a token
    ./discord_dm_export.py export --all
    ./discord_dm_export.py export --match alice
    ./discord_dm_export.py export 123456789012345678 --after 2025-01-01

Read-only: it only issues GET requests. It needs *your own* user token, because
Discord does not allow bot tokens to read DMs. The token is read from
$DISCORD_TOKEN, from --token, or from the app's login screen. Never written to
disk.
"""

from __future__ import annotations

import argparse
import getpass
import json
import locale
import os
import re
import sys
import textwrap
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

try:
    import curses
except ImportError:  # Windows without windows-curses: the plain CLI still works
    curses = None  # type: ignore[assignment]

API = "https://discord.com/api/v10"
USER_AGENT = "discord-dm-export/1.0 (personal backup; read-only)"
PAGE = 100
DEFAULT_OUTDIR = "discord-exports"

BANNER = [
    r" ██████╗ ███╗   ███╗",
    r" ██╔══██╗████╗ ████║",
    r" ██║  ██║██╔████╔██║",
    r" ██║  ██║██║╚██╔╝██║",
    r" ██████╔╝██║ ╚═╝ ██║",
    r" ╚═════╝ ╚═╝     ╚═╝",
]

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

TOKEN_HELP = """
1. Open Discord in a browser
   https://discord.com/app
2. Press F12, open the Network tab.
3. Click any channel or DM, so Discord
   fires a request.
4. Filter for "api", then click a
   request to discord.com/api/...
5. Open Headers -> Request Headers and
   find the "authorization" line.
   That long value is your token.

Shortcut
   Right-click the request -> Copy ->
   Copy as cURL. Paste into an editor
   and search for authorization:.

Notes
   - About 70 characters, usually
     starting with MTA... (or mfa. when
     two-factor auth is on).
   - It is your account: anyone holding
     it can read and send as you. Never
     share it, never commit it.
   - If it leaks, change your Discord
     password. That invalidates it.
   - Bot tokens cannot read DMs.
""".strip()


def print_token_help() -> None:
    title = "HOW TO GET YOUR DISCORD USER TOKEN"
    print()
    print("  " + title)
    print("  " + "=" * len(title))
    print()
    for line in TOKEN_HELP.splitlines():
        print(("  " + line).rstrip())
    print()
    print("  Then run:  ./discord_dm_export.py")
    print("  or:        export DISCORD_TOKEN='...'")
    print()


class DiscordError(Exception):
    """Anything the Discord API or the network threw at us."""


# ---------------------------------------------------------------- utilities


def note(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def die(message: str, code: int = 1) -> None:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(code)


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fmt_ts(value: datetime, local: bool = True) -> str:
    if local:
        value = value.astimezone()
    return value.strftime("%Y-%m-%d %H:%M:%S")


def tz_label() -> str:
    now = datetime.now().astimezone()
    return f"{now.tzname()} (UTC{now.strftime('%z')})"


def snowflake_time(snowflake: str) -> datetime | None:
    """Discord IDs encode their creation time in the top 42 bits."""
    try:
        ms = (int(snowflake) >> 22) + 1420070400000
        return datetime.fromtimestamp(ms / 1000, timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def time_ago(value: datetime | None) -> str:
    if value is None:
        return "never"
    seconds = (datetime.now(timezone.utc) - value).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    if seconds < 86400 * 7:
        return f"{int(seconds // 86400)}d ago"
    return value.astimezone().strftime("%b %d")


def user_label(user: dict | None) -> str:
    if not user:
        return "unknown"
    display = user.get("global_name") or user.get("username") or "unknown"
    username = user.get("username")
    if username and username != display:
        return f"{display} (@{username})"
    return display


def channel_title(channel: dict) -> str:
    if channel.get("type") == 3:  # group DM
        if channel.get("name"):
            return channel["name"]
        people = [user_label(u) for u in channel.get("recipients") or []]
        return ", ".join(people) if people else "group dm"
    recipients = channel.get("recipients") or []
    return user_label(recipients[0]) if recipients else f"dm {channel.get('id')}"


def channel_display(channel: dict) -> str:
    """Short human name used for filenames (no @username suffix)."""
    if channel.get("type") == 3:
        return channel.get("name") or channel_title(channel)
    recipients = channel.get("recipients") or []
    if recipients:
        return recipients[0].get("global_name") or recipients[0].get("username") or channel["id"]
    return channel_title(channel)


def one_line(text: str | None, limit: int = 300) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) > limit:
        return collapsed[: limit - 1] + "…"
    return collapsed


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ascii_text).strip("-").lower()
    return slug or "dm"


def plural(count: int, singular: str, plural_form: str | None = None) -> str:
    word = singular if count == 1 else (plural_form or singular + "s")
    return f"{count:,} {word}"


# ---------------------------------------------------------------- API client


class Client:
    def __init__(self, token: str, notify=note):
        self.token = token
        self.notify = notify
        self.me: dict | None = None

    def request(self, path: str, params: dict | None = None, retries: int = 6):
        url = API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        delay = 1.0
        for attempt in range(retries):
            request = urllib.request.Request(
                url,
                headers={
                    "Authorization": self.token,
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    payload = response.read().decode("utf-8")
                    self._respect_limits(response.headers)
                    return json.loads(payload) if payload else None
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                if exc.code == 401:
                    raise DiscordError(
                        "Discord rejected the token (401). It is wrong, expired, "
                        "or the account was logged out."
                    ) from None
                if exc.code == 403:
                    raise DiscordError(f"Discord denied access (403) to {path}.") from None
                if exc.code == 429:
                    wait = self._retry_after(body)
                    self.notify(f"rate limited by Discord, waiting {wait:.1f}s")
                    time.sleep(wait)
                    continue
                if 500 <= exc.code < 600 and attempt < retries - 1:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise DiscordError(f"HTTP {exc.code} on {path}: {one_line(body, 400)}") from None
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt == retries - 1:
                    raise DiscordError(f"network error talking to Discord: {exc}") from None
                time.sleep(delay)
                delay *= 2
        raise DiscordError(f"gave up on {path} after {retries} attempts")

    @staticmethod
    def _retry_after(body: str) -> float:
        try:
            return float(json.loads(body).get("retry_after", 1.0)) + 0.5
        except (ValueError, TypeError, AttributeError):
            return 2.0

    def _respect_limits(self, headers) -> None:
        remaining = headers.get("X-RateLimit-Remaining")
        reset = headers.get("X-RateLimit-Reset-After")
        if remaining is None or reset is None:
            return
        try:
            if int(remaining) <= 0:
                time.sleep(min(float(reset) + 0.25, 10.0))
        except ValueError:
            pass

    def whoami(self) -> dict:
        if self.me is None:
            self.me = self.request("/users/@me") or {}
        return self.me

    def list_dms(self) -> list[dict]:
        return self.request("/users/@me/channels") or []

    def messages(self, channel_id: str, before: str | None = None) -> list[dict]:
        params: dict[str, object] = {"limit": PAGE}
        if before:
            params["before"] = before
        return self.request(f"/channels/{channel_id}/messages", params) or []


def fetch_messages(
    client: Client,
    channel_id: str,
    after: datetime | None = None,
    max_messages: int | None = None,
    progress: bool = True,
    on_page=None,
) -> list[dict]:
    """Walk a channel backwards from the newest message. Returns newest-first."""
    collected: list[dict] = []
    before: str | None = None
    while True:
        batch = client.messages(channel_id, before=before)
        if not batch:
            break
        collected.extend(batch)
        if on_page is not None:
            on_page(len(collected))
        next_before = batch[-1]["id"]
        if next_before == before:  # cursor did not move; stop instead of looping forever
            break
        before = next_before
        if progress and (len(collected) // PAGE) % 10 == 0:
            note(f"  {len(collected)} messages...")
        if after is not None and parse_ts(batch[-1]["timestamp"]) < after:
            break
        if max_messages is not None and len(collected) >= max_messages:
            break
        if len(batch) < PAGE:
            break
    if max_messages is not None:
        collected = collected[:max_messages]
    if after is not None:
        collected = [m for m in collected if parse_ts(m["timestamp"]) >= after]
    return collected


# ---------------------------------------------------------------- rendering


def message_lines(message: dict, me_id: str | None, local: bool) -> list[str]:
    author = message.get("author") or {}
    actor = user_label(author)
    who = "you" if author.get("id") == me_id else actor
    edited = " (edited)" if message.get("edited_timestamp") else ""
    out = [f"[{fmt_ts(parse_ts(message['timestamp']), local)}] {who}{edited}"]

    mtype = message.get("type", 0)
    body = (message.get("content") or "").replace("\r\n", "\n").strip()

    reference = message.get("referenced_message")
    if mtype == 19 and reference:
        snippet = one_line(reference.get("content") or "[attachment]", 120)
        out.append(f"  \u21b3 replying to {user_label(reference.get('author'))}: {snippet}")

    if mtype in (0, 19, 20, 21):
        if body:
            out.extend(body.split("\n"))
    elif mtype == 1:
        added = ", ".join(user_label(u) for u in message.get("mentions") or []) or "someone"
        out.append(f"  *{actor} added {added} to the group*")
    elif mtype == 2:
        removed = ", ".join(user_label(u) for u in message.get("mentions") or []) or "someone"
        out.append(f"  *{actor} removed {removed} from the group*")
    elif mtype == 3:
        call = message.get("call") or {}
        if call.get("ended_timestamp"):
            out.append(f"  *call ended ({who})*")
        else:
            out.append(f"  *{who} started a call*")
    elif mtype == 4:
        out.append(f'  *{actor} renamed the group to "{body}"*')
    elif mtype == 5:
        out.append(f"  *{actor} changed the group icon*")
    elif mtype == 6:
        out.append(f"  *{actor} pinned a message*")
    elif mtype == 7:
        out.append(f"  *{actor} joined the group*")
    elif mtype == 22:
        out.append("  *invite reminder*")
    elif body:
        out.extend(body.split("\n"))
    else:
        out.append(f"  *[system message type {mtype}]*")

    for attachment in message.get("attachments") or []:
        size = attachment.get("size")
        extra = f", {human_size(size)}" if isinstance(size, int) else ""
        out.append(f"  [attachment] {attachment.get('filename', 'file')}{extra}")
        if attachment.get("url"):
            out.append(f"    {attachment['url']}")
        if attachment.get("description"):
            out.append(f"    {one_line(attachment['description'])}")

    for sticker in message.get("sticker_items") or []:
        out.append(f"  [sticker] {sticker.get('name', 'sticker')}")

    for embed in message.get("embeds") or []:
        headline = []
        author_name = (embed.get("author") or {}).get("name")
        if author_name:
            headline.append(author_name)
        if embed.get("title"):
            headline.append(embed["title"])
        out.append("  [embed] " + (" \u2014 ".join(headline) if headline else ""))
        if embed.get("description"):
            out.append(f"    {one_line(embed['description'])}")
        for field in embed.get("fields") or []:
            out.append(f"    {field.get('name', '')}: {one_line(field.get('value'), 200)}")
        if embed.get("url"):
            out.append(f"    {embed['url']}")

    reactions = message.get("reactions") or []
    if reactions:
        rendered = " \u00b7 ".join(
            f"{r.get('emoji', {}).get('name', '?')} {r.get('count', 1)}" for r in reactions
        )
        out.append(f"  [reactions] {rendered}")

    return out


def render_conversation(
    channel: dict, messages: list[dict], me_id: str | None, local: bool = True
) -> str:
    ordered = list(reversed(messages))  # newest-first -> chronological
    title = channel_title(channel)
    kind = "Group DM" if channel.get("type") == 3 else "Direct message"
    people = ", ".join(user_label(u) for u in channel.get("recipients") or []) or "\u2014"

    lines = [
        "=" * 78,
        f"Discord chat export \u2014 {title}",
        "=" * 78,
        f"Type:      {kind}",
        f"Channel:   {channel.get('id')}",
        f"People:    {people}",
        f"Messages:  {len(ordered)}",
    ]
    if ordered:
        lines.append(
            f"Range:     {fmt_ts(parse_ts(ordered[0]['timestamp']), local)}"
            f"  \u2192  {fmt_ts(parse_ts(ordered[-1]['timestamp']), local)}"
        )
    lines.append(f"Exported:  {fmt_ts(datetime.now(timezone.utc), local)}")
    lines.append(f"Timezone:  {tz_label()}")
    lines.append("")

    for message in ordered:
        lines.extend(message_lines(message, me_id, local))
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def export_chat(
    client: Client, channel: dict, me_id: str | None, outdir: str, on_page=None
) -> tuple[str, int, int]:
    """Fetch one chat and write it to disk. Returns (path, messages, bytes)."""
    messages = fetch_messages(client, channel["id"], progress=False, on_page=on_page)
    if not messages:
        return "", 0, 0
    text = render_conversation(channel, messages, me_id)
    path = os.path.join(outdir, f"{slugify(channel_display(channel))}-{channel['id']}.txt")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path, len(messages), os.path.getsize(path)


# ---------------------------------------------------------------- plain CLI


def cmd_list(client: Client, args: argparse.Namespace) -> None:
    channels = client.list_dms()
    if not channels:
        note("No DM channels came back. Bot tokens cannot read DMs \u2014 use your user token.")
        return
    rows = [(channel_title(ch), ch) for ch in channels]
    width = max(len(title) for title, _ in rows)
    for index, (title, channel) in enumerate(rows, 1):
        kind = "group" if channel.get("type") == 3 else "dm"
        last = snowflake_time(channel.get("last_message_id") or "")
        last_text = fmt_ts(last, local=True) if last else "\u2014"
        print(f"{index:3}. [{kind:5}] {title:<{width}}  {channel['id']}  last {last_text}")


def cmd_export(client: Client, args: argparse.Namespace) -> None:
    me = client.whoami()
    channels = client.list_dms()
    if not channels:
        note("No DM channels came back. Bot tokens cannot read DMs \u2014 use your user token.")
        return

    if args.channel:
        targets = [ch for ch in channels if ch["id"] == args.channel]
        if not targets:
            die(f"no DM channel with id {args.channel} (run `list` to see the ids)")
    elif args.match:
        needle = args.match.lower()
        targets = [ch for ch in channels if needle in channel_title(ch).lower()]
        if not targets:
            die(f"no DM or group DM matches {args.match!r}")
    elif args.all:
        targets = channels
    else:
        cmd_list(client, args)
        note("")
        note("Pass a channel id, --match NAME, or --all to export.")
        return

    if args.dms_only:
        targets = [ch for ch in targets if ch.get("type") == 1]
    if not targets:
        die("nothing to export")

    outdir = os.path.expanduser(args.out)
    os.makedirs(outdir, exist_ok=True)

    for channel in targets:
        note(f"exporting {channel_title(channel)} ({channel['id']})")
        path, count, _ = export_chat(client, channel, me.get("id"), outdir)
        if not path:
            note("  no messages, skipping")
            continue
        print(path, flush=True)


def get_token(args: argparse.Namespace) -> str:
    token = args.token or os.environ.get("DISCORD_TOKEN")
    if token:
        return token.strip()
    if not sys.stdin.isatty():
        die("no token: pass --token, set DISCORD_TOKEN, or run interactively")
    note("Paste your Discord user token (input is hidden).")
    token = getpass.getpass("Token: ").strip()
    if not token:
        die("empty token")
    return token


def parse_date(value: str) -> datetime:
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return parse_ts(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"bad date {value!r}: {exc}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discord_dm_export",
        description="Export your Discord DMs and group DMs to .txt files (read-only). "
        "Run with no arguments for the interactive app.",
    )
    parser.add_argument("--token", help="user token (prefer the DISCORD_TOKEN env var)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="list your DM conversations")
    sub.add_parser("help", help="how to get your Discord user token")

    export = sub.add_parser("export", help="export one or more conversations")
    export.add_argument("channel", nargs="?", help="channel id shown by `list`")
    export.add_argument("--all", action="store_true", help="export every DM")
    export.add_argument("--match", help="export every DM whose name contains this text")
    export.add_argument("--out", default=DEFAULT_OUTDIR, help="output directory")
    export.add_argument("--limit", type=int, help="only the N newest messages per chat")
    export.add_argument("--after", type=parse_date, help="only messages since YYYY-MM-DD")
    export.add_argument("--utc", action="store_true", help="timestamps in UTC, not local time")
    export.add_argument("--dms-only", action="store_true", help="skip group DMs")
    export.add_argument("--quiet", action="store_true", help="no progress output")
    return parser


# ---------------------------------------------------------------- terminal UI

PAIR_ACCENT = 1
PAIR_ACCENT2 = 2
PAIR_OK = 3
PAIR_WARN = 4
PAIR_ERR = 5
PAIR_SEL = 6
PALETTE = (7, 8, 9, 10, 11, 12)


def safe_addstr(window, y: int, x: int, text: str, attr: int = 0, max_width: int | None = None) -> None:
    height, width = window.getmaxyx()
    if y < 0 or y >= height or x < 0 or x >= width:
        return
    limit = width - x - 1
    if max_width is not None:
        limit = min(limit, max_width)
    if limit <= 0:
        return
    try:
        window.addstr(y, x, text[:limit], attr)
    except curses.error:
        pass


def init_colors() -> bool:
    if not curses.has_colors():
        return False
    curses.start_color()
    try:
        curses.use_default_colors()
        background = -1
    except curses.error:
        background = curses.COLOR_BLACK
    pairs = {
        PAIR_ACCENT: curses.COLOR_CYAN,
        PAIR_ACCENT2: curses.COLOR_MAGENTA,
        PAIR_OK: curses.COLOR_GREEN,
        PAIR_WARN: curses.COLOR_YELLOW,
        PAIR_ERR: curses.COLOR_RED,
    }
    for pair, color in pairs.items():
        curses.init_pair(pair, color, background)
    curses.init_pair(PAIR_SEL, curses.COLOR_BLACK, curses.COLOR_CYAN)
    palette = (
        curses.COLOR_CYAN,
        curses.COLOR_MAGENTA,
        curses.COLOR_GREEN,
        curses.COLOR_YELLOW,
        curses.COLOR_BLUE,
        curses.COLOR_RED,
    )
    for pair, color in zip(PALETTE, palette):
        curses.init_pair(pair, color, background)
    return True


def dot_pair(channel_id: str) -> int:
    return PALETTE[int(channel_id) % len(PALETTE)]


def progress_bar(fraction: float, width: int) -> tuple[str, str]:
    filled = max(0, min(width, int(round(fraction * width))))
    return "█" * filled, "░" * (width - filled)


def marching_bar(phase: float, width: int) -> tuple[str, str, str]:
    segment = max(3, width // 5)
    travel = max(0, width - segment)
    start = int(phase * travel)
    return "░" * start, "█" * segment, "░" * max(0, travel - start)


class App:
    def __init__(self, screen, token: str):
        self.screen = screen
        self.token = token
        self.client: Client | None = None
        self.me: dict = {}
        self.chats: list[dict] = []
        self.selected: set[int] = set()
        self.cursor = 0
        self.offset = 0
        self.files: list[str] = []
        self.status = ""
        self.quit = False
        self.colors = False
        self.outdir = os.path.expanduser(os.environ.get("DISCORD_EXPORT_DIR", DEFAULT_OUTDIR))

    # -- drawing primitives ------------------------------------------------

    def cp(self, pair: int) -> int:
        return curses.color_pair(pair) if self.colors else 0

    def put(self, y: int, x: int, text: str, attr: int = 0, max_width: int | None = None) -> None:
        safe_addstr(self.screen, y, x, text, attr, max_width)

    def center(self, y: int, text: str, attr: int = 0) -> None:
        _, width = self.screen.getmaxyx()
        self.put(y, max(0, (width - len(text)) // 2), text, attr)

    def box(self, y: int, x: int, height: int, width: int, title: str = "", pair: int = PAIR_ACCENT) -> None:
        if height < 2 or width < 4:
            return
        attr = self.cp(pair)
        self.put(y, x, "╭" + "─" * (width - 2) + "╮", attr)
        self.put(y + height - 1, x, "╰" + "─" * (width - 2) + "╯", attr)
        for row in range(1, height - 1):
            self.put(y + row, x, "│", attr)
            self.put(y + row, x + width - 1, "│", attr)
        if title:
            self.put(y, x + 2, f" {title} ", attr | curses.A_BOLD)

    def draw_banner(self, top: int) -> int:
        for index, line in enumerate(BANNER):
            self.center(top + index, line, self.cp(PAIR_ACCENT) | curses.A_BOLD)
        self.center(
            top + len(BANNER),
            "D I S C O R D   ·   D M   E X P O R T E R",
            curses.A_DIM,
        )
        return top + len(BANNER) + 2

    # -- login -------------------------------------------------------------

    def draw_login(self, token: str) -> None:
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        top = max(0, (height - 20) // 2)
        top = self.draw_banner(top)

        self.center(top, "connect to discord", self.cp(PAIR_ACCENT2) | curses.A_BOLD)
        top += 2

        box_w = min(width - 4, 66)
        box_x = max(0, (width - box_w) // 2)
        self.box(top, box_x, 4, box_w, "user token", PAIR_ACCENT2)
        masked = "•" * min(len(token), box_w - 8)
        self.put(top + 1, box_x + 2, "› ", self.cp(PAIR_ACCENT2) | curses.A_BOLD)
        self.put(top + 1, box_x + 4, masked, curses.A_BOLD, box_w - 6)
        if not token:
            self.put(top + 2, box_x + 2, "paste with ctrl+shift+v", curses.A_DIM)
        else:
            self.put(top + 2, box_x + 2, f"{len(token)} characters", curses.A_DIM)

        top += 6
        self.center(top, "enter  connect     ?  how to get a token     ctrl+c  quit", curses.A_DIM)
        top += 2
        self.center(top, "read-only · nothing leaves your machine", curses.A_DIM)
        self.screen.refresh()

    def wrap_help(self, width: int) -> list[str]:
        lines: list[str] = []
        for raw in TOKEN_HELP.splitlines():
            if len(raw) <= width:
                lines.append(raw)
                continue
            indent = raw[: len(raw) - len(raw.lstrip())]
            lines.extend(
                textwrap.wrap(
                    raw.strip(),
                    max(20, width),
                    initial_indent=indent,
                    subsequent_indent=indent,
                )
                or [""]
            )
        return lines

    def show_help(self) -> None:
        height, width = self.screen.getmaxyx()
        box_w = min(width - 4, 72)
        box_x = max(0, (width - box_w) // 2)
        box_h = min(height - 2, 22)
        box_y = max(0, (height - box_h) // 2)
        inner = box_w - 6
        lines = self.wrap_help(inner)
        visible = max(1, box_h - 3)
        top = 0
        while True:
            top = max(0, min(top, max(0, len(lines) - visible)))
            self.screen.erase()
            self.box(box_y, box_x, box_h, box_w, "getting a token", PAIR_WARN)
            for row in range(visible):
                index = top + row
                if index >= len(lines):
                    break
                self.put(box_y + 1 + row, box_x + 3, lines[index], 0, inner)

            hint = "↑↓ scroll   any other key  close"
            self.put(box_y + box_h - 2, box_x + 3, hint, curses.A_DIM, inner)
            if len(lines) > visible:
                counter = f"{top + 1}-{min(top + visible, len(lines))} of {len(lines)}"
                self.put(
                    box_y + box_h - 2,
                    box_x + box_w - 3 - len(counter),
                    counter,
                    curses.A_DIM,
                )
            self.screen.refresh()

            key = self.screen.getch()
            if key in (curses.KEY_UP, ord("k")):
                top -= 1
            elif key in (curses.KEY_DOWN, ord("j")):
                top += 1
            elif key == curses.KEY_PPAGE:
                top -= visible
            elif key == curses.KEY_NPAGE:
                top += visible
            else:
                return

    def login(self) -> str | None:
        token = ""
        while True:
            self.draw_login(token)
            key = self.screen.getch()
            if key == 3:  # ctrl+c
                return None
            if key in (10, 13, curses.KEY_ENTER):
                if token.strip():
                    return token.strip()
            elif key == ord("?"):
                self.show_help()
            elif key in (curses.KEY_BACKSPACE, 127, 8):
                token = token[:-1]
            elif key == 21:  # ctrl+u
                token = ""
            elif 32 <= key < 127:
                token += chr(key)

    # -- loading -----------------------------------------------------------

    def load(self) -> bool:
        holder: dict = {"done": False, "error": None, "me": None, "chats": None}

        def work() -> None:
            try:
                holder["me"] = self.client.whoami()  # type: ignore[union-attr]
                holder["chats"] = self.client.list_dms()  # type: ignore[union-attr]
            except DiscordError as exc:
                holder["error"] = str(exc)
            except Exception as exc:  # noqa: BLE001 - surfaced in the UI
                holder["error"] = f"unexpected error: {exc}"
            finally:
                holder["done"] = True

        threading.Thread(target=work, daemon=True).start()

        def draw(spin: str) -> None:
            self.screen.erase()
            height, _ = self.screen.getmaxyx()
            top = max(0, (height - 16) // 2)
            top = self.draw_banner(top)
            self.center(top, f"{spin}  connecting to discord…", self.cp(PAIR_ACCENT))
            self.screen.refresh()

        self.animate(holder, draw)

        if holder["error"]:
            self.show_error(str(holder["error"]))
            return False
        self.me = holder["me"] or {}
        self.chats = holder["chats"] or []
        return True

    def animate(self, holder: dict, draw) -> None:
        frames = 0
        self.screen.timeout(90)
        try:
            while not holder["done"]:
                draw(SPINNER[frames % len(SPINNER)])
                frames += 1
                if self.screen.getch() == 3:
                    raise KeyboardInterrupt
        finally:
            self.screen.timeout(-1)

    # -- chat picker -------------------------------------------------------

    def move(self, delta: int) -> None:
        if not self.chats:
            return
        self.cursor = max(0, min(len(self.chats) - 1, self.cursor + delta))

    def toggle(self) -> None:
        if self.cursor in self.selected:
            self.selected.discard(self.cursor)
        else:
            self.selected.add(self.cursor)

    def draw_list(self) -> None:
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        banner_end = self.draw_banner(0) if height >= 20 else 0

        who = self.me.get("global_name") or self.me.get("username") or "you"
        summary = f"{who}  ·  {plural(len(self.chats), 'chat')}  ·  {len(self.selected)} selected"
        self.put(banner_end, 2, summary, curses.A_DIM)

        box_top = banner_end + 1
        box_h = height - box_top - 2
        box_x, box_w = 1, max(4, width - 2)
        if box_h < 4:
            self.center(height // 2, "terminal too small", self.cp(PAIR_ERR))
            self.screen.refresh()
            return
        self.box(box_top, box_x, box_h, box_w, "", PAIR_ACCENT)

        visible = box_h - 2
        if self.cursor < self.offset:
            self.offset = self.cursor
        if self.cursor >= self.offset + visible:
            self.offset = self.cursor - visible + 1
        self.offset = max(0, min(self.offset, max(0, len(self.chats) - visible)))

        for row in range(visible):
            index = self.offset + row
            if index >= len(self.chats):
                break
            self.draw_row(box_top + 1 + row, box_x + 2, box_w - 4, index)

        if width >= 72:
            footer = "↑↓ move   space select   a all   n none   enter export   q quit"
        elif width >= 50:
            footer = "↑↓ move   space   a all   enter export   q quit"
        else:
            footer = "↑↓ move  space  a all  enter  q quit"
        self.put(height - 1, 2, footer, curses.A_DIM)
        self.screen.refresh()

    def draw_row(self, y: int, x: int, width: int, index: int) -> None:
        chat = self.chats[index]
        active = index == self.cursor
        chosen = index in self.selected

        if active:
            self.put(y, x, "▌", self.cp(PAIR_ACCENT) | curses.A_BOLD)

        dot = "●" if chosen else "○"
        dot_attr = self.cp(dot_pair(chat["id"])) | (curses.A_BOLD if chosen else 0)
        self.put(y, x + 2, dot, dot_attr)

        title = channel_title(chat)
        self.put(y, x + 4, title, curses.A_BOLD if active else 0, width - 24)

        kind = "group" if chat.get("type") == 3 else "dm"
        ago = time_ago(snowflake_time(chat.get("last_message_id") or ""))
        right = f"{kind} · {ago}"
        right_x = x + width - len(right)
        if right_x > x + 4 + len(title) + 1:
            self.put(y, right_x, right, curses.A_DIM)

    def pick(self) -> None:
        while not self.quit:
            self.draw_list()
            key = self.screen.getch()
            if key in (ord("q"), 3):
                return
            if key in (curses.KEY_UP, ord("k")):
                self.move(-1)
            elif key in (curses.KEY_DOWN, ord("j")):
                self.move(1)
            elif key == curses.KEY_PPAGE:
                self.move(-10)
            elif key == curses.KEY_NPAGE:
                self.move(10)
            elif key == ord("g"):
                self.cursor = 0
            elif key == ord("G"):
                self.cursor = max(0, len(self.chats) - 1)
            elif key == ord(" "):
                self.toggle()
            elif key == ord("a"):
                self.selected = set(range(len(self.chats)))
            elif key == ord("n"):
                self.selected.clear()
            elif key in (10, 13, curses.KEY_ENTER):
                if not self.selected:
                    self.selected = {self.cursor}
                self.export()

    # -- exporting ---------------------------------------------------------

    def export(self) -> None:
        chats = [self.chats[i] for i in sorted(self.selected)]
        if not chats:
            return
        state: dict = {
            "index": 0,
            "total": len(chats),
            "title": "",
            "count": 0,
            "rows": [],
            "files": [],
            "error": None,
            "done": False,
        }
        started = time.monotonic()

        def work() -> None:
            try:
                os.makedirs(self.outdir, exist_ok=True)
                for position, chat in enumerate(chats):
                    state["index"] = position
                    state["title"] = channel_title(chat)
                    state["count"] = 0
                    self.status = ""
                    path, count, size = export_chat(
                        self.client,  # type: ignore[arg-type]
                        chat,
                        self.me.get("id"),
                        self.outdir,
                        on_page=lambda n: state.__setitem__("count", n),
                    )
                    if path:
                        state["rows"].append((path, count, size))
                        state["files"].append(path)
            except DiscordError as exc:
                state["error"] = str(exc)
            except OSError as exc:
                state["error"] = f"could not write files: {exc}"
            finally:
                state["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self.animate(state, lambda spin: self.draw_export(state, spin))

        if state["error"]:
            self.show_error(str(state["error"]))
            return
        self.files = state["files"]
        self.draw_done(state, time.monotonic() - started)
        key = self.screen.getch()
        if key in (ord("q"), 3):
            self.quit = True
        self.selected.clear()

    def draw_export(self, state: dict, spin: str) -> None:
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        box_w = min(width - 4, 76)
        box_x = max(0, (width - box_w) // 2)
        rows = len(state["rows"])
        box_h = min(height - 2, 8 + rows + (1 if state["rows"] else 0))
        box_y = max(0, (height - box_h) // 2)
        self.box(box_y, box_x, box_h, box_w, "exporting", PAIR_ACCENT)

        y = box_y + 2
        inner = box_w - 6
        self.put(y, box_x + 3, f"{spin}  {state['title']}", curses.A_BOLD, inner)
        y += 1

        before, fill, after = marching_bar((time.monotonic() * 0.8) % 1.0, inner)
        self.put(y, box_x + 3, before, curses.A_DIM, inner)
        self.put(y, box_x + 3 + len(before), fill, self.cp(PAIR_ACCENT2), inner)
        self.put(y, box_x + 3 + len(before) + len(fill), after, curses.A_DIM, inner)
        y += 1
        count_text = plural(state["count"], "message")
        self.put(y, box_x + 3, count_text, curses.A_DIM)
        if self.status:
            status_x = max(box_x + 3, box_x + box_w - 3 - len(self.status))
            self.put(y, status_x, self.status, self.cp(PAIR_WARN))
        y += 2

        for path, count, size in state["rows"]:
            if y >= box_y + box_h - 2:
                break
            name = os.path.basename(path)
            self.put(y, box_x + 3, "✓ ", self.cp(PAIR_OK) | curses.A_BOLD)
            self.put(y, box_x + 5, name, 0, inner - 22)
            meta = f"{plural(count, 'msg')} · {human_size(size)}"
            self.put(y, box_x + box_w - 3 - len(meta), meta, curses.A_DIM)
            y += 1

        y = box_y + box_h - 2
        done = len(state["rows"])
        filled, empty = progress_bar(done / max(1, state["total"]), inner - 16)
        self.put(y, box_x + 3, filled, self.cp(PAIR_OK))
        self.put(y, box_x + 3 + len(filled), empty, curses.A_DIM)
        counter = f"{done}/{state['total']}"
        self.put(y, box_x + box_w - 3 - len(counter), counter, curses.A_DIM)

        self.screen.refresh()

    def draw_done(self, state: dict, elapsed: float) -> None:
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        rows = state["rows"]
        box_w = min(width - 4, 76)
        box_x = max(0, (width - box_w) // 2)
        box_h = min(height - 2, 7 + len(rows))
        box_y = max(0, (height - box_h) // 2)
        self.box(box_y, box_x, box_h, box_w, "done", PAIR_OK)

        total_msgs = sum(row[1] for row in rows)
        total_size = sum(row[2] for row in rows)
        y = box_y + 2
        headline = (
            f"✓  {plural(len(rows), 'chat')} · {plural(total_msgs, 'message')} · "
            f"{human_size(total_size)} · {elapsed:.1f}s"
        )
        self.put(y, box_x + 3, headline, self.cp(PAIR_OK) | curses.A_BOLD, box_w - 6)
        y += 2

        inner = box_w - 6
        for path, count, size in rows:
            if y >= box_y + box_h - 2:
                break
            name = os.path.relpath(path)
            self.put(y, box_x + 3, "· ", curses.A_DIM)
            self.put(y, box_x + 5, name, 0, inner - 22)
            meta = plural(count, "msg")
            self.put(y, box_x + box_w - 3 - len(meta), meta, curses.A_DIM)
            y += 1

        hint = "enter  back to list      q  quit"
        self.put(box_y + box_h - 2, box_x + 3, hint, curses.A_DIM)
        self.screen.refresh()

    # -- errors ------------------------------------------------------------

    def show_error(self, message: str) -> None:
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        box_w = min(width - 4, 74)
        box_x = max(0, (width - box_w) // 2)
        lines = textwrap.wrap(message, box_w - 8) or ["something went wrong"]
        box_h = min(height - 2, 5 + len(lines))
        box_y = max(0, (height - box_h) // 2)
        self.box(box_y, box_x, box_h, box_w, "error", PAIR_ERR)

        y = box_y + 2
        self.put(y, box_x + 3, "✗  " + lines[0], self.cp(PAIR_ERR) | curses.A_BOLD)
        for line in lines[1:]:
            y += 1
            self.put(y, box_x + 3, "   " + line, 0, box_w - 6)

        self.put(box_y + box_h - 2, box_x + 3, "press any key", curses.A_DIM)
        self.screen.refresh()
        self.screen.timeout(-1)
        self.screen.getch()

    # -- entry -------------------------------------------------------------

    def run(self) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.screen.keypad(True)
        self.colors = init_colors()

        if not self.token:
            self.token = self.login()
            if not self.token:
                return
        self.client = Client(self.token, notify=self.set_status)

        if not self.load():
            return
        if not self.chats:
            self.show_error(
                "No DM conversations found. Bot tokens cannot read DMs — you need a user token."
            )
            return
        self.pick()

    def set_status(self, message: str) -> None:
        self.status = message


# ---------------------------------------------------------------- entry point


def run_app() -> int:
    if curses is None:
        die("the interactive app needs the curses module (on Windows: pip install windows-curses)")
    if not sys.stdout.isatty():
        build_parser().print_help()
        note("")
        note("The interactive app needs a terminal. Use the commands above for scripting.")
        return 1
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

    app: App | None = None

    def boot(screen) -> None:
        nonlocal app
        app = App(screen, os.environ.get("DISCORD_TOKEN", "").strip())
        app.run()

    try:
        curses.wrapper(boot)
    except KeyboardInterrupt:
        pass

    if app and app.files:
        print()
        for path in app.files:
            print(path)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        return run_app()

    args = build_parser().parse_args(argv)
    if args.command == "help":
        print_token_help()
        return 0

    client = Client(get_token(args))
    try:
        if args.command == "list":
            cmd_list(client, args)
        else:
            cmd_export(client, args)
    except DiscordError as exc:
        die(str(exc))
    except KeyboardInterrupt:
        note("interrupted")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
