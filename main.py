import os

import requests
from flask import Flask, jsonify

app = Flask(__name__)
cache = {}
base_url = "https://api.ipinfo.io/lite/"
TOKEN = os.environ.get("IPINFO_TOKEN", "API-KEY")  # ipinfo.io token: buraya yaz ya da IPINFO_TOKEN tanımla

@app.route("/api/<ip>")
def get_ip_api(ip):
    if ip in cache:
        print(f"{ip} için sonuç ÖNBELLEKTEN bulundu!")
        return jsonify(cache[ip])
    
    print(f"{ip} için YENİ İSTEK yapılıyor...")
    response = requests.get(base_url + ip, params={"token": TOKEN}, timeout=10)
    if response.status_code != 200:
        return jsonify({"error": "IP bilgisi alınamadı", "status": response.status_code}), 502
    data = response.json()
    cache[ip] = data
    return jsonify(data)


if __name__ == "__main__":
    app.run(debug=True)