"""
SHACMAN EPC - Descarga de imágenes 2D (versión múltiple)
============================================================
Descarga TODAS las imágenes asociadas a cada código de pieza.
Para cada código:
  1. POST prditem/itempicdata.action con searcharray=[{"name":"i_ItemID","value":codigo}]
  2. Busca TODAS las rutas de imagen en la respuesta (puede haber varias)
  3. Descarga cada imagen con nombre: codigo-1.ext, codigo-2.ext, ...
  4. Guarda en el manifiesto la lista de rutas locales.

Uso:
    python descargador_imagenes.py [VIN_opcional]

Si se pasa un VIN, solo se procesan los códigos de ese VIN.
"""

from __future__ import annotations

import json
import mimetypes
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import requests

BASE = "http://124.115.230.51:7003/EPC"
SESIONES_DIR = Path("capturas_shacman/sesiones")
COOKIES_LEGACY = Path("capturas_shacman/cookies.json")

CHECKPOINTS_DIR = Path("salida_shacman/checkpoints")
MAESTRO_EXCEL = Path("salida_shacman/SHACMAN_maestro.xlsx")

IMAGENES_DIR = Path("salida_shacman/imagenes_2d")
IMAGENES_DIR.mkdir(parents=True, exist_ok=True)
MANIFEST_FILE = Path("salida_shacman/manifiesto_imagenes.jsonl")
MANIFEST_EXCEL = Path("salida_shacman/manifiesto_imagenes.xlsx")

HEADERS_COMUNES = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
}

MAX_WORKERS = 5  # reducir para no saturar
REINTENTOS = 3

_print_lock = threading.Lock()
_manifest_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg)


def obtener_una_sesion() -> requests.Session:
    archivo = None
    if SESIONES_DIR.exists():
        archivos = sorted(SESIONES_DIR.glob("cookies_*.json"))
        if archivos:
            archivo = archivos[-1]
    if archivo is None and COOKIES_LEGACY.exists():
        archivo = COOKIES_LEGACY
    if archivo is None:
        raise RuntimeError("No se encontraron cookies. Corre shacman_epc_capturador.py primero.")

    session = requests.Session()
    cookies = json.loads(archivo.read_text(encoding="utf-8"))
    for c in cookies:
        session.cookies.set(
            c["name"], c["value"],
            domain=c.get("domain", "").lstrip("."),
            path=c.get("path", "/"),
        )
    log(f" Usando sesión: {archivo.name}")

    resp = session.get(f"{BASE}/desktop/desktop.action", headers=HEADERS_COMUNES, timeout=30)
    if resp.status_code != 200 or "Sorry, Page Not Found" in resp.text or "usernametxt" in resp.text:
        raise RuntimeError(
            f"La sesión {archivo.name} parece expirada (status {resp.status_code}). "
            "Corre shacman_epc_capturador.py de nuevo para generar una sesión fresca."
        )
    return session


def cargar_codigos_unicos(vin_filtro: str | None = None) -> list[str]:
    """Carga códigos de pieza únicos, opcionalmente filtrando por VIN."""
    if vin_filtro:
        archivos = [CHECKPOINTS_DIR / f"checkpoint_{vin_filtro}.jsonl"]
        if not archivos[0].exists():
            # Intentar sin prefijo "checkpoint_"
            archivos = [CHECKPOINTS_DIR / f"{vin_filtro}.jsonl"]
            if not archivos[0].exists():
                print(f"[ERROR] No se encontró el archivo para el VIN: {vin_filtro}")
                return []
    else:
        archivos = list(CHECKPOINTS_DIR.glob("*.jsonl"))
        if not archivos and MAESTRO_EXCEL.exists():
            df = pd.read_excel(MAESTRO_EXCEL)
            return sorted(df["Codigo_Parte"].dropna().unique().tolist())

    codigos = set()
    for f in archivos:
        if not f.exists():
            continue
        for linea in f.read_text(encoding="utf-8-sig").splitlines():
            if not linea.strip():
                continue
            try:
                d = json.loads(linea)
            except json.JSONDecodeError:
                continue
            if d.get("Codigo_Parte"):
                codigos.add(d["Codigo_Parte"])
    return sorted(codigos)


def buscar_todas_rutas_imagen(obj) -> list[str]:
    """Busca recursivamente TODOS los strings que parezcan rutas de imagen."""
    rutas = []
    if isinstance(obj, dict):
        for v in obj.values():
            rutas.extend(buscar_todas_rutas_imagen(v))
    elif isinstance(obj, list):
        for item in obj:
            rutas.extend(buscar_todas_rutas_imagen(item))
    elif isinstance(obj, str):
        # Buscar cadenas que contengan "partpicture" o empiecen con "http"
        # o que tengan extensión de imagen común
        if ("partpicture" in obj.lower() or 
            obj.lower().startswith("http") or
            any(obj.lower().endswith(ext) for ext in ['.jpg', '.jpeg', '.png', '.gif', '.bmp'])):
            rutas.append(obj)
    return rutas


def consultar_rutas_imagen(session: requests.Session, codigo: str) -> list[str]:
    searcharray = json.dumps([{"name": "i_ItemID", "value": codigo}])
    for intento in range(REINTENTOS):
        try:
            resp = session.post(
                f"{BASE}/prditem/itempicdata.action",
                data={"searcharray": searcharray},
                headers={**HEADERS_COMUNES, "content-type": "application/x-www-form-urlencoded; charset=UTF-8"},
                timeout=30,
            )
            data = resp.json()
            resultlist = data.get("resultlist")
            if not resultlist:
                return []
            rutas = buscar_todas_rutas_imagen(resultlist)
            # Si no encontramos nada, intentar buscar en toda la respuesta
            if not rutas:
                rutas = buscar_todas_rutas_imagen(data)
            return rutas
        except (requests.RequestException, ValueError):
            time.sleep(0.5 * (intento + 1))
    return []


def descargar_imagen(session: requests.Session, drawpath: str, codigo: str, index: int) -> Path | None:
    """Descarga una imagen y la guarda como codigo-index.ext"""
    variantes_intento = [
        {"params": {"drawpath": drawpath}},
        {"url_manual": f"{BASE}/kms/file/getimg.action?drawpath={quote(drawpath, safe=':/()')}"},
        {"url_manual": f"{BASE}/kms/file/getimg.action?drawpath={drawpath.replace(' ', '%20')}"},
    ]
    for variante in variantes_intento:
        for intento in range(REINTENTOS):
            try:
                if "url_manual" in variante:
                    resp = session.get(variante["url_manual"], headers=HEADERS_COMUNES, timeout=60)
                else:
                    resp = session.get(f"{BASE}/kms/file/getimg.action", headers=HEADERS_COMUNES, timeout=60, **variante)
                if resp.status_code == 200 and resp.content:
                    content_type = resp.headers.get("content-type", "")
                    extension = mimetypes.guess_extension(content_type.split(";")[0].strip()) or ".jpg"
                    if index == 1:
                        nombre = f"{codigo}{extension}"
                    else:
                        nombre = f"{codigo}-{index}{extension}"
                    destino = IMAGENES_DIR / nombre
                    # Si ya existe, no sobrescribir (podría ser la misma imagen)
                    if destino.exists():
                        return destino
                    destino.write_bytes(resp.content)
                    return destino
            except requests.RequestException:
                time.sleep(0.5 * (intento + 1))
    return None


def ya_descargadas(codigo: str) -> list[Path]:
    """Devuelve todas las imágenes ya descargadas para este código."""
    return list(IMAGENES_DIR.glob(f"{codigo}*.*"))


def cargar_manifiesto_previo() -> dict:
    previos = {}
    if MANIFEST_FILE.exists():
        for linea in MANIFEST_FILE.read_text(encoding="utf-8").splitlines():
            if linea.strip():
                try:
                    r = json.loads(linea)
                    previos[r["Codigo_Parte"]] = r
                except json.JSONDecodeError:
                    continue
    return previos


def procesar_codigo(session: requests.Session, codigo: str, previos: dict) -> dict:
    # Verificar si ya tenemos imágenes descargadas
    existentes = ya_descargadas(codigo)
    if existentes:
        # Si ya tenemos al menos una, asumimos que ya están todas
        rutas_locales = [str(p) for p in existentes]
        return {
            "Codigo_Parte": codigo,
            "Estado": "YA_EXISTIA",
            "Rutas_Servidor": None,
            "Rutas_Locales": rutas_locales,
        }

    previo = previos.get(codigo)
    if previo and previo.get("Estado") == "SIN_IMAGEN":
        return previo

    # Si en el previo ya teníamos rutas de servidor pero falló la descarga,
    # reutilizamos esas rutas para reintentar
    if previo and previo.get("Estado") == "ERROR_DESCARGA" and previo.get("Rutas_Servidor"):
        rutas_servidor = previo["Rutas_Servidor"]
    else:
        rutas_servidor = consultar_rutas_imagen(session, codigo)
        if not rutas_servidor:
            return {
                "Codigo_Parte": codigo,
                "Estado": "SIN_IMAGEN",
                "Rutas_Servidor": [],
                "Rutas_Locales": [],
            }

    rutas_locales = []
    for i, drawpath in enumerate(rutas_servidor, start=1):
        destino = descargar_imagen(session, drawpath, codigo, i)
        if destino:
            rutas_locales.append(str(destino))
        else:
            log(f"  [ERROR] No se pudo descargar {codigo} - {drawpath}")

    if rutas_locales:
        estado = "OK"
    else:
        estado = "ERROR_DESCARGA"

    return {
        "Codigo_Parte": codigo,
        "Estado": estado,
        "Rutas_Servidor": rutas_servidor,
        "Rutas_Locales": rutas_locales,
    }


def main() -> None:
    # Leer VIN opcional desde argumentos
    vin_filtro = None
    if len(sys.argv) > 1:
        vin_filtro = sys.argv[1]
        print(f"🔍 Filtrando por VIN: {vin_filtro}")

    codigos = cargar_codigos_unicos(vin_filtro)
    if not codigos:
        print("No se encontraron códigos de pieza para procesar.")
        return

    previos = cargar_manifiesto_previo()
    print("=" * 60)
    print(f"SHACMAN EPC - Descarga de imágenes 2D (múltiples): {len(codigos)} códigos únicos")
    print("=" * 60)

    session = obtener_una_sesion()

    resultados = []
    contador = 0
    total = len(codigos)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futuros = {executor.submit(procesar_codigo, session, c, previos): c for c in codigos}
        for futuro in as_completed(futuros):
            r = futuro.result()
            resultados.append(r)
            contador += 1
            if contador % 10 == 0:
                log(f"  [{contador}/{total}] procesados")

    # Guardar el manifiesto completo (sobrescribir)
    with _manifest_lock:
        with open(MANIFEST_FILE, "w", encoding="utf-8") as fh:
            for r in resultados:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    # Generar Excel
    df_reporte = pd.DataFrame(resultados)
    df_reporte.to_excel(MANIFEST_EXCEL, index=False)

    print("\n" + "=" * 60)
    print("📊 Resumen de descarga:")
    print(df_reporte["Estado"].value_counts())
    print(f"📁 Manifiesto: {MANIFEST_EXCEL}")
    print(f"🖼️  Imágenes en: {IMAGENES_DIR}")
    print("✅ Proceso completado.")


if __name__ == "__main__":
    main()