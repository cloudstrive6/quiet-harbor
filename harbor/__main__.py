"""python -m harbor tick | dry-run | check | status | init | repair | resume-facebook | catch-up | crashed"""
from __future__ import annotations

import os
import sys

from .core import SECRETS, Clock, Stop, log


def main(argv, env, http=None, clock=None) -> int:
    from .net import http as real
    from .publisher import Publisher, telegram
    http, clock = http or real, clock or Clock()
    tg = (env.get("TELEGRAM_BOT_TOKEN", "").strip(), env.get("TELEGRAM_CHAT_ID", "").strip())
    cmd = argv[0] if argv else ""
    if cmd == "crashed":            # a step before or during the run failed; the run is red either way
        if all(tg) and telegram(http, *tg, "The publisher run failed. Open the latest run of the publish workflow."):
            log("alert_sent")
        else:
            log("alert_not_sent")
        return 0
    from .core import Box, read_config
    from .store import Store
    try:
        cfg = read_config(env.get("CONFIG", ""))
        store = Store(http, env["GITHUB_REPOSITORY"], env.get("GH_TOKEN", ""), Box(env.get("STATE_KEY", "")), clock)
        if cmd == "init":
            store.create()
            log("state_created")
            return 0
        if cmd == "repair":
            store.repair()
            log("repaired")
            return 0
        pub = Publisher(store, cfg, {k: env.get(k, "").strip() for k in SECRETS}, http, clock,
                        env.get("PUBLISH_ENABLED", "") == "yes", tg if all(tg) else None, env.get("GITHUB_EVENT_NAME", ""))
        run = {"tick": pub.tick, "dry-run": pub.dry_run, "check": pub.check, "status": pub.status, "resume-facebook": pub.resume_facebook,
               "catch-up": lambda: pub.catch_up(env.get("PLATFORM", "").replace("all", ""))}
        if cmd not in run:
            print(__doc__)
            return 2
        return run[cmd]()
    except Stop as e:
        log(e.code)
        return 1
    except Exception as e:          # the text of an error can hold a link or a login, so only its place is shown
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        print("run_failed", os.path.basename(tb.tb_frame.f_code.co_filename), tb.tb_lineno, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
