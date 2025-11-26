import requests
from flask import Flask, jsonify

app = Flask(__name__)
cache = {}
base_url = "https://api.ipinfo.io/lite/"
token = "?token=3b53e14f65658f"

@app.route("/api/<ip>")
def get_ip_api(ip):
    if ip in cache:
        print(f"{ip} için sonuç ÖNBELLEKTEN bulundu!")
        return jsonify(cache[ip])
    
    print(f"{ip} için YENİ İSTEK yapılıyor...")
    url = base_url + ip + token
    response = requests.get(url)
    data = response.json()
    cache[ip] = data
    return jsonify(data)
if __name__ == "__main__":
    app.run(debug=True)