#!/bin/bash
# One take after the other until one passes, inside the sandbox.  make.sh <folder with job.json, reference.wav, songs.json> [machine]
# The first machine works on takes 1 to 4, the second on 5 to 8.
# Two takes, then two more. Leaves result/take.wav and result/voice.json, or exit code 3. SONG_ALL=1 makes all four whatever comes out.
set -uo pipefail
cd "$1"; best=3; n=$(( (${2:-1} - 1) * 4 ))
for takes in $n:$((n + 2)) $((n + 2)):$((n + 4)); do
  export SONG_TAKES=$takes
  for step in plan sing decode hear pick; do
    "${SONG_ROOT:-/opt/song}/venv/bin/python" -I "${SONG_ROOT:-/opt/song}/singer.py" "$step" job.json takes; rc=$?
    [ "$rc" = 0 ] || break
  done
  if [ "$rc" = 0 ]; then best=0; [ "${SONG_ALL:-}" = 1 ] || exit 0
  elif [ "$rc" != 3 ]; then echo "the step $step broke ($rc)"; exit "$rc"; fi
done
exit "$best"
