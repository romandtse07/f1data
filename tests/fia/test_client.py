import pytest
import requests

from f1data.fia import client
from f1data.fia.client import FiaRefusedError, download_pdf, get, get_page

URL = "https://www.fia.com/system/files/decision-document/doc.pdf"


def _response(status: int, body: bytes = b"", **headers) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp.url = URL
    resp.reason = "Reason"
    resp.headers.update(headers)
    resp._content = body
    resp._content_consumed = True
    return resp


@pytest.fixture
def answer(monkeypatch):
    """Answer every request with the response handed to it, without the network or the pace."""
    def set_answer(resp):
        monkeypatch.setattr(client._session, "get", lambda *args, **kwargs: resp)
    monkeypatch.setattr(client._limiter, "acquire", lambda: None)
    return set_answer


@pytest.mark.parametrize("status, headers, reason", [
    (403, {}, ""),
    (429, {}, ""),
    (500, {}, ""),
    (503, {}, ""),
    (400, {}, ""),
    (301, {"Location": "https://www.fia.com/"}, "redirected to 'https://www.fia.com/'"),
    (302, {"Location": "/user/login"}, "redirected to '/user/login'"),
])
def test_anything_but_2xx_or_gone_is_a_refusal(answer, status, headers, reason):
    answer(_response(status, **headers))
    with pytest.raises(FiaRefusedError) as e:
        get(URL)
    assert (e.value.url, e.value.status, e.value.reason) == (URL, status, reason)


@pytest.mark.parametrize("status", [404, 410])
def test_gone_is_a_plain_error(answer, status):
    answer(_response(status))
    with pytest.raises(requests.HTTPError):
        get(URL)


def test_get_page_wants_html(answer):
    answer(_response(200, b"<html></html>", **{"Content-Type": "text/html; charset=utf-8"}))
    assert get_page(URL) == "<html></html>"
    answer(_response(200, b"{}", **{"Content-Type": "application/json"}))
    with pytest.raises(FiaRefusedError, match="sent application/json, not HTML"):
        get_page(URL)


def test_download_pdf_wants_a_pdf(answer, tmp_path):
    answer(_response(200, b"%PDF-1.7 ..."))
    assert download_pdf(URL, tmp_path / "a" / "doc.pdf").read_bytes() == b"%PDF-1.7 ..."
    answer(_response(200, b"<html>Access denied</html>"))
    with pytest.raises(FiaRefusedError, match="not a PDF") as e:
        download_pdf(URL, tmp_path / "b" / "doc.pdf")
    assert e.value.status == 200
