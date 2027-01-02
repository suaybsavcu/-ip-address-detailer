import ipaddress
import logging
import os
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Optional

import requests
from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException


class TTLCache:
    """Boyutu sınırlı, süreli (TTL) bellek içi önbellek.

    - Kayıtlar `ttl` saniye sonra geçersiz olur (IP bilgileri zamanla değişebilir).
    - `max_size` aşılınca en uzun süredir kullanılmayan kayıt (LRU) atılır; böylece
      çok sayıda farklı IP sorgulansa bile bellek sınırsız büyümez.
    - Flask istekleri ayrı iş parçacıklarında işler; kilit olmadan iki istek aynı
      süresi dolmuş kaydı silmeye çalışınca KeyError oluşur.
    """

    def __init__(self, max_size: int = 1024, ttl: float = 3600.0,
                 clock: Callable[[], float] = time.monotonic):
        if max_size <= 0 or ttl <= 0:
            raise ValueError("max_size ve ttl pozitif olmalı")
        self.max_size = max_size
        self.ttl = ttl
        self._clock = clock
        self._data: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def _lookup_locked(self, key: str) -> Optional[Any]:
        """Süresi dolmamış kaydı döndürür; çağıran kilidi tutmalıdır."""
        item = self._data.get(key)
        if item is None:
            return None
        expires_at, value = item
        if self._clock() >= expires_at:
            del self._data[key]
            return None
        self._data.move_to_end(key)
        return value

    def _lookup(self, key: str) -> Optional[Any]:
        """Süresi dolmamış kaydı döndürür; istatistikleri değiştirmez."""
        with self._lock:
            return self._lookup_locked(key)

    def get(self, key: str) -> Optional[Any]:
        """Kaydı döndürür ve isabet (hit) / ıska (miss) sayacını günceller.

        Sayaçlar da kilit altında artırılır; aksi halde eşzamanlı isteklerde
        `self.hits += 1` gibi oku-yaz işlemleri birbirini ezip sayım kaybolur.
        """
        with self._lock:
            value = self._lookup_locked(key)
            if value is None:
                self.misses += 1
            else:
                self.hits += 1
            return value

    def _purge_expired_locked(self) -> None:
        """Süresi dolmuş tüm kayıtları siler; çağıran kilidi tutmalıdır."""
        now = self._clock()
        for key in [k for k, (expires_at, _) in self._data.items() if now >= expires_at]:
            del self._data[key]

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = (self._clock() + self.ttl, value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_size:
                self._data.popitem(last=False)

    def __contains__(self, key: str) -> bool:
        return self._lookup(key) is not None

    def __len__(self) -> int:
        """Süresi dolmamış kayıt sayısı (süresi dolanlar sayılmadan önce silinir)."""
        with self._lock:
            self._purge_expired_locked()
            return len(self._data)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = 0
            self.misses = 0

    def stats(self) -> dict:
        """Önbellek durumu: canlı kayıt sayısı, sınırlar, hit/miss sayıları ve isabet oranı.

        `size` süresi dolmuş ama henüz okunmadığı için silinmemiş kayıtları saymaz;
        böylece /health önbelleği gerçekte olduğundan dolu göstermez.
        """
        with self._lock:
            self._purge_expired_locked()
            size, hits, misses = len(self._data), self.hits, self.misses
        lookups = hits + misses
        return {
            "size": size,
            "max_size": self.max_size,
            "ttl_seconds": self.ttl,
            "hits": hits,
            "misses": misses,
            "hit_rate": round(hits / lookups, 4) if lookups else None,
        }


class UpstreamStats:
    """ipinfo.io çağrılarının sayısı, hata sayısı ve gecikmesi (izleme için).

    Önbellek istatistiği servisin ne kadar az dışarı gittiğini, bu ise dışarı
    gidildiğinde servisin ne kadar sağlıklı ve hızlı olduğunu gösterir.

    gunicorn `--threads` ile istekler eşzamanlı işlendiği için sayaçlar kilit
    altında güncellenir; aksi halde `self.calls += 1` gibi oku-yaz işlemleri
    birbirini ezer ve /health ile /metrics çağrı sayısını eksik gösterir.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._reset_locked()

    def _reset_locked(self) -> None:
        self.calls = 0
        self.errors = 0
        self.total_latency_ms = 0.0
        self.max_latency_ms = 0.0
        self.last_error: Optional[str] = None

    def record(self, latency_ms: Optional[float], error: Optional[str] = None) -> None:
        """Bir çağrıyı kaydeder. Ağ hatasında yanıt olmadığı için `latency_ms` None olabilir."""
        with self._lock:
            self.calls += 1
            if latency_ms is not None:
                self.total_latency_ms += latency_ms
                self.max_latency_ms = max(self.max_latency_ms, latency_ms)
            if error is not None:
                self.errors += 1
                self.last_error = error

    def snapshot(self) -> tuple[dict, float]:
        """`stats()` ve toplam gecikmeyi (ms) aynı anda, tutarlı biçimde döndürür.

        /metrics hem çağrı sayısını hem gecikme toplamını yazar; ikisi ayrı ayrı
        okunursa aradaki bir çağrı `rate(sum) / rate(count)` ortalamasını bozar.
        """
        with self._lock:
            calls, errors = self.calls, self.errors
            total, max_ms, last_error = self.total_latency_ms, self.max_latency_ms, self.last_error
        stats = {
            "calls": calls,
            "errors": errors,
            "error_rate": round(errors / calls, 4) if calls else None,
            "avg_latency_ms": round(total / calls, 1) if calls else None,
            "max_latency_ms": round(max_ms, 1) if calls else None,
            "last_error": last_error,
        }
        return stats, total

    def stats(self) -> dict:
        return self.snapshot()[0]


class ConfigError(RuntimeError):
    """Geçersiz ortam değişkeni değeri (sunucu başlamadan açık mesajla durmak için)."""


def env_number(name: str, default: str, cast: Callable[[str], Any] = int, env=None):
    """Ortam değişkenini sayıya çevirir; sayı değilse ya da pozitif değilse ConfigError verir.

    `int("abc")` gibi bir hata gunicorn'da sadece traceback olarak görünür ve hangi
    değişkenin yanlış olduğunu söylemez; burada değişken adı ve değer mesaja yazılır.
    """
    env = os.environ if env is None else env
    raw = env.get(name, default).strip()
    try:
        value = cast(raw)
    except ValueError:
        kind = "tam sayı" if cast is int else "sayı"
        raise ConfigError(f"{name} bir {kind} olmalı, verilen: {raw!r}") from None
    if value <= 0:
        raise ConfigError(f"{name} pozitif olmalı, verilen: {raw!r}")
    return value


def env_log_level(env=None) -> str:
    """LOG_LEVEL değerini doğrular (DEBUG, INFO, WARNING, ERROR, CRITICAL)."""
    env = os.environ if env is None else env
    level = env.get("LOG_LEVEL", "INFO").strip().upper()
    allowed = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
    if level not in allowed:
        raise ConfigError(f"LOG_LEVEL şunlardan biri olmalı: {', '.join(allowed)}; verilen: {level!r}")
    return level


logging.basicConfig(
    level=env_log_level(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("ip_detailer")

app = Flask(__name__)
cache = TTLCache(
    max_size=env_number("CACHE_MAX_SIZE", "1024", int),
    ttl=env_number("CACHE_TTL_SECONDS", "3600", float),
)
upstream_stats = UpstreamStats()
base_url = "https://api.ipinfo.io/lite/"
# ipinfo.io token'ı yalnızca ortam değişkeninden okunur; koda yazılmaz.
TOKEN: Optional[str] = os.environ.get("IPINFO_TOKEN") or None

def normalize_ip(raw: str) -> Optional[str]:
    """Geçerli bir IPv4/IPv6 adresini standart biçimde döndürür, geçersizse None.

    Örn. "2001:DB8::0001" -> "2001:db8::1". Böylece aynı adresin farklı yazımları
    önbellekte tek kayıt olur ve geçersiz girdiler dış servise hiç gitmez.

    IPv4-mapped IPv6 adresleri ("::ffff:8.8.8.8") IPv4'e çevrilir: çift yığınlı
    (dual-stack) soketlerde IPv4 istemcilerin `remote_addr` değeri bu biçimde
    gelir. Çevrilmezse aynı adres ayrı önbellek kaydı olur ve eski Python
    sürümlerinde (::ffff:0:0/96 "ayrılmış" sayılır) herkese açık IP'ler 422 alır.
    """
    try:
        addr = ipaddress.ip_address(raw.strip())
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return str(addr)


def non_public_reason(ip: str) -> Optional[str]:
    """Adres internette yönlendirilemiyorsa nedenini döndürür, herkese açık adreste None.

    Özel (192.168.x.x), loopback (127.0.0.1), link-local, multicast ve belgeleme
    aralıkları için ipinfo.io anlamlı konum veremez; bu adresleri dış servise
    göndermek API kotasını boşa harcar.
    """
    addr = ipaddress.ip_address(ip)
    if addr.is_multicast:  # 224.0.0.0/4 bazı Python sürümlerinde is_global=True döner
        return "multicast"
    if addr.is_global:
        return None
    for attr, label in (
        ("is_loopback", "loopback"),
        ("is_link_local", "link-local"),
        ("is_unspecified", "belirtilmemiş"),
        ("is_reserved", "ayrılmış"),
        ("is_private", "özel"),
    ):
        if getattr(addr, attr):
            return label
    return "herkese açık olmayan"


@app.route("/health")
def health():
    """Servis ayakta mı ve önbellek ne kadar işe yarıyor? (izleme / load balancer için)"""
    return jsonify({"status": "ok", "token_configured": TOKEN is not None, "cache": cache.stats(),
                    "upstream": upstream_stats.stats()})


def prometheus_metrics(cache_stats: dict, upstream: dict, token_configured: bool,
                       latency_sum_ms: float) -> str:
    """/health istatistiklerini Prometheus metin biçimine (exposition format 0.0.4) çevirir.

    Sayaçlar (`_total`) süreç başladığından beri birikir; Prometheus `rate()` ile
    saniyelik değere çevirir. Gecikme için toplam süre ve çağrı sayısı ayrı verilir,
    böylece ortalama `rate(sum) / rate(count)` ile istenen zaman aralığında hesaplanır.
    Değeri olmayan oranlar (henüz istek yoksa) yazılmaz, sahte 0 üretilmez.
    """
    metrics = [
        ("ipdetailer_cache_hits_total", "counter", "Önbellekten dönen sorgular", cache_stats["hits"]),
        ("ipdetailer_cache_misses_total", "counter", "Önbellekte bulunmayan sorgular", cache_stats["misses"]),
        ("ipdetailer_cache_size", "gauge", "Süresi dolmamış önbellek kaydı", cache_stats["size"]),
        ("ipdetailer_cache_max_size", "gauge", "Önbellek kapasitesi", cache_stats["max_size"]),
        ("ipdetailer_upstream_calls_total", "counter", "ipinfo.io çağrıları", upstream["calls"]),
        ("ipdetailer_upstream_errors_total", "counter", "Başarısız ipinfo.io çağrıları", upstream["errors"]),
        ("ipdetailer_upstream_latency_ms_sum", "counter", "ipinfo.io yanıt sürelerinin toplamı (ms)",
         round(latency_sum_ms, 1)),
        ("ipdetailer_upstream_latency_ms_max", "gauge", "En yavaş ipinfo.io yanıtı (ms)", upstream["max_latency_ms"]),
        ("ipdetailer_token_configured", "gauge", "IPINFO_TOKEN tanımlı mı (1/0)", int(token_configured)),
    ]
    lines = []
    for name, kind, help_text, value in metrics:
        if value is None:
            continue
        lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", f"{name} {value}"]
    return "\n".join(lines) + "\n"


@app.route("/metrics")
def metrics():
    """Prometheus'un kazıyabileceği (scrape) metin biçiminde önbellek ve ipinfo.io metrikleri."""
    upstream, latency_sum_ms = upstream_stats.snapshot()
    body = prometheus_metrics(cache.stats(), upstream, TOKEN is not None, latency_sum_ms)
    return body, 200, {"Content-Type": "text/plain; version=0.0.4; charset=utf-8"}


def auth_headers(token: str) -> dict[str, str]:
    """ipinfo.io isteği için başlıklar: token Bearer olarak gönderilir, JSON istenir."""
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


MAX_BATCH_SIZE = env_number("MAX_BATCH_SIZE", "50", int)


# Bu durum kodları servisin şu an hiçbir IP için yanıt vermeyeceğini gösterir
# (limit aşımı, ağ hatası/zaman aşımı, eksik ya da geçersiz token).
UPSTREAM_UNAVAILABLE_STATUSES = (429, 503)


def lookup_ip(raw_ip: str,
              upstream_failure: Optional[tuple[dict, int]] = None) -> tuple[dict, int]:
    """Tek bir IP için (gövde, HTTP durum kodu) döndürür (bkz. ``lookup_ip_with_cache_status``)."""
    body, status, _ = lookup_ip_with_cache_status(raw_ip, upstream_failure)
    return body, status


def lookup_ip_with_cache_status(raw_ip: str,
                                upstream_failure: Optional[tuple[dict, int]] = None
                                ) -> tuple[dict, int, Optional[str]]:
    """Tek bir IP için (gövde, HTTP durum kodu, önbellek durumu) döndürür.

    Önbellek durumu: kayıt önbellekten geldiyse ``"HIT"``, ipinfo.io'dan yeni alındıysa
    ``"MISS"``; doğrulama ya da servis hatasıyla biten isteklerde ``None``. Durum burada
    belirlenir (``cache.hits`` sayacından sonradan çıkarılmaz), böylece eşzamanlı
    isteklerde başka bir isteğin isabeti yanlış yanıta yazılmaz.

    Doğrulama, herkese açık olmayan adres kontrolü, önbellek ve ipinfo.io çağrısı
    burada; hem `/api/<ip>` hem `/api/batch` aynı akışı kullanır.

    `upstream_failure` verilirse önbellekte olmayan adresler için ipinfo.io'ya
    gidilmez, bu (gövde, durum kodu) döndürülür. Toplu sorguda servis bir kez
    429/503 verdiğinde kalan IP'ler için kota ve zaman aşımı harcanmasını önler.
    """
    ip = normalize_ip(raw_ip)
    if ip is None:
        return {"error": "Geçersiz IP adresi", "ip": raw_ip}, 400, None
    reason = non_public_reason(ip)
    if reason is not None:
        return {"error": f"Herkese açık olmayan IP adresi ({reason})", "ip": ip}, 422, None

    cached = cache.get(ip)
    if cached is not None:
        logger.debug("cache hit ip=%s", ip)
        return cached, 200, "HIT"

    if upstream_failure is not None:
        return (*upstream_failure, None)

    if TOKEN is None:
        # Token'sız istek ipinfo.io'da reddedilir; servise gitmeden nedeni açıkça söyle.
        return {"error": "IPINFO_TOKEN ortam değişkeni tanımlı değil"}, 503, None

    logger.info("cache miss ip=%s, querying ipinfo.io", ip)
    started = time.monotonic()
    try:
        # Token URL'ye (?token=...) değil Authorization başlığına konur; böylece
        # istisna mesajlarına, proxy/erişim loglarına ve yönlendirmelere sızmaz.
        response = requests.get(base_url + ip, headers=auth_headers(TOKEN), timeout=10)
    except requests.RequestException as exc:
        # Savunma amaçlı: istisna metni yine de loglanmaz, sadece türü.
        logger.warning("ipinfo.io unreachable ip=%s error=%s", ip, type(exc).__name__)
        upstream_stats.record(None, error=type(exc).__name__)
        return {"error": "IP servisine ulaşılamadı"}, 503, None
    elapsed_ms = (time.monotonic() - started) * 1000
    if response.status_code != 200:
        logger.warning("ipinfo.io error ip=%s status=%s latency_ms=%.0f",
                       ip, response.status_code, elapsed_ms)
        upstream_stats.record(elapsed_ms, error=f"HTTP {response.status_code}")
        return (*upstream_error(response), None)
    try:
        data = response.json()
    except ValueError:
        logger.warning("ipinfo.io returned non-JSON body ip=%s", ip)
        upstream_stats.record(elapsed_ms, error="non-JSON body")
        return {"error": "IP servisi geçersiz yanıt döndürdü"}, 502, None
    if not isinstance(data, dict):
        logger.warning("ipinfo.io returned unexpected JSON type ip=%s type=%s", ip, type(data).__name__)
        upstream_stats.record(elapsed_ms, error="unexpected JSON type")
        return {"error": "IP servisi geçersiz yanıt döndürdü"}, 502, None
    logger.info("ipinfo.io ok ip=%s latency_ms=%.0f", ip, elapsed_ms)
    upstream_stats.record(elapsed_ms)
    cache.set(ip, data)
    return data, 200, "MISS"


def upstream_error(response) -> tuple[dict, int]:
    """ipinfo.io hata yanıtını istemci için anlamlı bir (gövde, durum kodu) çiftine çevirir.

    - 429: limit aşımı istemciye 429 olarak iletilir; `Retry-After` varsa `retry_after` eklenir.
    - 401/403: token geçersiz ya da yetkisiz; sunucu yapılandırma sorunu olduğu için 503.
    - Diğerleri: 502 (upstream hatası).
    """
    status = response.status_code
    if status == 429:
        body = {"error": "ipinfo.io istek limiti aşıldı, daha sonra tekrar deneyin"}
        retry_after = (getattr(response, "headers", None) or {}).get("Retry-After")
        if retry_after:
            body["retry_after"] = retry_after
        return body, 429
    if status in (401, 403):
        return {"error": "ipinfo.io token'ı geçersiz ya da yetkisiz"}, 503
    return {"error": "IP bilgisi alınamadı", "status": status}, 502


# Uygulama bir ters proxy (nginx, load balancer) arkasındaysa istemcinin gerçek IP'si
# X-Forwarded-For başlığındadır. Bu başlık istemci tarafından uydurulabildiği için
# yalnızca TRUST_PROXY=1 ile okunur.
TRUST_PROXY = os.environ.get("TRUST_PROXY") == "1"


def client_ip(req) -> str:
    """İsteği yapanın IP adresi: TRUST_PROXY=1 ise X-Forwarded-For'daki ilk adres."""
    if TRUST_PROXY:
        forwarded = req.headers.get("X-Forwarded-For", "")
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return req.remote_addr or ""


class RateLimiter:
    """İstemci başına kayan pencereli (sliding window) istek sınırlayıcı.

    Son `window` saniyedeki istek zamanları istemci anahtarı (IP) başına tutulur; sınır
    dolduysa istek reddedilir ve en eski isteğin pencereden çıkmasına kalan süre döner.
    Tek bir istemcinin döngüyle çok sayıda farklı IP sorgulayıp ipinfo.io kotasını
    bitirmesini önler. Bellek içidir: gunicorn'da tek worker ile çalıştırın (önbellekle aynı).
    `limit <= 0` sınırlamayı kapatır.
    """

    def __init__(self, limit: int, window: float = 60.0, max_clients: int = 10000,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window = window
        self.max_clients = max_clients
        self._clock = clock
        self._hits: "OrderedDict[str, list[float]]" = OrderedDict()
        self._lock = threading.Lock()
        self.rejected = 0

    def check(self, key: str) -> Optional[float]:
        """İsteği kaydeder; izin verilirse None, reddedilirse kaç saniye sonra deneneceğini döndürür."""
        if self.limit <= 0:
            return None
        now = self._clock()
        with self._lock:
            hits = [t for t in self._hits.pop(key, []) if now - t < self.window]
            if len(hits) >= self.limit:
                self._hits[key] = hits
                self.rejected += 1
                return max(0.0, self.window - (now - hits[0]))
            hits.append(now)
            self._hits[key] = hits  # en son kullanılan sona taşınır
            while len(self._hits) > self.max_clients:
                self._hits.popitem(last=False)
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
            self.rejected = 0


def env_rate_limit(env=None) -> int:
    """`RATE_LIMIT_PER_MINUTE`: istemci başına dakikadaki en fazla /api isteği (0 ya da boş = kapalı)."""
    env = os.environ if env is None else env
    raw = env.get("RATE_LIMIT_PER_MINUTE", "0").strip()
    if raw in ("", "0"):
        return 0
    return env_number("RATE_LIMIT_PER_MINUTE", raw, int, env=env)


rate_limiter = RateLimiter(env_rate_limit())


@app.before_request
def enforce_rate_limit():
    """/api/* isteklerine istemci başına sınır uygular; /health ve /metrics hariç tutulur."""
    if not request.path.startswith("/api/"):
        return None
    retry_after = rate_limiter.check(client_ip(request))
    if retry_after is None:
        return None
    seconds = max(1, int(retry_after + 0.999))
    logger.warning("rate limit exceeded for client, retry after %ss", seconds)
    resp = jsonify({"error": "Çok fazla istek, daha sonra tekrar deneyin", "retry_after": str(seconds)})
    resp.headers["Retry-After"] = str(seconds)
    return resp, 429


def select_fields(body: dict, fields_param: Optional[str]) -> dict:
    """`?fields=country,asn` verilirse yalnızca istenen alanları (ve her zaman `ip`) döndürür.

    İstemci sadece ihtiyaç duyduğu alanları alır; önbellekteki kayıt değişmez.
    Yanıtta olmayan alanlar sessizce atlanmaz, `missing_fields` içinde listelenir.
    """
    if not fields_param:
        return body
    wanted = [f.strip() for f in fields_param.split(",") if f.strip()]
    if not wanted:
        return body
    selected = {k: body[k] for k in ["ip", *wanted] if k in body}
    missing = [f for f in wanted if f not in body]
    if missing:
        selected["missing_fields"] = missing
    return selected


def ip_response(body: dict, status: int, cache_status: Optional[str] = None):
    """lookup_ip sonucunu Flask yanıtına çevirir; 429'da Retry-After başlığını iletir.

    Başarılı (200) yanıtlarda `?fields=` parametresiyle alan seçimi uygulanır.
    `cache_status` verilirse `X-Cache: HIT` / `X-Cache: MISS` başlığı eklenir.
    """
    if status == 200:
        body = select_fields(body, request.args.get("fields"))
    resp = jsonify(body)
    if status == 429 and "retry_after" in body:
        resp.headers["Retry-After"] = body["retry_after"]
    if cache_status is not None:
        resp.headers["X-Cache"] = cache_status
    return resp, status


@app.route("/api/me")
def get_my_ip():
    """İsteği yapan istemcinin kendi IP'sini sorgular ("benim IP'm nerede görünüyor?").

    Yerelde 127.0.0.1 üzerinden çağrıldığında adres herkese açık olmadığı için 422 döner.
    """
    return ip_response(*lookup_ip_with_cache_status(client_ip(request)))


@app.route("/api/<ip>")
def get_ip_api(ip):
    return ip_response(*lookup_ip_with_cache_status(ip))


@app.route("/api/batch", methods=["POST"])
def batch_lookup():
    """Birden fazla IP'yi tek istekte sorgular: gövde `{"ips": ["8.8.8.8", ...]}`.

    Her IP için ayrı sonuç ve durum kodu döner; bir IP'nin hatası diğerlerini
    etkilemez. Aynı adresin tekrarları (farklı yazımlar dahil) servise bir kez gider.
    ipinfo.io 429 ya da 503 döndürürse (limit, ağ hatası, token sorunu) kalan
    önbellek dışı IP'ler için servise tekrar gidilmez; aynı hata döner ve
    `upstream_skipped` alanında bu IP'lerin sayısı raporlanır.
    `?fields=country,asn` tekil sorgulardaki gibi her başarılı sonucun `data` alanına uygulanır.
    """
    fields = request.args.get("fields")
    payload = request.get_json(silent=True)
    ips = payload.get("ips") if isinstance(payload, dict) else None
    if not isinstance(ips, list) or not all(isinstance(x, str) for x in ips):
        return jsonify({"error": 'Gövde {"ips": ["<ip>", ...]} biçiminde olmalı'}), 400
    if not ips:
        return jsonify({"error": "En az bir IP gönderin"}), 400
    if len(ips) > MAX_BATCH_SIZE:
        return jsonify({"error": f"En fazla {MAX_BATCH_SIZE} IP gönderilebilir", "count": len(ips)}), 413

    results = []
    upstream_failure: Optional[tuple[dict, int]] = None
    skipped = 0
    for raw in ips:
        body, status = lookup_ip(raw, upstream_failure)
        if upstream_failure is not None and body is upstream_failure[0]:
            skipped += 1
        elif status in UPSTREAM_UNAVAILABLE_STATUSES:
            upstream_failure = (body, status)
            logger.warning("batch: ipinfo.io unavailable (status=%s), skipping remaining uncached IPs",
                           status)
        results.append({"query": raw, "status": status,
                        "data": select_fields(body, fields) if status == 200 else None,
                        "error": body.get("error") if status != 200 else None})
    ok = sum(1 for r in results if r["status"] == 200)
    return jsonify({"count": len(results), "ok": ok, "failed": len(results) - ok,
                    "upstream_skipped": skipped, "results": results})


@app.errorhandler(HTTPException)
def json_http_error(exc: HTTPException):
    """404/405 gibi hatalar da API'nin geri kalanı gibi JSON döner (Flask varsayılanı HTML)."""
    response = jsonify({"error": exc.name})
    response.headers.extend(h for h in exc.get_headers() if h[0] == "Allow")
    return response, exc.code


if __name__ == "__main__":
    # Werkzeug debugger uzaktan kod çalıştırmaya izin verir; sadece FLASK_DEBUG=1 ile aç.
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")