"""
SHACMAN EPC - Fase 1: capturar rutas DRAWPATH (diagramas .svg de despiece)
============================================================================
querySpdefTree.action (a diferencia de query3dDraw/itempicdata) SÍ requiere
un conversationId de sesión con VIN activo -> hay que recorrer cada VIN de
nuevo con su propia sesión (misma restricción que la producción: una
sesión = un VIN a la vez, varias sesiones en paralelo entre sí).

Para no repetir el costo completo del árbol, solo consulta los códigos que
YA sabemos que tienen hijos (aparecen como Codigo_Padre de alguna otra fila
en el checkpoint de ese VIN) -> esos son probablemente conjuntos/ensambles
con diagrama propio; una pieza hoja (tornillo, arandela) no suele tenerlo.

Guarda el resultado en manifiesto_svg_paths.jsonl: Codigo_Parte -> Drawpath
(o null si no tiene). El siguiente script (shacman_epc_descargar_svg.py)
lee este manifiesto y baja los .svg reales, sin depender de sesión.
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
CHECKPOINTS_DIR = Path("salida_shacman/checkpoints")
MANIFEST_FILE = Path("salida_shacman/manifiesto_svg_paths.jsonl")
MANIFEST_EXCEL = Path("salida_shacman/manifiesto_svg_paths.xlsx")

HEADERS_COMUNES = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
}

REINTENTOS = 3
_print_lock = threading.Lock()
_manifest_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg)


class SesionExpiradaError(Exception):
    pass


def descubrir_sesiones() -> list[Path]:
    sesiones = sorted(SESIONES_DIR.glob("cookies_*.json")) if SESIONES_DIR.exists() else []
    if not sesiones:
        raise RuntimeError("No se encontraron sesiones. Corre shacman_epc_capturador.py primero.")
    return sesiones


def nueva_sesion(archivo_cookies: Path) -> requests.Session:
    session = requests.Session()
    for c in json.loads(archivo_cookies.read_text(encoding="utf-8")):
        session.cookies.set(c["name"], c["value"], domain=c.get("domain", "").lstrip("."), path=c.get("path", "/"))
    return session


def extraer_codigo_busqueda(vin: str) -> str:
    vin_limpio = vin.strip().upper()
    return vin_limpio[-8:] if len(vin_limpio) > 8 else vin_limpio


def seleccionar_vin(session: requests.Session, vin: str) -> str:
    codigo_busqueda = extraer_codigo_busqueda(vin)
    session.post(f"{BASE}/vehinformationcontrol/searchType.action", data={"serialNum": codigo_busqueda}, headers=HEADERS_COMUNES, timeout=30)
    session.post(f"{BASE}/vehinformationcontrol/searchVin.action", data={"serialNum": codigo_busqueda}, headers=HEADERS_COMUNES, timeout=30)
    session.post(f"{BASE}/vehinformationcontrol/pageVehMain.action", data={"serialNum": codigo_busqueda}, headers=HEADERS_COMUNES, timeout=30)
    session.get(f"{BASE}/vehinformationcontrol/vehInfo.action", headers=HEADERS_COMUNES, timeout=30)
    session.get(f"{BASE}/vinstrucontrol/index.action", headers=HEADERS_COMUNES, timeout=30)
    resp = session.post(
        f"{BASE}/vinstrucontrol/doExpandData.action",
        json={"ac_type": "V", "ai_cc": "99", "ac_selforcalled": "S", "vinOrLingBuJian": "1"},
        headers={**HEADERS_COMUNES, "content-type": "application/json;charset=UTF-8"},
        timeout=30,
    )
    try:
        data = resp.json()
    except ValueError:
        raise SesionExpiradaError(f"doExpandData sin JSON (status {resp.status_code})")
    conversation_id = (data.get("model") or {}).get("conversationId")
    if not conversation_id:
        raise SesionExpiradaError("doExpandData sin conversationId")
    return conversation_id


def consultar_drawpath(session: requests.Session, conversation_id: str, treeid: str, cdm: str) -> str | None:
    for intento in range(REINTENTOS):
        try:
            resp = session.post(
                f"{BASE}/vinstrucontrol/querySpdefTree.action",
                data={"treeid": treeid, "CDM": cdm, "conversationId": conversation_id},
                headers={**HEADERS_COMUNES, "content-type": "application/x-www-form-urlencoded"},
                timeout=30,
            )
            data = resp.json()
            if not isinstance(data, list):
                return None
            for nodo in data:
                if nodo.get("id") == treeid and nodo.get("DRAWPATH"):
                    return nodo["DRAWPATH"]
            return None
        except (requests.RequestException, ValueError):
            time.sleep(0.5 * (intento + 1))
    return None


def codigos_con_hijos_de_un_vin(archivo_checkpoint: Path) -> list[tuple[str, str]]:
    """(Codigo_Parte, CDM) únicos de los códigos que aparecen como
    Codigo_Padre de alguna fila -> candidatos a tener diagrama propio."""
    filas = []
    padres = set()
    for linea in archivo_checkpoint.read_text(encoding="utf-8-sig").splitlines():
        if not linea.strip():
            continue
        d = json.loads(linea)
        filas.append(d)
        if d.get("Codigo_Padre"):
            padres.add(d["Codigo_Padre"])

    vistos = set()
    candidatos = []
    for d in filas:
        codigo = d.get("Codigo_Parte")
        if codigo in padres and codigo not in vistos:
            vistos.add(codigo)
            candidatos.append((codigo, d.get("CDM")))
    return candidatos


def procesar_vin(archivo_cookies: Path, vin: str, previos: dict) -> list[dict]:
    archivo_checkpoint = CHECKPOINTS_DIR / f"{vin}.jsonl"
    if not archivo_checkpoint.exists():
        return []

    candidatos = codigos_con_hijos_de_un_vin(archivo_checkpoint)
    candidatos = [(c, cdm) for c, cdm in candidatos if c not in previos]
    if not candidatos:
        log(f"[SKIP] {vin}: sin candidatos nuevos")
        return []

    session = nueva_sesion(archivo_cookies)
    conversation_id = seleccionar_vin(session, vin)

    resultados = []
    for codigo, cdm in candidatos:
        drawpath = consultar_drawpath(session, conversation_id, codigo, cdm)
        resultados.append({"Codigo_Parte": codigo, "Drawpath": drawpath, "VIN_origen": vin})
    log(f"[OK] {vin}: {len(candidatos)} candidatos consultados "
        f"({sum(1 for r in resultados if r['Drawpath'])} con diagrama)")
    return resultados


def cargar_manifiesto_previo() -> dict:
    previos = {}
    if MANIFEST_FILE.exists():
        for linea in MANIFEST_FILE.read_text(encoding="utf-8").splitlines():
            if linea.strip():
                r = json.loads(linea)
                previos[r["Codigo_Parte"]] = r
    return previos


def main() -> None:
    sesiones = descubrir_sesiones()
    vins = sorted(p.stem for p in CHECKPOINTS_DIR.glob("*.jsonl"))
    previos = cargar_manifiesto_previo()
    print("=" * 60)
    print(f"SHACMAN EPC - Fase 1 (rutas SVG): {len(vins)} VINs, {len(sesiones)} sesión(es), "
          f"{len(previos)} códigos ya en el historial")
    print("=" * 60)

    lotes: list[list[str]] = [[] for _ in sesiones]
    for i, vin in enumerate(vins):
        lotes[i % len(sesiones)].append(vin)

    def procesar_lote(archivo_cookies: Path, lote_vins: list[str]) -> None:
        for vin in lote_vins:
            try:
                resultados = procesar_vin(archivo_cookies, vin, previos)
            except SesionExpiradaError as e:
                log(f"!!! Sesión {archivo_cookies.name} expiró en VIN {vin}: {e} — corta este lote")
                return
            with _manifest_lock:
                with open(MANIFEST_FILE, "a", encoding="utf-8") as fh:
                    for r in resultados:
                        fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(max_workers=len(sesiones)) as executor:
        futuros = [executor.submit(procesar_lote, archivo, lote) for archivo, lote in zip(sesiones, lotes) if lote]
        for f in as_completed(futuros):
            f.result()

    historial_final = cargar_manifiesto_previo()
    df = pd.DataFrame(historial_final.values())
    df.to_excel(MANIFEST_EXCEL, index=False)
    print("\n" + "=" * 60)
    if len(df):
        print(f"Con diagrama: {df['Drawpath'].notna().sum()} / {len(df)}")
    print(f" Manifiesto: {MANIFEST_EXCEL}")


if __name__ == "__main__":
    main()