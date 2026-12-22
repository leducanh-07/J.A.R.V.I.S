"""
J.A.R.V.I.S. 2.0 Live Online Research & Webpage Reader Tool
Combines DuckDuckGo HTML/Lite web results, Google News RSS (live timestamps),
and Wikipedia/DDG Instant Answer APIs, plus clean webpage text extraction.
"""
import re
import html
import logging
import urllib.parse
import xml.etree.ElementTree as ET
from typing import List, Dict
import httpx

from jarvis.schemas.search import WebSearchSchema, WebFetchSchema
from jarvis.core.tool_registry import registry

logger = logging.getLogger("jarvis.tools.search")

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9,vi;q=0.8"}

ANTI_BOT_MARKERS = ("captcha", "verify you are human", "cloudflare", "cf-turnstile", "enable javascript and cookies")


def _strip_html(text: str) -> str:
    """Removes scripts/styles/HTML tags and normalizes whitespace."""
    cleaned = re.sub(r"(?is)<(script|style|noscript|svg|header|footer|nav)\b[^>]*>.*?</\1>", " ", text)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    return " ".join(cleaned.split()).strip()


def _has_vietnamese(text: str) -> bool:
    return bool(re.search(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", text.lower()))


async def _search_duckduckgo_html(client: httpx.AsyncClient, query: str, max_results: int) -> List[Dict[str, str]]:
    """Queries DuckDuckGo HTML search endpoint for live web titles, snippets, and URLs."""
    results: List[Dict[str, str]] = []
    try:
        resp = await client.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query, "kl": "vn-vi" if _has_vietnamese(query) else "wt-wt"},
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return results
        body = resp.text
        if any(m in body.lower() for m in ANTI_BOT_MARKERS):
            return results

        # Extract result blocks cleanly
        blocks = re.findall(
            r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?'
            r'(?:<a[^>]*class="result__snippet"[^>]*>(.*?)</a>|<div[^>]*class="result__snippet"[^>]*>(.*?)</div>)',
            body,
            flags=re.S | re.I,
        )
        for raw_url, raw_title, snip_a, snip_b in blocks:
            title = _strip_html(raw_title)
            snippet = _strip_html(snip_a or snip_b)
            url = html.unescape(raw_url)
            if "uddg=" in url:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                url = qs.get("uddg", [url])[0]
            if title and snippet:
                results.append({"title": title, "snippet": snippet, "url": url, "source": "Web"})
            if len(results) >= max_results:
                break
    except Exception as e:
        logger.debug(f"DuckDuckGo HTML search note: {e}")
    return results


async def _search_google_news_rss(client: httpx.AsyncClient, query: str, max_results: int) -> List[Dict[str, str]]:
    """Fetches real-time timestamped news articles via Google News RSS feed."""
    results: List[Dict[str, str]] = []
    try:
        is_vi = _has_vietnamese(query)
        params = {
            "q": query,
            "hl": "vi" if is_vi else "en-US",
            "gl": "VN" if is_vi else "US",
            "ceid": "VN:vi" if is_vi else "US:en",
        }
        resp = await client.get("https://news.google.com/rss/search", params=params, follow_redirects=True)
        if resp.status_code != 200 or "<item>" not in resp.text:
            return results

        root = ET.fromstring(resp.text)
        for item in root.findall(".//item")[:max_results]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip()
            desc = _strip_html(item.findtext("description") or "")
            if title:
                snippet = f"[{pub_date}] {desc}" if pub_date else desc
                results.append({"title": title, "snippet": snippet or title, "url": link, "source": "News"})
    except Exception as e:
        logger.debug(f"Google News RSS note: {e}")
    return results


async def _search_wikipedia_and_ddg(client: httpx.AsyncClient, query: str, max_results: int) -> List[Dict[str, str]]:
    """Fallback encyclopedic search using DuckDuckGo Instant Answer and Wikipedia API."""
    results: List[Dict[str, str]] = []
    try:
        ddg_res = await client.get(
            "https://api.duckduckgo.com/",
            params={"q": query, "format": "json", "no_html": 1, "skip_disambig": 1},
        )
        if ddg_res.status_code in (200, 202):
            data = ddg_res.json()
            abstract = (data.get("AbstractText") or "").strip()
            heading = (data.get("Heading") or query).strip()
            abstract_url = (data.get("AbstractURL") or "").strip()
            if abstract:
                results.append({"title": heading, "snippet": abstract, "url": abstract_url, "source": "DDG"})
    except Exception as e:
        logger.debug(f"DDG Instant Answer note: {e}")

    if len(results) < max_results:
        wiki_lang = "vi" if _has_vietnamese(query) else "en"
        try:
            wiki_res = await client.get(
                f"https://{wiki_lang}.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": query, "format": "json", "utf8": 1},
            )
            if wiki_res.status_code == 200:
                for item in wiki_res.json().get("query", {}).get("search", []):
                    title = item.get("title", "")
                    snippet = _strip_html(item.get("snippet", ""))
                    if snippet:
                        page_url = f"https://{wiki_lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
                        results.append({"title": title, "snippet": snippet, "url": page_url, "source": "Wikipedia"})
                    if len(results) >= max_results:
                        break
        except Exception as e:
            logger.debug(f"Wikipedia search note: {e}")
    return results


async def _search_duckduckgo_lite(client: httpx.AsyncClient, query: str, max_results: int) -> List[Dict[str, str]]:
    """Fallback lightweight search via DuckDuckGo Lite when HTML endpoint throttles with 202."""
    results: List[Dict[str, str]] = []
    try:
        resp = await client.post(
            "https://lite.duckduckgo.com/lite/",
            data={"q": query, "kl": "vn-vi" if _has_vietnamese(query) else "wt-wt"},
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return results
        body = resp.text
        if any(m in body.lower() for m in ANTI_BOT_MARKERS):
            return results

        links = re.findall(r"<a[^>]*class=['\"]result-link['\"][^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", body, flags=re.S | re.I)
        snips = re.findall(r"<td[^>]*class=['\"]result-snippet['\"][^>]*>(.*?)</td>", body, flags=re.S | re.I)
        for idx, (raw_url, raw_title) in enumerate(links[:max_results]):
            title = _strip_html(raw_title)
            snippet = _strip_html(snips[idx]) if idx < len(snips) else title
            url = html.unescape(raw_url)
            if "uddg=" in url:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                url = qs.get("uddg", [url])[0]
            if title:
                results.append({"title": title, "snippet": snippet, "url": url, "source": "Web"})
    except Exception as e:
        logger.debug(f"DuckDuckGo Lite search note: {e}")
    return results


async def search_online_knowledge(query: str, max_results: int = 4) -> List[Dict[str, str]]:
    """Retrieves live web results, fresh news headlines (when relevant), and encyclopedic facts."""
    clean_q = query.strip()
    results: List[Dict[str, str]] = []
    seen_titles = set()

    def _extend_unique(items: List[Dict[str, str]]):
        for it in items:
            norm = it.get("title", "").lower().strip()
            if norm and norm not in seen_titles:
                seen_titles.add(norm)
                results.append(it)

    async with httpx.AsyncClient(timeout=7.0, headers=HEADERS) as client:
        ddg_html = await _search_duckduckgo_html(client, clean_q, max_results)
        _extend_unique(ddg_html)

        if len(results) < max_results:
            ddg_lite = await _search_duckduckgo_lite(client, clean_q, max_results - len(results))
            _extend_unique(ddg_lite)

        if len(results) < max_results:
            wiki_items = await _search_wikipedia_and_ddg(client, clean_q, max_results - len(results))
            _extend_unique(wiki_items)

        # Only query Google News RSS on explicit whole-word news/current-event queries (never match 'today' inside 'hdtoday')
        is_news_query = bool(re.search(
            r"\b(news|latest|today|price|weather|stock|market|release\s+date|tin\s+tức|mới\s+nhất|hôm\s+nay|giá|tỷ\s+giá|thời\s+tiết|chứng\s+khoán)\b",
            clean_q.lower(),
        ))
        if is_news_query and len(results) < max_results:
            news_items = await _search_google_news_rss(client, clean_q, max_results - len(results))
            _extend_unique(news_items)

    return results[:max_results]


@registry.register(name="web_search", schema_cls=WebSearchSchema)
async def handle_web_search(params: WebSearchSchema) -> str:
    """Executes live web search and returns concise snippets with URLs for synthesis."""
    query = params.query.strip()
    max_results = params.max_results
    logger.info(f"Conducting live web research: '{query}' (limit: {max_results})")

    results = await search_online_knowledge(query, max_results=max_results)
    if not results:
        return f"No live web results were retrieved for '{query}', sir."

    output_lines = [f"Live web search results for '{query}':"]
    for idx, r in enumerate(results, 1):
        raw_url = r.get("url") or ""
        url_part = f" | URL: {raw_url}" if raw_url else ""
        output_lines.append(f"{idx}. [{r.get('source', 'Web')}] {r['title']}: {r['snippet']}{url_part}")

    return "\n".join(output_lines)


@registry.register(name="fetch_webpage", schema_cls=WebFetchSchema)
async def handle_web_fetch(params: WebFetchSchema) -> str:
    """Fetches and extracts readable text from an HTTP/HTTPS webpage URL."""
    url = params.url.strip()
    if not url.startswith(("http://", "https://")):
        return f"Invalid URL '{url}'. Only http:// and https:// URLs are supported, sir."

    logger.info(f"Fetching webpage content: {url}")
    try:
        async with httpx.AsyncClient(timeout=8.0, headers=HEADERS, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code in (401, 403, 429):
                return f"Access blocked by remote host (HTTP {resp.status_code}) for {url}, sir."
            if resp.status_code != 200:
                return f"Failed to retrieve {url} (HTTP {resp.status_code}), sir."

            content_type = resp.headers.get("content-type", "").lower()
            if "text/html" not in content_type and "text/plain" not in content_type and "application/json" not in content_type:
                return f"Unsupported content type '{content_type}' at {url}, sir."

            raw_text = resp.text
            if any(marker in raw_text.lower() for marker in ANTI_BOT_MARKERS):
                return f"The site at {url} requires human anti-bot/CAPTCHA verification and cannot be read automatically, sir."

            clean_text = _strip_html(raw_text) if "html" in content_type else " ".join(raw_text.split())
            if not clean_text:
                return f"No readable text content found at {url}, sir."
            return f"Extracted content from {url}:\n{clean_text[:params.max_chars]}"
    except Exception as e:
        return f"Could not fetch {url}: {e}"
