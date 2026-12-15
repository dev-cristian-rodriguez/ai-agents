"""Fetch a web page and turn it into plain text, carefully: the agent runs on your server, so it only fetches public
http(s) addresses (never localhost, the LAN or cloud metadata), reads at most MAX_BYTES and gives up after TIMEOUT_S.
Every redirect is checked again.
"""
import html
import ipaddress
import re
import socket
import urllib.parse
import urllib.request

MAX_BYTES = 3_000_000
TIMEOUT_S = 20
UA = "Mozilla/5.0 (compatible; personal-read-later/1.0)"


class FetchError(Exception):
    pass


def public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            return False
    return bool(infos)


def check_url(url: str) -> str:
    u = urllib.parse.urlsplit(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise FetchError("only http(s) links")
    if not public_host(u.hostname):
        raise FetchError("not a public address")
    return url.strip()


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str) -> tuple[str, str, str]:
    """(final url, title, text). Raises FetchError."""
    url = check_url(url)
    opener = urllib.request.build_opener(_Redirects)
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=TIMEOUT_S) as r:
            ctype = r.headers.get("Content-Type", "")
            if "html" not in ctype and "text" not in ctype:
                raise FetchError(f"not a web page ({ctype.split(';')[0] or 'unknown'})")
            raw = r.read(MAX_BYTES)
            charset = r.headers.get_content_charset() or "utf-8"
            final = r.geturl()
    except FetchError:
        raise
    except Exception as e:  # noqa: BLE001 - network, TLS, HTTP errors: all mean "couldn't read it"
        raise FetchError(f"{type(e).__name__}: {str(e)[:120]}") from e
    title, text = html_to_text(raw.decode(charset, "replace"))
    return final, title, text


def html_to_text(page: str) -> tuple[str, str]:
    m = (re.search(r'(?is)<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', page)
         or re.search(r"(?is)<title[^>]*>(.*?)</title>", page))
    title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
    body = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|aside|form)\b.*?</\1>", " ", page)
    body = re.sub(r"(?i)<(br|/p|/div|/li|/h[1-6])\s*/?>", "\n", body)
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    body = re.sub(r"[ \t\r\f\v]+", " ", body)
    body = re.sub(r"\n\s*\n+", "\n\n", body).strip()
    return title, body


def minutes_to_read(text: str) -> int:
    return max(1, round(len(text.split()) / 230))
