# Sending a follow-up to Slack

A meeting's follow-up, sent to Slack by your own Slack app: to a channel or a person you choose for
that meeting, or, when you turn it on, to yourself after each summary, ready to forward.

**This sends a meeting's summary off your computer, to Slack.** It is off until you turn it on.
Even then, nothing goes to anyone but you unless you name the channel or person for that one
meeting. The transcript is never sent, only the summary (its short version when it has one). The
messages come from an app you make in your own Slack workspace, with a token that only you hold.

## What it does

- `bmeet-slack` (`bmeet/slack/bmeet-slack`, installed with BMeet's program files in
  `~/.local/share/bmeet/src/`) reads a meeting's follow-up with `bmeet-summarize --print --json`
  and sends it with Slack's Web API. It has no command in `~/.local/bin` of its own: run it with
  BMeet's Python, as in *Set it up*.
- **What is sent:** the meeting's title in bold and its date, then the summary's **short version**
  when it has one (the `detailed` format writes one under `<!-- bmeet:short -->`,
  [docs/summaries.md](summaries.md)), else the **whole summary**. Never the transcript, the
  speakers list or the "Summarised by" line.
- **When:**
  - `bmeet-slack FILE.md --to DEST` sends it now, every time you run it, to `DEST`.
  - `--auto` is what `bmeet-summarize` starts after it saved a summary. It sends only when `slack`
    and `slack-auto` are `on`, only to `slack-me` (your own member ID, never a channel), and
    only once per meeting: a later summary of the same meeting is not sent by itself.
  - Nothing else sends anything. `--preview` and `--check` without `--test` use no network.
- **How it reads in Slack** (Slack's own formatting, which has no tables):

  | In the summary | In Slack |
  |---|---|
  | `#### Heading` | the heading in bold, on its own line |
  | `**bold**`, `*italic*`, `~~struck~~` | *bold*, _italic_, ~struck~ |
  | `- item` (indented: a sub-item) | `• item` (`◦ item`) |
  | `- [ ] task` / `- [x] task` | `☐ task` / `☑ task`, with the lines indented under it as they are |
  | a table | its rows as plain lines, `Who \| What`; the `---` line is left out |
  | `[text](https://…)` | `text (https://…)`: the address shows |
  | `---` | `———` |
  | `> quote`, code blocks, `inline code` | the same |

- **Nothing in a meeting's text can notify anyone or hide a link.** `&`, `<` and `>` are sent as
  Slack's `&amp;`, `&lt;` and `&gt;`, so `<!here>`, `<!channel>`, `<@U…>`, `<#C…>` and
  `<https://…|text>` arrive as the plain text they are. `@channel`, `@here` and `@everyone` get an
  invisible word joiner (U+2060) after the `@`. Slack's own link previews are off
  (`unfurl_links`, `unfurl_media`), and so is its matching of `@names` (`link_names`).
- **Mentions only of people you listed** in `slack-people` (below), and none with `--no-mentions`.
- **A long follow-up is never cut:** past 3,500 characters it continues as replies in the first
  message's thread, in order, each one whole lines (a line longer than that is broken at a space;
  a code block is closed and opened again). Slack advises at most 4,000 characters a message.
- **When something goes wrong** you get one plain line (`--to`, exit 1) or one notification,
  "Follow-up not sent to Slack" (`--auto`), that says what to do: the app is not in that channel
  (invite it), Slack knows no such channel, the token was refused or revoked, the app lacks a
  permission (named), the app's Messages tab is off, Slack asks to slow down (BMeet waits once, as
  long as Slack says, up to 30 s), no network, or the certificate of `slack.com` could not be
  checked. A follow-up that stopped half way says how many of its parts arrived. The token is never
  in any of it.

## Set it up

1. **Make the Slack app.** Open <https://api.slack.com/apps>, *Create New App* → *From a
   manifest*, choose your workspace and paste this (YAML):

   ```yaml
   display_information:
     name: BMeet
     description: Meeting follow-ups from BMeet, sent where you ask.
   features:
     app_home:
       home_tab_enabled: false
       messages_tab_enabled: true
       messages_tab_read_only_enabled: true
     bot_user:
       display_name: BMeet
       always_online: false
   oauth_config:
     scopes:
       bot:
         - chat:write
   settings:
     org_deploy_enabled: false
     socket_mode_enabled: false
     token_rotation_enabled: false
   ```

   - `chat:write`, the one permission it asks for: post messages as the app, in the channels it
     was invited to and in its own direct messages with a person. BMeet reads nothing from Slack.
     It cannot post in a channel it is not in: there is no `chat:write.public`.
   - `messages_tab_enabled`: a person's messages from the app appear in the app's *Messages* tab;
     `messages_tab_read_only_enabled` means nobody writes back there (nobody would read it).
   - `token_rotation_enabled: false`: a rotating token stops working within hours.

2. **Install it** (*Install to Workspace*; your workspace may ask an admin to approve) and copy
   the **Bot User OAuth Token** under *OAuth & Permissions*. It starts with `xoxb-`. A token that
   starts with `xoxp-` is your own user's and would write as you: BMeet refuses it.
3. **Give BMeet the token**, on standard input only (a command line is visible to every program):

   ```bash
   alias bmeet-slack='~/.local/share/bmeet/venv/bin/python -I ~/.local/share/bmeet/src/bmeet/slack/bmeet-slack'
   bmeet-slack --set-token          # paste the token (it is not shown), then Return
   ```
4. **Turn it on:** `echo on > ~/.config/bmeet/slack`.
5. **For automatic follow-ups to yourself:** your member ID in `~/.config/bmeet/slack-me`, then
   `echo on > ~/.config/bmeet/slack-auto`.
6. **Check:** `bmeet-slack --check --test` asks Slack who the token belongs to and sends one line,
   "BMeet can send meeting follow-ups here.", to `slack-me`.
7. **For a channel:** invite the app there once (`/invite @BMeet` in the channel). A private
   channel can only be reached that way.

**Where to find the IDs.** A **member ID** (`U…`, or `W…` in an Enterprise organisation): open the
person's profile in Slack, *⋮* (More) → *Copy member ID*. A **channel's link**: right-click the
channel → *Copy* → *Copy link* (it looks like `https://example-team.slack.com/archives/C0123ABCDEF`);
its ID (`C…`, `G…` for an older private channel) is also at the bottom of the channel's details.
BMeet takes IDs and links, never names: a channel's name can change and then point at another
channel, its ID cannot.

## The contract

```text
bmeet-slack FILE.md --to DEST [--no-mentions]       send now; prints "bmeet-slack: Sent to DEST in Slack"
bmeet-slack --preview FILE.md [--no-mentions]       print the message; no network, no token
bmeet-slack --auto FILE.md                          after a summary: to slack-me, once per meeting
bmeet-slack --check [--test] [--json] [--localized] is sending ready?
bmeet-slack --set-token | --remove-token            the token from standard input / remove it
```

- `DEST`: a channel ID (`C…`, `G…`, `D…`), a member ID (`U…`, `W…`: the app's direct message with
  that person), or a channel's link `https://<workspace>.slack.com/archives/<ID>[/p…]` or
  `https://app.slack.com/client/<team>/<ID>`. Anything else is refused before any network use.
- Exit 0 when everything was sent; 1 with one line on standard error when not (in English; in the
  interface language with `--localized`); 2 for a wrong command line. `--auto` exits 0 when it has
  nothing to do, including when the meeting was already sent by itself.
- `--preview` prints the message as Slack will show it, each mention as `@Name`; the replies of a
  long one follow, each after a line `--- reply N of M, in the first message's thread ---`.
- `--check --json` prints one object, and writes nothing:

  ```json
  {"ready": true, "token": true, "workspace": "Example Team", "me": "U0123ABCDEF", "detail": "..."}
  ```

  `workspace` is known only after `--test`. With `slack` off it says so and looks at nothing else,
  the token included. Lines of `slack-people` that were skipped are named in `detail`.
- The token is never in a settings file, a command line, a log line, an error or a notification.
  On a Mac it is in your login Keychain (a generic password, service `com.bmeet.bmeet.slack`,
  account `bot`), saved through `security -i` on standard input; on Linux in
  `~/.local/share/bmeet/keys/slack`, mode 0600 in a 0700 folder (BMeet refuses a file others can
  read). It goes only to `https://slack.com`, in the `Authorization` header, with the certificate
  checked; BMeet does not follow redirects.

## Settings

One value on the first line of a file in `~/.config/bmeet/`; a missing file means the default.

| File | Values | Default |
|---|---|---|
| `slack` | `on` / `off`: may BMeet send to Slack at all | `off` |
| `slack-me` | your own member ID: where automatic follow-ups and `--check --test` go | empty |
| `slack-auto` | `on` / `off`: send each new summary to `slack-me` by itself | `off` |
| `slack-people` | **the whole file**: who may be mentioned (below) | absent: nobody |

### The people file

```text
# ~/.config/bmeet/slack-people: one "Name = MEMBERID" per line
Anna = U0123ANNA01
Anna Smith = U0123ANNA01
Ben = U0123BEN001
```

- A name becomes a mention of that member where it stands in the follow-up as a whole word,
  written exactly as in the file (capitals too). `Anna` is not found in `Annabel`, `JoAnna` or
  `Anna-Maria`, nor in an address or inline code; `Anna's` is mentioned with its `'s`.
- **A name in another grammatical form is not matched:** list each form you want (`Анна`, `Анне`,
  `Анну`, all with the same ID). Several names may share one ID, the longest is matched first.
- **Two people with one name cannot both be listed:** a name given two different IDs mentions
  nobody, and `--check` says so. Use the full names instead.
- `#` starts a comment. A line that is not `Name = MEMBERID` (a channel ID too) is skipped, and
  `--check` names its number.
- Nothing else ever becomes a mention, and `--no-mentions` sends none.

## Data it keeps

`~/.local/share/bmeet/slack.json` (under `XDG_DATA_HOME` when set), only BMeet's, written
atomically (a temporary file, then a rename) and readable only by you: what was sent where.

```json
{"sent": [{"file": "2026-11-30_1000-meeting.md", "to": "U0123ABCDEF", "kind": "auto", "parts": 1,
           "when": "2026-11-30T10:45:12+0100"}]}
```

`kind` is `auto` or `asked`. Only `auto` entries keep a meeting from being sent by itself again; a
follow-up that stopped half way counts as sent. A `slack.json` that cannot be read stops automatic
sending (with a notification) and is never written over; asked-for sending goes on without adding
to it. It holds no text of the meeting, only its file name.

**On a Mac, uninstalling BMeet leaves the token** in the Keychain, as it leaves the summary keys,
and `slack.json` with it, until you remove the token: in Settings → Sharing, with
`bmeet-slack --remove-token`, or later in Keychain Access (`com.bmeet.bmeet.slack`). On Linux the
uninstaller of an installed BMeet removes `~/.local/share/bmeet`, the token file and `slack.json`
in it. Revoking the token in Slack (the app's *OAuth & Permissions*, or removing the app from the
workspace) makes it useless anywhere.

## What it depends on

- `bmeet-summarize --print --json`, the only reader of a meeting's summary
  ([docs/summaries.md](summaries.md#the-contract)).
- Python's standard library (`urllib`, `ssl`), under `python -I`, on macOS and Linux; the
  operating system's or Python's certificates for `slack.com`.
- Slack's Web API, as documented:
  - [`chat.postMessage`](https://docs.slack.dev/reference/methods/chat.postMessage): a member ID as
    `channel` posts to the app's direct message with that person with `chat:write` alone; keep a
    message's text within 4,000 characters; `thread_ts` for replies; its errors.
  - [`auth.test`](https://docs.slack.dev/reference/methods/auth.test), for `--check --test`: whose
    token it is, and `bot_id` for a bot's.
  - [`chat:write`](https://docs.slack.dev/reference/scopes/chat.write) and
    [tokens](https://docs.slack.dev/authentication/tokens): `xoxb-` for a bot, `xoxp-` for a user.
  - [Rate limits](https://docs.slack.dev/apis/web-api/rate-limits): about one message a second per
    channel; HTTP 429 with `Retry-After` in seconds.
  - [Formatting text](https://docs.slack.dev/messaging/formatting-message-text): Slack's `mrkdwn`
    and the three characters to escape. The
    [Markdown block](https://docs.slack.dev/reference/block-kit/blocks/markdown-block) (which has
    tables) is meant for apps that use Slack's AI features, so BMeet does not rely on it.
  - [App manifests](https://docs.slack.dev/reference/app-manifest) and the
    [App Home](https://docs.slack.dev/surfaces/app-home)'s *Messages* tab.

## Running and changing it

```bash
python -I bmeet/slack/tests/test_slack.py -v     # against a local stand-in for Slack
```

The tests run the tool against a real HTTP server on `127.0.0.1` that records each request and
answers as Slack does (`BMEET_SLACK_API_BASE`, taken only in a test's own folders,
`BMEET_RUNTIME_ROOT` and `XDG_CONFIG_HOME` set, and only for `http://127.0.0.1`), with a proxy at
a closed port so that nothing could reach anyone else; the Keychain is a stand-in `security`
program (`BMEET_SECURITY`, the same guard), on a Mac only. They cover the request for a channel and
a person, the token in the header and nowhere else, the transcript in no request, every mention
form arriving harmless, the people file, the short and the whole summary, tables, a long follow-up
as a thread, each of Slack's answers above, `--auto` and its switches, the token's shape,
`--check`, the switches' guard, and that with `slack` off nothing is read or sent. A texts test
requires every reason and notification to have its Russian line (`bmeet/app/bmeettext.py`).

Not covered by any test, because it needs a real Slack workspace: that `chat:write` is enough in
practice, how the message looks in Slack, and that the Python BMeet runs trusts `slack.com`'s
certificate.
