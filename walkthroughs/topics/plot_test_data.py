"""Plot test data: the dark noise counts of the SiPM boards on HWDB's dev, as they are there."""
from explore.models import HwdbTestValue
from walkthroughs.dev import Dev, copy_rows, items, tree
from walkthroughs.steps import press

TITLE = "Plot test data"
AREA = "Tests and plots"
ORDER = 1
SUMMARY = "Draw a test result for all items of a type, leave out values, compare two series and share the plot."
START = "/hw/dev/plots/"

BOARD_T, NOISE_T = "D00400300001", 410          # SIPM board; Dark Noise SiPM Counts
COUNTS = '["Test Results", "SiPM", "Counts"]'

DRAWN = press("#stats:not(:empty)", "Shift")          # the numbers under the chart are written once it is drawn


def write(box, text):
    """Text in the Draw or the Select box, and Enter."""
    return [("fill", box, text)] + press(box, "Enter")


def SERIES(n):
    return f"#ser-list .pl-ser:nth-of-type({n}) input:not([type=color])"


STEPS = [
    ("Draw", "Choose a component type",
     "The Plots page lists every component type that has items. Type a part of the name to shorten the list, then choose the type. Plotting only reads, so you can follow these steps on the same items.",
     [("fill", "#pls-filter", "sipm board")], "#pls-filter", f"a.pls-row[href*='{BOARD_T}']"),
    ("Draw", "Choose the test",
     "Open this list and choose a test, here “Dark Noise SiPM Counts”. The number beside each test is how many items have a result.",
     [], None, "#src", [("select", "#src", str(NOISE_T))]),
    ("Draw", "Choose a value",
     "The results are loaded, and one of the values is drawn. To draw another, write its name in “Draw” and press Enter: here SiPM.Counts. If you do not know the name, the “X” field below lists them all.",
     DRAWN, None, "#draw", write("#draw", "SiPM.Counts")),
    ("Select", "Leave out the extreme values",
     "Almost everything is in one bar. A few values are above one billion, so all the others fall into the first bin. In “Select”, write which values to keep, here SiPM.Counts < 500, and press Enter.",
     DRAWN, "#plot-card", "#dsel", write("#dsel", "SiPM.Counts < 500")),
    ("Select", "Read the histogram",
     "Now the shape is visible, and fewer than 2 values in 100 were left out. A board has six SiPMs, so its record holds six counts. Most counts are below 100. To see the few high ones better, tick “log y”.",
     DRAWN, "#plot-card", "#logy"),
    ("Compare", "Draw one SiPM of each board",
     "The scale is now logarithmic, and the tail on the right is clear. Next, take only the first SiPM of each board. Positions are counted from 0, so write SiPM[0].Counts in “Draw”, and SiPM[0].Counts < 500 in “Select”.",
     DRAWN, "#dsel", "#draw", write("#draw", "SiPM[0].Counts") + write("#dsel", "SiPM[0].Counts < 500")),
    ("Compare", "Add a second series",
     "Each board now gives one count. The page writes the name as SiPM.Counts[][0], which means the same. To compare with another position in the same plot, choose “+ series”.",
     DRAWN, "#plot-card", "#chip-add"),
    ("Compare", "Choose what the second series draws",
     "The new series starts as a copy of the first, and the panel now works on “Series 2”. For the last of the six SiPMs, write 5 in place of 0, in “Draw” and in “Select”.",
     DRAWN, "#dsel", "#draw", write("#draw", "SiPM[5].Counts") + write("#dsel", "SiPM[5].Counts < 500")),
    ("Compare", "Compare the two",
     "Each series has its own colour. The two shapes are alike: at both positions, most counts are low and only a few are high. Open “Series” to name them.",
     DRAWN, "#plot-card", ".pl-tab[data-tab=series]"),
    ("Share", "Name the series",
     "The names are shown on the plot. Below, you can add limits, a title and the ranges of the axes. Then choose “Copy link”.",
     [("fill", SERIES(1), "First SiPM"), ("fill", SERIES(2), "Last SiPM")] + DRAWN, "#ser-list", "#link-btn"),
    ("Share", "Send the link",
     "The link holds the whole plot, so a colleague who signs in and opens it sees the same. “Save as…” keeps the plot in your own browser, and “PNG” saves a picture.",
     DRAWN, ".pl-bar .right", None),
]


def setup():
    tree()
    items(BOARD_T)
    here = "instance = 'dev' and part_type_id = ? and test_type_id = ?"
    copy_rows("HwdbTestData", here, (BOARD_T, NOISE_T))
    # without the operators, who are real people, and the keys that only describe the record
    skip = " and ".join(f"path not like '%\"{k}\"%'" for k in ("Operator", "_meta", "_column_order", "_index"))
    copy_rows("HwdbTestValue", f"{here} and {skip}", (BOARD_T, NOISE_T))
    return Dev()


def check(test, dev):
    """Nothing written, and what the captions say is so in the copy."""
    test.assertEqual(dev.made, [])
    boards = [r.values[0] for r in HwdbTestValue.objects.filter(instance="dev", test_type_id=NOISE_T, path=COUNTS)]
    test.assertEqual({len(b) for b in boards}, {6})
    counts = [c for b in boards for c in b]
    kept = [c for c in counts if c < 500]
    test.assertTrue(0 < sum(c > 1e9 for c in counts) < len(counts) / 100)
    test.assertLess(sum(c >= max(counts) / 40 for c in counts), len(counts) / 50)        # the rest is in the first of 40 bins
    test.assertLess(1 - len(kept) / len(counts), 0.02)
    test.assertGreater(sum(c < 100 for c in kept), len(kept) / 2)
    for i in (0, 5):
        one = [b[i] for b in boards if b[i] < 500]
        test.assertGreater(sum(c < 100 for c in one), len(one) / 2)
        test.assertLess(sum(c > 300 for c in one), len(one) / 10)
