# Contexto actual · Waiter r2 · 2026-10-08

Nueva ronda desde main@367c4f7, con seis causas acotadas autorizadas y una QA conjunta. w1 implementa cookie e invitaciones; w2 exportación de clientes; w3 navegación de consolas. El orquestador conserva configuración, mapas y registros. La ronda anterior ya está integrada (#16–#19).

Cada sesión trabaja en su rama improve/ y worktree r2 propio. No tocar el clon principal ni ejecutar migraciones contra bases vivas. El cierre aprobado incluye los cuatro PR, QA combinada y merge-queue de esta ronda. Evidencia y pendientes en docs/audits/improvement-2026-10-08-waiter-r2/README.md.

## WT-001 · 26 de noviembre de 2026

La receta optativa de caja cerrada v1 prepara y coteja la copia ficticia para
M-01. Su entrada y su manifiesto están descritos en la guía técnica. La
validación automática vive en la ronda de CI. WT-002 parte de la integración
acreditada de WT-001 en `main`. La aceptación funcional sigue sujeta al encargo
autorizado de QA.

## WT-002 · 26 de noviembre de 2026

El modo QA del lanzador consume el perfil de WT-001, acredita la identidad
de Next y Django y limita arranque, reuso y parada al montaje propio. La
ronda de CI comprueba el ciclo de vida con recursos desechables. El montaje
de DevQA y la aceptación M-01 siguen reservados al encargo autorizado.

## WT-127 · QA Waiter del 15 DIC, 2026

El lanzador conserva WT-124 y usa el contrato de producto para los dos casos técnicos nominados. El cotejo previo de WSL exige la ruta real de la reserva. El proceso que entra al namespace usa bibliotecas del sistema y el relay carga las de su copia bajo su propia cuenta. QA Windows y Estabilidad acreditan la primera carga y el retorno en el turno técnico acordado.

El auxiliar versionado de Estabilidad reutiliza el entorno cualificado en la vía ordinaria y en admisión de producto. El reparto fija la raíz, el motor y el presupuesto. La señal de perfil exige recibos válidos del lanzador y del lector. El control dirigido registra copia de módulos y npm ci, con resolución y verificación separadas.

La devolución canónica v2 registra el cliente de parada y acredita su motor y volumen aunque falten bibliotecas de la aplicación. La entrada ordinaria lee la identidad del motor disponible antes de preparar dependencias. Si falta margen para los datos, el recibo exterior conserva la fase, la causa y los segundos disponibles del reparto.

## WT-128 · FOCO DEL MENÚ MÓVIL DE LANDING

El foco pasa al botón de cierre al montar el diálogo. Los cierres por botón y Escape lo devuelven al disparador visible tras desmontar. La regresión conserva la navegación a una sección en móvil y a 1280 px.

## WT-130 · PEDIDOS EN CAJA

La tarjeta muestra el avance de servicio y el consumo agrupado con los estados
de cocina. El permiso de Cobrar se combina con la elegibilidad de la cuenta de
mesa. Los pedidos sin envío, para llevar, de domicilio y de emergencia conservan
sus vías de cobro. La CI acredita la lectura con los testigos de Caja y la
regresión de Pagos. Bitácora coordina la reprueba de WT-019-C01 por SHA admitido.

## WT-131 · 15 de diciembre de 2026

Abre la ficha del cliente con el periodo que se muestra en Métricas y permite
consultar ventas netas, pedidos cobrados y ticket promedio por sede. El
desglose reutiliza el contrato de Plataforma y la lectura agregada existente.
La prueba de navegador coteja los periodos y las sedes con MySQL desde Opera,
Administra y un contexto separado del POS.


## WT-133 · PROPIEDAD DEL BORRADOR DE COMENSAL

La sesión de mesa QR recupera al mismo comensal anónimo cuando el vínculo privado
identifica una sola asociación válida en la visita abierta de la organización.
Las líneas y sus permisos se calculan con ese comensal. El store descarta las
lecturas del carrito que llegan después de abandonar su contexto. El acumulativo
#73 conserva WT-132 y el registro de pruebas de métricas de main. La reprueba de
producto sigue la admisión y el reparto del SHA revisado.

## WT-135 · LECTURA DE AVISOS POR CUENTA

La campana confirma lecturas individuales y masivas por cuenta. La API aplica
los mismos destinatarios y sedes. MySQL registra los vínculos de lectura
nuevos y conserva la marca histórica con la que se presentaban los avisos.
El acumulativo #73 incorpora las dos regresiones de WT-045-C01. La réplica
diagnóstica de WT-134 conserva el corte anterior y su devolución.

## WT-136 · MARGEN DE ACCESO POR SEDE

Configuración valida el margen de acceso de 0 a 240 minutos enteros. La API
rechaza una escritura inválida antes de guardar datos o revocar accesos. Un
PATCH válido explícito mantiene la revocación de meseros y cajeros de la sede.
La edición de contacto conserva el margen intacto, incluido un valor legado.
