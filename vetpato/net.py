"""Nazik ve dayanıklı HTTP istemcisi (yeniden deneme, zaman aşımı, boyut sınırı)."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urlparse

import ssl

import requests
from requests.adapters import HTTPAdapter

log = logging.getLogger(__name__)


class _LegacyTLS(HTTPAdapter):
    """Eski TLS ayarlı üniversite sunucuları için (yalnızca herkese açık duyuru okumada, son çare)."""

    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("DEFAULT@SECLEVEL=0")
            ctx.minimum_version = ssl.TLSVersion.TLSv1
        except (ssl.SSLError, ValueError):
            pass
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0 Safari/537.36 VetPatolojiIlanTakip/1.0"
)


class FetchError(Exception):
    """Ağ hatası, HTTP 4xx/5xx vb."""


@dataclass
class Fetched:
    url: str
    status: int
    data: bytes
    content_type: str


class Http:
    def __init__(self, delay: float = 0.6, timeout: float = 40.0, retries: int = 3, max_bytes: int = 60_000_000):
        self.delay = delay
        self.timeout = timeout
        self.retries = retries
        self.max_bytes = max_bytes
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
                "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.5",
            }
        )
        self._last: dict[str, float] = {}
        self._host_fail: dict[str, int] = {}
        self.breaker_threshold = 4  # bir site bu çalıştırmada art arda bu kadar yanıt vermezse atlanır
        self.requests_made = 0
        self._cache: dict[str, Fetched] = {}
        self._tl = threading.local()

    def _wait(self, host: str) -> None:
        last = self._last.get(host, 0.0)
        gap = time.monotonic() - last
        if gap < self.delay:
            time.sleep(self.delay - gap)
        self._last[host] = time.monotonic()

    def _legacy_session(self) -> requests.Session:
        s = getattr(self, "_legacy", None)
        if s is None:
            s = requests.Session()
            s.headers.update(self.session.headers)
            s.mount("https://", _LegacyTLS())
            self._legacy = s
        return s

    def prefetch(self, urls: list[str], workers: int = 3) -> None:
        """Belgeleri paralel indirip önbelleğe alır (yalnızca indirme; ayrıştırma sırayla yapılır)."""
        todo = [u for u in dict.fromkeys(urls) if u not in self._cache]
        if not todo:
            return

        def one(u: str) -> None:
            h = getattr(self._tl, "http", None)
            if h is None:
                h = Http(delay=0, timeout=self.timeout, retries=self.retries, max_bytes=self.max_bytes)
                self._tl.http = h
            try:
                f = h.get(u)
            except Exception:  # noqa: BLE001  (hata, asıl get() çağrısında yeniden denenip raporlanır)
                return
            if f is not None:
                self._cache[u] = f

        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(one, todo))

    def get(self, url: str, *, allow_404: bool = False, allow_redirects: bool = True,
            insecure_fallback: bool = False, retries: int | None = None, timeout: float | None = None) -> Fetched | None:
        """URL'yi indirir. 404 (allow_404=True ise) None döner; diğer hatalarda FetchError."""
        cached = self._cache.pop(url, None)
        if cached is not None:
            return cached
        host = urlparse(url).netloc
        if self._host_fail.get(host, 0) >= self.breaker_threshold:
            raise FetchError(f"{host} bu çalıştırmada art arda yanıt vermedi, atlandı — {url}")
        tries = self.retries if retries is None else retries
        verify = True
        legacy = False
        err: Exception | None = None
        for attempt in range(tries):
            self._wait(host)
            try:
                sess = self._legacy_session() if legacy else self.session
                resp = sess.get(url, timeout=timeout or self.timeout, allow_redirects=allow_redirects,
                                stream=True, verify=verify)
                self.requests_made += 1
                status = resp.status_code
                self._host_fail[host] = 0
                if status == 404 and allow_404:
                    resp.close()
                    return None
                if allow_redirects is False and 300 <= status < 400:
                    resp.close()
                    return Fetched(url, status, b"", resp.headers.get("Content-Type", ""))
                if status == 429 or status >= 500:
                    resp.close()
                    raise FetchError(f"HTTP {status}")
                if status >= 400:
                    resp.close()
                    raise _Permanent(f"HTTP {status}")
                chunks = []
                size = 0
                for chunk in resp.iter_content(65536):
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > self.max_bytes:
                        resp.close()
                        raise _Permanent(f"dosya çok büyük (> {self.max_bytes // 1_000_000} MB)")
                return Fetched(resp.url, status, b"".join(chunks), resp.headers.get("Content-Type", ""))
            except _Permanent as e:
                raise FetchError(f"{e} — {url}") from None
            except requests.exceptions.SSLError as e:
                err = e
                if insecure_fallback and verify:
                    # Bazı üniversite sitelerinin sertifika zinciri eksik; yalnızca herkese açık
                    # duyuru sayfalarını okumak için doğrulamasız tekrar denenir.
                    log.warning("SSL sertifikası doğrulanamadı, doğrulamasız deneniyor: %s", url)
                    verify = False
                    import urllib3

                    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
                    continue
                if insecure_fallback and not legacy:
                    legacy = True  # eski TLS sürümü/şifre takımı kullanan sunucular
                    continue
                raise FetchError(f"SSL/TLS bağlantı hatası — {url}") from None
            except (requests.exceptions.RequestException, FetchError) as e:
                err = e
            if attempt < tries - 1:
                pause = min(30.0, 2.0 * (3**attempt))
                log.info("İstek başarısız (%s), %.0f sn sonra yeniden: %s", err, pause, url)
                time.sleep(pause)
        self._host_fail[host] = self._host_fail.get(host, 0) + 1
        raise FetchError(f"{_short(err)} — {url}")


class _Permanent(Exception):
    pass


def _short(e: Exception | None) -> str:
    s = str(e) if e else "bilinmeyen hata"
    if "Max retries exceeded" in s or "NameResolutionError" in s or "ConnectTimeout" in s:
        if "timed out" in s or "Timeout" in s:
            return "zaman aşımı"
        if "NameResolution" in s or "getaddrinfo" in s:
            return "alan adı çözülemedi"
        return "bağlantı kurulamadı"
    return s[:200]
