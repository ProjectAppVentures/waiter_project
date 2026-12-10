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
