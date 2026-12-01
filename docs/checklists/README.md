# Consortium checklist schemas (#95/#96)

A checklist is one JSON file uploaded to the component TYPE's images in HWDB,
named `Checklist_{typeid}_{name}.json` — e.g.
`Checklist_Z00100300041_PCB Segments Interface.json`. Re-uploading the same
filename appends a version; the newest wins. A type may carry several named
checklists; the part page lists all of them (write instances only).

The structured editor at `/hw/<inst>/checklist-config/<typeid>/` (#96)
builds and saves these schemas with a live preview — hand-editing the JSON
is never required. The `*.example.json` files here double as the editor's
"start from" templates: `pcb-segments` and `pcb-panel` replicate the iPad
app's two scenes (Hajime, 2026-08-07) and are the format reference.

## Schema shape

```json
{
  "name": "display title",
  "test_type_name": "test type the submission posts to (required)",
  "instructions": "optional intro text",
  "sections": [{"title": "…", "fields": [ … ]}]
}
```

`instructions`, field labels, a `static` field's `note` and each `steps`
line accept a markdown-lite subset (#148): `**bold**`, `*italic*` and line
breaks. Any HTML stays escaped; stored keys (a field's label, a step's
text) are the raw text, markers included. The fill page and the editor
preview carry an A−/A+/↺ control (#147) that scales every checklist font
together; the choice is remembered per device (browser storage) and
ignored when printing.

Order is the layout — fields render top to bottom; there are no coordinates.
A `{"type": "row", "fields": [ … ]}` entry renders its children side by side
(stacked on phones). Inside a row, `{"type": "column", "fields": [ … ]}`
stacks several fields in ONE cell (#117) — e.g. a step's text on the left
with three figure links stacked on the right. In the editor each field has
a placement select: "↵ new line" (default), "→ beside" (a new cell to the
right of the field above), "↓ same cell" (below the field above, inside
its cell); a section's first field has no select.

### Section grid (#120)

A section may instead declare `"grid": N` (2–6): its fields lay out on an
N-column grid, and each field takes an optional `"col"` (start column),
`"span"` (columns occupied, or `"full"`) and `"newline": true` (start a
fresh line — `col` still applies, so "new line, columns 2–3" is
`{"newline": true, "col": 2, "span": 2}`). Unequal widths come from span
on a finer grid (#124): six columns with the text spanning 3 and three
1-wide cells beside it is a 3:1:1:1 row. Fields flow left-to-right into
the next free slot by default; a `col` already passed, or a span that
doesn't fit the remainder, wraps to the next line. Placement is computed
server-side into explicit grid coordinates, so gaps are expressible and
overlaps impossible; on phones the grid collapses to one column in field
order. Cells bottom-align (inputs beside a table share a line); a field
may set `"align": "top"` or `"middle"` (#123) — a long procedure text
at the top of its line while figures stack beside it. `row` groups don't mix with a grid — inside a grid section they're
unwrapped — but a `column` group is ONE grid cell holding a stack (#125:
a step's text on the left, a column of drawing links level with it on the
right; the group carries `col`/`span`/`newline`/`align`). In the editor,
pick "columns" on the section header; each field then shows col/span/
new-line/align, and the placement select offers "same cell" to join the
field above's cell. The section's *layout…* button opens a schematic of
the grid: click a chip and move it with the arrows, change its span or
alignment, drag it to a cell, drop it onto another chip to stack,
*unstack* to split a stack one field per row. Every change rewrites the
field order and hints (order is the layout, so the field rows reorder)
and refreshes the preview.

### Section keys (#98)

- `"collapsed": true` — the section opens folded. Every section header is a
  ▾/▸ toggle regardless, for long checklists. A section the user toggles
  stays that way on that device (per instance / checklist type / checklist /
  user, in localStorage), across a refresh and on the same checklist of other
  items; an untouched one follows the schema (Chao 2026-09-21).
- `"when": {"field": "<select label>", "equals": "<option>"}` — the section
  shows only while that `select` field holds that option (Hajime's
  "pick H or J first, then see that variant's table and figure"). The select
  may sit in any section; the rule is dropped when the label/option doesn't
  match anything (a typo shows the section rather than hiding it).
  `"when": {"field": "<qr or link label>", "path": "specifications.DATA.Row",
  "equals": "North"}` (#132) reads the value off the item whose PID is
  scanned into that field — any type, one live HWDB read per PID via
  `lookup/<pid>/?path=` — and shows the section while it matches. The path
  is a chain of keys into the item's HWDB record, tried against the whole
  record, then the latest `specifications` entry, then its `DATA` — so a
  bare `Side` (or `DATA.Side`) names an Item Specs value and
  `serial_number` / `location.name` read the standard fields; a named
  segment on a list takes the newest entry holding that key — so
  `specifications` (a history) reads its latest, and the iPad's ordered
  blocks (`Warehouse: [{"Receipt Date": ..}, {"SKU": ..}, ..]`) resolve as
  `Warehouse.SKU`; a numeric segment indexes a list; unresolved = hidden. Two sections with the same
  field and different values give "a different table per location". Hidden
  sections' inputs are hidden, not cleared: values typed before switching
  are kept in case you switch back — and a section prefilled from the last
  submission is posted again, hidden or not. So the sections a select
  shows are recorded one option at a time only when the select carries
  `"exclusive": true` (#216, Hajime's "a PID is of one segment type" — the
  editor's *record the shown sections only* tick): at submit the sections
  whose rule names that select and whose option isn't the chosen one are
  dropped from the record, from the Specs fold and from the previous
  submission's photo references, sub-sections with their parent. Without
  it (an "Anomalies: yes/no" selector, say) a hidden section's values are
  recorded as before. See `variant-sections.example.json`.

## Field types (closed vocabulary)

| type | extras | value stored |
|---|---|---|
| `check` | — | `true` / `false`; untouched = omitted |
| `number` | `units`, `nominal`+`tol` or `min`/`max` | number (string if unparseable) |
| `table` | `columns` (required), `units`, tolerance as above | `{column: number}` — a column may be `{"label": …, "formula": "C1 + C2*(C3/C4)"}` (#109): computed from the row's other cells (`C<n>` = 1-based column), read-only in the form, recomputed server-side at submit; in the editor write it as `Total = C1 + C2`. A formula may reference computed columns to its left; unresolvable = the cell stays empty. A dict column may also carry its own `nominal`/`tol` or `min`/`max`, replacing the table-wide range for that cell — editor syntax `Total = C1 + C2 [11 ± 1]` or `P1 [1.4..1.6]`. `{"label": …, "color": "yellow"}` tints that column's cells (#139, e.g. the one column the user fills in a parts list; header excluded, beats a row tint) — editor syntax `Batch No. {yellow}`, or the picker in each header cell of the *rows…* grid. `{"label": …, "check": true}` makes a pass/fail column (#116) — a compact tri-state per cell, stored as `true`/`false`, blank omitted; editor syntax `OK = check`. `{"label": …, "text": "3.1+-0.1"}` makes a fixed non-editable cell (#114, the HVS "Expected" column) — editor syntax `Expected = "3.1+-0.1"` (no commas in the text); the constant is stored with the submission, formulas can reference it when it's a plain number or a `value ± tolerance` string like `3 +- 1` (the formula reads the value, the record keeps the text), and a table where nothing was typed is still omitted. `"rows": [{"label": "Length", "texts": {"Expected": "3.1"}, "color": "yellow"}, …]` (#119) makes a multi-row table: one row per entry with a label cell on the left, the columns shared; a row's `texts`, `ranges` (per-row accepted ranges, `{column: {nominal, tol}}` or `{min, max}`) and `color` override the table's/column's; formulas and ranges apply per row (`C<n>` stays within the row). The value becomes `{row: {column: value}}`; untouched rows are omitted. No `rows` = the single implicit row, stored and rendered exactly as before. Editor: the *rows…* button opens a grid — header cells are the column syntax, body cells a row's fixed text (blank = an input), a tint per row. A table-level `"color"` (#115) tints the cells (not the header) to match the reference drawing — `yellow`/`green`/`blue`/`red`/`gray` (light shades) or `#rrggbb`, painted as picked while the inputs keep their own ground; prefer light colors. Anything else is dropped. The editor offers a color picker with those swatches predefined. Cells have borders like a real table by default (#139); `"grid": false` turns them off — the editor's *borders* checkbox. `"link": true` (#153, Anselmo's SiPM boards) makes a **linking table**: every plain cell (not check / fixed / computed) takes a PID, with a Scan and a Pick button under it (Hajime; Pick needs the type) — with `type_id` and `sn` as on `qr` a serial number is resolved to the PID of the item of that type carrying it, anything else is dropped; a table without a `type_id` takes the one type the target's positions accept (all of a supercell's positions take SiPM boards), several types leave it PIDs-only — and the items are linked as sub-components: a *link now* button under the table does it at once (one PATCH, first free position accepting each item's type, items already linked left alone, linked cells paint green), and the submit does the same. *check* beside it is the dry run: nothing written, each filled cell gets the position it would take or what stops it — not a PID, a duplicate, no free position, unknown to HWDB, a status HWDB won't link — as its tooltip, the status line summing up. `"into": "<position>"` links them into the item sitting in that position of THIS item instead — the PDS module's supercell in `SC1` holding 8 boards — so one table per supercell; an empty position is an error naming it. **Phone scanning** (#170, Anselmo: a row is one physical location): the 📱 beside a row label, or *scan with phone* under the table, opens a panel with the QR / URL of the scan page (the packing page's, opened for this item, keeping serial numbers as scanned, and carrying the table's type and serial pattern — the phone refuses a PID of another type, a string off the pattern, and a code it already sent, before anything is sent, and with the type known the server refuses a serial number no item of the type carries, or one that several carry, naming them); the fill page polls the item's scan feed and drops each code into the next empty cell of that row (the table: reading order, wrapping) as if typed — type guard, serial lookup and *check* apply unchanged — with a dashed cursor on the cell that takes the next scan (click a cell to move it), a duplicate already in the table refused, and the listener stopping when the row is full or the ✕ is pressed. The page tells the phone what became of every scan — "→ Left · 2", "already in the table", "row “Left” is full — not placed", "nobody was listening — not placed" (a scan sent before the row's button was pressed) — shown on the phone's line for it; nothing heard in 15 s = "no checklist page is listening". One row or table listens at a time; a packing page open in another tab never sees these scans (the feed is scoped to the item). Editor: tick *link the cells as sub-components*, then Type ID / serial pattern / *into* |
| `text` / `textarea` | `pattern` (optional, `text` only, #188) | string — with `pattern` (a regex the value must match in full, e.g. `011-\d{5}`) the browser refuses a typed value off it at submit (the `pattern` attribute; the server stores what it gets) and the field gets a Scan button (this device's camera, the `_checklist_scan.html` modal) and the phone button (#171), both opening in **Read text** mode (Anselmo/Hajime 2026-09-29: read a number printed on a PCB, mistakes matter more than speed): the camera box becomes a strip, Tesseract.js (vendored under `explore/static/explore/tess/`, Apache-2.0; worker + the two LSTM cores + English data, loaded on first use and cached by the browser; the shared logic is `explore/static/explore/textread.js`) OCRs the strip about once a second at PSM 6 at 1080p — every frame at 1×, and at 2× only when 1× found nothing vouched for (small print from a webcam or a phone held back reads `0111-` at 1× and `011-` at 2×, big print the other way round; the union is the frame's candidates; a good read costs one pass — about 0.1 s on a Mac, a phone is several times slower) with a "read: …" line under the box showing what the reader saw, matching or not — the tokens matching the pattern are the candidates and the last four frames vote (`TextRead.tally`, a sliding window so what the camera left behind drops out within a few frames — a result describes where the camera was when the frame was grabbed, Chao 2026-09-29): a string read once is noise (a digit misread still passes a pattern), the chips are the strings read at least twice with their count, most often first, and the leader fills the box (the modal) or goes through the scan route as if barcoded (the phone: same PackScan row, feed, ack, placement) once it is read twice and two reads ahead of the runner-up. While Read text is on, codes in the box are ignored (the test sheet's barcode kept winning over the text beside it). PID / link fields and linking tables have the same mode as a toggle (off by default): a PID-shaped read is always a candidate there (a stable one fills the box by itself, the type guard applying as for a scanned code) and their `sn` adds serial-number reads; without `sn` every other line is a chip to tap, never sent by itself (`TextRead.vouched`). A single field's phone page (`one=1` on its URL — qr / link / text, not a table) stops its camera once the fill page reports the scan placed; a table's keeps scanning. The camera API needs a secure context: a phone can only use it against https (twister), a laptop against localhost. Benchmark on the CE FEMB chip crops (522, corrected serials), per frame with the pattern: 1× alone 66% (LArASIC) / 91% (ColdADC) exact, the 1×+2× union 85% / 92% exact with 0% / 5% wrong-or-ambiguous and the rest nothing; sparse-text mode was worse, whitelists are ignored by the LSTM engine |
| `datetime` | — | `YYYY-MM-DDTHH:MM` string |
| `select` | `options` (required), `exclusive` (optional, #216 — the `when` sections it drives are recorded one option at a time, see *Section keys*) | chosen option |
| `qr` | `type_id` (optional, #112), `sn` (optional, #149) | scanned/typed string — with `type_id` set (e.g. `D00300100002`), a code of any other type won't register: the scanner keeps scanning, typed input paints red, and a mismatch is dropped at submit. With `sn` also set — a regex such as `HPK\d{5}` — a typed, barcoded or Scan-Text value matching it in full is taken as a serial number (a SiPM strip ID is stored as the item's serial number) and resolved to the PID of the item of that type carrying it (#149: the mirror first, then one HWDB lookup), swapped in with `HPK19877 → Z00100300029-05316` noted beside the box; a serial no item of the type has paints red and is dropped at submit like a mismatch. A serial that SEVERAL items carry (#168 — HWDB doesn't enforce unique serials; 38 shared ones on the SiPM type) is never resolved: the box keeps the serial, paints red and names the items ("serial number X is on 2 items: PID, PID — enter the PID"), and a submit with one still typed is refused with the same message. The Plots page's paste list and the embedded plot field take ALL of them (plotting every holder shows which one to keep — Chao) and name the serial with its PIDs. Without `sn` every value that isn't a PID is looked up as a serial number; `sn` needs a `type_id` to scope the lookup. On an item's page a `qr` / `link` field also gets a **phone** button (#171, Anselmo: *Scan* uses the camera of the device showing the page): the same panel as a linking table's — the scan page's QR / URL for this item with the field's type and pattern — and one scan from the phone fills the field as if typed (type guard, serial lookup, live link button), the phone hearing "→ ‹label›" or the refusal. A typed field also gets a **Pick** button (#134): a dialog lists the type's mirrored items — the Shipping Procedure's four linkable statuses by default, *show all statuses* adds the rest display-only — with a search box and pages of 200; clicking a row fills the field |
| `photo` | — | `{image_id, image_name[, comment]}` (posted to the item first; the optional comment becomes the HWDB image comment on upload and rides in the record) |
| `steps` | `steps` (required), `require_all` | `{step: bool}` — leading spaces indent a step (2 per level, #106); the stored key is the stripped text. `"require_all": true` (#131) refuses Submit to HWDB until every step is checked (browser `required` on each box, re-checked server-side; a section hidden by `when` is exempt; Save draft is unaffected) |
| `static` | `note`, `url`, `image` (external URL) or `image_id` (reference image uploaded in the editor — e.g. a P1–P10 measurement diagram — stored on the type's HWDB images, served via the image proxy; an id of a picture already in HWDB can also be typed in directly, #108; a PDF drawing uploads too, #121 — it shows its first page as the thumbnail and opens as a PDF on click; `"thumb": false` (#122) drops the inline picture and makes the label the link that opens it — a column of drawing numbers instead of thumbnails), `checklist` (+ optional `part_type_id`, #118) — a jump link to another checklist: name only = this item's checklist of that name; with a type id = that type's PID chooser (the iPad scenes' green "Checklist" links); opens in a new tab, the current form is untouched (save a draft first if half done) | nothing — display only |
| `link` | `position` (optional), `type_id`, `sn` (optional, #112/#149 — as `qr`) | scanned child PID — also PATCHed into the item's subcomponents (#96). On an item's page it behaves like one imagemap slot (#135): a live *link* / *unlink* button beside the input with an "in ‹position›" note once linked, a named `position` pre-fills its current occupant, and without a `type_id` the Pick list takes the position's type (or every type a free position accepts). Its Pick list (#134) leaves out items already inside another item, which HWDB would refuse |
| `imagemap` | `image_id` (required), `slots` (required: `[{label, x, y, type_id?}]`, percent coords; a slot's own `type_id` guards that slot over the field's — Hajime 2026-09-25, the CRU's 12 adapter boards of 7 types), `type_id` (optional — guards every slot without its own), `linked` (with `link`: `"open"` default, `"collapsed"`, `"off"` — the linked-positions list beside the map, Hajime 2026-09-25), `sn` (optional, #149 — as `qr`), `link` (optional) | `{slot label: PID}` (#113, Top CRP) — the drawing renders with a numbered dot per slot; tapping a dot scans into that slot (green once filled), and a compact list below takes typed input. Values go to the test record; with `"link": true` (#133, editor checkbox) every scanned item is also linked into the item's subcomponents at submit, in one PATCH — a slot named like one of the type's functional positions goes there, any other slot takes the first free position for the scanned item's type; items already linked are left alone, an occupied named position fails by slot label. On the fill page such a map also shows the item's positions live (occupant or empty, like box packing; an empty slot named like a position is pre-filled with its occupant) and a *link* button beside every scanned slot that patches that item in right away — no submit needed — turning into *unlink* once it sits in a position. Every slot gets a Pick button (#134): with a `type_id` on the map it lists that type; on a linking map without one, a slot named like a position lists that position's type and any other slot lists every type the free positions accept (a type selector and a Type column appear when there are several) — free items only, with a count of those hidden because they already sit inside another item. Linking (live button or submit) and unlinking stamp the new parent in the mirror at once, so a just-linked item leaves the lists. In the editor: pick the image, then click it to drop slots — or edit the `label @ x, y` lines directly |
| `assembly` | `into` (optional) | `{position: PID}` — the item's positions with what sits in them (with `"into": "<position>"` — Chao 2026-09-21 — the positions of the sub-assembly sitting in that position of THIS item, e.g. the supercell in `SC1`: the heading names it, *Link items →* opens ITS page, *Unlink* patches it, the submit snapshots its list, and an empty position is an error naming it; editor: the *the item in position…* box), read live on the fill page, each occupant's PID a link to its item page (Hajime 2026-09-20: the Item View's assembly list inside a checklist, since QC testers link sub-components as they attach them), each row with an *Unlink* button, and a *Link items →* link to the item's packing page for placing, moving and swapping; the submit stores the list as it stands after the checklist's own links. Nothing to fill in; on a blank/offline form a hint takes its place |
| `plot` | `plot` (required — a Plots page URL, the type + `#` state), `sections` (optional — section titles to read from; blank = every section), `fields` (optional — field labels to read from, e.g. one table of three in a section; with `sections`, within those; a section or field name the form doesn't have is named under the empty box — "no section named “SiPM boards” in this form" — never guessed: Anselmo 2026-09-21), `sn` (optional — regex a value must match in full to count as a serial number), `reference` (optional, `true` — the page exactly as pasted, with its own PID range or filter, nothing read from the form: a distribution to compare a fresh measurement with; Hajime) | nothing — display only (#160). The Plots page is embedded with the PIDs and serial numbers of the URL's type found in the form: values of `qr` / `link` / `imagemap` slots and plain table cells alike, PIDs of the type as PIDs, any other single word as a serial candidate (`sn` narrows that). Entries match an item by PID or by serial number — case-insensitive, leading zeros in a digit run ignored (`HPK19843` finds `HPK019843`); the status line reports how many matched and lists the rest. The plot follows the form as it is filled (about a second after a change), *Open in Plots* opens the full page with the same items as an editable PID filter — on THIS server: only the type and the `#` state are kept from the pasted URL, so a link copied on twister works on a local test server and vice versa. Needs the network; the sub-component type's test data must be synced on the Plots page once. Recipe (PDS module, Anselmo): build the Vbd plot on the SiPM board type's Plots page for one board, *Copy link*, paste it as the field's URL, name the sections that hold the board IDs. Tolerance: the Series pane's *Limits* boxes (low / high) draw a dotted line at each value — across a value plot, upright on a histogram — with the axis stretched to show them; the select beside them reads the boxes as absolutes or as offsets below / above the highlighted series' mean, an amount or a percentage (Anselmo: a SiPM tolerance is relative and vendor-dependent); they travel in the URL |

Unknown types and malformed entries are dropped silently on render.

Reference figures open in a fullscreen viewer on click (#107): wheel/±
zooms, drag pans, Esc closes. A reference stored as a PDF (mechanical
drawings usually are) falls back to the browser's own PDF viewer inline —
zoom and print come with it. Inline, a PDF shows its first page (#121: the
image proxy's `?thumb=1` renders it with PyMuPDF on first request and
caches it — nothing extra is stored in HWDB); if the renderer is missing,
it shows as a "view drawing" button instead. The same `?thumb=1` shrinks a
wide PNG/JPEG to 800 px (#130) — reference pictures and a previously
uploaded photo on a revisited checklist both show as thumbnails that open
full-size in the lightbox.

Any value-bearing field (not `photo`/`link`/`static`/`plot`/`steps`) may carry
`"to_spec": true` (#96): its value ALSO folds into the item's latest
specifications `DATA`, nested `{section: {label: value}}` exactly like the
test record (so variant H's and J's "Thickness" both survive), alongside the
test record. A checklist OWNS the `DATA` sections named after its sections:
each submission replaces them wholesale, and sections its previous
submission wrote that the schema no longer has are dropped — so renaming or
removing fields doesn't leave stale values behind. Keys written by anything
else (other checklists, the FNAL UI) are left alone. The part page shows the
whole blob as one "DATA" card with `section › label` rows; HWDB architects
get a ✕ per row there to remove a stale key (#102) — the FNAL UI has no
key deletion, and datasheet-level keys stay untouchable (HWDB validates
them against the type template).

### Table format rules (#109, #114–#116, #119)

Columns — the editor's columns box, one per line or comma-separated:

1. `P1` — a plain input cell.
2. `Total = C1 + C2*(C3/C4)` — a computed cell. `C<n>` is the n-th column
   of the same row, counting every column. Only `+ - * / ( )` and numbers;
   anything unresolvable leaves the cell empty.
3. `Expected = "3.1 +- 0.1"` — a fixed, non-editable cell. Formulas can use
   it when it is a number or a `value ± tolerance` string (`3 +- 1`,
   `3.1±0.1`, `3 +/- 1`), reading the value; the record keeps the text.
4. `OK = check` — a pass/fail cell (—/✓/✗), stored as true/false.
5. `Diff = C2 - C1 [0 ± 0.1]` or `P1 [1.4..1.6]` — a column's own accepted
   range, overriding the table's nominal/tol or min/max. Not for fixed or
   check columns.
6. The table's nominal/tol or min/max apply to every input and computed
   cell without its own range.

Rows — the "rows…" dialog; without rows the table is a single unnamed row:

7. Each row has a label, shown in a left cell. Labels must be unique;
   blank labels are dropped.
8. A row cell holds that row's fixed text, overriding a fixed column value
   for that row. Blank means an input. Formula and check columns take no
   row text.
   Fixed text renders as plain left-aligned text, so a column of long
   descriptions widens to fit (wrapping past ~260px); inputs keep their
   fixed width (#139).
8a. A row cell may also carry an accepted range in brackets — `[0 ± 0.01]`
   or `[-0.01..0.01]`, alone or after the text (`3.1 [3.0..3.2]`) — which
   beats the column's range for that row only (`ranges` on the row in the
   schema). Not on check columns.
9. A row's color overrides the table's color for that row.
10. Formulas and ranges apply per row. Untouched rows are left out of the
    record; an all-untouched table is left out entirely.
11. *Import…* in the dialog fills the grid from a block pasted out of a
    spreadsheet (tab-separated) or a `.csv` file (#139): the first line is
    the headers, rows are labeled by row number unless a column is chosen
    as the label (it leaves the columns; duplicates get a ` (2)`, ` (3)`…
    suffix), non-empty cells become fixed text and empty ones inputs. Ticking a column under "User fills in" blanks it even where the
    sheet has values. The import replaces the existing columns and rows.

Colors:

11. Named `yellow`, `green`, `blue`, `red`, `gray`, or any `#rrggbb`. Light
    colors read best. Cells only, not the header.

## Top-level schema keys (#97, #103)

- `item_fields: [...]` (#103) — which of HWDB's standard item fields the
  checklist carries in an **Item** card above its sections: `manufacturer`
  (select from the type definition's list), `status`, `is_installed`,
  `qaqc_uploaded`, `certified_qaqc`, `location` (institution + arrival
  time), `serial_number`, `item_comments`, `test_comments`. **Absent = all
  of them** (the default; the editor shows nine ticked boxes), `[]` = none.
  The card pre-fills from the item's current HWDB record; on submit the
  changed fields go in ONE `PATCH components/{pid}`, a changed location in a
  `POST …/locations` (iPad order: item → location → test), and Test comments
  become the test record's `comments`. The values are also kept in the
  record's `DATA["Item"]` (and in the CSV/email) so a submission stays
  self-contained. HWDB has no status-vocabulary endpoint; the Dashboard's
  list is hardcoded (`STATUS_OPTIONS`).

- `roles: [41, …]` — HWDB role ids allowed to submit; empty/absent = anyone
  (the ES signee convention). Checked live against `whoami` at submit; the
  form names the required roles up front — by name, with a ⚠ banner when
  the account holds none (session-cached whoami and roles listing). The EDITOR stays open to every
  write-instance user — schemas are versioned in HWDB, so a bad edit is
  always recoverable, and dev culture favors low friction.
  Separately, the component TYPE's own HWDB roles (`component-types/<id>`
  → `roles`, any one of them) gate every write to its items: the fill
  page, the item page's edit mode, *New item*, *Edit items* and *Link items* show a ⚠ banner
  naming the required roles and the account's own when it holds none
  (Hajime/Anselmo 2026-09-22) — a warning only, HWDB still decides. The
  exception is *New item*'s sub-components: a child type whose roles the
  account lacks is named on its row, and a submit that ticks it mints
  nothing (HWDB would refuse the children after the parent stood). Type
  level: the *Subcomponents* page opens for administrators (edit subcomponents) and
  architects (clone into a new type); the other flag's actions are disabled.

- `shipping: true` (#150) — marks a packing / shipping / assembly
  procedure (editor: the *Shipping* checkbox). Such a checklist is linked
  from the *Add items* (box) or *Link items* (any type with functional
  positions) page of every item of the type, with the item's submission
  state (✓ submitted ‹date› / not submitted yet, from its test records).
  On a shipping box it is also listed in step 1 of the pre-shipping
  checklist, which cannot advance until every flagged checklist is ticked
  as complete (the ticked names are kept in the run's `PreShipping1`
  state).

## Reaching a checklist from the type page (#110)

The type page's meta panel lists the type's checklists (filled in lazily —
the mirror-only page never waits on HWDB; no checklists or no FNAL link =
no row). Each opens the checklist's **PID chooser** — Hajime's tablet
flow: reach the checklist first, pick the item there.

- **Scan or type a PID** (must belong to this type), or **click a row** in
  the items table — the type view's mirror-backed paginated table, plus a
  column showing when THIS checklist was last submitted on each item (from
  the mirrored test events, so it reflects the last sync).
- **+ New item** goes through the #97 create page and, once minted,
  continues straight into this checklist (`?checklist=<name>` on the
  New-item URL).

Every path lands on the item's own checklist page — the familiar form,
pre-filled when a submission already exists. The chooser itself never
submits anything.

**Bookmarks (#111).** ☆ on the chooser (or on the part page's Checklists
card) lists the checklist under **My checklists** on the profile page,
grouped by the type's System › Subsystem, each linking back to its
chooser. Local-only, per user, like watches.

## New items (#97)

Item creation is a separate page, not a checklist mode: the type page's
"New item" link (`/part-new/<typeid>/`) mints the item in HWDB
(institution + optional serial/comments, the box-create payload). When the
type has exactly one checklist you land straight in it on the fresh PID —
receiving stays one continuous motion — otherwise on the item's part page,
whose Checklists card lists the choices. The checklist page reached this
way is the normal one: drafts, revive and CSV all work. The fresh item is
mirrored immediately (an incremental type sync runs on creation), so it
lists on the type page without a manual "sync new".

Every item the Explorer mints — New item, New box and the sub-components
below — is created **with a status** (`_mint_linkable`): an item created
without one is born disabled and `PATCH components/{pid}/subcomponents`
refuses it ("not yet available", dev 2026-09-18); a later status PATCH does
not cure that, only `PATCH …/enable` does — and enabling wipes the comments.
A status in the create payload makes the item available from the start, so
no enable call is needed. The New item page has a Status select (default
**Waiting on QA/QC Tests** — linkable; HWDB links only statuses
100/110/120/140) with QA/QC uploaded / certified boxes; a new box gets the
same default silently. Items minted before 2026-09-18 are disabled with
status Unknown; enabling them by hand wipes their comments.

**Sub-components minted with the item (#167).** When the type defines
positions, the page lists the child types they accept ("4 × Supercell
(SC1, SC2, SC3, SC4)") with a checkbox each, a status select (default
Waiting on QA/QC Tests) and QA/QC uploaded / certified boxes; the "virtual
part" button presets Passed All + both flags (Hajime's rule for bureaucratic
parts nobody tests — HWDB links only statuses 100/110/120/140). Ticked, one
child per position is minted right after the parent — same institution,
serial `<parent PID>-<position>`, the child type's own datasheet and single
manufacturer, born with the chosen status and flags — then linked with one
`subcomponents` PATCH. A failed child leaves its position empty and is
reported; the parent stands. Architects can tick "remember for this type"
so the choice (types, status, flags) comes pre-filled for everyone
(`ChildMintSetting`). Anselmo's case: a PDS module and its four supercells,
into which the SiPM boards are later linked (#153). The chosen child types
are read **before** the parent is minted: a type whose datasheet is EMPTY
cannot have items created through the API at all (`{}` → "a
'specifications' object matching the ComponentType definition is
required", `{"DATA": {}}` → "missing fields", dev probe 2026-09-19 —
Anselmo's supercell type), so such a type stops the whole mint with a
message naming it and *Nothing minted*; an administrator (or architect) gets `"DATA": {}`
defined on the child type on the spot (the #100 PATCH) and the mint goes
on. The type's own empty datasheet is refused the same way before the POST.

**Item Specs template (#100).** HWDB validates every item's specification
keys against the type's datasheet ("The input specifications do not match
the component type definition: missing fields: {'DATA'}" — seen on dev
2026-08-26), so checklist "→ Specs" fields, which write into
`specifications.DATA`, only work once the TYPE defines `DATA`. Two places
take care of it, mirroring test-type auto-creation:

- **Checklist submit** — `_ensure_spec_data` runs before the item PATCH: an
  administrator (or architect) submitter gets `"DATA": {}` merged into the
  type's template on first use; anyone else gets a clear error naming the
  missing key and who can add it. (Hajime 2026-09-19: PATCHing a type needs
  the HWDB administrator flag, architect is for creating types — the gate
  is `_may_patch_type`, either flag.)
- **New Item page** — shows the type's template; when it lacks `DATA`,
  administrators see a pre-checked "define `DATA: {}` in the type's template
  now" box (merged into the existing keys), and the new item is then created
  with `DATA` too. When `DATA` is a **list** (Hajime's 2023 test types, the
  shipping-checklist convention) the box is offered unticked and says so:
  ticking replaces the list with an object on the type — existing items keep
  their own `DATA` under their datasheet version. Others are told the
  "→ Specs" fields won't save on this type until an administrator does that.

Existing items created before `DATA` was defined need nothing:
`_patch_spec_data` adds `DATA` to the item at its first "→ Specs" write,
which HWDB accepts once the type has it.

## Drafts, exports (#97)

- **Save draft** stores the parsed values server-side per (item, checklist,
  user) — start on the shop floor, finish at a desk, from any device.
  Nothing goes to HWDB (#151, reversing #127): a picked photo stays on the
  device it was taken on (see autosave below) until Submit, since an HWDB
  upload is permanent — append-only, a retaken photo leaves the first one
  on the item. At Submit the photos go up LAST, after every check and every
  write that can refuse the submission (unchecked steps, a shared serial, a
  link HWDB won't take), so a refused submit leaves no orphan image. Enter
  in a field never submits the form — only the buttons do (a scanner's
  trailing Enter used to reach *Submit to HWDB*). The draft pre-fills the next visit (winning over the last
  submission) and is deleted the moment a submission lands. **Discard
  draft** drops it.
- **Browser autosave** (#151): every change to the form is also kept in
  the browser, per instance / item / checklist / user — values in local
  storage, picked photos in IndexedDB (no timer — nothing is written while
  idle). Reopening the page after a dropped connection, a closed tab or an
  expired login puts cached photos back into their fields and restores the
  values when they differ from what the page shows — automatically, with
  an **Undo** (and a **Redo** after it), when the copy is newer than the
  last submission / server draft; offered (**Restore** / **Discard**) when it is older, i.e. the
  checklist was saved or submitted since. A successful submit or a discard
  drops both. A draft resumed on another device has no photos — pick them
  again there.
- **Pending submission** (#151): when HWDB or the FNAL token service is
  unreachable at submit (connection error, timeout, 5xx — not a refusal),
  the submission's values are kept server-side as a *pending* draft with
  the error. The page re-fills from them and shows a red banner with
  **Retry submit** (submits the form below, edited or not, with this
  device's cached photos) and **Discard**. A plain Save draft turns it
  back into an ordinary draft.
- **Save CSV / Load CSV** (#158) keep the form as it stands in a CSV file
  on the device and fill it back from one — built in the browser, so both
  work offline. The file follows the form: a `== Section ==` heading row,
  then `Key`, `Field`, `Value` per field; tables as grids (column headers
  on the table's row, one row per table row with its label, the row's key
  in column A); steps and map slots one per row. Values read as a person
  writes them — `pass`/`fail`, `x` for a done step, an option's text —
  and every empty cell carries a marker for what goes there (`__`, `[ ]`,
  `[pass/fail]`, `[G/J/C]`), since a plain spreadsheet has no other way to
  show which cells to fill. Load reads markers as empty and accepts the
  written forms back, matching on `Key` (labels may change).
  Excel/Numbers round trips work (semicolon CSVs load too); unknown keys
  are counted, not applied, and a file made for another checklist asks
  before loading. Photos are not in the file. The blank form's Save CSV
  gives a blank CSV to fill elsewhere.
- **Print** (#105) opens the browser's print dialog — save as PDF from
  there. Folded sections open, buttons and app chrome drop out; values
  print inside their boxes, so a blank checklist doubles as a printable
  procedure sheet.
- **Email** (#99) opens your own mail client with a `mailto:` draft: a link
  back to the checklist, the submission date, and `Section / Field: value`
  lines for the filled fields. The dashboard never sends mail itself, and
  `mailto:` can't attach files — so the body is cut at ~1.8 kB with a
  pointer to the CSV, which you attach yourself when the full data matters.

## Offline (#152, #157, #161)

A checklist page you have opened while online comes back when the network
is gone: a service worker (scoped to the Explorer's mount, registered by
the fill page, the PID chooser and the profile) keeps the last online copy
of every fill page you visit and of the assets it loads — styles, scanner
library, htmx, fonts, reference drawings and thumbnails through the image
proxy. Reloading offline shows that copy with a red *Offline* banner;
filling continues, with #151's autosave keeping values and photos on the
device. What needs the server is paused until the connection returns:
Submit and Save draft, Pick, live link/unlink, when-rule and serial-number
lookups, CSV and Email. Submitting is online-only by design — there is no
queued submit. The cached copy is a snapshot: its Item card and draft
banner refresh on the next online load.

Figures (#161): everything a fill page shows or would open on tap — the
inline thumbnails, imagemap drawings, and the full-size figures and PDF
drawings behind them, including `thumb: false` links — is fetched once
while the page is open online and kept on the device for good (HWDB
images never change). Offline, a figure that never reached the device says
so in the viewer instead of failing.

What the device keeps — autosaved values, cached photos, cached pages and
figures, the worker itself — is browser storage. Safari (iPad, Mac) deletes
all of it for a site not visited for seven days; Chrome and Firefox do not.
Opening any Explorer page once a week keeps it; a web app added to the Home
Screen is exempt by WebKit's policy (not yet tried on an iPad). Submit
before an iPad is put away for long.

Any item of a checklist you use (#157): the PID chooser and the profile's
*My checklists* load, in a hidden frame, the checklist's chooser and its
**blank form** (`checklist/<type>/<name>/blank/` — the fill page with no
item) into the cache. Offline, a PID whose own page was never opened on
the device gets that blank form: it reads the PID from the URL, so the
autosave key, the photo cache and the eventual Submit address the right
item. Its Item card is absent (nothing of the item is known), and the
autosave copy records which fields it had, so putting it back on the real
page leaves the Item card's values alone. The chooser's *Unsent on this
device* card lists the items with values saved on the device and not yet
submitted; typing or scanning a PID there navigates in the browser, so it
works offline. Back online, the blank copy offers a reload for the item's
details; the real page then restores the values.

No PID yet (#159): the chooser's **Blank checklist** opens the form under
a device placeholder, `<type>-blank` (then `-blank2`, … — the button
takes the first slot not in use), whose fill URL renders the blank form
online and offline. Nothing can be submitted there, but the autosave and
photo cache work as for any item, and the chooser lists the slot among
the unsent. Online, **Create item in HWDB** goes to the New-Item page with
`?from=<placeholder>`; after minting, the new PID's page moves the
placeholder's values and cached photos to its own key and restores them,
ready to submit. Placeholders never reach HWDB.

## For consortium users (quickstart)

1. On your component type's page, open **Add/Edit checklists** and build a
   checklist — start from a template, add fields, watch the live preview.
   Save; it now shows on every item of the type.
2. On any item's part page, open the checklist, fill it out (phone, tablet
   or desktop), and **Submit to HWDB** — values land as a test record
   (plus Item Specifications for "→ Specs" fields). Scan QR codes with the
   ⛶ buttons, or **Pick** a PID from the type's items when no code is at
   hand; out-of-tolerance numbers turn red as you type.
3. Half done? **Save draft** and finish later from any browser.
4. Receiving new hardware? Use the type page's **New item** link — the item
   is minted first, then you land in its checklist.

## Where submissions go

HWDB only: photos post to the item first (for their image_ids), then
`link` fields patch the item's subcomponents (into the named functional
position, or the first free one matching the child's type), then `to_spec`
values patch the item's specifications, then one test record of
`test_type_name` whose `test_data.DATA` is keyed
`{section title: {field label: value}}`. The latest submission pre-fills the
next visit (the iPad's "revive"); photo references carry forward unless a
new file replaces them. The test type is auto-created on first use.
