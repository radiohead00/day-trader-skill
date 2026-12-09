#!/usr/bin/env python3
"""OpenDART client shared by trader-analyst (krx_facts.py) and trader-pelosi
(krx_flow.py). Standard library only, Python 3.8+.

It lives in trader-analyst/ because the repo root is fixed (tests/test_repo.py);
trader-pelosi loads it from ../trader-analyst/ (copy the trader-* folders
together, as the README says).

  key           dart_api_key(env_file=None)
                DART_API_KEY, else OPENDART_API_KEY. Each name is read from the
                .env file first (--env-file, else ./.env, else the .env at the
                root of this skill pack), then from the process environment.
                The key is never printed: every URL shown to the user or put
                in an error has crtfc_key removed.

  corp codes    load_corp_codes(data) / corp_code_for(stock_code, codes)
                OpenDART names a company by its 8-digit corp_code, not the
                6-digit KRX stock code. corpCode.xml (a ZIP holding
                CORPCODE.xml, every company DART knows, listed or not) maps
                one to the other. It is about 3 MB and changes slowly, so the
                tools cache it at trader/state/dart-corpcode.zip for 7 days.

  calls         DartClient(key, offline=DIR).json("list.json", params)
                Status "000" is data, "013" is "no data" (returned as an empty
                list, never an error), anything else raises DartError with
                OpenDART's own message. Offline mode reads recorded responses
                from DIR (the tests use it): the file name is the endpoint and
                its parameters, see offline_name().

OpenDART: https://opendart.fss.or.kr (free key; 20,000 calls a day).
"""

import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

BASE = "https://opendart.fss.or.kr/api/"
KEY_NAMES = ("DART_API_KEY", "OPENDART_API_KEY")
KEY_HELP = ("OpenDART needs an API key: put DART_API_KEY=... (or OPENDART_API_KEY=...) in the .env "
            "file (a free key from https://opendart.fss.or.kr). Never paste the key into the chat.")
CORP_CACHE = os.path.join("trader", "state", "dart-corpcode.zip")
CORP_CACHE_DAYS = 7
NO_DATA = "013"
STATUS = {
    "010": "the API key is not registered",
    "011": "the API key is not allowed to use this API",
    "012": "this IP address is not allowed",
    "013": "no data",
    "014": "no such file",
    "020": "the daily request limit was exceeded (20,000 calls)",
    "021": "too many companies in one request",
    "100": "a field is missing or wrong",
    "101": "not an allowed access",
    "800": "OpenDART is under maintenance",
    "900": "OpenDART returned an undefined error",
    "901": "the API key has expired (personal keys expire after a year without use)",
}


class DartError(Exception):
    pass


# ---------------------------------------------------------------- .env and the key

def parse_env(text):
    """KEY=VALUE lines of a .env file as a dict. Blank lines and # comments are
    skipped, "export " is allowed, matching single or double quotes are removed,
    and an unquoted value ends at " #"."""
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, 1)[0].strip()
        out[name] = value
    return out


def env_candidates(env_file=None):
    if env_file:
        return [env_file]
    here = os.path.dirname(os.path.abspath(__file__))
    return [os.path.join(os.getcwd(), ".env"), os.path.join(os.path.dirname(here), ".env")]


def read_env(env_file=None):
    """The first .env found (an explicit env_file that does not exist reads as empty)."""
    for path in env_candidates(env_file):
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return parse_env(fh.read())
    return {}


def env_value(names, env_file=None, environ=None):
    """The first non-empty value among names: each from the .env file, then the environment."""
    dotenv = read_env(env_file)
    environ = os.environ if environ is None else environ
    for name in names:
        for source in (dotenv, environ):
            value = (source.get(name) or "").strip()
            if value:
                return value
    return None


def dart_api_key(env_file=None, environ=None):
    return env_value(KEY_NAMES, env_file, environ)


def redact(url):
    """A URL with crtfc_key (and any appkey / appsecret) taken out, safe to print."""
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in ("crtfc_key", "appkey", "appsecret")]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


# ---------------------------------------------------------------- corp codes

def normalize_stock_code(code):
    """'005930', '5930', '005930.KS', 'A005930' -> '005930'. Raises ValueError otherwise."""
    s = str(code or "").strip().upper()
    s = re.sub(r"\.(KS|KQ|KN)$", "", s)
    if re.match(r"^A\d{6}$", s):
        s = s[1:]
    if re.match(r"^\d{1,6}$", s):
        return s.zfill(6)
    if re.match(r"^[0-9A-Z]{6}$", s) and re.search(r"\d", s):
        return s        # alphanumeric codes such as 0088M0
    raise ValueError("a KRX stock code is six characters, such as 005930; got %r" % (code,))


def corp_xml_bytes(data):
    """CORPCODE.xml bytes from the ZIP OpenDART sends (or the XML itself)."""
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".xml")]
            if not names:
                raise DartError("no XML inside the corpCode ZIP (files: %s)" % ", ".join(z.namelist()))
            return z.read(names[0])
    head = data[:400].lstrip()
    if head.startswith(b"{"):
        try:
            doc = json.loads(data.decode("utf-8"))
        except ValueError:
            doc = {}
        raise DartError(_status_text(doc.get("status"), doc.get("message")))
    if b"<status>" in head and b"<list>" not in data[:4000]:
        m = re.search(rb"<status>(\d+)</status>.*?<message>(.*?)</message>", data, re.S)
        if m:
            raise DartError(_status_text(m.group(1).decode(), m.group(2).decode("utf-8", "replace")))
    return data


def load_corp_codes(data):
    """{stock_code: {"corp_code", "corp_name", "corp_eng_name", "stock_code", "modify_date"}}
    for every LISTED company in corpCode.xml (an empty stock_code is unlisted).
    When a stock code appears twice, the newest modify_date wins."""
    try:
        root = ET.fromstring(corp_xml_bytes(data))
    except ET.ParseError as exc:
        raise DartError("corpCode.xml is not valid XML: %s" % exc)
    out = {}
    for node in root.iter("list"):
        row = {c.tag: (c.text or "").strip() for c in node}
        stock = row.get("stock_code", "")
        if not stock:
            continue
        rec = {"corp_code": row.get("corp_code", ""), "corp_name": row.get("corp_name", ""),
               "corp_eng_name": row.get("corp_eng_name", ""), "stock_code": stock,
               "modify_date": row.get("modify_date", "")}
        old = out.get(stock)
        if old is None or rec["modify_date"] > old["modify_date"]:
            out[stock] = rec
    return out


def corp_code_for(stock_code, codes):
    """The corp record for a 6-digit KRX code. Raises DartError when DART has no listed match."""
    code = normalize_stock_code(stock_code)
    rec = codes.get(code)
    if not rec:
        raise DartError("no listed company with stock code %s in corpCode.xml (delisted, a fund or "
                        "an ETF?)" % code)
    return rec


# ---------------------------------------------------------------- calls

def offline_name(endpoint, params):
    """The recorded-response file for a call: the endpoint stem, then every
    parameter except the key, sorted, as name-value pairs joined by '_'.
    list.json {corp_code: 00126380, pblntf_ty: A} -> list_corp_code-00126380_pblntf_ty-A.json"""
    stem, ext = os.path.splitext(endpoint)
    bits = ["%s-%s" % (k, params[k]) for k in sorted(params) if k != "crtfc_key"]
    return "_".join([stem] + bits) + ext


def _status_text(status, message):
    status = str(status or "")
    return "OpenDART status %s: %s (%s)" % (status, STATUS.get(status, "error"), message or "")


class DartClient(object):
    def __init__(self, key=None, offline=None, pause=0.12, timeout=60, opener=None):
        self.key, self.offline, self.pause, self.timeout = key, offline, pause, timeout
        self.opener = opener or urllib.request.urlopen
        self._last = 0.0
        self.calls = []        # redacted URLs, in order (for --verbose and the tests)

    def url(self, endpoint, params):
        q = dict(params)
        q["crtfc_key"] = self.key or ""
        return BASE + endpoint + "?" + urllib.parse.urlencode(sorted(q.items()))

    def raw(self, endpoint, params):
        if self.offline:
            path = os.path.join(self.offline, offline_name(endpoint, params))
            self.calls.append(redact(self.url(endpoint, params)))
            if not os.path.isfile(path):
                raise DartError("offline: no file %s" % path)
            with open(path, "rb") as fh:
                return fh.read()
        if not self.key:
            raise DartError(KEY_HELP)
        gap = time.time() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.time()
        url = self.url(endpoint, params)
        self.calls.append(redact(url))
        req = urllib.request.Request(url, headers={"User-Agent": "day-trader-skill/2.0"})
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            raise DartError("HTTP %s for %s" % (exc.code, redact(url)))
        except urllib.error.URLError as exc:
            raise DartError("could not reach %s: %s" % (redact(url), exc.reason))

    def json(self, endpoint, params):
        """The response dict. Status 013 (no data) comes back with "list": []."""
        data = self.raw(endpoint, params)
        try:
            doc = json.loads(data.decode("utf-8"))
        except ValueError:
            raise DartError("OpenDART %s did not return JSON" % endpoint)
        status = str(doc.get("status", ""))
        if status == NO_DATA:
            doc["list"] = []
            return doc
        if status != "000":
            raise DartError(_status_text(status, doc.get("message")))
        doc.setdefault("list", [])
        return doc

    def corp_codes(self, cache=CORP_CACHE, now=None):
        """corpCode.xml as {stock_code: record}, from the cache when it is under
        CORP_CACHE_DAYS old (offline: corpCode.xml or CORPCODE.xml in DIR)."""
        if self.offline:
            for name in ("corpCode.xml", "CORPCODE.xml", "corpCode.zip"):
                path = os.path.join(self.offline, name)
                if os.path.isfile(path):
                    with open(path, "rb") as fh:
                        return load_corp_codes(fh.read())
            raise DartError("offline: no corpCode.xml in %s" % self.offline)
        now = time.time() if now is None else now
        if cache and os.path.isfile(cache) and now - os.path.getmtime(cache) < CORP_CACHE_DAYS * 86400:
            with open(cache, "rb") as fh:
                return load_corp_codes(fh.read())
        data = self.raw("corpCode.xml", {})
        codes = load_corp_codes(data)        # raises before a bad answer is cached
        if cache:
            folder = os.path.dirname(cache)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(cache, "wb") as fh:
                fh.write(data)
        return codes


def to_int(text):
    """An OpenDART amount ('1,234', '-5678', '(1,234)', '' or '-') as an int, or None."""
    s = str(text if text is not None else "").strip().replace(",", "")
    if s in ("", "-", "N/A"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if not re.match(r"^-?\d+(\.0+)?$", s):
        return None
    v = int(s.split(".")[0])
    return -v if neg else v


def ymd(text):
    """'20261209' or '2026-12-09' or '2026.12.09' -> '2026-12-09' (None if not a date)."""
    s = re.sub(r"[^0-9]", "", str(text or ""))
    if len(s) != 8:
        return None
    return "%s-%s-%s" % (s[:4], s[4:6], s[6:])


def viewer_url(rcept_no):
    return "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=%s" % rcept_no
