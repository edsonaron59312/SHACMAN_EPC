"""
SHACMAN EPC - Descarga de modelos 3D (.iv3d) por pieza + edición
====================================================================
Para cada par único (código de pieza, edición) que aparece en los
checkpoints de árbol de estructura (checkpoint_<VIN>.jsonl):

  1. POST prditem/query3ddraw.action con {"mitem": codigo, "medition": edicion}
     -> el body devuelve un campo "model" con la ruta EXACTA en el
        servidor, ej:
            /home/sbom/mfile/svg/202309/Q4501240/B2/Q4501240 B.iv3d
        Si la pieza no tiene 3D, "model" viene como "" (string vacío).

  2. GET kms/file/getimg.action?drawpath=<ese "model" tal cual> -> binario .iv3d

--------------------------------------------------------------------
HALLAZGOS CLAVE (del análisis de query3ddraw_raw_SX003236.jsonl):
--------------------------------------------------------------------
- El nombre de archivo real NO siempre es "<codigo>.iv3d". En ~12% de
  los casos trae una letra de revisión pegada con espacio, ej:
      código: Q4501240        -> archivo real: "Q4501240 B.iv3d"
      código: 190003888620    -> archivo real: "190003888620 A.iv3d"
  Por eso NUNCA se reconstruye el nombre desde el código: siempre se
  usa el string "model" devuelto por el servidor, tal cual.

- El "YYYYMM" de la carpeta (fecha de generación del modelo) varía por
  pieza y no es adivinable -> hay que consultar el endpoint sí o sí,
  no se puede construir la ruta a mano.

- ~86% de las piezas SÍ tienen modelo 3D (vs. ~3.6% que tenían foto
  2D real) -> el 3D sale de CAD y es barato de generar para casi todo.

- Mismo bug de encoding que en 2D (espacio -> falla si no se codifica
  bien) -> se reutilizan las mismas 3 variantes de descarga.
"""

from __future__ import annotations

import json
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

MODELOS_DIR = Path("salida_shacman/modelos_3d")
MODELOS_DIR.mkdir(parents=True, exist_ok=True)

# Cache/registro de consultas ya hechas a query3ddraw.action, en el
# mismo formato jsonl que ya veníamos capturando (mitem/medition/status/body).
# Se lee CUALQUIER archivo que matchee este patrón para no re-consultar
# pares (codigo, edicion) que ya conocemos de corridas anteriores.
RAW_GLOB = "query3ddraw_raw_*.jsonl"
RAW_CACHE_FILE = Path("salida_shacman/query3ddraw_raw_cache.jsonl")  # donde se acumulan las consultas NUEVAS de esta corrida

MANIFEST_FILE = Path("salida_shacman/manifiesto_3d.jsonl")
MANIFEST_EXCEL = Path("salida_shacman/manifiesto_3d.xlsx")

HEADERS_COMUNES = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
}

MAX_WORKERS = 10
REINTENTOS = 3

_print_lock = threading.Lock()
_manifest_lock = threading.Lock()
_raw_cache_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg)


def obtener_una_sesion() -> requests.Session:
    """Usa la sesión MÁS RECIENTE (las viejas pueden haber expirado) y la
    valida antes de lanzar todo el lote, para no quemar miles de consultas
    contra una sesión muerta."""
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


def cargar_pares_unicos() -> list[tuple[str, str]]:
    """(codigo, edicion) únicos de todos los checkpoint_<VIN>.jsonl.
    La edición importa: el mismo código con distinta edición puede tener
    un modelo 3D distinto (o ninguno)."""
    fuentes = list(CHECKPOINTS_DIR.glob("checkpoint_*.jsonl"))
    pares = set()

    if not fuentes and MAESTRO_EXCEL.exists():
        df = pd.read_excel(MAESTRO_EXCEL)
        for _, row in df.iterrows():
            codigo = row.get("Codigo_Parte")
            edicion = row.get("Edicion")
            if pd.notna(codigo) and pd.notna(edicion):
                pares.add((str(codigo), str(edicion)))
        return sorted(pares)

    for f in fuentes:
        for linea in f.read_text(encoding="utf-8-sig").splitlines():
            linea = linea.strip()
            if not linea:
                continue
            try:
                d = json.loads(linea)
            except json.JSONDecodeError:
                continue
            codigo = d.get("Codigo_Parte")
            edicion = d.get("Edicion")
            if codigo and edicion:
                pares.add((codigo, edicion))
    return sorted(pares)


def cargar_cache_raw() -> dict[tuple[str, str], str]:
    """Lee TODOS los query3ddraw_raw_*.jsonl que encuentre (de corridas
    o capturas anteriores) + el cache acumulado propio, y arma un dict
    {(mitem, medition): model_path} ("" si se confirmó sin modelo).
    Esto evita re-consultar pares que ya conocemos."""
    cache: dict[tuple[str, str], str] = {}

    fuentes = list(Path("salida_shacman").glob(RAW_GLOB)) + list(Path(".").glob(RAW_GLOB))
    if RAW_CACHE_FILE.exists():
        fuentes.append(RAW_CACHE_FILE)

    vistos = set()
    for f in fuentes:
        if f in vistos or not f.exists():
            continue
        vistos.add(f)
        for i, linea in enumerate(f.read_text(encoding="utf-8-sig").splitlines(), start=1):
            linea = linea.strip()
            if not linea:
                continue
            try:
                d = json.loads(linea)
                body = json.loads(d["body"])
            except (json.JSONDecodeError, KeyError):
                log(f"  Línea {i} corrupta en {f.name}, se ignora")
                continue
            clave = (d["mitem"], d["medition"])
            cache[clave] = body.get("model") or ""
    return cache


def _guardar_en_cache_raw(mitem: str, medition: str, status: int, body_text: str) -> None:
    registro = {"mitem": mitem, "medition": medition, "status": status, "body": body_text}
    with _raw_cache_lock:
        with open(RAW_CACHE_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(registro, ensure_ascii=False) + "\n")


def consultar_modelo(session: requests.Session, codigo: str, edicion: str) -> str | None:
    """Devuelve la ruta 'model' (string, puede ser "") o None si falló la consulta.

    CONFIRMADO con HAR real (2026-08): el endpoint es picView/query3dDraw.action
    (no prditem/query3ddraw.action) y los parámetros son ac_mitem/ac_lv (no
    mitem/medition). Ejemplo real capturado:
        POST /EPC/picView/query3dDraw.action
        body: ac_mitem=SZ904000835&ac_lv=D.2
        -> {"model":"/home/sbom/mfile/svg/202312/SZ904000835/D2/SZ904000835.iv3d", ...}
    """
    for intento in range(REINTENTOS):
        try:
            resp = session.post(
                f"{BASE}/picView/query3dDraw.action",
                data={"ac_mitem": codigo, "ac_lv": edicion},
                headers={**HEADERS_COMUNES, "content-type": "application/x-www-form-urlencoded; charset=UTF-8"},
                timeout=30,
            )
            _guardar_en_cache_raw(codigo, edicion, resp.status_code, resp.text)
            data = resp.json()
            return data.get("model") or ""
        except (requests.RequestException, ValueError):
            time.sleep(0.5 * (intento + 1))
    return None


def descargar_modelo(session: requests.Session, drawpath: str, codigo: str) -> Path | None:
    """Descarga usando el drawpath EXACTO devuelto por el servidor (nunca
    reconstruido a partir del código), con 3 variantes de encoding por si
    trae espacios/paréntesis/etc."""
    variantes_intento = [
        {"params": {"drawpath": drawpath}},
        {"url_manual": f"{BASE}/kms/file/getimg.action?drawpath={quote(drawpath, safe=':/()')}"},
        {"url_manual": f"{BASE}/kms/file/getimg.action?drawpath={drawpath.replace(' ', '%20')}"},
    ]
    destino = MODELOS_DIR / f"{codigo}.iv3d"
    for variante in variantes_intento:
        for intento in range(REINTENTOS):
            try:
                if "url_manual" in variante:
                    resp = session.get(variante["url_manual"], headers=HEADERS_COMUNES, timeout=60)
                else:
                    resp = session.get(f"{BASE}/kms/file/getimg.action", headers=HEADERS_COMUNES, timeout=60, **variante)
                if resp.status_code == 200 and resp.content:
                    destino.write_bytes(resp.content)
                    return destino
            except requests.RequestException:
                time.sleep(0.5 * (intento + 1))
    return None


def ya_descargado(codigo: str) -> Path | None:
    destino = MODELOS_DIR / f"{codigo}.iv3d"
    return destino if destino.exists() else None


def cargar_manifiesto_previo() -> dict:
    previos = {}
    if MANIFEST_FILE.exists():
        for i, linea in enumerate(MANIFEST_FILE.read_text(encoding="utf-8-sig").splitlines(), start=1):
            linea = linea.strip()
            if not linea:
                continue
            try:
                r = json.loads(linea)
            except json.JSONDecodeError:
                log(f"  Línea {i} corrupta en manifiesto, se ignora: {linea[:80]!r}")
                continue
            previos[r["Codigo_Parte"]] = r
    return previos


def procesar_par(session: requests.Session, codigo: str, edicion: str,
                  previos: dict, cache_raw: dict) -> dict:
    existente = ya_descargado(codigo)
    if existente:
        return {"Codigo_Parte": codigo, "Edicion": edicion, "Estado": "YA_EXISTIA",
                "Ruta_Servidor": None, "Ruta_Local": str(existente)}

    previo = previos.get(codigo)
    if previo and previo.get("Estado") == "SIN_MODELO":
        return previo  # ya confirmado sin 3D, no repetir consulta

    clave = (codigo, edicion)
    if clave in cache_raw:
        drawpath = cache_raw[clave]  # puede ser "" (confirmado sin modelo) o una ruta real
    elif previo and previo.get("Estado") == "ERROR_DESCARGA" and previo.get("Ruta_Servidor"):
        drawpath = previo["Ruta_Servidor"]  # reintentar descarga directo, sin re-consultar
    else:
        drawpath = consultar_modelo(session, codigo, edicion)
        if drawpath is None:
            return {"Codigo_Parte": codigo, "Edicion": edicion, "Estado": "ERROR_CONSULTA",
                    "Ruta_Servidor": None, "Ruta_Local": None}

    if not drawpath:
        return {"Codigo_Parte": codigo, "Edicion": edicion, "Estado": "SIN_MODELO",
                "Ruta_Servidor": None, "Ruta_Local": None}

    destino = descargar_modelo(session, drawpath, codigo)
    if destino:
        return {"Codigo_Parte": codigo, "Edicion": edicion, "Estado": "OK",
                "Ruta_Servidor": drawpath, "Ruta_Local": str(destino)}
    else:
        return {"Codigo_Parte": codigo, "Edicion": edicion, "Estado": "ERROR_DESCARGA",
                "Ruta_Servidor": drawpath, "Ruta_Local": None}


def main() -> None:
    pares = cargar_pares_unicos()
    previos = cargar_manifiesto_previo()
    cache_raw = cargar_cache_raw()
    print("=" * 60)
    print(f"SHACMAN EPC - Descarga de modelos 3D: {len(pares)} pares (código, edición) únicos "
          f"({len(previos)} ya en el historial, {len(cache_raw)} consultas ya cacheadas)")
    print("=" * 60)

    session = obtener_una_sesion()

    contador = [0]
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futuros = {
            executor.submit(procesar_par, session, codigo, edicion, previos, cache_raw): (codigo, edicion)
            for codigo, edicion in pares
        }
        for futuro in as_completed(futuros):
            r = futuro.result()
            with _manifest_lock:
                with open(MANIFEST_FILE, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            contador[0] += 1
            if contador[0] % 50 == 0:
                log(f"  [...] {contador[0]}/{len(pares)} pares procesados")

    historial_final = cargar_manifiesto_previo()
    df_reporte = pd.DataFrame(historial_final.values())
    df_reporte.to_excel(MANIFEST_EXCEL, index=False)

    print("\n" + "=" * 60)
    print(df_reporte["Estado"].value_counts())
    print(f" Manifiesto: {MANIFEST_EXCEL}")
    print(f" Modelos en: {MODELOS_DIR}")
    print(f" Cache de consultas nuevas guardado en: {RAW_CACHE_FILE}")


if __name__ == "__main__":
    main()