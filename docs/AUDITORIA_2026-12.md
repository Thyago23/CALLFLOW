# Auditoría integral de CALLFLOW — diciembre de 2026

Rama: `audit/callflow-improvements` (sin push ni merge). Todo se probó contra un PostgreSQL 18 aislado en Docker,
nunca contra producción (192.168.100.140) ni contra la base vieja (.83). No se tocaron `.env` ni credenciales.

## 1. Estado del sistema

CALLFLOW llegó en buen estado: autorización por permisos en todas las vistas, reglas de negocio duras en la base
(81 triggers, 1646 restricciones, 32 verificaciones de `verificar_bd` en verde), cargas de archivos validadas por
contenido, escape correcto en plantillas, gráficas y PDF, y nginx endurecido. La auditoría encontró **errores puntuales**,
no fallas de diseño. Todos los errores críticos y altos verificados quedaron corregidos y con pruebas de regresión.

| | Antes | Después |
|---|---|---|
| Pruebas | 797 — 1 fallo, 1 error | **807 — todas en verde** |
| Cobertura (apps) | 90 % | **92 %** (sin contar pruebas ni migraciones) |
| Vulnerabilidades conocidas en dependencias | 7 CVE posibles (Django 5.2.19 permitido) | 0 (`Django>=5.2.20`) |
| Errores 500 encontrados con datos inválidos | 16 pantallas | 0 (matriz + fuzz de GET y POST) |

## 2. Errores encontrados y corregidos

| Gravedad | Hallazgo | Corrección | Commit |
|---|---|---|---|
| Alta (seguridad) | **SSRF en notificaciones push**: cualquier usuario con sesión podía registrar como "endpoint" una URL `https://` interna (127.0.0.1, 192.168.x.x) y el servidor le hacía POST en cada notificación. | Solo se aceptan los servicios push de Google, Mozilla, Microsoft y Apple (puerto 443, sin credenciales). Al enviar se descartan las suscripciones guardadas con otro destino. | `ff7ad56` |
| Alta (seguridad) | `requirements.txt` permitía Django 5.2.19, con 7 CVE conocidos (el entorno local tenía esa versión). | `Django>=5.2.20`. | `5235261` |
| Alta (nómina) | Quien sale en febrero cobraba **2 días de más** (se restaba sobre 28 días y no sobre el mes comercial de 30). | Cálculo corregido y probado. | `caed430` |
| Alta (integridad) | **Breaks duplicados**: con doble clic o dos coordinadores a la vez se creaban dos breaks y dos avisos por vendedor (`select_for_update` no bloquea filas que aún no existen). Reproducido con dos hilos reales. | `pg_advisory_xact_lock` en los dos caminos que inician breaks (el mismo patrón que ya usa inventario). | `1b7f913` |
| Media | Errores 500 con fechas imposibles en filtros (`2026-02-31`) en 13 pantallas: ventas, cierre, inventario, asistencia, agenda, chips, TI y contabilidad. | `validadores.fecha()`, que nunca lanza excepción. | `caed430` |
| Media | Errores 500 con `%00` en búsquedas o formularios. | Middleware que responde 400. | `caed430` |
| Media | Errores 500 al enviar datos fuera de rango: cambio de empresa con un id no numérico, fondo de caja chica `1e309`/`NaN`/`Infinity`, metas con año gigante, `meta-abc` o montos de más de 12 dígitos. | `validadores.entero()` y `MONTO_MAXIMO` (tope de las columnas `DecimalField(12, 2)`). | `b968d83` |
| Media | "Hoy" se tomaba de la zona del sistema operativo (`date.today()`); si el servidor no está en hora de Ecuador, entre las 19:00 y las 24:00 "hoy" era mañana (fechas futuras, vencimiento de tarjetas, leads atrasados, sueldo base vigente). | `timezone.localdate()` en 5 módulos, con prueba usando el reloj en UTC. | `5d86d96` |
| Baja (rendimiento) | Consultas N+1: reglas de penalización (una por empleado en la nómina), salario vigente (una por empleado en el reporte de personal) y "definida por" en metas (una por fila). | Una consulta por pantalla en cada caso. | `77b21fc` |
| Baja (accesibilidad) | El `<select>` de material en "Nuevo movimiento" de inventario no tenía nombre para lectores de pantalla. | `aria-label`. | `5235261` |
| — (pruebas) | Dos pruebas desactualizadas: una dependía de la fecha del calendario y otra de una vista del mayor ya rediseñada. No eran fallos de la aplicación. | Pruebas corregidas. | `caed430` |

## 3. Revisado y sin problemas

- **Autorización**: matriz automática de todas las rutas × todos los roles + anónimo. Sin vistas expuestas, sin errores 500.
- **CSRF, XSS, inyección SQL**: sin `csrf_exempt`; el SQL crudo usa parámetros; los `mark_safe` de contratos y gráficas escapan todo texto variable (los avisos de bandit son falsos positivos).
- **Archivos**: tipo validado por contenido real, tamaño limitado (y nginx corta en 12 MB), los adjuntos no se sirven como HTML/SVG, `/media` no se sirve directo.
- **Sesiones e ingreso**: bloqueo por intentos, duración de sesión y rotación de la clave de sesión correctos.
- **Registro de errores**: no guarda contraseñas ni números de tarjeta.
- **Peticiones salientes**: la única es el envío push (corregido arriba).
- **DAMI y cierre**: bloqueo optimista, transacciones y propiedad correctos.
- **Caja chica**: el saldo nunca negativo lo garantiza un trigger con bloqueo, así que no hay carrera.
- **PostgreSQL**: 100 tablas, todas las claves foráneas con índice, 81 triggers, 1646 restricciones; las 32 verificaciones de `verificar_bd` pasan.
- **Respaldos y restauración**: prueba de ida y vuelta (`pg_dump -Fc` → base nueva → `pg_restore --exit-on-error`). La base restaurada tiene las mismas tablas, triggers y restricciones y pasa `verificar_bd`. Los scripts dejan los archivos en 600, verifican el dump, protegen contra rutas maliciosas en el zip y se niegan a restaurar sobre la base en uso.
- **Interfaz**: HTML sin errores de estructura ni etiquetas faltantes (salvo el caso corregido); las tablas anchas son responsive y las que no lo son, formatos de impresión.

## 4. Pruebas añadidas

- `apps/core/tests_matriz_acceso.py`: acceso por rol a todas las rutas, sin errores 500, filtros inválidos (fuzz GET), **datos basura en todos los formularios (fuzz POST)** y carácter nulo.
- Concurrencia real de breaks (dos hilos con barrera).
- CRM (`CrmPantallasTests`, 10 pruebas): alta, edición con control de concurrencia, filtros, seguimiento, conversión en cliente, clientes, proveedores, separación por empresa y permisos.
- Mesa de ayuda (`MesaAyudaVistasTests`, 8 pruebas): bandeja de TI con todos sus filtros y búsqueda, mis reportes, comentarios y notas internas, gestión y confirmación desde la pantalla, datos inválidos y métodos.
- Regresiones: días de salida en febrero, zona horaria, montos fuera de rango en metas y caja chica, destinos push no permitidos.

## 5. Pendientes y recomendaciones (no bloquean)

1. **Actualizar Django en el servidor** a 5.2.20 o superior al desplegar esta rama (`pip install -r requirements.txt`).
2. **Push en navegadores poco comunes**: si alguno usa un servicio push distinto de Google, Mozilla, Microsoft o Apple, sus suscripciones se descartarán. Hoy no hay ninguno conocido; si aparece, se añade a `SERVICIOS_PUSH` en `apps/core/push.py`.
3. ~~**Nómina**: unas 10 consultas por empleado~~: **resuelto**. `calculo.Precarga` lee los datos de todos los empleados del mes de una vez: 11 consultas fijas (antes 47-60 con 6 empleados y unas 450 con 43). Se verificó con una foto completa del cálculo anterior (5 meses × 6 empleados, con y sin asistencia), que resultó idéntica al centavo; `tests_lotes.py` fija esos valores.
4. ~~**Reparto de bases**: unas 4 consultas por vendedor~~: **resuelto**. Asignar una base hace las mismas consultas para 2 o para 40 vendedores (antes, 176 con 40). El reparto y los avisos son idénticos a los del código anterior (`RepartoPorLotesTests`).
5. La revisión periódica de salidas consulta horarios empleado por empleado, pero solo una vez cada 5 minutos para todo el sistema, así que el impacto es despreciable.
6. ~~Cobertura baja en CRM y soporte de TI~~: **resuelto** con 18 pruebas nuevas de pantallas (CRM 67 % → 95 %, soporte 68 % → 98 %), verificadas con mutaciones: al romper a propósito la separación por empresa y el filtro «asignados a mí», las pruebas fallan. `verificar_bd` no lo cubre la suite, pero se ejecutó a mano y pasa.
7. `ruff` B905 (`zip()` sin `strict=`): estilo, sin errores reales. El B023 de `lista_utiles.py` es un falso positivo.

## 6. Cómo se probó

PostgreSQL 18 en Docker (`127.0.0.1:55433`), entorno virtual con `requirements.txt`, variables de prueba propias
(nunca el `.env`), `coverage`, `ruff`, `bandit` y `pip-audit`. Medición de consultas con un middleware temporal que
agrupa el SQL por plantilla durante la suite completa.
