"""
Diagnóstico: ¿itempicdata.action necesita un VIN seleccionado en la sesión?
=============================================================================
Prueba la consulta de imagen de una pieza CONOCIDA (DZ97189584663, la que
viste en pantalla con foto) de dos formas:
  A) Solo con las cookies (como hace hoy el descargador de imágenes)
  B) Después de seleccionar un VIN (como hace el descargador de 3D... no,
     como hace la producción: buscar_vin + doExpandData)

Si (A) devuelve resultlist vacío y (B) devuelve datos, confirma que
itempicdata.action sí depende del VIN activo en sesión.
"""

import json
from pathlib import Path

import requests

BASE = "http://124.115.230.51:7003/EPC"
SESIONES_DIR = Path("capturas_shacman/sesiones")
CODIGO_CONOCIDO = "DZ97189584663"  # el que viste con foto en pantalla
VIN_PRUEBA = "SX003236"  # cualquier VIN que sepas que existe

HEADERS = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
}


def nueva_sesion() -> requests.Session:
    archivo = sorted(SESIONES_DIR.glob("cookies_*.json"))[0]
    print(f"Usando sesión: {archivo.name}")
    session = requests.Session()
    for c in json.loads(archivo.read_text(encoding="utf-8")):
        session.cookies.set(c["name"], c["value"], domain=c.get("domain", "").lstrip("."), path=c.get("path", "/"))
    return session


def consultar_itempicdata(session: requests.Session, codigo: str) -> None:
    searcharray = json.dumps([{"name": "i_ItemID", "value": codigo}])
    resp = session.post(
        f"{BASE}/prditem/itempicdata.action",
        data={"searcharray": searcharray},
        headers={**HEADERS, "content-type": "application/x-www-form-urlencoded; charset=UTF-8"},
        timeout=30,
    )
    print(f"  status: {resp.status_code}")
    print(f"  body crudo: {resp.text[:1000]}")


def seleccionar_vin(session: requests.Session, vin: str) -> None:
    session.post(f"{BASE}/vehinformationcontrol/searchType.action", data={"serialNum": vin}, headers=HEADERS)
    session.post(f"{BASE}/vehinformationcontrol/searchVin.action", data={"serialNum": vin}, headers=HEADERS)
    session.post(f"{BASE}/vehinformationcontrol/pageVehMain.action", data={"serialNum": vin}, headers=HEADERS)
    session.get(f"{BASE}/vehinformationcontrol/vehInfo.action", headers=HEADERS)
    session.get(f"{BASE}/vinstrucontrol/index.action", headers=HEADERS)
    resp = session.post(
        f"{BASE}/vinstrucontrol/doExpandData.action",
        json={"ac_type": "V", "ai_cc": "99", "ac_selforcalled": "S", "vinOrLingBuJian": "1"},
        headers={**HEADERS, "content-type": "application/json;charset=UTF-8"},
    )
    print(f"  doExpandData conversationId: {resp.json().get('model', {}).get('conversationId')}")


def main() -> None:
    session = nueva_sesion()

    print("\n=== PRUEBA A: itempicdata SIN seleccionar VIN (como hace hoy el script) ===")
    consultar_itempicdata(session, CODIGO_CONOCIDO)

    print(f"\n=== Seleccionando VIN {VIN_PRUEBA} ===")
    seleccionar_vin(session, VIN_PRUEBA)

    print("\n=== PRUEBA B: itempicdata DESPUÉS de seleccionar VIN ===")
    consultar_itempicdata(session, CODIGO_CONOCIDO)


if __name__ == "__main__":
    main()