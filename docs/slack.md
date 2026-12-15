# Sending a follow-up to Slack

A meeting's follow-up, sent to Slack by your own Slack app: to a channel or a person you choose for
that meeting, or, when you turn it on, after each summary to the member ID you set as your own,
ready to forward.

**This sends a meeting's title, date and summary off your computer, to Slack.** It is off until
you turn it on. Even then, it goes only where you say: to the channel or person you name for that
one meeting, or, when you turn automatic sending on, to the member ID you set as your own in
`slack-me` (BMeet cannot tell whether that ID is really yours). The transcript is never sent, only
the summary (its short version when it has one). The messages come from an app you make in your
own Slack workspace, with a token saved on your computer: in the Keychain on a Mac, on Linux in a
file only your user can read.

## What it does

- `bmeet-slack` (`bmeet/slack/bmeet-slack`, installed with BMeet's program files in
  `~/.local/share/bmeet/src/`) reads a meeting's follow-up with `bmeet-summarize --print --json`
  and sends it with Slack's Web API. It has no command in `~/.local/bin` of its own: run it with
  BMeet's Python, as in *Set it up*.
- **What is sent:** the meeting's title in bold and its date, then the summary's **short version**
  when it has one (the `detailed` format writes one under `<!-- bmeet:short -->`,
  [docs/summaries.md](summaries.md)), else the **whole summary**; an empty short version counts
  as none. Never the transcript, the speakers list or the "Summarised by" line. Anything in the
  meeting's text shaped like a Slack token (`xoxb-…`, `xoxp-…`, `xapp-…` and the like) goes as
  `(token)`, in `--preview` too.
- **When:**
  - `bmeet-slack FILE.md --to DEST` sends it now, every time you run it, to `DEST`.
  - `--auto` is what `bmeet-summarize` starts after it saved a summary. It sends only when `slack`
    and `slack-auto` are `on`, only to `slack-me` (your own member ID, never a channel), and
    only once per meeting: a later summary of the same meeting is not sent by itself.
  - The one other command that talks to Slack is `--check --test`: it asks Slack who the token
    belongs to and, when `slack-me` is a member ID, sends one test line there. `--preview` and
    `--check` without `--test` use no network.
- **How it reads in Slack** (in `mrkdwn`, Slack's formatting for a message's text, which has no
  tables):

  | In the summary | In Slack |
  |---|---|
  | `#### Heading` | the heading in bold, on its own line |
  | `**bold**`, `*italic*`, `~~struck~~` | *bold*, _italic_, ~struck~ |
  | `- item` (indented: a sub-item) | `• item` (`◦ item`) |
  | `- [ ] task` / `- [x] task` | `☐ task` / `☑ task`, with the lines indented under it as they are |
  | a table | its rows as plain lines, `Who \| What`; the `---` line is left out |
  | `[text](https://…)` | `text (https://…)`: the address shows |
  | `https://…` | the same address, which Slack makes clickable |
  | `---` | `———` |
  | `> quote`, `inline code` | the same |
  | a code block | a code block, without its language's name |

  Runs of empty lines become one, code blocks included.
- **Nothing in a meeting's text can notify anyone or hide where a link goes.** `&`, `<` and `>`
  are sent as Slack's `&amp;`, `&lt;` and `&gt;`, so `<!here>`, `<!channel>`, `<@U…>`, `<#C…>` and
  `<https://…|text>` arrive as the plain text they are. `@channel`, `@here` and `@everyone` get an
  invisible word joiner (U+2060) after the `@`. Slack's matching of `@names` is off
  (`link_names`).
- **A web address stays a web address.** Slack makes one clickable, as in any message, and you
  see the whole address; a Markdown link shows its address next to its text. Slack shows no
  preview of a link (`unfurl_links` and `unfurl_media` are off).
- **Mentions only of people you listed** in `slack-people` (below), and none with `--no-mentions`.
- **A long follow-up is not cut:** it goes in parts of at most 3,500 characters as sent (code
  fences counted in), the first as a message and the others as replies in its thread, in order.
  A part holds whole lines; a line longer than that is broken at a space (the spaces at the break
  are dropped), and a code block is closed and opened again. No part is empty. (Three backticks
  written inside a code block right where a part ends are taken for the block's end and left out,
  and the lines after them can then show as code.) Slack advises at most 4,000 characters a
  message. If Slack's answer to the first part does not say where it is (no `ts`, or one not in
  Slack's form), the rest is not sent, and BMeet says how many parts did not go.
- **When something goes wrong** you get one plain line (`--to`, exit 1) or one notification,
  "Follow-up not sent to Slack" (`--auto`), that says what to do: the app is not in that channel
  (invite it), Slack knows no such channel, the token was refused or revoked, the app lacks a
  permission (named), the app's Messages tab is off, Slack asks to slow down (BMeet waits once, as
  long as Slack says when that is 30 s or less; for longer it does not wait and says how long to
  wait before trying again), no network (an answer that breaks off counts as that too), or the
  certificate of `slack.com` could not be checked. A follow-up that stopped half way, for any of
  these, says how many of its parts arrived.
- **What these lines can hold:** every reason, status line and notification goes through one
  function that takes out the token (the saved one, and anything shaped like a Slack token) and
  puts it on one line. `--preview` prints the message itself, with token shapes taken out as
  above; `slack.json` keeps a meeting's file name exactly as it is. Of Slack's answer only a plain
  error code and a permission's name are shown; anything else is "an answer BMeet does not know".
  A failure BMeet did not expect is named by its kind only, never with its message and not as a
  traceback; only an interrupt from the keyboard (Ctrl-C) ends it the way Python does.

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
     was invited to and in its own direct messages with a person. BMeet reads no messages,
     channels or history from Slack; `--check --test` asks only who the token belongs to. It
     cannot post in a channel it is not in: there is no `chat:write.public`.
   - `messages_tab_enabled`: a person's messages from the app appear in the app's *Messages* tab;
     `messages_tab_read_only_enabled` means nobody writes back there (nobody would read it).
   - `token_rotation_enabled: false`: BMeet does not support rotating tokens, and Slack cannot
     turn rotation off again once it is on. If your app has it, make a new app with this manifest.

2. **Install it** (*Install to Workspace*; your workspace may ask an admin to approve) and copy
   the **Bot User OAuth Token** under *OAuth & Permissions*. It starts with `xoxb-`. A token that
   starts with `xoxp-` is your own user's and would write as you: BMeet refuses it.
3. **Give BMeet the token**, on standard input only (a command line is visible to every program).
   On a Mac, to do this in Settings → Sharing, first turn on *Send follow-ups to Slack*, then
   paste the token and press Return or *Save*.

   ```bash
   alias bmeet-slack='~/.local/share/bmeet/venv/bin/python -I ~/.local/share/bmeet/src/bmeet/slack/bmeet-slack'
   bmeet-slack --set-token          # paste the token (it is not shown), then Return
   ```
4. **Turn it on:** `echo on > ~/.config/bmeet/slack` (on a Mac: Settings → Sharing → *Send follow-ups to Slack*).
5. **Your member ID** in `~/.config/bmeet/slack-me`: where `--check --test` sends its test line
   and where automatic follow-ups go. For those, also `echo on > ~/.config/bmeet/slack-auto`
   (on a Mac: *Your member ID* and *Send each follow-up to me by itself* in Settings → Sharing).
6. **Check:** `bmeet-slack --check --test` asks Slack who the token belongs to and sends one line,
   "BMeet can send meeting follow-ups here.", to `slack-me`. With no member ID there, it sends
   nothing and says so. On a Mac, *Test Connection* in Settings → Sharing runs it.
7. **For a channel:** invite the app there once (`/invite @BMeet` in the channel). A private
   channel can only be reached that way.

**Where to find the IDs.** A **member ID** (`U…`, or `W…` in an Enterprise organisation): open the
person's profile in Slack, *⋮* (More) → *Copy member ID*. A **channel's link**: right-click the
channel → *Copy* → *Copy link* (it looks like `https://example-team.slack.com/archives/C0123ABCDEF`;
a link to a message or a thread, with more after the ID, is refused); its ID (`C…`, `G…` for an
older private channel) is also at the bottom of the channel's details.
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
  that person), or a channel's link in one of its two forms, `https://<workspace>.slack.com/archives/<ID>`
  (or `https://slack.com/archives/<ID>`) and `https://app.slack.com/client/<team ID>/<ID>`, with at
  most one `/` after the ID. Nothing else is taken: no user or port, no `?` or `#` (an empty one
  too), no doubled `/`, no space, only ASCII in the workspace's name (capitals are fine). A link
  to a message or a thread (anything after the ID) and anything else are refused before any
  network use.
- Exit 0 when everything was sent; 1 with one line on standard error when not (in English; in the
  interface language with `--localized`); 2 for a wrong command line (`--auto` with `--to` or
  `--preview`, a token on the command line). `--auto` exits 0 when it has nothing to do,
  including when the meeting was already sent by itself. `--check` exits 0 whether or not sending
  is ready: read `ready`.
- `--preview` prints the text BMeet sends, in Slack's `mrkdwn` (`*bold*`, `_italic_`), with each
  mention as `@Name` and `&lt;`, `&gt;`, `&amp;` as the characters they stand for; Slack shows it
  formatted. The replies of a long one follow, each after a line
  `--- reply N of M, in the first message's thread ---`.
- `--check --json` prints one object, and writes nothing:

  ```json
  {"ready": true, "token": true, "workspace": "Example Team", "me": "U0123ABCDEF", "detail": "..."}
  ```

  `workspace` is known only after `--test`. `me` is `slack-me` when that is a member ID, else
  `null` (also when it is empty). Without `--test`, `ready` says that sending is on, a token is
  saved (BMeet does not read it to say so) and `slack-me` is empty or a member ID; `detail` says
  what is wrong otherwise. With `--test` Slack is asked too, and `ready` is `false`, with the
  reason, when Slack refuses the token or the test line: that is what the test is for. It is the
  same as without `--test` only when no line could be sent because `slack-me` is empty. With
  `slack` off it says so and looks at nothing else, the token included. Lines of `slack-people`
  that were skipped are named in `detail` once a token is saved.
- The token is never in a settings file, a command line, a log line, an error or a notification.
  On a Mac it is in your login Keychain (a generic password, service `com.bmeet.bmeet.slack`,
  account `bot`), saved through `security -i` on standard input and read back to make sure the
  new one is there; on Linux in `~/.local/share/bmeet/keys/slack` (`$XDG_DATA_HOME/bmeet` when
  set), mode 0600 in a 0700 folder. BMeet refuses a key file others can read or that is not a
  plain file. A key file that is blank or longer than a token can be, and a saved token that is
  not shaped like a bot token, are "damaged": nothing is sent. As with any saved password, programs
  that run as you can reach it. It goes only to
  `https://slack.com` (or, in the tests, to their own server), in the `Authorization` header,
  with the certificate checked; BMeet does not follow redirects.

## Settings

One value on the first line of a file in `~/.config/bmeet/` (`$XDG_CONFIG_HOME/bmeet` when set);
a missing file means the default. On a Mac, Settings → Sharing writes them (*Edit People…* opens
`slack-people`, made with two commented examples when it is missing).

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
  `Anna-Maria`, nor in an address or inline code; `Anna's` is mentioned with its `'s`. A letter,
  a digit, a combining mark, a joiner or a non-joiner (U+200C) right before or after a name makes
  it part of another word: `Cafe` followed by a combining accent is not `Cafe`.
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

`kind` is `auto` or `asked`. A meeting is its transcript file's exact name: two files whose names
differ in any way are two meetings. Only `auto` entries keep a meeting from being sent by itself
again; a follow-up that stopped half way, after its first part arrived, counts as sent. A
`slack.json` that cannot be read stops automatic sending (with a notification) and is never
written over; asked-for sending goes on without adding to it. Entries already there are kept as
they are. It holds no text of the meeting, only its file name, as it is. The record is written
after Slack accepted the message: if BMeet stops in between, the same meeting can be sent by
itself again.

**Uninstalling.** On a Mac, the uninstaller keeps the token in the Keychain and says so, unless
it runs with `--purge`, which deletes it with the summary keys (when `security` reports a failure,
it names the item as not removed or confirmed and says how to remove it by hand; a failed search
that `security` reports as "not found" goes unmentioned); `slack.json` stays in
`~/.local/share/bmeet` either way. Remove the token first with
`bmeet-slack --remove-token` or in Settings → Sharing (later: in Keychain Access,
`com.bmeet.bmeet.slack`), and delete `slack.json` yourself if you want it gone. On Linux, the
uninstaller of an installed BMeet removes everything in `~/.local/share/bmeet`
(`$XDG_DATA_HOME/bmeet` as the uninstaller sees it) but `meeting-titles.json`, the token file and
`slack.json` with it; uninstalling a checkout removes only `venv`, `src` and the remembered voices
there and leaves both, so remove the token first there too. Revoking the token in
Slack (the app's *OAuth & Permissions*, or removing the app from the workspace) makes it useless
anywhere.

## What it depends on

- `bmeet-summarize --print --json`, the only reader of a meeting's summary
  ([docs/summaries.md](summaries.md#the-contract)).
- Python's standard library (`urllib`, `ssl`), under `python -I`, on macOS and Linux; the
  operating system's or Python's certificates for `slack.com`.
- Slack's Web API, as documented:
  - [`chat.postMessage`](https://docs.slack.dev/reference/methods/chat.postMessage): a member ID as
    `channel` for the app's direct message with that person (its App Home), with `chat:write`
    alone, as the reference describes it (not yet tried in a real workspace); keep a message's text
    within 4,000 characters; `thread_ts` for replies; its errors.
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
answers as Slack does (`BMEET_SLACK_API_BASE`), with every proxy variable at a closed port so that
nothing could reach anyone else; the Keychain is a stand-in `security` program
(`BMEET_SECURITY`), on a Mac only. Both switches are taken only when `BMEET_RUNTIME_ROOT` and
`XDG_CONFIG_HOME` are both set, as in a test (BMeet does not check that they are a test's
folders), and the address only when it is exactly `http://127.0.0.1:PORT`. A run by hand needs the
same: its own `HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `BMEET_RUNTIME_ROOT` and
`BMEET_NOTIFY_LOG`, the address of a server of its own, and the proxies at a closed port.

They cover the request for a channel and a person, the token in the header and nowhere else, a
token written in the meeting sent and previewed as `(token)`, the transcript in no request, every
mention form arriving harmless and web addresses as written, the people file and whole words, the
short, the empty short and the whole summary, tables, parts within the limit and replies only
where the first part went (and only after a `ts` in Slack's form), the two forms of a channel's
link and refused destinations (message links included), each of Slack's answers above and what of
them is shown, an answer that breaks off, the token's shape when saved and when read, damaged,
blank, too long and unreadable keys, reasons and notifications without the token and on one line,
no traceback in the failures they make, `--auto` with its switches, two at once, file names that
differ and a partial send, `--check` and `--check --test` (a refused test line included), the TLS
context, the switches' guard, and that with `slack` off nothing is read or sent. A texts test requires every reason and notification to have its Russian line
(`bmeet/app/bmeettext.py`).

Not covered by any test, because it needs a real Slack workspace: that `chat:write` is enough in
practice, how the message looks in Slack (which addresses it makes clickable, too), and that the
Python BMeet runs trusts `slack.com`'s certificate.
