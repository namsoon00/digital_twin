import html
import json
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import digital_twin.modules.news_intelligence.domain.news_analysis as news_domain
from digital_twin.modules.news_intelligence.domain.article_quality import PUBLISHER_FOOTER_RE
from digital_twin.modules.news_intelligence.domain.investment_evidence_governance import canonical_evidence_url
from digital_twin.modules.news_intelligence.domain.investment_research import NewsCollectionTarget, ResearchEvidence, classify_news_relevance, compact_text, keyword_polarity, stable_evidence_token
from digital_twin.modules.market_data.domain.market_data import number
from digital_twin.modules.portfolio.domain.portfolio import utc_now_iso
from .external_signal_utils import (
    ExternalCallDeferred,
    ExternalCircuitOpen,
    ExternalRateLimited,
    external_call_target,
    guarded_external_call,
)


JsonFetcher = Callable[[str, Dict[str, str]], object]
TextFetcher = Callable[[str, Dict[str, str]], str]
PostTextFetcher = Callable[[str, bytes, Dict[str, str]], str]
TAG_RE = re.compile(r"<[^<>]+>")
JSON_LD_SCRIPT_RE = re.compile(
    r"<script\b[^>]*\btype\s*=\s*(['\"])application/ld\+json(?:;[^'\"]*)?\1[^>]*>(.*?)</script\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)
DISABLED_VALUES = {"0", "false", "no", "off", "disabled"}
ARTICLE_TEXT_LIMIT = 5000
NEWS_RESPONSE_LIMIT_BYTES = 4 * 1024 * 1024
ARTICLE_PARSE_TIMEOUT_SECONDS = 2.0
NEWS_PAGE_PARSE_WINDOW_SECONDS = 60.0
NEWS_PAGE_PARSE_BUDGET_SECONDS = 8.0
DEFAULT_NEWS_COLLECTION_PROVIDERS = ["google_rss_us", "yahoo_search", "yahoo_finance"]
DEFAULT_KOREAN_NEWS_COLLECTION_PROVIDERS = ["google_rss_kr", "yahoo_search", "yahoo_finance"]
KOREAN_ONLY_NEWS_PROVIDER_NAMES = {"google_rss_kr", "google_news_kr", "rss_kr", "kr"}
NEWS_API_GUARD_STATE: Dict[str, object] = {}
RSS_PROVIDER_NAMES = {
    "google_rss_kr",
    "google_rss_us",
    "google_news_kr",
    "google_news_us",
    "rss_kr",
    "rss_us",
    "kr",
    "us",
    "yahoo_finance",
    "yahoo_finance_rss",
    "yahoo_rss",
}
DIRECT_BODY_REQUIRED_PROVIDER_NAMES = {"yahoo_search", "yahoo_finance_search"}
GOOGLE_NEWS_BODY_NOISE = [
    "comprehensive up-to-date news coverage",
    "aggregated from sources all over the world by google news",
]


class NewsProviderTimeout(ExternalCallDeferred):
    pass


class NewsResponseTooLarge(ValueError):
    pass


class NewsPageParseDeferred(RuntimeError):
    pass


def provider_empty_status(diagnostics: Dict[str, int]) -> str:
    if max(
        int(diagnostics.get("candidateCount") or 0),
        int(diagnostics.get("feedCandidateCount") or 0),
    ) <= 0:
        return "no-candidates"
    if int(diagnostics.get("googleOriginalUrlResolveFailedCount") or 0) > 0:
        return "article-original-url-unavailable"
    if int(diagnostics.get("pageParseTimeoutCount") or 0) > 0:
        return "article-body-parse-timeout"
    if int(diagnostics.get("pageParseErrorCount") or 0) > 0:
        return "article-body-parse-error"
    if int(diagnostics.get("pageResponseTooLargeCount") or 0) > 0:
        return "article-body-response-too-large"
    if int(diagnostics.get("pageParseDeferredCount") or 0) > 0:
        return "article-body-parse-deferred"
    if int(diagnostics.get("bodyMissingCount") or 0) > 0:
        return "article-body-unavailable"
    if int(diagnostics.get("googleOriginalUrlBudgetRejectedCount") or 0) > 0:
        return "article-original-url-budget-exhausted"
    if int(diagnostics.get("bodyBudgetRejectedCount") or 0) > 0:
        return "article-body-budget-exhausted"
    if (
        int(diagnostics.get("preliminaryRejectedCount") or 0) > 0
        or int(diagnostics.get("finalRelevanceRejectedCount") or 0) > 0
        or int(diagnostics.get("feedOnlyQualityRejectedCount") or 0) > 0
    ):
        return "relevance-filtered"
    return "empty"


def curl_fetch_bytes(url: str, headers: Dict[str, str] = None, timeout: float = 8.0, data: Optional[bytes] = None):
    curl_path = shutil.which("curl")
    if not curl_path:
        return None
    request_timeout = max(0.05, float(timeout or 8.0))
    command = [
        curl_path,
        "-fsSL",
        "--connect-timeout",
        str(min(3.0, request_timeout)),
        "--max-time",
        str(request_timeout),
        "--max-filesize",
        str(NEWS_RESPONSE_LIMIT_BYTES),
    ]
    for key, value in (headers or {}).items():
        if key and value:
            command.extend(["-H", str(key) + ": " + str(value)])
    if data is not None:
        command.extend(["--data-binary", "@-"])
    command.append(str(url or ""))
    completed = subprocess.run(
        command,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=request_timeout + 0.2,
    )
    if completed.returncode == 63 or len(completed.stdout) > NEWS_RESPONSE_LIMIT_BYTES:
        raise NewsResponseTooLarge("News source exceeded its response size limit")
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip() or "curl request failed"
        raise urllib.error.URLError(message[:180])
    return completed.stdout


def read_news_response(response) -> bytes:
    raw_bytes = response.read(NEWS_RESPONSE_LIMIT_BYTES + 1)
    if len(raw_bytes) > NEWS_RESPONSE_LIMIT_BYTES:
        raise NewsResponseTooLarge("News source exceeded its response size limit")
    return raw_bytes


def remaining_request_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining < 0.05:
        raise NewsProviderTimeout("News request time budget exhausted before fallback")
    return remaining


def default_json_fetcher(url: str, headers: Dict[str, str] = None, timeout: float = 8.0) -> object:
    request = urllib.request.Request(url, headers=headers or {})
    request_timeout = max(0.05, float(timeout or 8.0))
    deadline = time.monotonic() + request_timeout
    try:
        raw_bytes = curl_fetch_bytes(url, headers, request_timeout)
    except urllib.error.URLError:
        raw_bytes = None
    if raw_bytes is not None:
        raw = raw_bytes.decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {}
    with urllib.request.urlopen(request, timeout=remaining_request_timeout(deadline)) as response:
        raw = read_news_response(response).decode("utf-8")
    return json.loads(raw) if raw else {}


def default_text_fetcher(url: str, headers: Dict[str, str] = None, timeout: float = 8.0) -> str:
    request = urllib.request.Request(url, headers=headers or {})
    request_timeout = max(0.05, float(timeout or 8.0))
    deadline = time.monotonic() + request_timeout
    try:
        raw_bytes = curl_fetch_bytes(url, headers, request_timeout)
    except urllib.error.URLError:
        raw_bytes = None
    if raw_bytes is not None:
        return raw_bytes.decode("utf-8", errors="replace")
    with urllib.request.urlopen(request, timeout=remaining_request_timeout(deadline)) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return read_news_response(response).decode(charset, errors="replace")


def default_post_text_fetcher(url: str, data: bytes, headers: Dict[str, str] = None, timeout: float = 8.0) -> str:
    """POST a small protocol payload when a news source exposes no direct article URL."""
    request_timeout = max(0.05, float(timeout or 8.0))
    deadline = time.monotonic() + request_timeout
    raw_bytes = curl_fetch_bytes(url, headers, request_timeout, data=data)
    if raw_bytes is not None:
        return raw_bytes.decode("utf-8", errors="replace")
    request = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(request, timeout=remaining_request_timeout(deadline)) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return read_news_response(response).decode(charset, errors="replace")


def news_source_for_url(url: str) -> str:
    host = urllib.parse.urlparse(str(url or "")).netloc.lower()
    if "gdeltproject.org" in host:
        return "GDELT News"
    if "finance.yahoo.com" in host:
        return "Yahoo Finance RSS"
    if "news.google.com" in host:
        return "Google News"
    return "News Article"


def split_csv(raw: object, fallback: Iterable[str]) -> List[str]:
    values = [item.strip() for item in str(raw or "").split(",") if item.strip()]
    return values or list(fallback)


def int_setting(settings: Dict[str, str], key: str, fallback: int, lower: int = 0, upper: int = 100000) -> int:
    try:
        parsed = int(float(str(settings.get(key) or "").strip()))
    except ValueError:
        parsed = fallback
    return max(lower, min(upper, parsed))


def float_setting(settings: Dict[str, str], key: str, fallback: float, lower: float = 0.0, upper: float = 100000.0) -> float:
    try:
        parsed = float(str(settings.get(key) or "").strip())
    except ValueError:
        parsed = fallback
    return max(lower, min(upper, parsed))


def truthy(value: object, default: bool = True) -> bool:
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return default
    return text not in DISABLED_VALUES


def strip_html(value: object) -> str:
    return compact_text(html.unescape(TAG_RE.sub(" ", str(value or ""))), 240)


def article_block_is_useful(text: object) -> bool:
    value = clean_article_block(text)
    # Keep the boundary until representation assembly, so later headline
    # blocks cannot replace the footer and appear to be article paragraphs.
    if PUBLISHER_FOOTER_RE.search(value):
        return True
    if len(value) < 28:
        return False
    lowered = value.lower()
    if any(term in lowered for term in [
        "cookie settings",
        "cookie policy",
        "sign up",
        "all rights reserved",
        *GOOGLE_NEWS_BODY_NOISE,
        "개인정보처리방침",
        "개인정보 처리방침",
        "구독 신청",
        "구독신청",
        "무단전재",
        "재판매 및 DB 금지",
        "구글 검색에서 연합뉴스 기사를 우선적으로",
    ]):
        return False
    return True


def clean_article_block(text: object, limit: int = 500) -> str:
    limit = max(80, min(ARTICLE_TEXT_LIMIT, int(limit or 500)))
    value = compact_text(text, limit)
    if not value:
        return ""
    for marker in ["Sign in to access your portfolio", "Are you ahead, or behind on retirement?"]:
        index = value.find(marker)
        if index == 0:
            return ""
        if index > 0:
            value = value[:index]
    widget_match = re.search(
        r"\b[A-Z]{1,6}(?:-[A-Z]{2,4})?\s+[A-Z][A-Za-z0-9&.,' -]{2,48}(?:Inc\.|Corporation|Corp\.|Ltd\.|PLC|USD)\s+[+-]?\d",
        value,
    )
    if widget_match and widget_match.start() > 28:
        value = value[: widget_match.start()]
    price_change_count = len(re.findall(r"[+-]?\d[\d,]*(?:\.\d+)?\s+[+-]\d[\d,]*(?:\.\d+)?\s+\([+-]?\d", value))
    ticker_count = len(re.findall(r"\b[A-Z]{1,6}(?:-[A-Z]{2,4})?\b", value))
    numeric_count = len(re.findall(r"[+-]?\d[\d,]*(?:\.\d+)?%?", value))
    if price_change_count >= 2 or (ticker_count >= 4 and numeric_count >= 6):
        return ""
    return compact_text(value, limit)


def article_body_allowed_for_source(source: object, provider: object = "") -> bool:
    return not news_domain.source_is_social_feed(source, provider)


class ArticleTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.capture_stack: List[str] = []
        self.buffer: List[str] = []
        self.blocks: List[str] = []
        self.meta_description = ""
        self.elements = []
        self.scoped_blocks = []
        self.scoped_buffer = []
        self.has_article_scope = False

    def flush_scoped(self):
        text = clean_article_block(" ".join(self.scoped_buffer), ARTICLE_TEXT_LIMIT)
        if article_block_is_useful(text):
            self.scoped_blocks.append(text)
        self.scoped_buffer = []

    def handle_starttag(self, tag: str, attrs) -> None:
        normalized = str(tag or "").lower()
        attr_map = {str(key or "").lower(): str(value or "") for key, value in attrs or []}
        identity = (attr_map.get("id", "") + " " + attr_map.get("class", "")).lower()
        scoped = normalized == "article" or "articlebody" in attr_map.get("itemprop", "").lower() or bool(
            re.search(r"(?:^|\s)(?:article-body|story-body|caas-body|story-news|newsct_article|article-view-content-div|newsview)(?:\s|$)", identity)
        )
        self.has_article_scope = self.has_article_scope or scoped
        excluded = normalized in {"script", "style", "noscript", "svg", "iframe", "nav", "footer", "form", "aside", "button", "figcaption", "time"} or attr_map.get("aria-hidden") == "true" or bool(
            re.search(r"(?:^|[\s_-])(?:related|recommend|advertisement|social|share|caption|copyright)(?:[\s_-]|$)", identity)
            or re.search(r"(?:^|\s)(?:story-summary|tlp-summary\d*|summary-yna\d*)(?:\s|$)", identity)
        )
        if normalized in {"p", "div", "br", "h1", "h2", "h3"}:
            self.flush_scoped()
        if normalized not in {"meta", "link", "img", "br", "hr", "input", "source", "wbr"}:
            self.elements.append((normalized, scoped, excluded))
        if normalized in {"script", "style", "noscript", "svg", "iframe", "nav", "footer", "form"}:
            self.skip_depth += 1
            return
        attr_map = {str(key or "").lower(): str(value or "") for key, value in attrs or []}
        if normalized == "meta":
            name = (attr_map.get("name") or attr_map.get("property") or "").lower()
            if name in {"description", "og:description", "twitter:description"} and attr_map.get("content"):
                self.meta_description = self.meta_description or attr_map["content"]
        if normalized in {"p", "h1", "h2", "h3", "li"}:
            self.capture_stack.append(normalized)
            self.buffer = []

    def handle_endtag(self, tag: str) -> None:
        normalized = str(tag or "").lower()
        if normalized in {"p", "div", "article", "h1", "h2", "h3"}:
            self.flush_scoped()
        for index in range(len(self.elements) - 1, -1, -1):
            if self.elements[index][0] == normalized:
                del self.elements[index:]
                break
        if normalized in {"script", "style", "noscript", "svg", "iframe", "nav", "footer", "form"}:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.capture_stack and normalized == self.capture_stack[-1]:
            text = clean_article_block(" ".join(self.buffer), ARTICLE_TEXT_LIMIT)
            if article_block_is_useful(text):
                self.blocks.append(text)
            self.capture_stack.pop()
            self.buffer = []

    def handle_data(self, data: str) -> None:
        if any(item[1] for item in self.elements) and not any(item[2] for item in self.elements):
            self.scoped_buffer.append(str(data or ""))
        if any(item[2] for item in self.elements):
            return
        if self.skip_depth or not self.capture_stack:
            return
        text = str(data or "").strip()
        if text:
            self.buffer.append(text)


def json_ld_nodes(value: object) -> Iterable[Dict[str, object]]:
    """Yield JSON-LD objects without assuming one publisher-specific shape."""
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, list):
            stack.extend(reversed(current))
            continue
        if not isinstance(current, dict):
            continue
        yield current
        graph = current.get("@graph")
        if isinstance(graph, (dict, list)):
            stack.append(graph)


def json_ld_article_blocks(raw_html: object) -> List[str]:
    blocks: List[str] = []
    seen = set()
    for match in JSON_LD_SCRIPT_RE.finditer(str(raw_html or "")):
        raw_json = html.unescape(match.group(2) or "").strip()
        if raw_json.startswith("<!--") and raw_json.endswith("-->"):
            raw_json = raw_json[4:-3].strip()
        try:
            payload = json.loads(raw_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        for node in json_ld_nodes(payload):
            type_value = node.get("@type")
            types = type_value if isinstance(type_value, list) else [type_value]
            is_article = any(str(item or "").strip().lower().endswith("article") for item in types)
            if not is_article:
                continue
            text = clean_article_block(PUBLISHER_FOOTER_RE.split(str(node.get("articleBody") or ""), maxsplit=1)[0], ARTICLE_TEXT_LIMIT)
            if not article_block_is_useful(text):
                continue
            key = text.casefold()
            if key not in seen:
                seen.add(key)
                blocks.append(text)
    return blocks


class _ArticleMetadataComplete(Exception):
    pass


class ArticleMetadataParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.canonical_url = ""
        self.publisher = ""

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "link" and not self.canonical_url:
            attributes = dict(attrs)
            if "canonical" in (attributes.get("rel") or "").lower().split():
                self.canonical_url = (attributes.get("href") or "").strip()
        elif tag == "meta" and not self.publisher:
            attributes = dict(attrs)
            if any(
                (attributes.get(key) or "").strip().lower() in {"article:publisher", "og:site_name", "publisher"}
                for key in ("property", "name")
            ):
                self.publisher = (attributes.get("content") or "").strip()
        else:
            return
        if self.canonical_url and self.publisher:
            raise _ArticleMetadataComplete


def article_metadata_from_html(raw_html: object, source_url: object = "") -> Dict[str, str]:
    """Read metadata attributes from their own tag and use article JSON-LD as a fallback."""
    text = str(raw_html or "")
    parser = ArticleMetadataParser()
    try:
        parser.feed(text)
        parser.close()
    except _ArticleMetadataComplete:
        pass
    except AssertionError:
        # A malformed declaration can stop HTMLParser after valid tags were collected.
        pass
    canonical_url = parser.canonical_url
    publisher = parser.publisher
    missing_metadata = not canonical_url or not publisher
    for match in JSON_LD_SCRIPT_RE.finditer(text) if missing_metadata else ():
        try:
            payload = json.loads(html.unescape(match.group(2) or "").strip())
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        for node in json_ld_nodes(payload):
            type_value = node.get("@type")
            types = type_value if isinstance(type_value, list) else [type_value]
            if not any(str(item or "").strip().lower().endswith("article") for item in types):
                continue
            node_publisher = node.get("publisher")
            if isinstance(node_publisher, dict):
                node_publisher = node_publisher.get("name")
            publisher = publisher or html.unescape(str(node_publisher or "")).strip()
            node_url = node.get("url") or node.get("mainEntityOfPage")
            if isinstance(node_url, dict):
                node_url = node_url.get("@id") or node_url.get("url")
            canonical_url = canonical_url or html.unescape(str(node_url or "")).strip()
        if canonical_url and publisher:
            break
    return {
        "canonicalUrl": urllib.parse.urljoin(str(source_url or ""), canonical_url) if canonical_url else "",
        "publisher": publisher,
    }


def extract_article_text(raw_html: object) -> str:
    text = str(raw_html or "")
    if not text.strip():
        return ""
    head = text[:600].lower()
    if "<rss" in head or "<feed" in head or "<channel" in head:
        return ""
    parser = ArticleTextParser()
    try:
        parser.feed(text)
        parser.flush_scoped()
    except Exception:  # noqa: BLE001 - malformed news HTML should fall back to feed summaries.
        return ""
    structured = json_ld_article_blocks(text)
    # Choose one representation. Appending a teaser, JSON-LD and DOM body
    # together used to manufacture repeated facts and include page furniture.
    blocks = []
    seen = set()
    html_blocks = parser.scoped_blocks if parser.has_article_scope else parser.blocks
    for block in html_blocks:
        key = block.casefold()
        if key in seen:
            continue
        seen.add(key)
        blocks.append(block)
        if len(" ".join(blocks)) >= ARTICLE_TEXT_LIMIT:
            break
    body = compact_text(PUBLISHER_FOOTER_RE.split(" ".join(blocks), maxsplit=1)[0], ARTICLE_TEXT_LIMIT)
    if len(structured) == 1 and len(structured[0]) > len(body):
        body = structured[0]
    return compact_text(body, ARTICLE_TEXT_LIMIT)


def parse_news_datetime(value: object):
    text = str(value or "").strip()
    if not text:
        return None
    for candidate in [text, text.replace("Z", "+00:00")]:
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        parsed = parsedate_to_datetime(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass
    for pattern in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%d%H%M%S", "%Y%m%d"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def news_article_identity_token(provider: object, title: object, url: object) -> str:
    """Use publisher article identity before mutable feed title metadata."""
    canonical_url = canonical_evidence_url(url)
    parsed_url = urllib.parse.urlsplit(canonical_url) if canonical_url else None
    if canonical_url and parsed_url and ((parsed_url.path or "/") != "/" or parsed_url.query):
        return stable_evidence_token(canonical_url)
    normalized_provider = re.sub(r"\s+", " ", str(provider or "").strip()).casefold()
    normalized_title = news_domain.normalized_article_title(title).casefold()
    return stable_evidence_token(normalized_provider, normalized_title)


def iso_or_empty(value: object) -> str:
    parsed = parse_news_datetime(value)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if parsed else str(value or "").strip()


def within_lookback(
    value: object,
    lookback_minutes: int,
    now: datetime = None,
) -> bool:
    parsed = parse_news_datetime(value)
    if not parsed:
        return True
    current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc) - parsed.astimezone(timezone.utc) <= timedelta(minutes=max(1, lookback_minutes))


class NewsSourceGateway:
    def __init__(
        self,
        settings: Dict[str, str] = None,
        fetch_json: JsonFetcher = None,
        fetch_text: TextFetcher = None,
        fetch_post_text: PostTextFetcher = None,
        now_provider: Callable[[], datetime] = None,
        request_budget=None,
    ):
        self.settings = dict(settings or {})
        self.request_budget = request_budget
        timeout = number(self.settings.get("newsCollectionTimeoutSeconds") or self.settings.get("externalApiTimeoutSeconds")) or 8.0
        self.fetch_json = fetch_json or self.guarded_json_fetcher(timeout)
        self.fetch_text = fetch_text or self.guarded_text_fetcher(timeout)
        self.fetch_post_text = fetch_post_text or self.guarded_post_text_fetcher(timeout)
        self.now_provider = now_provider or (lambda: datetime.now(timezone.utc))
        self._article_body_fetches_used = 0
        self._article_body_fetches_for_target = 0
        self._google_original_url_fetches_used = 0
        self._google_original_url_fetches_for_target = 0
        self._current_provider_diagnostics: Dict[str, int] = {}
        self._suppressed_providers: Dict[str, Dict[str, str]] = {}
        self._provider_diagnostics_local = threading.local()
        self._provider_state_lock = threading.Lock()
        self._fetch_budget_lock = threading.Lock()
        self._article_body_cache_lock = threading.Lock()
        self._article_parse_slot = threading.Lock()
        self._article_parse_window_end = 0.0
        self._article_parse_budget_used = 0.0
        self._article_body_cache: Dict[str, Dict[str, object]] = {}
        self._article_body_inflight: Dict[str, threading.Event] = {}

    def begin_run(self) -> Dict[str, int]:
        """Reset counters whose configured limit is explicitly per collection run."""
        with self._fetch_budget_lock:
            self._article_body_fetches_used = 0
            self._article_body_fetches_for_target = 0
            self._google_original_url_fetches_used = 0
            self._google_original_url_fetches_for_target = 0
        with self._provider_state_lock:
            self._suppressed_providers = {}
        current = time.monotonic()
        with self._article_body_cache_lock:
            self._article_body_cache = {
                key: value
                for key, value in self._article_body_cache.items()
                if float(value.get("expiresAt") or 0) > current
            }
        self.reset_provider_diagnostics()
        return {
            "articleBodyFetchesUsed": self._article_body_fetches_used,
            "googleOriginalUrlFetchesUsed": self._google_original_url_fetches_used,
            "suppressedProviderCount": len(self._suppressed_providers),
        }

    def reset_provider_diagnostics(self) -> None:
        diagnostics = {
            "feedCandidateCount": 0,
            "candidateCount": 0,
            "preliminaryRejectedCount": 0,
            "bodyFetchAttemptCount": 0,
            "bodyCacheHitCount": 0,
            "bodyCacheWaitCount": 0,
            "bodyMissingCount": 0,
            "bodyBudgetRejectedCount": 0,
            "pageParseTimeoutCount": 0,
            "pageParseErrorCount": 0,
            "pageParseDeferredCount": 0,
            "pageResponseTooLargeCount": 0,
            "googleOriginalUrlResolveAttemptCount": 0,
            "googleOriginalUrlResolvedCount": 0,
            "googleOriginalUrlResolveFailedCount": 0,
            "googleOriginalUrlBudgetRejectedCount": 0,
            "googleOriginalUrlDeferredCandidateCount": 0,
            "sourceBlockedCount": 0,
            "finalRelevanceRejectedCount": 0,
            "feedOnlyQualityRejectedCount": 0,
            "acceptedCount": 0,
        }
        self._provider_diagnostics_local.value = diagnostics
        if threading.current_thread() is threading.main_thread():
            self._current_provider_diagnostics = diagnostics

    def current_provider_diagnostics(self) -> Dict[str, int]:
        value = getattr(self._provider_diagnostics_local, "value", None)
        if isinstance(value, dict):
            return value
        return self._current_provider_diagnostics

    def record_provider_diagnostic(self, key: str, count: int = 1) -> None:
        diagnostics = self.current_provider_diagnostics()
        if key not in diagnostics:
            diagnostics[key] = 0
        diagnostics[key] += max(0, int(count or 0))

    def guarded_json_fetcher(self, timeout: float) -> JsonFetcher:
        def fetch(url: str, headers: Dict[str, str] = None) -> object:
            source = news_source_for_url(url)
            request_timeout = self.provider_timeout_seconds("gdelt") if source == "GDELT News" else timeout
            # GDELT queries differ for every symbol.  A request-specific key
            # would therefore never accumulate failures and could fan out a
            # provider outage across the complete collection rotation.
            guard_target = "api.gdeltproject.org/provider" if source == "GDELT News" else external_call_target(url)
            if source == "GDELT News" and self.request_budget:
                return self.request_budget.call(
                    lambda: default_json_fetcher(url, headers, timeout=self.provider_io_timeout(request_timeout))
                )
            def request():
                return guarded_external_call(
                    self.settings, source, guard_target,
                    lambda: default_json_fetcher(url, headers, timeout=self.provider_io_timeout(request_timeout)),
                    state=NEWS_API_GUARD_STATE,
                    attempts=1 if source == "GDELT News" else 2,
                    rate_limit_seconds=0,
                )
            return request()

        return fetch

    def guarded_text_fetcher(self, timeout: float) -> TextFetcher:
        def fetch(url: str, headers: Dict[str, str] = None) -> str:
            source = news_source_for_url(url)
            article_request = self.is_article_body_request(headers)
            request_timeout = self.article_body_timeout_seconds() if article_request else timeout
            return guarded_external_call(
                self.settings,
                source,
                external_call_target(url),
                lambda: default_text_fetcher(url, headers, timeout=self.provider_io_timeout(request_timeout)),
                state=NEWS_API_GUARD_STATE,
                attempts=1 if article_request or source == "GDELT News" else 2,
                rate_limit_seconds=0,
            )

        return fetch

    def guarded_post_text_fetcher(self, timeout: float) -> PostTextFetcher:
        def fetch(url: str, data: bytes, headers: Dict[str, str] = None) -> str:
            return guarded_external_call(
                self.settings,
                "Google News URL resolver",
                external_call_target(url),
                lambda: default_post_text_fetcher(url, data, headers, timeout=self.provider_io_timeout(timeout)),
                state=NEWS_API_GUARD_STATE,
                attempts=1,
                rate_limit_seconds=0,
            )

        return fetch

    def providers(self) -> List[str]:
        providers = [
            item.lower().replace("-", "_")
            for item in split_csv(
                self.settings.get("newsCollectionInternationalProviders") or self.settings.get("newsCollectionProviders"),
                DEFAULT_NEWS_COLLECTION_PROVIDERS,
            )
        ]
        return [item for item in providers if self.provider_enabled(item)]

    def korean_providers(self) -> List[str]:
        providers = [
            item.lower().replace("-", "_")
            for item in split_csv(self.settings.get("newsCollectionKoreanProviders"), DEFAULT_KOREAN_NEWS_COLLECTION_PROVIDERS)
        ]
        return [item for item in providers if self.provider_enabled(item)]

    def provider_enabled(self, provider: str) -> bool:
        normalized = str(provider or "").strip().lower().replace("-", "_")
        setting_by_provider = {
            "google_rss_kr": "newsCollectionGoogleKrEnabled",
            "rss_kr": "newsCollectionGoogleKrEnabled",
            "google_rss_us": "newsCollectionGoogleUsEnabled",
            "rss_us": "newsCollectionGoogleUsEnabled",
            "yahoo_search": "newsCollectionYahooSearchEnabled",
            "yahoo_finance_search": "newsCollectionYahooSearchEnabled",
            "yahoo_finance": "newsCollectionYahooRssEnabled",
            "yahoo_finance_rss": "newsCollectionYahooRssEnabled",
            "yahoo_rss": "newsCollectionYahooRssEnabled",
            "gdelt": "newsCollectionGdeltSyncEnabled",
        }
        setting = setting_by_provider.get(normalized)
        if not setting:
            return True
        default = False if normalized == "gdelt" else True
        return truthy(self.settings.get(setting), default)

    def providers_for_target(self, target: NewsCollectionTarget) -> List[str]:
        configured = self.providers()
        korean = self.korean_providers()
        if target.is_korean_market():
            ordered = korean + configured
        else:
            # The Korean list is an ordering policy and intentionally contains
            # shared providers such as Yahoo and GDELT. Only locale-specific
            # Korean feeds must be removed for international symbols.
            ordered = [provider for provider in configured if provider not in KOREAN_ONLY_NEWS_PROVIDER_NAMES]
        providers: List[str] = []
        for provider in ordered:
            if provider and provider not in providers:
                providers.append(provider)
        return providers or configured

    def search_query_for_target(self, target: NewsCollectionTarget) -> str:
        symbol = target.normalized_symbol()
        aliases = [
            str(alias or "").strip()
            for alias in news_domain.target_aliases(target)
            if str(alias or "").strip() and str(alias or "").strip().upper() != symbol
        ]
        unique: List[str] = []
        for alias in aliases:
            if alias.casefold() not in {item.casefold() for item in unique}:
                unique.append(alias)
        if not unique:
            return target.search_query()
        identity = unique[0] if len(unique) == 1 else "(" + " OR ".join('"' + item.replace('"', " ") + '"' for item in unique[:2]) + ")"
        research_terms = [
            " ".join(str(item or "").replace('"', " ").split())[:80]
            for item in target.research_query_terms or []
            if str(item or "").strip()
        ][:4]
        if not research_terms:
            return identity
        return identity + " (" + " OR ".join('"' + item + '"' for item in research_terms) + ")"

    def per_symbol_limit(self) -> int:
        return int_setting(self.settings, "newsCollectionPerSymbolLimit", 8, 1, 50)

    def lookback_minutes(self) -> int:
        return int_setting(self.settings, "newsCollectionLookbackMinutes", 180, 5, 1440 * 7)

    def minimum_relevance_state(self) -> str:
        value = str(self.settings.get("newsCollectionMinimumRelevanceState") or "context").strip().lower()
        return value if value in {"direct", "related", "context", "unrelated"} else "context"

    def relevance_state_passes(self, payload: Dict[str, object]) -> bool:
        order = {"unrelated": 0, "context": 1, "related": 2, "direct": 3}
        states = news_domain.news_state_payload(payload or {})
        return order.get(states["relevanceState"], 0) >= order[self.minimum_relevance_state()]

    def provider_timeout_seconds(self, provider: str) -> float:
        normalized = str(provider or "").strip().lower().replace("-", "_")
        if normalized == "gdelt":
            return float_setting(self.settings, "newsCollectionGdeltTimeoutSeconds", 20.0, 0.5, 30.0)
        return float_setting(
            self.settings,
            "newsCollectionProviderTimeoutSeconds",
            float_setting(self.settings, "newsCollectionTimeoutSeconds", 8.0, 0.5, 60.0),
            0.5,
            60.0,
        )

    def bounded_parallel_enabled(self) -> bool:
        if "newsCollectionBoundedParallelEnabled" not in self.settings:
            return False
        return truthy(self.settings.get("newsCollectionBoundedParallelEnabled"), True)

    def provider_parallelism(self) -> int:
        return int_setting(self.settings, "newsCollectionProviderParallelism", 2, 1, 4)

    def primary_provider_count(self) -> int:
        return int_setting(self.settings, "newsCollectionPrimaryProviderCount", 2, 1, 4)

    def primary_minimum_items(self) -> int:
        return int_setting(self.settings, "newsCollectionPrimaryMinimumItems", 2, 1, 20)

    @contextmanager
    def provider_deadline(self, provider: str, target_deadline: float):
        previous_deadline = getattr(self._provider_diagnostics_local, "deadline", float("inf"))
        self._provider_diagnostics_local.deadline = min(
            previous_deadline, target_deadline, time.monotonic() + self.provider_timeout_seconds(provider)
        )
        try:
            yield
        finally:
            self._provider_diagnostics_local.deadline = previous_deadline

    def provider_remaining_seconds(self) -> float:
        deadline = getattr(self._provider_diagnostics_local, "deadline", float("inf"))
        return deadline - time.monotonic()

    def provider_has_time(self) -> bool:
        if self.provider_remaining_seconds() >= 0.05:
            return True
        self.current_provider_diagnostics()["providerDeadlineReachedCount"] = 1
        return False

    def provider_io_timeout(self, maximum_seconds: float) -> float:
        if not self.provider_has_time():
            raise NewsProviderTimeout("News provider time budget exhausted")
        return min(maximum_seconds, self.provider_remaining_seconds())

    def article_body_enabled(self) -> bool:
        return truthy(self.settings.get("newsCollectionArticleBodyEnabled"), True)

    def require_article_body_for_rss(self) -> bool:
        return truthy(self.settings.get("newsCollectionRequireArticleBodyForRss"), True)

    def provider_is_rss(self, provider: object) -> bool:
        normalized = re.sub(r"[\s-]+", "_", str(provider or "").strip().lower())
        return normalized in RSS_PROVIDER_NAMES

    def provider_requires_article_body(self, provider: object) -> bool:
        normalized = re.sub(r"[\s-]+", "_", str(provider or "").strip().lower())
        return (
            self.provider_is_rss(provider) and self.require_article_body_for_rss()
        ) or normalized in DIRECT_BODY_REQUIRED_PROVIDER_NAMES

    def is_article_body_request(self, headers: Dict[str, str] = None) -> bool:
        accept = str((headers or {}).get("Accept") or "").lower()
        return "text/html" in accept

    def article_body_timeout_seconds(self) -> float:
        return float_setting(
            self.settings,
            "newsCollectionArticleBodyTimeoutSeconds",
            float_setting(self.settings, "newsCollectionProviderTimeoutSeconds", 8.0, 0.5, 60.0),
            0.5,
            30.0,
        )

    def article_body_max_per_target(self) -> int:
        return int_setting(self.settings, "newsCollectionArticleBodyMaxPerTarget", 4, 0, 10000)

    def article_body_max_per_run(self) -> int:
        return int_setting(self.settings, "newsCollectionArticleBodyMaxPerRun", 12, 0, 10000)

    def article_body_minimum_chars(self) -> int:
        return int_setting(self.settings, "newsCollectionArticleBodyMinimumChars", 280, 80, ARTICLE_TEXT_LIMIT)

    def article_body_cache_seconds(self) -> float:
        return float_setting(self.settings, "newsCollectionArticleBodyCacheMinutes", 180.0, 1.0, 1440.0) * 60.0

    def article_body_failure_cache_seconds(self) -> float:
        return float_setting(self.settings, "newsCollectionArticleBodyFailureCacheMinutes", 5.0, 0.0, 60.0) * 60.0

    def article_body_cache_max_entries(self) -> int:
        return int_setting(self.settings, "newsCollectionArticleBodyCacheMaxEntries", 512, 16, 5000)

    def google_original_url_resolution_enabled(self) -> bool:
        return truthy(self.settings.get("newsCollectionGoogleOriginalUrlResolveEnabled"), True)

    def google_original_url_max_per_target(self) -> int:
        return int_setting(self.settings, "newsCollectionGoogleOriginalUrlMaxPerTarget", 2, 0, 1000)

    def google_original_url_max_per_run(self) -> int:
        return int_setting(self.settings, "newsCollectionGoogleOriginalUrlMaxPerRun", 6, 0, 10000)

    def google_original_url_budget_available(self) -> bool:
        with self._fetch_budget_lock:
            return (
                self._google_original_url_fetches_for_target < self.google_original_url_max_per_target()
                and self._google_original_url_fetches_used < self.google_original_url_max_per_run()
            )

    def reserve_google_original_url_budget(self) -> bool:
        with self._fetch_budget_lock:
            if (
                self._google_original_url_fetches_for_target >= self.google_original_url_max_per_target()
                or self._google_original_url_fetches_used >= self.google_original_url_max_per_run()
            ):
                return False
            self._google_original_url_fetches_for_target += 1
            self._google_original_url_fetches_used += 1
            return True

    def article_body_budget_available(self) -> bool:
        with self._fetch_budget_lock:
            return (
                self._article_body_fetches_for_target < self.article_body_max_per_target()
                and self._article_body_fetches_used < self.article_body_max_per_run()
            )

    def reserve_article_body_budget(self) -> bool:
        with self._fetch_budget_lock:
            if (
                self._article_body_fetches_for_target >= self.article_body_max_per_target()
                or self._article_body_fetches_used >= self.article_body_max_per_run()
            ):
                return False
            self._article_body_fetches_for_target += 1
            self._article_body_fetches_used += 1
            return True

    def article_content_for_url(self, url: str) -> Dict[str, str]:
        if not self.article_body_enabled():
            return {"text": "", "canonicalUrl": "", "publisher": ""}
        normalized = str(url or "").strip()
        if not normalized.startswith(("http://", "https://")):
            return {"text": "", "canonicalUrl": "", "publisher": ""}
        cache_key = canonical_evidence_url(normalized) or normalized
        current = time.monotonic()
        with self._article_body_cache_lock:
            cached = self._article_body_cache.get(cache_key) or {}
            if float(cached.get("expiresAt") or 0) > current:
                self.record_provider_diagnostic("bodyCacheHitCount")
                return dict(cached.get("content") or {})
            wait_event = self._article_body_inflight.get(cache_key)
            owns_fetch = wait_event is None
            if owns_fetch:
                wait_event = threading.Event()
                self._article_body_inflight[cache_key] = wait_event
        if not owns_fetch:
            self.record_provider_diagnostic("bodyCacheWaitCount")
            wait_event.wait(timeout=self.provider_io_timeout(self.article_body_timeout_seconds() + 1.0))
            with self._article_body_cache_lock:
                cached = self._article_body_cache.get(cache_key) or {}
                if float(cached.get("expiresAt") or 0) > time.monotonic():
                    self.record_provider_diagnostic("bodyCacheHitCount")
                    return dict(cached.get("content") or {})
            return {"text": "", "canonicalUrl": "", "publisher": ""}
        content = {"text": "", "canonicalUrl": "", "publisher": ""}
        try:
            if not self.reserve_article_body_budget():
                return content
            try:
                raw_html = self.fetch_text(normalized, {
                    "Accept": "text/html,application/xhtml+xml",
                    "User-Agent": "DigitalTwin/1.0",
                })
                content.update(self.parse_news_page(raw_html, normalized))
            except NewsProviderTimeout:
                raise
            except NewsPageParseDeferred:
                # The page can still be processed when capacity is available.
                return content
            except NewsResponseTooLarge:
                self.record_provider_diagnostic("pageResponseTooLargeCount")
            except Exception:  # noqa: BLE001 - article-body fetch must not block headline collection.
                pass
            usable = news_domain.article_body_quality(content.get("text", ""), self.article_body_minimum_chars()).get("passed")
            cache_seconds = self.article_body_cache_seconds() if usable else self.article_body_failure_cache_seconds()
            if cache_seconds > 0:
                with self._article_body_cache_lock:
                    if len(self._article_body_cache) >= self.article_body_cache_max_entries():
                        oldest_key = min(
                            self._article_body_cache,
                            key=lambda key: float(self._article_body_cache[key].get("expiresAt") or 0),
                        )
                        self._article_body_cache.pop(oldest_key, None)
                    self._article_body_cache[cache_key] = {
                        "content": dict(content),
                        "expiresAt": time.monotonic() + cache_seconds,
                    }
            return content
        finally:
            with self._article_body_cache_lock:
                completed = self._article_body_inflight.pop(cache_key, None)
                if completed:
                    completed.set()

    def parse_news_page(self, raw_html: str, source_url: str, *, google_interstitial: bool = False) -> Dict[str, str]:
        if not raw_html:
            return {}
        if len(raw_html) > NEWS_RESPONSE_LIMIT_BYTES or len(raw_html.encode("utf-8")) > NEWS_RESPONSE_LIMIT_BYTES:
            raise NewsResponseTooLarge("News page exceeded its response size limit")
        if not self._article_parse_slot.acquire(timeout=self.provider_io_timeout(ARTICLE_PARSE_TIMEOUT_SECONDS)):
            if not self.provider_has_time():
                raise NewsProviderTimeout("News provider time budget exhausted")
            self.record_provider_diagnostic("pageParseDeferredCount")
            raise NewsPageParseDeferred("News page parser is busy")
        try:
            return self.run_page_parser(raw_html, source_url, google_interstitial)
        finally:
            self._article_parse_slot.release()

    def run_page_parser(self, raw_html: str, source_url: str, google_interstitial: bool) -> Dict[str, str]:
        started = time.monotonic()
        if started >= self._article_parse_window_end:
            self._article_parse_window_end = started + NEWS_PAGE_PARSE_WINDOW_SECONDS
            self._article_parse_budget_used = 0.0
        available = NEWS_PAGE_PARSE_BUDGET_SECONDS - self._article_parse_budget_used
        if available < 0.1:
            self.record_provider_diagnostic("pageParseDeferredCount")
            raise NewsPageParseDeferred("News page parse budget exhausted")
        request = {"html": raw_html, "url": source_url, "googleInterstitial": google_interstitial}
        try:
            result = subprocess.run(
                [sys.executable, "-m", "digital_twin.infrastructure.news_article_parser_worker"],
                cwd=Path(__file__).resolve().parents[2],
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=self.provider_io_timeout(min(ARTICLE_PARSE_TIMEOUT_SECONDS, available)),
                check=True,
            )
            return json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            # subprocess.run kills and reaps its own child before reporting a timeout.
            self.record_provider_diagnostic("pageParseTimeoutCount")
            return {}
        except subprocess.CalledProcessError as error:
            reason = "pageParseTimeoutCount" if error.returncode == -signal.SIGXCPU else "pageParseErrorCount"
            self.record_provider_diagnostic(reason)
            return {}
        except (OSError, ValueError):
            self.record_provider_diagnostic("pageParseErrorCount")
            return {}
        finally:
            self._article_parse_budget_used += time.monotonic() - started

    def article_text_for_url(self, url: str) -> str:
        return self.article_content_for_url(url)["text"]

    @staticmethod
    def google_news_article_link(url: object) -> bool:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        return parsed.netloc.lower() == "news.google.com" and "/rss/articles/" in parsed.path

    @staticmethod
    def google_news_garturl_payload(raw_html: object) -> bytes:
        """Build the limited garturl request from Google's article interstitial payload."""
        match = re.search(
            r"<c-wiz\b[^>]*\bdata-p=(['\"])(.*?)\1",
            str(raw_html or ""),
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return b""
        try:
            request_context = json.loads(html.unescape(match.group(2)).replace("%.@.", '["garturlreq",'))
        except (TypeError, ValueError, json.JSONDecodeError):
            return b""
        if not isinstance(request_context, list) or len(request_context) < 8:
            return b""
        compact_context = request_context[:-6] + request_context[-2:]
        rpc_payload = [[[
            "Fbv4je",
            json.dumps(compact_context, ensure_ascii=False, separators=(",", ":")),
            "null",
            "generic",
        ]]]
        return urllib.parse.urlencode({
            "f.req": json.dumps(rpc_payload, ensure_ascii=False, separators=(",", ":")),
        }).encode("utf-8")

    @staticmethod
    def google_news_garturl_result(raw_response: object) -> str:
        text = str(raw_response or "").lstrip()
        if text.startswith(")]}'"):
            _header, separator, text = text.partition("\n")
            if not separator:
                return ""
        try:
            payload = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            return ""

        def find_url(value: object) -> str:
            if isinstance(value, str):
                if "garturlres" not in value:
                    return ""
                try:
                    return find_url(json.loads(value))
                except (TypeError, ValueError, json.JSONDecodeError):
                    return ""
            if not isinstance(value, list):
                return ""
            if len(value) >= 2 and value[0] == "garturlres" and isinstance(value[1], str):
                return value[1]
            for child in value:
                found = find_url(child)
                if found:
                    return found
            return ""

        resolved = find_url(payload).strip()
        parsed = urllib.parse.urlparse(resolved)
        return resolved if parsed.scheme in {"http", "https"} and parsed.netloc else ""

    def resolve_google_news_article_url(self, url: str) -> str:
        """Resolve a Google RSS interstitial before requesting the publisher body."""
        if not self.google_news_article_link(url):
            return str(url or "").strip()
        if not self.google_original_url_resolution_enabled() or not self.reserve_google_original_url_budget():
            self.record_provider_diagnostic("googleOriginalUrlBudgetRejectedCount")
            return ""
        self.record_provider_diagnostic("googleOriginalUrlResolveAttemptCount")
        try:
            interstitial = self.fetch_text(str(url), {
                "Accept": "text/html,application/xhtml+xml",
                "User-Agent": "Mozilla/5.0 (compatible; DigitalTwin/1.0)",
            })
            request_payload = self.parse_news_page(interstitial, str(url), google_interstitial=True).get("requestForm", "")
            if not request_payload:
                raise ValueError("Google News article resolver payload is unavailable")
            response = self.fetch_post_text(
                "https://news.google.com/_/DotsSplashUi/data/batchexecute?rpcids=Fbv4je",
                request_payload.encode("ascii"),
                {
                    "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                    "Referer": "https://news.google.com/",
                    "User-Agent": "Mozilla/5.0 (compatible; DigitalTwin/1.0)",
                },
            )
            resolved = self.google_news_garturl_result(response)
            if not resolved or self.google_news_article_link(resolved):
                raise ValueError("Google News article resolver did not return a publisher URL")
        except NewsProviderTimeout:
            raise
        except NewsPageParseDeferred:
            self.record_provider_diagnostic("googleOriginalUrlDeferredCandidateCount")
            return ""
        except NewsResponseTooLarge:
            self.record_provider_diagnostic("pageResponseTooLargeCount")
            self.record_provider_diagnostic("googleOriginalUrlResolveFailedCount")
            return ""
        except Exception:  # noqa: BLE001 - unresolved RSS links never become headline-only evidence.
            self.record_provider_diagnostic("googleOriginalUrlResolveFailedCount")
            return ""
        self.record_provider_diagnostic("googleOriginalUrlResolvedCount")
        return resolved

    def news_evidence_from_article(
        self,
        target: NewsCollectionTarget,
        provider: str,
        source: str,
        title: str,
        feed_summary: str,
        link: str,
        published: object,
        metadata: Dict[str, object] = None,
    ) -> Optional[ResearchEvidence]:
        self.record_provider_diagnostic("candidateCount")
        preliminary = classify_news_relevance(target, title, feed_summary or title, source, provider)
        provider_key = re.sub(r"[\s-]+", "_", str(provider or "").strip().lower())
        search_target_unconfirmed = (
            provider_key in DIRECT_BODY_REQUIRED_PROVIDER_NAMES
            and str(preliminary.get("relationScope") or "") != "direct"
            and not list(preliminary.get("matchedAliases") or [])
        )
        if search_target_unconfirmed or not self.relevance_state_passes(preliminary) or not news_domain.relation_scope_is_investable(preliminary.get("relationScope")):
            self.record_provider_diagnostic("preliminaryRejectedCount")
            return None
        original_link = str(link or "").strip()
        article_link = self.resolve_google_news_article_url(original_link)
        if self.google_news_article_link(original_link) and not article_link:
            return None
        article_source_allowed = article_body_allowed_for_source(source, provider)
        body_budget_available = self.article_body_budget_available()
        if article_source_allowed and body_budget_available:
            self.record_provider_diagnostic("bodyFetchAttemptCount")
        elif not article_source_allowed:
            self.record_provider_diagnostic("sourceBlockedCount")
        article_content = self.article_content_for_url(article_link) if article_source_allowed else {}
        article_text = news_domain.clean_article_body_text(article_content.get("text") or "", ARTICLE_TEXT_LIMIT)
        article_canonical_url = str(article_content.get("canonicalUrl") or article_link)
        article_publisher = str(article_content.get("publisher") or "")
        if not article_text and self.provider_requires_article_body(provider):
            if article_source_allowed and not body_budget_available:
                self.record_provider_diagnostic("bodyBudgetRejectedCount")
            else:
                self.record_provider_diagnostic("bodyMissingCount")
            return None
        analysis_text = article_text or feed_summary or title
        relevance = classify_news_relevance(target, title, analysis_text, source, provider)
        if not self.relevance_state_passes(relevance) or not news_domain.relation_scope_is_investable(relevance.get("relationScope")):
            self.record_provider_diagnostic("finalRelevanceRejectedCount")
            return None
        if not article_text:
            entity_gate = relevance.get("qualityGate") if isinstance(relevance.get("qualityGate"), dict) else {}
            source_trust = str(relevance.get("sourceTrustState") or "unknown").strip().lower()
            feed_only_verified = (
                str(relevance.get("relationScope") or "").strip().lower() == "direct"
                and bool(entity_gate.get("targetSubjectConfirmed"))
                and source_trust in {"standard", "trusted"}
            )
            if not feed_only_verified:
                self.record_provider_diagnostic("feedOnlyQualityRejectedCount")
                return None
        polarity = keyword_polarity(title + " " + analysis_text)
        summary_ko = news_domain.korean_article_summary(
            target,
            title,
            article_text,
            feed_summary,
            relevance,
        )
        stock_impact = news_domain.stock_impact_analysis(
            target,
            title,
            article_text,
            feed_summary,
            relevance,
            polarity,
        )
        read_status = "body" if article_text else ("source-blocked" if not article_source_allowed else "feed-summary")
        analysis_source = "article-body" if article_text else ("source-quality-gate" if not article_source_allowed else "feed-summary")
        analysis_quality = "body-read" if article_text else ("source-blocked" if not article_source_allowed else "feed-only")
        article_facts = news_domain.article_analysis_facts(
            target,
            title,
            article_text,
            feed_summary,
            relevance,
            stock_impact,
            source,
            provider,
            article_canonical_url,
            published,
            read_status,
            analysis_source,
            analysis_quality,
            summary_ko,
            self.article_body_minimum_chars(),
        )
        symbol = target.normalized_symbol()
        payload = {
            **(metadata or {}),
            **relevance,
            **stock_impact,
            "articleSummaryKo": summary_ko,
            "articleReadStatus": read_status,
            "articleAnalysisSource": analysis_source,
            "articleAnalysisQuality": analysis_quality,
            "articleFacts": article_facts,
            "articleText": compact_text(article_text, ARTICLE_TEXT_LIMIT) if article_text else "",
            "articleTextPreview": compact_text(article_text, 700) if article_text else "",
            "bodyQualityState": article_facts.get("bodyQualityState"),
            "bodyQualityPassed": article_facts.get("bodyQualityPassed"),
            "qualityGate": news_domain.article_quality_gate(article_facts),
            "googleNewsFeedUrl": original_link if original_link != article_link else "",
            "articleSourceUrl": article_link,
            "articleCanonicalUrl": article_canonical_url,
            "articleIdentityUrl": canonical_evidence_url(article_canonical_url),
            "articlePublisher": article_publisher,
        }
        evidence = ResearchEvidence(
            evidence_id="research:" + symbol + ":news:" + news_article_identity_token(provider, title, article_canonical_url),
            symbol=symbol,
            kind="news",
            source=source,
            title=title,
            summary=summary_ko or compact_text(feed_summary or title, 360),
            url=article_canonical_url,
            observed_at=utc_now_iso(),
            polarity=polarity,
            published_at=iso_or_empty(published),
            raw_payload=payload,
        )
        self.record_provider_diagnostic("acceptedCount")
        return evidence

    def collect_for_target(
        self,
        target: NewsCollectionTarget,
        source_types: Iterable[str] = None,
        research_tasks: Iterable[Dict[str, object]] = None,
        *,
        time_budget_seconds: Optional[float] = None,
    ) -> Tuple[List[ResearchEvidence], List[Dict[str, object]]]:
        del research_tasks
        requested = {str(item or "").strip().lower() for item in source_types or [] if str(item or "").strip()}
        if requested and not requested.intersection({"news", "news-full-text", "article", "official"}):
            return [], [{
                "source": "news-source-gateway",
                "symbol": target.normalized_symbol(),
                "ok": True,
                "status": "not-requested",
                "requestedSourceTypes": sorted(requested),
            }]
        items: List[ResearchEvidence] = []
        statuses: List[Dict[str, object]] = []
        seen = set()
        limit = self.per_symbol_limit()
        target_deadline = (
            time.monotonic() + max(0.0, time_budget_seconds)
            if time_budget_seconds is not None
            else float("inf")
        )
        with self._fetch_budget_lock:
            self._article_body_fetches_for_target = 0
            self._google_original_url_fetches_for_target = 0
        providers = self.providers_for_target(target)
        primary_count = min(len(providers), self.primary_provider_count())
        primary = providers[:primary_count]
        fallback = providers[primary_count:]

        def merge_result(provider: str, fetched: List[ResearchEvidence], status: Dict[str, object], role: str) -> None:
            remaining = max(0, limit - len(items))
            saved = 0
            if remaining:
                for item in fetched:
                    key = canonical_evidence_url(item.url) or compact_text(item.title, 300).casefold()
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    items.append(item)
                    saved += 1
                    if saved >= remaining:
                        break
            status["count"] = saved
            status["providerRole"] = role
            statuses.append(status)

        if self.bounded_parallel_enabled() and len(primary) > 1:
            workers = min(self.provider_parallelism(), len(primary))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="news-provider") as executor:
                futures = {
                    provider: executor.submit(self.collect_provider_result, provider, target, target_deadline)
                    for provider in primary
                }
                primary_results = {
                    provider: futures[provider].result()
                    for provider in primary
                }
            for provider in primary:
                fetched, status = primary_results[provider]
                status["parallelBatch"] = True
                merge_result(provider, fetched, status, "primary")
        else:
            for provider in primary:
                fetched, status = self.collect_provider_result(provider, target, target_deadline)
                merge_result(provider, fetched, status, "primary")
                if len(items) >= limit:
                    break

        if len(items) < min(limit, self.primary_minimum_items()):
            for provider in fallback:
                fetched, status = self.collect_provider_result(provider, target, target_deadline)
                merge_result(provider, fetched, status, "fallback")
                if len(items) >= min(limit, self.primary_minimum_items()):
                    break
        ranked = sorted(items, key=self.evidence_rank_key, reverse=True)
        return ranked[: self.per_symbol_limit()], statuses

    def collect_provider_result(
        self,
        provider: str,
        target: NewsCollectionTarget,
        target_deadline: float = float("inf"),
    ) -> Tuple[List[ResearchEvidence], Dict[str, object]]:
        started = time.monotonic()
        with self._provider_state_lock:
            suppressed = dict(self._suppressed_providers.get(provider) or {})
        if suppressed:
            return [], {
                "source": provider,
                "symbol": target.normalized_symbol(),
                "ok": True,
                "count": 0,
                "status": str(suppressed.get("status") or "provider-suppressed"),
                "providerSuppressed": True,
                "circuitOpen": str(suppressed.get("kind") or "") == "circuit-open",
                "message": str(suppressed.get("message") or "")[:180],
                "durationMs": 0,
            }
        try:
            self.reset_provider_diagnostics()
            with self.provider_deadline(provider, target_deadline):
                if not self.provider_has_time():
                    raise NewsProviderTimeout("News provider time budget exhausted before fetch")
                fetched = self.fetch_provider(provider, target)
                limited = not self.provider_has_time()
            diagnostics = dict(self.current_provider_diagnostics())
            if limited and not fetched:
                raise NewsProviderTimeout("News provider time budget exhausted")
            return fetched, {
                "source": provider,
                "symbol": target.normalized_symbol(),
                "ok": True,
                "count": len(fetched),
                **diagnostics,
                "status": "partial-time-budget" if limited else ("ok" if fetched else provider_empty_status(diagnostics)),
                "durationMs": int((time.monotonic() - started) * 1000),
            }
        except NewsProviderTimeout:
            return [], {
                "source": provider,
                "symbol": target.normalized_symbol(),
                "ok": True,
                "count": 0,
                **self.current_provider_diagnostics(),
                "status": "time-budget-exhausted",
                "providerSuppressed": True,
                "providerDeadlineReachedCount": 1,
                "durationMs": int((time.monotonic() - started) * 1000),
            }
        except (ExternalCircuitOpen, ExternalRateLimited) as error:
            kind = "circuit-open" if isinstance(error, ExternalCircuitOpen) else "rate-limited"
            status = kind + "-suppressed"
            message = str(error)[:180]
            with self._provider_state_lock:
                self._suppressed_providers[provider] = {
                    "kind": kind,
                    "status": status,
                    "message": message,
                }
            return [], {
                "source": provider,
                "symbol": target.normalized_symbol(),
                "ok": True,
                "count": 0,
                "status": status,
                "providerSuppressed": True,
                "circuitOpen": kind == "circuit-open",
                "message": message,
                "durationMs": int((time.monotonic() - started) * 1000),
            }
        except Exception as error:  # noqa: BLE001 - one feed must not stop the collection cycle.
            return [], {
                "source": provider,
                "symbol": target.normalized_symbol(),
                "ok": False,
                "count": 0,
                "message": str(error)[:180],
                "durationMs": int((time.monotonic() - started) * 1000),
            }

    def evidence_rank_key(self, item: ResearchEvidence) -> tuple:
        payload = item.raw_payload if isinstance(item.raw_payload, dict) else {}
        facts = payload.get("articleFacts") if isinstance(payload.get("articleFacts"), dict) else {}
        body_available = bool(facts.get("bodyAvailable"))
        states = news_domain.news_state_rank({**facts, **payload})
        published = parse_news_datetime(item.published_at or item.observed_at)
        timestamp = published.timestamp() if published else 0.0
        return body_available, *states, timestamp

    def feed_candidate_rank_key(self, target: NewsCollectionTarget, candidate: Dict[str, object]) -> tuple:
        preliminary = classify_news_relevance(
            target,
            candidate.get("title"),
            candidate.get("summary"),
            candidate.get("source"),
            candidate.get("provider"),
        )
        gate = preliminary.get("qualityGate") if isinstance(preliminary.get("qualityGate"), dict) else {}
        investable = self.relevance_state_passes(preliminary) and news_domain.relation_scope_is_investable(
            preliminary.get("relationScope")
        )
        published = parse_news_datetime(candidate.get("published"))
        timestamp = published.timestamp() if published else 0.0
        return (
            investable,
            bool(gate.get("targetSubjectConfirmed")),
            *news_domain.news_state_rank(preliminary),
            timestamp,
        )

    def fetch_provider(self, provider: str, target: NewsCollectionTarget) -> List[ResearchEvidence]:
        if provider in {"google_rss_kr", "rss_kr", "kr"}:
            return self.fetch_google_news_rss(target, locale="KR")
        if provider in {"google_rss_us", "rss_us", "us"}:
            return self.fetch_google_news_rss(target, locale="US")
        if provider in {"yahoo_finance", "yahoo_finance_rss", "yahoo_rss"}:
            return self.fetch_yahoo_finance_rss(target)
        if provider in {"yahoo_search", "yahoo_finance_search"}:
            return self.fetch_yahoo_finance_search(target)
        if provider == "gdelt":
            return self.fetch_gdelt(target)
        return []

    def news_evidence_within_budget(self, *args, **kwargs) -> Optional[ResearchEvidence]:
        try:
            return self.news_evidence_from_article(*args, **kwargs)
        except NewsProviderTimeout:
            self.current_provider_diagnostics()["providerDeadlineReachedCount"] = 1
            return None

    def yahoo_finance_symbol(self, target: NewsCollectionTarget) -> str:
        symbol = target.normalized_symbol()
        market = str(target.market or "").upper().strip()
        if "." in symbol:
            return symbol
        if market == "KOSDAQ":
            return symbol + ".KQ"
        if market in {"KR", "KOSPI", "KRX"} or (symbol.isdigit() and len(symbol) == 6):
            return symbol + ".KS"
        return symbol

    def fetch_yahoo_finance_rss(self, target: NewsCollectionTarget) -> List[ResearchEvidence]:
        yahoo_symbol = self.yahoo_finance_symbol(target)
        params = {
            "s": yahoo_symbol,
            "region": "US",
            "lang": "en-US",
        }
        url = "https://feeds.finance.yahoo.com/rss/2.0/headline?" + urllib.parse.urlencode(params)
        xml_text = self.fetch_text(url, {"Accept": "application/rss+xml", "User-Agent": "DigitalTwin/1.0"})
        root = ET.fromstring(xml_text)
        evidence: List[ResearchEvidence] = []
        for item in root.findall(".//item"):
            if not self.provider_has_time():
                break
            title = strip_html(item.findtext("title"))
            link = str(item.findtext("link") or "").strip()
            published = item.findtext("pubDate") or ""
            if not title or not link or not within_lookback(published, self.lookback_minutes(), self.now_provider()):
                continue
            source_text = strip_html(item.findtext("source")) or "Yahoo Finance"
            summary = strip_html(item.findtext("description"))
            item_evidence = self.news_evidence_within_budget(
                target,
                "Yahoo Finance RSS",
                source_text,
                title,
                summary,
                link,
                published,
                {
                    "provider": "Yahoo Finance RSS",
                    "query": yahoo_symbol,
                    "feedUrl": url,
                },
            )
            if not item_evidence:
                continue
            evidence.append(item_evidence)
            if len(evidence) >= self.per_symbol_limit():
                break
        return evidence

    def fetch_yahoo_finance_search(self, target: NewsCollectionTarget) -> List[ResearchEvidence]:
        symbol = self.yahoo_finance_symbol(target)
        params = {
            "q": symbol,
            "quotesCount": "1",
            "newsCount": str(min(30, max(8, self.per_symbol_limit() * 2))),
            "enableFuzzyQuery": "false",
        }
        url = "https://query1.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode(params)
        payload = self.fetch_json(url, {"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
        articles = payload.get("news") if isinstance(payload, dict) and isinstance(payload.get("news"), list) else []
        evidence: List[ResearchEvidence] = []
        for article in articles:
            if not self.provider_has_time():
                break
            if not isinstance(article, dict):
                continue
            title = str(article.get("title") or "").strip()
            link = str(article.get("link") or "").strip()
            published_epoch = number(article.get("providerPublishTime"))
            published = datetime.fromtimestamp(published_epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z") if published_epoch else ""
            if not title or not link or not within_lookback(published, self.lookback_minutes(), self.now_provider()):
                continue
            source = str(article.get("publisher") or "Yahoo Finance").strip()
            item_evidence = self.news_evidence_within_budget(
                target,
                "Yahoo Finance Search",
                source,
                title,
                "",
                link,
                published,
                {
                    "provider": "Yahoo Finance Search",
                    "query": symbol,
                    "searchUrl": url,
                },
            )
            if not item_evidence:
                continue
            evidence.append(item_evidence)
            if len(evidence) >= self.per_symbol_limit():
                break
        return evidence

    def fetch_google_news_rss(self, target: NewsCollectionTarget, locale: str = "KR") -> List[ResearchEvidence]:
        symbol = target.normalized_symbol()
        locale = "US" if str(locale or "").upper() == "US" else "KR"
        query = self.search_query_for_target(target)
        params = {
            "q": query,
            "hl": "en-US" if locale == "US" else "ko",
            "gl": "US" if locale == "US" else "KR",
            "ceid": "US:en" if locale == "US" else "KR:ko",
        }
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)
        xml_text = self.fetch_text(url, {"Accept": "application/rss+xml", "User-Agent": "DigitalTwin/1.0"})
        root = ET.fromstring(xml_text)
        evidence: List[ResearchEvidence] = []
        source_name = "Google News US" if locale == "US" else "Google News KR"
        candidates: List[Dict[str, object]] = []
        for item in root.findall(".//item"):
            if not self.provider_has_time():
                break
            title = strip_html(item.findtext("title"))
            link = str(item.findtext("link") or "").strip()
            published = item.findtext("pubDate") or ""
            if not title or not link or not within_lookback(published, self.lookback_minutes(), self.now_provider()):
                continue
            source = item.find("source")
            source_text = strip_html(source.text if source is not None else "") or source_name
            summary = strip_html(item.findtext("description"))
            candidates.append({
                "title": title,
                "link": link,
                "published": published,
                "source": source_text,
                "summary": summary,
                "provider": source_name,
            })
        self.record_provider_diagnostic("feedCandidateCount", len(candidates))
        if not self.provider_has_time():
            return evidence
        candidates.sort(key=lambda candidate: self.feed_candidate_rank_key(target, candidate), reverse=True)
        for index, candidate in enumerate(candidates):
            if not self.provider_has_time():
                break
            link = str(candidate.get("link") or "")
            if self.google_news_article_link(link) and (
                not self.google_original_url_resolution_enabled()
                or not self.google_original_url_budget_available()
            ):
                self.record_provider_diagnostic(
                    "googleOriginalUrlDeferredCandidateCount",
                    len(candidates) - index,
                )
                if not evidence:
                    if not int(self.current_provider_diagnostics().get("candidateCount") or 0):
                        self.record_provider_diagnostic("candidateCount")
                    self.record_provider_diagnostic("googleOriginalUrlBudgetRejectedCount")
                break
            item_evidence = self.news_evidence_within_budget(
                target,
                source_name,
                str(candidate.get("source") or source_name),
                str(candidate.get("title") or ""),
                str(candidate.get("summary") or ""),
                link,
                candidate.get("published"),
                {
                    "provider": source_name,
                    "locale": locale,
                    "query": query,
                    "feedUrl": url,
                },
            )
            if not item_evidence:
                continue
            evidence.append(item_evidence)
            if len(evidence) >= self.per_symbol_limit():
                break
        return evidence

    def fetch_gdelt(self, target: NewsCollectionTarget) -> List[ResearchEvidence]:
        symbol = target.normalized_symbol()
        query = target.search_query()
        params = {
            "query": query,
            "mode": "ArtList",
            "format": "json",
            "maxrecords": str(min(50, max(5, self.per_symbol_limit() * 2))),
            "sort": "HybridRel",
            "timespan": str(self.lookback_minutes()) + "m",
        }
        url = "https://api.gdeltproject.org/api/v2/doc/doc?" + urllib.parse.urlencode(params)
        payload = self.fetch_json(url, {"Accept": "application/json", "User-Agent": "DigitalTwin/1.0"})
        articles = payload.get("articles") if isinstance(payload, dict) and isinstance(payload.get("articles"), list) else []
        evidence: List[ResearchEvidence] = []
        for article in articles:
            if not self.provider_has_time():
                break
            if not isinstance(article, dict):
                continue
            title = str(article.get("title") or "").strip()
            link = str(article.get("url") or "").strip()
            published = article.get("seendate") or ""
            if not title or not link or not within_lookback(published, self.lookback_minutes(), self.now_provider()):
                continue
            source = str(article.get("domain") or "GDELT News").strip()
            item_evidence = self.news_evidence_within_budget(
                target,
                "GDELT",
                source,
                title,
                title,
                link,
                published,
                {
                    "provider": "GDELT",
                    "sourceCountry": str(article.get("sourceCountry") or "").strip(),
                    "language": str(article.get("language") or "").strip(),
                    "query": query,
                },
            )
            if not item_evidence:
                continue
            evidence.append(item_evidence)
            if len(evidence) >= self.per_symbol_limit():
                break
        return evidence
