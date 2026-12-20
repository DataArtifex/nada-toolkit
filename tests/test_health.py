"""Unit tests for NadaServer.check_health() and is_healthy()."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import requests

from dartfx.nada.nada import NadaServer


def _mock_response(
    status_code: int = 200,
    json_data: dict | list | None = None,
    text: str = "",
    headers: dict[str, str] | None = None,
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.url = "https://microdata.example.org/index.php/api/catalog/search?ps=1"
    resp.headers = headers or {}
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


def _mock_session(side_effect: list) -> MagicMock:
    session = MagicMock()
    session.get.side_effect = side_effect
    session.__enter__.return_value = session
    session.__exit__.return_value = False
    return session


def test_nada_check_health_v5_status_with_env_headers() -> None:
    server = NadaServer("microdata.example.org")
    search_resp = _mock_response(
        200,
        json_data={"result": {"total": 120, "search_counts_by_type": {"survey": 95, "document": 25}}},
        headers={"X-Powered-By": "PHP/7.4.33", "Server": "Apache/2.4"},
    )
    coll_resp = _mock_response(200, json_data={"result": [{"id": 1}, {"id": 2}]})

    with patch("dartfx.nada.nada.create_uncached_session", return_value=_mock_session([search_resp, coll_resp])):
        report = server.check_health(level="status")

    assert report.platform == "nada"
    assert report.status == "pass"
    assert report.healthy is True
    assert report.software_version == "5"
    assert report.dataset_count == 95
    assert report.collection_count == 2
    assert report.extended["total_resources"] == 120
    assert report.extended["php_version"] == "7.4.33"
    assert report.extended["php_eol_status"] == "critical_eol"
    assert report.extended["web_server"] == "Apache/2.4"


def test_nada_check_health_ssl_fallback_warns() -> None:
    server = NadaServer("legacy.example.org")
    ok_resp = _mock_response(200, json_data={"result": {"total": 5}})

    with patch(
        "dartfx.nada.nada.create_uncached_session",
        return_value=_mock_session([requests.exceptions.SSLError("certificate verify failed"), ok_resp]),
    ):
        report = server.check_health(level="health")

    assert report.status == "warn"
    assert report.healthy is True
    assert report.tls_valid is False
    assert report.extended["ssl_fallback_used"] is True


def test_nada_check_health_v4_csv_fallback() -> None:
    server = NadaServer("old.example.org")
    v5_html = _mock_response(200, text="<html>Not JSON</html>")
    v4_csv = _mock_response(200, text="id,surveyid,title\n1,S1,Test\n")

    with patch("dartfx.nada.nada.create_uncached_session", return_value=_mock_session([v5_html, v4_csv])):
        report = server.check_health(level="health")

    assert report.status == "pass"
    assert report.software_version == "4"
    assert report.extended["nada_major_version"] == 4


def test_nada_check_health_aia_repair(tmp_path) -> None:
    server = NadaServer("aia.example.org")
    fake_bundle = tmp_path / "aia.example.org.pem"
    fake_bundle.write_text("PEM", encoding="utf-8")
    ok_resp = _mock_response(200, json_data={"result": {"total": 7}})

    with (
        patch(
            "dartfx.nada.nada.create_uncached_session",
            return_value=_mock_session(
                [requests.exceptions.SSLError("unable to get local issuer certificate"), ok_resp]
            ),
        ),
        patch("dartfx.nada.nada.resolve_aia_intermediate_ca", return_value=fake_bundle),
    ):
        report = server.check_health(level="health")

    assert report.availability == "accessible"
    assert report.healthy is True
    assert report.status == "warn"
    assert report.tls_valid is True
    assert report.tls_status == "repaired_aia"
    assert report.extended["aia_repaired"] is True
    assert report.extended["ssl_fallback_used"] is False


def test_nada_server_accepts_original_session_under_requests_cache() -> None:
    import requests_cache

    requests_cache.install_cache(backend="memory")
    try:
        s1 = NadaServer("microdata.worldbank.org", use_global_cache=True, lookup_installation=False)
        assert isinstance(s1.session, requests_cache.OriginalSession)
        with requests_cache.disabled():
            s2 = NadaServer("microdata.worldbank.org", use_global_cache=True, lookup_installation=False)
            assert isinstance(s2.session, requests_cache.OriginalSession)
    finally:
        requests_cache.uninstall_cache()
