from unittest.mock import patch

import pytest
import requests

from api import settings
from api.utils.ogc_process_util import get_cwl_from_link


URL = "http://127.0.0.1:59999/workflow.cwl"


@pytest.fixture
def get():
    with patch("api.utils.ogc_process_util.requests.get") as mock_get:
        yield mock_get


@pytest.mark.parametrize("code", [404, 503])
def test_http_error_includes_response_status(get, code):
    response = requests.Response()
    response.status_code = code
    response.url = URL
    get.return_value = response

    with pytest.raises(ValueError, match=rf"HTTP {code}:"):
        get_cwl_from_link(URL)


def test_http_error_without_response(get):
    get.side_effect = requests.HTTPError("missing response")
    with pytest.raises(ValueError, match="HTTP Unknown: missing response"):
        get_cwl_from_link(URL)


def test_connection_error(get):
    get.side_effect = requests.ConnectionError("connection refused")
    with pytest.raises(ValueError, match=r"provided href\. connection refused"):
        get_cwl_from_link(URL)


def test_download_uses_configured_timeout(get, monkeypatch):
    monkeypatch.setattr(settings, "REQUESTS_TIMEOUT_SECONDS", 17)
    response = requests.Response()
    response.status_code = 200
    response._content = b"cwlVersion: v1.2"
    get.return_value = response

    assert get_cwl_from_link(URL) == "cwlVersion: v1.2"
    get.assert_called_once_with(URL, timeout=17)
