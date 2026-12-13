#!/bin/bash
# Bring a standby checkout in step with a deploy on the serving host: the
# code, its packages and the static files. Run by hand on the standby.
#
#   tools/standby_update.sh
#
# No migrate and no restart: the standby's database is the serving host's
# nightly copy, already migrated there, and its service is off. A host
# whose service runs is deployed the usual way (README), so this refuses.
set -euo pipefail

cd "$(dirname "$0")/.."
if systemctl is-active --quiet cets.service; then
    echo "cets.service is running on this host: deploy it the usual way (README)" >&2
    exit 1
fi

git pull --ff-only
venv/bin/pip install --quiet -r requirements.txt
venv/bin/python manage.py collectstatic --noinput
git log -1 --format='now at %h (%cd)' --date=short
