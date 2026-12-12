import ipaddress
import os

import requests
from flask import Flask, jsonify

app = Flask(__name__)
cache = {}
base_url = "https://api.ipinfo.io/lite/"
TOKEN = os.environ.get("IPINFO_TOKEN", "API-KEY")  # ipinfo.io token: buraya yaz ya da IPINFO_TOKEN tanımla

def normalize_ip(raw: str):
    """Geçerli bir IPv4/IPv6 adresini standart biçimde döndürür, geçersizse None.

    Örn. "2001:DB8::0001" -> "2001:db8::1". Böylece aynı adresin farklı yazımları
    önbellekte tek kayıt olur ve geçersiz girdiler dış servise hiç gitmez.
    """
    try:
        return str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        return None


@app.route("/api/<ip>")
def get_ip_api(ip):
    normalized = normalize_ip(ip)
    if normalized is None:
        return jsonify({"error": "Geçersiz IP adresi", "ip": ip}), 400
    ip = normalized

    if ip in cache:
        print(f"{ip} için sonuç ÖNBELLEKTEN bulundu!")
        return jsonify(cache[ip])
    
    print(f"{ip} için YENİ İSTEK yapılıyor...")
    try:
        response = requests.get(base_url + ip, params={"token": TOKEN}, timeout=10)
    except requests.RequestException:
        return jsonify({"error": "IP servisine ulaşılamadı"}), 503
    if response.status_code != 200:
        return jsonify({"error": "IP bilgisi alınamadı", "status": response.status_code}), 502
    data = response.json()
    cache[ip] = data
    return jsonify(data)


if __name__ == "__main__":
    app.run(debug=True)