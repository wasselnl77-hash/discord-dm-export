# Discord DM → .txt exporter

Dumps your Discord direct messages and group DMs into readable plain-text
files. Read-only: it only sends `GET` requests.

Run it with no arguments and you get a real terminal app:

```
$ ./discord_dm_export.py
```

```
                       ██████╗ ███╗   ███╗
                       ██╔══██╗████╗ ████║
                       ██║  ██║██╔████╔██║
                       ██║  ██║██║╚██╔╝██║
                       ██████╔╝██║ ╚═╝ ██║
                       ╚═════╝ ╚═╝     ╚═╝
            D I S C O R D   ·   D M   E X P O R T E R

  Tortina  ·  12 chats  ·  2 selected
 ╭──────────────────────────────────────────────────────────────────────╮
 │ ▌ ● Alice (@alice)                                        dm · 2h ago │
 │   ● the crew                                         group · 3d ago  │
 │   ○ Bob (@bob_x)                                          dm · Oct 2  │
 ╰──────────────────────────────────────────────────────────────────────╯

  ↑↓ move   space select   a all   n none   enter export   q quit
```

Then it exports with a live progress view and finishes with a summary of the
files it wrote:

```
          ╭─ exporting ──────────────────────────────────────────────╮
          │  ⠹  the crew                                             │
          │  ░██████████████░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░  │
          │  1,482 messages                                          │
          │  ✓ alice-555.txt                       1,482 msgs · 84 KB│
          │  ████████████████░░░░░░░░░░░░░░░░░░░░░░░░          1/2  │
          ╰──────────────────────────────────────────────────────────╯
```

Keys: `↑↓`/`j k` move, `space` pick, `a` all, `n` none, `g`/`G` top/bottom,
`enter` export, `q` quit, `ctrl+c` abort, `?` token help.

## Install as `dme`

It's one file with no dependencies, so a symlink is the whole install:

```bash
ln -s "$PWD/discord_dm_export.py" ~/.local/bin/dme
```

Then just:

```bash
dme
```

`~/.local/bin` is on `PATH` on most distros. If it isn't, add
`export PATH="$HOME/.local/bin:$PATH"` to your shell rc.

## Also a plain CLI

Same tool, scriptable, no curses:

```bash
export DISCORD_TOKEN='...'

./discord_dm_export.py list                  # list your DMs
./discord_dm_export.py export --all          # everything
./discord_dm_export.py export --match alice  # one person
./discord_dm_export.py export 123456789012345678 --after 2025-01-01
```

| flag | meaning |
| --- | --- |
| `--out DIR` | where to write the files (default `./discord-exports`) |
| `--after 2025-01-01` | only messages since that date |
| `--limit 500` | only the N newest messages per chat |
| `--utc` | UTC timestamps instead of local time |
| `--dms-only` | skip group DMs |
| `--quiet` | no progress output |

Without a channel id, `--match`, or `--all`, `export` just prints the list, so
you can't wipe your whole history by accident.

## Getting the token

Discord has no supported way for a bot to read DMs, so this needs **your own
user token**. The tool can tell you how:

```bash
./discord_dm_export.py help
```

or press `?` on the app's login screen (the guide scrolls).

Short version:

1. Open Discord in a browser, press `F12` → **Network** tab.
2. Click any channel to trigger a request.
3. Open a request to `discord.com/api/...`, look for the
   `Authorization` request header — that string is your token.

Then either paste it into the app's login screen (paste with `ctrl+shift+v`)
or export it once:

```bash
export DISCORD_TOKEN='...'
```

Treat it like a password: it grants full access to your account.

## Output format

One file per conversation, `<name>-<channel-id>.txt`:

```
==============================================================================
Discord chat export — Alice (@alice)
==============================================================================
Type:      Direct message
Channel:   123456789012345678
People:    Alice (@alice)
Messages:  1482
Range:     2023-04-02 18:11:05  →  2026-11-27 23:41:02
Exported:  2026-11-28 00:12:44
Timezone:  CET (UTC+0100)

[2026-11-27 23:41:02] Alice (@alice)
see you tomorrow

[2026-11-27 23:42:10] you
  ↳ replying to Alice (@alice): see you tomorrow
deal
  [attachment] plans.png, 84.2 KB
    https://cdn.discordapp.com/attachments/...
  [reactions] 👍 2
```

Messages are written oldest → newest. Attachments and embeds are recorded as
links (nothing is downloaded), and system events (calls, joins, pins, group
renames) are kept as `*italic*` lines.

## Caveats

- **Terms of Service.** Automating a user account is against Discord's ToS.
  Reading your own messages is about as harmless as it gets, but the account
  risk is yours. Requests are rate-limited and backed off automatically.
- **Bot tokens will not work** for DMs. Discord returns an empty channel list.
- If the token leaks, change your Discord password — that invalidates all
  existing sessions and tokens.
- Only DMs and group DMs. Server channels are a different API surface.
- Needs Python 3.9+. No third-party packages (`curses` ships with Python on
  Linux/macOS; on Windows use the CLI or `pip install windows-curses`).

## License

Apache License 2.0 — see [LICENSE](LICENSE).
