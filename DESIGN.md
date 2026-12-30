# Recepción de gastos por API

**Estado:** aprobado e implementado en local · **Fecha:** 2026-12-30

## 1. Resumen

Las empresas envían los gastos de sus empleados a Zumma por un API REST, consultan su estado y reciben un webhook cuando cada gasto se factura o falla.

Las tres decisiones principales:

1. **Un gasto reenviado no se duplica.** Cada gasto lleva el identificador del cliente, y la base garantiza que sea único por empresa.
2. **El aislamiento entre empresas se aplica también en Postgres**, con Row-Level Security (RLS). Un query sin filtro no devuelve datos ajenos.
3. **Los avisos salen de una tabla en Postgres (*outbox*)** que un worker procesa con reintentos. No hay broker ni orquestador.

## 2. Contexto y alcance

| Lo que sabemos | Qué implica |
|---|---|
| Producción en 4 semanas | Pocas piezas y un contrato publicado desde la primera semana |
| 100,000 gastos al mes, con picos a fin de mes | Volumen bajo: una sola base Postgres alcanza |
| Más clientes durante el año | Nada hecho a la medida del primer cliente |
| El cliente reenvía el mismo gasto | Recepción idempotente |
| Su servidor tarda o se cae | Avisos asíncronos, con reintentos y sin afectar a otros clientes |
| Datos fiscales | Aislamiento en varias capas y datos mínimos en avisos y logs |

**Capacidad.** Si 20% del mes llega en un día hábil de 8 horas, son 20,000 gastos, unos 0.7 por segundo. Con 20 clientes iguales serían unos 14 por segundo y 24 millones de gastos al año.

En una prueba corta en una laptop, con una sola instancia de cada proceso y el límite por empresa elevado para medir, el API recibió unos 300 gastos por segundo y el worker entregó 57 avisos por segundo a una empresa, con otros 20,000 pendientes de otra. Falta repetirla en la infraestructura real.

**Fuera de alcance:** obtener la factura, interfaz web, carga por archivo, cancelar gastos y rotar el secreto del webhook. Lo último queda pendiente: mientras tanto, un secreto filtrado se reemplaza a mano.

**Supuestos:**

- El cliente tiene un identificador estable para cada gasto y lo repite al reenviarlo. Si generara uno nuevo en cada intento, no podríamos detectar el duplicado con certeza, así que se valida en sandbox.
- El proceso de facturación cambia el estado por nuestro servicio interno, no directamente en la base, e indica la `version` del gasto que leyó.

## 3. Arquitectura

```mermaid
flowchart LR
    C[Sistema del cliente] -->|API key| API[API pública]
    F[Proceso de facturación] --> INT[API interna]
    API --> DB[(Postgres)]
    INT -->|estado + evento, misma transacción| DB
    DB --> W[Worker de webhooks]
    W -->|POST firmado| H[Webhook del cliente]
```

Son tres procesos con el mismo código, cada uno con su propio rol de Postgres:

| Proceso | Qué hace | Qué puede ver |
|---|---|---|
| API pública | Recibe, consulta y corrige gastos, configura el webhook | Solo la empresa autenticada |
| API interna | Lista gastos por facturar y cambia su estado. No se expone a internet | Gastos de todas las empresas. Solo modifica campos de estado |
| Worker | Envía los avisos | Eventos y webhooks de todas las empresas. No puede leer la tabla de gastos |

**Stack:** Python 3.13, FastAPI, SQLAlchemy, Alembic, Postgres, pytest y Docker Compose.

## 4. API pública

Autenticación: `Authorization: Bearer <api_key>`.

| Método y ruta | Uso |
|---|---|
| `GET /v1/company` | Verificar que la API key funciona |
| `POST /v1/expenses` | Enviar un gasto |
| `GET /v1/expenses` | Listar, con filtros por estado, fecha, `external_id` y `updated_since` |
| `GET /v1/expenses/{id}` | Consultar un gasto. Si falló, incluye el motivo |
| `PATCH /v1/expenses/{id}` | Corregir un gasto con error |
| `PUT /v1/webhook` | Registrar o cambiar la URL. El secreto se muestra solo al crearlo |
| `GET /v1/webhook` | Ver la configuración, sin el secreto |
| `GET /v1/webhook-events` | Ver avisos y su estado de entrega |
| `POST /v1/webhook-events/{id}/resend` | Reenviar un aviso |

### Enviar un gasto

```json
{
  "external_id": "GTO-2026-000123",
  "merchant": "Restaurante El Centro",
  "amount": "458.50",
  "currency": "MXN",
  "date": "2026-12-28"
}
```

- `amount` viaja como texto y se guarda como `NUMERIC`, para no perder centavos por redondeo. Debe ser mayor que cero y tener máximo 2 decimales.
- `currency` es opcional; por defecto, `MXN`.
- `date` puede ser, como máximo, un día posterior a la fecha actual en Ciudad de México. Sin esa tolerancia rechazaríamos gastos válidos de zonas con hora adelantada, como Cancún.

| Caso | Respuesta |
|---|---|
| Gasto nuevo | `201` con el gasto en estado `received` |
| Mismo `external_id` y mismos datos | `200` con el gasto original y su estado actual |
| Mismo `external_id` y datos distintos | `409`, sin modificar el original |
| Datos inválidos | `422` con el detalle por campo |

El `201` se responde después de guardar. Si el cliente no recibe respuesta, puede reenviar sin riesgo.

Los datos se comparan ya normalizados: `458.5` y `458.50` son iguales, igual que omitir la moneda o mandar `MXN`.

### Corregir un gasto con error

El cliente conserva el mismo `external_id` al corregir un gasto en su sistema, así que no puede enviarlo como nuevo. `PATCH` acepta `merchant`, `amount`, `currency` y `date`.

| Estado del gasto | Respuesta |
|---|---|
| `error` | `200`. Guarda la corrección, borra el error y regresa el gasto a `received` |
| Otro, con los mismos datos | `200` sin cambios. Cubre el reenvío de una corrección ya aplicada |
| Otro, con datos distintos | `409` |

### Cuándo reintentar

| Respuesta | Qué debe hacer el cliente |
|---|---|
| Sin respuesta, `429` o `5xx` | Reintentar con espera creciente. En `429`, respetar `Retry-After` |
| `401`, `404`, `409` o `422` | No reintentar igual: hay que corregir la petición |

### Límite de peticiones

Cada empresa puede hacer 50 peticiones por segundo, con ráfagas de hasta 100. Al pasarse recibe `429` con `Retry-After`. A ese ritmo, 20,000 gastos detenidos por una caída entran en unos 7 minutos.

- **Es por empresa y no por API key**, para que emitir otra key no aumente el límite.
- **El contador vive en Postgres**, así que es exacto con varias instancias del API y no agrega otra pieza. Cuesta una escritura ligera por petición, en una tabla que no se respalda.
- **Las peticiones sin API key válida no se cuentan aquí.** Un ataque de ese tipo se frena por IP en el gateway.

### Listar y reconciliar

La lista se pagina con cursor sobre `(created_at, id)`: 50 por página, máximo 200. A diferencia de un `OFFSET`, no se vuelve más lenta en páginas profundas ni repite filas cuando entran gastos nuevos.

Con `updated_since`, el orden y el cursor cambian a `(updated_at, id)` ascendente. Un gasto que cambia mientras el cliente pagina pasa al final de la lista, en vez de perderse. Cada consulta debe empezar 5 minutos antes de la anterior, para cubrir transacciones que terminaron tarde; los repetidos se descartan con `version`.

## 5. Datos

| Tabla | Campos principales |
|---|---|
| `companies` | `id`, `name` |
| `api_keys` | `company_id`, `key_hash`, `prefix`, `revoked_at` |
| `expenses` | `id`, `company_id`, `external_id`, `merchant`, `amount`, `currency`, `date`, `status`, `version`, `invoice_id`, `error_code`, `error_message`, `created_at`, `updated_at` |
| `rate_limits` | `company_id`, `tokens`, `refilled_at` |
| `webhook_endpoints` | `company_id`, `url`, `secret_encrypted`, `consecutive_failures` |
| `webhook_events` | `id`, `company_id`, `expense_id`, `type`, `payload`, `status`, `attempts`, `next_attempt_at`, `locked_until`, `last_status_code`, `last_error`, `delivered_at` |

- `UNIQUE (company_id, external_id)` en `expenses` evita duplicados, incluso con dos envíos simultáneos. Validarlo solo en Python dejaría una condición de carrera.
- La API pública solo puede dejar el gasto en `received`: RLS le impide marcarlo como facturado o con error.
- `webhook_events` referencia a `expenses` por `(company_id, id)`. La base rechaza un evento de una empresa que apunte al gasto de otra.

### Estados

```mermaid
stateDiagram-v2
    [*] --> received
    received --> processing
    processing --> invoiced
    processing --> error
    error --> processing: reintento interno
    error --> received: corrección del cliente
    processing --> received: liberación manual
    invoiced --> [*]
```

| En el API | Significado |
|---|---|
| `received` | Recibido |
| `processing` | En proceso |
| `invoiced` | Facturado |
| `error` | Con error |

Cada cambio bloquea la fila, valida la transición e incrementa `version`. Solo `invoiced` y `error` generan un aviso.

**Dos procesos no pueden tomar el mismo gasto.** El proceso de facturación manda la `version` que leyó. Si ya cambió, recibe `409` y no debe continuar, porque facturaría dos veces. Si no recibió respuesta, consulta el gasto antes de decidir.

**Un gasto atorado en `processing` se libera a mano.** Una alerta lo detecta y una persona confirma que no exista factura antes de regresarlo a `received`. No es automático, porque el proceso pudo facturar y morir antes de avisarnos.

## 6. Aislamiento entre empresas

Ningún control es infalible por sí solo. El objetivo es que un solo error no baste para exponer datos.

1. **Identidad.** La empresa se obtiene de la API key. Ningún endpoint público acepta un `company_id`.
2. **RLS.** Cada transacción fija la empresa y Postgres filtra lecturas y escrituras:

   ```sql
   ALTER TABLE expenses ENABLE ROW LEVEL SECURITY;
   ALTER TABLE expenses FORCE ROW LEVEL SECURITY;

   CREATE POLICY company_isolation ON expenses TO app_public
     USING (company_id = current_company_id())
     WITH CHECK (company_id = current_company_id());
   ```

   `current_company_id()` lee el valor que fijó la transacción. Sin empresa fijada no se devuelve ninguna fila. El valor dura solo la transacción, así que no pasa a otra petición al reutilizar la conexión.
3. **Permisos.** Ningún proceso usa el rol dueño de las tablas ni uno que pueda saltarse RLS. La API pública no puede leer `api_keys`: solo ejecuta una función que recibe el hash y devuelve la empresa.
4. **Respuestas.** Un gasto ajeno responde `404`, igual que uno inexistente.
5. **Pruebas.** Los tests usan los roles reales e intentan leer y escribir datos de otra empresa. Otro test falla si alguna tabla con `company_id` no tiene RLS.

**Otras medidas:**

- Las API keys son aleatorias, se guardan como hash y se pueden revocar.
- El secreto del webhook se guarda cifrado, porque se necesita para firmar. La llave de cifrado vive fuera de la base.
- Los logs llevan identificadores, nunca comercio ni monto.
- En producción, TLS y cifrado en reposo.

**Riesgo restante:** la API interna ve todas las empresas. Por eso corre aparte, sin acceso público y con su propia credencial.

## 7. Avisos por webhook

El cambio de estado y su evento se guardan en la misma transacción: existen los dos o ninguno.

```json
{
  "event_id": "0b0e…",
  "type": "expense.invoiced",
  "occurred_at": "2026-12-30T18:04:11Z",
  "expense_id": "7c1f…",
  "external_id": "GTO-2026-000123",
  "status": "invoiced",
  "version": 3
}
```

El aviso no incluye comercio, monto ni factura. Para eso, y para ver el motivo de un error, el cliente consulta el API.

### Entrega

1. El worker aparta eventos pendientes con `FOR UPDATE SKIP LOCKED` y les pone una reserva de 60 segundos.
2. Envía fuera de la transacción, con un límite de 10 segundos en total.
3. Un `2xx` marca el evento como entregado. Cualquier otra respuesta programa un reintento.
4. Si el worker muere a la mitad, la reserva vence y otro lo retoma.

**Reintentos:** a los 1 min, 5 min, 30 min, 2 h, 6 h, 12 h, 24 h y 24 h, con variación aleatoria. Son 9 intentos en casi 3 días. Después el evento queda como `failed`, se genera una alerta y el cliente puede reenviarlo.

**Recuperación tras una caída.** Después de 10 fallas seguidas de una empresa, su primer envío exitoso adelanta todos sus avisos pendientes. Sin esto, algunos esperarían hasta 24 horas con el servidor ya disponible. Se pide una racha para que un solo aviso problemático no agote sus intentos en segundos.

**Un cliente lento no frena a los demás:** cada empresa tiene máximo 5 envíos simultáneos.

**Sin webhook configurado**, el evento queda como `skipped` y se puede reenviar después.

### Qué debe saber el cliente

- **Conviene responder `2xx` de inmediato** y procesar después. Si tarda más de 10 segundos, lo contamos como falla y reenviamos.
- **Un aviso puede llegar más de una vez.** Se descarta con `event_id`.
- **Los avisos pueden llegar en desorden.** Si `version` es menor que la última recibida para ese gasto, se ignora.
- **Cada aviso va firmado:** `Zumma-Signature: t=<timestamp>,v1=<HMAC-SHA256 de "t.cuerpo">`. Debe rechazar firmas inválidas o con más de 5 minutos.
- **Para reconciliar** después de una caída larga, usa `GET /v1/expenses?updated_since=…`.

### Protección contra URLs maliciosas

El cliente decide a qué URL llamamos, y podría apuntar a nuestra red interna (SSRF). Solo se acepta HTTPS, se rechazan IPs privadas al registrar y al enviar, y no se siguen redirecciones. El worker se conecta a la IP que ya revisó, para que un cambio de DNS no la sustituya. En producción, el worker saldría además por un proxy de egreso. En local, una variable permite usar `http://localhost`.

## 8. Operación

### Métricas

Cada proceso publica sus métricas en formato Prometheus, en un puerto interno distinto al del API. Así `/metrics` no queda expuesto a los clientes y ningún proceso necesita permisos nuevos: el worker mide los avisos y la API interna mide los gastos.

| Qué se mide | Proceso |
|---|---|
| Peticiones, errores y latencia por ruta | API pública e interna |
| Peticiones rechazadas por límite, por empresa | API pública |
| Gastos en espera y antigüedad del más viejo, por estado | API interna |
| Avisos pendientes, atrasados y fallidos, y fallas seguidas, por empresa | Worker |

- **El atraso de un aviso se cuenta desde que debía salir, no desde que se creó.** Uno que espera su siguiente reintento es viejo a propósito y no indica un problema nuestro.
- Las métricas llevan identificadores de empresa, nunca datos fiscales ni identificadores de gastos.

### Alertas

| Alerta | Se dispara cuando | Prioridad |
|---|---|---|
| Proceso caído o sin acceso a Postgres | 2 minutos sin responder | Inmediata |
| Errores del API | Más de 5% de respuestas `5xx` durante 5 minutos | Inmediata |
| Gastos sin tomar | El más viejo lleva más de 1 hora en `received` | Inmediata |
| Gastos atorados | El más viejo lleva más de 30 minutos en `processing` | Horario laboral |
| API lenta | El 5% más lento tarda más de 1 segundo durante 10 minutos | Horario laboral |
| Avisos atrasados | Más de 5 minutos después de cuando debían salir | Horario laboral |
| Webhook de un cliente caído | 10 fallas seguidas durante 15 minutos | Horario laboral |
| Avisos sin entregar | Alguno agotó sus intentos en los últimos 7 días | Horario laboral |
| Empresa limitada | Más de 1 rechazo por segundo durante 10 minutos | Horario laboral |

La alerta de webhook caído existe para avisar al cliente mientras aún quedan reintentos, no cuando ya se agotaron. Los umbrales son puntos de partida: los de gastos dependen del tiempo de facturación que se acuerde (sección 12).

Falta definir a dónde llegan las alertas. Hoy se ven en Prometheus.

### Si algo falla

| Falla | Efecto |
|---|---|
| Se cae el worker | Los avisos se acumulan y salen al volver. El API sigue funcionando |
| Se cae Postgres | El API responde `503` y el cliente reenvía sin duplicar |
| Se cae el proceso de facturación | Los gastos se siguen recibiendo y quedan en `received` |
| Se restaura un respaldo | Pueden perderse los últimos minutos, incluso gastos ya confirmados. Se pide al cliente reenviar ese periodo; lo que sí se conservó no se duplica |

Antes de producción: respaldos con recuperación a un punto en el tiempo, una restauración probada y límite de peticiones por IP en el gateway.

## 9. Pruebas

- **Aislamiento:** leer, listar y escribir datos de otra empresa, y consultar sin empresa fijada.
- **Duplicados:** reenvío igual, reenvío con cambios, datos equivalentes y envíos simultáneos.
- **Estados:** transiciones válidas e inválidas, dos procesos sobre el mismo gasto, corrección de un error, y estado y evento guardados juntos.
- **Fechas y reconciliación:** límite de la tolerancia de un día y gastos que cambian durante la paginación.
- **Límite de peticiones:** ráfaga, recuperación, peticiones simultáneas y una empresa que no afecta a otra.
- **Alertas:** cada regla se dispara con su problema, no lo hace en un sistema sano y usa métricas que existen.
- **Webhooks:** servidor caído, lento y recuperado, con sus pendientes adelantados; worker interrumpido; un cliente lento junto a uno sano.

Los tests corren contra Postgres real, porque RLS, bloqueos y restricciones son parte de la solución.

## 10. Plan a producción

| Semana | Zumma | Cliente |
|---|---|---|
| 1 | Contrato OpenAPI, ejemplos y sandbox con envío y consulta | Valida el contrato y confirma su `external_id` |
| 2 | Webhooks en sandbox, monitoreo | Integra el envío |
| 3 | Pruebas de carga, seguridad y restauración | Integra el webhook y prueba reenvíos |
| 4 | Piloto con una parte de los gastos y después el total | Sale a producción |

El mayor riesgo es el tiempo del equipo del cliente. El webhook no bloquea la salida: puede empezar consultando el API. Si al terminar la semana 2 no ha enviado gastos al sandbox, se activa el plan B: carga por CSV con la misma lógica de recepción.

Para revertir, se pausa el envío del cliente o se revoca su API key. Los gastos ya recibidos se conservan.

## 11. Orden de construcción

1. Empresas, API keys y RLS.
2. Envío de gastos sin duplicados.
3. Consulta con filtros y paginación.
4. Cambios de estado, corrección de errores y outbox, con un simulador de facturación.
5. Webhooks con firma y reintentos, y un receptor de prueba que falla a propósito.
6. Límite de peticiones por empresa.
7. Métricas de cada proceso.
8. Alertas.

El aislamiento va primero porque agregarlo después obligaría a revisar todo lo anterior.

## 12. Preguntas abiertas

Las dos primeras son las más urgentes, porque pueden cambiar el contrato del API.

1. ¿El proceso de facturación necesita más datos, como RFC, folio del ticket o sucursal?
2. ¿Cómo recibe el cliente la factura? Hoy solo ve el estado y un `invoice_id`; falta definir si la descarga por el API.
3. ¿Hay fecha límite para facturar? Muchos comercios solo facturan dentro del mismo mes, justo cuando llega el pico. Define qué gastos procesar primero y cuándo alertar por los detenidos.
4. ¿Se puede cancelar un gasto ya enviado? ¿Y qué pasa si se cancela una factura ya emitida?
5. ¿Un cliente puede tener varias razones sociales? La propuesta es tratar cada una como una empresa separada, con su propia API key.
6. ¿Cuánto tiempo debemos conservar los gastos y quién lo define?
