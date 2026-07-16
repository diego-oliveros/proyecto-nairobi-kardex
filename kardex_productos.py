# =============================================================================
# KARDEX RS650 - PROYECTO NAIROBI
# MODULO DE PRODUCTOS
# =============================================================================

import time
import logging

from kardex_credenciales import URL_ODOO, BASE_DATOS, USUARIO, CLAVE_API, DB_CONN_STR

import pyodbc

# =============================================================================
# LOGGING
# =============================================================================
log = logging.getLogger(__name__)

# =============================================================================
# CONSTANTES
# =============================================================================
CLIENT_ID_FIJO         = '00000000-0000-0000-0000-000000000000'  # Reemplazar con el ClientId real del entorno
RECIPIENTE_POR_DEFECTO = 'Caja (400x200)/3'

# =============================================================================
# CONEXIONES
# =============================================================================
def get_sql_connection():
    return pyodbc.connect(DB_CONN_STR, autocommit=True, timeout=10)

# =============================================================================
# NOTIFICACIONES ODOO
# =============================================================================
def enviar_ping_odoo(datos, uid, modelo, res_id, partner_id, partner_name, nombre_producto):
    if partner_id:
        ping_texto = f"🔔 @{partner_name}: Tienes una notificacion del Kardex sobre el producto {nombre_producto}."
        for intento in range(3):
            try:
                datos.execute_kw(
                    BASE_DATOS, uid, CLAVE_API, modelo, 'message_post', [[res_id]],
                    {'body': ping_texto, 'message_type': 'comment', 'partner_ids': [partner_id]}
                )
                log.info("Notificacion (PING) enviada correctamente a Odoo.")
                return
            except Exception:
                log.warning("Micro-corte al enviar PING a Odoo (Intento %d/3).", intento + 1)
                time.sleep(2)
        log.error("Fallo definitivo al intentar enviar PING a Odoo.")

def enviar_mensaje_html(datos, uid, modelo, res_id, mensaje):
    for intento in range(3):
        try:
            datos.execute_kw(
                BASE_DATOS, uid, CLAVE_API,
                'mail.message', 'create', [{
                    'model': modelo,
                    'res_id': res_id,
                    'body': "<b>[KARDEX RS650]:</b><br><br>" + mensaje,
                    'message_type': 'comment'
                }]
            )
            log.info("Mensaje HTML (Chatter) enviado correctamente a Odoo.")
            return
        except Exception:
            log.warning("Micro-corte al enviar HTML a Odoo (Intento %d/3).", intento + 1)
            time.sleep(2)
    log.error("Fallo definitivo al intentar enviar mensaje HTML a Odoo.")

# =============================================================================
# LOGICA SQL: CREACION EN KARDEX
# =============================================================================
def crear_producto_en_kardex(referencia, nombre):
    try:
        with get_sql_connection() as cnx:
            cur = cnx.cursor()

            log.info("SQL -> Verificando si '%s' ya existe...", referencia)
            cur.execute("SELECT 1 FROM PowerPick.dbo.Materialbase WHERE MaterialName = ?", (referencia,))
            if cur.fetchone():
                log.info("SQL -> El producto ya existe. Saltando creacion.")
                return True, f"⛔ <b>Producto Existente:</b><br>La referencia <b>{referencia}</b> ya se encuentra registrada y enlazada en la base de datos del Kardex."

            log.info("SQL -> Paso 1/3: Insertando en Materialbase...")
            cur.execute(
                "INSERT INTO PowerPick.dbo.Materialbase (MaterialId, MaterialName, Info1) VALUES (NEWID(), ?, ?)",
                (referencia, nombre)
            )

            log.info("SQL -> Paso 2/3: Asignando recipiente (Materialstoragerule)...")
            cur.execute("""
                INSERT INTO PowerPick.dbo.Materialstoragerule
                (MaterialstorageruleId, MaterialId, BinId, isDefaultBin, RequiredCapacity, PacksizeUsageType, AlwaysUseNewLocation)
                SELECT NEWID(), mb.MaterialId,
                    (SELECT TOP 1 BinId FROM PowerPick.dbo.Bin WHERE BinName = ?),
                    1, 100, 1, 0
                FROM PowerPick.dbo.Materialbase mb WHERE mb.MaterialName = ?
            """, (RECIPIENTE_POR_DEFECTO, referencia))

            log.info("SQL -> Paso 3/3: Asignando propietario (Materialowner)...")
            cur.execute("""
                INSERT INTO PowerPick.dbo.Materialowner
                (MaterialownerId, MaterialId, MaterialAlias, ClientId, Creationdate)
                SELECT NEWID(), mb.MaterialId, ?, ?, GETDATE()
                FROM PowerPick.dbo.Materialbase mb WHERE mb.MaterialName = ?
            """, (referencia, CLIENT_ID_FIJO, referencia))

            cnx.commit()
            log.info("SQL -> Insercion completada en las 3 tablas.")
            return True, f"✅ <b>Sincronizacion Exitosa:</b><br>El producto <b>{referencia}</b> fue creado correctamente en el Kardex y asignado al recipiente '{RECIPIENTE_POR_DEFECTO}'."

    except Exception as e:
        log.error("SQL -> [ERROR FATAL] Detalles: %s", str(e))
        return False, f"❌ <b>Error de Base de Datos:</b><br>No fue posible inyectar el producto en el Kardex. Detalle tecnico: {str(e)}"

# =============================================================================
# PROCESADOR DE PRODUCTOS
# =============================================================================
def procesar_solicitud_producto(datos, uid, modelo_odoo, producto_id, partner_id, partner_name):
    try:
        info = datos.execute_kw(BASE_DATOS, uid, CLAVE_API, modelo_odoo, 'read',
                                [producto_id], {'fields': ['name', 'default_code']})
        if not info:
            log.warning("No se encontró información en Odoo para el ID %s", producto_id)
            return
        producto = info[0]
        referencia_raw = producto.get('default_code')
        nombre_raw     = producto.get('name')
    except Exception as e:
        log.error("Error leyendo producto %s desde Odoo: %s", producto_id, str(e))
        return

    if not referencia_raw:
        log.info("Producto %s rechazado por no tener Referencia Interna.", nombre_raw)
        msg = (f"⚠️ <b>Alerta:</b><br>@{partner_name}, el producto <b>{nombre_raw}</b> no tiene una "
               f"'Referencia Interna'. El Kardex necesita este dato. Agrégalo en Odoo y vuelve a intentar.")
        enviar_ping_odoo(datos, uid, modelo_odoo, producto_id, partner_id, partner_name, str(nombre_raw))
        enviar_mensaje_html(datos, uid, modelo_odoo, producto_id, msg)
        return

    referencia = str(referencia_raw).strip().upper()
    nombre     = str(nombre_raw).strip()

    log.info("Procesando creación de producto: %s", referencia)
    exito, mensaje_resultado = crear_producto_en_kardex(referencia, nombre)

    enviar_ping_odoo(datos, uid, modelo_odoo, producto_id, partner_id, partner_name, referencia)
    enviar_mensaje_html(datos, uid, modelo_odoo, producto_id, f"ℹ️ @{partner_name}:<br><br>{mensaje_resultado}")
    log.info("--- Proceso finalizado para %s ---", referencia)
