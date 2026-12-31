"""Search by name across paged lists. No Joget needed."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server

FORMS = [{"id": f"form{i}", "name": f"Form {i}", "tableName": "t"} for i in range(1200)]
FORMS.append({"id": "USLogin", "name": "Unsecured Application Login", "tableName": "lc_app"})


def joget(data_for):
    calls = []

    def request(path, query):
        calls.append(query["start"])
        return mock.Mock(json=lambda: {"data": data_for(query["start"])})

    return request, calls


class Search(unittest.TestCase):
    def find(self, data_for, query):
        request, calls = joget(data_for)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "BACKUP_DIR", Path(tmp)), \
                mock.patch.object(server, "_request", request):
            return json.loads(server.find_forms("app", "1", query)), calls

    def test_reads_every_page(self):
        result, calls = self.find(lambda start: FORMS[start:start + 500], "unsecured LOGIN")
        self.assertEqual((result["searched"], result["matched"]), (1201, 1))
        self.assertEqual(result["matches"][0]["id"], "USLogin")
        self.assertEqual(calls, [0, 500, 1000, 1201])

    def test_stops_if_joget_ignores_paging(self):
        result, calls = self.find(lambda start: FORMS[:500], "form")
        self.assertEqual((result["searched"], len(calls)), (500, 2))
        self.assertEqual((result["matched"], len(result["matches"])), (500, server.MAX_MATCHES))

    def test_single_item_without_array(self):
        result, _ = self.find(lambda start: FORMS[-1], "lc_app")
        self.assertEqual((result["searched"], result["matched"]), (1, 1))

    def test_empty_query_is_refused(self):
        with self.assertRaises(RuntimeError):
            self.find(lambda start: [], "  ")


if __name__ == "__main__":
    unittest.main()
