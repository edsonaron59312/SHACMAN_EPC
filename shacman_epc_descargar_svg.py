"""
SHACMAN EPC - Fase 2: descarga de los diagramas .svg de despiece
====================================================================
Lee salida_shacman/manifiesto_svg_paths.jsonl (generado por
shacman_epc_capturar_svg_paths.py) y baja el .svg real de cada
Drawpath vía picView/dowfpath.action -- este endpoint NO requiere
conversationId (confirmado con los modelos 3D), así que alcanza con
UNA sesión válida y se puede paralelizar libremente.
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
import requests

BASE = "http://124.115.230.51:7003/EPC"
SESIONES_DIR = Path("capturas_shacman/sesiones")
COOKIES_LEGACY = Path("capturas_shacman/cookies.json")

RUTAS_MANIFEST = Path("salida_shacman/manifiesto_svg_paths.jsonl")
SVG_DIR = Path("salida_shacman/diagramas_svg")
SVG_DIR.mkdir(parents=True, exist_ok=True)
MANIFEST_FILE = Path("salida_shacman/manifiesto_svg.jsonl")
MANIFEST_EXCEL = Path("salida_shacman/manifiesto_svg.xlsx")

HEADERS_COMUNES = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
}

MAX_WORKERS = 10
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
    for c in json.loads(archivo.read_text(encoding="utf-8")):
        session.cookies.set(c["name"], c["value"], domain=c.get("domain", "").lstrip("."), path=c.get("path", "/"))
    log(f" Usando sesión: {archivo.name}")

    resp = session.get(f"{BASE}/desktop/desktop.action", headers=HEADERS_COMUNES, timeout=30)
    if resp.status_code != 200 or "Sorry, Page Not Found" in resp.text or "usernametxt" in resp.text:
        raise RuntimeError(f"La sesión {archivo.name} parece expirada. Corre shacman_epc_capturador.py de nuevo.")
    return session


def cargar_rutas_unicas() -> list[tuple[str, str]]:
    """(Codigo_Parte, Drawpath) únicos, solo los que sí tienen ruta."""
    vistos = {}
    for linea in RUTAS_MANIFEST.read_text(encoding="utf-8").splitlines():
        if not linea.strip():
            continue
        r = json.loads(linea)
        if r.get("Drawpath"):
            vistos[r["Codigo_Parte"]] = r["Drawpath"]
    return list(vistos.items())


def cargar_manifiesto_previo() -> dict:
    previos = {}
    if MANIFEST_FILE.exists():
        for linea in MANIFEST_FILE.read_text(encoding="utf-8").splitlines():
            if linea.strip():
                r = json.loads(linea)
                previos[r["Codigo_Parte"]] = r
    return previos


def ya_descargado(codigo: str) -> Path | None:
    coincidencias = list(SVG_DIR.glob(f"{codigo}.svg"))
    return coincidencias[0] if coincidencias else None


def descargar_svg(session: requests.Session, drawpath: str, codigo: str) -> Path | None:
    destino = SVG_DIR / f"{codigo}.svg"
    for intento in range(REINTENTOS):
        try:
            resp = session.post(
                f"{BASE}//picView/dowfpath.action",
                params={"t": int(time.time() * 1000), "file_path": drawpath},
                headers=HEADERS_COMUNES,
                timeout=60,
            )
            if resp.status_code == 200 and resp.content:
                destino.write_bytes(resp.content)
                return destino
        except requests.RequestException:
            time.sleep(0.5 * (intento + 1))
    return None


def procesar_pieza(session: requests.Session, codigo: str, drawpath: str, previos: dict) -> dict:
    existente = ya_descargado(codigo)
    if existente:
        return {"Codigo_Parte": codigo, "Estado": "YA_EXISTIA", "Drawpath": drawpath, "Ruta_Local": str(existente)}

    previo = previos.get(codigo)
    if previo and previo.get("Estado") == "ERROR_DESCARGA" and previo.get("Drawpath") == drawpath:
        pass  # reintentar los que fallaron antes (no los saltamos)

    destino = descargar_svg(session, drawpath, codigo)
    if destino:
        return {"Codigo_Parte": codigo, "Estado": "OK", "Drawpath": drawpath, "Ruta_Local": str(destino)}
    return {"Codigo_Parte": codigo, "Estado": "ERROR_DESCARGA", "Drawpath": drawpath, "Ruta_Local": None}


def main() -> None:
    rutas = cargar_rutas_unicas()
    previos = cargar_manifiesto_previo()
    print("=" * 60)
    print(f"SHACMAN EPC - Descarga de diagramas SVG: {len(rutas)} rutas únicas")
    print("=" * 60)

    session = obtener_una_sesion()

    contador = [0]
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futuros = {executor.submit(procesar_pieza, session, codigo, drawpath, previos): codigo
                    for codigo, drawpath in rutas}
        for futuro in as_completed(futuros):
            r = futuro.result()
            with _manifest_lock:
                with open(MANIFEST_FILE, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            contador[0] += 1
            if contador[0] % 50 == 0:
                log(f"  [...] {contador[0]}/{len(rutas)} procesados")

    historial_final = cargar_manifiesto_previo()
    df = pd.DataFrame(historial_final.values())
    df.to_excel(MANIFEST_EXCEL, index=False)
    print("\n" + "=" * 60)
    print(df["Estado"].value_counts())
    print(f" Manifiesto: {MANIFEST_EXCEL}")
    print(f" Diagramas en: {SVG_DIR}")


if __name__ == "__main__":
    main()