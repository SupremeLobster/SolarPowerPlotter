import os
import unittest
from unittest.mock import patch

from flask import Flask
import requests

import qts
import SolarPowerPlotterWeb as solar

OK = b"<QDocRoot><authPassed>1</authPassed><username>solar</username></QDocRoot>"


class QTSTests(unittest.TestCase):
    def setUp(self):
        self.client = solar.app.test_client()

    def test_signed_out(self):
        self.client.set_cookie("NAS_USER", "admin")
        self.assertEqual(self.client.get("/?sid=ignored").location, "/login")
        for path in ("/api/history", "/api/history?format=csv", "/currentPower",
                     "/maxPowerLast12h", "/plot.png", "/auth/qts/status"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json, {"authenticated": False})
                self.assertIn("no-store", response.headers["Cache-Control"])

    def test_per_request_validation(self):
        self.client.set_cookie("NAS_SID", "test-session")
        with patch("qts.validate", side_effect=[200, 200, 401, 503]) as validate:
            self.assertIn("Power generation", self.client.get("/").text)
            self.assertTrue(self.client.get("/auth/qts/status").json["authenticated"])
            self.assertEqual(self.client.get("/api/history").status_code, 401)
            self.assertEqual(self.client.get("/plot.png").status_code, 503)
            self.assertEqual(validate.call_count, 4)
            self.assertTrue(all(call.args[0] == "test-session" for call in validate.call_args_list))

    def test_configuration(self):
        for bad in ("http://example.org", "https://example.org/login", "https://user@host",
                    "https://example.org; frame-src *", "https://example.org:70000"):
            with self.assertRaises(ValueError):
                qts.origin(bad)
        self.assertEqual(qts.validate("test-session", ""), 503)

    def test_login_and_distinct_api(self):
        with patch.dict(os.environ, QNAP_URL="https://solar.example.org:9443",
                        QNAP_API_URL="https://internal.example.org"):
            app = Flask(solar.__name__)
            qts.protect(app)
            client = app.test_client()
            login = client.get("/login")
            self.assertIn("https://solar.example.org:9443/cgi-bin/login.html", login.text)
            self.assertNotIn("internal.example.org", login.text)
            client.set_cookie("NAS_SID", "test-session")
            with patch("qts.validate", return_value=200) as validate:
                self.assertEqual(client.get("/auth/qts/status").status_code, 200)
                validate.assert_called_once_with("test-session", "https://internal.example.org")

    @patch.object(requests.Session, "post")
    def test_validation(self, post):
        api = "https://qts.example.org"
        response = post.return_value.__enter__.return_value
        response.status_code = 200
        for body, expected in (
            (OK, 200),
            (OK.replace(b"<username>solar</username>", b""), 503),
            (OK.replace(b">1<", b">0<"), 401),
            (OK.replace(b"</QDocRoot>", b"<errorValue>1</errorValue></QDocRoot>"), 401),
            (b"not XML", 503),
            (b"<html>Login</html>", 503),
            (b"x" * (1024 * 1024 + 1), 503),
        ):
            response.raw.read.return_value = body
            self.assertEqual(qts.validate("test-session", api), expected)
        self.assertEqual(post.call_args.args, (api + "/cgi-bin/authLogin.cgi",))
        self.assertEqual(post.call_args.kwargs["data"], {"sid": "test-session"})
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        response.status_code = 302
        self.assertEqual(qts.validate("test-session", api), 503)
        post.side_effect = requests.Timeout()
        self.assertEqual(qts.validate("test-session", api), 503)
