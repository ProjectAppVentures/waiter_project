# Entorno y pruebas

Versiones fijadas: Django 6.1, DRF 3.18.0 y pytest 9.1.1
(`experience/requirements.txt`); Next.js 16.3.3, React 19.2.8 y Playwright
1.62.1 (`frontend/package.json`, la app única). Los clientes exigen Node 24.20.x y npm 11.19.x.
Antes de usar APIs de Next se leen las guías incluidas en su paquete, como
exige `frontend/AGENTS.md`.

La base de referencia es MySQL 8.4, utf8mb4, modo estricto y READ COMMITTED.
`ExactCharField` conserva comparaciones binarias de claves; los índices
condicionales se expresan mediante columnas calculadas nullable
(`experience/tenancy/fields.py`, `experience/experience_project/settings.py`).
`DJANGO_ENV` vale `development` (por defecto), `staging` o `production`. Staging
es seguro por defecto: sin DEBUG, secreto real obligatorio, 127.0.0.1 siempre
admitido, correo a `experience/mail` y cookies Secure; `settings_dev` (el de
`manage.py`) no lo pisa. `DJANGO_DB_ENGINE` y las variables de DB
seleccionan el motor; el default SQLite no demuestra compatibilidad MySQL.

El clon principal es el checkout de servicio. Se trabaja en una rama de sesión
y un worktree; se entrega PR abierto con CI verde. Si el operador autoriza la
integración, merge-queue la realiza desde su propio worktree. No ejecutar
`manage.py migrate` desde el worktree ni enlazar una base viva para pruebas.

Para la ronda se usa MySQL aislado y nombres `test_waiter_qa_backend` y
`test_waiter_qa_ui`. `scripts/calidad/seed_ronda.py` exige desarrollo, loopback
y nombres de prueba; el runner de Django crea y migra la fixture. No lee
credenciales del servicio. `scripts/calidad/gate_ronda.py` presenta temporalmente
experience como `backend/` y el POS como `frontend/` al core canónico,
sin copiar tests ni cambiar reglas.

Los tests backend son pytest; los unitarios de los clientes, Jest; los recorridos,
Playwright. La configuración de rutas está en `.testquality.yml` y el CI de esta
ronda en `.github/workflows/validacion-ronda.yml`. Cada test documenta en español
«Falla si…», con una observación del error que detecta. Skips, capturas aisladas
o autoría sin ejecución no validan una mejora.

## Perfil QA de caja cerrada

Para un montaje expresamente autorizado, `scripts/calidad/seed_perfil_qa.py
prepare --config <ruta>` prepara la receta `caja-cerrada` v1. La misma
invocación devuelve `reutilizado` si conserva el corpus compatible. La variante
`verify --config <ruta>` verifica sólo con lecturas. La receta de la ronda de
CI de caja abierta conserva su propia entrada y su salida JSON.

La tabla define los campos del JSON privado del operador.

| Campos | Contrato |
|---|---|
| `version`, `profile`, `profile_version`, `environment` | `1`, `caja-cerrada`, `1` y `development`. |
| `mount_id`, `owner`, `checkout`, `sha`, `namespace` | ID del montaje, titular, ruta real y SHA del checkout limpio, y prefijo de los slugs de prueba. Montaje y namespace usan minúsculas ASCII, números y guiones. |
| `state_dir`, `credentials_ref` | Directorio privado existente y archivo JSON privado dentro de él. El archivo tiene `db_password` y `accounts`, por los localizadores `dueno`, `encargado`, `cajero`, `mesero`, `mesero.a2` y `mesero.b1`. |
| `db` | `host` igual a `127.0.0.1`, `port`, `source` igual a `waiter_qa_source`, `name` igual a `test_waiter_qa_<mount_id>` con guiones convertidos en guiones bajos, `user`, `container_id` completo y `volume`. El contenedor MySQL 8.4 y su volumen llevan la etiqueta `io.waiter.qa.mount` con el ID del montaje. La publicación de MySQL es exclusiva de loopback. |
| `origins` | `central` con host `qa-<dupla>.waiter.localhost` y puerto, `platform` y `menu` bajo el mismo origen base, `organizations` con las claves `<namespace>-a` y `<namespace>-b` y sus respectivos orígenes por subdominio, y `api` en loopback. Son coordenadas declaradas, pendientes de comprobar con el lanzador del montaje. |

`state_dir/perfil-datos.json` guarda la identidad efectiva de la base, la huella
del esquema, el inventario y los localizadores. El QR se resuelve desde la fila
referida en el manifiesto con acceso privado a esa base. Las claves, cookies y
tokens quedan fuera del manifiesto. Si aparece un marcador `preparando`, falta
la confirmación del corpus. El comando devuelve conflicto y preserva el montaje
para su diagnóstico. También rechaza bases existentes sin manifiesto y
discrepancias de pertenencia, versión o estado. Un acceso autorizado posterior
puede dejar sesión, asistencia y pase sin cambiar el estado de caja cerrada.

### Lanzador por copia

En Linux, `scripts/dev.sh qa up --prepare --config <ruta>` crea el montaje
propio de un perfil autorizado. El JSON usa el contrato anterior y admite
`python` como ruta absoluta al intérprete con las dependencias instaladas.
Por omisión usa `experience/venv/bin/python`. Next usa las dependencias de
`frontend/`. El lanzador requiere una copia limpia reservada al SHA y
un directorio privado por montaje. Next, API y MySQL se enlazan a loopback
con tres puertos distintos. El mapa de orígenes registra la reserva pública.
Este lanzador local sirve HTTP. `up` y `status` rechazan un mapa HTTPS antes
de tocar recursos o recibos. La terminación HTTPS requiere un alcance
explícito. `down` permite detener recursos propios ya acreditados por un
recibo anterior que declaró HTTPS.

Para un montaje nuevo, `db.container_id` entra como `null`. El lanzador
registra el ID Docker acreditado en `perfil-config.json` y usa esa copia de
la configuración con el perfil. Un perfil ya preparado con ID explícito
se comprueba con su manifiesto antes de registrar el MySQL como propio.
Repetir `up --prepare` verifica sin migrar ni sembrar. `up` permite retomar
el corpus preparado. `status` verifica sin arrancar recursos.

`montaje-qa.json` registra la copia, rama, titular, orígenes, puertos,
procesos, MySQL, volumen, directorios y tiempos. Las respuestas de identidad
de Next en `/__waiter_qa/identity` y de Django en `/api/health/` corresponden
a cada arranque. El lanzador cruza SHA, huella de ruta y arranque con los
PID, tiempos de inicio y sockets. Verifica también el API a través de
Next y el perfil sin login. La opción `NEXT_PUBLIC_WAITER_QA_CENTRAL_HOST`
activa el central y los subdominios de organización, plataforma y menú
en una sola app Next. La accesibilidad efectiva desde el equipo de QA
se comprueba durante el montaje autorizado.

`down` detiene los procesos acreditados y su MySQL, sin borrar volumen o
corpus. El mismo recibo guarda la verificación de parada y los pendientes
si queda un recurso sin acreditar. Las salidas de prueba se aíslan en el
montaje. El arranque no hereda archivos de entorno del servicio.

### Fixture de sesión por roles QA DEV

La raíz usa el perfil de caja cerrada v1 y un arranque acreditado de WT-002.
Emite un archivo privado por caso e intento en el directorio del montaje. La
referencia vence a los 15 minutos como máximo y queda vinculada al montaje, SHA,
titular y arranques de frontend y API. Estabilidad entrega el identificador por
el canal protegido del proyecto. La sesión autenticada sigue la vigencia
ordinaria de Waiter.

| ACTOR FICTICIO | ÁMBITO | DESTINO NATURAL CON CAJA CERRADA |
|---|---|---|
| dueno | Organización A. Las sedes elegibles salen de la política del servidor. | /organizacion |
| encargado | Organización A, sede A2 | /dashboard |
| cajero | Organización A, sede A1 | /caja |
| mesero, mesero.a2, mesero.b1 | Sedes A1, A2 y B1 respectivamente | /caja |
| plataforma.r2.qa | Operador de plataforma | /platform |

Para incluir plataforma en un montaje nuevo autorizado, el JSON privado de
credenciales acepta la sección opcional `platform` con una entrada
`plataforma.r2.qa` y su contraseña ficticia. La semilla reutiliza la identidad
de operador de CI y prepara el perfil de caja cerrada. Los montajes v1 sin
esa sección conservan su inventario y los consumidores de
`seed_ronda.py` conservan su receta de caja abierta y su salida.

Este ejemplo emite una referencia para un montaje autorizado.

```bash
python3 scripts/calidad/sesion_qa.py emitir --config "$CONFIG" --caso M-01 \
  --intento m01-a --actor mesero --sede "$SEDE_A1" --vista /caja --proposito preparacion
```

Usa el ID efectivo de sede del manifiesto. La vista es una ruta de pantalla en
el origen acreditado. El destino del inicio universal se confirma antes de
abrirla. Para una vista POS del dueño, el runner entra por la sede indicada
desde la consola de la organización. Plataforma usa su propio origen y ámbito.

#### Entrega a la pestaña titular · contrato v1

Estabilidad entrega el JSON privado emitido por la receta mediante la vía
protegida, con un nombre de archivo neutro. La titular abre `/qa-acceso` en
su pestaña asignada del navegador integrado. Para una sesión preparada, usa el
origen acreditado de la organización o de plataforma. Para un guion de acceso,
registro, recuperación o cambio de contexto, usa el origen central para cotejar
el estado previo y después abre el flujo ordinario que indica el guion.

En el formulario, coteja caso, intento, actor ficticio e ID de sede del reparto.
Deja la sede vacía para plataforma. Selecciona el JSON de referencia desde el
selector del navegador. La página envía la referencia y esa identidad por
POST al canje del mismo origen. Sólo lo admite un montaje de desarrollo
acreditado por WT-002. El canje valida la referencia vigente, actor, sede,
copia, arranques, caso, intento y ausencia de otra sesión en el origen.
Antes del primer canje, la pantalla comprueba la ocupación de todos los
orígenes habilitados de la copia con la misma partición del navegador. Cada
origen devuelve sólo si recibió una cookie de sesión. Si alguno está ocupado o
el navegador impide la comprobación, la entrada detiene el canje. La titular
coteja con Estabilidad una partición aislada que pueda verificar por completo
desde su interfaz admitida. Una pestaña nueva dentro de un perfil compartido
puede conservar las cookies del perfil. La comprobación no altera sesiones
existentes.
El servidor abre la sesión mediante el inicio universal y su canje ordinario.
La cookie de Waiter queda en el contexto de esa pestaña y la navegación abre la vista
asignada. En estado previo, el canje no abre sesión ni ejecuta el formulario.

El recibo v1 del canje indica receta, caso, intento, SHA servido, copia, actor,
ámbito, propósito y vista. Excluye credenciales, referencias, pases y cookies.
Ante un rechazo de origen o vigencia, conserva el contexto y pide la renovación
por la vía protegida. La QA confirma con una lectura inocua el actor, sus
permisos efectivos, ámbito y destino, y continúa en la misma pestaña. Para
M-01, coteja que el mesero de A1 puede seguir en `/caja` con caja cerrada.

Si el canje queda sin respuesta confirmable, la misma pestaña ofrece
**Comprobar entrega** con la referencia del intento. Si recibió la cookie
original, DEV coteja esa sesión y devuelve el recibo sin autenticar de nuevo.
Si el servidor emitió la sesión y la pestaña carece de su cookie, el canje
devuelve `sesion_emitida_sin_cookie`. Devuelve ese intento a DEV, que concilia
la entrega, revoca sólo la sesión huérfana que pueda acreditar y emite un
intento nuevo cuando proceda. Si falta el recibo o venció la referencia,
DEV concilia el intento por la misma vía antes de renovar el acceso. El
vencimiento impide recuperar el recibo y la sesión ordinaria conserva su vigencia.

El spec existente llama a
`prepararSesionQa(page, testInfo, { config, referencia, caso, intento })`
desde `frontend/e2e/qa-dev/sesionFixture.ts`. El spec del consumidor usa la
página y su selector de archivo. Ambos controles usan contextos aislados y
desactivan video, capturas automáticas y trace.

El paso `Sesión por roles · Chromium y MySQL 8.4` de `Validación de la ronda`
ejecuta `python -m pytest -q -p no:django scripts/calidad/tests/test_sesion_qa.py`
en una copia desechable. Acredita login y salida ordinarios, cambio de rol en
el mismo contexto, destino y vista, sedes elegibles y ámbito de plataforma,
referencias vencidas y ajenas, rechazo fuera de QA DEV y caja cerrada. La prueba
del consumidor cubre dos copias, conserva el baseline y verifica que M-01
continúa en la misma página con los permisos de lectura del mesero. Comprueba
la retoma con la misma sesión, la devolución sin cookie y la presencia de
sesiones de otra organización o plataforma. Para el negativo por copia,
ambos montajes sirven el SHA y la referencia de A sigue vigente al rechazarse
en B. La entrega
real a la QA titular y su primera carga siguen pendientes de una autorización.

## Cualificación del lanzador y retoma de WT-005-C02 / WT-095

Usa el modo técnico únicamente en una copia QA DEV aislada y autorizada. La
cualificación en WSL2 se declara con qualification.system = wsl2. En GitHub
Actions el ensayo equivalente declara linux-ci. Fija qualification.socket
al socket Unix del motor privado y qualification.engine_id al resultado de
docker info --format '{{.ID}}' en ese mismo motor. Conserva la configuración
en el directorio privado del montaje. El lanzador y el resolvedor comparten
el socket y comprueban que el motor y el volumen les pertenecen. Se valida
el sistema de archivos del montaje efectivo, incluidos los bind mounts, y
el de los datos de MySQL desde su contenedor.

1. Levanta la copia propia con scripts/dev.sh qa up --config RUTA --prepare.
   scripts/dev.sh qa qualify --config RUTA devuelve el mapa de orígenes, las
   identidades FE/API, los sistemas de archivos y la huella del motor. Su
   estado espera la lectura desde el cliente.
2. Con el recibo de qualify como entrada de WAITER_QA_SESION_CI, ejecuta
   playwright test --config=e2e/qa-dev/playwright.config.ts cualificacion.check.ts
   en frontend/. El adjunto wt-116-origenes.json acredita la conexión real y
   la superficie del cliente. Un alias que devuelve el mismo 200 de identidad
   puede seguir siendo una organización en vez de una carta.
3. Para WT-005-C02 usa profile = wt005-c02-restaurado y profile_version = 1,
   el usuario MySQL propio fuera de root y snapshot_ref apuntando a
   snapshot.json dentro del mismo state_dir. Registra en esa configuración
   protegida snapshot_sha256 y origin_receipt_sha256 cotejados por custodia. El archivo snapshot.sql debe
   ser un mysqldump lógico de un solo esquema, con estructura y datos, sin
   --databases. Usa un contenedor, volumen y esquema nuevos. Las rutas se
   comprueban con archivos privados 0600 y directorio del titular 0700.

### Manifiesto del respaldo

| CAMPO | VALOR |
| --- | --- |
| version, synthetic, case | 1, true y WT-005-C02, respectivamente |
| dump_sha256 | SHA-256 del flujo SQL completo |
| source | copy, sha, mysql, schema y receipt_sha256 del corte de origen |
| scenario | actor (nombre del mesero ficticio), actor_id, shift, visit, order y tables |
| tables | IDs distintos para principal, otra_mesa, otra_sede y otra_organizacion |

Para schema se usa la huella de migraciones aplicadas que registra el
perfil. La receta contrasta las migraciones declaradas con el plan del SHA
servido antes de importar. El SHA de origen se conserva como evidencia y
puede ser diferente. Tras importar al esquema vacío, comprueba el esquema
real, A1, los permisos, turno, mesa, visita y pedido pendiente de origen.
Una discrepancia después de importar deja la copia incompleta, anterior al
arranque de FE/API. Un destino que ya tiene tablas se conserva para su
diagnóstico. El motor restringe el usuario de importación al nombre literal
de su esquema y el perfil coteja los permisos antes de usarlo. El manifiesto
de origen, el resultado de compatibilidad del
SHA servido y el de importación quedan identificados por separado.

4. En la copia disponible, scripts/dev.sh qa precondition --config RUTA
   produce el recibo técnico sin materiales de acceso. Ejecuta
   python scripts/calidad/restaurar_qa.py --config PERFIL-CONFIG-RESUELTO
   para preparar retoma-accesos.json en el directorio privado de esa copia.
   Ahí se distinguen el QR, comensal y visita de cada mesa. Los controles
   tienen visitas propias y se leen sin disparar el aviso de una entrada
   pública. Emite la referencia del mesero por sesion_qa.py para
   WT-005-C02, su intento y sede, preparación y vista /salon.
5. La entrada protegida de retoma.check.ts reúne recibo, ruta de accesos
   privados y solicitud del mesero, con el formato que arma test_retoma_qa.py.
   El runner usa el canje ordinario para el mesero, abre el pedido pendiente
   en el navegador y coteja con MySQL la identidad efectiva de los cuatro
   comensales. La entrada pública a una mesa sin pedido puede marcarla como
   ordenando. Los controles técnicos usan lecturas con sus visitas y cookies
   propias. Repite precondition al
   terminar y concilia los efectos con la lectura inicial. Publica sólo los
   recibos saneados y conserva las referencias privadas en la copia.
6. Devuelve únicamente la copia propia con scripts/dev.sh qa down --config
   RUTA. En la retoma autorizada, Estabilidad coteja el paquete y QA
   acredita la primera carga en sus propios contextos antes de DEV LISTO.

## Admisión técnica WT-124

Cada reparto usa un checkout limpio del SHA candidato y una copia nueva con
ID `wt124-…`, motor Docker privado, tres puertos reservados y directorio de
estado privado en WSL nativo. Usa el perfil `wt124-admision` con la
cualificación del motor y una cuenta MySQL limitada al esquema de la copia.
El campo `owner` identifica al emisor técnico del reparto.

Añade al archivo de configuración `admission` con `reparto`, `intento`,
`operational_deadline_utc` y `seed`. El límite operativo acuerda cuánto
tiempo se puede mantener el montaje. Los 300 s se usan para calificar la
medición y las entregas válidas tardías quedan registradas.

| SEMILLA | CAMPOS DE `seed` | RESULTADO |
| --- | --- | --- |
| Frío | `mode: frio` y `directory: <state_dir>/semilla` | Migra el esquema privado y exporta la plantilla anterior a las cuentas. |
| Reúso | `mode: reuso`, `directory` de la semilla y `manifest_sha256` cotejada del archivo `semilla.json` | Verifica la procedencia, el SHA, la receta y MySQL 8.4. Restaura el volcado en un destino vacío. |

Los dos caminos crean el mesero y las sedes de la copia, turno abierto A1,
un pedido pendiente de pago y cuatro visitas aisladas. Los datos de acceso se
crean para cada intento. La semilla se publica con manifiesto al final y se
conserva como insumo privado. Una incompatibilidad se registra como fallo.
Para recuperar, Backlog y Estabilidad conservan el reparto original y usan
un intento con destino propio y modo frío. Ante importación parcial, usa
`down` para detener sólo la copia y conserva su estado para diagnóstico.

1. Bitácora guarda la orden efectiva y su sello nativo (R). El archivo
   privado de reparto para el lanzador incluye `reparto`, `intento`,
   `copia`, `sha`, `R` en UTC, `fuente`, `qa`, `estabilidad`,
   `pr`, `modalidad` (`frio`, `reuso` o `recuperacion`), `guion`,
   `criterio`, `datos`, `reserva`, `dependencias`, `primer_acto`
   y `devolucion`. Coteja los relojes Windows y WSL y registra
   `reloj_comparable: true` cuando la precisión permite decidir. Usa
   `origenes` con las URL exactas `pos`, `menu` y `api`.
   En `contextos.mesero` declara `usuario`, `rol`, `organizacion`
   y `sede_slug`. En `contextos.comensal` declara `rol`,
   `organizacion`, `sede_slug` y `mesa_numero`. Los valores esperados
   se cotejan contra el runtime y los contextos del recibo.
2. Estabilidad ejecuta `scripts/dev.sh qa up --config RUTA --prepare`.
   Conserva las fases de MySQL, datos, API, Next.js e identidad. Ejecuta
   `scripts/dev.sh qa precondition --config RUTA` y guarda su campo
   `receipt` en un JSON privado para la entrega. Ese recibo acredita I, F,
   los orígenes, identidad servida, organización, sede, permiso, turno,
   visita, UID y mesa de ambos contextos. Usa la referencia de sesión de
   `sesion_qa.py` con caso `WT-124`, intento del reparto y vista `/salon`.
   `restaurar_qa.py --config PERFIL-CONFIG-RESUELTO` prepara referencias
   privadas del QR y testigos cuando se requieren.
3. QA abre Salón y el QR en su navegador titular. Desde Salón lee
   `GET /experience/api/pos/v1/orders/<pos_id>` con `X-Waiter-Org` del
   actor y coteja `uuid` y `table_id`. En Carta coteja el mismo UID, mesa, visita y
   `pendiente_pago`. Verifica los testigos `otra_mesa`, `otra_sede`
   y `otra_organizacion` con respuestas 404 del pedido principal en sus
   respectivas visitas. Las lecturas técnicas de esos testigos pueden usar
   accesos privados preparados. La apertura pública en una mesa de control
   vacía puede disparar una llamada y debe evitarse. Coteja los efectos MySQL
   y salidas después de cargar. El JSON de QA tiene `admision` (identidad del
   intento), `titular`, `navegador` (`integrado` o `chrome-qa`),
   `fuente` de la evidencia, `identity` de FE/API, `contextos` y sus
   entradas `mesero` y `comensal` con `contexto` observado y
   `carga_utc`, `testigos` y `efectos`. El comprobante de Chromium CI
   acredita la regresión técnica y se identifica como `chromium-ci`.
4. Estabilidad completa el cotejo y registra la emisión válida con
   `scripts/dev.sh qa admision certificar --config RUTA --reparto REPARTO --registro REGISTRO --tecnico TECNICO --navegador NAVEGADOR`.
   Usa archivos privados 0600 y un directorio de registro propio 0700.
   El comando verifica procesos, datos e identidad servida FE/API en el
   arranque activo, coteja ambos recibos y conserva sus huellas. Al completar
   los controles toma L inmediatamente antes de registrar la entrega y
   calcula L − R con esa marca. Repetir una certificación idéntica en el mismo
   arranque activo conserva L. Una
   devolución o cambio de arranque impide repetir la certificación
   vigente y conserva L en el historial. Una identidad, carga, marca o permiso
   discrepante deja la admisión pendiente.
5. El responsable de cada hito añade los registros con
   `scripts/dev.sh qa admision anotar --reparto REPARTO --registro REGISTRO --evento EVENTO --utc UTC --fuente REF`.
   Registra D, preparación previa, I desde la primera acción real, fallos,
   reintentos, primer acto técnico tras L, parada y devolución. Para
   reintentar indica `reintento_de` con el ID fallido y conserva
   `reparto`, R, I original y su fuente. `duracion_ns` y
   `duraciones_ns` expresan tiempos reales sin sumar solapes. La primera
   acción funcional (A) permanece fuera del ensayo técnico. Al devolver,
   usa `scripts/dev.sh qa down --config RUTA`. El recibo de parada
   acredita los PID y sockets registrados y la liberación final de los
   puertos propios. Conserva la custodia de la copia.

Las pruebas de `montaje-qa` conservan `wt-124.xml` y el recibo técnico de
frío, reuso y recuperación en `wt-124-admision.json`.

### Arranque desde el reparto y acceso titular

Estabilidad cualifica una vez por versión el motor privado, la imagen
`mysql:8.4` por digest, Node y las dependencias de frontend por sus locks.
Para Python reúne el intérprete por huella y ABI, el lock de requisitos, la
biblioteca cliente y, cuando se usa MariaDB Connector/C extraído, el
complemento de autenticación por huella. Comprueba importaciones y registra
el inicio, fin y fuente de la preparación. El recibo cuantifica lo invertido
antes de R y el tramo de preparación que transcurra a partir de R. Si la
primera acción del intento antecede al comando de arranque, registra su
I real con `admision anotar`.

En el espacio privado del motor, guarda el recibo `RECURSOS` en un archivo
0600. Sus campos son:

| CAMPO | DATOS |
| --- | --- |
| `version`, `sha` | Versión de recibo 1 y SHA completo del reparto. |
| `motor`, `imagen_mysql` | Sistema, socket e ID del motor. Digest `mysql@sha256:…` de la imagen ya cargada. |
| `dependencias` | `python`, `python_sha256`, `abi_python`, `lock_python`, `node`, `lock_node`, `node_modules` y `lock_instalado` del paquete npm. Las huellas de Python y Node corresponden a `requirements.txt` y `package-lock.json`. `lock_instalado` corresponde a `node_modules/.package-lock.json`. Si aplica, incluir `mysql_plugin` con `ruta` y `sha256`. |
| `preparacion_previa` | `inicio_utc`, `fin_utc` y `fuente` del paquete cualificado. |

El reparto aporta la raíz ext4 propuesta, el propietario, socket y puertos
reservados, orígenes, plazo y semilla. `recursos.ruta` indica la ruta absoluta
en WSL y `recursos.sha256` y `recursos.sha` fijan su huella y el candidato.
Estabilidad reserva el directorio privado con `owner` y ubica el checkout
limpio en ext4. Al iniciar la copia,
ejecuta un solo comando para registrar I, validar los recursos, publicar
configuración y accesos propios y correr el arranque normal:

```sh
scripts/dev.sh qa admision preparar-copia --reparto REPARTO --registro REGISTRO
```

El comando coteja los datos del reparto y la imagen del motor efectivo.
Compara el inventario npm cualificado y cada paquete en disco con el
`package-lock.json` del checkout. Valida también los paquetes anidados, los
alias y el ejecutable de Next. Las dependencias opcionales pueden faltar.
Si están presentes, deben corresponder a la plataforma del montaje.
Registra cantidad, opcionales ausentes y duración de la comprobación local
o de las comprobaciones de origen y copia. Registra también el tiempo de
materialización. Verifica y coloca el complemento del cliente en la copia.
Después de cualificar los recursos, ejecuta una materialización npm privada
en paralelo con el arranque y los datos de
MySQL. API y frontend arrancan al completar ambos tramos. El recibo
`dependencias-node.json` conserva las marcas de esa rama y el del montaje la
espera residual. El expediente de fallo conserva fase, tiempo y resultado
de parada. Una copia preparada con reparto necesita el sello y sus
recibos concordantes para acreditar la precondición. Si falla un nuevo
cotejo npm, la instalación debe volver a acreditarse. El historial
conserva la L emitida y los servicios quedan bajo custodia. El
perfil de datos conserva la ruta del complemento
al fijar su entorno. La conexión de
Django acredita MySQL, esquema y permisos antes de F. Se guardan los
tiempos del preparado y de las fases del lanzador. En frío se crean
volumen, esquema, semilla, actores, turno, QR y pedido de la copia. El
archivo privado `migraciones-qa.log` conserva el avance, la duración de
cada migración y los mensajes directos de sus señales. El lanzador recibe
un solo recibo JSON. La preparación del perfil de WT-124 usa el plazo operativo
del reparto. El objetivo de 300 s se clasifica con el R y la L efectivos.
En reutilización se restaura la semilla cualificada a su propio destino.

Para preparar el acceso del navegador titular desde la copia viva:

```sh
scripts/dev.sh qa admision entregar-accesos --reparto REPARTO --config CONFIG
```

Estabilidad comparte sólo por referencia privada `qa-navegador.json`. QA
usa el login del Salón con la referencia de acceso del mesero de su copia.
En otra pestaña abre primero `comensal.entrada` en Carta. La aplicación abre
la visita del QR por su flujo normal y la mesa principal ya tiene un
pedido. A continuación carga `comensal.estado` en la misma pestaña y coteja
el UID con POS. Los QR de testigo se contrastan por lectura con sus visitas
preparadas. Estabilidad recibe `qa-recibo-tecnico.json` con su huella y el
recibo del propio QA antes de certificar L. Ambos comandos conservan el
reparto efectivo y sus hitos.

## Admisión de casos de producto WT-127

Los casos técnicos admitidos son `WT-022-C01` con Historial pagado y
`WT-084-C01` con Opera y Administra. El expediente de producto y el
ensayo técnico tienen repartos propios. WT-124 conserva su contrato de
Salón y QR. La pausa de WT-005-C02 / WT-095 sigue vigente.

### Cotejar antes de montar

En el checkout del SHA nominado usa
`bash scripts/calidad/entrada_windows_qa.sh validar --reparto REPARTO`.
Es la misma comprobación de `scripts/dev.sh qa admision validar`.
Lee la ficha y los recursos privados, devuelve el motivo de un
rechazo antes de preparar una copia y permite cotejar una alternativa.
En WSL acepta la copia sólo en
`/home/dev-env/webapps/.wt/waiter_project/.qa-<copia>`, como ruta real
sin enlaces. El cotejo previo, el lanzador y la publicación usan esa
validación. CI Linux verifica sus copias temporales en almacenamiento nativo.

La ficha de producto añade al reparto común estos campos.

| Campo | Valor |
| --- | --- |
| `version`, `caso` | `2` e ID literal del guion. `copia` usa el prefijo `wt022-c01-` o `wt084-c01-` y un sufijo propio. |
| `namespace`, `origenes` | Namespace y mapa canónico de QA con `central`, `platform`, `menu`, `api` y `organizations` (organizaciones A/B de la copia). |
| `contextos`, `datos` | Para Historial, cajero A1, perfil `historial-pagado`, caja abierta y pedido pagado. Para Módulos, Opera y Administra, perfil `modulos-plataforma`, Inventario activo y excepción A2 desactivada. Cada contexto declara actor, rol, organización, sede si procede, origen, vista e ingreso. |
| `windows` | `transporte: loopback` y `puertos` con `frontend` y `api` de la reserva. |
| `semilla` | Perfil `caso-producto-qa`, modo y directorio según la receta. Para reúso, huella del manifiesto de otra copia del mismo caso. |
| `reserva`, `recursos` | Ruta de estado, socket y puertos propios. Ruta, SHA y huella de los recursos cualificados. Usa almacenamiento nativo de WSL y la imagen MySQL 8.4 por digest. |
| `operational_deadline_utc` | Fin operativo del intento. La comparación de cinco minutos mide el proceso dentro de la ventana acordada. |

`preparar-copia` repite el cotejo antes de escribir configuración o
arrancar servicios. En reúso lee el manifiesto y el volcado antes del
montaje, y verifica esquema y motor comparables antes de importar en
el destino vacío. El generador prepara datos propios de la copia
después de restaurar la plantilla. En frío genera la plantilla en su
propio estado. Un intento incompatible conserva R e I en el registro.
El lanzamiento directo de producto exige el sello de esa preparación.

### Entorno del reparto ordinario de Estabilidad

En el checkout del SHA nominado, Estabilidad ejecuta
`bash scripts/calidad/arranque_estabilidad_qa.sh validar --reparto REPARTO --reparto-sha256 HUELLA_R --recursos RECURSOS --recursos-sha256 HUELLA_RECURSOS`
antes de crear el destino o provisionar el motor. La salida enlaza R, raíz,
socket, puertos e imagen con su paquete privado. La preparación de producto
usa la misma comprobación del intérprete, Node y complemento.

El JSON privado de recursos lleva `version: 1`, `sha`, `reparto_sha256`,
`system` e `imagen_mysql`. `dependencias` nomina el intérprete con su
huella y ABI, los dos locks, `node_path` con `node_sha256` y versión
`node`, las `library_dirs` y el `mysql_plugin` con ruta y huella.
Nomina `node_modules` y `lock_instalado` para copiar módulos, o
`npm_cli` y `npm_sha256` para ejecutar `npm ci` fuera de línea.
`npm_cache` puede apuntar a los paquetes offline ya cualificados.
`destino` identifica `python`, `library_dirs` y `plugin` en la copia
materializada.

En el checkout de la copia, `dependencias` y `arrancar` reciben las dos
referencias con sus huellas y `--config MONTAJE`. El perfil ordinario mantiene
su configuración de datos y el complemento viaja en el entorno operativo.
En WSL, el operador del motor usa el subcomando `sellar-red COPIA SOCKET HUELLA_R HUELLA_RECURSOS`
de la misma entrada tras arrancar el motor. El testigo de `/run/waiter-COPIA/red-motor.json`
vincula la unidad, el PID, su arranque, el socket propio y la red privada.
Al iniciar la aplicación se cotejan esos valores y la red del proceso de
Estabilidad. Si se vuelve a arrancar el motor, se acredita de nuevo su red
para el mismo reparto. El motor usa el socket y el digest nominados. `arrancar` devuelve
`perfil_verificado` tras validar la salida y los recibos de lanzador y lector.
El resultado incluye los ejecutables, el entorno efectivo y el MySQL propio.
Si el socket nominado ya existe, `dependencias` lee la identidad del motor
antes de preparar npm y registra el motor en el recibo. Un fallo de proceso
conserva su código de salida. La negativa por falta de margen guarda su fase,
causa y segundos disponibles en el diagnóstico exterior de la copia.
`devolver` usa los mismos sellos aun vencida la ventana y valida el montaje original.

### Entrega Windows y retorno

Con la copia técnica reservada y preparada, Estabilidad ejecuta
`bash scripts/calidad/entrada_windows_qa.sh publicar --reparto REPARTO`
desde el checkout candidato, con el titular del mount acreditado
también en la reserva de /run. La publicación valida el reparto y
comprueba el namespace del motor, el presupuesto de la pila, la
identidad de FE/API servida y el destino loopback de los puertos.
Mantiene dos unidades propias del puente. El ingreso al namespace usa
las bibliotecas del sistema. Las bibliotecas privadas llegan al relay
después de que el proceso cambia a la cuenta de la copia. Bitácora
conserva la hora de publicación y el responsable del turno.

`scripts/dev.sh qa admision entregar-accesos --reparto REPARTO --config CONFIG`
entrega el paquete privado y el recibo técnico. La referencia de
acceso contiene sólo los actores del caso. QA abre el `/login`
ordinario en su navegador titular y acredita cada contexto por
separado. Opera y Administra usan sesiones distintas del mismo
origen de Plataforma. Administra completa el segundo factor con
material ficticio privado de la copia. El recibo comparte su estado.
Para Historial coteja el pago del corpus en
el POS del cajero y en MySQL. Los recibos y revisiones compartidas
usan evidencias saneadas, sin credenciales ni cookies.

El recibo de navegador v2 vincula `admision`, `reparto_sha256`,
`titular`, navegador y fuente. Cada contexto declara lo observado,
la identidad de ambos servicios, un ID de sesión de navegador, fuente
y marcas UTC de petición, primera respuesta útil y carga. Si falta
una marca opcional el desglose queda N/D. El comando `certificar`
coteja el arranque actual y ambos recibos en el mismo reparto.
Una carga parcial no permite emitir L. Registra L con todas las
cargas verificadas y antes del preflight y la primera acción
funcional. Los operadores conservan R, I original, I del reintento,
F, intervalos del perfil, publicación, cargas y L. Una certificación
de Chromium de CI se identifica como evidencia de CI. Los recibos de CI
incluyen el cotejo de FE y API desde los orígenes de POS y Plataforma.

Al regresar, QA cierra sus contextos. Estabilidad detiene primero el
puente propio mediante `bash scripts/calidad/entrada_windows_qa.sh retirar COPIA`
y después confirma el retorno con `scripts/dev.sh qa down --config CONFIG`.
Conserva el manifiesto y volumen en custodia de la copia. En la devolución
por evento, `scripts/dev.sh qa admision devolver` usa la medición previa y la
configuración originales. El recibo de parada Windows registra la ruta y
versión del cliente de parada, el socket, el motor y el volumen verificados.
Una nueva ejecución con el saldo de Windows y WSL cierra la devolución tras
retirar el puente. Bitácora asienta el saldo y el cierre del intento.
