from __future__ import annotations

import pytest

from omni_bi.net.egress import EgressError, validate_public_url
from omni_bi.net.search import minimize_query
from tests.helpers import fake_fetcher, html_page


def public(_: str) -> list[str]:
    return ["93.184.216.34"]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/",
        "http://172.16.3.4/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://localhost:8000/",
        "http://0.0.0.0/",
        "file:///etc/passwd",
        "ftp://example.com/",
        "http://user:pass@example.com/",
    ],
)
def test_non_public_destinations_rejected(url: str) -> None:
    with pytest.raises(EgressError):
        validate_public_url(url, public)


def test_hostname_resolving_to_private_is_rejected() -> None:
    with pytest.raises(EgressError):
        validate_public_url("http://intranet.example.com/", lambda _: ["10.1.2.3"])


def test_public_hostname_allowed() -> None:
    assert validate_public_url("https://example.com/a", public).host == "example.com"


async def test_redirect_to_private_address_is_blocked() -> None:
    requested: list[str] = []
    fetcher = fake_fetcher(
        {"https://news.example.com/r": (302, {"location": "http://169.254.169.254/latest"}, b"")},
        requested=requested,
    )
    with pytest.raises(EgressError):
        await fetcher.fetch("https://news.example.com/r")
    assert requested == ["https://news.example.com/r"]


async def test_redirect_to_public_is_followed() -> None:
    fetcher = fake_fetcher(
        {
            "https://news.example.com/r": (301, {"location": "/final"}, b""),
            "https://news.example.com/final": (
                200,
                {"content-type": "text/html"},
                html_page("Hi", "body"),
            ),
        }
    )
    result = await fetcher.fetch("https://news.example.com/r")
    assert result.url == "https://news.example.com/final" and result.redirects


async def test_response_size_is_capped() -> None:
    fetcher = fake_fetcher({"https://news.example.com/big": (200, {}, b"x" * 5000)})
    fetcher.max_bytes = 1000
    with pytest.raises(EgressError):
        await fetcher.fetch("https://news.example.com/big")


def test_minimize_query_strips_private_material() -> None:
    result = minimize_query(
        "acme logistics strike sample_sales revenue jane@corp.com 4111111111111111 "
        "https://intranet/x key ABCDEF1234567890ABCDEF12",
        private_terms={"sample_sales"},
    )
    assert result.query == "acme logistics strike revenue key"
    assert {"email", "long number", "url", "workspace identifier", "secret-like token"} <= set(
        result.removed
    )


def test_minimize_query_skips_when_nothing_public_remains() -> None:
    assert minimize_query("sample_sales 123456789", private_terms={"sample_sales"}).query is None
