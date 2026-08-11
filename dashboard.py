from flask import Blueprint, render_template, jsonify
from flask_login import login_required
from collections import Counter

dashboard_bp = Blueprint('dashboard', __name__)

vins_arboles_ref = {}
indice_piezas_ref = {}

# Diccionario inverso para traducir las clasificaciones al Español (de vuelta a llave)
CLASIFICACION_INVERSA = {
    "Pieza de choque / accidente": "Accidente",
    "Uso frecuente": "Uso frecuente",
    "Pieza de desgaste": "Desgaste",
    "No es repuesto / accesorio": "Accesorio",
    "Repuesto clase A": "Clase A",
    "Mantenimiento": "Mantenimiento"
}

@dashboard_bp.route('/dashboard')
@login_required
def dashboard_page():
    return render_template('dashboard.html')

@dashboard_bp.route('/api/dashboard/stats')
@login_required
def api_stats():
    # 1. KPI Básicos
    total_vins = len(vins_arboles_ref)
    total_piezas = len(indice_piezas_ref)
    total_img = sum(1 for p in indice_piezas_ref.values() if p.get('tiene_imagen'))
    total_3d = sum(1 for p in indice_piezas_ref.values() if p.get('tiene_modelo_3d'))
    total_svg = sum(1 for p in indice_piezas_ref.values() if p.get('tiene_diagrama'))

    # 2. Top 10 VINs con más piezas
    vin_piezas_count = []
    for vin, nodos in vins_arboles_ref.items():
        def contar_hojas(lista_nodos):
            count = 0
            for nodo in lista_nodos:
                if not nodo.get('children'): count += 1
                else: count += contar_hojas(nodo['children'])
            return count
        # Contamos las piezas únicas por VIN a través del índice de piezas
        count = 0
        for info in indice_piezas_ref.values():
            for ap in info.get('apariciones', []):
                if ap['vin'] == vin:
                    count += 1
                    break 
        vin_piezas_count.append({'vin': vin, 'count': count})
    
    top_vins = sorted(vin_piezas_count, key=lambda x: x['count'], reverse=True)[:10]

    # 3. Conteo de Estados
    estados_counter = Counter()
    for info in indice_piezas_ref.values():
        for estado in info.get('estados', ['Desconocido']):
            if estado == 'Efectivo': estados_counter['Efectivo'] += 1
            elif estado == 'Inválido': estados_counter['Inválido'] += 1
            elif estado == 'Pendiente de desguace': estados_counter['Pendiente'] += 1
            else: estados_counter[estado] += 1

    # 4. NUEVO: Top 10 Piezas con más imágenes
    piezas_con_imagenes = []
    for codigo, info in indice_piezas_ref.items():
        num_imagenes = len(info.get('imagenes', []))
        if num_imagenes > 0:
            piezas_con_imagenes.append({
                'codigo': codigo,
                'nombre': info['nombres'][0] if info['nombres'] else '(sin nombre)',
                'count': num_imagenes
            })
    top_piezas_img = sorted(piezas_con_imagenes, key=lambda x: x['count'], reverse=True)[:10]

    # 5. NUEVO: Distribución de Clasificaciones (Piezas Comunes)
    clasificaciones_counter = Counter()
    for info in indice_piezas_ref.values():
        for clasif_original in info.get('piezas_comunes', ['Sin clasificar']):
            # Traducimos del original si es necesario
            nombre_es = CLASIFICACION_INVERSA.get(clasif_original, clasif_original)
            clasificaciones_counter[nombre_es] += 1

    return jsonify({
        'total_vins': total_vins,
        'total_piezas': total_piezas,
        'total_img': total_img,
        'total_3d': total_3d,
        'total_svg': total_svg,
        'top_vins': top_vins,
        'estados': [{'estado': k, 'count': v} for k, v in estados_counter.items()],
        'top_piezas_img': top_piezas_img,
        'clasificaciones': [{'nombre': k, 'count': v} for k, v in clasificaciones_counter.items()]
    })