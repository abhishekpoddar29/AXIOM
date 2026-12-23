"""Read text and links from public HTML, plain text, and PDF documents."""

from __future__ import annotations

import asyncio
import io
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import urljoin

import aiohttp
from fastmcp.exceptions import ToolError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from axiom.edgar import edgar_host, edgar_user_agent
from axiom.web_http import (
    HTTP_TIMEOUT,
    RESULT_BUDGET,
    json_size,
    public_socket,
    public_url,
    read_prefix,
    text_prefix,
)

_CONTENT_TYPES = {"text/html", "application/xhtml+xml", "text/plain", "application/pdf"}
_BODY_LIMIT = 1_024 * 1_024
_PDF_BODY_LIMIT = 8 * 1_024 * 1_024
_PDF_MAX_PAGES = 40
_IGNORED = {"script", "style", "noscript", "template", "svg"}
_BLOCKS = {
    "address",
    "article",
    "blockquote",
    "br",
    "div",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "p",
    "pre",
    "section",
    "td",
    "th",
    "tr",
}


class _PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.title: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._ignored: list[str] = []
        self._in_head = False
        self._in_title = False
        self._href: str | None = None
        self._label: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag in _IGNORED:
            self._ignored.append(tag)
        if self._ignored:
            return
        if tag == "head":
            self._in_head = True
        elif tag == "title":
            self._in_title = True
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag == "a" and not self._in_head:
            self.handle_endtag("a")
            self._href = dict(attrs).get("href")

    def handle_endtag(self, tag) -> None:
        if self._ignored:
            if tag == self._ignored[-1]:
                self._ignored.pop()
            return
        if tag in {"head", "body"}:
            self._in_head = False
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._href is not None:
            self.links.append((self._href, "".join(self._label)))
            self._href = None
            self._label.clear()
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data) -> None:
        if self._ignored:
            return
        if self._in_title:
            self.title.append(data)
        elif not self._in_head:
            self.parts.append(data)
            if self._href is not None:
                self._label.append(data)


def extract_html(html: str) -> tuple[str, str, list[tuple[str, str]]]:
    parser = _PageText()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts), "".join(parser.title), parser.links


def extract_pdf(data: bytes, *, max_pages: int = _PDF_MAX_PAGES) -> tuple[str, str, int, int]:
    """Safely extract bounded text and title from a PDF byte payload."""
    if not data.startswith(b"%PDF-"):
        raise ToolError("The response did not contain a valid PDF header.")
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise ToolError("Encrypted PDF documents are not supported.")
        total_pages = len(reader.pages)
        limit = min(total_pages, max_pages)
        meta_title = ""
        if reader.metadata and getattr(reader.metadata, "title", None):
            meta_title = str(reader.metadata.title)
        chunks: list[str] = []
        for idx in range(limit):
            extracted = (reader.pages[idx].extract_text() or "").strip()
            if extracted:
                chunks.append(f"--- Page {idx + 1} ---\n{extracted}")
        return "\n\n".join(chunks), meta_title, total_pages, limit
    except ToolError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise ToolError(f"Could not extract text from the PDF document ({type(exc).__name__}).") from None


async def _fetch_page(
    session: aiohttp.ClientSession, url: str, sec_user_agent: str
) -> tuple[str, str, bytes, str | None, bool]:
    for _ in range(4):
        if edgar_host(url) and not edgar_user_agent(sec_user_agent):
            raise ToolError(
                "Set AXIOM_SEC_USER_AGENT to your app name and a contact email for SEC EDGAR."
            )
        headers = (
            {"User-Agent": sec_user_agent}
            if edgar_host(url) and edgar_user_agent(sec_user_agent)
            else None
        )
        async with session.get(url, headers=headers, allow_redirects=False) as response:
            if response.status in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                if not location:
                    raise ToolError("The page returned a redirect without a destination.")
                try:
                    url = public_url(urljoin(str(response.url), location))
                except ValueError:
                    raise ToolError("The page returned an invalid redirect destination.") from None
                continue
            if not 200 <= response.status < 300:
                raise ToolError(f"The page returned HTTP {response.status}.")
            if response.content_type not in _CONTENT_TYPES:
                raise ToolError("This page reader supports public HTML, plain text, and PDF documents.")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ToolError("The page returned an unsupported content encoding.")
            limit = _PDF_BODY_LIMIT if response.content_type == "application/pdf" else _BODY_LIMIT
            body, body_truncated = await read_prefix(response, limit)
            return (
                public_url(str(response.url)),
                response.content_type,
                body,
                response.charset,
                body_truncated,
            )
    raise ToolError("The page exceeded the redirect limit.")


def _page_links(links: list[tuple[str, str]], base_url: str) -> list[dict]:
    result = []
    seen = {base_url}
    for href, label in links:
        try:
            url = public_url(urljoin(base_url, href.strip()))
        except (ToolError, ValueError):
            continue
        if url in seen:
            continue
        row = {"url": url, "text": text_prefix(" ".join(label.split()), 150)}
        if json_size([*result, row]) <= 1_500:
            result.append(row)
            seen.add(url)
        if len(result) == 5:
            break
    return result


async def read_public_page(url: str, offset: int, *, sec_user_agent: str = "") -> dict:
    url = public_url(url)
    try:
        async with (
            asyncio.timeout(15),
            aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(socket_factory=public_socket),
                timeout=HTTP_TIMEOUT,
                cookie_jar=aiohttp.DummyCookieJar(),
                auto_decompress=False,
                headers={
                    "Accept": "text/html,application/xhtml+xml,text/plain,application/pdf",
                    "Accept-Encoding": "identity",
                    "User-Agent": "AXIOM/0.1 (+public page reader)",
                },
            ) as session,
        ):
            final_url, mime, raw_body, charset, body_truncated = await _fetch_page(
                session, url, sec_user_agent
            )
    except TimeoutError:
        raise ToolError("The page did not respond before the deadline.") from None
    except (aiohttp.ClientError, ValueError):
        raise ToolError("The public page could not be retrieved.") from None

    title = ""
    links = []
    pdf_meta: dict[str, int] | None = None
    if mime == "application/pdf":
        if body_truncated:
            raise ToolError("The PDF document exceeded the 8 MiB download limit.")
        page, raw_title, total_pages, extracted_pages = await asyncio.to_thread(extract_pdf, raw_body)
        title = text_prefix(" ".join(raw_title.split()), 500)
        pdf_meta = {"page_count": total_pages, "pages_extracted": extracted_pages}
    else:
        try:
            page = raw_body.decode(charset or "utf-8-sig", errors="replace")
        except (LookupError, UnicodeError):
            raise ToolError("The page uses an unsupported text encoding.") from None
        if mime != "text/plain":
            page, raw_title, raw_links = extract_html(page)
            title = text_prefix(" ".join(raw_title.split()), 500)
            if offset == 0:
                links = _page_links(raw_links, final_url)

    text = "\n".join(line for raw in page.splitlines() if (line := " ".join(raw.split())))
    if not text:
        raise ToolError("The page contained no readable text in its response.")
    if offset >= len(text):
        raise ToolError("The text offset is past the end of the retrieved page.")
    result = {
        "url": final_url,
        "content_type": mime,
        "title": title,
        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "text": "",
        "links": links,
        "offset": offset,
        "next_offset": None,
        "body_truncated": body_truncated,
    }
    if pdf_meta is not None:
        result.update(pdf_meta)
    excerpt = text_prefix(text[offset : offset + 5_000], RESULT_BUDGET - json_size(result) - 16)
    result["text"] = excerpt
    end = offset + len(excerpt)
    if end < len(text):
        result["next_offset"] = end
    return result
