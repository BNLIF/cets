"""Open issues from a file (#273 — Chao 2026-12-19).

For a list of issues that exists elsewhere — the table of outstanding
technical issues of a talk — to be entered in one go, each opened as of
the list's own date so the Timeline starts there. The file is a ``.csv``
with a header line and these columns, in any order:

- ``consortium`` — a production table's name as the Production page has it
  ("FD-HD APA"), or ``Others``;
- ``title``;
- ``impacts`` — any of Design, Production, Shipping, Installation, parted
  by "/" or ",";
- ``status`` — Needs discussion (also when left empty), Under
  investigation, Almost understood, Solution found, Completed, Not an
  issue;
- ``responsible`` — a name, or a login's FNAL username;
- ``description`` — Markdown;
- ``links`` — "label | https://…", one a line or parted by ";".

The whole file is read first: with anything wrong in it nothing is opened
and every fault is listed. An issue whose consortium has one of the same
title already is passed over, so the file can be read again. The issues
are their opener's to edit (``--by``), and a status' date can be changed
on an issue's page afterwards. A file of the collaboration's own matters
is kept out of the repository.

    python manage.py import_issues talk.csv --by <fnal username> --date 2026-11-16
    python manage.py import_issues talk.csv --by <fnal username> --date 2026-11-16 --dry-run
"""
import csv
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from explore import issues


class Command(BaseCommand):
    help = "Open issues from a .csv file, each as of a given date."

    def add_arguments(self, parser):
        parser.add_argument("file", help="the .csv file")
        parser.add_argument("--by", required=True, help="who opens them: an FNAL username, without fnal:")
        parser.add_argument("--date", required=True, help="the day they are opened as of, YYYY-MM-DD")
        parser.add_argument("--dry-run", action="store_true", help="read the file and say what would be opened")

    def handle(self, *args, **opts):
        try:
            day = datetime.strptime(opts["date"], "%Y-%m-%d").date()
        except ValueError:
            raise CommandError("--date is a day, YYYY-MM-DD.")
        if day > timezone.localdate():
            raise CommandError("--date is today or before.")
        try:
            with open(opts["file"], newline="", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                missing = [c for c in ("consortium", "title") if c not in (reader.fieldnames or [])]
                if missing:
                    raise CommandError(f"The file has no column {' or '.join(missing)}.")
                rows = list(reader)
        except OSError as e:
            raise CommandError(f"The file could not be read: {e}")
        found, errors = issues.read_import(rows)
        if errors:
            raise CommandError("Nothing opened:\n" + "\n".join(errors))
        if opts["dry_run"]:
            for f in found:
                self.stdout.write(f"{issues.STATUS_LABEL[f['status']]:<20} {f['fields']['title']}")
            self.stdout.write(f"{len(found)} issues read, none opened (--dry-run).")
            return
        opened, skipped = issues.import_issues(found, opts["by"].removeprefix("fnal:"), day)
        self.stdout.write(self.style.SUCCESS(f"{opened} issues opened as of {day}, {skipped} already there."))
