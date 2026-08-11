"""
SHACMAN EPC - Capturador de Cookies de Sesión y Explorador de API
===================================================================
Paso 1: Abre el navegador, inicia sesión manualmente, navega el árbol
de piezas de un VIN y captura TODAS las llamadas relevantes (.action)
incluyendo las que sirven los modelos 3D.
"""

import asyncio
import json
from datetime import datetime
from pathlib import Path
from playwright.async_api import async_playwright

# Ajusta esta URL si el sistema te redirige a una página de login distinta
URL_LOGIN = "http://124.115.230.51:7003/EPC/"

OUTPUT_DIR = Path("capturas_shacman")
OUTPUT_DIR.mkdir(exist_ok=True)
SESIONES_DIR = OUTPUT_DIR / "sesiones"
SESIONES_DIR.mkdir(exist_ok=True)

# Como no conocemos aún los nombres exactos de los endpoints,
# capturamos TODO lo que sea .action dentro de /EPC/, más extensiones
# típicas de modelos 3D por si el visor las pide directo.
KEYWORDS_API = [".action"]
EXTENSIONES_3D = [".glb", ".gltf", ".obj", ".fbx", ".stl", ".3ds", ".dae"]
EXTENSIONES_ESTATICAS = [".js", ".css", ".png", ".jpg", ".jpeg", ".ico", ".woff", ".woff2", ".svg", ".ttf", ".map"]

captured_requests = []
captured_3d_assets = []


def es_llamada_api(url: str) -> bool:
    url_lower = url.lower()
    es_action = any(k in url_lower for k in KEYWORDS_API)
    no_es_estatico = not any(ext in url_lower for ext in EXTENSIONES_ESTATICAS)
    return es_action and no_es_estatico


def es_asset_3d(url: str) -> bool:
    url_lower = url.lower()
    return any(ext in url_lower for ext in EXTENSIONES_3D)


async def main():
    print("=" * 60)
    print("SHACMAN EPC - Capturador de Cookies y API")
    print("=" * 60)
    print("\n Abriendo navegador...")
    print(" Instrucciones:")
    print("   1. Inicia sesión con tu cuenta")
    print("   2. Ingresa un VIN de prueba en el buscador (arriba a la derecha)")
    print("   3. Navega el árbol de estructura (izquierda) hasta un subgrupo con piezas")
    print("   4. Haz clic en un ítem para que cargue el modelo 3D y la lista de piezas")
    print("   5. Cuando termines, CIERRA el navegador")
    print("\n IMPORTANTE: para correr VINs en PARALELO de verdad, corre este script")
    print(" varias veces (ej. 5 veces), cada vez iniciando sesión de nuevo, para juntar")
    print(" varias sesiones independientes en capturas_shacman/sesiones/. Si el sistema")
    print(" bloquea sesiones simultáneas de la misma cuenta, pide credenciales adicionales.")

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, args=["--start-maximized"])
        context = await browser.new_context(viewport={"width": 1600, "height": 900}, ignore_https_errors=True)
        page = await context.new_page()

        async def handle_request(request):
            url = request.url
            method = request.method
            if es_llamada_api(url) and method in ("GET", "POST"):
                captured_requests.append({
                    "timestamp": datetime.now().isoformat(),
                    "method": method,
                    "url": url,
                    "headers": dict(request.headers),
                    "body": request.post_data
                })
                print(f" CAPTURADA: {method} {url[:100]}")
            elif es_asset_3d(url):
                captured_3d_assets.append({
                    "timestamp": datetime.now().isoformat(),
                    "url": url
                })
                print(f" ASSET 3D: {url[:100]}")

        async def handle_response(response):
            url = response.url
            if es_llamada_api(url):
                try:
                    body = await response.body()
                    try:
                        data = json.loads(body)
                    except json.JSONDecodeError:
                        # Algunos endpoints Struts devuelven texto plano o XML
                        data = body.decode("utf-8", errors="replace")
                    fname = OUTPUT_DIR / f"response_{len(captured_requests):03d}.json"
                    with open(fname, "w", encoding="utf-8") as f:
                        json.dump({"url": url, "status": response.status, "data": data}, f, ensure_ascii=False, indent=2)
                except Exception:
                    pass

        page.on("request", handle_request)
        page.on("response", handle_response)

        await page.goto(URL_LOGIN, wait_until="domcontentloaded")

        try:
            await page.wait_for_event("close", timeout=600_000)
        except Exception:
            pass

        cookies = await context.cookies()
        marca_tiempo = datetime.now().strftime("%Y%m%d_%H%M%S")
        cookies_file = SESIONES_DIR / f"cookies_{marca_tiempo}.json"
        with open(cookies_file, "w", encoding="utf-8") as f:
            json.dump(cookies, f, ensure_ascii=False, indent=2)
        print(f"\n COOKIES GUARDADAS en: {cookies_file}")

        await browser.close()

    if captured_requests:
        summary_file = OUTPUT_DIR / "resumen_captura.json"
        with open(summary_file, "w", encoding="utf-8") as f:
            json.dump(captured_requests, f, ensure_ascii=False, indent=2)
        print(f" {len(captured_requests)} llamadas .action guardadas en: {summary_file}")

    if captured_3d_assets:
        assets_file = OUTPUT_DIR / "assets_3d.json"
        with open(assets_file, "w", encoding="utf-8") as f:
            json.dump(captured_3d_assets, f, ensure_ascii=False, indent=2)
        print(f" {len(captured_3d_assets)} assets 3D detectados en: {assets_file}")

    print("\n Próximo paso: revisar resumen_captura.json para identificar")
    print(" el endpoint de árbol de estructura y el de piezas por VIN.")


if __name__ == "__main__":
    asyncio.run(main())