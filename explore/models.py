from django.db import models


class InstanceScoped(models.Model):
    """Mirror rows are per HWDB instance (#47): prod and dev share tables,
    disambiguated by this column — part-type ids are NOT guaranteed disjoint
    across instances, so every mirror read must scope through
    ``for_instance()`` rather than raw ``objects``."""

    instance = models.CharField(max_length=8, default="prod", db_index=True)

    class Meta:
        abstract = True

    @classmethod
    def for_instance(cls, instance: str):
        return cls.objects.filter(instance=instance)


class HierarchyNode(InstanceScoped):
    """One node of the DUNE hardware structure, mirrored from one HWDB instance.

    The structure-first skeleton that powers the /explore/ tree (ADR-0012,
    generalizing the leaf-only ``ComponentTypeNode`` of ADR-0010). One row per
    HWDB **System**, **Subsystem**, *and* **Component Type** under a curated
    system — including empty intermediate nodes, so a system registered upstream
    with no component types yet is still navigable. ``parent`` links a node to
    its container (systems have none; Region/Family come from the curation YAML
    at render time, not from this mirror). Populated by
    hierarchy.sync_hierarchy() — read-only, additive, independent of the CE chip
    mirror (``hwdb.HwdbChip``).

    Denormalized ``system_*``/``subsystem_*`` fields are carried on every node so
    the tree and a selected leaf render without walking parents. The leaf-only
    fields (``part_type_id`` and the test-sync state) are blank/zero on
    System/Subsystem rows. ``part_type_id`` keys the event tables and encodes the
    path: ``D08100100003`` = ``D``·``081``·``001``·``00003``.
    """

    LEVEL_SYSTEM = "system"
    LEVEL_SUBSYSTEM = "subsystem"
    LEVEL_TYPE = "component_type"
    LEVEL_CHOICES = [
        (LEVEL_SYSTEM, "System"),
        (LEVEL_SUBSYSTEM, "Subsystem"),
        (LEVEL_TYPE, "Component type"),
    ]

    level = models.CharField(max_length=16, choices=LEVEL_CHOICES, db_index=True)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.CASCADE, related_name="children"
    )
    project = models.CharField(max_length=4, default="D")
    system_id = models.PositiveIntegerField(db_index=True)
    system_name = models.CharField(max_length=100)
    subsystem_id = models.PositiveIntegerField(null=True, blank=True)
    subsystem_name = models.CharField(max_length=100, blank=True, default="")
    name = models.CharField(max_length=200)  # this node's own display name
    full_name = models.CharField(max_length=300, blank=True, default="")

    # Component-type leaves only (blank/zero on System & Subsystem rows):
    part_type_id = models.CharField(max_length=20, blank=True, default="", db_index=True)
    n_components = models.PositiveIntegerField(default=0)
    # HWDB type category ("cable"/"generic"/"box"…), free from the type list;
    # for cable types the walk also mirrors the ENDs/connector counts from the
    # type record (``[{"name", "connectors"}, …]``) so the leaf page draws the
    # cable diagram mirror-only (#72).
    category = models.CharField(max_length=32, blank=True, default="")
    cable_ends = models.JSONField(null=True, blank=True)
    # NULL tests_synced_at = the leaf's tests have never been pulled; the
    # explorer syncs lazily on first visit. n_tests powers the tree accent.
    tests_synced_at = models.DateTimeField(null=True, blank=True)
    n_tests = models.PositiveIntegerField(default=0)
    tests_sync_error = models.TextField(blank=True, default="")
    # Set once a shipment sync has run for a shipping-type leaf (#43+). Distinct
    # from tests_synced_at; NULL = never synced, so "synced with 0 non-empty
    # boxes" is not mistaken for "never synced" (which would re-trigger the
    # auto-sync and loop).
    shipments_synced_at = models.DateTimeField(null=True, blank=True)

    # System rows of an overflow (uncurated) section only (#49): set when the
    # system's structure (subsystems + types + counts) has been lazily walked,
    # so "walked but genuinely empty" isn't mistaken for "never walked". On
    # these rows ``tests_sync_error`` holds the walk error, keeping the failed
    # walk from auto-retrying on render (the #47 loop lesson).
    structure_synced_at = models.DateTimeField(null=True, blank=True)

    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["system_id", "subsystem_id", "name"]
        indexes = [models.Index(fields=["level", "system_id"])]

    def __str__(self):
        return f"HierarchyNode({self.level}, {self.name})"


class HwdbTestEvent(InstanceScoped):
    """One test record for one component, mirrored from production HWDB.

    The raw events behind the /explore/ "tests recorded per month" plots
    (ADR-0010). Stored from the uniform summary endpoint
    (``components/{part_id}/tests``): every consortium's record carries
    ``created`` (HWDB record timestamp) + ``test_type.name``, with no
    per-consortium date logic. Re-synced wholesale per component type, so rows
    for a ``part_type_id`` are deleted and rewritten on each sync.

    ``created`` holds the date the plot bins on: the physics ``test_data``
    date for component types we've mapped (CE → "Test Date"), else the HWDB
    record timestamp. See ``events.physics_date_field`` and ADR-0010. Rows are
    keyed by ``part_id`` so the incremental sync can append per component.
    """

    part_type_id = models.CharField(max_length=20, db_index=True)
    part_id = models.CharField(max_length=50)
    test_type_name = models.CharField(max_length=100)
    created = models.DateTimeField()
    # #203: the record's HWDB creator (display name) — the checklist PID
    # chooser's "By" column; "" on rows mirrored before the column existed
    created_by = models.CharField(max_length=120, blank=True, default="")

    class Meta:
        indexes = [models.Index(fields=["part_type_id", "created"])]

    def __str__(self):
        return f"HwdbTestEvent({self.part_type_id}, {self.test_type_name}, {self.created:%Y-%m-%d})"


class HwdbTestData(InstanceScoped):
    """The LATEST test record per (item, test type) — its metadata only
    (#143, the FNAL Dashboard's downloader in mirror form:
    ``get_hwitem_test(pid, type, history=False)`` → first record). The
    record's ``test_data`` itself is not kept (#180: it doubled the mirror,
    2.5 GB of SiPM curves nothing read); ``HwdbTestValue`` holds it
    flattened per key, and HWDB serves the raw record on demand.

    Written by the per-type sync from the detailed ``components/{pid}/tests/
    {type_id}`` records it already fetches for registry types (and for
    types opted in via curation); ``full`` rewrites the type, ``incremental``
    fills new items.
    """

    part_type_id = models.CharField(max_length=20, db_index=True)
    part_id = models.CharField(max_length=50)
    test_type_id = models.IntegerField()
    test_type_name = models.CharField(max_length=100)
    test_id = models.IntegerField(null=True, blank=True)     # HWDB test record id
    created = models.DateTimeField(null=True, blank=True)    # HWDB record stamp
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_id", "test_type_id"], name="uniq_testdata_item_type")]
        indexes = [models.Index(fields=["instance", "part_type_id", "test_type_id"])]

    def __str__(self):
        return f"HwdbTestData({self.part_id}, {self.test_type_name})"


class HwdbTestValue(InstanceScoped):
    """One (record, key) of ``HwdbTestData``, flattened for serving: the
    leaf values under one path of one item's latest test record (#143).

    Why: a per-key request must not parse every item's whole test_data — a
    SiPM board's record is ~50 KB (IV curves) and one scalar key across
    8420 boards took 14 s that way. Here it is one indexed query of small
    rows. ``path`` is the JSON list of segments in the ``plotting.walk_keys``
    convention (lists of dicts add no segment); ``values`` is the flattened
    leaf list (an array key holds the whole array); ``nv`` = len(values) so
    the key inventory and the size cap are SUM/COUNT queries. ``shape``
    (#180) names the path segment each list level of ``values`` sits at
    (``plotting.dim_labels`` of the record, e.g. ``["Test Results", "SiPM",
    "V"]``) — what the Plot page labels an array key's dimensions with, read
    off the record at store time now that the record isn't kept; None on
    rows written before it existed (a Full re-sync fills it). ``_meta`` paths
    are not stored. Rewritten with its record by ``events.store_test_data``.
    """

    part_type_id = models.CharField(max_length=20)
    part_id = models.CharField(max_length=50)
    test_type_id = models.IntegerField()
    path = models.TextField()
    values = models.JSONField(default=list, blank=True)
    nv = models.IntegerField(default=0)
    shape = models.JSONField(null=True, blank=True)   # nullable: ADD COLUMN, no table rebuild (#180)

    class Meta:
        indexes = [
            models.Index(fields=["instance", "part_type_id", "test_type_id", "path"],
                         name="idx_testvalue_key"),
            models.Index(fields=["instance", "part_id", "test_type_id"], name="idx_testvalue_item"),
        ]

    def __str__(self):
        return f"HwdbTestValue({self.part_id}, {self.test_type_id}, {self.path})"


class HwdbComponentEvent(InstanceScoped):
    """One component registration for one component type, mirrored from HWDB.

    The raw events behind the /explore/ "components updated per month"
    plot (the inventory-activity view, complementing the test-record plot).
    From the component detail record (``components/{pid}``): ``created`` is the
    mint date; ``updated`` is the last-modified date the chart bins on (status
    change / QC upload bumps it). Synced in the same pass as ``HwdbTestEvent``;
    incremental syncs append new components, while ``components``/``full`` modes
    rewrite all rows. See ADR-0010.
    """

    part_type_id = models.CharField(max_length=20, db_index=True)
    part_id = models.CharField(max_length=50)
    created = models.DateTimeField(null=True, blank=True)   # HWDB mint date
    updated = models.DateTimeField(null=True, blank=True)   # HWDB last-modified
    serial_number = models.CharField(max_length=120, blank=True, default="")
    created_by = models.CharField(max_length=120, blank=True, default="")  # HWDB creator
    # Categorical facets off the same detail record, for the component-breakdown
    # bar charts (mirror-only, no extra fetch). Empty when not (yet) synced.
    status = models.CharField(max_length=120, blank=True, default="")
    # Raw HWDB status id. The display name collapses the obsolete ids 1-3
    # and the genuine id 0 into "Unknown" (#75), but the pack rule needs the
    # raw id: only the Shipping Procedure's four statuses (100/110/120/140)
    # may be linked, a rule HWDB's Web UI enforces but its REST API doesn't
    # (2026-07-29 probe — every id links; fix requested), so the picker
    # enforces it locally (#84). NULL = row mirrored before this was captured.
    status_id = models.IntegerField(null=True, blank=True)
    manufacturer = models.CharField(max_length=160, blank=True, default="")
    institution = models.CharField(max_length=160, blank=True, default="")
    # Binary QC flags off the same detail record (#51). NULL = row mirrored
    # before these were captured (a components/full re-sync backfills).
    is_installed = models.BooleanField(null=True, blank=True)
    qaqc_uploaded = models.BooleanField(null=True, blank=True)
    certified_qaqc = models.BooleanField(null=True, blank=True)
    # Containment + availability (issue #63). ``parent_part_id`` is the box or
    # assembly currently holding this item (detail record field; also kept
    # fresh by the shipment sync / the explorer's own pack writes via
    # ``refresh_box``); "" = free or not yet captured. ``enabled`` mirrors
    # HWDB's availability flag: an item created WITHOUT a status is born
    # disabled and ``PATCH components/{pid}/subcomponents`` refuses it ("not
    # yet available", 2026-09-18 dev probe); a status in the create payload
    # makes it available, a later status PATCH does not (only the enable
    # endpoint does, wiping comments). ``_mint_linkable`` creates everything
    # the Explorer mints with a status. NULL = not yet captured.
    parent_part_id = models.CharField(max_length=50, blank=True, default="",
                                      db_index=True)
    enabled = models.BooleanField(null=True, blank=True)
    # A cable's connections, for the Cable dashboard (#230): its own
    # ``/subcomponents`` rows as ``[{"via", "part_id", "position", "type_name",
    # "location", "status"}, …]`` — the END : connector, the device and its
    # position, with the device's saved location and Component Status, read
    # once per device. Read by the type's sync for a cable type only, and
    # again after the Explorer's own connects and removes. NULL = never read
    # (not a cable, or mirrored before this was captured); [] = not connected.
    cable_links = models.JSONField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["part_type_id", "updated"])]

    def __str__(self):
        return f"HwdbComponentEvent({self.part_type_id}, {self.updated:%Y-%m-%d})"


class ShipmentItem(InstanceScoped):
    """One shipping box (an item of a curated shipping-type leaf), mirrored from
    HWDB production (ADR-0013).

    Holds **only the latest location** — enough to render the Shipments panel's
    items list ("where is every box now") with zero live calls. The full
    location timeline and the box's manifest (subcomponents) are *not* mirrored;
    they're fetched live when a user expands a box (#44).

    ``location_id == 0`` is the HWDB "In Transit" sentinel (settled by the #42
    spike): ``is_in_transit`` keys off it. Rewritten wholesale per
    ``part_type_id`` on each sync — a disposable cache, like the rest of the
    mirror (ADR-0007).
    """

    part_type_id = models.CharField(max_length=20, db_index=True)
    part_id = models.CharField(max_length=50)  # the box's PID
    location_name = models.CharField(max_length=200, blank=True, default="")
    location_id = models.IntegerField(null=True, blank=True)  # 0 = "In Transit"
    n_contents = models.PositiveIntegerField(default=0)  # current subcomponents (#45+)
    last_arrived = models.DateTimeField(null=True, blank=True)
    # Derived from the full timeline at sync time (#45): shipped = first time it
    # entered transit; received = arrival at its current real location (null
    # while still in transit).
    shipped_date = models.DateTimeField(null=True, blank=True)
    received_date = models.DateTimeField(null=True, blank=True)
    # The latest REAL location event, kept even while the box is in transit
    # — the stop it left (Chao 2026-11-05, #212). Empty on rows mirrored
    # before this field existed, until their type re-syncs.
    last_stop_name = models.CharField(max_length=200, blank=True, default="")
    last_stop_date = models.DateTimeField(null=True, blank=True)
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["part_id"]
        indexes = [models.Index(fields=["part_type_id"])]

    @property
    def is_in_transit(self) -> bool:
        return self.location_id == 0

    @property
    def location_label(self) -> str:
        """The location to print: "In Transit" for the id-0 sentinel whatever
        HWDB currently names that row (#212: it was renamed to an institution
        in late 2026), else the mirrored name, else "—"."""
        if self.location_id == 0:
            return "In Transit"
        return self.location_name or "—"

    @property
    def last_received_label(self) -> str:
        """One cell for the tables (Chao 2026-11-05, #212): the last receipt
        as "2026-04-21 @ CERN" — for a box in transit, the stop it left; the
        bare place when no date is known; "In Transit" for a moving box with
        no stop on record (or mirrored before the stop was kept); "—" with
        no location at all."""
        moving = self.location_id == 0
        name = self.last_stop_name or ("" if moving else self.location_name)
        date = self.last_stop_date or (None if moving else self.received_date)
        if name and date:
            return f"{date:%Y-%m-%d} @ {name}"
        if name:
            return name
        return "In Transit" if moving else "—"

    def delivered_at(self, receiving_completed):
        """When this box counts as delivered (#212): the CETS receiving
        checklist completed AFTER the box last entered transit — a receipt
        from an earlier trip doesn't carry over once the box ships again.
        ``receiving_completed`` is that checklist's completion time, or None."""
        if receiving_completed is None:
            return None
        if self.shipped_date and receiving_completed < self.shipped_date:
            return None
        return receiving_completed

    def ship_status_with(self, receiving_completed) -> str:
        """Status bucket for the Shipments dashboard (#87, #212). In Transit
        wins; then delivered (see ``delivered_at``); otherwise contents decide
        — ≥1 item is "in packing" (not fully unpacked, or being packed for the
        next trip), 0 is an empty box ready to start packing. Whether a
        location is set doesn't matter. A shipping order's contents are the
        rows typed on its packing page (#252), counted here as any box's."""
        if self.location_id == 0:
            return "transit"
        if self.delivered_at(receiving_completed):
            return "delivered"
        return "packing" if self.n_contents else "empty"

    @property
    def ship_status(self) -> str:
        """The bucket with no receiving checklist in play (mirror-only callers)."""
        return self.ship_status_with(None)

    def __str__(self):
        return f"ShipmentItem({self.part_id}, {self.location_name})"


class BoxChecklist(InstanceScoped):
    """One ship/receive checklist run on one box (issue #65).

    The Explorer's answer to the Dashboard's local ``dash_shipping_conf.json``
    — but in the shared DB, so any teammate can resume any box's checklist
    from any browser. ``state`` holds per-scene form data under the
    Dashboard's page keys (``PreShipping1``…``PreShipping7``) so the final
    HWDB patch can be built byte-for-byte compatibly.
    """

    WORKFLOWS = [("preshipping", "Pre-Shipping"), ("shipping", "Shipping"),
                 ("receiving", "Receiving")]
    ROUTES = [("confirm_surf", "Shipping to SURF"),
              ("confirm_non_surf", "Shipping to non-SURF"),
              ("confirm_transshipping", "Transshipping to SURF")]

    part_id = models.CharField(max_length=50, db_index=True)
    workflow = models.CharField(max_length=20, choices=WORKFLOWS)
    route = models.CharField(max_length=24, choices=ROUTES, default="confirm_surf")
    current_scene = models.PositiveSmallIntegerField(default=1)
    state = models.JSONField(default=dict, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.CharField(max_length=150, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_id", "workflow"],
            name="one_checklist_per_box_workflow")]

    @property
    def is_surf(self) -> bool:
        return self.route == "confirm_surf"

    @property
    def route_label(self) -> str:
        return dict(self.ROUTES).get(self.route, "Shipping to SURF")

    def __str__(self):
        return f"BoxChecklist({self.part_id}, {self.workflow}, scene {self.current_scene})"


class OrderContents(InstanceScoped):
    """What a shipping order holds, said in words (#252): the rows of its
    packing list (``shipdocs.PACKING_COLUMNS``), typed on its packing page.
    An order links no items, so this stands where a box's linked
    sub-components do. Kept with the order, not in a checklist run — a fresh
    run does not lose them — and here alone until the pre-shipping run's
    last step uploads the packing list to HWDB."""

    part_id = models.CharField(max_length=50)
    rows = models.JSONField(default=list, blank=True)
    updated_by = models.CharField(max_length=150, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_id"], name="uniq_order_contents")]

    def __str__(self):
        return f"OrderContents({self.part_id}, {len(self.rows)} rows)"


class PackScan(InstanceScoped):
    """One PID scanned on a phone, queued for the same user's open packing
    page (issue #68). The phone's ``/scan/`` page appends rows; the packing
    picker polls for rows newer than the id it loaded with. Rows are
    disposable — a user's stale rows are swept on each new scan.

    Scan-to-cart: when the scan page is opened from a box's pack page its
    URL carries the box PID, and the submit endpoint links the item into
    that box immediately — ``ok``/``result`` record the outcome for both
    screens. ``ok`` NULL = legacy select-only scan (no box context).

    #170: a checklist's linking table listens too — its scan page carries
    ``target`` (the checklist item's PID) and ``free`` (the text as scanned,
    a serial number as well as a PID); each page polls only its own target,
    so a packing page open in another tab never takes a checklist's scans."""

    username = models.CharField(max_length=150, db_index=True)
    part_id = models.CharField(max_length=50)
    box_part_id = models.CharField(max_length=50, blank=True, default="")
    target = models.CharField(max_length=50, blank=True, default="")
    ok = models.BooleanField(null=True, blank=True)
    result = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"PackScan({self.username}, {self.part_id})"


class ActivityEvent(InstanceScoped):
    """One row on the Activities feed (#88): something changed, recorded as a
    side effect of work already happening — the feed never calls HWDB.

    Two sources: sync runs log ONE summary row per run and only when they
    mirrored something new (10,000 known items re-synced = no row); in-app
    writes (mint, pack, location, ES, checklists) log one row each. A rolling
    window — ``activity.prune()`` drops rows older than a month; the part
    page stays the authoritative history."""

    KIND_SYNC = "sync"
    KIND_MINTED = "minted"
    KIND_LOCATION = "location"
    KIND_PACK = "pack"
    KIND_ES = "es"
    KIND_CHECKLIST = "checklist"
    KIND_SPEC = "spec"
    KIND_CURATION = "curation"
    KIND_ITEM = "item"
    KIND_LABELS = {
        KIND_SYNC: "Sync",
        KIND_MINTED: "New box",
        KIND_LOCATION: "Location",
        KIND_PACK: "Packing",
        KIND_ES: "Exec summary",
        KIND_CHECKLIST: "Checklist",
        KIND_SPEC: "Item specs",
        KIND_CURATION: "Curation",
        KIND_ITEM: "Item edit",
    }

    kind = models.CharField(max_length=12)
    part_id = models.CharField(max_length=50, blank=True, default="")
    part_type_id = models.CharField(max_length=20, blank=True, default="")
    summary = models.TextField()
    actor = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def kind_label(self) -> str:
        return self.KIND_LABELS.get(self.kind, self.kind)

    def __str__(self):
        return f"ActivityEvent({self.kind}, {self.summary[:40]})"


class WatchSubscription(InstanceScoped):
    """One user's watch on a component type, box or item (#90).

    ``part_id`` set = a part-level watch (box or item; ``part_type_id`` rides
    along for context); ``part_id`` empty = a type-level watch. Notifications
    are DERIVED at read time from ``ActivityEvent`` rows matching the watch —
    there is no notification fan-out table. ``seen_at`` marks the last time
    the user looked at their watched feed; matching events newer than it are
    the unread count. ``username`` is the FNAL credkey (``activity.actor_of``),
    never the Django session user."""

    username = models.CharField(max_length=150, db_index=True)
    part_id = models.CharField(max_length=50, blank=True, default="")
    part_type_id = models.CharField(max_length=20, blank=True, default="")
    label = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    seen_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "username", "part_id", "part_type_id"],
            name="uniq_watch_per_user_target")]

    @property
    def display(self) -> str:
        return self.part_id or self.label or self.part_type_id

    def __str__(self):
        return f"WatchSubscription({self.username}, {self.display})"


class ShippingTypeOverride(InstanceScoped):
    """A component type promoted to "shipping type" from the UI (#101) — the
    runtime overlay over ``curation.yaml``'s ``shipping_types``, which stays
    the audited baseline. ``curation.shipping_types`` unions both; a yaml
    entry can't be removed here, an override can."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    added_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id"], name="uniq_shipping_type_override")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id}"


class TestDateSetting(InstanceScoped):
    """#146: which ``test_data`` field holds a type's real (physics) test
    date, set by architects from the Type View — the runtime overlay over
    the code registry ``events.TEST_DATE_SPECS`` (seed data now). ``path``
    is the key path as the Plot view lists it: dict keys only, list levels
    implicit (the first entry carrying the key stands for the list).
    Applied at sync time to every test type's records of the type; a
    record without a parseable value bins on its HWDB ``created`` stamp."""

    STYLES = [("ymd", "YYYY-MM-DD / YYYY/MM/DD"),
              ("dm-or-md", "DD-MM-YYYY or MM-DD-YYYY (each record settles itself)")]

    part_type_id = models.CharField(max_length=20, db_index=True)
    path = models.JSONField(default=list)
    style = models.CharField(max_length=12, choices=STYLES, default="ymd")
    day_first = models.BooleanField(default=True)    # dm-or-md: ambiguous days
    updated_by = models.CharField(max_length=150, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id"], name="uniq_test_date_setting")]

    @property
    def label(self) -> str:
        return " → ".join(str(seg) for seg in self.path)

    def spec(self) -> dict:
        """The registry-shaped entry ``events.extract_test_date`` reads."""
        return {"label": self.label, "path": list(self.path),
                "style": self.style, "day_first": self.day_first}

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} → {self.label}"


class ChildMintSetting(InstanceScoped):
    """#167: the sub-components New item mints and links along with a new
    item of this type (Anselmo: a PDS module's four supercells are
    bureaucratic objects that should exist the moment the module does).
    ``children`` = ``[{type_id, status_id, qaqc_uploaded, certified_qaqc}]``
    — which child types, and the status + QA/QC flags they are born with.
    Architects set it from the New item page ("remember for this type");
    the page then pre-fills it for everyone."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    children = models.JSONField(default=list)
    updated_by = models.CharField(max_length=150, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id"], name="uniq_child_mint_setting")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} → {self.children}"


class ChecklistDraft(InstanceScoped):
    """A partially-filled consortium checklist (#97).

    ``data`` holds the PARSED submission shape (``{section: {label: value}}``
    — the same thing the test record's DATA would carry), saved server-side
    per (item, checklist, user) so a run started on the shop floor finishes
    at a desk. Deleted the moment its submission lands in HWDB: HWDB owns
    everything permanent, this table only in-progress state. Photos are NOT
    drafted (files can't be); previous photo references survive via the
    revive merge. ``username`` is the FNAL credkey (``activity.actor_of``).
    A photo picked before Save draft stays on the user's device (the fill
    page caches it in IndexedDB, #151) — nothing reaches HWDB before
    Submit, since an upload there is permanent."""

    part_id = models.CharField(max_length=50, db_index=True)
    name = models.CharField(max_length=120)
    username = models.CharField(max_length=150, db_index=True)
    data = models.JSONField(default=dict, blank=True)
    # #151: a submission HWDB (or FNAL) could not take — the RAW form values
    # (the schema may not even have been loadable when it failed), which
    # re-fill the page for a Retry, and why. NULL = an ordinary draft.
    pending_post = models.JSONField(null=True, blank=True)
    pending_error = models.CharField(max_length=500, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_id", "name", "username"],
            name="uniq_checklist_draft")]

    def __str__(self):
        return f"ChecklistDraft({self.part_id}, {self.name}, {self.username})"


class ChecklistBookmark(InstanceScoped):
    """One user's bookmarked checklist (#111) — a quick link on the profile
    page to the type's PID chooser (#110), grouped there by System/Subsystem.
    Local-only, like watches; ``username`` is the FNAL credkey
    (``activity.actor_of``). ``name`` is the checklist's (file)name; a row
    with no name bookmarks the type's Resources page (Hajime 2026-11-20)."""

    username = models.CharField(max_length=150, db_index=True)
    part_type_id = models.CharField(max_length=20)
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["part_type_id", "name"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "username", "part_type_id", "name"],
            name="uniq_checklist_bookmark")]

    def __str__(self):
        return f"ChecklistBookmark({self.username}, {self.part_type_id}, {self.name})"


class InstitutionPref(InstanceScoped):
    """The institution a user last picked in any HWDB write form (#129) —
    the default the picker opens on next time, so a shop-floor user isn't
    scrolling a 100-row list for their own lab. Seeded once from the HWDB
    ``whoami`` affiliation when it names an institution exactly; a row with
    ``institution_id`` NULL records that the seed was tried and found
    nothing. ``username`` is the FNAL credkey (``activity.actor_of``)."""

    username = models.CharField(max_length=150, db_index=True)
    institution_id = models.IntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "username"], name="uniq_institution_pref")]

    def __str__(self):
        return f"InstitutionPref({self.username}, {self.institution_id})"


class HierarchySyncState(models.Model):
    """One row per HWDB instance recording that instance's last hierarchy
    (skeleton) sync run.

    Surfaces "hierarchy refreshed · 3h ago" and the node/system counts on
    /explore/. Was a singleton (the ``hwdb.LarasicSyncState`` pattern) until
    the dev instance arrived (#47).
    """

    instance = models.CharField(max_length=8, default="prod", unique=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    systems_count = models.PositiveIntegerField(default=0)
    nodes_count = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")

    @classmethod
    def get(cls, instance: str):
        obj, _ = cls.objects.get_or_create(instance=instance)
        return obj


class SheetJob(InstanceScoped):
    """#177: one uploaded spreadsheet tab of items on its way into HWDB.

    ``tabs`` holds every tab of the file parsed (the utility's key/value
    block, the column headers, the data rows), ``sheet`` the tab being
    uploaded (switching tabs re-maps and re-plans), ``mapping`` the column
    → field assignments, ``rows`` the plan — one entry per item record with its
    action, the changes to make, and its state (pending / done / error)
    as the apply step works through it. The apply runs in short requests
    driven by the page, so the plan is what lets a job continue after a
    reload, a timeout or a day; the file itself is never kept, and a job
    expires ``sheetupload.RETENTION_DAYS`` after its last change (pruned
    when the upload pages load, and daily by ``sheet_prune`` from cron)
    unless deleted sooner. ``username`` = the
    FNAL credkey."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    username = models.CharField(max_length=150, db_index=True)
    name = models.CharField(max_length=200)
    KIND_ITEM, KIND_TEST, KIND_IMAGE = "item", "test", "image"
    kind = models.CharField(max_length=8, default="item")   # #178 test records per row; #179 image rows
    test_name = models.CharField(max_length=200, blank=True, default="")
    tabs = models.JSONField(default=list, blank=True)
    sheet = models.JSONField(default=dict, blank=True)
    mapping = models.JSONField(default=dict, blank=True)
    rows = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"SheetJob({self.part_type_id}, {self.name}, {self.username})"

    @classmethod
    def prune(cls, days: int) -> int:
        """Drop every job untouched for ``days`` (all instances, all users)."""
        from django.utils import timezone
        from datetime import timedelta
        n, _ = cls.objects.filter(updated_at__lt=timezone.now() - timedelta(days=days)).delete()
        return n

    def counts(self) -> dict:
        """Plan rows by action (create / patch / skip / error) and by outcome:
        ``pending`` still to apply, ``done`` applied, ``created`` / ``updated``
        what the applied rows did, ``failed`` refused or lost at apply time."""
        c = {"create": 0, "patch": 0, "test": 0, "image": 0, "skip": 0, "error": 0, "pending": 0, "done": 0,
             "created": 0, "updated": 0, "posted": 0, "attached": 0, "failed": 0}
        for r in self.rows:
            c[r.get("action") or "error"] = c.get(r.get("action") or "error", 0) + 1
            if r.get("state") == "pending":
                c["pending"] += 1
            elif r.get("state") == "done" and r.get("action") != "skip":
                c["done"] += 1
                d = r.get("done") or []
                c["created" if "created" in d else "posted" if "test posted" in d
                  else "attached" if "attached" in d else "updated"] += 1
            elif r.get("state") == "error" and r.get("action") != "error":
                c["failed"] += 1
        return c


class UsageDay(models.Model):
    """One row per signed-in user per UTC day (#194): how many requests they
    made and when the last one was. Written by ``UsageMiddleware`` as one
    UPDATE per request, read only by the ops page. ``auth_user.last_login``
    alone undercounts — it moves at login and sessions last weeks. Not
    instance-scoped: a person is one user across /hw/ and /hw/dev/. Rows
    older than ``ops.USAGE_RETENTION_DAYS`` are pruned when the ops page
    loads."""

    username = models.CharField(max_length=150, db_index=True)
    day = models.DateField()
    requests = models.PositiveIntegerField(default=0)
    last_seen = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["username", "day"],
                                               name="usageday_username_day")]

    def __str__(self):
        return f"UsageDay({self.username}, {self.day}, {self.requests})"


class ConsortiumTypeOverride(InstanceScoped):
    """#199: a component type marked as a consortium's type — the virtual
    type holding its component list for the production status (#200,
    shown on the Detector area's pages) and its organizer checklists. The
    runtime overlay over ``curation.yaml``'s ``consortium_types``
    (``curation.consortium_types`` unions both), like
    ``ShippingTypeOverride``: set and unset from the type page by an
    architect (Chao 2026-10-08: the mark shows the component-list link,
    nothing sets it automatically)."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    added_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id"], name="uniq_consortium_type_override")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id}"


class ProductionPlan(InstanceScoped):
    """#200 (Anselmo): a component type's production plan — needed,
    completed by, needed by, a comment — as last read from the type's
    ``Production_plan_<type>.json`` image in HWDB (the store; every
    version kept there). One row per type: what the type page's *Plan*
    line, its dashboard's plan lines (#174) and the Detector area's
    overview read without an HWDB call. Rewritten by a save on the plan
    page and by a read of a consortium's status page. ``completed_by`` /
    ``needed_by`` are ``YYYY-MM`` strings, the plan lines' month
    convention; ``updated_by`` / ``updated`` are the plan's own stamp."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    # #206: "" = the type's own plan; a consortium type id = that consortium's
    # plan of a type two consortia list (HD and VD FEMBs)
    consortium = models.CharField(max_length=20, blank=True, default="")
    needed = models.IntegerField(null=True, blank=True)
    completed_by = models.CharField(max_length=7, blank=True, default="")
    needed_by = models.CharField(max_length=7, blank=True, default="")
    # #206: P6 activity ids the dates come from when set (the typed months are the fallback)
    p6_completed_id = models.CharField(max_length=60, blank=True, default="")
    p6_needed_id = models.CharField(max_length=60, blank=True, default="")
    # Anselmo 2026-10-26: the first batch's dates too (the first FEMBs let CRP production start) — a P6 id each, the typed month the fallback (Chao 2026-10-27)
    first_completed_by = models.CharField(max_length=7, blank=True, default="")
    first_needed_by = models.CharField(max_length=7, blank=True, default="")
    p6_first_completed_id = models.CharField(max_length=60, blank=True, default="")
    p6_first_needed_id = models.CharField(max_length=60, blank=True, default="")
    comment = models.TextField(blank=True, default="")
    # #261 (Anselmo 2026-12-11): a type whose HWDB items are batches — the Item Specs key holding the pieces in one item
    batch_key = models.CharField(max_length=120, blank=True, default="")
    updated_by = models.CharField(max_length=150, blank=True, default="")
    updated = models.CharField(max_length=40, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["part_type_id"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id", "consortium"], name="uniq_production_plan")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} plan"


class ProductionBatch(InstanceScoped):
    """#261 (Anselmo 2026-12-11): the pieces behind a batch type's items —
    the number each item holds in its Item Specs under ``key`` (the plan's
    Batch key), summed over the type's items in HWDB: all of them, those
    whose status counts as produced, those that passed QC; ``items`` is how
    many items were read and ``missing`` how many of them hold no number.
    The mirror keeps no specifications, so this is read from HWDB when a
    consortium's status page opens, and kept here for the overview and the
    export."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    key = models.CharField(max_length=120)
    items = models.IntegerField(default=0)
    missing = models.IntegerField(default=0)
    pieces = models.FloatField(default=0)
    made = models.FloatField(default=0)
    ok = models.FloatField(default=0)
    read_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["part_type_id", "key"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id", "key"], name="uniq_production_batch")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} × {self.key}"


class ProductionCount(InstanceScoped):
    """#251 (Anselmo 2026-12-02): a type's numbers typed by hand — the
    spares planned, how many are produced and have passed QC whatever
    HWDB holds yet, and how many are at the factory — as last read from the type's
    ``Production_counts_<type>.json`` image in HWDB (the store; every
    version kept there). One row per type and consortium, as
    ``ProductionPlan``; what the overview's tables read without an HWDB
    call. Rewritten by a save on the plan page and by a read of a
    consortium's status page."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    consortium = models.CharField(max_length=20, blank=True, default="")   # as ProductionPlan's
    spares = models.IntegerField(null=True, blank=True)
    produced = models.IntegerField(null=True, blank=True)
    passed_qc = models.IntegerField(null=True, blank=True)
    at_factory = models.IntegerField(null=True, blank=True)   # Anselmo 2026-12-03: of a part, those at the factory that builds them in
    updated_by = models.CharField(max_length=150, blank=True, default="")
    updated = models.CharField(max_length=40, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["part_type_id"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id", "consortium"], name="uniq_production_count")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} counts"


class ProductionList(InstanceScoped):
    """#200: a consortium type's component list — the ordered
    ``[{type, label}]`` rows of its ``Production_list_<type>.json`` image
    in HWDB, as last read — so the Detector area's overview draws every
    consortium's table from the caches alone. Rewritten by a save on the
    list page and by a read of the consortium's status page."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    rows = models.JSONField(default=list)
    links = models.JSONField(default=list, blank=True)   # Anselmo 2026-12-03: the table's links, [{label, url}] — spreadsheets kept elsewhere
    parts = models.JSONField(default=dict, blank=True)   # #265: what the listed types are made of, {type: {part type: positions}} — HWDB's sub-component positions as last read
    read_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["part_type_id"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id"], name="uniq_production_list")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} list"


class InstallationPlan(InstanceScoped):
    """#217: a type's installation plan — the steps of its
    ``Installation_plan_<type>.json`` image in HWDB as last read, each
    part with the test type its checklist resolved to — so the
    Installation overview draws from the cache alone. Rewritten by a save
    on the edit page and by a read of the plan's page."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    steps = models.JSONField(default=list)
    read_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["part_type_id"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id"], name="uniq_installation_plan")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} installation plan"


class InstallationMap(InstanceScoped):
    """#219: the 3D installation map of a type — which HWDB component
    type each kind of displayed position (``links``: kind → type id) is
    linked to. Kept here; *Sync to HWDB* posts it as the type's
    ``Installation_map_<type>.json`` image, and a page with no row
    restores it from the newest one. ``synced`` False: changed since."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    links = models.JSONField(default=dict)
    synced = models.BooleanField(default=False)
    updated_by = models.CharField(max_length=150, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["part_type_id"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id"], name="uniq_installation_map")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} installation map"


class DetectorPositions(InstanceScoped):
    """#241: a detector's catalogue of Detector Positions — its
    ``Detector_positions_<type>.json`` image in HWDB as last read
    (``data``, the file as stored; ``image_id``, which version) — so pages
    list names without an HWDB call. Rewritten by a save and by a read of
    the catalogue's page that finds a newer version (``positions.py``)."""

    part_type_id = models.CharField(max_length=20, db_index=True)
    data = models.JSONField(default=dict)
    image_id = models.CharField(max_length=64, blank=True, default="")
    read_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["part_type_id"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "part_type_id"], name="uniq_detector_positions")]

    def __str__(self):
        return f"{self.instance}:{self.part_type_id} detector positions"


class DetectorPositionItem(InstanceScoped):
    """#243: who is where in a detector, as the Explorer last knew — the
    item ``part_id`` names ``position`` in its Item Specs
    (``DATA["Detector Position"]``). HWDB is where it is true; a row is
    written with each Install / Remove / Move made in the Explorer and
    the table of a detector is rebuilt from HWDB on request
    (``positions.py``), so the pages show a family's positions filled or
    free without reading its items. ``detector`` is the type that carries
    the catalogue. An item is at one position; a position may, wrongly, be
    named by two items — the page says so."""

    detector = models.CharField(max_length=20, db_index=True)
    position = models.CharField(max_length=80, db_index=True)
    part_id = models.CharField(max_length=50)
    part_type_id = models.CharField(max_length=20)
    set_by = models.CharField(max_length=150, blank=True, default="")
    set_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "part_id"]
        constraints = [models.UniqueConstraint(
            fields=["instance", "detector", "part_id"], name="uniq_detector_position_item")]

    def __str__(self):
        return f"{self.instance}:{self.part_id} at {self.position}"


class P6Upload(models.Model):
    """#206 (Anselmo 2026-10-20): the project's P6 schedule as last
    uploaded — the monthly ``Float_Chart_Activities_Combined.xlsx`` the
    project manager exports. One row, project-wide (not per instance): who
    uploaded which file when. The file itself is not kept; its activities
    are ``P6Activity`` rows, replaced by every upload."""

    uploaded = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.CharField(max_length=150, blank=True, default="")
    filename = models.CharField(max_length=200, blank=True, default="")
    n_rows = models.IntegerField(default=0)

    def __str__(self):
        return f"P6 {self.filename} ({self.uploaded:%Y-%m-%d})"


class P6Activity(models.Model):
    """#206: one P6 activity of the last upload — a production activity
    (its *Production End Date*) or an installation activity (its
    *Installation Start Date*). A plan names one of each by id; the
    status table reads the dates here. Rows of the spreadsheet are
    batches, so an id repeats across rows: one row per (id, kind)."""

    KIND_PROD, KIND_INSTALL = "prod", "install"

    activity_id = models.CharField(max_length=60, db_index=True)
    kind = models.CharField(max_length=8)
    name = models.CharField(max_length=300, blank=True, default="")
    date = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=40, blank=True, default="")   # Forecast / Not found in P6 / …
    detector = models.CharField(max_length=8, blank=True, default="")   # HD / VD
    sheet = models.CharField(max_length=60, blank=True, default="")
    component = models.CharField(max_length=120, blank=True, default="")
    notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["sheet", "activity_id"]
        constraints = [models.UniqueConstraint(fields=["activity_id", "kind"], name="uniq_p6_activity")]

    def __str__(self):
        return f"{self.activity_id} ({self.kind})"


class Issue(models.Model):
    """#268 / #269 (Anselmo + Chao 2026-12-19): a technical issue being
    tracked — the Explorer's own record, not a copy of anything in HWDB, so
    the database file's backup is its only one. Project-wide (not per
    instance): the issues are the real detector's. Its number is its id;
    nothing is deleted. ``status`` is the latest ``IssueEvent``'s, kept
    here for the list; ``responsible`` is a name, and where it is a login's
    FNAL username that login may set the status (``issues.may``)."""

    title = models.CharField(max_length=200)
    consortium = models.CharField(max_length=20)   # its group: a consortium type's id on prod, one of the production page's tables (Chao 2026-12-19) — its name and detector are the mirror's
    impacts = models.JSONField(default=list, blank=True)   # of issues.IMPACTS
    status = models.CharField(max_length=20)   # a key of issues.STATUSES
    responsible = models.CharField(max_length=150, blank=True, default="")
    description = models.TextField(blank=True, default="")   # Markdown
    links = models.JSONField(default=list, blank=True)   # [{label, url}], as ProductionList's
    opened_by = models.CharField(max_length=150)
    opened_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"#{self.pk} {self.title}"


class IssueEvent(models.Model):
    """#269 / #270: a line of an issue's thread — a status it took, a
    comment, or the two in one save (GitHub's "Close with comment").
    ``status`` is empty for a comment alone, ``text`` (Markdown) for a
    status alone. ``date`` is the day it holds from — a status may be
    entered with a past one — and ``at`` when it was entered; the thread
    and the issue's current status go by ``date``. One at the issue's
    opening and one per change, so the history is whole for the Timeline
    (#271). A comment deleted keeps its row: the text goes, who and when
    stay. So does a status deleted (Chao 2026-12-21: an issue closed and
    reopened is one that was never done, and its closing is not to show
    in the reports): ``status`` is emptied, so nothing that reads the
    statuses counts it, and what it was, who took it away and when stay
    for the thread to say."""

    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="events")
    status = models.CharField(max_length=20, blank=True, default="")
    text = models.TextField(blank=True, default="")
    date = models.DateField()
    by = models.CharField(max_length=150)
    at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)   # the comment's text changed
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.CharField(max_length=150, blank=True, default="")
    status_deleted = models.CharField(max_length=20, blank=True, default="")   # the status this line had
    status_deleted_at = models.DateTimeField(null=True, blank=True)
    status_deleted_by = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        ordering = ["date", "at", "pk"]

    def __str__(self):
        return f"#{self.issue_id} {self.status or 'comment'} {self.date}"


class HwdbPerson(models.Model):
    """#274 (Chao 2026-12-19): a person of HWDB — the Explorer's copy of
    prod's users (``GET users``), the roles each holds (``GET roles``) and
    each one's flags (``GET users/<id>``), so a username has a name and a
    role's holders can be read without the person being logged in. Prod's
    alone: the issues go by prod's roles (#268). No email is kept: nothing
    here uses one. The rows are replaced whole at a refresh
    (``people.refresh``); ``synced_at`` is that refresh's time on every
    row, or a later one where the person was read again alone
    (``people.refresh_one``). ``active`` is None for a person whose own record could not be
    read — shown as the active are, since only one known to be inactive
    is left out."""

    user_id = models.IntegerField(unique=True)   # HWDB's
    username = models.CharField(max_length=150, db_index=True)   # the FNAL username, as a login's
    full_name = models.CharField(max_length=200)
    roles = models.JSONField(default=list, blank=True)   # [{id, name}], by name
    active = models.BooleanField(null=True)
    administrator = models.BooleanField(default=False)
    architect = models.BooleanField(default=False)
    synced_at = models.DateTimeField()

    class Meta:
        ordering = ["full_name", "username"]

    def __str__(self):
        return f"{self.full_name} ({self.username})"


class IssueSubscription(models.Model):
    """#275 (Chao 2026-12-21: "a way to 'notify' a user if they are
    mentioned … user can also subscribe to an issue"): a person following
    an issue — a row while they do. Made by Subscribe on its page, and for
    whoever takes part in it or is called to it, as GitHub does: its
    opener, one who comments or sets its status, its responsible, one
    mentioned. ``seen_at`` is when they last opened the issue's page; what
    was added to its thread since by someone else is unread, and so is the
    issue for one who has not opened it since being mentioned or assigned
    (None). ``username`` is the FNAL username (``activity.actor_of``)."""

    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="subscriptions")
    username = models.CharField(max_length=150, db_index=True)
    seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["issue", "username"], name="uniq_issue_subscription")]

    def __str__(self):
        return f"{self.username} → #{self.issue_id}"
