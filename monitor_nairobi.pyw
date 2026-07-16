# =============================================================================
# KARDEX RS650 - PROYECTO NAIROBI
# MONITOR DE SERVICIO
# =============================================================================

import tkinter as tk
from tkinter import scrolledtext, messagebox
import subprocess
import os
import urllib.request

# =============================================================================
# Importacion de credenciales al arranque del modulo, no dentro de hilos.
# Esto resuelve el problema de "Odoo sin conexion" cuando las credenciales
# usan DPAPI: al importar aqui, el descifrado ocurre en el hilo principal
# donde el contexto de usuario de Windows esta disponible correctamente.
# =============================================================================
try:
    from kardex_credenciales import URL_ODOO
except Exception:
    URL_ODOO = ""

# =============================================================================
# COLORES DEL PROYECTO NAIROBI (Estilo Dark / Terminal Profesional)
# =============================================================================
BG_COLOR     = "#1F3A64"
PANEL_BG     = "#132642"
LOG_BG       = "#0A192F"
TEXT_COLOR   = "#E2E8F0"
ACCENT_COLOR = "#58B6DA"

# Caracter de separador de bloque: solido, igual para pedidos y productos
SEP = "█"

def construir_url_picking(picking_id):
    base = URL_ODOO.rstrip("/") if URL_ODOO else ""
    return f"{base}/web#id={picking_id}&model=stock.picking&view_type=form"

def construir_url_producto(product_id):
    base = URL_ODOO.rstrip("/") if URL_ODOO else ""
    return f"{base}/web#id={product_id}&model=product.template&view_type=form"


class MonitorNairobi(tk.Tk):
    def __init__(self):
        super().__init__()

        # --- VALIDACION DE ARRANQUE ---
        estado_inicial = self.get_service_status()
        if estado_inicial != "RUNNING":
            self.withdraw()
            messagebox.showerror(
                "Servicio Detenido",
                "El servicio 'Proyecto NAIROBI' esta detenido.\n\n"
                "Por favor, inicie el servicio desde 'services.msc' antes de abrir el monitor."
            )
            self.destroy()
            return

        self.title("Proyecto NAIROBI — Monitor Kardex RS650")
        self.geometry("1000x700")
        self.configure(bg=BG_COLOR)

        # --- ENCABEZADO ---
        frame_header = tk.Frame(self, bg=BG_COLOR)
        frame_header.pack(fill=tk.X, pady=15)
        tk.Label(frame_header, text="PROYECTO NAIROBI", font=("Segoe UI", 26, "bold"),
                 bg=BG_COLOR, fg=ACCENT_COLOR).pack()
        tk.Label(frame_header, text="Middleware de Integracion Automatica", font=("Segoe UI", 11),
                 bg=BG_COLOR, fg="#A0AEC0").pack()

        # --- PANEL DE INDICADORES ---
        frame_status = tk.Frame(self, bg=PANEL_BG, bd=1, relief=tk.SOLID)
        frame_status.pack(fill=tk.X, padx=20, pady=10, ipadx=10, ipady=10)
        self.lbl_status = tk.Label(frame_status, text="⚙️  KARDEX: VERIFICANDO...",
                                   font=("Segoe UI", 13, "bold"), bg=PANEL_BG, fg="yellow")
        self.lbl_status.pack(side=tk.LEFT, padx=10)
        self.lbl_odoo = tk.Label(frame_status, text="☁️  ODOO: Verificando red...",
                                 font=("Segoe UI", 13, "bold"), bg=PANEL_BG, fg="#FFFFFF")
        self.lbl_odoo.pack(side=tk.RIGHT, padx=10)
        self.lbl_progreso = tk.Label(frame_status, text="",
                                     font=("Segoe UI", 11, "italic"), bg=PANEL_BG, fg="#58B6DA")
        self.lbl_progreso.pack(side=tk.LEFT, expand=True)

        # --- AREA DE LOG ---
        self.log_area = scrolledtext.ScrolledText(
            self, wrap=tk.WORD, bg=LOG_BG, fg=TEXT_COLOR,
            font=("Consolas", 11), insertbackground=TEXT_COLOR
        )
        self.log_area.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 20))

        # --- ESTILOS VISUALES ---
        # Pedidos: azul acento
        self.log_area.tag_config("HEADER_PEDIDO",   foreground="#58B6DA", font=("Consolas", 12, "bold"))
        # Productos: violeta
        self.log_area.tag_config("HEADER_PRODUCTO", foreground="#B794F4", font=("Consolas", 12, "bold"))
        # URL copiable: gris claro discreto
        self.log_area.tag_config("URL_TAG",         foreground="#718096", font=("Consolas", 10))
        self.log_area.tag_config("INFO",            foreground="#A0AEC0")
        self.log_area.tag_config("EXITO",           foreground="#00FF7F", font=("Consolas", 11, "bold"))
        self.log_area.tag_config("ERROR",           foreground="#FF4C4C", font=("Consolas", 11, "bold"))
        self.log_area.tag_config("WARNING",         foreground="#FFB84D", font=("Consolas", 11, "bold"))
        self.log_area.tag_config("SQL_TAG",         foreground="#DDA0DD")
        self.log_area.tag_config("WAITING",         foreground="#8892B0", font=("Consolas", 10, "italic"))
        self.log_area.tag_config("IGNORADO",        foreground="#718096", font=("Consolas", 10, "italic"))

        self.log_area.insert(tk.END, "Monitor NAIROBI iniciado correctamente.\n", "INFO")
        self.log_area.insert(tk.END, "Escuchando nuevas instrucciones desde Odoo...\n\n", "WAITING")
        self.log_area.config(state=tk.DISABLED)

        # --- VARIABLES DE CONTROL ---
        self.log_file_path          = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kardex_servicio.log")
        self.file_pointer           = 0
        self.estado_actual_servicio = ""
        # Acumula el picking_id del pedido actual para construir la URL
        self._picking_id_actual     = None
        # Acumula el product_id del producto actual para construir la URL
        self._product_id_actual     = None
        # Control del spam de "Kardex trabajando..."
        self._kardex_trabajando_orden = None
        self._kardex_trabajando_count = 0

        # --- INICIAR BUCLES ---
        self.check_status_loop()
        self.check_odoo_loop()
        self.read_log_file()

    # =========================================================================
    # UTILIDAD: ESCRITURA EN LOG CON AUTO-SCROLL INMEDIATO
    # Cada llamada a _log() habilita, escribe, hace scroll y deshabilita.
    # Esto garantiza que cada linea aparezca en pantalla en el momento exacto
    # en que se produce, sin esperar a que llegue el siguiente bloque de lineas.
    # =========================================================================
    def _log(self, texto, tag="INFO"):
        self.log_area.config(state=tk.NORMAL)
        self.log_area.insert(tk.END, texto, tag)
        self.log_area.see(tk.END)
        self.log_area.config(state=tk.DISABLED)

    def _sep_bloque(self, tag, ancho=80):
        """Linea de separacion con bloques solidos, uniforme para pedidos y productos."""
        self._log(SEP * ancho + "\n", tag)

    # =========================================================================
    # ESTADO DEL SERVICIO
    # =========================================================================
    def get_service_status(self):
        try:
            comando = ('Get-Service | Where-Object {$_.DisplayName -match "Nairobi"} '
                       '| Select-Object -ExpandProperty Status')
            resultado = subprocess.run(["powershell", "-Command", comando],
                                       capture_output=True, text=True, creationflags=0x08000000)
            salida = resultado.stdout.strip().upper()
            if   "RUNNING" in salida: return "RUNNING"
            elif "STOPPED" in salida: return "STOPPED"
            else:                     return "NOT_INSTALLED"
        except Exception:
            return "ERROR"

    def check_status_loop(self):
        nuevo_estado = self.get_service_status()

        if nuevo_estado == "RUNNING":
            self.lbl_status.config(text="⚙️  KARDEX: SERVICIO INICIADO", fg="#00FF7F")
        elif nuevo_estado == "STOPPED":
            self.lbl_status.config(text="🛑  KARDEX: SERVICIO DETENIDO", fg="#FF4C4C")
        else:
            self.lbl_status.config(text="⚠️  KARDEX: NO ENCONTRADO", fg="#FFB84D")

        if nuevo_estado != self.estado_actual_servicio:
            if nuevo_estado != "RUNNING":
                self._log("\n", "INFO")
                self._sep_bloque("ERROR")
                self._log(" 🛑  EL SERVICIO SE HA DETENIDO\n", "ERROR")
                self._log("     Reactivelo desde services.msc\n", "INFO")
                self._sep_bloque("ERROR")
                self._log("\n", "INFO")
            self.estado_actual_servicio = nuevo_estado

        self.after(3000, self.check_status_loop)

    # =========================================================================
    # ESTADO DE ODOO
    # La URL se importa al inicio del modulo (nivel de modulo), no aqui dentro.
    # Eso resuelve el problema de DPAPI: el descifrado ocurre en el hilo
    # principal de Windows donde el perfil de usuario esta cargado.
    # =========================================================================
    def check_odoo_loop(self):
        if not URL_ODOO:
            self.lbl_odoo.config(text="☁️  ODOO: Sin configuracion (!)", fg="#FFB84D")
            self.after(10000, self.check_odoo_loop)
            return
        try:
            respuesta = urllib.request.urlopen(URL_ODOO, timeout=3)
            if respuesta.getcode() == 200:
                self.lbl_odoo.config(text="☁️  CONEXION ODOO: Activa  ✓", fg="#00FF7F")
            else:
                self.lbl_odoo.config(text="☁️  CONEXION ODOO: Intermitente  !", fg="yellow")
        except Exception:
            self.lbl_odoo.config(text="☁️  CONEXION ODOO: Sin red  ✗", fg="#FF4C4C")
        self.after(10000, self.check_odoo_loop)

    # =========================================================================
    # LECTURA Y PARSEO DEL LOG
    # Se procesa linea a linea con _log() para que cada evento aparezca
    # en pantalla de forma inmediata, sin acumularse hasta el siguiente ciclo.
    # =========================================================================
    def read_log_file(self):
        # Solo leer si el servicio esta activo y el archivo existe
        if self.estado_actual_servicio == "RUNNING" and os.path.exists(self.log_file_path):
            try:
                with open(self.log_file_path, "r", encoding="utf-8") as f:
                    f.seek(self.file_pointer)
                    nuevas_lineas = f.readlines()
                    self.file_pointer = f.tell()

                for linea in nuevas_lineas:
                    linea_limpia = linea.strip()
                    if not linea_limpia:
                        continue
                    self._parsear_linea(linea_limpia)

            except Exception:
                pass

        self.after(1000, self.read_log_file)

    def _parsear_linea(self, linea):
        """
        Interpreta cada linea del log y la dibuja en pantalla con el estilo
        correspondiente. Pedidos y productos tienen el mismo formato de bloque:
          - Separador solido superior
          - Titulo con emoji e identificador
          - URL copiable (texto plano)
          - Separador solido inferior
        """

        # =====================================================================
        # BLOQUE: ARRANQUE DEL SERVICIO
        # =====================================================================
        if "KARDEX RS650 INICIADO" in linea:
            self._log("\n", "INFO")
            self._sep_bloque("HEADER_PEDIDO")
            self._log(" 🚀  SERVICIO KARDEX RS650 INICIADO\n", "HEADER_PEDIDO")
            self._sep_bloque("HEADER_PEDIDO")
            self._log("\n", "INFO")
            return

        if "Historial ignorado. Escuchando desde ID" in linea:
            self._log(f"   📡  {linea}\n", "INFO")
            return

        # =====================================================================
        # BLOQUE: PEDIDOS
        # =====================================================================
        if "--> Nuevo mensaje detectado para la orden" in linea:
            orden = linea.split("orden")[-1].strip()
            # Extraer picking_id del log: el servicio ahora loguea el id
            # en la linea "Procesando Orden: ... | Accion:..." pero el id
            # no esta disponible aun aqui; la URL se construye cuando
            # aparezca la linea "Procesando Orden:" que incluye el nombre.
            # Guardamos el nombre para asociarlo al id cuando llegue.
            self._picking_id_actual = None  # se resolvera en linea siguiente
            self._log("\n\n", "INFO")
            self._sep_bloque("HEADER_PEDIDO")
            self._log(f" 📦  PEDIDO: {orden}\n", "HEADER_PEDIDO")
            # La URL se imprimira cuando lleguemos a "Procesando Orden:" donde
            # tenemos el picking_id disponible desde el mensaje del log.
            self._sep_bloque("HEADER_PEDIDO")
            return

        # La linea "Procesando Orden:" aparece inmediatamente despues del header.
        # El picking_id lo emite el servicio como parte del log de Odoo actualizado.
        # Como el log no incluye el picking_id directamente en esa linea, usamos
        # la linea de "Mensaje HTML (Chatter) enviado para picking X" que si lo tiene.
        if "Mensaje HTML (Chatter) enviado para picking" in linea:
            try:
                pid = linea.split("picking")[-1].strip().rstrip(".")
                # Solo mostramos la URL la primera vez por bloque (cuando no la hemos
                # mostrado aun, es decir, justo despues del header del pedido).
                if self._picking_id_actual is None:
                    self._picking_id_actual = pid
                    url = construir_url_picking(pid)
                    self._log(f"   🔗  {url}\n", "URL_TAG")
            except Exception:
                pass
            # No mostrar esta linea tecnica al usuario
            return

        if "Notificacion (PING) enviada al operario" in linea:
            self._log("   📨  Notificacion enviada al operario.\n", "INFO")
            return

        if "ya tiene state=done en Odoo" in linea:
            orden = linea.split("Orden")[-1].split("ya")[0].strip()
            self._log(f"   ⏭️  Pedido {orden}: ya fue completado y validado. Solicitud ignorada.\n", "IGNORADO")
            return

        if "ya esta en memoria de sesion" in linea:
            orden = linea.split("Orden")[-1].split("ya")[0].strip()
            self._log(f"   ⏭️  Pedido {orden}: solicitud duplicada en la misma sesion. Ignorada.\n", "IGNORADO")
            return

        if "Recorridos esperados:" in linea:
            self._log(f"   🔢  {linea}\n", "INFO")
            return

        if "Esperando recorridos:" in linea:
            self._log(f"   ⏳  {linea}\n", "WAITING")
            return

        if "Recorridos recibidos:" in linea:
            self._log(f"   ✅  {linea}\n", "EXITO")
            return

        if "Odoo actualizado:" in linea:
            self._log(f"   ✅  {linea}\n", "EXITO")
            return

        if "[EXITO] Orden" in linea:
            self._log(f"   {linea}\n", "EXITO")
            self._log(" 🏁  OPERACION FINALIZADA CON EXITO\n", "EXITO")
            self._log(" 📡  Escuchando nuevas instrucciones...\n\n", "WAITING")
            self._picking_id_actual = None
            self._kardex_trabajando_orden = None
            self._kardex_trabajando_count = 0
            self.lbl_progreso.config(text="")
            return

        if "Timeout alcanzado" in linea:
            self._log(f"   ⚠️  {linea}\n", "WARNING")
            return

        if "sin registros en historial tras espera" in linea:
            self._log("   ⚠️  La maquina no devolvio confirmaciones. Verificar fisicamente.\n", "WARNING")
            self._log(" 📡  Escuchando nuevas instrucciones...\n\n", "WAITING")
            self._picking_id_actual = None
            self._kardex_trabajando_orden = None
            self._kardex_trabajando_count = 0
            self.lbl_progreso.config(text="")
            return

        # =====================================================================
        # BLOQUE: PRODUCTOS
        # Mismo formato de cabecera que pedidos, diferente color (violeta).
        # =====================================================================
        if "--> Nuevo mensaje detectado para crear producto" in linea:
            try:
                pid = linea.split("(ID")[-1].replace(")", "").strip()
                self._product_id_actual = pid
            except Exception:
                self._product_id_actual = None
                pid = "?"
            url = construir_url_producto(pid) if pid != "?" else ""
            self._log("\n\n", "INFO")
            self._sep_bloque("HEADER_PRODUCTO")
            self._log(f" 🏷️   PRODUCTO: Sincronizacion iniciada (ID Odoo: {pid})\n", "HEADER_PRODUCTO")
            if url:
                self._log(f"   🔗  {url}\n", "URL_TAG")
            self._sep_bloque("HEADER_PRODUCTO")
            return

        if "Procesando creacion de producto:" in linea:
            ref = linea.split(":")[-1].strip()
            self._log(f"   🔍  Referencia: {ref}\n", "INFO")
            return

        if "El producto ya existe" in linea:
            self._log("   ✔️   Ya registrado en el Kardex. Sin cambios necesarios.\n", "IGNORADO")
            return

        if "Paso 1/3" in linea:
            self._log("   [1/3]  Insertando en Materialbase...\n", "SQL_TAG")
            return
        if "Paso 2/3" in linea:
            self._log("   [2/3]  Asignando recipiente...\n", "SQL_TAG")
            return
        if "Paso 3/3" in linea:
            self._log("   [3/3]  Asignando propietario...\n", "SQL_TAG")
            return

        if "Insercion completada" in linea:
            self._log("   ✅  Creacion en base de datos completada.\n", "EXITO")
            return

        if "rechazado por no tener Referencia" in linea:
            self._log("   ⚠️  Producto rechazado: no tiene Referencia Interna asignada en Odoo.\n", "WARNING")
            return

        if "--- Proceso finalizado para" in linea:
            ref = linea.split("para")[-1].strip().rstrip("-").strip()
            self._log(f"   ✅  Proceso finalizado para: {ref}\n", "EXITO")
            self._log(" 🏁  PRODUCTO PROCESADO CORRECTAMENTE\n", "EXITO")
            self._log(" 📡  Escuchando nuevas instrucciones...\n\n", "WAITING")
            self._product_id_actual = None
            return

        # =====================================================================
        # BLOQUE: ESTADOS ESPECIALES DE PEDIDOS
        # =====================================================================

        # Kardex trabajando... (comprimir spam)
        if "Kardex trabajando..." in linea:
            try:
                orden = linea.split("Orden")[-1].split("|")[0].strip()
            except Exception:
                orden = "?"
            if self._kardex_trabajando_orden != orden:
                # Primera vez: escribir una sola línea en el log
                self._kardex_trabajando_orden = orden
                self._kardex_trabajando_count = 1
                self._log(f"   ⚙️  [{orden}] Kardex procesando...\n", "WAITING")
            else:
                # Siguientes veces: solo actualizar el label del panel, el log no se toca
                self._kardex_trabajando_count += 1
            # Siempre actualizar el label del panel con el ciclo actual
            self.lbl_progreso.config(
                text=f"⚙️  [{orden}]  ciclo {self._kardex_trabajando_count}"
            )
            return

        # Pedido no validado en Odoo (no está en Hecho)
        if "Pedido no esta en estado 'Hecho'" in linea:
            try:
                orden = linea.split("Orden")[-1].split("|")[0].strip()
                state_raw = linea.split("state=")[-1].split(")")[0].strip()
                estados_legibles = {
                    'draft':     'Borrador',
                    'waiting':   'En espera de otra operacion',
                    'confirmed': 'En espera (sin stock reservado)',
                    'assigned':  'Listo (pendiente de validar)',
                    'cancel':    'Cancelado',
                }
                estado_legible = estados_legibles.get(state_raw, state_raw)
            except Exception:
                orden, estado_legible = "?", "Desconocido"
            self._log(f"   🔒  Pedido {orden}: no está validado en Odoo.\n", "WARNING")
            self._log(f"       Estado actual: {estado_legible}\n", "WARNING")
            self._log(f"       Confirma el traslado en Odoo y vuelve a llamar al Kardex.\n", "INFO")
            self._log(" 📡  Escuchando nuevas instrucciones...\n\n", "WAITING")
            return

        # Pedido ya encolado o ejecutándose en esta sesión
        if "ya esta encolada o ejecutandose" in linea:
            try:
                orden = linea.split("Orden")[-1].split("ya")[0].strip()
            except Exception:
                orden = "?"
            self._log(f"   ⏭️  Pedido {orden}: ya está en curso o en fila. Operario notificado.\n", "IGNORADO")
            self._log(" 📡  Escuchando nuevas instrucciones...\n\n", "WAITING")
            return

        # Pedido encolado porque la máquina está ocupada
        if "encolada. Posicion en cola:" in linea:
            try:
                orden = linea.split("Orden")[-1].split("encolada")[0].strip()
                pos = linea.split("Posicion en cola:")[-1].strip().rstrip(".")
            except Exception:
                orden, pos = "?", "?"
            self._log(f"   ⏳  Pedido {orden}: máquina ocupada. Posición en cola: {pos}.\n", "WARNING")
            self._log(f"       Se procesará automáticamente cuando llegue su turno.\n", "INFO")
            return

        # Sin movimientos pendientes en Odoo
        if "Sin movimientos pendientes de procesar" in linea:
            try:
                orden = linea.split("Orden")[-1].split("|")[0].strip()
            except Exception:
                orden = "?"
            self._log(f"   ℹ️  Pedido {orden}: sin movimientos pendientes en Odoo.\n", "INFO")
            self._log(" 📡  Escuchando nuevas instrucciones...\n\n", "WAITING")
            self._picking_id_actual = None
            return

        # Ningún producto disponible en el Kardex
        if "Ningun producto disponible en el Kardex" in linea:
            try:
                orden = linea.split("Orden")[-1].split("|")[0].strip()
            except Exception:
                orden = "?"
            self._log(f"   ❌  Pedido {orden}: ningún producto disponible en la máquina.\n", "ERROR")
            self._log(f"       Gestiona los productos desde la estantería física.\n", "INFO")
            self._log(" 📡  Escuchando nuevas instrucciones...\n\n", "WAITING")
            self._picking_id_actual = None
            return

        # =====================================================================
        # FALLBACK GENERAL
        # Lineas que no encajan en ningun patron conocido se muestran con
        # el nivel de color correspondiente segun palabras clave del log.
        # =====================================================================
        texto = f"   {linea}\n"
        if "[ERROR" in linea or "Falla" in linea or "ERROR FATAL" in linea:
            self._log(texto, "ERROR")
        elif "EXITO" in linea or "CONFIRMADO" in linea:
            self._log(texto, "EXITO")
        elif "[WARN" in linea or "OMITIDO" in linea:
            self._log(texto, "WARNING")
        elif "SQL ->" in linea:
            self._log(texto, "SQL_TAG")
        else:
            self._log(texto, "INFO")


if __name__ == "__main__":
    app = MonitorNairobi()
    app.mainloop()
