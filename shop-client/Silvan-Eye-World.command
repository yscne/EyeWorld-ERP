#!/usr/bin/env bash
HQ_URL="${1:-http://100.87.1.30:8001}"

if [ -x "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" ]; then
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --app="$HQ_URL" >/dev/null 2>&1 &
elif [ -x "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge" ]; then
  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge" --app="$HQ_URL" >/dev/null 2>&1 &
else
  open "$HQ_URL"
fi
