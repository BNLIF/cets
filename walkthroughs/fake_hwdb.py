"""A stand-in for HWDB, shared by the topics: what a page writes is what it reads back. Made-up names only."""
import copy
from unittest import mock

from walkthroughs.steps import day

INSTITUTIONS = {0: "In Transit", 128: "Brookhaven National Laboratory", 186: "Sanford Underground Research Facility"}
PASSED = {"id": 120, "name": "QA/QC Tests - Passed All"}
ROLE = {"id": 5, "name": "tester"}


def _type(pid):
    return pid.rsplit("-", 1)[0]


class Hwdb:
    """``types``: {type id: name}; ``pids``: the items; ``positions``: {pid: {position: the type it takes}}.
    ``api`` is what the views get in place of the client."""

    def __init__(self, types, pids, positions=None):
        self.types, self.pids = types, pids
        self.accepts = positions or {}
        self.contents = {pid: dict.fromkeys(p) for pid, p in self.accepts.items()}
        self.specs, self.images = {}, {}
        self.locations = {pid: [self._place(128, day(-20))] for pid in pids}
        self.api = api = mock.MagicMock()
        for name in ("get_component", "get_component_type", "get_subcomponents", "get_locations", "get_images",
                     "patch_component", "patch_subcomponents", "post_location", "post_component_image", "_make_request"):
            getattr(api, name).side_effect = getattr(self, name)
        for name in ("get_component_type_images", "get_test_types", "get_tests", "get_container"):
            getattr(api, name).return_value = {"status": "OK", "data": []}
        api.get_institutions.return_value = {"data": [
            {"id": i, "name": n, "country": {"code": "US", "name": "United States"}} for i, n in INSTITUTIONS.items()]}
        api.whoami.return_value = {"data": {"username": "trainee", "full_name": "Sam Trainee", "email": "sam@example.org",
                                            "affiliation": INSTITUTIONS[186], "roles": [ROLE]}}
        api.get_qrcode_response.side_effect = RuntimeError("the stand-in draws no QR code")

    @staticmethod
    def _place(institution, arrived, comments=""):
        return {"location": {"id": institution, "name": INSTITUTIONS[institution]}, "arrived": arrived,
                "creator": "trainee", "comments": comments}

    def add_image(self, pid, name, by="Sam Trainee", comments=""):
        rows = self.images.setdefault(pid, [])
        rows.append({"image_id": f"img{len(rows) + 1}", "image_name": name, "created": day(0), "comments": comments,
                     "creator": {"name": by}})
        return rows[-1]["image_id"]

    # ---- reads ----
    def get_component(self, pid, *a, **k):
        t = _type(pid)
        return {"status": "OK", "data": {
            "part_id": pid, "status": PASSED, "certified_qaqc": True, "qaqc_uploaded": True, "enabled": True,
            "serial_number": f"SN-{pid[-3:]}", "comments": "", "created": day(-30), "creator": {"name": "trainee"},
            "manufacturer": {"id": 7, "name": "Example Co."},
            "country_of_origin": {"code": "US", "name": "United States"},
            "institution": {"id": 128, "name": INSTITUTIONS[128]},
            "specifications": [copy.deepcopy(self.specs.get(pid, {"DATA": {}}))],
            "component_type": {"name": self.types[t], "part_type_id": t}}}

    def get_component_type(self, t, *a, **k):
        connectors = next((p for pid, p in self.accepts.items() if _type(pid) == t), {})
        return {"status": "OK", "data": {"part_type_id": t, "name": self.types[t], "roles": [ROLE],
                                         "connectors": dict(connectors)}}

    def get_subcomponents(self, pid, *a, **k):
        return {"data": [{"part_id": c, "type_name": self.types[_type(c)], "functional_position": p, "operation": "mount"}
                         for p, c in self.contents.get(pid, {}).items() if c]}

    def get_locations(self, pid, *a, **k):
        return {"data": copy.deepcopy(self.locations[pid])}

    def get_images(self, pid, *a, **k):
        return {"status": "OK", "data": list(self.images.get(pid, []))}

    def _make_request(self, method, path, params=None, **k):
        """The one raw call the pages make: a type's listing."""
        inside = {c: box for box, held in self.contents.items() for c in held.values() if c}
        rows = [] if (params or {}).get("enabled") == "false" else [
            {"part_id": p, "status": PASSED, "parent_part_id": inside.get(p)} for p in self.pids if _type(p) in path]
        return {"data": rows, "pagination": {"pages": 1}}

    # ---- writes ----
    def patch_component(self, pid, payload):
        self.specs[pid] = copy.deepcopy(payload["specifications"])
        return {"status": "OK"}

    def patch_subcomponents(self, pid, payload):
        self.contents[pid].update(payload["subcomponents"])
        return {"status": "OK", "data": "Updated"}

    def post_location(self, pid, payload):
        self.locations[pid].insert(0, self._place(payload["location"]["id"], payload["arrived"], payload.get("comments") or ""))
        return {"status": "OK"}

    def post_component_image(self, pid, f, name, comments="", **k):
        return {"status": "OK", "image_id": self.add_image(pid, name, comments=comments)}
