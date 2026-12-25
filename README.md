# quiet-harbor

Posts one finished vertical video per time slot to YouTube Shorts, Facebook Reels, Instagram Reels and TikTok, from
GitHub Actions. Everything that says whose channel it is lives in the repo secrets.

**Posting is off until the repo variable `PUBLISH_ENABLED` is exactly `yes`.** With it off, a run only says what it would do.

## How it works

- **Queue.** Each video is a draft release (`q-<id>`). Drafts and their files are only served to people who can push here,
  and Meta can still fetch the video through a signed link that dies within the hour, which an encrypted file could not
  offer. Titles, captions and checksums are encrypted (`item.enc`). Never publish these releases.
- **Record.** `state.enc` is encrypted and saved before and after every step. If two runs overlap, the second one's save
  is refused and it stops before posting. Losing `STATE_KEY` loses the record.
- **Slots.** Local hours from `CONFIG`, so clock changes are handled. A slot can be used up to 3 hours late, by one item.
- **No double posts.** An intent is saved before each try. If the outcome is not known, the platform is asked. Each
  platform gets two tries per video, then stops and alerts, without touching the others.
- **After posting.** Each post is looked up. A Facebook reel is also opened logged out next to a reel known to be public;
  if ours is hidden, Facebook posting stops until `resume-facebook` is run.
- **Alerts** go to the Telegram bot in the secrets. Without one, the run fails so that it is seen.

## Commands (Actions, publish, Run workflow)

`tick` (default), `dry-run`, `check` (read-only test of all logins), `status`, `init` (once, makes the empty record),
`resume-facebook`.

## Settings

Secrets: `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`, `META_PAGE_ACCESS_TOKEN`, `META_PAGE_ID`,
`META_IG_USER_ID`, `POSTFORME_API_KEY`, `STATE_KEY`, `CONFIG`, and optionally `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

`CONFIG` is one JSON object with exactly these fields: `label` (name used in alerts), `timezone`, `slot_hours`,
`yt_handle`, `fb_page_name`, `ig_username`, `tiktok_name`, `fb_control_url` (a reel known to be public),
`meta_app_live` (set to `true` by hand once the Meta app is Live; there is no known API for it), `banned_words`.

On a PC, `private/config.json` holds `CONFIG` and `private/local.json` holds `{"repo": "...", "vault": "..."}`. The
folder is never tracked. `python push_secrets.py --send` sends everything.

## Queue a video

`python enqueue.py add video.mp4 meta.json --cover cover.jpg` (fields are described at the top of `enqueue.py`).
Hashtags are added to every caption but Facebook's. `python enqueue.py list` shows the queue.

The tall cover on the YouTube Shorts tab has no API and is set by hand in Studio.

## Outside timer

`POST /repos/<owner>/<repo>/actions/workflows/publish.yml/dispatches` with body `{"ref":"main"}`, at each slot and again
20 minutes later, in the slot time zone. The token needs Actions read and write on this repo only.

## Tests

`python -m unittest discover -s tests` uses a pretend internet and clock. `python tools/scan.py` looks for names, logins
and places; run it before every push (`cp tools/pre-push .git/hooks/`). The bot commits to `main`, so pull before a push.
