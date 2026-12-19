"""Live 3-tier ddgs search, streaming httpx PDF downloads, and session metadata storage."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import shutil
import socket
import ssl
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from ddgs import DDGS

TEMP_PDF_DIR = Path(__file__).resolve().parent / "temp_pdfs"
MAX_DOWNLOAD_BYTES = 35 * 1024 * 1024  # 35 MB
MAX_CANDIDATES = 5
MAX_REDIRECTS = 5
DOWNLOAD_TIMEOUT = 15.0
DEFAULT_MAX_AGE_SECONDS = 2 * 60 * 60  # 2 hours

OFFICIAL_DOMAINS: tuple[str, ...] = ("nirfindia.org",)
OFFICIAL_DOMAIN_SUFFIXES: tuple[str, ...] = (".gov.in", ".nic.in", ".ac.in", ".edu.in")
REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
# Best-effort heuristic for active PDF actions (matches PDF name delimiters, avoids /JSON etc.).
ACTIVE_PDF_CONTENT_RE = re.compile(
    rb"/(?:JavaScript|JS|Launch|EmbeddedFile)(?=[\s/<>()\[\]\x00]|$)"
)

ALLOWED_FILENAME_RE = re.compile(r"^(cand_\d+|upload)\.pdf$")
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )
}


def validate_session_id(session_id: str) -> str:
    """Validate that session_id is a strict UUID string to prevent path traversal."""
    parsed = uuid.UUID(str(session_id))
    return str(parsed)


def get_session_dir(session_id: str, base_dir: Path = TEMP_PDF_DIR) -> Path:
    """Return the validated directory path for a session under temp_pdfs/."""
    safe_id = validate_session_id(session_id)
    base_resolved = base_dir.resolve()
    target = (base_resolved / safe_id).resolve()
    if target.parent != base_resolved:
        raise ValueError("Invalid session path.")
    return target


def resolve_temp_pdf_path(
    session_id: str,
    filename: str,
    base_dir: Path = TEMP_PDF_DIR,
) -> Path:
    """Validate session_id and filename and return a safe absolute PDF path."""
    if not ALLOWED_FILENAME_RE.fullmatch(filename or ""):
        raise ValueError("Invalid filename.")
    session_dir = get_session_dir(session_id, base_dir=base_dir)
    base_resolved = base_dir.resolve()
    resolved = (session_dir / filename).resolve()
    if resolved.parent.parent != base_resolved:
        raise ValueError("Path escapes temp_pdfs directory.")
    return resolved


def validate_pdf_url(url: str) -> str:
    """Validate that a user-supplied URL uses http or https."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only valid http:// or https:// PDF URLs are supported.")
    return cleaned


def is_valid_pdf_header(data: bytes) -> bool:
    """Strictly check for the %PDF- magic header within the first 1024 bytes."""
    return b"%PDF-" in data[:1024]


def is_official_domain(url: str | None) -> bool:
    """Return True if url belongs to nirfindia.org or an Indian .gov/.nic/.ac/.edu.in domain."""
    if not url or url == "Manual Upload":
        return False
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if not host:
        return False
    if any(host == dom or host.endswith(f".{dom}") for dom in OFFICIAL_DOMAINS):
        return True
    return any(host.endswith(suffix) for suffix in OFFICIAL_DOMAIN_SUFFIXES)


def _is_public_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def assert_public_url(url: str) -> str:
    """Validate http/https scheme and block localhost, private, link-local, or reserved IPs."""
    cleaned = validate_pdf_url(url)
    parsed = urlparse(cleaned)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        raise ValueError("URL is missing a hostname.")
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise ValueError(f"Blocked non-public host '{hostname}'.")

    # Handle IP literals directly without DNS lookup.
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if not _is_public_ip(literal_ip):
            raise ValueError(f"Blocked non-public IP address '{hostname}'.")
        return cleaned

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    for info in infos:
        ip_str = info[4][0]
        addr = ipaddress.ip_address(ip_str)
        if not _is_public_ip(addr):
            raise ValueError(f"Blocked non-public IP address ({ip_str}) resolved for '{hostname}'.")
    return cleaned


def find_active_pdf_content(data: bytes) -> str | None:
    """Best-effort scan for active-content PDF markers (not a full antivirus scan)."""
    match = ACTIVE_PDF_CONTENT_RE.search(data)
    return match.group(0).decode("ascii", errors="ignore") if match else None


def _url_priority(url: str) -> tuple[int, int]:
    lower = url.lower()
    is_pdf_ext = 0 if urlparse(lower).path.endswith(".pdf") else 1
    has_nirf = 0 if "nirf" in lower else 1
    return (is_pdf_ext, has_nirf)


def build_queries(
    college_name: str,
    state: str | None,
    category: str,
    year: int | str,
) -> list[str]:
    """Build 3-tier search queries (targeted quoted, unquoted, and site:nirfindia.org)."""
    name = (college_name or "").strip()
    state_part = f' "{state.strip()}"' if (state and state.strip()) else ""
    cat = (category or "").strip()
    yr = str(year).strip()

    primary = f'"{name}"{state_part} "Submitted Institute Data for NIRF" "{yr}" filetype:pdf'
    fallback_1 = f"{name} NIRF {cat} {yr} filetype:pdf"
    fallback_2 = f"{name} NIRF {cat} {yr} site:nirfindia.org"
    return [primary, fallback_1, fallback_2]


def _is_pdf_candidate(url: str, title: str = "") -> bool:
    lower_url = url.lower()
    lower_title = title.lower()
    return (
        urlparse(lower_url).path.endswith(".pdf")
        or ".pdf?" in lower_url
        or "nirf" in lower_url
        or "nirf" in lower_title
    )


def search_pdf_candidates(
    college_name: str,
    state: str | None,
    category: str,
    year: int | str,
    max_results: int = 8,
) -> dict[str, Any]:
    """Execute live ddgs searches with 3-tier fallback and deduplicated URL prioritization."""
    queries = build_queries(college_name, state, category, year)
    queries_run: list[str] = []
    warnings: list[str] = []
    seen: set[str] = set()
    urls: list[str] = []
    error: str | None = None

    for idx, query in enumerate(queries):
        if idx > 0:
            pdf_like_count = sum(1 for u in urls if urlparse(u.lower()).path.endswith(".pdf"))
            if pdf_like_count >= 2:
                break

        queries_run.append(query)
        try:
            with DDGS() as ddgs:
                results = list(ddgs.text(query, max_results=max_results) or [])
        except Exception as exc:
            error_msg = str(exc)
            warnings.append(f"Search query {idx + 1} failed: {error_msg}")
            error = error_msg
            continue

        for item in results:
            href = (item.get("href") or item.get("url") or "").strip()
            title = (item.get("title") or "").strip()
            if not href or href in seen:
                continue
            try:
                href = validate_pdf_url(href)
            except ValueError:
                continue
            if not _is_pdf_candidate(href, title):
                continue
            seen.add(href)
            urls.append(href)

    urls.sort(key=_url_priority)

    if urls:
        # Partial search issues shouldn't block showing valid URLs found by other tiers.
        error = None
    elif not error:
        warnings.append(
            "Live web search returned no likely NIRF PDF links. "
            "Try uploading the PDF directly or pasting its URL."
        )

    return {
        "urls": urls,
        "queries_run": queries_run,
        "warnings": warnings,
        "error": error,
    }


def _describe_download_error(url: str, exc: Exception) -> str:
    msg = str(exc)
    if (
        isinstance(exc, ssl.SSLError)
        or "CERTIFICATE_VERIFY_FAILED" in msg
        or "SSL" in msg.upper()
        or "TLS" in msg.upper()
    ):
        return (
            f"TLS certificate error downloading {url} (common on some .ac.in/.edu.in servers). "
            "Please download the PDF in your browser and use Manual PDF Upload."
        )
    if isinstance(exc, httpx.TimeoutException):
        return f"Timed out downloading {url}."
    return f"Failed to download {url}: {msg}"


async def _stream_download(
    client: httpx.AsyncClient,
    url: str,
    dest_path: Path,
) -> dict[str, Any]:
    """Stream a remote URL safely: public-IP hop checks, 35 MB cap, %PDF- header, active scan."""
    current_url = url
    total_bytes = 0
    header_buf = bytearray()
    header_checked = False

    try:
        for hop in range(MAX_REDIRECTS + 1):
            current_url = await asyncio.to_thread(assert_public_url, current_url)
            async with client.stream("GET", current_url, headers=REQUEST_HEADERS) as response:
                if response.status_code in REDIRECT_STATUS_CODES:
                    location = (response.headers.get("location") or "").strip()
                    if not location:
                        raise ValueError("Redirect response missing Location header.")
                    if hop == MAX_REDIRECTS:
                        raise ValueError(f"Too many redirects (limit {MAX_REDIRECTS}).")
                    current_url = urljoin(current_url, location)
                    continue

                response.raise_for_status()
                content_length = response.headers.get("content-length")
                if content_length and content_length.isdigit() and int(content_length) > MAX_DOWNLOAD_BYTES:
                    return {"ok": False, "url": current_url, "error": f"Skipped {current_url}: exceeds 35 MB limit."}

                dest_path.parent.mkdir(parents=True, exist_ok=True)
                with dest_path.open("wb") as fh:
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        total_bytes += len(chunk)
                        if total_bytes > MAX_DOWNLOAD_BYTES:
                            raise ValueError("Exceeded 35 MB download limit.")
                        if len(header_buf) < 1024:
                            needed = 1024 - len(header_buf)
                            header_buf.extend(chunk[:needed])
                        if not header_checked and len(header_buf) >= 1024:
                            header_checked = True
                            if not is_valid_pdf_header(bytes(header_buf)):
                                raise ValueError("Response does not start with %PDF- magic bytes.")
                        fh.write(chunk)
                break

        if not header_checked and not is_valid_pdf_header(bytes(header_buf)):
            raise ValueError("Downloaded file is not a valid PDF (missing %PDF- header).")

        marker = find_active_pdf_content(dest_path.read_bytes())
        if marker:
            raise ValueError(
                f"Blocked PDF containing active-content marker ({marker}). "
                "NIRF data PDFs normally do not use scripts or embedded files."
            )

        return {
            "ok": True,
            "url": current_url,
            "filename": dest_path.name,
            "path": dest_path,
            "size_bytes": total_bytes,
        }
    except Exception as exc:
        if dest_path.exists():
            dest_path.unlink(missing_ok=True)
        return {"ok": False, "url": current_url, "error": _describe_download_error(current_url, exc)}


async def download_candidates(
    urls: list[str],
    session_id: str,
    max_candidates: int = MAX_CANDIDATES,
    base_dir: Path = TEMP_PDF_DIR,
) -> dict[str, Any]:
    """Download up to max_candidates candidate PDFs concurrently into temp_pdfs/{session_id}/."""
    session_dir = get_session_dir(session_id, base_dir=base_dir)
    session_dir.mkdir(parents=True, exist_ok=True)

    target_urls = urls[: max_candidates * 2]  # Inspect extra links if top links fail or aren't PDFs
    downloaded: list[dict[str, Any]] = []
    warnings: list[str] = []

    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=DOWNLOAD_TIMEOUT,
        verify=True,
    ) as client:
        tasks = [
            _stream_download(client, url, session_dir / f"cand_{idx}.pdf")
            for idx, url in enumerate(target_urls)
        ]
        results = await asyncio.gather(*tasks)

    for res in results:
        if res["ok"] and len(downloaded) < max_candidates:
            downloaded.append(res)
        elif res["ok"]:
            # Extra valid download beyond cap: remove file cleanly.
            Path(res["path"]).unlink(missing_ok=True)
        else:
            warnings.append(res["error"])

    return {"downloaded": downloaded, "warnings": warnings}


async def download_single_pdf(
    url: str,
    session_id: str,
    base_dir: Path = TEMP_PDF_DIR,
) -> dict[str, Any]:
    """Validate and download a single direct PDF URL into temp_pdfs/{session_id}/upload.pdf."""
    safe_url = validate_pdf_url(url)
    session_dir = get_session_dir(session_id, base_dir=base_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    dest = session_dir / "upload.pdf"

    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=DOWNLOAD_TIMEOUT,
        verify=True,
    ) as client:
        return await _stream_download(client, safe_url, dest)


def save_uploaded_pdf(
    data: bytes,
    session_id: str,
    base_dir: Path = TEMP_PDF_DIR,
) -> Path:
    """Validate uploaded bytes (size cap, strict %PDF- header, active-content scan) and save."""
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise ValueError("Uploaded PDF exceeds the 35 MB limit.")
    if not is_valid_pdf_header(data):
        raise ValueError("Uploaded file is not a valid PDF (missing %PDF- magic header).")
    marker = find_active_pdf_content(data)
    if marker:
        raise ValueError(
            f"Blocked PDF containing active-content marker ({marker}). "
            "NIRF data PDFs normally do not use scripts or embedded files."
        )

    session_dir = get_session_dir(session_id, base_dir=base_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    dest = session_dir / "upload.pdf"
    dest.write_bytes(data)
    return dest


def write_session_metadata(
    session_id: str,
    metadata: dict[str, Any],
    base_dir: Path = TEMP_PDF_DIR,
) -> Path:
    """Persist candidate list, URLs, scores, and query context to metadata.json."""
    session_dir = get_session_dir(session_id, base_dir=base_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    payload = dict(metadata)
    payload.setdefault("created_at", datetime.now(timezone.utc).isoformat())
    meta_path = session_dir / "metadata.json"
    meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return meta_path


def read_session_metadata(
    session_id: str,
    base_dir: Path = TEMP_PDF_DIR,
) -> dict[str, Any] | None:
    """Load metadata.json for a session, or return None if missing."""
    try:
        session_dir = get_session_dir(session_id, base_dir=base_dir)
    except ValueError:
        return None
    meta_path = session_dir / "metadata.json"
    if not meta_path.is_file():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def delete_session(session_id: str, base_dir: Path = TEMP_PDF_DIR) -> None:
    """Remove a session folder under temp_pdfs/ safely."""
    try:
        session_dir = get_session_dir(session_id, base_dir=base_dir)
    except ValueError:
        return
    if session_dir.exists():
        shutil.rmtree(session_dir, ignore_errors=True)


def cleanup_old_sessions(
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    base_dir: Path = TEMP_PDF_DIR,
) -> int:
    """Delete orphaned session folders older than max_age_seconds. Returns count removed."""
    if not base_dir.exists():
        return 0
    now = time.time()
    removed = 0
    for child in base_dir.iterdir():
        if not child.is_dir():
            continue
        try:
            age = now - child.stat().st_mtime
            if age > max_age_seconds:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed
