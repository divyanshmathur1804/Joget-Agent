"""Sending the CSRF token when Joget asks for it. No Joget needed."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server

PAGE = 'ConnectionManager.tokenName = "OWASP-CSRFTOKEN";\nConnectionManager.tokenValue = "AB12-CD34";'


def client(*statuses, page=PAGE):
    fake = mock.Mock()
    fake.post.side_effect = [mock.Mock(status_code=s) for s in statuses]
    fake.get.return_value = mock.Mock(text=page)
    return fake


class Csrf(unittest.TestCase):
    def send(self, fake):
        return server._send(fake, "u", "p", {"Referer": "p"}, {"a": "1"}, files={"f": 1})

    def test_accepted_requests_are_sent_once(self):
        fake = client(200)
        self.assertEqual(self.send(fake).status_code, 200)
        self.assertEqual((fake.post.call_count, fake.get.call_count), (1, 0))

    def test_refused_request_is_sent_again_with_the_token(self):
        fake = client(403, 200)
        self.assertEqual(self.send(fake).status_code, 200)
        again = fake.post.call_args.kwargs
        self.assertEqual(again["params"], {"a": "1", "OWASP-CSRFTOKEN": "AB12-CD34"})
        self.assertEqual(again["headers"]["OWASP-CSRFTOKEN"], "AB12-CD34")
        self.assertEqual(again["files"], {"f": 1})

    def test_no_second_try_without_a_token(self):
        fake = client(403, page="<html>sign in</html>")
        self.assertEqual(self.send(fake).status_code, 403)
        self.assertEqual(fake.post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
