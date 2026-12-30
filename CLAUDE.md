# Recepción de gastos por API

Challenge técnico de backend: API multiempresa para recibir gastos, consultar su estado y avisar por webhook. `DESIGN.md` es la fuente de verdad del diseño.

- **Stack:** Python 3.13, uv, FastAPI, SQLAlchemy, Alembic, Postgres, pytest, Docker Compose.
- **Comandos:** `uv sync`, `uv run pytest`, `uv run ruff check .`, `uv run ruff format .`, `docker compose up --build`.
- **Código:** `src/expense_intake/`. Las migraciones están en `migrations/versions/` y son SQL explícito, porque incluyen permisos y RLS.
- **Procesos:** `public_api`, `internal_api` y `worker`, cada uno con su rol de Postgres y su propia clase de settings.
- **Demo:** `docker compose --profile demo up --build --detach --wait` y `uv run python scripts/demo.py`. Hay que correrla al cambiar un proceso: los tests los importan todos juntos y pueden ocultar fallas.
- **Tests:** levantan su propio Postgres con Docker y usan los roles reales.

## Convenciones

- Documentación en español; código e identificadores en inglés.
- La empresa sale siempre de la API key, nunca de un parámetro público.
- Toda tabla con `company_id` lleva RLS y un test de aislamiento.
- El cambio de estado y su evento se guardan en la misma transacción.
- Los logs y las métricas no incluyen comercio ni monto. Las etiquetas de métricas tampoco llevan identificadores de gastos.
- Un commit por cada parte del orden de construcción de `DESIGN.md`.
