# quiet-harbor

Posts one finished vertical video per time slot to YouTube Shorts, Facebook Reels, Instagram Reels and TikTok, from
GitHub Actions. Everything that says whose channel it is lives in the repo secrets.

**Posting is off until the repo variable `PUBLISH_ENABLED` is exactly `yes`.** With it off, a run only says what it would do.

## How it works

- **Queue.** Each video is a draft release (`q-<id>`). Drafts and their files are only served to people who can push here,
  and Meta can still fetch the video through a signed link that dies within the hour, which an encrypted file could not
  offer. Titles, captions and checksums are encrypted (`item.enc`). Never publish these releases.
  A release's name is `hold`, `ready` or `used`. It turns to `used` before anything is sent.
- **Record.** `state.enc` is encrypted and saved before every step that cannot be undone. If two runs overlap, the second
  one's save is refused and it stops before posting. Finished videos shrink to a few hashes after a day, then to their id.
- **Slots.** Local hours from `CONFIG`, so clock changes are handled. A slot can be claimed up to 3 hours late, by one
  item, which then has 3 hours of its own to go out everywhere.
- **No double posts.** The accounts are searched for the same words before every try, the first too, and an intent is
  saved. If the outcome is not known, the platform is asked. Each platform gets two tries per video, then stops and
  alerts, without touching the others. TikTok gets no second try once its poster has taken the post, whatever it reports.
- **After posting.** Each post is looked up. A Facebook reel is also opened logged out next to a reel known to be public;
  if ours says it is unavailable, twice, while the other one plays, Facebook posting stops until `resume-facebook` is
  run. A page that says neither only gives an alert.
- **Alerts** go to the Telegram bot in the secrets. They are kept in the record until
  sent, so a run that dies does not lose them. Without a bot, the run fails so that it is seen.

## Commands (Actions, publish, Run workflow)

`tick` (default), `dry-run`, `check` (read-only test of all logins), `status`, `init` (once, in a new repo with an empty
queue), `resume-facebook`, `repair` (see below), `catch-up` (posts the oldest video of the last 7 days on platforms where
it was never tried; pick one platform or all; one video per run; uncertain ones are never touched).

## Lost record

`state_missing`, or `record_behind` when an older `state.enc` was put back: nothing is posted. Best is to put back the
newest `state.enc` from the git history. If that is not possible, delete a damaged file if there is one, run `repair`,
which counts every `used` release as posted for ever, keeps slots that have begun shut, and sends an alert with the ids it
added. Look whether each of those is on the accounts. A lost `STATE_KEY` also makes the
waiting items unreadable, so those must be queued again.

## Is it alive?

- The first run in each slot makes a commit named `slot`, even when the queue is empty. A watcher elsewhere can read its
  time: none for 12 hours means that both timers are dead or that runs fail.
- Two slots in a row opened by the backup schedule give an alert that the outside timer is dead.
- GitHub stops schedules after 60 days without a commit, so a quiet repo gets one commit a month, also with posting off.

## Settings

Secrets: `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`, `META_PAGE_ACCESS_TOKEN`, `META_PAGE_ID`,
`META_IG_USER_ID`, `POSTFORME_API_KEY`, `STATE_KEY`, `CONFIG`, and optionally `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

`CONFIG` is one JSON object with exactly these fields: `label` (name used in alerts), `timezone`, `slot_hours`,
`yt_handle`, `fb_page_name`, `ig_username`, `tiktok_name`, `fb_control_url` (a reel known to be public),
`meta_app_live` (set to `true` by hand once the Meta app is Live; there is no known API for it), `banned_words`.

On a PC, `private/config.json` holds `CONFIG` and `private/local.json` holds `{"repo": "...", "vault": "..."}`. The
folder is never tracked. `python push_secrets.py --send` sends everything to the repo that `origin` points at, and never
replaces a `STATE_KEY` that is already there.

## Queue a video

`python enqueue.py add video.mp4 meta.json --cover cover.jpg` (fields are described at the top of `enqueue.py`).
The file must be exactly 60 fps with its index first (ffmpeg `-movflags +faststart`). Hashtags are added to every caption but Facebook's. `python enqueue.py list` shows the queue.

The tall cover on the YouTube Shorts tab has no API and is set by hand in Studio.

## Go live

Run in this folder, in Git Bash. Stop at the first step that does not end as described.

0. Ready first: the owner's go-ahead for a public repo; `gh auth status` shows the right account; `private/config.json` has a
   real `fb_control_url`, and `meta_app_live` is `true` only if the Meta app is Live. Then set these for all steps:

       PY=.venv/Scripts/python; REPO=$($PY -c "import json; print(json.load(open('private/local.json'))['repo'])")
       go() { gh workflow run publish.yml --repo "$REPO" -f command="$1" && sleep 15 &&
              ID=$(gh run list --repo "$REPO" --workflow publish.yml --event workflow_dispatch --limit 1 --json databaseId --jq '.[0].databaseId') &&
              { gh run watch "$ID" --repo "$REPO" --exit-status >/dev/null; echo "exit $?"; gh run view "$ID" --repo "$REPO" --log | grep -F "Run" | tail -20; }; }

1. **Scan.** `git status --short` (prints nothing), then `$PY tools/scan.py` (must say `clean`), then
   `git log --format='%an %ae %ad %cd' | sort -u` (only the bot, every time ends in `+0000`), then
   `cp tools/pre-push .git/hooks/pre-push`.
2. **Create the repo.** `gh repo create "$REPO" --public`
3. **Push.** `git remote add origin "https://github.com/$REPO.git"`, then `git push -u origin main`, then at once
   `gh workflow disable publish.yml --repo "$REPO"`, so the backup schedule does not run without secrets. (If it is not found yet,
   wait a few seconds and repeat.) Wait for the tests: `gh run list --repo "$REPO" --workflow tests.yml` must say `success`.
4. **Secrets.** `$PY push_secrets.py` (every name `present`; the two Telegram ones may be missing), then
   `$PY push_secrets.py --send` (must end with `All names are on the repo.`).
5. **Init.** `gh variable list --repo "$REPO"` must not show `PUBLISH_ENABLED`. Then `gh workflow enable publish.yml --repo "$REPO"`
   and `go init` (`state_created`), then `git pull --rebase`. Once only, never again.
6. **Check.** `go check` must exit 0 with four times `login_ok`, then `control_visible` and `telegram_ok`. It exits 1 while the
   Meta app is not Live.
7. **Dry run.** Queue the first videos with `enqueue.py add` (below), then `go dry-run`: four times `would_post`.
8. **Clock.** Set up the outside timer (next section) and use its test button. A new run must appear in
   `gh run list --repo "$REPO" --workflow publish.yml` and say `switch_off_dry_run`.
9. **On, only after the owner's yes.** `gh variable set PUBLISH_ENABLED --repo "$REPO" --body yes`. The next run posts if a slot
   began less than 3 hours ago, else at the next slot. Off again: the same with `--body no`.

## Outside timer

`POST /repos/<owner>/<repo>/actions/workflows/publish.yml/dispatches` with body `{"ref":"main"}`, at each slot and again
20 minutes later, in the slot time zone. Headers: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`,
`Content-Type: application/json`. The token is made by the owner and needs Actions read and write on this repo only. Any 2xx
answer is good. Turn on its e-mails for failed calls.

## Tests

`python -m unittest discover -s tests` uses a pretend internet and clock (about 3 minutes). `python tests/breaks.py` breaks one
rule at a time in a copy and checks that the tests notice (several minutes, `python tests/breaks.py TikTok` for some). `python tools/scan.py` looks for names, logins
and places; run it before every push (`cp tools/pre-push .git/hooks/`). The bot commits to `main`, so pull before a push.

## The studio (`studio/`, `.github/workflows/studio.yml`)

Makes the films and queues them, with no PC and no person. **Off until `enabled` in `studio.json` is `true`**; "Run workflow" with
`force` starts one watched run while it is off. It never posts: the switch above decides that alone.

- **Steps.** write (writer and critic), build (animator, then composer), render, finish (join and measure), judge (blind panel and
  craft reviewer, who never see how it was made), decide, queue. Each run resumes the oldest open film from its last finished step.
- **Clock.** Its own hourly schedule is only a backup, since GitHub drops most of those starts. The poster's outside timer wakes it at every
  slot, and a clean run that had work starts the next one.
- **Limits** (top of `studio/pipe.py`): 14 AI calls and 600 minutes of model time per film, 2 tries per step, 2 renders per version, 1 fix
  round, 3 waits for a usage limit. `studio.json` caps new films and model minutes per 24 hours, and the number waiting.
- **What stops a film.** Anything unsafe, misleading, copied or broken, whatever its scores. A low score alone gets one fix round, then
  the better version goes out with the owner's standing words on its record.
- **Private parts.** Briefs, drawing kit, music engine, stories and films are in one encrypted draft release named `studio` (`store.py`).
  `studio.json` pins the kit by its SHA-256. Never publish that release. Logs say only which step ran; the reasons are in the store.
- **Walls.** AI-written code runs as another user, without network, keys or the rest of the machine (`sandbox.sh`, `walls.sh`), and the
  walls are tested at the start of every job. The builder's Claude login stays outside them (`proxy.py`).
- **Extra secrets:** `CLAUDE_CODE_OAUTH_TOKEN`, from `claude setup-token`, one made for this repo alone; and `BOX_KEY`, random text of 32 characters
  or more, not the `STATE_KEY`. It seals bundles between the jobs of one run and may be replaced at any time between runs.
