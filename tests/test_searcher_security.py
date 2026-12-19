"""Offline unit tests for download safety checks in searcher.py and temp-PDF headers."""

import asyncio
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

import app as app_mod
import searcher

MINIMAL_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
    b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n"
    b"trailer << /Root 1 0 R >>\n%%EOF\n"
)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.nirfindia.org/nirfpdfcdn/2025/pdf/Engineering/IR-E-U-0456.pdf", True),
        ("https://nirfindia.org/sample.pdf", True),
        ("https://www.iitm.ac.in/nirf-2025.pdf", True),
        ("https://college.edu.in/files/dcs.pdf", True),
        ("https://education.gov.in/report.pdf", True),
        ("https://portal.nic.in/data.pdf", True),
        ("https://random-blog.com/nirf.pdf", False),
        ("https://nirfindia.org.evil.com/nirf.pdf", False),
        ("https://notac.in/nirf.pdf", False),
        ("Manual Upload", False),
        (None, False),
    ],
)
def test_is_official_domain(url, expected):
    assert searcher.is_official_domain(url) is expected


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://localhost/nirf.pdf",
        "http://sub.localhost/nirf.pdf",
        "http://127.0.0.1/nirf.pdf",
        "http://10.0.0.5/nirf.pdf",
        "http://192.168.1.10/nirf.pdf",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/nirf.pdf",
    ],
)
def test_assert_public_url_blocks_non_public_targets(url):
    with pytest.raises(ValueError):
        searcher.assert_public_url(url)


def test_assert_public_url_allows_public_ip_literal():
    assert searcher.assert_public_url("https://8.8.8.8/nirf.pdf") == "https://8.8.8.8/nirf.pdf"


@pytest.mark.parametrize(
    "data,expected",
    [
        (b"%PDF-1.4\n<< /Type /Catalog /OpenAction << /S /JavaScript /JS (alert) >> >>", "/JavaScript"),
        (b"%PDF-1.4\n<< /JS (app.alert(1)) >>", "/JS"),
        (b"%PDF-1.4\n<< /S /Launch /F (cmd.exe) >>", "/Launch"),
        (b"%PDF-1.4\n<< /Subtype /EmbeddedFile >>", "/EmbeddedFile"),
        (b"%PDF-1.4\n<< /Title (JSON /JSX Report) >>", None),
        (MINIMAL_PDF, None),
    ],
)
def test_find_active_pdf_content(data, expected):
    assert searcher.find_active_pdf_content(data) == expected


def test_save_uploaded_pdf_rejects_active_content(tmp_path: Path):
    sid = "11111111-1111-1111-1111-111111111111"
    bad_pdf = MINIMAL_PDF + b"\n/JavaScript (alert(1))\n"
    with pytest.raises(ValueError, match="active-content marker"):
        searcher.save_uploaded_pdf(bad_pdf, sid, base_dir=tmp_path)
    assert not (tmp_path / sid / "upload.pdf").exists()


def test_stream_download_blocks_redirect_to_private_ip(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret.pdf"})

    dest = tmp_path / "cand_0.pdf"

    async def _run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=False,
        ) as client:
            return await searcher._stream_download(client, "https://8.8.8.8/start.pdf", dest)

    res = asyncio.run(_run())
    assert res["ok"] is False
    assert "non-public" in res["error"].lower()
    assert not dest.exists()


def test_stream_download_blocks_active_content_pdf(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=MINIMAL_PDF + b"/Launch /F (evil)")

    dest = tmp_path / "cand_0.pdf"

    async def _run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=False,
        ) as client:
            return await searcher._stream_download(client, "https://8.8.8.8/bad.pdf", dest)

    res = asyncio.run(_run())
    assert res["ok"] is False
    assert "active-content marker" in res["error"].lower()
    assert not dest.exists()


def test_temp_pdf_endpoint_sets_security_headers(tmp_path: Path):
    sid = "22222222-2222-2222-2222-222222222222"
    pdf_path = searcher.save_uploaded_pdf(MINIMAL_PDF, sid, base_dir=tmp_path)
    with patch.object(
        app_mod,
        "resolve_temp_pdf_path",
        lambda s, f: searcher.resolve_temp_pdf_path(s, f, base_dir=tmp_path),
    ):
        with TestClient(app_mod.app) as client:
            resp = client.get(f"/temp-pdf/{sid}/{pdf_path.name}")
            assert resp.status_code == 200
            assert resp.headers["x-content-type-options"] == "nosniff"
            assert resp.headers["cache-control"] == "no-store"
            assert "inline" in resp.headers["content-disposition"]
