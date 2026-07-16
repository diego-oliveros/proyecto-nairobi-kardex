# Proyecto Nairobi

*Integración del Kardex Remstar RS650 con Odoo*

## Por qué Nairobi

Le puse el nombre de mi hija a este proyecto porque quería que ella tuviera algo con su nombre que la acompañe mientras yo sigo construyendo mi carrera, algo que algún día le pueda mostrar y contarle cómo lo hice. Cada vez que lo veo funcionando me recuerda por qué me esfuerzo en seguir mejorando.

## El problema

El Kardex Remstar RS650 es un hardware de almacenamiento automatizado que llevaba varios años sin integrarse correctamente con el ERP Odoo de la empresa. Una agencia externa especializada intentó resolver esa integración desde 2021 sin conseguirlo, mientras los procesos de picking y put quedaban desconectados del sistema central y dependían por completo del trabajo manual.

## Cómo lo resolví

Antes de este proyecto ya operaba el Kardex tanto a nivel físico como de software, importando productos, creando ubicaciones y recipientes dentro de Power Pick y ejecutando picking y put de forma manual. Ese conocimiento no salió de un manual, lo fui averiguando por mi cuenta con el tiempo y terminé enseñándoselo a los demás operarios de la bodega.

De esa época quedaron unas grabaciones que hice con OBS durante la instalación original del software, cuando apenas estaba aprendiendo a manejarlo. Años después, cuando asumí el reto de integrarlo con Odoo, volví a esas grabaciones junto con los registros de una base de datos que ya estaba en desuso, y desde ahí fui reconstruyendo la lógica real detrás de cada operación del equipo.

Power Pick exige configurar por dentro ciertos perfiles que determinan cómo la máquina interpreta cada tipo de pedido, así que buena parte del trabajo estuvo tanto en ajustar esa capa de configuración como en escribir el código que la conecta con Odoo. Con esa base construí un servicio en Python que se conecta directamente a la base de datos del Kardex, evitando el software propietario de la máquina, y sincroniza los movimientos con Odoo en tiempo real tanto para las entradas como para las salidas de producto.

## Resultado

El picking y el put quedaron completamente automatizados, con notificaciones al operario dentro del propio Odoo y un monitor visual que muestra al administrador en tiempo real qué está haciendo la máquina en cada momento.

## Herramientas usadas

- Python (asyncio, threading)
- pyodbc / SQL Server
- XML-RPC (Odoo ORM)
- Tkinter (monitor visual)
- Windows Service (NSSM)

---

*Este repositorio contiene una versión depurada del código real. Se removieron rutas internas del servidor, identificadores de la base de datos de producción y cualquier dato que pudiera comprometer la infraestructura de la empresa donde opera el sistema.*
