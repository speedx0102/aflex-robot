# Dividir rutas por código postal

`dividir_rutas.py` (workflow **«Dividir rutas por código postal»**) hace lo mismo que *Delivery Route → Split* en SpeedX POS. Divide cada ruta del día en sub-rutas, una por código postal y en orden de menor a mayor. Después las nombra con los últimos dígitos del ZIP, por ejemplo `1022-HSV002-batch8427:A 756`.

- **Run workflow → modo `vista_previa`**: muestra el plan en el resumen y no cambia nada.
- **Modo `dividir`**: hace la división y los nombres en SpeedX.
- **Qué rutas toca**: solo rutas madre sin dividir, sin driver y sin iniciar. Una ruta con un solo ZIP solo se renombra. Una sub-ruta hecha a mano sin nombre de ZIP recibe su nombre.
- **`min_paquetes`**: si es mayor que 0, un ZIP con menos paquetes se une al ZIP más cercano y el nombre combina ambos, por ejemplo `611 y 671`.
- **Sin horario automático**: solo corre con Run workflow. El programa de escritorio «Divisor de rutas» hace lo mismo con un botón, junta el mismo ZIP entre rutas y permite unir códigos postales.
- **Usuario de SpeedX**: el mismo que el robot de retornos (`SPEEDX_USUARIO` para HSV, `SPEEDX_USUARIO_<C>` para las demás ciudades).

# Otras ciudades: BHM, MEM y TCL

Cada ciudad tiene su propio workflow (`retorno-bhm.yml`, `retorno-mem.yml` y `retorno-tcl.yml`) y los tres hacen lo mismo que Huntsville: cargar el Route Parcel, verificar los responsables y bajar los claims PPC. Los pasos están en `ciudad-reutilizable.yml`. Cada ciudad usa **su** base de datos y **su** usuario de SpeedX. Si a una ciudad le falta algo, se detiene antes de tocar datos (nunca cae en la base de Huntsville).

| Tipo | Nombre (cambia BHM por MEM o TCL) | Qué va |
| --- | --- | --- |
| Secret | `SPEEDX_USUARIO_BHM` | usuario de SpeedX POS de esa ciudad |
| Secret | `SPEEDX_CLAVE_BHM` | contraseña de SpeedX POS de esa ciudad |
| Secret | `SYNC_EMAIL_BHM` | correo de la cuenta administrador «Sync» en la app de esa ciudad |
| Secret | `SYNC_PASSWORD_BHM` | contraseña de esa cuenta |
| Variable | `SUPABASE_URL_BHM` | Project URL del Supabase de esa ciudad |
| Variable | `SUPABASE_KEY_BHM` | Publishable key (`sb_publishable_…`) de esa ciudad |
| Variable | `SYNC_ACTIVA_BHM` | `true` para encenderla |
| Variable opcional | `FACILIDAD_BHM` · `OPERADORES_ALMACEN_BHM` · `VERIFICAR_RESPONSABLES_BHM` | estación de SpeedX (por defecto BHM) · cuentas de almacén · `false` pausa el Operation Log |

Horario: 1:10/9:10 (BHM), 1:20/9:20 (MEM) y 1:30/9:30 (TCL), hora de Alabama, escalonado para no entrar todos a SpeedX al mismo tiempo.

# Route Parcel a Retorno v28 (actualizado)

**Nuevo v31 · Responsables con el Operation Log.** Después de cargar el Route Parcel, el job `responsables` (`verificar_responsables.py`) abre en SpeedX POS el Operation Log de cada deuda abierta (`/pos-exchange-api/web/dms/getLabelInfo/<tracking>`, la misma consulta de «Package Details») y aplica la regla de `responsables.py`: **manda la última actualización real**. El OFD automático del inicio de ruta no cuenta. Si lo último es una pre-carga o un mal sorteo de otra persona, la deuda pasa a esa persona. Si lo último es del almacén (`dominguez`, contenedores, inbound…), se cierra. El resultado va a Retorno con `return_verify_apply`. Requiere `31_responsable_operation_log.sql` en Supabase. Variables opcionales: `VERIFICAR_RESPONSABLES=false` (pausa), `OPERADORES_ALMACEN` (cuentas del almacén, por defecto `dominguez`), `DIAS_VERIFICAR` (por defecto 10).

**Protecciones de la consulta a SpeedX.**
- **Pausa:** 1 segundo entre paquetes, más hasta 0.5 segundos al azar. Variable `PAUSA_SPEEDX`.
- **Tope:** máximo 400 paquetes por corrida; el resto se revisa en la siguiente. Variable `MAX_CONSULTAS`.
- **Parada inmediata:** la corrida se detiene sin insistir y queda en rojo si SpeedX responde 401, 403 o 429, o devuelve una página en vez de datos (sesión vencida o captcha). Lo revisado hasta ese momento sí se guarda.
- **Errores seguidos:** también se detiene después de 5 errores seguidos.
- **Frecuencia:** se recomiendan 2 corridas al día, 4 como máximo, y nunca más de una por hora.

**Cambio v28.** La app ya no usa Fleet ni `return_import_chunk` (se desactivó). Ahora el robot descarga el **Route Parcel** del día y lo carga con el mismo método que la pantalla *Reportes*: subir a Storage → preparar → confirmar. Código nuevo: `route_parcel_nube.py` (leer y cargar, probado contra 3219 filas reales con el mismo resultado que la app) y `sync_route_parcel.py` (orquestación). La cuenta `SYNC_EMAIL` debe ser **administrador**.

**Descarga:** `descargar_route_parcel()` en `sync_route_parcel.py` hace lo mismo que la pantalla de SpeedX POS (Ruta de Entrega → Descarga de Lote → Descargar Todo): crea la tarea `REPORT_ROUTE_PARCELS` del día, espera en Centro de Descarga → Reporte DMS y baja el Excel. Los pasos de crear y consultar están tomados del video de SpeedX; la tarea terminada (`type: REPORT_ROUTE_PARCELS`, `status: SUCCESS`) trae un enlace temporal de Azure Blob al `route_parcel_info_<número>.xlsx`, que se baja sin las cabeceras de SpeedX. Si el enlace no se reconoce, el error de la corrida muestra los nombres de campos de la tarea para ajustarlo en una línea.

**Recuperación de días faltantes.** Después de cargar ayer, el robot compara los 4 días anteriores: lo entregado según SpeedX contra lo que tiene la app. Si a la app le falta un día (la carga falló o GitHub la corrió a otra hora), lo carga en modo *solo nómina*, sin crear ni cerrar retornos. Variable de entorno opcional: `DIAS_RECUPERAR` (0 lo apaga).

**Facturas por Complete Time (v83).** Desde el pago del 1 de enero de 2027 la app cuenta cada paquete en el día en que se entregó. La auditoría sigue comparando por fecha de ruta, con la función `return_pay_entregados_ruta` de la base.

**Auditoría automática de nómina.** Cada madrugada (12:23 a. m. de Alabama) `nomina-rapida.yml` compara los últimos 10 días, driver por driver, con el Route Parcel de SpeedX y recarga en *solo nómina* los días que no cuadran, aunque falte un solo paquete. Así entran las rutas que se entregaron días después de su fecha. No toca retornos y las facturas pagadas conservan sus importes. Si un reporte llega con menos del 90 % de lo que ya tiene la app, ese día no se toca y la corrida queda en rojo.

Los scripts anteriores (`sync_archuvo_nube.py`, `retorno_auto.py`) se conservan solo como referencia.

Corre dos veces al día (1:00 y 9:00 de Alabama) sobre el día anterior: cargar el mismo día otra vez es seguro y capta lo que warehouse procesó por la mañana.

---

# (Anterior) Archuvo a Files 4, sin PC

Exportación y carga en GitHub Actions, programada a la **1:00 a. m. de Alabama**, zona `America/Chicago`. Cada ejecución descarga **el día anterior en Alabama**, combinando Fallidos y Out for delivery. La fecha se calcula en la nube; no lee un `config.ini` con fecha fija.

El horario usa `timezone` de GitHub Actions para respetar el cambio de horario. GitHub puede retrasar o descartar una ejecución cuando hay mucha carga; no es un servicio con garantía de inicio exacto a la 1:00. Documentación: https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule

## Horario de la verificación del dashboard (Operation Log)
Hora de Alabama (America/Chicago). Entre las 2 am y las 9 am no consulta SpeedX.

| Hora | Qué corre |
|---|---|
| 1:00 am | Route Parcel del día anterior + **última verificación de ese día**. |
| 9:00 am | Route Parcel + verificación (robot diario de cada ciudad). |
| 1:00 pm · 5:00 pm · 9:00 pm | Solo verificación: `.github/workflows/verificar-responsables.yml` (Huntsville y las ciudades con `SYNC_ACTIVA_<CIUDAD>=true`, una tras otra). |

Para verificar a mano: **Actions → «Verificar dashboard · cada 4 h» → Run workflow** y elige la ciudad.
Para pausar una ciudad: `VERIFICAR_RESPONSABLES=false` (HSV) o `VERIFICAR_RESPONSABLES_<CIUDAD>=false`.

## Activación una sola vez

En este repositorio privado, ve a **Settings → Secrets and variables → Actions → Secrets** y añade estos cuatro secretos. No los escribas en el código, en issues ni en el chat.

| Secreto | Qué guardar |
| --- | --- |
| `SPEEDX_USUARIO` | Usuario de SpeedX POS |
| `SPEEDX_CLAVE` | Contraseña de SpeedX POS |
| `SYNC_EMAIL` | Correo de la cuenta de Retorno |
| `SYNC_PASSWORD` | Contraseña de la cuenta de Retorno |

La cuenta de Retorno debe estar activa, con rol administrador o warehouse. Preferiblemente usa una cuenta dedicada llamada Sync automático. La URL y clave pública del proyecto Supabase son las de la app adjunta; no se usa `service_role`.

Una vez configurados los secretos, crea en **Variables** la variable `SYNC_ACTIVA` con valor `true`. Mientras no exista o tenga otro valor, **no se consultará SpeedX ni se importarán datos**.

En **Actions → Archuvo a Files 4 · 1am Alabama → Run workflow**, usa primero `comprobar` para ejecutar las pruebas sin datos. Después usa `sincronizar` para comprobar la conexión real. El campo fecha es opcional: vacío significa ayer en Alabama.

No hace falta descargar este repositorio ni mantener encendida la computadora. Tampoco hace falta dejar abierta la app o GitHub después de configurar la ejecución.

## Datos y reintentos

Se genera un Excel en el runner y se sube al almacenamiento privado `return-files` que utiliza tu app. Se importa con `return_import_chunk`, por lotes de hasta 300 paquetes, y después se ejecuta `return_reconcile_scans`.

El ID del reporte se calcula con el contenido normalizado y la cuenta, no con un archivo de estado local. Volver a ejecutar exactamente los mismos datos reutiliza el reporte aunque el runner anterior haya desaparecido o el Excel tenga otra hora de generación. Si la ejecución falla después de algunos lotes, pueden verse datos parciales; vuelve a ejecutar esa misma fecha para completarla.

Los paquetes se mantienen únicos por tracking. La base existente conserva la prioridad por fecha y evento, y las marcas de retorno. Los snapshots de datos distintos crean nuevos reportes.

Los Excel y respuestas crudas no se añaden al repositorio ni se publican como artifacts de Actions. Los registros muestran contadores y fechas; los Excel se guardan en el almacenamiento de tu app. No se guardan las contraseñas en archivos del runner.

## Límites del exportador

Solo trae paquetes fallidos y en ruta. La ausencia de un tracking en un reporte posterior no demuestra entrega o retorno. No importa nómina, PPC/Claims ni fotos; esas funciones no se cambian.

No se prueba hoy si ayer está vacío. Un resultado vacío queda claramente indicado y no crea un reporte vacío. Una respuesta HTTP o de API errónea debe fallar, no registrarse como una carga correcta.

La comprobación real requiere que SpeedX permita conexiones desde servidores de GitHub y que la base Supabase de la app tenga las funciones v24. La prueba de código no garantiza la conectividad real.

## Pausar o recuperar un día

Para pausar, cambia `SYNC_ACTIVA` a `false`. Para recuperar un día fallido, ejecuta manualmente el modo `sincronizar` e indica su fecha `YYYY-MM-DD`.

Revisa las ejecuciones fallidas en Actions y las notificaciones de tu cuenta de GitHub. Este proyecto no garantiza un correo por cada fallo ni crea una alerta externa.

La ejecución depende de que GitHub Actions esté habilitado y de los límites de uso de tu cuenta. No se contratan servicios de pago, se amplían presupuestos ni se garantizan costes desde este código.

## Claims (tickets PPC)
`sync_tickets_ppc.py` corre en el job `reclamos` (mismo horario, 1 am y 9 am Alabama). Lee los tickets de
`pos.speedx.io/dms/problem-parcel/exception-case`, sube los **Esperando respuesta** con dirección, coordenadas de
entrega, destinatario, driver y tipo (DNR/Fake POD o Suspect Stolen), y con el plazo real de SpeedX (`deadline`).
**CLOSED en SpeedX = vencido** (requiere `32_claims_closed_vencidos.sql`): se sube vencido aunque no estuviera en la app
y nunca se muestra con tiempo para responder. Un «Esperando respuesta» con el plazo ya pasado también entra vencido. Los drivers los ven y responden en la
pestaña Claims.

**Claims que ya no vienen en SpeedX = cerrados.** Después de subir, el robot manda la lista completa de tickets que
SpeedX devolvió en los últimos 4 días (cualquier estado). Los claims abiertos en la app creados en esas fechas que ya no
aparecen se marcan CLOSED (`return_claims_close_missing`; requiere la SQL «claims cerrados y retornados»: 42 en
Huntsville, 41 en Tuscaloosa). Si la base todavía no la tiene, solo avisa y sigue. Si SpeedX no devuelve ningún ticket,
no se cierra nada.
