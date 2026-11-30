
import requests
import json
import re

from pathlib import Path
from datetime import datetime
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, parse_qs

# ============================================================
# CONFIGURACION
# ============================================================

URL = "https://www.avamet.org/mxo-mxo-prec.php"

CARPETA = Path(__file__).resolve().parent

ARCHIVO_JSON = CARPETA / "avamet_precipitacion.json"
ARCHIVO_HTML = CARPETA / "avamet_precipitacion_respuesta.html"

# ------------------------------------------------------------
# FILTRO GEOGRAFICO
# ------------------------------------------------------------

# None = todas las estaciones
# Opciones: "Alicante", "Valencia", "Castellón"

FILTRO_PROVINCIA = None

# None = todas las comunidades
FILTRO_COMUNIDAD = None

# ------------------------------------------------------------
# MEDICION PRINCIPAL
# ------------------------------------------------------------

# Opciones:
# precipitacion_dia
# precipitacion_1h
# precipitacion_4h
# precipitacion_8h
# precipitacion_12h
# precipitacion_24h
# precipitacion_48h
# precipitacion_72h
# precipitacion_mes
# precipitacion_anio

MEDICION_PRINCIPAL = "precipitacion_dia"

# ============================================================
# CATALOGO GEOGRAFICO INICIAL
# ============================================================

MUNICIPIOS = {

    "castellfort": {
        "provincia": "Castellón",
        "comunidad": "Comunidad Valenciana"
    },

    "agost": {
        "provincia": "Alicante",
        "comunidad": "Comunidad Valenciana"
    },

    "san vicente del raspeig": {
        "provincia": "Alicante",
        "comunidad": "Comunidad Valenciana"
    },

    "alicante": {
        "provincia": "Alicante",
        "comunidad": "Comunidad Valenciana"
    },

    "valencia": {
        "provincia": "Valencia",
        "comunidad": "Comunidad Valenciana"
    },

    "castellon de la plana": {
        "provincia": "Castellón",
        "comunidad": "Comunidad Valenciana"
    }
}

# ============================================================
# COLUMNAS DE AVAMET
# ============================================================

COLUMNAS = [
    "precipitacion_dia",
    "intensidad",
    "tipo_lluvia",
    "precipitacion_mes",
    "precipitacion_anio",
    "precipitacion_1h",
    "precipitacion_4h",
    "precipitacion_8h",
    "precipitacion_12h",
    "precipitacion_24h",
    "precipitacion_48h",
    "precipitacion_72h"
]

NOMBRES_MEDICIONES = {
    "precipitacion_dia": "Precipitación acumulada del día",
    "precipitacion_1h": "Precipitación acumulada de 1 hora",
    "precipitacion_4h": "Precipitación acumulada de 4 horas",
    "precipitacion_8h": "Precipitación acumulada de 8 horas",
    "precipitacion_12h": "Precipitación acumulada de 12 horas",
    "precipitacion_24h": "Precipitación acumulada de 24 horas",
    "precipitacion_48h": "Precipitación acumulada de 48 horas",
    "precipitacion_72h": "Precipitación acumulada de 72 horas",
    "precipitacion_mes": "Precipitación acumulada del mes",
    "precipitacion_anio": "Precipitación acumulada del año"
}

# ============================================================
# FUNCIONES
# ============================================================

def normalizar(texto):

    import unicodedata

    texto = str(texto or "").strip().lower()

    texto = unicodedata.normalize("NFD", texto)

    texto = "".join(
        c for c in texto
        if unicodedata.category(c) != "Mn"
    )

    return " ".join(texto.split())


def obtener_geografia(nombre):

    clave = normalizar(nombre)

    return MUNICIPIOS.get(clave)


def obtener_sensor_id(enlace):

    parametros = parse_qs(urlparse(enlace).query)

    return parametros.get("id", [None])[0]


def convertir_valor(texto):

    texto = str(texto or "").strip()

    texto = texto.replace(",", ".")
    texto = texto.replace(" ", "")

    if texto in ("", "-", "--", "N/D"):
        return None

    try:
        return float(texto)

    except ValueError:
        return None


def obtener_texto(celda):

    texto = celda.get_text(" ", strip=True)

    if texto:
        return texto

    for elemento in celda.find_all(["img", "i"]):

        valor = (
            elemento.get("alt")
            or elemento.get("title")
        )

        if valor:
            return valor

    return None


# ============================================================
# CONSULTAR AVAMET
# ============================================================

def consultar_avamet():

    print("Consultando AVAMET...")

    cabeceras = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
        )
    }

    respuesta = requests.get(
        URL,
        headers=cabeceras,
        timeout=40
    )

    print("Estado HTTP:", respuesta.status_code)

    respuesta.raise_for_status()

    ARCHIVO_HTML.write_text(
        respuesta.text,
        encoding="utf-8"
    )

    return respuesta.text


# ============================================================
# EXTRAER ESTACIONES
# ============================================================

def extraer_estaciones(html):

    soup = BeautifulSoup(html, "html.parser")

    tablas = soup.find_all("table")

    print("Tablas encontradas:", len(tablas))

    estaciones = []

    territorio = "No especificado"

    for tabla in tablas:

        for fila in tabla.find_all("tr"):

            celdas = fila.find_all(
                ["td", "th"],
                recursive=False
            )

            if not celdas:
                continue

            enlaces = fila.find_all("a", href=True)

            # Detectar territorio
            if len(celdas) == 1 and not enlaces:

                texto = celdas[0].get_text(
                    " ",
                    strip=True
                )

                if texto:
                    territorio = texto

                continue

            # Buscar enlace de estación
            enlace_estacion = None

            for enlace in enlaces:

                if enlace.get_text(strip=True):

                    enlace_estacion = enlace
                    break

            if enlace_estacion is None:
                continue

            nombre = enlace_estacion.get_text(
                " ",
                strip=True
            )

            enlace = urljoin(
                URL,
                enlace_estacion.get("href", "")
            )

            sensor_id = obtener_sensor_id(enlace)

            if not sensor_id:
                continue

            # Geografía
            geografia = obtener_geografia(nombre)

            if FILTRO_PROVINCIA:

                if not geografia:
                    continue

                if normalizar(geografia["provincia"]) != normalizar(
                    FILTRO_PROVINCIA
                ):
                    continue

            if FILTRO_COMUNIDAD:

                if not geografia:
                    continue

                if normalizar(geografia["comunidad"]) != normalizar(
                    FILTRO_COMUNIDAD
                ):
                    continue

            # Valores de la tabla
            valores = [
                obtener_texto(celda)
                for celda in celdas[1:]
            ]

            if len(valores) < len(COLUMNAS):
                continue

            datos = {}

            for i, columna in enumerate(COLUMNAS):

                valor = valores[i]

                if columna in ("intensidad", "tipo_lluvia"):
                    datos[columna] = valor
                else:
                    datos[columna] = convertir_valor(valor)

            # Seleccionar medición
            valor_principal = datos.get(MEDICION_PRINCIPAL)

            nombre_medicion = NOMBRES_MEDICIONES.get(
                MEDICION_PRINCIPAL,
                "Precipitación"
            )

            registro = {

                "fuente": "AVAMET",

                "localizacion": nombre,

                "sensor_id": sensor_id,

                "latitud": None,

                "longitud": None,

                "medicion": {

                    "nombre": nombre_medicion,

                    "tipo": "precipitacion",

                    "valor": valor_principal,

                    "unidad": "mm",

                    "dato": (
                        f"{valor_principal} mm"
                        if valor_principal is not None
                        else None
                    )
                },

                "hora": None,

                "status": (
                    "sin_dato"
                    if valor_principal is None
                    else "normal"
                )
            }

            estaciones.append(registro)

    return estaciones


# ============================================================
# GUARDAR JSON
# ============================================================

def guardar_json(estaciones):

    with open(
        ARCHIVO_JSON,
        "w",
        encoding="utf-8"
    ) as archivo:

        json.dump(
            estaciones,
            archivo,
            ensure_ascii=False,
            indent=4
        )


# ============================================================
# PROGRAMA PRINCIPAL
# ============================================================

def main():

    print("=" * 65)
    print("EXTRACCION DE PRECIPITACIONES AVAMET")
    print("=" * 65)

    print("Medición:", MEDICION_PRINCIPAL)

    print("Provincia:", FILTRO_PROVINCIA or "Todas")

    print("Comunidad:", FILTRO_COMUNIDAD or "Todas")

    try:

        html = consultar_avamet()

        estaciones = extraer_estaciones(html)

        guardar_json(estaciones)

        print("\n" + "=" * 65)
        print("RESUMEN")
        print("=" * 65)

        print("Estaciones extraídas:", len(estaciones))

        print("Archivo JSON:", ARCHIVO_JSON)

        for estacion in estaciones[:15]:

            print("\n--------------------------------")

            print("Localización:", estacion["localizacion"])

            print("Sensor:", estacion["sensor_id"])

            print(
                "Medición:",
                estacion["medicion"]["nombre"]
            )

            print(
                "Valor:",
                estacion["medicion"]["dato"]
            )

            print("Estado:", estacion["status"])

        print("\nExtracción finalizada.")

    except requests.RequestException as error:

        print("\nERROR DE CONEXION:", error)

    except Exception as error:

        print("\nERROR GENERAL:", error)


if __name__ == "__main__":
    main()
