"""Direct tests for hwdb.api_client.FnalDbApiClient.

Most callers mock at the ``_make_request`` boundary, so the client's own
plumbing (Session reuse, multipart uploads) wasn't covered by existing
tests. Adding the Session in 6f91e95 broke ``attach_test_image`` silently
because it still referenced the removed ``base_headers`` attribute and the
upload layer swallows the resulting AttributeError. These tests guard
against that class of regression.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest import mock

from django.test import TestCase, override_settings

from hwdb.api_client import FnalDbApiClient


class FnalDbApiClientSessionTest(TestCase):
    def test_auth_header_lives_on_session(self):
        api = FnalDbApiClient("https://example/api", "fake-bearer")
        self.assertEqual(
            api.session.headers.get("Authorization"),
            "Bearer fake-bearer",
        )
        # No leftover stateful attribute that callers might still reference.
        self.assertFalse(hasattr(api, "base_headers"))

    def test_every_call_carries_a_timeout(self):
        """A call with no timeout waits forever on a connection the network
        lost mid-flight; only gunicorn's worker kill ends it, and the sync
        page freezes on its last line (twister, 2026-09-30)."""
        api = FnalDbApiClient("https://example/api", "fake-bearer")
        fake_resp = mock.Mock()
        fake_resp.ok = True
        fake_resp.json.return_value = {"status": "OK", "data": {}}
        with mock.patch.object(api.session, "request", return_value=fake_resp) as req:
            api._make_request("GET", "components/D00000000001-00001")
        connect, read = req.call_args.kwargs["timeout"]
        self.assertGreater(connect, 0)
        self.assertGreater(read, 0)

    def test_attach_test_image_uses_session_post(self):
        """The multipart upload must go through ``self.session.post`` so the
        session's Authorization header applies. If it ever falls back to a
        bare ``requests.post`` with no auth, HWDB returns 401 and the upload
        silently drops the CSV (the orchestrator's ``except Exception`` makes
        the failure invisible).
        """
        api = FnalDbApiClient("https://example/api", "fake-bearer")
        with tempfile.TemporaryDirectory() as tmp:
            csv = Path(tmp) / "002_00001_RT.csv"
            csv.write_bytes(b"col1,col2\n1,2\n")

            fake_resp = mock.Mock()
            fake_resp.ok = True
            fake_resp.json.return_value = {"status": "OK", "image_id": 42}
            fake_resp.raise_for_status.return_value = None

            with mock.patch.object(api.session, "post", return_value=fake_resp) as post:
                body = api.attach_test_image(123, str(csv))

        self.assertEqual(body, {"status": "OK", "image_id": 42})
        post.assert_called_once()
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://example/api/component-tests/123/images")
        # files kwarg present, headers not overridden (so session auth applies).
        self.assertIn("files", kwargs)
        self.assertNotIn("headers", kwargs)

    def test_find_components_by_serial_returns_every_match(self):
        """#168: HWDB doesn't enforce unique serials — the resolver needs
        every holder; the older single-hit helper keeps its first-row rule."""
        api = FnalDbApiClient("https://example/api", "fake-bearer")
        fake_resp = mock.Mock(ok=True)
        fake_resp.json.return_value = {"data": [{"part_id": "T-1"}, {"part_id": "T-2"}]}
        with mock.patch.object(api.session, "request", return_value=fake_resp) as req:
            rows = api.find_components_by_serial("T", "HPK1")
            one = api.find_component_by_serial("T", "HPK1")
        self.assertEqual([r["part_id"] for r in rows], ["T-1", "T-2"])
        self.assertEqual(one, {"part_id": "T-1"})
        args, kwargs = req.call_args
        self.assertEqual((args[0], args[1], kwargs["params"]), ("GET", "https://example/api/component-types/T/components", {"serial_number": "HPK1"}))

    def test_patch_subcomponents_sends_vacated_positions_first(self):
        """HWDB applies the positions dict in order and refuses a PID still
        sitting in a later position ("already in use") — moving an item to
        an earlier-sorting position needs its old position vacated first
        (Hajime, dev 2026-09-20)."""
        api = FnalDbApiClient("https://example/api", "fake-bearer")
        fake_resp = mock.Mock(ok=True)
        fake_resp.json.return_value = {"status": "OK"}
        with mock.patch.object(api.session, "request", return_value=fake_resp) as req:
            api.patch_subcomponents("P-1", {"component": {"part_id": "P-1"}, "subcomponents": {
                "LAr 12": "S-4", "LAr 13": None, "LAr 14": "S-9"}})
        sent = req.call_args.kwargs["json"]
        self.assertEqual(list(sent["subcomponents"].items()), [("LAr 13", None), ("LAr 12", "S-4"), ("LAr 14", "S-9")])
        self.assertEqual(sent["component"], {"part_id": "P-1"})

    def test_post_test_type_hits_the_spec_endpoint_with_json_body(self):
        """Test-type creation (the ES auto-create) must POST the TestTypeIn
        body to ``component-types/{ptid}/test-types`` — the path is from the
        OpenAPI spec (v2.27.0RC), unwrapped by any official client."""
        api = FnalDbApiClient("https://example/api", "fake-bearer")
        payload = {"name": "ES", "specifications": {},
                   "component_type": {"part_type_id": "D00599800007"}}

        fake_resp = mock.Mock()
        fake_resp.ok = True
        fake_resp.json.return_value = {"status": "OK"}

        with mock.patch.object(api.session, "request", return_value=fake_resp) as req:
            body = api.post_test_type("D00599800007", payload)

        self.assertEqual(body, {"status": "OK"})
        args, kwargs = req.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(args[1], "https://example/api/component-types/D00599800007/test-types")
        self.assertEqual(kwargs["json"], payload)


class ConnectorsV2Test(TestCase):
    """#210: positions are written through the v2 connectors endpoint —
    same instance base with the version segment swapped, PUT for the
    complete set, PATCH to merge — with ``part_type_id`` in the body."""

    def test_put_and_patch_hit_v2_with_the_body(self):
        api = FnalDbApiClient("https://example/cdbdev/api/v1", "b")
        fake_resp = mock.Mock()
        fake_resp.ok = True
        fake_resp.json.return_value = {"status": "OK", "data": {}}
        conns = {"my sub 1": ["D00599800033", "Z00100300080"]}
        with mock.patch.object(api.session, "request", return_value=fake_resp) as req:
            api.put_component_type_connectors("D00599800012", conns)
            api.patch_component_type_connectors("D00599800012", conns)
        (put, patch) = [c.args for c in req.call_args_list]
        self.assertEqual(put[:2], ("PUT", "https://example/cdbdev/api/v2/component-types/D00599800012/connectors"))
        self.assertEqual(patch[:2], ("PATCH", "https://example/cdbdev/api/v2/component-types/D00599800012/connectors"))
        for c in req.call_args_list:
            self.assertEqual(c.kwargs["json"], {"part_type_id": "D00599800012", "connectors": conns})
        # v1 reads are untouched
        with mock.patch.object(api.session, "request", return_value=fake_resp) as req:
            api.get_component_type("D00599800012")
        self.assertEqual(req.call_args.args[1], "https://example/cdbdev/api/v1/component-types/D00599800012")


class FnalDbApiClientMemoTest(TestCase):
    """#172: ``memo=True`` answers a repeated type / sub-components GET from
    the client's own memo — a checklist page with four supercell tables
    read the same type eight times. Writes drop it; other GETs are never
    memoised; the caller gets its own copy."""

    def _api(self, memo=True):
        api = FnalDbApiClient("https://example/api", "b", memo=memo)
        self.calls = []

        def fake(method, url, headers=None, json=None, params=None, timeout=None):
            self.calls.append((method, url.split("/api/")[1]))
            r = mock.Mock(); r.ok = True
            r.json.return_value = {"status": "OK", "data": {"connectors": {"P1": "D004"}, "n": len(self.calls)}}
            return r
        api.session.request = fake
        return api

    def test_repeated_reads_hit_the_memo_and_writes_drop_it(self):
        api = self._api()
        a = api.get_component_type("Z104")
        b = api.get_component_type("Z104")
        api.get_subcomponents("Z104-00001"); api.get_subcomponents("Z104-00001")
        self.assertEqual(self.calls, [("GET", "component-types/Z104"), ("GET", "components/Z104-00001/subcomponents")])
        self.assertEqual(a, b)
        a["data"]["connectors"]["P1"] = "changed"      # the caller's copy, not the memo's
        self.assertEqual(api.get_component_type("Z104")["data"]["connectors"]["P1"], "D004")
        api.patch_subcomponents("Z104-00001", {"component": {"part_id": "Z104-00001"}, "subcomponents": {}})
        api.get_subcomponents("Z104-00001")
        self.assertEqual([c for c in self.calls if c[0] == "GET"][-1], ("GET", "components/Z104-00001/subcomponents"))
        self.assertEqual(len(self.calls), 4)                 # 2 reads, the write, the re-read

    def test_a_types_spec_history_is_asked_for_and_never_memoised(self):
        api = FnalDbApiClient("https://example/api", "b", memo=True)
        sent = []

        def fake(method, url, headers=None, json=None, params=None, timeout=None):
            sent.append(params)
            r = mock.Mock(); r.ok = True
            r.json.return_value = {"status": "OK", "data": {}}
            return r
        api.session.request = fake
        api.get_component_type("Z104", history=True); api.get_component_type("Z104", history=True)
        api.get_component_type("Z104")
        self.assertEqual(sent, [{"history": "true"}, {"history": "true"}, None])   # #260: every version, as HWDB has it now

    def test_other_reads_and_memo_off_are_untouched(self):
        api = self._api()
        api.get_component("Z104-00001"); api.get_component("Z104-00001")
        self.assertEqual(len(self.calls), 2)
        api = self._api(memo=False)
        api.get_component_type("Z104"); api.get_component_type("Z104")
        self.assertEqual(len(self.calls), 2)


class PlainIdsTest(TestCase):
    """HWDB dev 2026-09-28: listings answer ``part_id`` in the label form
    (PID-CC###) while the detail and the tests routes want the plain PID —
    every response is reduced to plain ids at the client."""

    def test_listing_rows_and_detail_lose_the_label_suffix(self):
        api = FnalDbApiClient("https://example/api", "fake-bearer")
        fake_resp = mock.Mock(ok=True)
        fake_resp.json.return_value = {"data": [
            {"part_id": "Z00100100065-00010-US001", "parent_part_id": "Z00100100065-00001-US186"},
            {"part_id": "Z00100100065-00011", "parent_part_id": None},
            {"part_id": "Z00100300080-00001.END1:3"},            # a cable-end ref without the codes stays
            "not a row"]}
        with mock.patch.object(api.session, "request", return_value=fake_resp):
            rows = api.get_component_types("Z00100100065")["data"]
        self.assertEqual([r.get("part_id") for r in rows if isinstance(r, dict)],
                         ["Z00100100065-00010", "Z00100100065-00011", "Z00100300080-00001.END1:3"])
        self.assertEqual(rows[0]["parent_part_id"], "Z00100100065-00001")
        fake_resp.json.return_value = {"data": {"part_id": "Z00100100065-00010-US001", "serial_number": "s"}}
        with mock.patch.object(api.session, "request", return_value=fake_resp):
            self.assertEqual(api.get_component("Z00100100065-00010")["data"]["part_id"], "Z00100100065-00010")
        fake_resp.json.return_value = {"status": "OK", "part_id": "Z00100100065-00026-US128"}   # a create's answer is top-level
        with mock.patch.object(api.session, "request", return_value=fake_resp):
            self.assertEqual(api.create_component("Z00100100065", {})["part_id"], "Z00100100065-00026")

    def test_cable_refs_and_the_container_lose_the_codes_too(self):
        """Dev 2026-11-20 (#223): the codes sit INSIDE a cable-end ref,
        before its ``.END:n`` or ``.position``, and on the nested
        ``container`` of a /container row."""
        api = FnalDbApiClient("https://example/api", "fake-bearer")
        fake_resp = mock.Mock(ok=True)
        fake_resp.json.return_value = {"data": [
            {"part_id": "Z00100300035-00001-US186.Flange:7", "functional_position": "Cold FC Bot"},
            {"part_id": "Z00100300064-00004-US186.Warm Outer CRP SH", "cable_connector": "FCP Flange:1"},
            {"part_id": "Z00100300073-00020-US186",
             "container": {"part_id": "Z00100300072-00004-US186"}}]}
        with mock.patch.object(api.session, "request", return_value=fake_resp):
            rows = api.get_subcomponents("Z00100300037-00001")["data"]
        self.assertEqual([r["part_id"] for r in rows],
                         ["Z00100300035-00001.Flange:7",
                          "Z00100300064-00004.Warm Outer CRP SH",
                          "Z00100300073-00020"])
        self.assertEqual(rows[2]["container"]["part_id"], "Z00100300072-00004")



class ProductionGuardTest(TestCase):
    """#259 (Chao 2026-12-05 / 07): the two rules HWDB does not have — a
    production file is written by a holder of one of the type's
    ``-coordinator`` roles only, and an account named in
    ``PLANS_ONLY_USERS`` writes nothing but production files. Applied where
    every write passes."""
    T, PID = "D00400300001", "D00400300001-00007"

    def setUp(self):
        from hwdb import api_client
        api_client._OWNER.clear()   # unless a test notes one, a token minted elsewhere: the account is asked of HWDB

    def _api(self, mine, of_type, username="lead", bearer="b"):
        """A client whose account ``username`` holds role ids ``mine`` and
        whose type ``T`` lists ``of_type`` (``{id: name}``); ``self.calls``
        is what reached HWDB."""
        from hwdb import api_client
        api_client._ME.clear()
        api = FnalDbApiClient("https://example/api", bearer)
        self.calls = []

        def answer(method, url):
            path = url.split("/api/")[1]
            self.calls.append((method, path))
            r = mock.Mock(ok=True)
            if path == "users/whoami":
                if mine is None:
                    raise ConnectionError("down")
                r.json.return_value = {"data": {"username": username, "roles": [{"id": i, "name": f"r{i}"} for i in mine]}}
            elif method == "GET" and path == f"component-types/{self.T}":
                r.json.return_value = {"data": {"roles": [{"id": i, "name": n} for i, n in of_type.items()]}}
            else:
                r.json.return_value = {"status": "OK", "data": {}}
            return r
        api.session.request = lambda method, url, **kw: answer(method, url)
        api.session.post = lambda url, **kw: answer("POST", url)
        return api

    def _writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def _every_other_write(self, api):
        from io import BytesIO
        return [
            lambda: api.create_component(self.T, {}), lambda: api.bulk_update_components(self.T, {}),
            lambda: api.post_test_type(self.T, {}), lambda: api.patch_component(self.PID, {}),
            lambda: api.patch_subcomponents(self.PID, {"subcomponents": {}}), lambda: api.enable_component(self.PID),
            lambda: api.post_location(self.PID, {}), lambda: api.post_test(self.PID, {}),
            lambda: api.post_component_image(self.PID, BytesIO(b""), "ES.pdf"),
            lambda: api.post_test_image(7, BytesIO(b""), "plot.png"),
            lambda: api.post_component_type_image(self.T, BytesIO(b"{}"), f"Checklist_{self.T}_QC.json"),
            lambda: api.post_component_type_image(self.T, BytesIO(b"{}"), f"ES_{self.T}_x.json"),
            lambda: api.patch_component_type(self.T, {}), lambda: api.put_component_type_connectors(self.T, {}),
            lambda: api.patch_component_type_connectors(self.T, {}), lambda: api.post_component_type("D", 4, 3, {}),
            lambda: api.post_component({}),
        ]

    @override_settings(PLANS_ONLY_USERS=["fnal:lead", "other"])
    def test_a_named_account_writes_the_production_files_and_nothing_else(self):
        from io import BytesIO

        from hwdb.api_client import WriteRefused
        api = self._api([13, 24], {13: "SiPM_test", 24: "PDS-coordinator"})     # a working role too: named is named
        for name in (f"Production_plan_{self.T}.json", f"Production_counts_{self.T}_Z00100600001.json", f"Production_list_{self.T}.json"):
            api.post_component_type_image(self.T, BytesIO(b"{}"), name)
        api.post_component_type_image(self.T, BytesIO(b"{}"), f"Checklist_{self.T}_Resources.json", production=True)   # the Resources table says so itself
        self.assertEqual(len(self._writes()), 4)
        self.assertEqual(self.calls.count(("GET", "users/whoami")), 1)                 # asked once, and the type once
        self.assertEqual(self.calls.count(("GET", f"component-types/{self.T}")), 1)
        for write in self._every_other_write(api):
            with self.assertRaises(WriteRefused) as cm:
                write()
            self.assertIn("The account lead is limited to production plans and tables", str(cm.exception))
        self.assertEqual(len(self._writes()), 4)                                       # none of them reached HWDB
        self.assertIsInstance(cm.exception, __import__("requests").RequestException)   # every page's handler of a refused write shows it
        self.assertIsNone(cm.exception.response)
        api.get_component(self.PID); api.get_component_type(self.T)                    # reads are never asked about

    @override_settings(PLANS_ONLY_USERS=["fnal:lead"])
    def test_an_account_not_named_is_as_before(self):
        api = self._api([24], {24: "PDS-coordinator"}, username="chaoz")        # a coordinator role alone, and not named
        writes = self._every_other_write(api)
        for write in writes:
            write()
        self.assertEqual(len(self._writes()), len(writes))

    def test_with_nobody_named_nothing_is_asked(self):
        api = self._api([24], {24: "PDS-coordinator"})
        for write in self._every_other_write(api):
            write()
        self.assertNotIn(("GET", "users/whoami"), self.calls)
        self.assertEqual([c for c in self.calls if c[0] == "GET"], [])

    def test_a_production_file_needs_a_coordinator_role(self):
        from io import BytesIO

        from hwdb.api_client import WriteRefused
        for mine in ([13], []):                                                 # a role of the type that is no coordinator's; no role
            api = self._api(mine, {13: "SiPM_test", 24: "PDS-coordinator"})
            with self.assertRaises(WriteRefused) as cm:
                api.post_component_type_image(self.T, BytesIO(b"{}"), f"Production_plan_{self.T}.json")
            self.assertIn("needs one of the type’s -coordinator roles", str(cm.exception))
            self.assertEqual(self._writes(), [])
        api = self._api([24], {13: "SiPM_test", 24: "PDS-coordinator"})
        api.post_component_type_image(self.T, BytesIO(b"{}"), f"Production_plan_{self.T}.json")
        self.assertEqual(len(self._writes()), 1)

    @override_settings(PLANS_ONLY_USERS=["lead"])
    def test_what_cannot_be_read_goes_to_hwdb(self):
        from io import BytesIO
        api = self._api(None, {24: "PDS-coordinator"})                          # whoami down: HWDB decides, as before
        api.patch_component(self.PID, {})
        api.post_component_type_image(self.T, BytesIO(b"{}"), f"Production_plan_{self.T}.json")
        self.assertEqual(len(self._writes()), 2)
        api = self._api([24], {24: "PDS-coordinator"}, username="chaoz")
        api.post_component_type_image("Z00100300001", BytesIO(b"{}"), "Production_plan_Z00100300001.json")   # a type whose record has no roles to read
        self.assertEqual(len(self._writes()), 1)

    @override_settings(PLANS_ONLY_USERS=["lead"])
    def test_the_account_is_asked_again_after_a_while(self):
        from hwdb import api_client
        api = self._api([24], {24: "PDS-coordinator"})
        with self.assertRaises(api_client.WriteRefused):
            api.patch_component(self.PID, {})
        key = api.session.headers["Authorization"]
        api_client._ME[key] = (api_client._ME[key][0] - api_client._ME_SECONDS - 1, "someone-else", set())   # stale, and wrong by now
        with self.assertRaises(api_client.WriteRefused):
            api.patch_component(self.PID, {})                                   # asked again: still the named account
        self.assertEqual(self.calls.count(("GET", "users/whoami")), 2)

    @override_settings(PLANS_ONLY_USERS=["fnal:lead"])
    def test_a_token_the_explorer_minted_needs_no_call_to_know_its_account(self):
        # Chao 2026-12-07: "can't you get it from Explorer the account?" — mint_for notes whose bearer it is
        from hwdb import api_client
        api_client.remember_owner("b", "lead")
        api_client.remember_owner("c", "chaoz")
        api = self._api([24], {24: "PDS-coordinator"}, username="not-asked")
        for write in self._every_other_write(api):
            with self.assertRaises(api_client.WriteRefused) as cm:
                write()
        self.assertIn("The account lead is limited", str(cm.exception))
        self.assertEqual(self.calls, [])                                        # nothing sent, nothing asked
        api = self._api([24], {24: "PDS-coordinator"}, username="not-asked", bearer="c")
        api.patch_component(self.PID, {})
        self.assertEqual(self.calls, [("PATCH", f"components/{self.PID}")])     # not named: the write alone
        api_client._OWNER.clear()

    def test_the_list_takes_the_name_with_or_without_the_prefix(self):
        from hwdb.api_client import plans_only
        with override_settings(PLANS_ONLY_USERS=["fnal:lead", " other "]):
            self.assertEqual([plans_only(u) for u in ("lead", "fnal:lead", "other", "fnal:other", "chaoz", "", None)],
                             [True, True, True, True, False, False, False])
        self.assertFalse(plans_only("lead"))                                    # nobody named


class PositionOrderTest(TestCase):
    """HWDB sends positions in text order; the client hands them on with
    their numbers read as numbers."""

    def _get(self, method, data):
        api = FnalDbApiClient("https://hwdb.test/api", "bearer")
        with mock.patch.object(api, "_make_request", return_value={"status": "OK", "data": data}):
            return getattr(api, method)("D00599800008")["data"]

    def test_a_types_positions(self):
        data = self._get("get_component_type", {"connectors": {"sub 1": "A", "sub 10": "B", "sub 2": "C"}})
        self.assertEqual(list(data["connectors"].items()), [("sub 1", "A"), ("sub 2", "C"), ("sub 10", "B")])
        self.assertEqual(self._get("get_component_type", {"connectors": None}), {"connectors": None})

    def test_an_items_contents(self):
        rows = [{"part_id": p, "functional_position": f} for p, f in (("a", "FEMB 1"), ("b", "FEMB 10"), ("c", "FEMB 2"))]
        self.assertEqual([r["part_id"] for r in self._get("get_subcomponents", rows)], ["a", "c", "b"])

    def test_a_cables_own_rows_stay_as_sent(self):
        rows = [{"part_id": "x.Port 10", "cable_connector": "Near:1"}, {"part_id": "y.Port 2", "cable_connector": "Far:1"}]
        self.assertEqual(self._get("get_subcomponents", rows), rows)
