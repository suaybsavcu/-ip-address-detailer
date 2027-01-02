# IP Address Detailer (IP Adresi Detaylandırıcı)

Bu proje, Flask kullanarak geliştirilmiş basit ve hızlı bir IP sorgulama API'sidir. `ipinfo.io` servisini kullanarak verilen bir IP adresinin coğrafi ve ağ bilgilerini getirir. 

En önemli özelliği, **In-Memory Caching (Önbellekleme)** sistemine sahip olmasıdır. Aynı IP adresi tekrar sorgulandığında, dış servise istek atmak yerine hafızadaki veriyi döndürür. Bu sayede hem hız kazanır hem de API limitlerini korur.

## 🚀 Özellikler

* **IP Sorgulama:** Herhangi bir IP adresi için lokasyon ve servis sağlayıcı bilgisi.
* **Önbellekleme (Caching):** Daha önce sorgulanan IP'leri hafızada tutar. Önbellek süreli (TTL, varsayılan 1 saat) ve boyutu sınırlıdır (varsayılan 1024 kayıt, en eski kullanılan atılır); `CACHE_TTL_SECONDS` ve `CACHE_MAX_SIZE` ortam değişkenleriyle ayarlanır.
* **JSON Çıktısı:** Sonuçları standart JSON formatında verir.
* **Önbellek başlığı:** `/api/<ip>` ve `/api/me` başarılı yanıtlarında `X-Cache: HIT` (önbellekten) ya da `X-Cache: MISS` (ipinfo.io'dan yeni alındı) başlığı döner; hata yanıtlarında bu başlık yoktur. `curl -i http://127.0.0.1:5000/api/8.8.8.8` ile görülebilir.
* **Toplu Sorgu:** `POST /api/batch` ile tek istekte birden fazla IP.
* **Alan seçimi:** `?fields=` parametresiyle (`/api/<ip>`, `/api/me` ve `/api/batch`'te her sonucun `data` alanı) yalnızca istenen alanlar döner; `ip` her zaman eklenir. Yanıtta bulunmayan alanlar `missing_fields` içinde listelenir. Önbellekteki kayıt değişmez, farklı alan seçimleri aynı önbellek kaydını kullanır.

* **Kendi IP'n:** `GET /api/me` istemcinin kendi IP'sini sorgular (proxy arkasında `TRUST_PROXY=1`).
* **Hızlı Yanıt:** Tekrarlayan isteklerde anında yanıt döner.
* **İstemci Başına Hız Sınırı:** `RATE_LIMIT_PER_MINUTE=30` verilirse her istemci (IP; proxy arkasında `TRUST_PROXY=1` ile `X-Forwarded-For`) son 60 saniyede en fazla 30 `/api/*` isteği yapabilir; fazlası ipinfo.io'ya gitmeden `429` ve `Retry-After` başlığıyla döner. Kayan pencere bellek içidir (önbellek gibi tek worker varsayar); `/health` ve `/metrics` sınırlanmaz. Varsayılan `0` = kapalı.
* **Kota Koruması:** `192.168.x.x`, `127.0.0.1`, `::1` gibi internette yönlendirilemeyen adresler `422` döner; ipinfo.io kotası boşa harcanmaz.
* **Loglama:** Önbellek isabet/ıskaları ve ipinfo.io çağrıları (durum kodu, gecikme ms) `logging` ile yazılır; seviye `LOG_LEVEL` ortam değişkeniyle seçilir (varsayılan `INFO`, önbellek isabetleri `DEBUG`). Token loglara yazılmaz; ipinfo.io'ya URL parametresi olarak değil `Authorization: Bearer` başlığıyla gönderilir.
* **Ayar Doğrulama:** `CACHE_MAX_SIZE`, `CACHE_TTL_SECONDS`, `MAX_BATCH_SIZE` pozitif sayı, `RATE_LIMIT_PER_MINUTE` 0 ya da pozitif tam sayı, `LOG_LEVEL` `DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL` olmalı; geçersiz bir değerde (ör. `CACHE_MAX_SIZE=abc`) uygulama başlarken değişken adını ve değeri söyleyen bir `ConfigError` ile durur.
* **Girdi Doğrulama:** Geçersiz IP'ler `400` döner ve dış servise gönderilmez. IPv6 adresleri standart biçime çevrilir (`2001:DB8::0001` ve `2001:db8::1` aynı önbellek kaydını kullanır). IPv4-mapped IPv6 adresleri IPv4'e çevrilir (`::ffff:8.8.8.8` → `8.8.8.8`); böylece çift yığınlı (dual-stack) sunucularda `/api/me` IPv4 istemcileri doğru sorgular.

## ⚠️ Hata Kodları

| Kod | Durum |
|---|---|
| `400` | Geçersiz IP adresi |
| `404` / `405` | Bilinmeyen adres ya da yanlış HTTP metodu |
| `422` | Herkese açık olmayan adres (özel, loopback, link-local, multicast, ayrılmış); dış servise gönderilmez |
| `429` | ipinfo.io istek limiti aşıldı (ipinfo `Retry-After` gönderdiyse aynı başlık iletilir) ya da `RATE_LIMIT_PER_MINUTE` istemci sınırı doldu (`Retry-After` saniye cinsinden) |
| `502` | ipinfo.io beklenmeyen bir hata ya da geçersiz (JSON olmayan) yanıt döndürdü |
| `503` | ipinfo.io'ya ulaşılamadı (ağ hatası / zaman aşımı), `IPINFO_TOKEN` tanımlı değil ya da token geçersiz (401/403) |

## 🛠️ Kurulum

Projeyi bilgisayarınızda çalıştırmak için aşağıdaki adımları izleyin.

1.  **Depoyu Klonlayın:**
    ```bash
    git clone https://github.com/suaybsavcu/-ip-address-detailer.git
    cd -ip-address-detailer
    ```

2.  **Gerekli Kütüphaneleri Yükleyin:**
    Python ve pip'in yüklü olduğundan emin olun, ardından:
    ```bash
    pip install -r requirements.txt
    ```

3.  **Uygulamayı Çalıştırın:**
    ```bash
    python main.py
    # Geliştirme sırasında Flask debug modu (sadece yerelde kullanın):
    FLASK_DEBUG=1 python main.py
    # Önbellek isabetlerini de görmek için:
    LOG_LEVEL=DEBUG python main.py
    ```
    Debug modu varsayılan olarak kapalıdır; Werkzeug debugger'ı açık bir sunucu uzaktan kod çalıştırmaya izin verir.

4.  **Sunucuda (production) çalıştırma:**
    `python main.py` Flask'ın geliştirme sunucusunu açar; sunucuda bunun yerine gunicorn kullanın (Linux / macOS; requirements ile kurulur):
    ```bash
    IPINFO_TOKEN=token_buraya gunicorn -w 1 --threads 4 -b 0.0.0.0:8000 main:app
    # nginx / load balancer arkasındaysa istemci IP'si için:
    TRUST_PROXY=1 IPINFO_TOKEN=token_buraya gunicorn -w 1 --threads 4 -b 127.0.0.1:8000 main:app
    ```
    Önbellek ve `/health` istatistikleri süreç belleğinde tutulur; her gunicorn worker'ı (`-w`) kendi ayrı önbelleğini tutar ve aynı IP her worker'da ayrıca ipinfo.io'ya gider. Bu yüzden tek worker + birden çok thread (`--threads`) önerilir; önbellek ve ipinfo.io istatistikleri (`/health`, `/metrics`) kilitli olduğu için thread'ler arasında güvenle paylaşılır, eşzamanlı isteklerde sayım kaybolmaz.

## 📖 Kullanım

Uygulama çalıştıktan sonra tarayıcınızdan veya Postman gibi bir araçtan istek atabilirsiniz.

**Endpoint:**
`GET /api/<ip_adresi>`

**Örnek İstek:**
Tarayıcınıza şunu yazın:
`http://127.0.0.1:5000/api/8.8.8.8`

**Alan seçimi:**
`http://127.0.0.1:5000/api/8.8.8.8?fields=country,asn`

```json
{"ip": "8.8.8.8", "country": "United States", "asn": "AS15169"}
```

**Kendi IP'n:**
`GET /api/me` isteği yapan istemcinin IP'sini sorgular (önbellek, doğrulama ve hata kodları `/api/<ip>` ile aynı). Yerelde `127.0.0.1` üzerinden çağrılırsa adres herkese açık olmadığı için `422` döner. Servis nginx / load balancer gibi bir ters proxy arkasındaysa `TRUST_PROXY=1` ile `X-Forwarded-For` başlığındaki ilk adres kullanılır; bu başlık istemci tarafından uydurulabildiği için varsayılan olarak yok sayılır.

**Sağlık kontrolü:**
`GET /health` servisin ayakta olduğunu, önbellek istatistiklerini ve ipinfo.io çağrı istatistiklerini (`upstream`: çağrı ve hata sayısı, hata oranı, ortalama / maks. gecikme, son hata) döner. Önbellekten dönen sorgular `upstream.calls` içinde sayılmaz; `cache.size` yalnızca süresi dolmamış kayıtları sayar:

```json
{"status": "ok", "token_configured": true,
 "cache": {"size": 1, "max_size": 1024, "ttl_seconds": 3600.0, "hits": 1, "misses": 1, "hit_rate": 0.5},
 "upstream": {"calls": 1, "errors": 0, "error_rate": 0.0, "avg_latency_ms": 85.3, "max_latency_ms": 85.3, "last_error": null}}
```

**Prometheus metrikleri:**
`GET /metrics` aynı istatistikleri Prometheus'un kazıyabileceği metin biçiminde döner (`text/plain; version=0.0.4`): `ipdetailer_cache_hits_total`, `ipdetailer_cache_misses_total`, `ipdetailer_cache_size`, `ipdetailer_cache_max_size`, `ipdetailer_upstream_calls_total`, `ipdetailer_upstream_errors_total`, `ipdetailer_upstream_latency_ms_sum`, `ipdetailer_upstream_latency_ms_max` (henüz ipinfo.io çağrısı yoksa yazılmaz) ve `ipdetailer_token_configured`. Sayaçlar süreç başından beri birikir; ortalama gecikme Prometheus'ta `rate(ipdetailer_upstream_latency_ms_sum[5m]) / rate(ipdetailer_upstream_calls_total[5m])` ile hesaplanır. Metrikler de süreç belleğinde tutulduğu için birden çok worker'da her worker kendi değerlerini verir (bkz. üretim notu).

```bash
curl http://127.0.0.1:5000/metrics
```

**Toplu sorgu:**
`POST /api/batch` tek istekte birden fazla IP sorgular (varsayılan en fazla 50, `MAX_BATCH_SIZE` ile ayarlanır; fazlası `413`). Her IP'nin kendi durum kodu vardır, biri hatalıysa diğerleri yine döner; tekrarlanan adresler önbellek sayesinde servise bir kez gider. ipinfo.io bir kez `429` ya da `503` döndürürse (limit aşımı, ağ hatası/zaman aşımı, token sorunu) kalan önbellek dışı IP'ler için servise tekrar gidilmez; aynı hata döner ve atlanan IP sayısı `upstream_skipped` alanında raporlanır. Böylece servis çökmüşken 50 IP'lik bir istek 50 kez zaman aşımı beklemez.

```bash
curl -X POST http://127.0.0.1:5000/api/batch \
     -H "Content-Type: application/json" \
     -d '{"ips": ["8.8.8.8", "192.168.1.1"]}'
```

```json
{"count": 2, "ok": 1, "failed": 1, "upstream_skipped": 0,
 "results": [{"query": "8.8.8.8", "status": 200, "data": {"ip": "8.8.8.8", "...": "..."}, "error": null},
             {"query": "192.168.1.1", "status": 422, "data": null, "error": "Herkese açık olmayan IP adresi (özel)"}]}
```

Toplu sorguda da `?fields=` kullanılabilir; her başarılı sonucun `data` alanında yalnızca istenen alanlar (ve `ip`) döner:

```bash
curl -X POST "http://127.0.0.1:5000/api/batch?fields=country" \
     -H "Content-Type: application/json" \
     -d '{"ips": ["8.8.8.8", "1.1.1.1"]}'
```

## 🧪 Testler

Testler ipinfo.io'yu taklit eder; ağ bağlantısı veya token gerekmez.

```bash
python -m pytest -q
```

## 🔑 API Anahtarı

[ipinfo.io](https://ipinfo.io) üzerinden ücretsiz bir token alın ve `IPINFO_TOKEN` ortam değişkeni olarak tanımlayın (token koda yazılmaz):

```bash
# Linux / macOS
export IPINFO_TOKEN=token_buraya
# Windows (PowerShell)
$env:IPINFO_TOKEN="token_buraya"
```

Token tanımlı değilse servis ipinfo.io'ya istek atmaz, `503` ve `"IPINFO_TOKEN ortam değişkeni tanımlı değil"` döner (önbellekteki sonuçlar yine döner). `GET /health` çıktısındaki `token_configured` alanı token'ın tanımlı olup olmadığını gösterir.
