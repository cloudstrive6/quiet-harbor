#!/usr/bin/env bash
# The singer's tools, pinned: setup.sh sing | ears. Packages by hash, engine by commit, models by SHA-256 (models.txt).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); root=/opt/song
want=${1:?}; case "$want" in sing) folders='^(ace|demucs|ear1|ear2|who)/'; list=requirements.txt ;; ears) folders='^(ear1|ear2)/'; list=requirements.ears.txt ;; *) exit 2 ;; esac
sudo install -d -o "$USER" -m 0755 "$root"
python3.12 -m venv "$root/venv"        # the version the lists are made for; the job's own python3 may be another
"$root/venv/bin/python" -m pip install -q --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: \
  --extra-index-url https://download.pytorch.org/whl/cpu -r "$here/$list"
one() {
  local sum=$1 file="$root/models/$3" url=$4 i
  mkdir -p "$(dirname "$file")"
  for i in 1 2 3 4; do
    if curl -sSfL --proto '=https' --proto-redir '=https' --connect-timeout 20 --max-time 900 --speed-limit 500000 --speed-time 40 -o "$file" "$url" \
       && echo "$sum  $file" | sha256sum -c --quiet - 2> /dev/null; then return 0; fi
    sleep $((i * 15))
  done
  echo "a model file did not arrive"; return 1
}
export -f one; export root
grep -v '^#' "$here/models.txt" | awk -v f="$folders" '$3 ~ f' | xargs -P 6 -L 1 bash -euc 'one "$@"' _
if [ "$want" = sing ]; then
  git init -q "$root/engine"
  for i in 1 2 3; do git -C "$root/engine" fetch -q --depth 1 https://github.com/ace-step/ACE-Step-1.5.git ca1e85fe9430179831e6bc6be790c332190a3866 && break; [ "$i" = 3 ] && exit 1; sleep $((i * 15)); done
  git -C "$root/engine" -c advice.detachedHead=false checkout -q FETCH_HEAD
  mv "$root/models/ace" "$root/engine/checkpoints"
  cp "$root"/engine/acestep/models/turbo/*.py "$root/engine/checkpoints/acestep-v15-turbo/"     # the engine would copy its own model code there itself
  rm -rf "$root/engine/.git"
  # the models need more memory for a moment than a small machine has
  if [ "$(free -g | awk '/^Swap/{print $2}')" -lt 10 ]; then
    sudo fallocate -l 12G /swap-song && sudo chmod 600 /swap-song && sudo mkswap -q /swap-song > /dev/null && sudo swapon /swap-song
  fi
fi
install -m 0644 "$here/singer.py" "$here/again.py" "$here/make.sh" "$root/"
echo "song tools ready"
