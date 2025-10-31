import logging
import random
from abc import ABC, abstractmethod
from asyncio import sleep
from enum import StrEnum
from typing import Iterable
from urllib.parse import urljoin

from httpx import AsyncClient, Request, Timeout, Limits, Response, RemoteProtocolError, ConnectError, ReadTimeout
from lxml import etree
from pydantic import BaseModel, Field


class SupplierName(StrEnum):
    DELASCO = "Delasco"
    MCKESSON = "McKesson"
    HENRY_SCHEIN = "Henry Schein"


class RawCrawledProductImage(BaseModel):
    data: str
    alt: str


class RawCrawledProduct(BaseModel):
    # Basic Information
    supplier_sku: str
    manufacturer_sku: str
    name: str
    url: str

    # Product Details
    gtin: str | None = None
    unspsc: str | None = None

    # Brand
    manufacturer_name: str | None = None

    # Pricing
    current_price: int | None = None

    # Categories
    category: list[str]

    # Descriptions
    short_description: str = ""
    description: str
    meta_description: str
    purchase_requirements: str | None = None

    # Images
    images: list[RawCrawledProductImage]

    attributes: str = "{}"
    uom: list[str] = Field(default_factory=list)

    documents: list[str] = Field(default_factory=list)


logger = logging.getLogger(__name__)


_SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


_UA_POOL = [
    # Chrome (Windows / macOS / Android)
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
     "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36", 3),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
     "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36", 5),  # matches your browser
    ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
     "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36", 2),
    # Firefox (Windows / macOS)
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) Gecko/20100101 Firefox/126.0", 2),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:127.0) Gecko/20100101 Firefox/127.0", 2),
    # Safari (macOS / iOS)
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 13_6) AppleWebKit/605.1.15 "
     "(KHTML, like Gecko) Version/17.3 Safari/605.1.15", 2),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
     "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1", 2),
]

_LANG_POOL = [
    "en-US,en;q=0.9",
    "en-US,en;q=0.8,fr;q=0.6",
    "en-US,en;q=0.8,es;q=0.6",
    "en-US,en;q=0.8,de;q=0.6",
]

_ACCEPT_DOC = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/avif,image/webp,image/apng,*/*;q=0.8"
)

# Some destinations like to see these; harmless for most GET navigations.
_BASE_FETCH_HEADERS = {
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

def _weighted_choice(items: Iterable[tuple[str, int]]) -> str:
    choices, weights = zip(*items)
    return random.choices(choices, weights=weights, k=1)[0]


def _build_browser_headers() -> dict:
    """Create a fresh, browser-y header set per request."""
    ua = _weighted_choice(_UA_POOL)
    accept_language = random.choice(_LANG_POOL)

    headers = {
        "User-Agent": ua,
        "Accept": _ACCEPT_DOC,
        "Accept-Language": accept_language,
        # httpx handles decompression; br/zstd require optional deps, but advertising is fine.
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Connection": "keep-alive",
        **_BASE_FETCH_HEADERS,
    }

    # Optional: add Chrome client hints for destinations that check them.
    # Note: CH headers are typically server-negotiated; adding static hints still helps sometimes.
    if "Chrome/" in ua and "Safari/537.36" in ua:
        headers.update({
            "sec-ch-ua": '"Chromium";v="124", "Not.A/Brand";v="24", "Google Chrome";v="124"',
            "sec-ch-ua-mobile": "?0" if "Mobile" not in ua else "?1",
            "sec-ch-ua-platform": '"macOS"' if "Macintosh" in ua else '"Windows"',
        })

    return headers


async def _inject_rotating_headers(request: Request) -> None:
    # Only add if the caller didn't explicitly set a key header
    fresh = _build_browser_headers()
    for k, v in fresh.items():
        request.headers.setdefault(k, v)


class CatalogCrawler(ABC):
    SUPPLIER: SupplierName

    def __init__(self) -> None:
        self._client = AsyncClient(
            follow_redirects=True,
            timeout=Timeout(30),
            limits=Limits(max_connections=32, max_keepalive_connections=16),
            trust_env=True,  # honor HTTPS proxies, etc.
            event_hooks={"request": [_inject_rotating_headers]},
        )

    async def _fetch(
            self,
            url: str,
            *,
            method: str = "GET",
            data: dict | None = None,
            json: dict | None = None,
            headers: dict | None = None,
            retries: int = 3,
            backoff_base: float = 0.6,
            backoff_cap: float = 6.0,
            retry_on: tuple[int, ...] = (429, 500, 502, 503, 504),
    ) -> Response | None:
        """
        Perform a request with automatic header rotation (via hook), plus retries.
        You can still pass per-call headers to override anything.
        """
        attempt = 0
        while True:
            try:
                resp = await self._client.request(method, url, data=data, json=json, headers=headers)
                if resp.status_code in retry_on and attempt < retries:
                    # Respect Retry-After if present
                    ra = resp.headers.get("Retry-After")
                    if ra:
                        try:
                            delay = min(float(ra), backoff_cap)
                        except ValueError:
                            delay = min(backoff_base * (2 ** attempt) + random.random(), backoff_cap)
                    else:
                        delay = min(backoff_base * (2 ** attempt) + random.random(), backoff_cap)
                    await sleep(delay)
                    attempt += 1
                    continue
                return resp
            except (ConnectError, ReadTimeout, RemoteProtocolError) as e:
                if attempt >= retries:
                    raise
                delay = min(backoff_base * (2 ** attempt) + random.random(), backoff_cap)
                await sleep(delay)
                attempt += 1
        return None

    def _parse_root(self, xml_bytes: bytes) -> etree._Element:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, recover=True)
        return etree.fromstring(xml_bytes, parser=parser)

    async def _extract_urls_from_sitemap(self, sitemap_url: str, recurse: bool = True) -> list[str]:
        """
        Fetch a sitemap (or sitemap index) and return all <loc> URLs as list[str].
        Recurses into sitemap indexes.
        """
        response = await self._fetch(sitemap_url)
        root = self._parse_root(response.content)

        # Detect sitemap index vs urlset by tag localname
        tag = etree.QName(root.tag).localname

        if tag == "sitemapindex" and recurse:
            # Recurse into each child sitemap
            urls: list[str] = []
            for loc in root.findall(".//sm:sitemap/sm:loc", namespaces=_SITEMAP_NS):
                child_url = urljoin(sitemap_url, (loc.text or "").strip())
                if child_url:
                    urls.extend(await self._extract_urls_from_sitemap(child_url))
            return urls

        if tag == "urlset":
            # Collect page URLs
            return [
                (loc.text or "").strip()
                for loc in root.findall(".//sm:url/sm:loc", namespaces=_SITEMAP_NS)
                if (loc.text or "").strip()
            ]

        # Fallback: try all <loc> just in case of nonstandard wrappers
        return [
            (loc.text or "").strip()
            for loc in root.findall(".//sm:loc", namespaces=_SITEMAP_NS)
            if (loc.text or "").strip()
        ]

    @abstractmethod
    async def get_sitemap_urls(self) -> list[str]:
        pass

    @abstractmethod
    async def get_product_from_url(self, url: str) -> RawCrawledProduct | None:
        pass
