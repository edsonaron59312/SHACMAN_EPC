"""
SHACMAN EPC - App Central (Enterprise)
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, render_template_string

# ---- IMPORTACIÓN DE MÓDULOS NUEVOS (Login y Dashboard) ----
from auth import auth_bp, login_manager
from dashboard import dashboard_bp, vins_arboles_ref, indice_piezas_ref

BASE_DIR = Path(__file__).resolve().parent

def _detectar_salida_dir() -> Path:
    candidatos = [
        BASE_DIR.parent / "salida_shacman",
        BASE_DIR / "salida_shacman",
        BASE_DIR / "data" / "shacman",
        BASE_DIR.parent / "data" / "shacman",
    ]
    for c in candidatos:
        if c.exists():
            return c
    return candidatos[0]

SALIDA_DIR = _detectar_salida_dir()
CHECKPOINTS_DIR = SALIDA_DIR / "checkpoints"
IMAGENES_DIR = SALIDA_DIR / "imagenes_2d"
MODELOS_DIR = SALIDA_DIR / "modelos_3d"
DIAGRAMAS_DIR = SALIDA_DIR / "diagramas_svg"
MANIFIESTO_IMAGENES = SALIDA_DIR / "manifiesto_imagenes.jsonl"
MANIFIESTO_3D = SALIDA_DIR / "manifiesto_3d.jsonl"
MANIFIESTO_DIAGRAMAS = SALIDA_DIR / "manifiesto_diagramas.jsonl"

MAX_APARICIONES_POR_PIEZA = 40

app = Flask(__name__)
# Clave secreta necesaria para las sesiones de Login
app.secret_key = 'ClaveSuperSecretaSHACMAN_EPC_Enterprise'  # Cámbiala si quieres
# Registro de Blueprints
app.register_blueprint(auth_bp)
app.register_blueprint(dashboard_bp)
# Inicializar Login Manager
login_manager.init_app(app)

TRADUCCION_PIEZA_COMUN = {
    "事故件": "Pieza de choque / accidente",
    "常用件": "Uso frecuente",
    "易损件": "Pieza de desgaste",
    "非配件": "No es repuesto / accesorio",
    "A类配件": "Repuesto clase A",
    "保养件": "Mantenimiento",
}

vins_arboles: dict[str, list[dict]] = {}
indice_piezas: dict[str, dict] = {}
imagenes_disponibles: dict[str, list[str]] = {}
modelos_disponibles: dict[str, str] = {}
diagramas_disponibles: dict[str, str] = {}
padre_de: dict[str, str] = {}

def _nombre_archivo(ruta: str) -> str:
    return ruta.replace("\\", "/").rsplit("/", 1)[-1]

def _cargar_manifiesto_imagenes(ruta: Path) -> dict[str, list[str]]:
    disponibles = {}
    if not ruta.exists():
        return disponibles
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea:
            continue
        try:
            r = json.loads(linea)
        except:
            continue
        codigo = r.get("Codigo_Parte")
        rutas_locales = r.get("Rutas_Locales")
        if codigo and rutas_locales and isinstance(rutas_locales, list):
            nombres = [_nombre_archivo(p) for p in rutas_locales if p]
            if nombres:
                disponibles[codigo] = nombres
    if IMAGENES_DIR.exists():
        for f in IMAGENES_DIR.iterdir():
            if f.is_file():
                stem = f.stem
                if stem not in disponibles:
                    disponibles[stem] = [f.name]
                else:
                    if f.name not in disponibles[stem]:
                        disponibles[stem].append(f.name)
                match = re.match(r'(.+)-\d+$', stem)
                if match:
                    base = match.group(1)
                    if base not in disponibles:
                        disponibles[base] = [f.name]
                    else:
                        if f.name not in disponibles[base]:
                            disponibles[base].append(f.name)
    return disponibles

def _cargar_manifiesto_simple(ruta: Path) -> dict[str, str]:
    disponibles = {}
    if not ruta.exists():
        return disponibles
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea:
            continue
        try:
            r = json.loads(linea)
        except:
            continue
        codigo = r.get("Codigo_Parte")
        ruta_local = r.get("Ruta_Local")
        if codigo and ruta_local:
            disponibles[codigo] = _nombre_archivo(ruta_local)
    return disponibles

def cargar_todo() -> None:
    global vins_arboles, indice_piezas, imagenes_disponibles, modelos_disponibles, diagramas_disponibles, padre_de

    imagenes_disponibles = _cargar_manifiesto_imagenes(MANIFIESTO_IMAGENES)
    modelos_disponibles = _cargar_manifiesto_simple(MANIFIESTO_3D)
    diagramas_disponibles = _cargar_manifiesto_simple(MANIFIESTO_DIAGRAMAS)

    agregados: dict[str, dict] = defaultdict(lambda: {
        "nombres": set(), "ediciones": set(), "estados": set(),
        "piezas_comunes": set(), "vins": set(), "apariciones": [],
    })

    if not CHECKPOINTS_DIR.exists():
        print(f"[AVISO] No existe la carpeta de checkpoints: {CHECKPOINTS_DIR}")

    for archivo in sorted(CHECKPOINTS_DIR.glob("*.jsonl")) if CHECKPOINTS_DIR.exists() else []:
        vin = archivo.stem
        if vin.startswith("checkpoint_"):
            vin = vin[len("checkpoint_"):]
        nodos = []
        for i, linea in enumerate(archivo.read_text(encoding="utf-8-sig").splitlines(), start=1):
            linea = linea.strip()
            if not linea:
                continue
            try:
                d = json.loads(linea)
            except:
                print(f"  Línea {i} corrupta en {archivo.name}, se ignora")
                continue
            nodos.append(d)
            codigo = d.get("Codigo_Parte")
            if not codigo:
                continue
            info = agregados[codigo]
            if d.get("Nombre_Parte"):
                info["nombres"].add(d["Nombre_Parte"])
            if d.get("Edicion"):
                info["ediciones"].add(d["Edicion"])
            if d.get("Estado"):
                info["estados"].add(d["Estado"])
            if d.get("Pieza_Comun"):
                info["piezas_comunes"].add(d["Pieza_Comun"])
            info["vins"].add(vin)
            if len(info["apariciones"]) < MAX_APARICIONES_POR_PIEZA:
                par = (vin, d.get("Rama", ""))
                if par not in info["apariciones"]:
                    info["apariciones"].append(par)
            if d.get("Codigo_Padre"):
                padre_de[codigo] = d["Codigo_Padre"]
        vins_arboles[vin] = nodos

    for codigo, info in agregados.items():
        imagenes = imagenes_disponibles.get(codigo, [])
        indice_piezas[codigo] = {
            "codigo": codigo,
            "nombres": sorted(info["nombres"]),
            "ediciones": sorted(info["ediciones"]),
            "estados": sorted(info["estados"]),
            "piezas_comunes": sorted(info["piezas_comunes"]),
            "num_vins": len(info["vins"]),
            "apariciones": [{"vin": v, "rama": r} for v, r in info["apariciones"]],
            "apariciones_truncadas": len(info["vins"]) > MAX_APARICIONES_POR_PIEZA,
            "tiene_imagen": len(imagenes) > 0,
            "tiene_modelo_3d": codigo in modelos_disponibles,
            "tiene_diagrama": codigo in diagramas_disponibles,
            "imagenes": imagenes,
        }

    # --- Sincronización con el Dashboard ---
    vins_arboles_ref.update(vins_arboles)
    indice_piezas_ref.update(indice_piezas)
    print(f"Cargados {len(vins_arboles)} VINs, {len(indice_piezas)} códigos de pieza únicos.")

# ----------------------------------------------------------------
# CORRECCIÓN AQUÍ: Separamos la creación de 'raiz' en dos líneas
# ----------------------------------------------------------------
def construir_arbol(nodos: list[dict]) -> list[dict]:
    raiz = []
    pila = [(-1, raiz)]
    for nodo in nodos:
        nivel = nodo.get("Nivel", 0)
        while pila and pila[-1][0] >= nivel:
            pila.pop()
        if not pila:
            pila = [(-1, raiz)]
        padre_lista = pila[-1][1]
        codigo = nodo.get("Codigo_Parte")
        nodo_obj = {
            "codigo": codigo,
            "nombre": nodo.get("Nombre_Parte"),
            "tipo": nodo.get("Tipo"),
            "edicion": nodo.get("Edicion"),
            "cantidad": nodo.get("Cantidad"),
            "unidad": nodo.get("Unidad"),
            "estado": nodo.get("Estado"),
            "pieza_comun": nodo.get("Pieza_Comun"),
            "tiene_imagen": codigo in imagenes_disponibles and len(imagenes_disponibles.get(codigo, [])) > 0,
            "tiene_modelo_3d": codigo in modelos_disponibles,
            "tiene_diagrama": codigo in diagramas_disponibles,
            "children": []
        }
        padre_lista.append(nodo_obj)
        pila.append((nivel, nodo_obj["children"]))
    return raiz

# ---- API Del Catálogo original ----
@app.route("/api/vins")
def api_vins():
    # Filtramos los VINs que realmente tienen datos (más de 1 nodo en el árbol, porque el nodo 0 es la raíz vacía)
    active_vins = [vin for vin, tree in vins_arboles.items() if len(tree) > 1]
    return jsonify(sorted(active_vins))

@app.route("/api/tree/<vin>")
def api_tree(vin):
    nodos = vins_arboles.get(vin)
    if nodos is None:
        return jsonify({"error": "VIN no encontrado"}), 404
    return jsonify(construir_arbol(nodos))

@app.route("/api/parte/<codigo>")
def api_parte(codigo):
    info = indice_piezas.get(codigo)
    if info is None:
        if codigo in imagenes_disponibles:
            nombres = imagenes_disponibles[codigo]
            return jsonify({
                "codigo": codigo,
                "nombres": ["GRUPO / CATEGORÍA"], 
                "tiene_imagen": True,
                "tiene_modelo_3d": codigo in modelos_disponibles,
                "tiene_diagrama": codigo in diagramas_disponibles,
                "es_grupo": True, 
                "imagen_urls": [f"/media/img/{codigo}/{nombre}" for nombre in nombres],
                "imagen_url": f"/media/img/{codigo}/{nombres[0]}" if nombres else None,
                "num_vins": 0,
                "apariciones": []
            })
        return jsonify({"error": "Código no encontrado"}), 404
    
    resultado = dict(info)
    resultado["piezas_comunes_es"] = [
        TRADUCCION_PIEZA_COMUN.get(p, p) for p in info["piezas_comunes"]
    ]
    nombres = info.get("imagenes", [])
    resultado["imagen_urls"] = [f"/media/img/{codigo}/{nombre}" for nombre in nombres]
    resultado["imagen_url"] = resultado["imagen_urls"][0] if resultado["imagen_urls"] else None
    resultado["modelo_3d_url"] = f"/media/model/{codigo}" if info["tiene_modelo_3d"] else None
    resultado["diagrama_url"] = f"/media/svg/{codigo}" if info["tiene_diagrama"] else None
    return jsonify(resultado)

@app.route("/api/buscar")
def api_buscar():
    q = request.args.get("q", "").strip().lower()
    solo_imagen = request.args.get("solo_imagen") == "1"
    solo_3d = request.args.get("solo_3d") == "1"
    if len(q) < 2:
        return jsonify([])
    
    resultados = []
    
    # Búsqueda de VINs
    for vin in vins_arboles.keys():
        if q in vin.lower():
            resultados.append({
                "tipo": "vin",
                "id": vin,
                "nombre": vin
            })
        if len(resultados) >= 20:
            break

    # Búsqueda de Piezas
    for codigo, info in indice_piezas.items():
        if solo_imagen and not info["tiene_imagen"]:
            continue
        if solo_3d and not info["tiene_modelo_3d"]:
            continue
        nombre_match = any(q in n.lower() for n in info["nombres"])
        if q in codigo.lower() or nombre_match:
            primera_aparicion = info["apariciones"][0] if info["apariciones"] else None
            resultados.append({
                "tipo": "parte",
                "codigo": codigo,
                "nombre": info["nombres"][0] if info["nombres"] else "",
                "tiene_imagen": info["tiene_imagen"],
                "tiene_modelo_3d": info["tiene_modelo_3d"],
                "num_vins": info["num_vins"],
                "rama_ejemplo": primera_aparicion["rama"] if primera_aparicion else "",
            })
        if len(resultados) >= 100:
            break
            
    return jsonify(resultados)

@app.route("/media/img/<codigo>/<nombre>")
def media_img_nombre(codigo, nombre):
    if ".." in nombre or "/" in nombre or "\\" in nombre:
        return "Nombre inválido", 400
    return send_from_directory(IMAGENES_DIR, nombre)

@app.route("/media/img/<codigo>")
def media_img(codigo):
    nombres = imagenes_disponibles.get(codigo, [])
    if not nombres:
        return "No encontrado", 404
    return send_from_directory(IMAGENES_DIR, nombres[0])

@app.route("/media/model/<codigo>")
def media_model(codigo):
    nombre = modelos_disponibles.get(codigo)
    if not nombre:
        return "No encontrado", 404
    return send_from_directory(MODELOS_DIR, nombre, as_attachment=True)

@app.route("/media/svg/<codigo>")
def media_svg(codigo):
    nombre = diagramas_disponibles.get(codigo)
    if not nombre:
        return "No encontrado", 404
    return send_from_directory(DIAGRAMAS_DIR, nombre)

@app.route("/")
def index():
    html_path = BASE_DIR / "templates" / "index_template.html"
    if not html_path.exists():
        html_path = BASE_DIR / "index_template.html"
    if not html_path.exists():
        return "No se encontró el archivo index_template.html", 404
    return render_template_string(html_path.read_text(encoding="utf-8"))

if __name__ == "__main__":
    cargar_todo()
    app.run(host="127.0.0.1", port=5000, debug=False)