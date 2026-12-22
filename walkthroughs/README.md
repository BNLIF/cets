# Walkthroughs

Playable training for the HWDB Explorer (#276): pictures of the real pages with the next click ringed. The reader clicks it, or presses Play. The Explorer lists them under More → Walkthroughs.

| File | What it is |
| --- | --- |
| `topics/<topic>.py` | One topic: title, area, summary, steps, example data. |
| `recorder.py` | Runs a topic in a headless browser and takes the pictures. |
| `snapshot.py` | Fetches the examples from HWDB's dev into `tmp/walkthroughs-hwdb.json`. Reads only. |
| `dev.py` | HWDB's dev as the topics see it: the snapshot, and the reader's practice items beside it. |
| `steps.py` | `fill`, `tick`, `pick`, `attach`, `click`, `press`, `go`: what a step does before its picture. |

The pages are `explore/walkthroughs.py`, two templates and `walkthrough.js` / `.css` in the explore app.

## The data

Every topic shows HWDB's **dev**, with real types, positions, tests and items (Chao 2026-12-22). Only the issues, which exist on production alone, are invented, and their titles say "Example:".

- Once, and when a topic needs something new: add it to `TYPES` or `ITEMS` in `snapshot.py` and run `python -m walkthroughs.snapshot`. It asks for an FNAL sign-in. People's names are replaced; the file is not committed.
- The hierarchy, the lists of items, test values, plans and positions come from the local `db.sqlite3`, opened read only.
- What is in neither raises `NotInSnapshot`. Do not invent it.
- A topic writes only to practice items (`Dev.own`), PIDs from 90001 up, which HWDB does not have. A write to a real item stops the recording.

## Record

Once: `pip install playwright && playwright install chromium`. Not in `requirements.txt`: the server does not need it.

    python manage.py test walkthroughs.recorder                  # every topic
    python manage.py test walkthroughs.recorder -k ship_a_box    # one, about a minute
    python manage.py test walkthroughs.recorder.ship_a_box.test_laptop    # one size, while writing it

One size alone, or a run that failed, stays in `.new-<topic>/` to look at. The recording goes to `tmp/walkthroughs/<topic>/` (`CETS_WALKTHROUGH_DIR` to change it), which git ignores. Look at it on the local server before copying it.

A step whose control is gone fails, says which, and leaves the last recording in place. A change that keeps the controls does not fail; record again to refresh the pictures.

## Copy to the server

After the pages it shows are deployed:

    tools/push_walkthroughs.sh <host>:<checkout>/tmp/walkthroughs [topic ...]

No restart is needed.

## Write a topic

A page that asks for something `Dev` does not do: add it to `dev.py` if other topics would use it, or to a subclass in the topic.

Copy `topics/ship_a_box.py`. It has:

- `TITLE`, `AREA` (a group of the list, `AREAS` in `explore/walkthroughs.py`), `SUMMARY`, `START` (the first page), `ORDER` (its place in the area).
- `STEPS`: `(chapter, title, what to say, what to fill, what to mark, what to click)`. Marks and clicks are Playwright selectors. The last step clicks nothing.
  - Something to fill, mark or click that differs on a phone: `{"laptop": …, "phone": …}`.
  - A seventh item, a list like the fill, is done in place of the click: for a click that would leave the Explorer or print.
- `setup()`: makes the mirror's rows and returns the `Dev`.
- `check(test, dev)`: what the steps must have written.

A topic that writes says in its first caption that it is practice. People are made up, with `example.org` addresses. A sub-topic is a run of steps with the same `chapter`.
