# =============================================================================
# KARDEX RS650 - PROYECTO NAIROBI
# SERVICIO PRINCIPAL
# =============================================================================

import os
import xmlrpc.client
import pyodbc
import time
import logging
import threading
import queue
from datetime import datetime, timedelta

import kardex_productos
from kardex_credenciales import URL_ODOO, BASE_DATOS, USUARIO, CLAVE_API, DB_CONN_STR

# =============================================================================
# LOGGING
# =============================================================================
DIRECTORIO_BASE = os.path.dirname(os.path.abspath(__file__))

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s[%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(DIRECTORIO_BASE, "kardex_servicio.log"), encoding="utf-8"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger(__name__)

# =============================================================================
# CONSTANTES
# =============================================================================
BODEGA_KARDEX  = "01/Bodega Centro"
INTERVALO_SEG  = 5
MAX_REINTENTOS = 3
TABLA_INPUT    = "dbo.KDX_INPUT"
TIPO_INGRESO   = 1
TIPO_SALIDA    = 2
TIMEOUT_SEG    = 7200   # 2 horas maximo de espera para picking
TIMEOUT_INGRESO_SEG = 172800  # 48 horas maximo de espera para ingresos
POLL_SEG       = 5      # Frecuencia de consulta al historial

# Colores UI estándar para los mensajes en Odoo
COLOR_INFO  = "#111FA2" # Azul
COLOR_WARN  = "#CF4B00" # Naranja
COLOR_ERROR = "#740938" # Rojo

cola_pedidos    = queue.Queue()
lock_ordenes    = threading.Lock()
maquina_ocupada = False

# =============================================================================
# CONEXIONES Y HERRAMIENTAS
# =============================================================================
def get_sql_connection():
    return pyodbc.connect(DB_CONN_STR, timeout=10)

def get_odoo_proxies():
    try:
        seguridad = xmlrpc.client.ServerProxy(URL_ODOO + "/xmlrpc/2/common")
        uid = seguridad.authenticate(BASE_DATOS, USUARIO, CLAVE_API, {})
        if not uid:
            return None, None
        datos = xmlrpc.client.ServerProxy(URL_ODOO + "/xmlrpc/2/object")
        return uid, datos
    except Exception:
        return None, None

def traducir_motivo(codigo_motivo):
    motivos = {
        0: "Operacion normal",
        1: "Stock insuficiente en asignacion",
        2: "Stock insuficiente en bandeja",
        3: "Espacio insuficiente",
        4: "Emplazamiento lleno",
        8: "Cantidad reducida por falta de material",
        9: "Confirmacion inferior a la requerida"
    }
    return motivos.get(codigo_motivo, f"Observacion no catalogada (codigo {codigo_motivo})")

def extraer_referencia(nombre_producto):
    nombre = str(nombre_producto).strip()
    return nombre.split("]")[0].replace("[", "").strip().upper() if "[" in nombre else nombre.upper()

def construir_url_picking(picking_id):
    base = URL_ODOO.rstrip("/")
    return f"{base}/web#id={picking_id}&model=stock.picking&view_type=form"

# =============================================================================
# PROTECCION CONTRA DOBLE PROCESAMIENTO
# =============================================================================
def orden_ya_fue_procesada(datos, uid, picking_id, orden_nombre, tipo_sql):
    if tipo_sql == TIPO_INGRESO:
        return False

    try:
        with get_sql_connection() as cnx:
            cur = cnx.cursor()
            cur.execute("""
                SELECT COUNT(1) FROM PowerPick.dbo.HistoryMasterorder 
                WHERE MasterorderName = ?
            """, (orden_nombre,))
            if cur.fetchone()[0] > 0:
                return True
    except Exception as exc:
        log.error("SQL | Error verificando si pedido ya fue procesado: %s", exc)
        
    try:
        info = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'stock.picking', 'read',
                                [picking_id], {'fields': ['state']})
        if info and info[0].get('state') == 'done':
            return True
    except Exception as exc:
        log.error("Error verificando state del picking %s: %s", picking_id, exc)

    return False

# =============================================================================
# NOTIFICACIONES ODOO
# =============================================================================
def enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original):
    if partner_id:
        ping_texto = f"🔔 @{partner_name}: Tienes una notificacion del Kardex sobre el pedido {orden_original}."
        for _ in range(3):
            try:
                datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'stock.picking', 'message_post',
                                 [[picking_id]],
                                 {'body': ping_texto, 'message_type': 'comment',
                                  'partner_ids': [partner_id]})
                return
            except Exception:
                time.sleep(2)

def enviar_mensaje_html(datos, uid, picking_id, mensaje):
    for _ in range(3):
        try:
            datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'mail.message', 'create', [{
                'model': 'stock.picking',
                'res_id': picking_id,
                'body': "<b>[KARDEX RS650]:</b><br><br>" + mensaje,
                'message_type': 'comment'
            }])
            return
        except Exception:
            time.sleep(2)

# =============================================================================
# PROCESAMIENTO DE PEDIDOS
# =============================================================================
def validar_producto_en_kardex(referencia, cantidad, tipo_sql):
    resultado = {"apto": False, "cantidad_real": 0, "stock_actual": 0}
    try:
        with get_sql_connection() as cnx:
            cur = cnx.cursor()
            if tipo_sql == TIPO_INGRESO:
                cur.execute("""
                    SELECT COUNT(1) FROM PowerPick.dbo.Materialbase m
                    INNER JOIN PowerPick.dbo.LocContent lc ON m.MaterialId = lc.MaterialId
                    WHERE LTRIM(RTRIM(m.MaterialName)) = ?
                """, (referencia,))
                if cur.fetchone()[0] > 0:
                    resultado.update({"apto": True, "cantidad_real": cantidad})
            else:
                cur.execute("""
                    SELECT SUM(lc.QuantityCurrent) FROM PowerPick.dbo.Materialbase m
                    INNER JOIN PowerPick.dbo.LocContent lc ON m.MaterialId = lc.MaterialId
                    WHERE LTRIM(RTRIM(m.MaterialName)) = ?
                """, (referencia,))
                fila  = cur.fetchone()[0]
                stock = float(fila) if fila is not None else 0.0
                resultado["stock_actual"] = stock
                if stock > 0:
                    resultado.update({
                        "apto": True,
                        "cantidad_real": cantidad if stock >= cantidad else int(stock)
                    })
    except Exception as exc:
        log.error("SQL | Falla al verificar producto '%s': %s", referencia, exc)
    return resultado


def procesar_picking(datos, uid, picking_id, partner_name, partner_id, orden_original):
    orden_nombre = orden_original.replace("/", "-")
    url_pedido   = construir_url_picking(picking_id)
    
    log.info("Iniciando validaciones para pedido: %s | URL: %s", orden_nombre, url_pedido)

    # Validacion: Si ya fue procesado por el Kardex no lo repite aunque se reinicie el servicio
    try:
        info = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'stock.picking', 'read',
                                [picking_id], {'fields': ['location_dest_id']})
    except Exception:
        return
    if not info:
        return

    tipo_sql     = TIPO_INGRESO if BODEGA_KARDEX in info[0]['location_dest_id'][1] else TIPO_SALIDA
    accion_label = "INGRESAR productos a la maquina" if tipo_sql == TIPO_INGRESO else "EXTRAER productos de la maquina"
    accion_emoji = "📥" if tipo_sql == TIPO_INGRESO else "📤"

    if orden_ya_fue_procesada(datos, uid, picking_id, orden_nombre, tipo_sql):
        log.warning("Orden %s ya fue procesada previamente. Cancelando procesamiento.", orden_nombre)
        enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original)
        enviar_mensaje_html(datos, uid, picking_id,
            f"⚠️ <span style='color:{COLOR_WARN};'><b>Pedido ya procesado</b></span><br>"
            f"El pedido <b>{orden_original}</b> ya fue completado previamente por el Kardex. "
            f"Si deseas realizar otra accion, crea un nuevo documento.")
        return

    # --- Validacion de estado para ingresos ---
    if tipo_sql == TIPO_INGRESO:
        try:
            estado_info = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'stock.picking', 'read',
                                           [picking_id], {'fields': ['state']})
            estado_actual = estado_info[0].get('state') if estado_info else None
        except Exception:
            estado_actual = None

        if estado_actual != 'done':
            log.warning("Orden %s | Pedido no esta en estado 'Hecho' (state=%s). Abortando ingreso.", orden_nombre, estado_actual)
            enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original)
            enviar_mensaje_html(datos, uid, picking_id,
                f"⚠️ <span style='color:{COLOR_WARN};'><b>Pedido aún no validado en Odoo:</b></span><br>"
                f"@{partner_name}, el pedido <b>{orden_original}</b> todavía no figura como <b>Hecho</b> en Odoo, "
                f"por lo que el Kardex no puede procesarlo en este momento.<br><br>"
                f"<i>Por favor, valida y confirma el traslado en Odoo y vuelve a llamar al Kardex cuando el pedido esté en estado <b>Hecho</b>.</i>")
            return

    log.info("Procesando Orden: %s | Accion: %s", orden_nombre, "INGRESO" if tipo_sql == TIPO_INGRESO else "SALIDA")

    try:
        if tipo_sql == TIPO_INGRESO:
            excluir_estados = ['draft', 'cancel']       # Ingreso: picking ya está done, sus moves también
        else:
            excluir_estados = ['draft', 'cancel', 'done']  # Salida: no debe estar validado aún

        lineas = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'stock.move', 'search_read',
                                  [[('picking_id', '=', picking_id),
                                    ('state', 'not in', excluir_estados)]],
                                  {'fields': ['id', 'product_id', 'product_uom_qty']})
    except Exception:
        return

    if not lineas:
        log.warning("Orden %s | Sin movimientos pendientes de procesar.", orden_nombre)
        enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original)
        enviar_mensaje_html(datos, uid, picking_id,
            f"ℹ️ <span style='color:{COLOR_INFO};'><b>Sin movimientos pendientes:</b></span><br>"
            f"@{partner_name}, el pedido <b>{orden_original}</b> no tiene productos con "
            f"movimientos pendientes de procesar. Posiblemente ya fue completado o esta en borrador.")
        return

    productos_a_procesar   = []
    omitidos               = []
    cantidades_solicitadas = {}
    movimientos_odoo       = {}

    # --- Consolidar líneas del pedido por referencia (maneja productos duplicados) ---
    # Si el mismo producto aparece en varias líneas (Ej: Producto A x10 y Producto A x11),
    # se acumulan sus cantidades y se guardan todos sus IDs de movimiento.
    cantidades_por_ref  = {}  # ref -> cantidad total acumulada
    movimientos_por_ref = {}  # ref -> [lista de IDs de stock.move]
    demandas_por_ref    = {}  # ref -> [lista de demandas por línea, paralela a movimientos_por_ref]

    for linea in lineas:
        ref      = extraer_referencia(linea.get('product_id', ['', ''])[1])
        cantidad = int(linea.get('product_uom_qty', 0))
        if cantidad <= 0:
            continue
        cantidades_por_ref[ref] = cantidades_por_ref.get(ref, 0) + cantidad
        if ref not in movimientos_por_ref:
            movimientos_por_ref[ref] = []
            demandas_por_ref[ref]    = []
        movimientos_por_ref[ref].append(linea['id'])
        demandas_por_ref[ref].append(cantidad)

    for ref, cantidad_total in cantidades_por_ref.items():
        movimientos_odoo[ref] = movimientos_por_ref[ref]  # lista de IDs
        val = validar_producto_en_kardex(ref, cantidad_total, tipo_sql)
        if val["apto"]:
            productos_a_procesar.append({"material": ref, "cantidad": val["cantidad_real"]})
            cantidades_solicitadas[ref] = cantidad_total
        else:
            omitidos.append((ref, val["stock_actual"]))

    if not productos_a_procesar:
        log.warning("Orden %s | Ningun producto disponible en el Kardex. Operacion cancelada.", orden_nombre)
        detalle_omitidos = "".join([
            f"<li>❌ <b>{r}</b>"
            + (f" — Sin stock en la maquina (disponible: 0 und)" if tipo_sql == TIPO_SALIDA else " — Sin ubicacion en la maquina")
            + "</li>"
            for r, _ in omitidos
        ])
        enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original)
        enviar_mensaje_html(datos, uid, picking_id,
            f"❌ <span style='color:{COLOR_ERROR};'><b>Operacion cancelada:</b></span><br>"
            f"@{partner_name}, ninguno de los productos del pedido <b>{orden_original}</b> "
            f"puede ser procesado por la maquina.<br><br>"
            f"<b>Productos no disponibles en el Kardex:</b><ul>{detalle_omitidos}</ul>"
            f"Por favor, gestiona estos productos desde la estanteria fisica.")
        return

    # --- Insertar en KDX_INPUT ---
    exito = False
    for intento in range(MAX_REINTENTOS):
        try:
            with get_sql_connection() as cnx:
                cur = cnx.cursor()
                for p in productos_a_procesar:
                    cur.execute(
                        "INSERT INTO dbo.KDX_INPUT (ORDEN, MATERIAL, CANTIDAD, TIPO, ESTADO, BORRAR) "
                        "VALUES (?, ?, ?, ?, 0, 0)",
                        (orden_nombre, p["material"], p["cantidad"], tipo_sql)
                    )
                cnx.commit()
            exito = True
            break
        except Exception:
            time.sleep(2)

    if not exito:
        enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original)
        enviar_mensaje_html(datos, uid, picking_id,
            f"❌ <span style='color:{COLOR_ERROR};'><b>Error de comunicacion interna:</b></span><br>"
            f"@{partner_name}, no fue posible enviar la instruccion a la base de datos de la maquina "
            f"para el pedido <b>{orden_original}</b>. Por favor, notifica al administrador del sistema.")
        return

    # -------------------------------------------------------------------------
    # MENSAJE INICIAL AL OPERARIO
    # -------------------------------------------------------------------------
    lista_aptos = ""
    for p in productos_a_procesar:
        mat          = p['material']
        cant_enviada = p['cantidad']
        cant_odoo    = cantidades_solicitadas.get(mat, cant_enviada)
        if cant_enviada < cant_odoo:
            # Solo aplica en salida: la máquina tiene menos stock del que pide el pedido
            lista_aptos += (
                f"<li>⚠️ <span style='color:{COLOR_WARN};'><b>{mat}</b>: "
                f"El pedido solicita {cant_odoo} und pero la maquina solo dispone de {cant_enviada} und. "
                f"Se procesaran las {cant_enviada} und disponibles.</span></li>"
            )
        else:
            lista_aptos += f"<li>✅ <b>{mat}</b> — Cantidad a procesar: {cant_enviada} und</li>"

    lista_omitidos = ""
    if omitidos:
        for ref, stock in omitidos:
            if tipo_sql == TIPO_SALIDA:
                lista_omitidos += f"<li>⚠️ <b>{ref}</b> — Sin stock en la maquina</li>"
            else:
                lista_omitidos += f"<li>⚠️ <b>{ref}</b> — Sin ubicacion en la maquina</li>"

    seccion_omitidos = ""
    if lista_omitidos:
        seccion_omitidos = (
            f"<br>⚠️ <span style='color:{COLOR_WARN};'><b>Productos no disponibles en el Kardex "
            f"(gestionar desde estanteria fisica):</b></span>"
            f"<ul>{lista_omitidos}</ul>"
        )

    msg_inicio = (
        f"{accion_emoji} <b>¡Es tu turno, @{partner_name}!</b><br>"
        f"La maquina recibio la instruccion para <b>{accion_label}</b> "
        f"del pedido <b>{orden_original}</b>.<br><br>"
        f"✅ <b>Productos enviados a la maquina:</b>"
        f"<ul>{lista_aptos}</ul>"
        f"{seccion_omitidos}"
        f"<br>⏳ <i>Acercate a la maquina, completa la operacion y presiona <b>Confirmar</b>.</i>"
    )

    enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original)
    enviar_mensaje_html(datos, uid, picking_id, msg_inicio)

    ahora = datetime.now() - timedelta(minutes=1)

    # =========================================================================
    # ESPERA OFICIAL: el Kardex elimina la orden de Masterorder cuando termina.
    # Fase 1: esperar a que aparezca (el Kardex lee KDX_INPUT y crea la orden).
    # Fase 2: esperar a que desaparezca (el Kardex completó la orden).
    # =========================================================================
    respuestas    = []
    inicio_espera = datetime.now()
    log.info("Orden %s | Esperando a que el Kardex tome la orden...", orden_nombre)
    # --- Fase 1: esperar a que aparezca en Masterorder ---
    orden_aparecio = False
    while True:
        if (tipo_sql == TIPO_SALIDA and (datetime.now() - inicio_espera).total_seconds() > TIMEOUT_SEG) or \
           (tipo_sql == TIPO_INGRESO and (datetime.now() - inicio_espera).total_seconds() > TIMEOUT_INGRESO_SEG):
            log.warning("Timeout en fase 1 para %s. El Kardex nunca tomo la orden.", orden_nombre)
            break
        try:
            with get_sql_connection() as cnx:
                cur = cnx.cursor()
                cur.execute("""
                    SELECT COUNT(1) FROM PowerPick.dbo.Masterorder
                    WHERE MasterorderName = ?
                """, (orden_nombre,))
                if cur.fetchone()[0] > 0:
                    orden_aparecio = True
                    log.info("Orden %s | Kardex tomo la orden. Esperando que finalice...", orden_nombre)
                    break
                else:
                    log.info("Orden %s | Esperando que el Kardex tome la orden...", orden_nombre)
        except Exception as exc:
            log.error("Error en fase 1 de %s: %s", orden_nombre, exc)
        time.sleep(POLL_SEG)
    # --- Fase 2: esperar a que desaparezca de Masterorder ---
    if orden_aparecio:
        while True:
            if (tipo_sql == TIPO_SALIDA and (datetime.now() - inicio_espera).total_seconds() > TIMEOUT_SEG) or \
               (tipo_sql == TIPO_INGRESO and (datetime.now() - inicio_espera).total_seconds() > TIMEOUT_INGRESO_SEG):
                log.warning("Timeout en fase 2 para %s. Reportando con lo disponible.", orden_nombre)
                break
            try:
                with get_sql_connection() as cnx:
                    cur = cnx.cursor()
                    cur.execute("""
                        SELECT COUNT(1) FROM PowerPick.dbo.Masterorder
                        WHERE MasterorderName = ?
                    """, (orden_nombre,))
                    activa = cur.fetchone()[0] > 0
                    if activa:
                        log.info("Orden %s | Kardex trabajando...", orden_nombre)
                    else:
                        cur.execute("""
                            SELECT h.MaterialName, h.QuantityConfirmed, h.MotiveType
                            FROM PowerPick.dbo.History h
                            INNER JOIN PowerPick.dbo.HistoryMasterorder hmo
                                ON h.HistMasterorderId = hmo.HistMasterorderId
                            WHERE hmo.MasterorderName = ?
                              AND h.Creationdate >= ?
                        """, (orden_nombre, ahora))
                        respuestas = cur.fetchall()
                        log.info("Orden %s | Kardex finalizo. Confirmaciones recibidas: %d.",
                                 orden_nombre, len(respuestas))
                        break
            except Exception as exc:
                log.error("Error en fase 2 de %s: %s", orden_nombre, exc)
            time.sleep(POLL_SEG)

    # =========================================================================
    # LECTURA FINAL
    # =========================================================================
    materiales_procesados = {}
    for row in respuestas:
        mat    = str(row[0]).strip()
        cant   = int(row[1]) if row[1] is not None else 0
        motivo = int(row[2]) if row[2] is not None else 0
        if mat not in materiales_procesados:
            materiales_procesados[mat] = {'cant': 0, 'motivos': set()}
        materiales_procesados[mat]['cant']    += cant
        materiales_procesados[mat]['motivos'].add(motivo)

    # -------------------------------------------------------------------------
    # REPORTE FINAL AL OPERARIO
    # -------------------------------------------------------------------------
    if materiales_procesados:
        items_reporte = ""

        for mat, data in materiales_procesados.items():
            cant_kardex = data['cant']
            motivos_set = data['motivos']
            observacion = " / ".join([traducir_motivo(m) for m in motivos_set])
            cant_pedida = cantidades_solicitadas.get(mat, 0)
            
            # Comprobación de que la máquina reportó una alerta (Ej: Emplazamiento Lleno)
            tiene_advertencia = any(m != 0 for m in motivos_set)

            if mat in movimientos_odoo and tipo_sql == TIPO_SALIDA:
                for intento in range(3):
                    try:
                        ids_movimiento   = movimientos_odoo[mat]
                        demandas         = movimientos_por_ref[mat]
                        total_demandado  = sum(demandas)

                        if len(ids_movimiento) == 1 or total_demandado == 0:
                            datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'stock.move', 'write',
                                             [ids_movimiento, {'quantity': cant_kardex}])
                            log.info("Odoo actualizado: %s -> %s und (1 movimiento).", mat, cant_kardex)
                        else:
                            restante = cant_kardex
                            for i, (mov_id, demanda) in enumerate(zip(ids_movimiento, demandas)):
                                if i < len(ids_movimiento) - 1:
                                    asignado = int(cant_kardex * demanda / total_demandado)
                                else:
                                    asignado = restante
                                datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'stock.move', 'write',
                                                 [[mov_id], {'quantity': asignado}])
                                restante -= asignado
                                log.info("Odoo actualizado: %s | mov %s -> %s und (proporcion %s/%s).",
                                         mat, mov_id, asignado, demanda, total_demandado)
                        break
                    except Exception as e:
                        if intento < 2:
                            time.sleep(2)
                        else:
                            log.error("No se pudo actualizar Odoo para %s: %s", mat, e)

            # --- MENSAJES FÁCTICOS ---
            # Si el Kardex tuvo algún problema reportado en la base de datos (Ej: 4 - Emplazamiento Lleno),
            # NO muestra el check OK verde, sino una advertencia naranja, sin importar si las cantidades cuadran o no.
            if tiene_advertencia:
                items_reporte += (
                    f"<li>⚠️ <span style='color:{COLOR_WARN};'><b>{mat}</b>: "
                    f"{cant_kardex} und procesadas. <br>"
                    f"<b>¡ATENCION!</b> El Kardex reportó un problema: <i>{observacion}</i>. "
                    f"Verifica físicamente que no haya quedado producto por fuera.</span></li>"
                )
            elif cant_kardex == cant_pedida:
                items_reporte += (
                    f"<li>✅ <b>{mat}</b>: {cant_kardex} und procesadas. "
                    f"<i>(Operacion normal)</i></li>"
                )
            elif cant_kardex == 0:
                items_reporte += (
                    f"<li>❌ <span style='color:{COLOR_ERROR};'><b>{mat}</b>: "
                    f"0 de {cant_pedida} und procesadas (Faltante).</span></li>"
                )
            elif cant_kardex < cant_pedida:
                items_reporte += (
                    f"<li>⚠️ <span style='color:{COLOR_WARN};'><b>{mat}</b>: "
                    f"{cant_kardex} de {cant_pedida} und procesadas (Cantidad Incompleta).</span></li>"
                )
            else:
                items_reporte += (
                    f"<li>⚠️ <span style='color:{COLOR_WARN};'><b>{mat}</b>: "
                    f"{cant_kardex} und procesadas (Exceso, pedido era de {cant_pedida}).</span></li>"
                )

        msg_fin = (
            f"✅ <b>Operacion finalizada, @{partner_name}.</b><br>"
            f"El pedido <b>{orden_original}</b> ha sido procesado por el Kardex.<br><br>"
            f"📊 <b>Resumen de la operacion:</b>"
            f"<ul>{items_reporte}</ul>"
        )

        enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original)
        enviar_mensaje_html(datos, uid, picking_id, msg_fin)
        log.info("[EXITO] Orden %s completada.", orden_nombre)
    else:
        enviar_ping_odoo(datos, uid, picking_id, partner_id, partner_name, orden_original)
        enviar_mensaje_html(datos, uid, picking_id,
            f"⚠️ <span style='color:{COLOR_WARN};'><b>Operacion sin confirmacion del Kardex:</b></span><br>"
            f"@{partner_name}, el tiempo de espera se agoto para el pedido <b>{orden_original}</b> "
            f"y no se recibieron confirmaciones de la maquina. "
            f"Verifica fisicamente que la operacion se haya completado.")
        log.warning("Orden %s: sin registros en historial tras espera.", orden_nombre)


# =============================================================================
# HILO SECUNDARIO (PRODUCTOS)
# =============================================================================
ARCHIVO_ULTIMO_ID_PRODUCTOS = os.path.join(DIRECTORIO_BASE, "kardex_ultimo_id_productos.txt")

def _leer_ultimo_id_productos():
    """Lee el ultimo ID procesado desde disco para sobrevivir reinicios."""
    try:
        with open(ARCHIVO_ULTIMO_ID_PRODUCTOS, "r") as f:
            return int(f.read().strip())
    except Exception:
        return 0

def _guardar_ultimo_id_productos(ultimo_id):
    """Persiste el ultimo ID procesado en disco."""
    try:
        with open(ARCHIVO_ULTIMO_ID_PRODUCTOS, "w") as f:
            f.write(str(ultimo_id))
    except Exception as exc:
        log.warning("No se pudo persistir ultimo_id de productos: %s", exc)

def hilo_escuchar_productos():
    uid, datos = None, None
    ultimo_id  = _leer_ultimo_id_productos()  # Persiste entre reinicios

    while True:
        try:
            if not uid:
                uid, datos = get_odoo_proxies()
            if not uid:
                time.sleep(10)
                continue

            if ultimo_id == 0:
                try:
                    m_ini = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'mail.message', 'search_read',
                                             [[('model', 'in', ['product.template', 'product.product'])]],
                                             {'fields': ['id'], 'limit': 1, 'order': 'id desc'})
                    ultimo_id = m_ini[0]['id'] if m_ini else 0
                    _guardar_ultimo_id_productos(ultimo_id)
                except Exception:
                    pass

            mensajes = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'mail.message', 'search_read',
                                        [[('model', 'in', ['product.template', 'product.product']),
                                          ('body', 'ilike', 'KARDEX RS650'),
                                          ('id', '>', ultimo_id)]],
                                        {'fields': ['id', 'res_id', 'model', 'author_id', 'body'],
                                         'order': 'id asc'})

            for msg in mensajes:
                ultimo_id = msg['id']
                _guardar_ultimo_id_productos(ultimo_id)  # Persistir tras cada mensaje leído

                cuerpo = str(msg.get('body', ''))
                if '[KARDEX RS650]:' in cuerpo or 'notificacion del Kardex' in cuerpo:
                    continue

                author_id = msg.get('author_id')
                pid   = author_id[0] if author_id else None
                pname = author_id[1] if author_id else "Operario"

                log.info("--> Nuevo mensaje detectado para crear producto (ID %s)", msg['res_id'])
                kardex_productos.procesar_solicitud_producto(datos, uid, msg['model'],
                                                             msg['res_id'], pid, pname)

        except Exception:
            pass
        time.sleep(INTERVALO_SEG)


# =============================================================================
# WORKER PRINCIPAL (PEDIDOS)
# =============================================================================
def worker_procesador(ordenes_procesadas):
    global maquina_ocupada
    while True:
        t = cola_pedidos.get()
        maquina_ocupada = True
        try:
            procesar_picking(t["datos"], t["uid"], t["picking_id"],
                             t["partner_name"], t["partner_id"],
                             t["orden_original"])
        except Exception as e:
            log.error("Error inesperado en worker: %s", e)
        finally:
            with lock_ordenes:
                ordenes_procesadas.discard(t["picking_id"])
            maquina_ocupada = False
            cola_pedidos.task_done()


def iniciar_servicio():
    log.info("============================================================")
    log.info("  PROYECTO NAIROBI - KARDEX RS650 INICIADO")
    log.info("============================================================")

    threading.Thread(target=hilo_escuchar_productos, daemon=True).start()

    uid, datos         = None, None
    ordenes_procesadas = set()
    ultimo_id          = 0

    threading.Thread(target=worker_procesador, args=(ordenes_procesadas,), daemon=True).start()

    while True:
        try:
            if not uid:
                uid, datos = get_odoo_proxies()
            if not uid:
                time.sleep(10)
                continue

            if ultimo_id == 0:
                try:
                    m_ini = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'mail.message', 'search_read',
                                             [[('model', '=', 'stock.picking')]],
                                             {'fields': ['id'], 'limit': 1, 'order': 'id desc'})
                    ultimo_id = m_ini[0]['id'] if m_ini else 0
                except Exception as e:
                    pass

            mensajes = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'mail.message', 'search_read',
                                        [[('model', '=', 'stock.picking'),
                                          ('body', 'ilike', 'KARDEX RS650'),
                                          ('id', '>', ultimo_id)]],
                                        {'fields': ['id', 'res_id', 'author_id', 'body'],
                                         'order': 'id asc'})

            for msg in mensajes:
                ultimo_id = msg['id']

                cuerpo = str(msg.get('body', ''))
                if '[KARDEX RS650]:' in cuerpo or 'notificacion del Kardex' in cuerpo:
                    continue

                author_id = msg.get('author_id')
                pname     = author_id[1] if author_id else "Operario"
                pid       = author_id[0] if author_id else None

                info = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, 'stock.picking', 'read',
                                        [msg['res_id']], {'fields': ['name']})
                orden_ori = info[0]['name'] if info else "Desconocida"

                # ----------------------------------------------------------------
                # Validacion de memoria (Solo los que ESTAN en proceso/cola ahora mismo)
                # ----------------------------------------------------------------
                with lock_ordenes:
                    ya_en_sesion = msg['res_id'] in ordenes_procesadas
                
                if ya_en_sesion:
                    log.info("Orden %s ya esta encolada o ejecutandose. Avisando al operario.", orden_ori.replace("/", "-"))
                    enviar_ping_odoo(datos, uid, msg['res_id'], pid, pname, orden_ori)
                    enviar_mensaje_html(datos, uid, msg['res_id'],
                        f"⚠️ <span style='color:{COLOR_WARN};'><b>Pedido ya en curso:</b></span><br>"
                        f"@{pname}, el pedido <b>{orden_ori}</b> ya fue recibido por el Kardex "
                        f"y se encuentra procesándose o en fila de espera en este momento.<br><br>"
                        f"<i>Te notificaremos automáticamente cuando finalice, no es necesario volver a llamarlo.</i>")
                    continue

                log.info("--> Nuevo mensaje detectado para la orden %s", orden_ori)

                pedidos_en_fila = cola_pedidos.qsize()
                if maquina_ocupada or pedidos_en_fila > 0:
                    total_en_cola = pedidos_en_fila + (1 if maquina_ocupada else 0)
                    log.info("Orden %s encolada. Posicion en cola: %d.", orden_ori.replace("/", "-"), total_en_cola)
                    aviso = (
                        f"⏳ <span style='color:{COLOR_WARN};'><b>Pedido en fila de espera:</b></span><br>"
                        f"@{pname}, la maquina Kardex esta ocupada en este momento. "
                        f"El pedido <b>{orden_ori}</b> se procesara automaticamente "
                        f"cuando llegue su turno. Posicion en cola: <b>{total_en_cola}</b>.<br><br>"
                        f"<i>El Kardex te notificara cuando comience.</i>"
                    )
                    enviar_ping_odoo(datos, uid, msg['res_id'], pid, pname, orden_ori)
                    enviar_mensaje_html(datos, uid, msg['res_id'], aviso)

                # Registrar en memoria ANTES de encolar
                with lock_ordenes:
                    ordenes_procesadas.add(msg['res_id'])

                cola_pedidos.put({
                    "datos": datos, "uid": uid,
                    "picking_id": msg['res_id'],
                    "partner_name": pname, "partner_id": pid,
                    "orden_original": orden_ori
                })

        except Exception:
            pass
        time.sleep(INTERVALO_SEG)

if __name__ == "__main__":
    iniciar_servicio()