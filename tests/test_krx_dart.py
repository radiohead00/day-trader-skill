"""The shared OpenDART client (trader-analyst/dart.py): the key from .env
(DART_API_KEY, else OPENDART_API_KEY), corpCode.xml (6-digit KRX code ->
8-digit corp_code), status codes, and that the key never leaks. Offline."""

import io
import json
import os
import shutil
import tempfile
import time
import unittest
import urllib.error
import zipfile
from unittest import mock

from _load import load
import dart_fixtures as df

dart = load("trader-analyst", "dart")


def corp_bytes():
    with open(df.CORPCODE, "rb") as fh:
        return fh.read()


def zipped(xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("CORPCODE.xml", xml)
    return buf.getvalue()


class FakeResponse(object):
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener(object):
    """Answers each call with the next body (bytes, or an exception to raise)."""
    def __init__(self, *bodies):
        self.bodies, self.urls = list(bodies), []

    def __call__(self, req, timeout=None):
        self.urls.append(req.full_url)
        body = self.bodies.pop(0)
        if isinstance(body, Exception):
            raise body
        return FakeResponse(body)


class Env(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def env(self, text):
        path = os.path.join(self.d, ".env")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_parse_env(self):
        got = dart.parse_env("# comment\n\nexport A=1\nB = 'two words'\nC=\"x#y\"\nD=plain # note\n"
                             "bad line\n1X=no\nE=\n")
        self.assertEqual(got, {"A": "1", "B": "two words", "C": "x#y", "D": "plain", "E": ""})

    def test_dart_api_key_first(self):
        path = self.env("OPENDART_API_KEY=old\nDART_API_KEY=new\n")
        self.assertEqual(dart.dart_api_key(path, environ={}), "new")

    def test_falls_back_to_opendart_api_key(self):
        path = self.env("KIS_APP_KEY=k\nOPENDART_API_KEY=fallback\nDART_API_KEY=\n")
        self.assertEqual(dart.dart_api_key(path, environ={}), "fallback")

    def test_dotenv_before_the_environment(self):
        path = self.env("OPENDART_API_KEY=from-file\n")
        self.assertEqual(dart.dart_api_key(path, environ={"OPENDART_API_KEY": "from-env"}), "from-file")
        # DART_API_KEY is the first name, so it wins from either source
        self.assertEqual(dart.dart_api_key(path, environ={"DART_API_KEY": "env-dart"}), "env-dart")

    def test_no_key(self):
        missing = os.path.join(self.d, "nope.env")
        self.assertIsNone(dart.dart_api_key(missing, environ={}))
        self.assertEqual(dart.read_env(missing), {})
        self.assertIn("DART_API_KEY", dart.KEY_HELP)
        self.assertIn("OPENDART_API_KEY", dart.KEY_HELP)


class CorpCodes(unittest.TestCase):
    def test_xml_and_zip_give_the_same_map(self):
        xml = corp_bytes()
        a, b = dart.load_corp_codes(xml), dart.load_corp_codes(zipped(xml))
        self.assertEqual(a, b)
        self.assertEqual(sorted(a), ["000660", "005930", "999990"])     # the unlisted company is left out

    def test_six_digits_to_eight(self):
        codes = dart.load_corp_codes(corp_bytes())
        for code in ("005930", "5930", "005930.KS", "A005930", " 005930 "):
            self.assertEqual(dart.corp_code_for(code, codes)["corp_code"], "00126380", code)
        self.assertEqual(dart.corp_code_for("000660.KQ", codes)["corp_name"], "SK하이닉스")

    def test_newest_record_wins_for_a_reused_code(self):
        codes = dart.load_corp_codes(corp_bytes())
        self.assertEqual(codes["999990"]["corp_code"], "99999001")

    def test_unknown_and_bad_codes(self):
        codes = dart.load_corp_codes(corp_bytes())
        with self.assertRaises(dart.DartError) as cm:
            dart.corp_code_for("123456", codes)
        self.assertIn("no listed company with stock code 123456", str(cm.exception))
        for bad in ("", "ABCDEF", "1234567", None):
            with self.assertRaises(ValueError):
                dart.normalize_stock_code(bad)
        self.assertEqual(dart.normalize_stock_code("0088m0"), "0088M0")

    def test_error_payload_instead_of_a_zip(self):
        with self.assertRaises(dart.DartError) as cm:
            dart.load_corp_codes(json.dumps({"status": "010", "message": "등록되지 않은 키입니다."}).encode())
        self.assertIn("status 010: the API key is not registered", str(cm.exception))
        xml = b"<?xml version='1.0'?><result><status>020</status><message>limit</message></result>"
        with self.assertRaises(dart.DartError) as cm:
            dart.load_corp_codes(xml)
        self.assertIn("020", str(cm.exception))

    def test_cache_for_seven_days(self):
        d = tempfile.mkdtemp()
        try:
            cache = os.path.join(d, "state", "dart-corpcode.zip")
            opener = FakeOpener(zipped(corp_bytes()), zipped(corp_bytes()))
            c = dart.DartClient("SECRET", opener=opener, pause=0)
            self.assertIn("005930", c.corp_codes(cache=cache))
            self.assertIn("005930", c.corp_codes(cache=cache))
            self.assertEqual(len(opener.urls), 1)                       # the second read is the cache
            c.corp_codes(cache=cache, now=time.time() + 8 * 86400)      # a week later: fetched again
            self.assertEqual(len(opener.urls), 2)
        finally:
            shutil.rmtree(d)

    def test_a_bad_answer_is_not_cached(self):
        d = tempfile.mkdtemp()
        try:
            cache = os.path.join(d, "corp.zip")
            c = dart.DartClient("SECRET", opener=FakeOpener(b'{"status":"020","message":"x"}'), pause=0)
            with self.assertRaises(dart.DartError):
                c.corp_codes(cache=cache)
            self.assertFalse(os.path.exists(cache))
        finally:
            shutil.rmtree(d)


class Calls(unittest.TestCase):
    def test_offline_names(self):
        self.assertEqual(dart.offline_name("list.json", {"pblntf_ty": "A", "corp_code": "00126380",
                                                         "crtfc_key": "SECRET"}),
                         "list_corp_code-00126380_pblntf_ty-A.json")

    def test_key_is_sent_but_never_shown(self):
        opener = FakeOpener(b'{"status":"000","message":"ok","list":[{"a":1}]}',
                            urllib.error.HTTPError("u", 500, "x", {}, None),
                            urllib.error.URLError("down"))
        c = dart.DartClient("SECRETKEY123", opener=opener, pause=0)
        doc = c.json("elestock.json", {"corp_code": "00126380"})
        self.assertEqual(doc["list"], [{"a": 1}])
        self.assertIn("crtfc_key=SECRETKEY123", opener.urls[0])
        self.assertNotIn("SECRETKEY123", " ".join(c.calls))
        self.assertIn("corp_code=00126380", c.calls[0])
        for _ in range(2):
            with self.assertRaises(dart.DartError) as cm:
                c.json("elestock.json", {"corp_code": "00126380"})
            self.assertNotIn("SECRETKEY123", str(cm.exception))
        self.assertEqual(dart.redact("https://x/api?crtfc_key=abc&corp_code=1&appkey=k"),
                         "https://x/api?corp_code=1")

    def test_status_codes(self):
        c = dart.DartClient("K", opener=FakeOpener(b'{"status":"013","message":"no data"}',
                                                   b'{"status":"020","message":"limit"}', b"<html>"), pause=0)
        self.assertEqual(c.json("list.json", {})["list"], [])          # 013 is an empty answer
        with self.assertRaises(dart.DartError) as cm:
            c.json("list.json", {})
        self.assertIn("daily request limit", str(cm.exception))
        with self.assertRaises(dart.DartError) as cm:
            c.json("list.json", {})
        self.assertIn("did not return JSON", str(cm.exception))

    def test_refuses_without_a_key(self):
        with self.assertRaises(dart.DartError) as cm:
            dart.DartClient(None, opener=FakeOpener()).json("list.json", {})
        self.assertIn("DART_API_KEY", str(cm.exception))

    def test_amounts_and_dates(self):
        for text, want in (("1,234", 1234), ("-5678", -5678), ("(1,234)", -1234), ("", None), ("-", None),
                           (" 79140541000000 ", 79140541000000), ("12.00", 12), ("abc", None), (None, None)):
            self.assertEqual(dart.to_int(text), want, text)
        self.assertEqual(dart.ymd("20261209"), "2026-12-09")
        self.assertEqual(dart.ymd("2026.12.09"), "2026-12-09")
        self.assertIsNone(dart.ymd("2026"))


class NoRealEnvInTests(unittest.TestCase):
    def test_env_candidates(self):
        self.assertEqual(dart.env_candidates("/x/.env"), ["/x/.env"])
        with mock.patch("os.getcwd", return_value="/work"):
            self.assertEqual(dart.env_candidates()[0], os.path.join("/work", ".env"))


if __name__ == "__main__":
    unittest.main()
