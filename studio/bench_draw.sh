#!/bin/bash
# speed test: one finished film, drawn from start to end on this machine
set -euo pipefail
cd "$1/draw"; nproc; free -g | sed -n 2p
s=$SECONDS; npm init -y > /dev/null; npm install --no-audit --no-fund --silent playwright@"$2"; npx playwright install --with-deps chromium-headless-shell > /dev/null 2>&1; echo "setup $((SECONDS-s)) s"
s=$SECONDS; node film.mjs self-talk still 0.5,9,20.5,26 1 | sed 's/.*still.jpg/stills/'; echo "stills $((SECONDS-s)) s"; mkdir -p "$1/r"; cp out/self-talk/still/*.jpg "$1/r/"
s=$SECONDS; node film.mjs self-talk video 1 60 4 final | sed 's/.*final.mp4/film/'; echo "film $((SECONDS-s)) s"; ffprobe -v error -show_entries stream=width,height,avg_frame_rate,nb_frames -of csv=p=0 out/self-talk/final.mp4
