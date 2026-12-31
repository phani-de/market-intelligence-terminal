# Security policy: Telegram account

The app will use a separate Telegram account that the owner creates only for
this project, never the owner's personal account. It is still highly
confidential. The app is authorised to do exactly one thing with it:

**Read messages from the specific Telegram channels the owner explicitly approves.**

> Status (1 Jan 2027): no account is connected. The security issues found in the
> 1 Jan 2027 review are fixed in code and tested offline with mock data. Do not
> log in until the owner has reviewed the result and completed the checklist below.

Nothing else. Any feature that would need more Telegram permissions or any
other account interaction must stop and get the owner's explicit approval
first, and must not be added to this codebase without it.

## Prohibited (never implemented, never to be added)

1. Sending messages to anyone.
2. Contacting any user, or interacting with the account's or the owner's contacts.
3. Posting, commenting, replying or reacting in any channel or group.
4. Forwarding, editing, deleting or pinning messages.
5. Joining or leaving channels or groups.
6. Changing the profile, username, privacy settings or account information.
7. Reading personal chats, private groups, contacts or conversations.
8. Reading any channel the owner has not explicitly approved.
9. Syncing or exporting contacts.
10. Sharing credentials, tokens, session files or personal data with any external service.
11. Any write operation, even for testing or debugging.
12. Any Telegram action taken because an AI produced an instruction.

## How each control is enforced

| Control | Where | How |
|---|---|---|
| Request allowlist inside the client | `mit/telegram/guard.py` | The Telethon client is replaced by a subclass that refuses every request except: `GetHistoryRequest`, only for a pinned channel (channel id and access hash must both match, at most 100 messages); `GetStateRequest` (logged-in check); and `GetConfigRequest`. Private chats, groups, saved messages and unpinned channels are refused here, not only in the wrapper. With no pinned channels, nothing can be read. |
| Last check before encryption | `mit/telegram/guard.py` | Telethon puts every message for an established session in one outgoing queue. That queue is replaced by one that decodes the actual bytes and applies the same rules when a message enters and again right before it is encrypted. Code that skips the wrapper or the client's own check, wraps one request inside another, imitates a class name or changes a request after it was checked is still refused. Extra connections to other data centres are refused. |
| Separate, minimal login clients | `mit/telegram/guard.py`, `mit/telegram/login.py` | `setup` can only send the sign-in steps. `pin` can only look up usernames the owner added. Neither can read messages, contacts or profiles. |
| No update stream | adapter + login | The client is created with `receive_updates=False`, so Telegram wraps every call in `InvokeWithoutUpdates` and never pushes messages from your private chats or groups to this app. Channels are polled by pinned id instead. Telethon normally fetches the account's profile and pending updates by itself on connect and login; the guarded client switches that off and discards anything pushed anyway. |
| Minimal, read-only adapter | `mit/telegram/readonly.py` | The only run-time module that talks to Telegram with the account. Its code calls four client methods: `connect`, `is_user_authorized`, `iter_messages`, `disconnect`. No send, forward, edit, delete, pin, react, join/leave, profile, contacts, dialog-listing or event-handler code exists. |
| Guarded client | `_ReadOnlyClient` in the adapter | Wraps the Telethon client. Any other attribute raises `PermissionError`. `iter_messages` accepts only the pinned allowlisted peers, with `limit` 1–100 and a `min_id`, and no other options. The raw client can't be read off the wrapper by name. |
| Explicit allowlist, pinned to ids | `telegram_allowlist.json` in the local folder | The owner adds usernames, then `pin` shows each channel's title and asks for confirmation. Only broadcast channels are accepted (not groups or users). The channel id and access hash are pinned; at run time no username is looked up, so a renamed or taken-over username can't redirect reads. |
| No discovery | adapter + tests | No `get_dialogs`/`iter_dialogs`, no scanning of chats. Tests fail if these appear anywhere in the package. |
| Fail closed | adapter | Empty or unpinned allowlist: the reader refuses to start. A message whose channel id isn't exactly the pinned id, or that lacks an id or date, is dropped and only a count is logged. A session that isn't authorised stops the reader; it never prompts for a phone number or code. |
| Login done only by the owner, on their PC | `mit/telegram/login.py` | Run by hand. Uses Telegram's code login; never creates an account (an unknown number stops). Phone, code, 2FA password and api_hash are typed with hidden input and never printed or logged. |
| Secrets kept local and protected | `mit/telegram/secure_store.py` | Stored in `%LOCALAPPDATA%\market-intelligence-terminal` (Windows) or `~/.config/market-intelligence-terminal`, never in the repo (the code refuses a folder inside it). On Windows the credentials file is encrypted with DPAPI, tied to the Windows user. On macOS/Linux it is mode 0600 (owner-only, not encrypted). `Credentials` hides its values in any printout. |
| Nothing uploaded | `.gitignore` + tests | `*.session`, `*.dpapi`, `telegram_credentials*`, `telegram_allowlist*` and `.env` are ignored; a test checks this. Session data is never sent to any service. |
| Downstream code gets sanitised data only | `TgMessage` → `mit/telegram/mock.py:to_items` | The classifier, dashboard and AI agents receive only channel id, username, message id, time, text and link. Control and bidi characters are stripped and text is capped at 4,000 characters. They never get the client, session or credentials. |
| Automated checks | `tests/test_telegram_readonly.py`, `tests/test_telegram_guard.py` | Every request type in the installed Telethon is checked against the allowlists. Other tests cover private chats, groups, disguised and wrapped requests, wrapper bypasses, requests changed after checking, and the full connect, read, sign-in and pin flows offline. Static checks fail if a forbidden Telethon method appears in the package, if Telethon is imported outside the adapter, the guard and the login tool, if other code touches Telethon's internals, or if a secret variable is passed to `print`/logging. `tests/conftest.py` makes any real connection an error and hides the real Telegram folder from tests. If Telethon is missing the tests fail instead of being skipped. Install `requirements-dev.txt` and run `python -m pytest` before and after every change to the Telegram code. |
| Local dashboard API | `mit/api.py` | Listens on 127.0.0.1 only. Refuses any Host other than `127.0.0.1` or `localhost` (stops DNS rebinding), refuses API calls and changes coming from other websites, and can't be shown inside another page. |
| AI stays on this computer | `mit/ai/provider.py` | The Ollama address must be exactly `127.0.0.1` or `localhost`, and prompts never go through a proxy. |
| No weakening of system security | whole repo | The app never changes Windows security settings and never disables or bypasses TLS verification. |

## Known limitations

A Telegram user session is technically capable of everything the account can
do. Application code can't remove that capability from the session itself.
That is why the safeguards are layered: minimal code, a guard around the
client, a pinned allowlist, fail-closed checks, local-only protected secrets,
code review and automated tests. Keep these in mind:

- The guard runs inside the app. It stops mistakes and bypasses in the app's own
  code, but not hostile code running as your Windows user, which could replace
  the guard or use the session with another program.
- The guard relies on Telethon internals, so Telethon is pinned to 1.46.0. Don't
  upgrade it without reviewing `guard.py` and running the full test suite.
- All of this has been tested offline only. The first real login will be the first
  time it meets Telegram's servers; if something unexpected is needed it will be
  refused, and the login will fail rather than widen access.
- The dashboard has no login. Other programs on this PC can read stored news and
  holdings through it (they could also read the database file directly).
- Anyone who can run code as your Windows user can decrypt the DPAPI file and
  use the session. Protect your PC account.
- To revoke access at any time: Telegram app > Settings > Devices > terminate
  the session, then `python -m mit.telegram.login forget`.
- Only install this project's dependencies from the files in this repo, and
  review changes to everything in `mit/telegram/` (above all `guard.py`, `readonly.py`,
  `login.py` and `secure_store.py`) before you pull them.

## Development uses mock data only

`python -m mit.cli serve --mock` replays saved public posts (made-up channel
ids, `mock/telegram_channels.json`) through the real read-only reader, with a
mock client that has only the four allowed calls. The mock includes a channel
that is not on the allowlist and a message that claims another channel's id;
both are dropped. No account is used.

## Account mode is off until you approve

The live terminal reads Telegram through public `t.me/s/<channel>` previews
(no account) for the channels you switch on in Settings. The account reader
must be used only when **all** of these are true. The code enforces 2 and 3
(saved credentials, a pinned channel and the variable); 1 is up to you:

1. You have reviewed the security changes and completed the checklist below.
2. You installed `requirements-telegram.txt` and ran `python -m mit.telegram.login setup`, `allow` and `pin` yourself.
3. You start the terminal with the environment variable `MIT_TELEGRAM_ACCOUNT=approved`.

The dashboard cannot add account channels or log in; only the login tool in
your own terminal can.

## The separate account

The owner chose (1 Jan 2027) to use a separate Telegram account for this app,
not the personal one. That way, even the worst case (a stolen session file or
a bug) exposes only an account that holds nothing private. Setting it up is
done by the owner, by hand, in the official Telegram app:

1. Create a new Telegram account with a phone number other than your personal one.
2. In the Telegram app on that account, join only the news channels you want read. The terminal never joins channels.
3. Turn on two-step verification (Settings > Privacy and Security).
4. Leave it with no contacts and no private chats.
5. Signed in as that account, create the API ID and hash at my.telegram.org.
6. Only after the checklist below: `pip install -r requirements-telegram.txt`, then
   `python -m mit.telegram.login setup` with that account's number, then `allow` and `pin` the channels.

Telegram may limit new accounts that use API clients; if that happens it
affects only this separate account.

## Review checklist before connecting an account

- [ ] You have read "Known limitations" and approved the security changes of 1 Jan 2027.
- [ ] Read `mit/telegram/readonly.py`, `mit/telegram/guard.py`, `mit/telegram/login.py` and `mit/telegram/secure_store.py`.
- [ ] `python -m pytest` passes on your PC with `requirements-dev.txt` installed and no Telegram tests skipped.
- [ ] `python -m mit.cli serve --mock` looks right.
- [ ] Use the separate Telegram account (chosen 1 Jan 2027), never your personal one: see "The separate account" above.
- [ ] Two-step verification is on for that account.
- [ ] You created the API ID and hash yourself at my.telegram.org.
- [ ] `python -m mit.telegram.login show` lists only channels you approve, each pinned.
- [ ] `git status` shows nothing from `%LOCALAPPDATA%\market-intelligence-terminal`.
- [ ] After connecting, Telegram > Settings > Devices shows exactly one new session.
