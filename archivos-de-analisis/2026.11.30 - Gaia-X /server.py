from datetime import datetime, timezone
import http.server
import json
import re
import socketserver
import ssl
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET

PORT = 8080

# 1. Escenario DEMO fijado para el reto Gaia-X (A-3 Chiva)
DEMO_SCENARIO = {
    "location": {
        "zone_id": "CV-KM-42-TALUD",
        "name": "Talud A-3 Tramo Crítico (Escenario Simulado DANA)",
        "coordinates": {"lat": 39.4699, "lon": -0.5211},
    },
    "static_features": {
        "lithology": (
            "Margas yesíferas y arcillas compactadas (Formación Terciaria)"
        ),
        "permeability_level": "Baja - Muy saturable",
        "slope_gradient_degrees": 28.5,
        "historical_landslide_record": True,
        "flood_zone_risk_T100": True,
    },
    "simulated_weather": {
        "source": "AVAMET MeteoXarxa (Demo Injection)",
        "station_id": "VAL-CHIVA-01",
        "precipitation_last_hour_mm": 64.2,
        "precipitation_accumulated_24h_mm": 182.0,
        "alert_level": "RED",
    },
}

# 2. Caché en memoria para la red colaborativa de aficionados (Meteoclimatic)
METEOCLIMATIC_CACHE = {
    "source": "Meteoclimatic (Red Abierta de Aficionados)",
    "station_code": "ESVAL46000001",
    "station_name": "Valencia - Litoral / Huerta",
    "precipitation_today_mm": 0.0,
    "temperature_celsius": 17.2,
    "humidity_percent": 68,
    "status": "INITIALIZED_STANDBY",
    "last_update": datetime.now(timezone.utc).isoformat(),
}


def actualizar_feed_meteoclimatic_background():
  """Hilo en segundo plano: consulta periódicamente Meteoclimatic sin bloquear el servidor HTTP."""
  global METEOCLIMATIC_CACHE

  url = "https://www.meteoclimatic.net/feed/rss/es"
  req = urllib.request.Request(
      url,
      headers={
          "User-Agent": (
              "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
          )
      },
  )

  ctx = ssl.create_default_context()
  ctx.check_hostname = False
  ctx.verify_mode = ssl.CERT_NONE

  while True:
    try:
      with urllib.request.urlopen(req, timeout=5, context=ctx) as response:
        xml_content = response.read()
        root = ET.fromstring(xml_content)

        for item in root.findall("./channel/item"):
          title = item.findtext("title", "")
          desc = item.findtext("description", "")

          if any(k in title for k in ("Valencia", "València", "ESVAL")):
            code = title.split("-")[0].strip() if "-" in title else "ESVAL"
            precip = 0.0
            temp = METEOCLIMATIC_CACHE["temperature_celsius"]
            hum = METEOCLIMATIC_CACHE["humidity_percent"]

            precip_match = re.search(
                r"Precipita[a-zó]*:\s*([0-9.,]+)\s*mm", desc
            )
            if precip_match:
              precip = float(precip_match.group(1).replace(",", "."))

            temp_match = re.search(r"Temp[a-z]*:\s*([0-9.,-]+)\s*º?C", desc)
            if temp_match:
              temp = float(temp_match.group(1).replace(",", "."))

            hum_match = re.search(r"Humedad:\s*([0-9]+)\s*%", desc)
            if hum_match:
              hum = int(hum_match.group(1))

            METEOCLIMATIC_CACHE.update({
                "station_code": code,
                "station_name": title,
                "precipitation_today_mm": precip,
                "temperature_celsius": temp,
                "humidity_percent": hum,
                "status": "LIVE_FEED_SYNCED",
                "last_update": datetime.now(timezone.utc).isoformat(),
            })
            print(f"[METEOCLIMATIC] Datos sincronizados en vivo: {title}")
            break
    except Exception as e:
      print(f"[METEOCLIMATIC] Aviso de red ({e}). Manteniendo datos en caché.")
      METEOCLIMATIC_CACHE["status"] = "CACHE_PRESERVED"

    # Espera 10 minutos entre consultas al feed para no saturar
    time.sleep(600)


class DataAssetHandler(http.server.BaseHTTPRequestHandler):

  def do_GET(self):
    try:
      if self.path in ("/", "/health"):
        self._respond_json({
            "status": "UP",
            "service": "Equipo 2 - Dual OpenData Provider",
            "endpoints": [
                "/api/v1/georisk (Combined)",
                "/api/v1/georisk/demo",
                "/api/v1/georisk/real",
            ],
        })
        return

      if self.path == "/api/v1/georisk/demo":
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "scenario": "CRITICAL_DEMO",
            "data": DEMO_SCENARIO,
        }
        self._respond_json(payload)
        return

      if self.path == "/api/v1/georisk/real":
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "scenario": "LIVE_AMATEUR_NETWORK",
            "feed": METEOCLIMATIC_CACHE,
        }
        self._respond_json(payload)
        return

      # Endpoint principal combinado para EUNOMIA
      if self.path in ("/api/v1/georisk", "/data"):
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "location": DEMO_SCENARIO["location"],
            "static_features": DEMO_SCENARIO["static_features"],
            "live_amateur_weather": METEOCLIMATIC_CACHE,
            "demo_critical_injection": DEMO_SCENARIO["simulated_weather"],
        }
        self._respond_json(payload)
        return

      self.send_response(404)
      self.send_header("Content-Type", "application/json; charset=utf-8")
      self.end_headers()
      self.wfile.write(b'{"error": "Endpoint no valido"}')

    except Exception as err:
      self.send_response(500)
      self.send_header("Content-Type", "application/json; charset=utf-8")
      self.end_headers()
      self.wfile.write(
          json.dumps({"error": f"Fallo interno: {str(err)}"}).encode("utf-8")
      )

  def _respond_json(self, data):
    response_bytes = json.dumps(data, indent=2, ensure_ascii=False).encode(
        "utf-8"
    )
    self.send_response(200)
    self.send_header("Content-Type", "application/json; charset=utf-8")
    self.send_header("Access-Control-Allow-Origin", "*")
    self.end_headers()
    self.wfile.write(response_bytes)

  def log_message(self, format, *args):
    print(f"[HTTP] {self.address_string()} - {args[0]}")


if __name__ == "__main__":
  # Iniciar el worker de Meteoclimatic como daemon independiente
  worker = threading.Thread(
      target=actualizar_feed_meteoclimatic_background, daemon=True
  )
  worker.start()

  with socketserver.TCPServer(("", PORT), DataAssetHandler) as httpd:
    print(f"==================================================")
    print(f" Servidor BLINDADO con Cache Background ACTIVO")
    print(f" Endpoint: http://localhost:{PORT}/api/v1/georisk")
    print(f"==================================================")
    httpd.serve_forever()