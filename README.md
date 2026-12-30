# Recepción de gastos por API

API para que las empresas envíen los gastos de sus empleados a Zumma, consulten su estado y reciban un aviso cuando se facturan o fallan. El diseño y sus decisiones están en [DESIGN.md](DESIGN.md).

## Requisitos

- Docker con Docker Compose
- [uv](https://docs.astral.sh/uv/)

## Correrlo

```bash
uv sync
uv run expense-intake init-env                            # crea .env con secretos aleatorios
docker compose --profile demo up --build --detach --wait
uv run python scripts/demo.py
```

La demo recorre el producto completo: registra un webhook, envía un gasto repetido, intenta leerlo desde otra empresa, factura, espera los reintentos y corrige un gasto que falló. Para ver lo que recibió el servidor del cliente:

```bash
docker compose logs webhook-receiver
```

| Proceso | Dirección |
|---|---|
| API pública | <http://localhost:8000/docs> |
| API interna, para el proceso de facturación | <http://localhost:8001/docs> |
| Worker de webhooks | sin puerto; `docker compose logs worker` |
| Prometheus: métricas y alertas | <http://localhost:9090/alerts> |

En local, los reintentos se miden en segundos en vez de horas y se aceptan webhooks sin HTTPS. Ambas cosas se configuran en `.env`; [.env.example](.env.example) describe cada variable.

Para detenerlo: `docker compose --profile demo down`. Con `--volumes` también se borran los datos.

## Usarlo a mano

Crea una empresa. La API key se muestra una sola vez:

```bash
uv run expense-intake create-company "Acme"
export API_KEY=zk_...
```

Envía un gasto. Repetir la misma petición responde `200` con el gasto original:

```bash
curl -X POST http://localhost:8000/v1/expenses \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{"external_id": "GTO-1", "merchant": "Restaurante El Centro", "amount": "458.50", "date": "2026-12-28"}'
```

Consulta los gastos. Para la página siguiente, agrega `cursor` con el valor de `next_cursor`:

```bash
curl -H "Authorization: Bearer $API_KEY" "http://localhost:8000/v1/expenses?status=received"
```

Simula la facturación de todo lo pendiente. Los comercios que contienen "falla" terminan en `error`:

```bash
uv run python scripts/simulate_invoicing.py
```

Registra un webhook. Para un servidor en tu máquina, usa `http://host.docker.internal:<puerto>`. [scripts/webhook_receiver.py](scripts/webhook_receiver.py) es un ejemplo de cómo verificar la firma y descartar repetidos:

```bash
curl -X PUT http://localhost:8000/v1/webhook \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{"url": "http://webhook-receiver:9000/webhook"}'
```

Administra las API keys con `uv run expense-intake issue-key <company_id>` y `revoke-key <prefijo>`.

## Métricas y alertas

Cada proceso publica sus métricas en el puerto 9100, visible solo dentro de la red de Docker. Prometheus las lee cada 15 segundos. Algunas consultas útiles en <http://localhost:9090>:

```promql
sum by (route, status) (rate(intake_http_requests_total[5m]))
intake_expenses_waiting
intake_webhook_delay_seconds
```

Las reglas están en [monitoring/alerts.yml](monitoring/alerts.yml); cada una dice qué hacer. Prometheus muestra cuáles están activas, pero todavía no notifica a nadie.

## Pruebas

```bash
uv run pytest
uv run ruff check .
```

Las pruebas levantan su propio Postgres con Docker y usan los mismos roles que los procesos reales. No tocan la base local.

## Orden de construcción

Cada parte tiene su propio commit:

1. **Empresas, API keys y RLS.** Va primero porque agregar el aislamiento después obligaría a revisar todo lo anterior.
2. **Envío de gastos sin duplicados.** Es la entrada del producto y el riesgo que el cliente ya nos anticipó: reenvía el mismo gasto.
3. **Consulta con filtros y paginación.** Con esto el cliente ya puede operar, aunque todavía no tenga webhook.
4. **Cambios de estado, corrección y outbox.** El evento se guarda junto con el cambio, antes de que exista quien lo envíe, para que ningún aviso se pierda.
5. **Webhooks.** Firma, reintentos, recuperación y límite por empresa.
6. **Límite de peticiones por empresa.** Evita que un cliente con reenvíos descontrolados afecte a los demás.
7. **Métricas de cada proceso.** En un puerto interno, sin exponerlas a los clientes.
8. **Alertas.** Con pruebas que confirman que cada una se dispara.

Entre la 4 y la 5 hay un commit de arreglo: al correr los contenedores apareció una falla de la API interna que los tests no detectaban, porque importan todos los procesos juntos. Ahora hay una prueba que carga cada uno por separado.

## Qué falta y cómo seguiría

En este orden:

1. **Resolver las dos primeras preguntas de [DESIGN.md](DESIGN.md#12-preguntas-abiertas):** qué datos necesita la facturación y cómo recibe el cliente la factura. Pueden cambiar el contrato.
2. **Destino de las alertas.** Conectar Alertmanager al canal que use el equipo de guardia y ajustar los umbrales con tráfico real.
3. **Límite de peticiones por IP,** en el gateway, para el tráfico sin API key válida.
4. **Rotar el secreto del webhook** aceptando el anterior durante un periodo.
5. **CI, respaldos y una restauración probada** antes de producción.
6. **Carga por CSV,** solo si el cliente no llega a tiempo con el API.
