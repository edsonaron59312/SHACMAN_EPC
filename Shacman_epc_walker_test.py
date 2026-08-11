"""
SHACMAN EPC - Walker recursivo de árbol por VIN (script de PRUEBA, 1 VIN)
===========================================================================
Requiere: capturas_shacman/cookies.json (generado por shacman_epc_capturador.py,
con una sesión de login todavía válida).

Reconstruye rama -> subgrupo -> código -> nombre recorriendo
vinstrucontrol/querySpdefDataList.action recursivamente (cada item trae su
propio "cdm", que es lo que se necesita para pedir sus hijos).

De paso, dispara picView/query3dDraw.action en cada nodo y guarda la
respuesta cruda en un jsonl aparte, para mapear en la siguiente iteración
cómo arma la ruta del archivo .iv3d (todavía no la conocemos completa).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pandas as pd
import requests

BASE = "http://124.115.230.51:7003/EPC"
VIN_PRUEBA = "SX003236"
COOKIES_FILE = Path("capturas_shacman/cookies.json")

OUT_DIR = Path("salida_shacman")
OUT_DIR.mkdir(exist_ok=True)
CHECKPOINT_FILE = OUT_DIR / f"checkpoint_{VIN_PRUEBA}.jsonl"
QUERY3D_LOG = OUT_DIR / f"query3ddraw_raw_{VIN_PRUEBA}.jsonl"
EXCEL_OUT = OUT_DIR / f"SHACMAN_arbol_{VIN_PRUEBA}.xlsx"

HEADERS_COMUNES = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
}

MAX_DEPTH = 25
PAUSA_ENTRE_LLAMADAS = 0.15  # segundos, para no saturar el servidor


def cargar_sesion() -> requests.Session:
    session = requests.Session()
    cookies = json.loads(COOKIES_FILE.read_text(encoding="utf-8"))
    for c in cookies:
        session.cookies.set(
            c["name"], c["value"],
            domain=c.get("domain", "").lstrip("."),
            path=c.get("path", "/"),
        )
    return session


def buscar_vin(session: requests.Session, vin: str) -> None:
    session.post(f"{BASE}/vehinformationcontrol/searchType.action",
                  data={"serialNum": vin}, headers=HEADERS_COMUNES)
    session.post(f"{BASE}/vehinformationcontrol/searchVin.action",
                  data={"serialNum": vin}, headers=HEADERS_COMUNES)
    session.post(f"{BASE}/vehinformationcontrol/pageVehMain.action",
                  data={"serialNum": vin}, headers=HEADERS_COMUNES)
    session.get(f"{BASE}/vehinformationcontrol/vehInfo.action", headers=HEADERS_COMUNES)
    session.get(f"{BASE}/vinstrucontrol/index.action", headers=HEADERS_COMUNES)


def inicializar_arbol(session: requests.Session) -> str:
    """Llama doExpandData.action y devuelve el conversationId que trae
    directo en la respuesta (data.model.conversationId) — no hace falta
    parsear HTML."""
    resp = session.post(
        f"{BASE}/vinstrucontrol/doExpandData.action",
        json={"ac_type": "V", "ai_cc": "99", "ac_selforcalled": "S", "vinOrLingBuJian": "1"},
        headers={**HEADERS_COMUNES, "content-type": "application/json;charset=UTF-8"},
    )
    data = resp.json()
    conversation_id = (data.get("model") or {}).get("conversationId")
    if not conversation_id:
        raise RuntimeError(f"doExpandData.action no devolvió conversationId. Respuesta: {resp.text[:500]}")
    return conversation_id


def query_spdef_tree(session: requests.Session, conversation_id: str,
                       tree_id: str | None, cdm: str | None) -> list[dict]:
    """Árbol ESTRUCTURAL (panel izquierdo): Sistema -> Subsistema -> Conjunto.
    Devuelve un array JSON directo, no envuelto en resultlist."""
    if tree_id is None:
        body = {"conversationId": conversation_id}
    else:
        body = {"treeid": tree_id, "CDM": cdm, "conversationId": conversation_id}

    resp = session.post(
        f"{BASE}/vinstrucontrol/querySpdefTree.action",
        data=body,
        headers={**HEADERS_COMUNES, "accept": "text/plain, */*; q=0.01",
                 "content-type": "application/x-www-form-urlencoded"},
    )
    try:
        data = resp.json()
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def query_spdef_data_list(session: requests.Session, conversation_id: str,
                            tree_id: str | None, cdm: str | None) -> list[dict]:
    """Tabla de PIEZAS (BOM) de un nodo — cada pieza trae su propio 'cdm'
    para volver a explotarse recursivamente."""
    if tree_id is None:
        body = {"conversationId": conversation_id}
    else:
        searcharray = json.dumps([
            {"name": "treeId", "value": tree_id},
            {"name": "conversationId", "value": conversation_id},
            {"name": "cdm", "value": cdm},
        ])
        body = {"searcharray": searcharray}

    resp = session.post(
        f"{BASE}/vinstrucontrol/querySpdefDataList.action",
        data=body,
        headers={**HEADERS_COMUNES, "content-type": "application/x-www-form-urlencoded; charset=UTF-8"},
    )
    try:
        data = resp.json()
    except ValueError:
        print(f"  [!] Respuesta no-JSON para tree_id={tree_id}: {resp.text[:200]}")
        return []
    return data.get("resultlist") or []


def disparar_3d_y_loguear(session: requests.Session, mitem: str, medition: str) -> None:
    """Dispara query3dDraw.action y guarda la respuesta cruda para mapear
    el patrón de ruta del .iv3d en la próxima iteración. No descarga nada aún."""
    try:
        resp = session.post(
            f"{BASE}//picView/query3dDraw.action",
            data={"ac_mitem": mitem, "ac_lv": medition},
            headers={**HEADERS_COMUNES, "content-type": "application/x-www-form-urlencoded;charset=UTF-8"},
        )
        with open(QUERY3D_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"mitem": mitem, "medition": medition,
                                  "status": resp.status_code, "body": resp.text}, ensure_ascii=False) + "\n")
    except requests.RequestException as e:
        print(f"  [!] Error en query3dDraw para {mitem}: {e}")


def recorrer(session: requests.Session, conversation_id: str, vin: str, codigo_vehiculo: str,
             tree_id: str | None, cdm: str | None, rama: list[str], nivel: int,
             checkpoint_fh, con_3d: bool, visitados: set) -> None:
    """Recursión uniforme: en cada nodo se consulta TANTO el árbol
    estructural (querySpdefTree, categorías tipo 'Sistema de transmisión')
    COMO la tabla de piezas (querySpdefDataList, BOM). Cada hijo de
    cualquiera de los dos vuelve a pasar por esta misma función."""
    if nivel > MAX_DEPTH:
        print(f"  [!] Profundidad máxima alcanzada en {tree_id}, se corta la recursión")
        return

    clave = (tree_id, cdm)
    if clave in visitados:
        return
    visitados.add(clave)

    # 1. Árbol estructural (categorías / subconjuntos)
    nodos_hijos = query_spdef_tree(session, conversation_id, tree_id, cdm)
    time.sleep(PAUSA_ENTRE_LLAMADAS)
    for nodo in nodos_hijos:
        fila = {
            "VIN": vin,
            "Codigo_Vehiculo": codigo_vehiculo,
            "Tipo": "Categoria",
            "Rama": " > ".join(rama),
            "Nivel": nivel,
            "Codigo_Padre": tree_id,
            "Codigo_Parte": nodo.get("id"),
            "Nombre_Parte": nodo.get("name"),
            "Edicion": nodo.get("MEDITION"),
            "Cantidad": None,
            "Unidad": None,
            "Estado": None,
            "Pieza_Comun": None,
            "CDM": nodo.get("CDM"),
        }
        checkpoint_fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
        checkpoint_fh.flush()
        print(f"  {'  ' * nivel}[{nivel}] (categoria) {fila['Codigo_Parte']} - {fila['Nombre_Parte']}")

        recorrer(
            session, conversation_id, vin, codigo_vehiculo,
            tree_id=nodo.get("id"), cdm=nodo.get("CDM"),
            rama=rama + [nodo.get("name", "")], nivel=nivel + 1,
            checkpoint_fh=checkpoint_fh, con_3d=con_3d, visitados=visitados,
        )

    # 2. Tabla de piezas (BOM) de este mismo nodo
    piezas = query_spdef_data_list(session, conversation_id, tree_id, cdm)
    time.sleep(PAUSA_ENTRE_LLAMADAS)
    for item in piezas:
        fila = {
            "VIN": vin,
            "Codigo_Vehiculo": codigo_vehiculo,
            "Tipo": "Pieza",
            "Rama": " > ".join(rama),
            "Nivel": nivel,
            "Codigo_Padre": tree_id,
            "Codigo_Parte": item.get("mitem"),
            "Nombre_Parte": item.get("mpdsc"),
            "Edicion": item.get("medition"),
            "Cantidad": item.get("qty"),
            "Unidad": item.get("unit"),
            "Estado": item.get("item_status"),
            "Pieza_Comun": item.get("sparenm"),
            "CDM": item.get("cdm"),
        }
        checkpoint_fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
        checkpoint_fh.flush()
        print(f"  {'  ' * nivel}[{nivel}] (pieza) {fila['Codigo_Parte']} - {fila['Nombre_Parte']}")

        if con_3d and item.get("mitem") and item.get("medition"):
            disparar_3d_y_loguear(session, item["mitem"], item["medition"])
            time.sleep(PAUSA_ENTRE_LLAMADAS)

        recorrer(
            session, conversation_id, vin, codigo_vehiculo,
            tree_id=item.get("mitem"), cdm=item.get("cdm"),
            rama=rama + [item.get("mpdsc", "")], nivel=nivel + 1,
            checkpoint_fh=checkpoint_fh, con_3d=con_3d, visitados=visitados,
        )


def main(con_3d: bool = True) -> None:
    print("=" * 60)
    print(f"SHACMAN EPC - Walker de prueba para VIN {VIN_PRUEBA}")
    print("=" * 60)

    session = cargar_sesion()
    buscar_vin(session, VIN_PRUEBA)
    conversation_id = inicializar_arbol(session)
    print(f" conversationId: {conversation_id}")

    with open(CHECKPOINT_FILE, "w", encoding="utf-8") as checkpoint_fh:
        recorrer(
            session, conversation_id, VIN_PRUEBA, codigo_vehiculo="",
            tree_id=None, cdm=None, rama=[], nivel=0,
            checkpoint_fh=checkpoint_fh, con_3d=con_3d, visitados=set(),
        )

    filas = [json.loads(l) for l in CHECKPOINT_FILE.read_text(encoding="utf-8").splitlines()]
    if filas:
        df = pd.DataFrame(filas)
        df.to_excel(EXCEL_OUT, index=False)
        print(f"\n {len(filas)} filas guardadas en {EXCEL_OUT}")
    else:
        print("\n [!] No se extrajo ninguna fila. Revisa el conversationId y las cookies.")

    if con_3d and QUERY3D_LOG.exists():
        print(f" Respuestas crudas de query3dDraw guardadas en {QUERY3D_LOG} (para mapear el patrón .iv3d)")


if __name__ == "__main__":
    main(con_3d=True)