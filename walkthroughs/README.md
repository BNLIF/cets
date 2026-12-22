# Walkthroughs

Playable training for the HWDB Explorer (#276): pictures of the real pages with the next click ringed. The reader clicks it, or presses Play. The Explorer lists them under More → Walkthroughs.

| File | What it is |
| --- | --- |
| `topics/<topic>.py` | One topic: title, area, summary, steps, example data. |
| `recorder.py` | Runs a topic in a headless browser and takes the pictures. |
| `fake_hwdb.py` | The stand-in for HWDB. What a page writes is what it reads back. |
| `steps.py` | `fill`, `tick`, `attach`, `day`: what a step does before its picture. |

The pages are `explore/walkthroughs.py`, two templates and `walkthrough.js` / `.css` in the explore app.

## Record

Once: `pip install playwright && playwright install chromium`. Not in `requirements.txt`: the server does not need it.

    python manage.py test walkthroughs.recorder                  # every topic
    python manage.py test walkthroughs.recorder -k ship_a_box    # one, about a minute

The recording goes to `tmp/walkthroughs/<topic>/` (`CETS_WALKTHROUGH_DIR` to change it), which git ignores. Look at it on the local server before copying it.

A step whose control is gone fails, says which, and leaves the last recording in place. A change that keeps the controls does not fail; record again to refresh the pictures.

## Copy to the server

After the pages it shows are deployed:

    tools/push_walkthroughs.sh <host>:<checkout>/tmp/walkthroughs [topic ...]

No restart is needed.

## Write a topic

Copy `topics/ship_a_box.py`. It has:

- `TITLE`, `AREA` (a group of the list, `AREAS` in `explore/walkthroughs.py`), `SUMMARY`, `START` (the first page).
- `STEPS`: `(chapter, title, what to say, what to fill, what to mark, what to click)`. Marks and clicks are Playwright selectors. The last step clicks nothing.
- `setup()`: makes the mirror's rows and returns the stand-in for HWDB.
- `check(test, hwdb)`: what the steps must have written.

Made-up names and `example.org` addresses only. A sub-topic is a run of steps with the same `chapter`.
