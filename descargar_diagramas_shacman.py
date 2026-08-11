from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import requests

# Configuración de rutas y endpoints
BASE_URL = "http://124.115.230.51:7003/EPC"
JSONL_INPUT = Path("salida_shacman/query3ddraw_raw_SX003236.jsonl")
DIAGRAMAS_DIR = Path("salida_shacman/diagramas_svg")
MANIFEST_FILE = Path("salida_shacman/manifiesto_diagramas.jsonl")
MANIFEST_EXCEL = Path("salida_shacman/manifiesto_diagramas.xlsx")

DIAGRAMAS_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "x-requested-with": "XMLHttpRequest",
    # "Cookie": "JSESSIONID=AQUÍ_TU_SESIÓN" # Descomentar si el endpoint requiere auth
}

MAX_WORKERS = 12
REINTENTOS = 3

_print_lock = threading.Lock()
_manifest_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg)


def extraer_mapa_diagramas(archivo_jsonl: Path) -> dict[str, str]:
    """Extrae el mapa { codigo_parte: ruta_modelo } saltando registros sin modelo y líneas corruptas."""
    mapa = {}
    if not archivo_jsonl.exists():
        log(f"⚠️ Archivo no encontrado: {archivo_jsonl}")
        return mapa

    for linea in archivo_jsonl.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea:
            continue
            
        try:
            item = json.loads(linea)
            codigo = item.get("mitem")
            body_raw = item.get("body", "")

            if not codigo or not body_raw:
                continue

            body = json.loads(body_raw)
            ruta_modelo = body.get("model", "").strip()

            if ruta_modelo:
                # Sanitizar el código para el sistema de archivos
                codigo_limpio = "".join(c for c in codigo if c.isalnum() or c in "-_")
                mapa[codigo_limpio] = ruta_modelo

        except json.JSONDecodeError:
            # Captura la línea final truncada de forma silenciosa
            continue
        except Exception as e:
            log(f"Error procesando línea: {e}")
            continue

    log(f"📊 Códigos únicos extraídos con ruta válida: {len(mapa)}")
    return mapa


def descargar_diagrama(session: requests.Session, codigo: str, drawpath: str) -> Path | None:
    """Intenta descargar el archivo físico validando que no sea un HTML encubierto."""
    extension = Path(drawpath).suffix or ".svg"
    destino = DIAGRAMAS_DIR / f"{codigo}{extension}"

    # El parámetro 'safe' evita codificar los slashes, necesario para algunos backends Java
    urls_intento = [
        f"{BASE_URL}/dowfpath.action?filePath={quote(drawpath, safe=':/()')}",
        f"{BASE_URL}/kms/file/getimg.action?drawpath={quote(drawpath, safe=':/()')}"
    ]

    for url in urls_intento:
        for intento in range(REINTENTOS):
            try:
                resp = session.get(url, headers=HEADERS, timeout=30)
                
                if resp.status_code == 200:
                    # Protección: Si el servidor devuelve la web de login porque expiró la sesión
                    if b"<html" in resp.content[:500].lower() or b"login" in resp.content[:500].lower():
                        log(f"⛔ HTML/Auth detectado en lugar del modelo para: {codigo}")
                        return None # Termina el intento, se necesita actualizar sesión
                    
                    if len(resp.content) > 100:
                        destino.write_bytes(resp.content)
                        return destino

            except requests.RequestException:
                time.sleep(1.0 * (intento + 1))

    return None


def cargar_manifiesto_previo() -> dict[str, dict]:
    """Carga estado anterior para soportar reanudación."""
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


def procesar_item(session: requests.Session, codigo: str, ruta_remota: str, previos: dict) -> dict:
    # 1. Validación de persistencia (Cache local)
    coincidencias = list(DIAGRAMAS_DIR.glob(f"{codigo}.*"))
    if coincidencias:
        return {
            "Codigo_Parte": codigo,
            "Estado": "YA_EXISTIA",
            "Ruta_Remota": ruta_remota,
            "Ruta_Local": str(coincidencias[0]),
        }

    # 2. Descarga concurrente
    destino = descargar_diagrama(session, codigo, ruta_remota)
    
    return {
        "Codigo_Parte": codigo,
        "Estado": "OK" if destino else "ERROR_DESCARGA",
        "Ruta_Remota": ruta_remota,
        "Ruta_Local": str(destino) if destino else None,
    }


def main() -> None:
    mapa_diagramas = extraer_mapa_diagramas(JSONL_INPUT)
    previos = cargar_manifiesto_previo()

    # Si necesitas pasar credenciales o proxies a la sesión, configúralos aquí
    session = requests.Session()
    session.headers.update(HEADERS)
    
    contador = 0
    
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futuros = {
            executor.submit(procesar_item, session, codigo, ruta, previos): codigo
            for codigo, ruta in mapa_diagramas.items()
        }

        for futuro in as_completed(futuros):
            r = futuro.result()
            with _manifest_lock:
                with open(MANIFEST_FILE, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")

            contador += 1
            if contador % 50 == 0:
                log(f" 🔄 Progreso: {contador}/{len(mapa_diagramas)}")

    # Generación del reporte
    historial_final = cargar_manifiesto_previo()
    if historial_final:
        df_reporte = pd.DataFrame(historial_final.values())
        df_reporte.to_excel(MANIFEST_EXCEL, index=False)
        
        print("\n" + "=" * 60)
        print("RESUMEN DE DESCARGAS:")
        print(df_reporte["Estado"].value_counts())
    else:
        print("\nNo se procesó ningún archivo exitosamente para generar el reporte.")


if __name__ == "__main__":
    main()