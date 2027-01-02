"""main.py için birim testleri. Dış servis (ipinfo.io) taklit edilir, ağ gerekmez."""
import os
import sys

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@pytest.fixture
def client(monkeypatch):
    main.cache.clear()
    main.upstream_stats.reset()
    calls = []
    sent = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        sent.append({"url": url, "params": params, "headers": headers})
        return FakeResponse(200, {"ip": url.rsplit("/", 1)[-1], "country": "TR"})

    monkeypatch.setattr(main.requests, "get", fake_get)
    monkeypatch.setattr(main, "TOKEN", "test-token")
    with main.app.test_client() as c:
        c.calls = calls
        c.requests = sent
        yield c


def test_normalize_ip():
    assert main.normalize_ip("8.8.8.8") == "8.8.8.8"
    assert main.normalize_ip("2001:DB8::0001") == "2001:db8::1"
    assert main.normalize_ip("999.1.1.1") is None
    assert main.normalize_ip("abc") is None


def test_invalid_ip_returns_400_without_calling_service(client):
    resp = client.get("/api/not-an-ip")
    assert resp.status_code == 400
    assert client.calls == []


def test_second_request_is_served_from_cache(client):
    first = client.get("/api/8.8.8.8")
    second = client.get("/api/8.8.8.8")
    assert first.status_code == second.status_code == 200
    assert second.get_json()["country"] == "TR"
    assert len(client.calls) == 1


def test_equivalent_ipv6_spellings_share_cache(client):
    client.get("/api/2606:4700:4700:0000::1111")
    client.get("/api/2606:4700:4700::1111")
    assert len(client.calls) == 1


def test_ipv4_mapped_ipv6_is_normalized_to_ipv4():
    assert main.normalize_ip("::ffff:8.8.8.8") == "8.8.8.8"
    assert main.normalize_ip("::FFFF:0808:0808") == "8.8.8.8"
    assert main.normalize_ip("2001:db8::8.8.8.8") == "2001:db8::808:808"  # mapped değil


def test_ipv4_mapped_address_shares_cache_with_ipv4(client):
    first = client.get("/api/::ffff:8.8.8.8")
    second = client.get("/api/8.8.8.8")
    assert first.status_code == second.status_code == 200
    assert client.calls == [main.base_url + "8.8.8.8"]


def test_ipv4_mapped_private_address_returns_422(client):
    resp = client.get("/api/::ffff:192.168.1.1")
    assert resp.status_code == 422
    assert resp.get_json()["ip"] == "192.168.1.1"
    assert client.calls == []


def test_me_normalizes_dual_stack_remote_addr(client, monkeypatch):
    monkeypatch.setattr(main, "TRUST_PROXY", False)
    resp = client.get("/api/me", environ_base={"REMOTE_ADDR": "::ffff:8.8.8.8"})
    assert resp.status_code == 200
    assert client.calls == [main.base_url + "8.8.8.8"]


def test_upstream_error_returns_502_and_is_not_cached(client, monkeypatch):
    monkeypatch.setattr(main.requests, "get", lambda *a, **k: FakeResponse(500))
    resp = client.get("/api/1.1.1.1")
    assert resp.status_code == 502
    assert "1.1.1.1" not in main.cache


def test_network_failure_returns_503(client, monkeypatch):
    def boom(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(main.requests, "get", boom)
    assert client.get("/api/1.1.1.1").status_code == 503


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_ttl_cache_expires_entries():
    clock = FakeClock()
    c = main.TTLCache(max_size=10, ttl=60, clock=clock)
    c.set("8.8.8.8", {"country": "US"})
    clock.now = 59
    assert c.get("8.8.8.8") == {"country": "US"}
    clock.now = 60
    assert c.get("8.8.8.8") is None
    assert "8.8.8.8" not in c and len(c) == 0


def test_cache_stats_do_not_count_expired_entries():
    clock = FakeClock()
    c = main.TTLCache(max_size=10, ttl=60, clock=clock)
    c.set("8.8.8.8", {"country": "US"})
    clock.now = 30
    c.set("1.1.1.1", {"country": "AU"})
    clock.now = 61  # ilk kaydın süresi doldu ama hiç okunmadı
    assert c.stats()["size"] == 1
    assert len(c) == 1
    assert c.get("1.1.1.1") == {"country": "AU"}


def test_cache_counters_are_exact_under_concurrent_gets():
    from concurrent.futures import ThreadPoolExecutor

    c = main.TTLCache(max_size=10, ttl=60)
    c.set("8.8.8.8", {"country": "US"})
    keys = ["8.8.8.8", "9.9.9.9"] * 2000
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(c.get, keys))
    stats = c.stats()
    assert (stats["hits"], stats["misses"]) == (2000, 2000)


def test_ttl_cache_evicts_least_recently_used():
    c = main.TTLCache(max_size=2, ttl=60, clock=FakeClock())
    c.set("a", 1)
    c.set("b", 2)
    c.get("a")          # "a" yeni kullanıldı, "b" en eski
    c.set("c", 3)
    assert "b" not in c
    assert c.get("a") == 1 and c.get("c") == 3


def test_ttl_cache_rejects_invalid_config():
    with pytest.raises(ValueError):
        main.TTLCache(max_size=0)
    with pytest.raises(ValueError):
        main.TTLCache(ttl=0)


def test_expired_entry_triggers_new_upstream_request(client, monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(main, "cache", main.TTLCache(max_size=10, ttl=60, clock=clock))
    client.get("/api/8.8.8.8")
    client.get("/api/8.8.8.8")
    assert len(client.calls) == 1
    clock.now = 61
    client.get("/api/8.8.8.8")
    assert len(client.calls) == 2


@pytest.mark.parametrize("ip,reason", [
    ("127.0.0.1", "loopback"),
    ("192.168.1.10", "özel"),
    ("10.0.0.5", "özel"),
    ("169.254.1.1", "link-local"),
    ("224.0.0.1", "multicast"),
    ("::1", "loopback"),
])
def test_non_public_ip_returns_422_without_calling_service(client, ip, reason):
    resp = client.get(f"/api/{ip}")
    assert resp.status_code == 422
    assert reason in resp.get_json()["error"]
    assert client.calls == []


def test_non_public_reason_is_none_for_public_ips():
    assert main.non_public_reason("8.8.8.8") is None
    assert main.non_public_reason("2606:4700:4700::1111") is None


def test_cache_stats_count_hits_and_misses():
    c = main.TTLCache(max_size=4, ttl=10)
    assert c.stats()["hit_rate"] is None
    c.get("a")              # miss
    c.set("a", 1)
    c.get("a")              # hit
    c.get("a")              # hit
    assert "a" in c         # __contains__ istatistiği değiştirmez
    stats = c.stats()
    assert (stats["hits"], stats["misses"], stats["size"]) == (2, 1, 1)
    assert stats["hit_rate"] == pytest.approx(2 / 3, abs=1e-4)
    c.clear()
    assert (c.hits, c.misses) == (0, 0)


def test_health_endpoint_reports_cache_stats(client):
    client.get("/api/8.8.8.8")
    client.get("/api/8.8.8.8")
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "ok"
    assert body["cache"]["hits"] == 1 and body["cache"]["misses"] == 1
    assert body["cache"]["size"] == 1


def test_batch_returns_per_ip_results(client):
    resp = client.post("/api/batch", json={"ips": ["8.8.8.8", "not-an-ip", "192.168.1.1"]})
    assert resp.status_code == 200
    body = resp.get_json()
    assert (body["count"], body["ok"], body["failed"]) == (3, 1, 2)
    statuses = [r["status"] for r in body["results"]]
    assert statuses == [200, 400, 422]
    assert body["results"][0]["data"]["country"] == "TR"
    assert body["results"][1]["data"] is None and body["results"][1]["error"]
    assert client.calls == ["https://api.ipinfo.io/lite/8.8.8.8"]


def test_batch_deduplicates_through_cache(client):
    resp = client.post("/api/batch", json={"ips": ["2606:4700:4700::1111", "2606:4700:4700:0000::1111"]})
    assert resp.get_json()["ok"] == 2
    assert len(client.calls) == 1


@pytest.mark.parametrize("payload", [None, {}, {"ips": "8.8.8.8"}, {"ips": [1, 2]}, {"ips": []}])
def test_batch_rejects_bad_body(client, payload):
    resp = client.post("/api/batch", json=payload) if payload is not None else client.post("/api/batch")
    assert resp.status_code == 400
    assert client.calls == []


def test_batch_size_limit(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_BATCH_SIZE", 2)
    resp = client.post("/api/batch", json={"ips": ["8.8.8.8", "1.1.1.1", "9.9.9.9"]})
    assert resp.status_code == 413
    assert client.calls == []


def test_missing_token_returns_503_without_calling_service(client, monkeypatch):
    monkeypatch.setattr(main, "TOKEN", None)
    r = client.get("/api/8.8.8.8")
    assert r.status_code == 503
    assert "IPINFO_TOKEN" in r.get_json()["error"]
    assert client.calls == []
    assert "8.8.8.8" not in main.cache


def test_cached_result_is_served_even_without_token(client, monkeypatch):
    assert client.get("/api/8.8.8.8").status_code == 200
    monkeypatch.setattr(main, "TOKEN", None)
    assert client.get("/api/8.8.8.8").status_code == 200
    assert len(client.calls) == 1


def test_health_reports_whether_token_is_configured(client, monkeypatch):
    assert client.get("/health").get_json()["token_configured"] is True
    monkeypatch.setattr(main, "TOKEN", None)
    assert client.get("/health").get_json()["token_configured"] is False


def test_upstream_rate_limit_returns_429_with_retry_after(client, monkeypatch):
    monkeypatch.setattr(main.requests, "get",
                        lambda *a, **k: FakeResponse(429, headers={"Retry-After": "30"}))
    resp = client.get("/api/1.1.1.1")
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "30"
    assert resp.get_json()["retry_after"] == "30"
    assert "1.1.1.1" not in main.cache


@pytest.mark.parametrize("code", [401, 403])
def test_invalid_token_returns_503(client, monkeypatch, code):
    monkeypatch.setattr(main.requests, "get", lambda *a, **k: FakeResponse(code))
    resp = client.get("/api/1.1.1.1")
    assert resp.status_code == 503
    assert "token" in resp.get_json()["error"]


def test_non_json_upstream_body_returns_502(client, monkeypatch):
    monkeypatch.setattr(main.requests, "get", lambda *a, **k: FakeResponse(200, ValueError("not json")))
    resp = client.get("/api/1.1.1.1")
    assert resp.status_code == 502
    assert "1.1.1.1" not in main.cache


def test_upstream_calls_are_logged_without_token(client, caplog):
    caplog.set_level("DEBUG", logger="ip_detailer")
    client.get("/api/8.8.8.8")
    client.get("/api/8.8.8.8")
    messages = [r.getMessage() for r in caplog.records]
    assert any("cache miss ip=8.8.8.8" in m for m in messages)
    assert any("ipinfo.io ok ip=8.8.8.8" in m for m in messages)
    assert any("cache hit ip=8.8.8.8" in m for m in messages)
    assert not any("test-token" in m for m in messages)


def test_network_failure_log_does_not_leak_token(client, monkeypatch, caplog):
    def boom(url, params=None, headers=None, timeout=None):
        raise requests.ConnectionError(f"failed {url} auth={headers['Authorization']}")

    monkeypatch.setattr(main.requests, "get", boom)
    caplog.set_level("WARNING", logger="ip_detailer")
    assert client.get("/api/1.1.1.1").status_code == 503
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "ConnectionError" in messages and "test-token" not in messages


def test_upstream_error_is_logged_with_status(client, monkeypatch, caplog):
    monkeypatch.setattr(main.requests, "get", lambda *a, **k: FakeResponse(500))
    caplog.set_level("WARNING", logger="ip_detailer")
    client.get("/api/1.1.1.1")
    assert any("status=500" in r.getMessage() for r in caplog.records)


def test_token_is_sent_in_authorization_header_not_url(client):
    assert client.get("/api/8.8.8.8").status_code == 200
    (req,) = client.requests
    assert req["headers"]["Authorization"] == "Bearer test-token"
    assert "test-token" not in req["url"]
    assert not req["params"]


def _failing_get(status=None, exc=None):
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if exc is not None:
            raise exc
        return FakeResponse(status, {})

    return fake_get, calls


@pytest.mark.parametrize("status,exc,expected", [
    (429, None, 429),
    (401, None, 503),
    (None, requests.ConnectionError("down"), 503),
])
def test_batch_stops_calling_upstream_after_unavailable(client, monkeypatch, status, exc, expected):
    fake_get, calls = _failing_get(status, exc)
    monkeypatch.setattr(main.requests, "get", fake_get)
    resp = client.post("/api/batch", json={"ips": ["8.8.8.8", "1.1.1.1", "9.9.9.9"]})
    body = resp.get_json()
    assert len(calls) == 1
    assert [r["status"] for r in body["results"]] == [expected] * 3
    assert body["upstream_skipped"] == 2
    assert body["failed"] == 3


def test_batch_still_serves_cached_and_invalid_after_upstream_failure(client, monkeypatch):
    client.get("/api/1.1.1.1")  # önbelleğe al
    fake_get, calls = _failing_get(429)
    monkeypatch.setattr(main.requests, "get", fake_get)
    resp = client.post("/api/batch", json={"ips": ["8.8.8.8", "1.1.1.1", "bad", "9.9.9.9"]})
    body = resp.get_json()
    assert [r["status"] for r in body["results"]] == [429, 200, 400, 429]
    assert len(calls) == 1
    assert body["upstream_skipped"] == 1


def test_batch_reports_zero_skipped_when_upstream_healthy(client):
    resp = client.post("/api/batch", json={"ips": ["8.8.8.8", "1.1.1.1"]})
    assert resp.get_json()["upstream_skipped"] == 0
    assert len(client.calls) == 2


def test_health_reports_upstream_calls_errors_and_latency(client, monkeypatch):
    assert client.get("/health").get_json()["upstream"]["calls"] == 0
    client.get("/api/8.8.8.8")
    client.get("/api/8.8.8.8")  # önbellekten: ipinfo.io çağrısı sayılmaz

    def failing_get(url, params=None, headers=None, timeout=None):
        raise requests.Timeout("timeout")

    monkeypatch.setattr(main.requests, "get", failing_get)
    client.get("/api/1.1.1.1")
    upstream = client.get("/health").get_json()["upstream"]
    assert upstream["calls"] == 2
    assert upstream["errors"] == 1
    assert upstream["error_rate"] == 0.5
    assert upstream["last_error"] == "Timeout"
    assert upstream["avg_latency_ms"] is not None and upstream["avg_latency_ms"] >= 0


def test_upstream_stats_counts_http_errors():
    stats = main.UpstreamStats()
    stats.record(120.0)
    stats.record(80.0, error="HTTP 429")
    summary = stats.stats()
    assert summary["avg_latency_ms"] == 100.0
    assert summary["max_latency_ms"] == 120.0
    assert summary["last_error"] == "HTTP 429"
    assert main.UpstreamStats().stats()["error_rate"] is None


def test_upstream_stats_concurrent_records_are_not_lost():
    import threading

    stats = main.UpstreamStats()
    threads_n, per_thread = 8, 2000

    def worker():
        for i in range(per_thread):
            stats.record(1.0, error="HTTP 502" if i % 2 else None)

    threads = [threading.Thread(target=worker) for _ in range(threads_n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    summary, latency_sum = stats.snapshot()
    assert summary["calls"] == threads_n * per_thread
    assert summary["errors"] == threads_n * per_thread // 2
    assert latency_sum == threads_n * per_thread * 1.0
    assert summary["avg_latency_ms"] == 1.0


def test_upstream_stats_snapshot_matches_stats():
    stats = main.UpstreamStats()
    stats.record(40.0)
    stats.record(None, error="Timeout")
    summary, latency_sum = stats.snapshot()
    assert summary == stats.stats()
    assert latency_sum == 40.0
    stats.reset()
    assert stats.snapshot() == (main.UpstreamStats().stats(), 0.0)


def test_me_uses_remote_addr_by_default(client, monkeypatch):
    monkeypatch.setattr(main, "TRUST_PROXY", False)
    resp = client.get("/api/me", environ_base={"REMOTE_ADDR": "8.8.8.8"},
                      headers={"X-Forwarded-For": "1.1.1.1"})
    assert resp.status_code == 200
    assert resp.get_json()["ip"] == "8.8.8.8"  # uydurulabilir başlık yok sayılır


def test_me_uses_first_forwarded_ip_when_proxy_trusted(client, monkeypatch):
    monkeypatch.setattr(main, "TRUST_PROXY", True)
    resp = client.get("/api/me", environ_base={"REMOTE_ADDR": "10.0.0.5"},
                      headers={"X-Forwarded-For": "1.1.1.1, 10.0.0.2"})
    assert resp.status_code == 200
    assert resp.get_json()["ip"] == "1.1.1.1"


def test_me_from_localhost_returns_422_without_calling_service(client, monkeypatch):
    monkeypatch.setattr(main, "TRUST_PROXY", False)
    resp = client.get("/api/me", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert resp.status_code == 422
    assert client.calls == []


def test_fields_param_returns_only_requested_fields(client):
    resp = client.get("/api/8.8.8.8?fields=country")
    assert resp.status_code == 200
    assert resp.get_json() == {"ip": "8.8.8.8", "country": "TR"}


def test_fields_param_reports_missing_fields_and_keeps_cache_intact(client):
    resp = client.get("/api/8.8.8.8?fields=country, asn")
    assert resp.get_json() == {"ip": "8.8.8.8", "country": "TR", "missing_fields": ["asn"]}
    full = client.get("/api/8.8.8.8")
    assert full.get_json() == {"ip": "8.8.8.8", "country": "TR"}
    assert len(client.calls) == 1


def test_fields_param_is_ignored_on_errors(client):
    resp = client.get("/api/not-an-ip?fields=country")
    assert resp.status_code == 400
    assert "error" in resp.get_json()


def test_cache_survives_concurrent_expiry():
    """İki iş parçacığı aynı süresi dolmuş kaydı okuyunca KeyError oluşmamalı."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    now = [0.0]
    barrier = Barrier(2, timeout=0.2)

    def clock():
        if now[0]:  # iki okuyucuyu "süresi doldu" kararında buluştur
            try:
                barrier.wait()
            except Exception:  # kilit varsa ikinci okuyucu buraya aynı anda gelemez
                pass
        return now[0]

    cache = main.TTLCache(ttl=1, clock=clock)
    cache.set("8.8.8.8", {"ip": "8.8.8.8"})
    now[0] = 5.0
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(cache.get, ["8.8.8.8"] * 2)) == [None, None]


def test_unexpected_json_type_returns_502_and_is_not_cached(client, monkeypatch):
    monkeypatch.setattr(main.requests, "get", lambda *a, **k: FakeResponse(200, ["beklenmeyen"]))
    resp = client.get("/api/8.8.8.8?fields=country")
    assert resp.status_code == 502
    assert len(main.cache) == 0


def test_unknown_path_and_wrong_method_return_json(client):
    missing = client.get("/yok")
    assert missing.status_code == 404
    assert missing.get_json() == {"error": "Not Found"}
    wrong = client.post("/api/me")
    assert wrong.status_code == 405
    assert wrong.is_json and "GET" in wrong.headers["Allow"]



@pytest.mark.parametrize("value, cast, expected", [("2048", int, 2048), (" 90.5 ", float, 90.5)])
def test_env_number_parses_valid_values(value, cast, expected):
    assert main.env_number("CACHE_MAX_SIZE", "1024", cast, env={"CACHE_MAX_SIZE": value}) == expected


def test_env_number_uses_default_when_unset():
    assert main.env_number("MAX_BATCH_SIZE", "50", int, env={}) == 50


@pytest.mark.parametrize("value, message", [("abc", "tam sayı"), ("1.5", "tam sayı"), ("0", "pozitif"), ("-3", "pozitif")])
def test_env_number_rejects_bad_values_with_variable_name(value, message):
    with pytest.raises(main.ConfigError, match=message) as exc:
        main.env_number("MAX_BATCH_SIZE", "50", int, env={"MAX_BATCH_SIZE": value})
    assert "MAX_BATCH_SIZE" in str(exc.value)


def test_env_log_level_accepts_any_case_and_rejects_unknown():
    assert main.env_log_level(env={"LOG_LEVEL": "debug"}) == "DEBUG"
    assert main.env_log_level(env={}) == "INFO"
    with pytest.raises(main.ConfigError, match="LOG_LEVEL"):
        main.env_log_level(env={"LOG_LEVEL": "verbose"})


def test_x_cache_header_reports_miss_then_hit(client):
    first = client.get("/api/8.8.8.8")
    second = client.get("/api/8.8.8.8?fields=country")
    assert first.status_code == 200 and first.headers["X-Cache"] == "MISS"
    assert second.status_code == 200 and second.headers["X-Cache"] == "HIT"
    assert len(client.calls) == 1


def test_x_cache_header_is_absent_on_errors(client):
    assert "X-Cache" not in client.get("/api/999.1.1.1").headers   # 400
    assert "X-Cache" not in client.get("/api/192.168.1.1").headers  # 422


def test_batch_applies_fields_param_to_each_successful_result(client):
    resp = client.post("/api/batch?fields=country,asn", json={"ips": ["8.8.8.8", "not-an-ip"]})
    results = resp.get_json()["results"]
    assert results[0]["data"] == {"ip": "8.8.8.8", "country": "TR", "missing_fields": ["asn"]}
    assert results[1]["data"] is None and results[1]["error"]
    # önbellekteki tam kayıt değişmemeli
    assert client.get("/api/8.8.8.8").get_json() == {"ip": "8.8.8.8", "country": "TR"}
    assert len(client.calls) == 1


def _metric_values(text):
    return {line.split()[0]: float(line.split()[1]) for line in text.splitlines()
            if line and not line.startswith("#")}


def test_metrics_endpoint_exposes_prometheus_counters(client):
    client.get("/api/8.8.8.8")
    client.get("/api/8.8.8.8")
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["Content-Type"].startswith("text/plain; version=0.0.4")
    text = resp.get_data(as_text=True)
    assert "# TYPE ipdetailer_cache_hits_total counter" in text
    values = _metric_values(text)
    assert values["ipdetailer_cache_hits_total"] == 1
    assert values["ipdetailer_cache_misses_total"] == 1
    assert values["ipdetailer_cache_size"] == 1
    assert values["ipdetailer_upstream_calls_total"] == 1
    assert values["ipdetailer_upstream_errors_total"] == 0
    assert values["ipdetailer_token_configured"] == 1


def test_metrics_skip_latency_max_before_any_upstream_call(client):
    values = _metric_values(client.get("/metrics").get_data(as_text=True))
    assert "ipdetailer_upstream_latency_ms_max" not in values
    assert values["ipdetailer_upstream_calls_total"] == 0
    assert values["ipdetailer_upstream_latency_ms_sum"] == 0


class LimiterClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_rate_limiter_sliding_window():
    clock = LimiterClock()
    limiter = main.RateLimiter(2, window=60.0, clock=clock)
    assert limiter.check("a") is None
    clock.now += 10
    assert limiter.check("a") is None
    assert limiter.check("a") == pytest.approx(50.0)  # ilk istek 50 sn sonra pencereden çıkar
    assert limiter.check("b") is None  # başka istemci etkilenmez
    clock.now += 50
    assert limiter.check("a") is None
    assert limiter.rejected == 1


def test_rate_limiter_disabled_and_client_cap():
    assert all(main.RateLimiter(0).check("a") is None for _ in range(100))
    limiter = main.RateLimiter(1, max_clients=2)
    for key in ("a", "b", "c"):
        assert limiter.check(key) is None
    assert limiter.check("a") is None  # en eski istemci atıldığı için yeniden izin verilir


def test_env_rate_limit_parsing():
    assert main.env_rate_limit({}) == 0
    assert main.env_rate_limit({"RATE_LIMIT_PER_MINUTE": "0"}) == 0
    assert main.env_rate_limit({"RATE_LIMIT_PER_MINUTE": "30"}) == 30
    for bad in ("abc", "-5"):
        with pytest.raises(main.ConfigError):
            main.env_rate_limit({"RATE_LIMIT_PER_MINUTE": bad})


def test_api_returns_429_with_retry_after_when_limit_exceeded(client, monkeypatch):
    monkeypatch.setattr(main, "rate_limiter", main.RateLimiter(2))
    assert client.get("/api/8.8.8.8").status_code == 200
    assert client.get("/api/1.1.1.1").status_code == 200
    resp = client.get("/api/8.8.4.4")
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) >= 1
    assert resp.get_json()["retry_after"] == resp.headers["Retry-After"]
    assert len(client.calls) == 2  # reddedilen istek ipinfo.io'ya gitmez
    assert client.get("/health").status_code == 200  # izleme uçları sınırlanmaz
    assert client.get("/metrics").status_code == 200
