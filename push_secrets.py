"""Send the publisher's secrets from this PC to the repo. Values go through stdin and are never printed.

  python push_secrets.py            says which names are present here, sends nothing
  python push_secrets.py --send     sends them, then checks the names on the repo

private/local.json: {"repo": "<owner>/<repo>", "vault": "<Credential Manager prefix, ends in />"}
private/config.json: the CONFIG object (see README). STATE_KEY is made once, on the first --send, and kept in the vault:
losing it loses the post record. A STATE_KEY already on the repo is never replaced.
The target must be the repo this folder pushes to. The posting switch is not touched here.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from harbor.core import SECRETS, Stop, read_config

HERE = Path(__file__).resolve().parent
OPTIONAL = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")


def run(args, data: bytes | None = None) -> tuple[int, bytes]:
    r = subprocess.run(args, input=data, capture_output=True)
    return r.returncode, r.stdout


def push(repo: str, vault: str, config: str, send: bool, read, write, run=run) -> None:
    read_config(config)                             # refuses a half-filled file
    values = {"CONFIG": json.dumps(json.loads(config), separators=(",", ":"))}
    for k in (*SECRETS, *OPTIONAL):
        values[k] = read(vault + k)
    missing = [k for k in SECRETS if not values[k]]
    for k in (*SECRETS, *OPTIONAL):
        print(f"{k}: {'present' if values[k] else 'missing'}")
    if missing:
        raise SystemExit("Not sent: a required secret is missing.")
    if not send:
        return print("Nothing sent. Add --send to send.")
    code, out = run(["git", "remote", "get-url", "origin"])
    m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?\s*$", out.decode())
    if code or not m or m[1].casefold() != repo.casefold():
        raise SystemExit("Not sent: private/local.json and the git remote name different repos.")
    code, out = run(["gh", "secret", "list", "--repo", repo, "--json", "name", "--jq", ".[].name"])
    if code:
        raise SystemExit("Not sent: the repo's secret names could not be read.")
    there, key = "STATE_KEY" in out.decode().split(), read(vault + "STATE_KEY")
    if there and not key:
        raise SystemExit("Not sent: the repo has a STATE_KEY and this PC does not. A new one would make the post record unreadable.")
    if not key:
        from cryptography.fernet import Fernet
        key = Fernet.generate_key().decode()
        write(vault + "STATE_KEY", key)
        if read(vault + "STATE_KEY") != key:
            raise SystemExit("STATE_KEY could not be kept, so nothing was sent.")
    if there:
        print("STATE_KEY: already on the repo, left as it is")
    else:
        values["STATE_KEY"] = key
    names = [k for k, v in values.items() if v]
    for k in names:
        if run(["gh", "secret", "set", k, "--repo", repo], values[k].encode())[0]:
            raise SystemExit(f"{k}: GitHub refused it. Stopped.")
        print(k, "sent")
    code, out = run(["gh", "secret", "list", "--repo", repo, "--json", "name", "--jq", ".[].name"])
    if code or set(names) - set(out.decode().split()):
        raise SystemExit("Some names are not on the repo.")
    print("All names are on the repo.")


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--send"]):
        raise SystemExit(__doc__)
    import pc_vault
    conf = json.loads((HERE / "private" / "local.json").read_text(encoding="utf-8"))
    try:
        push(conf["repo"], conf["vault"], (HERE / "private" / "config.json").read_text(encoding="utf-8"), "--send" in sys.argv, pc_vault.read, pc_vault.write)
    except Stop:
        raise SystemExit("private/config.json is not complete.") from None
