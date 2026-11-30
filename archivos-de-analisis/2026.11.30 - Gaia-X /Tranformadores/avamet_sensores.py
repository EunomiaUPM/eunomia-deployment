
import requests
import json
import re
import os
import time

from datetime import datetime
from bs4 import BeautifulSoup

# ============================================================
# CONFIGURACION
# ============================================================

URL_AVAMET = "https://www.avamet.org/mxo-mxo.php?territori=c32"
URL_FICHA = "https://www.avamet.org/mxo_i.php?id="

ARCHIVO_DATOS = "avamet_sensores.json"
ARCHIVO_ESTACIONES = "estaciones_avamet.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
}

TIMEOUT = 25

# Umbrales de ejemplo configurables.
UMBRALES = {
    "temperatura": {
        "warning": 35,
        "critical": 40
    },
    "precipitacion": {
        "warning": 20,
        "critical": 40
    },
    "intensidad_lluvia": {
        "warning": 10,
        "critical": 30
    },
    "viento_maximo": {
        "warning": 60,
        "critical": 90
    }
}

NOMBRES_MEDICIONES = {
    "temperatura": "Temperatura actual",
    "temperatura_minima": "Temperatura mínima",
    "temperatura_maxima": "Temperatura máxima",
    "punto_rocio": "Punto de rocío",
    "sensacion_termica": "Sensación térmica",
    "humedad": "Humedad relativa",
    "precipitacion": "Precipitación acumulada",
    "intensidad_lluvia": "Intensidad de lluvia",
    "viento_actual": "Velocidad del viento",
    "viento_maximo": "Velocidad máxima del viento",
    "direccion_viento": "Dirección del viento"
}

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# CATALOGO DE ESTACIONES
# ============================================================

def cargar_catalogo():

    if os.path.exists(ARCHIVO_ESTACIONES):

        try:
            with open(ARCHIVO_ESTACIONES, "r", encoding="utf-8") as archivo:
                return json.load(archivo)

        except (json.JSONDecodeError, OSError):
            pass

    return {}


def guardar_catalogo(catalogo):

    with open(ARCHIVO_ESTACIONES, "w", encoding="utf-8") as archivo:
        json.dump(
            catalogo,
            archivo,
            ensure_ascii=False,
            indent=4
        )


# ============================================================
# CONVERSION DE COORDENADAS
# ============================================================

def convertir_decimal(grados, minutos, segundos, direccion):

    decimal = (
        float(grados)
        + float(minutos) / 60
        + float(str(segundos).replace(",", ".")) / 3600
    )

    if direccion.upper() in ("S", "W", "O"):
        decimal *= -1

    return round(decimal, 7)


# ============================================================
# OBTENER LATITUD Y LONGITUD
# ============================================================

def obtener_coordenadas(sensor_id, catalogo):

    if sensor_id in catalogo:

        estacion = catalogo[sensor_id]

        if (
            estacion.get("latitud") is not None
            and estacion.get("longitud") is not None
        ):
            return (
                estacion["latitud"],
                estacion["longitud"]
            )

    try:

        respuesta = session.get(
            URL_FICHA + sensor_id,
            timeout=TIMEOUT
        )

        respuesta.raise_for_status()

        soup = BeautifulSoup(
            respuesta.text,
            "html.parser"
        )

        texto = soup.get_text(" ", strip=True)

        patron = re.compile(
            r"""(\d{1,2})\s*[°º]\s*
            (\d{1,2})\s*['′]\s*
            ([\d.,]+)\s*["″]?\s*([NS])
            \s*[,;]\s*
            (\d{1,3})\s*[°º]\s*
            (\d{1,2})\s*['′]\s*
            ([\d.,]+)\s*["″]?\s*([EWO])""",
            re.IGNORECASE | re.VERBOSE
        )

        coincidencia = patron.search(texto)

        if not coincidencia:

            print("GPS no encontrado:", sensor_id)

            return None, None

        latitud = convertir_decimal(
            coincidencia.group(1),
            coincidencia.group(2),
            coincidencia.group(3),
            coincidencia.group(4)
        )

        longitud = convertir_decimal(
            coincidencia.group(5),
            coincidencia.group(6),
            coincidencia.group(7),
            coincidencia.group(8)
        )

        print(f"GPS: {latitud}, {longitud}")

        return latitud, longitud

    except requests.RequestException as error:

        print("Error obteniendo GPS:", sensor_id, error)

        return None, None


# ============================================================
# EXTRAER NUMEROS
# ============================================================

def obtener_numero(texto):

    if not texto:
        return None

    texto = texto.strip().replace(",", ".")

    coincidencia = re.search(
        r"-?\d+(?:\.\d+)?",
        texto
    )

    if coincidencia:

        try:
            return float(coincidencia.group())

        except ValueError:
            return None

    return None


# ============================================================
# CLASIFICAR RIESGO
# ============================================================

def clasificar(tipo, valor):

    if valor is None:
        return "unknown"

    reglas = UMBRALES.get(tipo)

    if not reglas:
        return "normal"

    if tipo == "temperatura":

        if valor >= reglas["critical"] or valor <= -2:
            return "critical"

        if valor >= reglas["warning"]:
            return "warning"

    else:

        if valor >= reglas["critical"]:
            return "critical"

        if valor >= reglas["warning"]:
            return "warning"

    return "normal"


# ============================================================
# HORA DE ACTUALIZACION
# ============================================================

def obtener_hora(soup):

    texto = soup.get_text(" ", strip=True)

    coincidencia = re.search(
        r"\d{2}-\d{2}-\d{4}\s+\d{2}:\d{2}",
        texto
    )

    if coincidencia:

        fecha = datetime.strptime(
            coincidencia.group(),
            "%d-%m-%Y %H:%M"
        )

        return fecha.isoformat()

    return datetime.now().astimezone().isoformat()


# ============================================================
# AGREGAR REGISTRO NORMALIZADO
# ============================================================

def agregar_registro(
    registros,
    localizacion,
    sensor_id,
    latitud,
    longitud,
    tipo,
    valor,
    unidad,
    hora
):

    if valor is None or valor == "":
        return

    nombre = NOMBRES_MEDICIONES.get(tipo, tipo)

    if isinstance(valor, (int, float)):
        dato = f"{valor:g} {unidad}"
    else:
        dato = f"{valor} {unidad}"

    registros.append({

        "fuente": "AVAMET",

        "localizacion": localizacion,

        "sensor_id": sensor_id,

        "latitud": latitud,

        "longitud": longitud,

        "medicion": {

            "nombre": nombre,

            "tipo": tipo,

            "valor": valor,

            "unidad": unidad,

            "dato": dato

        },

        "hora": hora,

        "status": clasificar(tipo, valor)

    })


# ============================================================
# CONSULTAR AVAMET
# ============================================================

def consultar_avamet():

    print("\nCONSULTANDO ESTACIONES AVAMET")
    print("=" * 60)

    catalogo = cargar_catalogo()

    registros = []

    try:

        respuesta = session.get(
            URL_AVAMET,
            timeout=TIMEOUT
        )

        respuesta.raise_for_status()

        soup = BeautifulSoup(
            respuesta.text,
            "html.parser"
        )

    except requests.RequestException as error:

        print("Error de conexion:", error)

        return [], 0

    hora = obtener_hora(soup)

    enlaces = soup.find_all(
        "a",
        href=re.compile(r"mxo_i\.php\?id=", re.IGNORECASE)
    )

    estaciones_procesadas = set()

    total_estaciones = 0

    for enlace in enlaces:

        coincidencia = re.search(
            r"[?&]id=([^&]+)",
            enlace.get("href", "")
        )

        if not coincidencia:
            continue

        sensor_id = coincidencia.group(1)

        if sensor_id in estaciones_procesadas:
            continue

        estaciones_procesadas.add(sensor_id)

        fila = enlace.find_parent("tr")

        if fila is None:
            continue

        celdas = fila.find_all("td")

        if len(celdas) < 13:
            continue

        localizacion = enlace.get_text(
            " ",
            strip=True
        )

        total_estaciones += 1

        print("\n----------------------------------------")
        print("ESTACION:", localizacion)
        print("ID:", sensor_id)

        # Coordenadas GPS
        latitud, longitud = obtener_coordenadas(
            sensor_id,
            catalogo
        )

        catalogo[sensor_id] = {

            "sensor_id": sensor_id,

            "localizacion": localizacion,

            "latitud": latitud,

            "longitud": longitud,

            "url": URL_FICHA + sensor_id

        }

        # Variables meteorologicas.
        mediciones = [

            (2, "temperatura", "°C"),

            (3, "temperatura_minima", "°C"),

            (4, "temperatura_maxima", "°C"),

            (5, "punto_rocio", "°C"),

            (6, "sensacion_termica", "°C"),

            (7, "humedad", "%"),

            (8, "precipitacion", "mm"),

            (10, "viento_actual", "km/h"),

            (12, "viento_maximo", "km/h")

        ]

        for indice, tipo, unidad in mediciones:

            valor = obtener_numero(
                celdas[indice].get_text(" ", strip=True)
            )

            agregar_registro(
                registros,
                localizacion,
                sensor_id,
                latitud,
                longitud,
                tipo,
                valor,
                unidad,
                hora
            )

        # Intensidad de lluvia.
        intensidad = obtener_numero(
            celdas[9].get_text(" ", strip=True)
        )

        agregar_registro(
            registros,
            localizacion,
            sensor_id,
            latitud,
            longitud,
            "intensidad_lluvia",
            intensidad,
            "mm/h",
            hora
        )

        # Direccion del viento: es un dato textual.
        direccion = celdas[11].get_text(
            " ",
            strip=True
        )

        agregar_registro(
            registros,
            localizacion,
            sensor_id,
            latitud,
            longitud,
            "direccion_viento",
            direccion,
            "cardinal",
            hora
        )

        time.sleep(0.15)

    guardar_catalogo(catalogo)

    return registros, total_estaciones


# ============================================================
# GUARDAR JSON
# ============================================================

def guardar_datos(datos):

    with open(
        ARCHIVO_DATOS,
        "w",
        encoding="utf-8"
    ) as archivo:

        json.dump(
            datos,
            archivo,
            ensure_ascii=False,
            indent=4
        )


# ============================================================
# MOSTRAR RESULTADOS EN CONSOLA
# ============================================================

def mostrar_resumen(datos, total_estaciones):

    criticos = [
        d for d in datos
        if d["status"] == "critical"
    ]

    advertencias = [
        d for d in datos
        if d["status"] == "warning"
    ]

    catalogo = cargar_catalogo()

    estaciones_con_gps = sum(
        1 for estacion in catalogo.values()
        if (
            estacion.get("latitud") is not None
            and estacion.get("longitud") is not None
        )
    )

    print("\n")
    print("=" * 70)
    print("RESUMEN DE MONITORIZACION AVAMET")
    print("=" * 70)

    print("Estaciones detectadas:", total_estaciones)

    print("Estaciones con GPS:", estaciones_con_gps)

    print("Estaciones sin GPS:", total_estaciones - estaciones_con_gps)

    print("Total de mediciones:", len(datos))

    print("Advertencias:", len(advertencias))

    print("Criticos:", len(criticos))

    print("\nDETALLE DE MEDICIONES")

    for dato in datos:

        medicion = dato["medicion"]

        print("\n----------------------------------------")

        print("Localizacion:", dato["localizacion"])

        print("Sensor:", dato["sensor_id"])

        print(
            "Coordenadas:",
            dato["latitud"],
            dato["longitud"]
        )

        print("Medicion:", medicion["nombre"])

        print("Tipo:", medicion["tipo"])

        print("Valor:", medicion["valor"])

        print("Unidad:", medicion["unidad"])

        print("Dato:", medicion["dato"])

        print("Hora:", dato["hora"])

        print("Estado:", dato["status"])

    print("\nARCHIVOS GENERADOS")

    print(ARCHIVO_DATOS)

    print(ARCHIVO_ESTACIONES)

    print("=" * 70)


# ============================================================
# EJECUCION PRINCIPAL
# ============================================================

if __name__ == "__main__":

    datos, total_estaciones = consultar_avamet()

    if datos:

        guardar_datos(datos)

        mostrar_resumen(
            datos,
            total_estaciones
        )

    else:

        print("No se pudieron obtener mediciones.")
