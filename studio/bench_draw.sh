#!/bin/bash
# speed test, inside the walls: one finished film, drawn from start to end on this machine
set -euo pipefail
cd "$PWD/draw"; nproc; free -g | sed -n 2p; mkdir -p ../r
s=$SECONDS; node film.mjs self-talk still 0.5,9,20.5,26 1 | sed 's/.*still.jpg/stills/'; echo "stills $((SECONDS-s)) s"; cp out/self-talk/still/*.jpg ../r/
s=$SECONDS; node film.mjs self-talk check 30 | tail -1; echo "check $((SECONDS-s)) s"
s=$SECONDS; node film.mjs self-talk video 1 60 4 final | sed 's/.*final.mp4/film/'; echo "film $((SECONDS-s)) s"
ffprobe -v error -show_entries stream=width,height,avg_frame_rate,nb_frames -of csv=p=0 out/self-talk/final.mp4
