"""
SHACMAN EPC - Producción Secuencial Robusta (Anti-Expiración)
================================================================
Corre 1 VIN a la vez de forma rápida. 
Incluye un "Handshake de Contexto" para evitar que el servidor 
rechace la primera petición por falta de referer o CSRF.
================================================================
"""

from __future__ import annotations

import json
import time
import traceback
from pathlib import Path

import pandas as pd
import requests

BASE = "http://124.115.230.51:7003/EPC"
SESIONES_DIR = Path("capturas_shacman/sesiones")
COOKIES_LEGACY = Path("capturas_shacman/cookies.json")  # compatibilidad con la corrida de prueba anterior
VINS_EXCEL = Path("VINs_SHACMAN.xlsx")  # debe tener una columna "VIN"

OUT_DIR = Path("salida_shacman")
CHECKPOINTS_DIR = OUT_DIR / "checkpoints"
CHECKPOINTS_DIR.mkdir(parents=True, exist_ok=True)

MASTER_EXCEL = OUT_DIR / "SHACMAN_maestro.xlsx"
REPORTE_EXCEL = OUT_DIR / "reporte_produccion.xlsx"

HEADERS_COMUNES = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
    # Referer clave para engañar al servidor y que no piense que es un ataque
    "Referer": f"{BASE}/vinstrucontrol/index.action",  
}

MAX_DEPTH = 25
PAUSA_ENTRE_LLAMADAS = 0.03  # segundos
REINTENTOS_POR_LLAMADA = 3


def log(msg: str) -> None:
    print(msg)


def descubrir_sesiones() -> list[Path]:
    sesiones = sorted(SESIONES_DIR.glob("cookies_*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if SESIONES_DIR.exists() else []
    if not sesiones and COOKIES_LEGACY.exists():
        sesiones = [COOKIES_LEGACY]
    if not sesiones:
        raise RuntimeError(
            "No se encontraron cookies. Corre shacman_epc_capturador.py al menos una vez."
        )
    return sesiones


def establecer_contexto_sesion(session: requests.Session) -> bool:
    """
    Hace un 'paseo' por las páginas previas para que el servidor acepte
    la sesión como válida y no la confunda con un ataque CSRF.
    """
    try:
        # 1. Ir a la página raíz
        session.get(BASE, headers=HEADERS_COMUNES, timeout=10)
        time.sleep(0.5)
        # 2. Ir al login/EPC para fijar el referer
        session.get(f"{BASE}/login.action", headers=HEADERS_COMUNES, timeout=10)
        time.sleep(0.5)
        # 3. Ir al index del control de VINs
        session.get(f"{BASE}/vinstrucontrol/index.action", headers=HEADERS_COMUNES, timeout=10)
        return True
    except Exception:
        return False


def nueva_sesion(archivo_cookies: Path) -> requests.Session:
    session = requests.Session()
    cookies = json.loads(archivo_cookies.read_text(encoding="utf-8"))
    for c in cookies:
        session.cookies.set(
            c["name"], c["value"],
            domain=c.get("domain", "").lstrip("."),
            path=c.get("path", "/"),
        )
    # Hacemos el handshake de entrada obligatorio
    establecer_contexto_sesion(session)
    return session


def post_con_reintentos(session: requests.Session, url: str, **kwargs) -> requests.Response:
    ultimo_error = None
    # Asegurar que el referer siempre esté presente en los POST
    if "headers" not in kwargs:
        kwargs["headers"] = {}
    kwargs["headers"]["Referer"] = HEADERS_COMUNES["Referer"]
    
    for intento in range(REINTENTOS_POR_LLAMADA):
        try:
            resp = session.post(url, timeout=20, **kwargs)
            return resp
        except requests.RequestException as e:
            ultimo_error = e
            time.sleep(0.5 * (intento + 1))
    raise ultimo_error


def buscar_vin(session: requests.Session, vin: str) -> None:
    # Si se intenta buscar y la sesión ya murió, el primer POST devolverá HTML de login
    session.post(f"{BASE}/vehinformationcontrol/searchType.action",
                  data={"serialNum": vin}, headers=HEADERS_COMUNES, timeout=20)
    session.post(f"{BASE}/vehinformationcontrol/searchVin.action",
                  data={"serialNum": vin}, headers=HEADERS_COMUNES, timeout=20)
    session.post(f"{BASE}/vehinformationcontrol/pageVehMain.action",
                  data={"serialNum": vin}, headers=HEADERS_COMUNES, timeout=20)
    session.get(f"{BASE}/vehinformationcontrol/vehInfo.action", headers=HEADERS_COMUNES, timeout=20)
    session.get(f"{BASE}/vinstrucontrol/index.action", headers=HEADERS_COMUNES, timeout=20)


class SesionExpiradaError(Exception):
    pass


def inicializar_arbol(session: requests.Session) -> str:
    resp = post_con_reintentos(
        session, f"{BASE}/vinstrucontrol/doExpandData.action",
        json={"ac_type": "V", "ai_cc": "99", "ac_selforcalled": "S", "vinOrLingBuJian": "1"},
        headers={**HEADERS_COMUNES, "content-type": "application/json;charset=UTF-8"},
    )
    try:
        data = resp.json()
    except ValueError:
        raise SesionExpiradaError(f"La sesión probablemente expiró. Respuesta: {resp.text[:100]}")
    conversation_id = (data.get("model") or {}).get("conversationId")
    if not conversation_id:
        raise SesionExpiradaError(f"Respuesta no esperada (sin conversationId).")
    return conversation_id


def query_spdef_data_list(session: requests.Session, conversation_id: str,
                            tree_id: str | None, cdm: str | None) -> list[dict]:
    if tree_id is None:
        body = {"conversationId": conversation_id}
    else:
        searcharray = json.dumps([
            {"name": "treeId", "value": tree_id},
            {"name": "conversationId", "value": conversation_id},
            {"name": "cdm", "value": cdm},
        ])
        body = {"searcharray": searcharray}

    resp = post_con_reintentos(
        session, f"{BASE}/vinstrucontrol/querySpdefDataList.action",
        data=body,
        headers={**HEADERS_COMUNES, "content-type": "application/x-www-form-urlencoded; charset=UTF-8"},
    )
    if resp.status_code != 200:
        raise SesionExpiradaError(f"Status code {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise SesionExpiradaError(f"No devolvió JSON. Cuerpo: {resp.text[:200]!r}")
    return data.get("resultlist") or []


def query_spdef_tree(session: requests.Session, conversation_id: str,
                       tree_id: str | None, cdm: str | None) -> dict[str, str]:
    if tree_id is None:
        body = {"conversationId": conversation_id}
    else:
        body = {"treeid": tree_id, "CDM": cdm, "conversationId": conversation_id}

    try:
        resp = post_con_reintentos(
            session, f"{BASE}/vinstrucontrol/querySpdefTree.action",
            data=body,
            headers={**HEADERS_COMUNES, "content-type": "application/x-www-form-urlencoded; charset=UTF-8"},
        )
        if resp.status_code != 200:
            return {}
        data = resp.json()
    except (requests.RequestException, ValueError):
        return {}

    if not isinstance(data, list):
        return {}
    return {
        item["id"]: item["DRAWPATH"]
        for item in data
        if item.get("DRAWPATH") and item.get("id")
    }


def recorrer(session: requests.Session, conversation_id: str, vin: str,
             tree_id: str | None, cdm: str | None, rama: list[str], nivel: int,
             checkpoint_fh, visitados: set, contador_global: list) -> int:
    if nivel > MAX_DEPTH: return 0

    clave = (tree_id, cdm)
    if clave in visitados: return 0
    visitados.add(clave)

    contador = 0
    piezas = query_spdef_data_list(session, conversation_id, tree_id, cdm)
    time.sleep(PAUSA_ENTRE_LLAMADAS)

    drawpaths = query_spdef_tree(session, conversation_id, tree_id, cdm)
    time.sleep(PAUSA_ENTRE_LLAMADAS)

    for item in piezas:
        codigo = item.get("mitem")
        fila = {
            "VIN": vin,
            "Rama": " > ".join(rama),
            "Nivel": nivel,
            "Codigo_Padre": tree_id,
            "Codigo_Parte": codigo,
            "Nombre_Parte": item.get("mpdsc"),
            "Edicion": item.get("medition"),
            "Cantidad": item.get("qty"),
            "Unidad": item.get("unit"),
            "Estado": item.get("item_status"),
            "Pieza_Comun": item.get("sparenm"),
            "CDM": item.get("cdm"),
            "Drawpath": drawpaths.get(codigo),
        }
        checkpoint_fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
        checkpoint_fh.flush()
        contador += 1

        contador_global[0] += 1
        if contador_global[0] % 100 == 0:
            log(f"  [...] {vin} va en {contador_global[0]} filas")

        contador += recorrer(
            session, conversation_id, vin,
            tree_id=codigo, cdm=item.get("cdm"),
            rama=rama + [item.get("mpdsc", "")], nivel=nivel + 1,
            checkpoint_fh=checkpoint_fh, visitados=visitados, contador_global=contador_global,
        )
    return contador


def extraer_codigo_busqueda(vin: str) -> str:
    vin_limpio = vin.strip().upper()
    return vin_limpio[-8:] if len(vin_limpio) > 8 else vin_limpio


def procesar_vin(session: requests.Session, vin: str) -> dict:
    codigo_busqueda = extraer_codigo_busqueda(vin)
    checkpoint_path = CHECKPOINTS_DIR / f"checkpoint_{vin}.jsonl"
    marca_ok = CHECKPOINTS_DIR / f"checkpoint_{vin}.ok"

    if marca_ok.exists():
        filas = sum(1 for _ in checkpoint_path.read_text(encoding="utf-8").splitlines())
        log(f"[SKIP] {vin} ya estaba completo ({filas} filas)")
        return {"VIN": vin, "Codigo_Busqueda": codigo_busqueda, "Estado": "OK (ya existía)", "Filas": filas, "Error": ""}

    inicio = time.time()
    log(f"[INICIO] {vin} (busqueda: {codigo_busqueda})...")
    try:
        buscar_vin(session, codigo_busqueda)
        conversation_id = inicializar_arbol(session)

        with open(checkpoint_path, "w", encoding="utf-8") as fh:
            total = recorrer(
                session, conversation_id, vin,
                tree_id=None, cdm=None, rama=[], nivel=0,
                checkpoint_fh=fh, visitados=set(), contador_global=[0],
            )

        marca_ok.write_text("ok", encoding="utf-8")
        duracion = time.time() - inicio
        log(f"[OK] {vin} -> {total} filas ({duracion:.1f}s)")
        return {"VIN": vin, "Codigo_Busqueda": codigo_busqueda, "Estado": "OK", "Filas": total, "Error": ""}

    except Exception as e:
        duracion = time.time() - inicio
        log(f"[ERROR] {vin} -> {e} ({duracion:.1f}s)")
        return {"VIN": vin, "Codigo_Busqueda": codigo_busqueda, "Estado": "ERROR", "Filas": 0,
                 "Error": f"{e}\n{traceback.format_exc()[-500:]}"}


def cargar_lista_vins() -> list[str]:
    df = pd.read_excel(VINS_EXCEL)
    if "VIN" not in df.columns:
        raise RuntimeError(f"El Excel {VINS_EXCEL} no tiene una columna 'VIN'. Columnas encontradas: {list(df.columns)}")
    return df["VIN"].dropna().astype(str).str.strip().unique().tolist()


def armar_excel_maestro() -> int:
    todas_las_filas = []
    for f in CHECKPOINTS_DIR.glob("*.jsonl"):
        for linea in f.read_text(encoding="utf-8").splitlines():
            if linea.strip():
                todas_las_filas.append(json.loads(linea))
    if todas_las_filas:
        df = pd.DataFrame(todas_las_filas)
        df.to_excel(MASTER_EXCEL, index=False)
    return len(todas_las_filas)


def main() -> None:
    vins = cargar_lista_vins()
    sesiones = descubrir_sesiones()

    print("=" * 60)
    print(f"SHACMAN EPC - Producción Secuencial ROBUSTA: {len(vins)} VINs")
    print(f"   Sesiones disponibles: {len(sesiones)}.")
    print("   (El sistema hará un handshake inicial. Si la sesión falla, el VIN se salta y sigue con el siguiente).")
    print("=" * 60)

    # Tomamos la sesión más reciente disponible
    archivo_cookies = sesiones[0]
    sesion = nueva_sesion(archivo_cookies)
    
    resultados = []
    contador_skip = 0

    for i, vin in enumerate(vins):
        try:
            # Intentamos procesar
            res = procesar_vin(sesion, vin)
            resultados.append(res)
            
            # Si por alguna razón la sesión se murió en un VIN, la renovamos
            if res["Estado"] == "ERROR" and "Sesion expirada" in res["Error"].lower():
                log(f"   -> Sesión {archivo_cookies.name} agotada. Renovando para los siguientes VINs.")
                sesion = nueva_sesion(archivo_cookies)

        except Exception as e:
            # Si falla catastróficamente, intentamos no romper el bucle
            log(f"[CRÍTICO] Error inesperado en {vin}: {e}")
            resultados.append({"VIN": vin, "Codigo_Busqueda": extraer_codigo_busqueda(vin), "Estado": "ERROR", "Filas": 0, "Error": str(e)})

    df_reporte = pd.DataFrame(resultados)
    df_reporte.to_excel(REPORTE_EXCEL, index=False)

    total_filas = armar_excel_maestro()

    ok = (df_reporte["Estado"].str.startswith("OK")).sum()
    error = (df_reporte["Estado"] == "ERROR").sum()
    print("\n" + "=" * 60)
    print(f" VINs OK: {ok} | VINs con ERROR: {error} | Total filas en maestro: {total_filas}")
    print(f" Maestro: {MASTER_EXCEL}")
    print(f" Reporte: {REPORTE_EXCEL}")
    if error:
        print(" Revisa el reporte para reintentar solo los VIN en ERROR.")


if __name__ == "__main__":
    main()