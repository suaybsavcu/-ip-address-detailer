# IP Address Detailer (IP Adresi Detaylandırıcı)

Bu proje, Flask kullanarak geliştirilmiş basit ve hızlı bir IP sorgulama API'sidir. `ipinfo.io` servisini kullanarak verilen bir IP adresinin coğrafi ve ağ bilgilerini getirir. 

En önemli özelliği, **In-Memory Caching (Önbellekleme)** sistemine sahip olmasıdır. Aynı IP adresi tekrar sorgulandığında, dış servise istek atmak yerine hafızadaki veriyi döndürür. Bu sayede hem hız kazanır hem de API limitlerini korur.

## 🚀 Özellikler

* **IP Sorgulama:** Herhangi bir IP adresi için lokasyon ve servis sağlayıcı bilgisi.
* **Önbellekleme (Caching):** Daha önce sorgulanan IP'leri hafızada tutar.
* **JSON Çıktısı:** Sonuçları standart JSON formatında verir.
* **Hızlı Yanıt:** Tekrarlayan isteklerde anında yanıt döner.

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
    ```

## 📖 Kullanım

Uygulama çalıştıktan sonra tarayıcınızdan veya Postman gibi bir araçtan istek atabilirsiniz.

**Endpoint:**
`GET /api/<ip_adresi>`

**Örnek İstek:**
Tarayıcınıza şunu yazın:
`http://127.0.0.1:5000/api/8.8.8.8`

## 🔑 API Anahtarı

[ipinfo.io](https://ipinfo.io) üzerinden ücretsiz bir token alın. `main.py` içinde `"API-KEY"` yazan yere yazabilir ya da (daha güvenli) ortam değişkeni olarak tanımlayabilirsiniz:

```bash
# Linux / macOS
export IPINFO_TOKEN=token_buraya
# Windows (PowerShell)
$env:IPINFO_TOKEN="token_buraya"
```

Gerçek token'ınızı içeren dosyayı GitHub'a yüklemeyin.
