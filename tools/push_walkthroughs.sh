#!/bin/bash
# Copy the walkthroughs recorded here to the server, each topic replaced whole; topics recorded elsewhere stay.
#   tools/push_walkthroughs.sh <host>:<checkout>/tmp/walkthroughs [topic ...]
# Run it after the pages it shows are deployed.
set -euo pipefail
target="${1:?usage: $0 <host>:<folder> [topic ...]}"; shift
from="${CETS_WALKTHROUGH_DIR:-$(cd "$(dirname "$0")/.." && pwd)/tmp/walkthroughs}"
cd "$from"
[ $# -gt 0 ] || set -- */
for topic in "$@"; do
  topic="${topic%/}"
  [ -f "$topic/steps.json" ] || { echo "$from/$topic: not a recording" >&2; exit 1; }
  chmod -R a+rX "$topic"       # the web server's user reads it there
  rsync -rtp --delete --delay-updates "$topic" "$target/"
  echo "copied $topic"
done
