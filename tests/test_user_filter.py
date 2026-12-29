"""Tests for the --user filter of the query export.

Purpose
    Check user matching, the refusal when a source reports no users, that no
    text is fetched for other users, and that the share bundle has no user names.
Inputs
    In-memory records and temporary folders. No AtScale instance.
Run
    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "lib"))
sys.path.insert(0, str(REPO / "scripts"))

import loadtest  # noqa: E402
import lt_api  # noqa: E402
import lt_share  # noqa: E402

export = lt_api.export_module()
RECS = [
    {"queryId": "q1", "user": "Anna", "userId": "id-1", "modelName": "m"},
    {"queryId": "q2", "user": "ben", "userId": "id-2", "modelName": "m"},
    {"queryId": "q3", "user": None, "modelName": "m"},
]


def args(*users: str) -> argparse.Namespace:
    return argparse.Namespace(users=users, start="s", end="e", page_size=10, max_pages=2, max_inbound=10, timeout=1,
                              workers=1, catalog_id=None, model_id=None, model_label=None, targets=[])


def kept(*users: str) -> tuple[list[str], str]:
    with contextlib.redirect_stderr(io.StringIO()) as err:
        ids = [r["queryId"] for r in export.filter_users(RECS, args(*users))]
    return ids, err.getvalue()


class UserFilter(unittest.TestCase):
    def test_matches_name_or_id_ignoring_case(self):
        self.assertEqual(kept()[0], ["q1", "q2", "q3"])
        self.assertEqual(kept("anna")[0], ["q1"])
        self.assertEqual(kept("ID-2")[0], ["q2"])
        self.assertEqual(kept("anna", "ben")[0], ["q1", "q2"])
        self.assertEqual(kept("ann")[0], [])  # whole names only

    def test_warns_about_user_without_queries(self):
        ids, err = kept("anna", "carl")
        self.assertEqual(ids, ["q1"])
        self.assertIn("--user carl.", err)

    def test_source_without_users_is_refused(self):
        payload = {"results": [{"queryId": "q1", "queryText": "SELECT 1 FROM t"}]}
        with mock.patch.object(export, "get_json", return_value=payload):
            with self.assertRaises(export.ApiError):
                export.fetch_v1_monitoring("api", {}, None, args("anna"))
            self.assertEqual(len(export.fetch_v1_monitoring("api", {}, None, args())), 1)

    def test_text_is_fetched_for_wanted_users_only(self):
        with mock.patch.object(export, "get_json", return_value={"results": [dict(r) for r in RECS]}), \
                mock.patch.object(export, "exchange_token", return_value="jwt"), \
                mock.patch.object(export, "fetch_text", return_value="SELECT 1 FROM t") as text, \
                contextlib.redirect_stderr(io.StringIO()):
            recs = export.fetch_internal_text("api", {}, None, args("ben"))
        self.assertEqual([r["queryId"] for r in recs], ["q2"])
        self.assertEqual(text.call_count, 1)

    def test_parse(self):
        self.assertEqual(export._parse_users("anna, ben,anna"), ("anna", "ben"))
        with self.assertRaises(argparse.ArgumentTypeError):
            export._parse_users(" , ")

    def test_loadtest_export_passes_user(self):
        parsed = loadtest.build_parser().parse_args(["export", "--user", "anna,ben"])
        with mock.patch.object(loadtest.lt_sets, "export") as run:
            loadtest.cmd_export(parsed)
        self.assertEqual(run.call_args.args[2], ["--user", "anna,ben"])

    def test_share_hides_user_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "set.json"
            path.write_text(json.dumps({"set": "s", "users": ["anna", "ben"]}), encoding="utf-8")
            self.assertEqual(json.loads(lt_share._set_info(path)), {"set": "s", "user_filter_count": 2})


if __name__ == "__main__":
    unittest.main()
