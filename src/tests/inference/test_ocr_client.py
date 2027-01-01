"""Exercise the PDF client without requiring Poppler or network access in CI."""

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from scripts import ocr


@pytest.fixture
def pdf(tmp_path, monkeypatch):
    source = tmp_path / "input.pdf"
    source.write_bytes(b"%PDF-")
    monkeypatch.setenv("INFERIA_API_KEY", "test-secret")

    def run(command, **options):
        assert "INFERIA_API_KEY" not in options["env"]
        assert options["timeout"] == 30 and options["check"]
        if command[0] == "pdfinfo":
            assert command[1] == source
            return subprocess.CompletedProcess(command, 0, b"Pages:     101\n")
        assert command[0] == "pdftoppm"
        assert command[2] == command[4] and command[-2] == source
        Path(command[-1]).with_suffix(".png").write_bytes(b"image")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    return source


@pytest.mark.parametrize("first,last", [(0, 1), (2, 1), (1, None), (2, 102)])
def test_invalid_selection(pdf, first, last):
    with pytest.raises(ocr.SiteError, match="100 consecutive"):
        ocr.pages(pdf, first, last)
    assert len(ocr.pages(pdf, 2, None)) == 100


@pytest.mark.parametrize(
    "error", [FileNotFoundError(), subprocess.TimeoutExpired("pdfinfo", 30)]
)
def test_poppler_failure(pdf, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(ocr.SiteError):
        ocr.pages(pdf, 1, 2)


def test_private_pages_stop_on_truncation_and_protect_output(pdf, monkeypatch, capsys):
    calls = []

    def send(client, request, **kwargs):
        assert str(request.url) == "https://example.org/inf/v1/ocr"
        assert request.headers["Authorization"] == "Bearer test-secret"
        assert json.loads(request.content) == {"model": "reader", "image": "aW1hZ2U="}
        calls.append(request)
        return httpx.Response(
            200, json={"text": "private text", "truncated": len(calls) == 2}
        )

    monkeypatch.setattr(httpx.Client, "send", send)
    output = pdf.with_suffix(".jsonl")
    args = [
        str(pdf),
        "--origin",
        "https://example.org",
        "--model",
        "reader",
        "--output",
        str(output),
        "--first",
        "2",
        "--last",
        "4",
    ]
    assert ocr.main(args) == 1
    assert output.stat().st_mode & 0o077 == 0
    assert json.loads(output.read_text()) == {"page": 2, "text": "private text"}
    err = capsys.readouterr().err
    assert "Page 3" in err and "private text" not in err and "test-secret" not in err
    with pytest.raises(SystemExit):
        ocr.main(args)
    assert len(calls) == 2


def test_hosted_ids_and_errors(pdf, monkeypatch, capsys):
    calls = []

    def send(client, request, **kwargs):
        assert request.url.path == "/api/hosted/v1/ocr"
        assert request.headers["content-type"].startswith("multipart/form-data")
        assert b"page.png" in request.read()
        calls.append(request.headers["idempotency-key"])
        return httpx.Response(409, text="secret server detail")

    monkeypatch.setattr(httpx.Client, "send", send)
    args = [
        str(pdf),
        "--model",
        "reader",
        "--output",
        str(pdf.with_suffix(".jsonl")),
        "--first",
        "101",
        "--hosted-batch",
        "batch-1",
        "--origin",
    ]
    assert ocr.main([*args, "http://example.org"]) == 1
    assert ocr.main([*args, "https://example.org"]) == 1
    assert calls == ["ocr-batch-1-101"]
    err = capsys.readouterr().err
    assert "409" in err and "secret server detail" not in err
