# EcoSoporte Digital en Railway

## Primer despliegue

1. Descomprime el paquete y sube el contenido de `EcoSoporte-Digital-Backend-main` a la raíz de tu repositorio de GitHub. Deben quedar juntos `app.py`, `requirements.txt` y `railway.toml`.
2. En Railway, crea un proyecto. En el mismo proyecto, elige **New → Database → Add PostgreSQL**. Espera a que el servicio de base de datos esté activo.
3. Agrega un servicio con **New → GitHub Repo** y selecciona el repositorio del backend. Si el código quedó dentro de una subcarpeta en GitHub, configura **Settings → Source → Root Directory** con esa subcarpeta.
4. Abre **Variables** en el servicio del backend y agrega estas variables. Usa el nombre exacto del servicio PostgreSQL en la referencia.

| Variable | Valor |
| --- | --- |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` si el servicio se llama `Postgres`. Usa **Add Reference** para seleccionarlo. |
| `SECRET_KEY` | Secreto aleatorio y persistente para sesiones y tokens. Genera uno con `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `ADMIN_EMAIL` | Correo de la cuenta administradora inicial. |
| `ADMIN_PASSWORD` | Contraseña única de al menos 12 caracteres. |
| `DB_POOL_MAX` | Opcional. Predeterminado `4` conexiones por worker. El despliegue usa dos workers por réplica. |
| `APP_BASE_URL` | Opcional. URL HTTPS del backend para los enlaces en correos. |

5. Despliega o vuelve a desplegar el backend con las variables ya configuradas. Railway lee `railway.toml`, instala las dependencias de `requirements.txt`, ejecuta `python -m database.init_db` en predespliegue y arranca Gunicorn en el puerto asignado.
6. En el servicio backend, ve a **Settings → Networking → Public Networking → Generate Domain**. Visita `https://TU-DOMINIO.up.railway.app/health/db`. HTTP 200 y `{"status":"ok"}` confirman que el worker pudo inicializarse y consultar PostgreSQL. Ante un problema de configuración o conexión, el endpoint devuelve HTTP 503 cuando el servicio está ejecutándose. Revisa los logs de predespliegue si todavía no arrancó.
7. Abre `/login` e inicia sesión con el administrador. Tras verificar el acceso, retira `ADMIN_PASSWORD` de las variables de Railway. El hash y la cuenta quedan en PostgreSQL. Conserva `SECRET_KEY` estable entre arranques y réplicas.

El pool se crea por proceso bajo demanda y devuelve las conexiones con la transacción cerrada al finalizar el contexto Flask. Para calcular el presupuesto de conexiones, multiplica el máximo del pool por workers y réplicas y deja margen para el predespliegue y para la superposición de versiones durante cambios.

## Inicialización manual y desarrollo local

Desde la raíz, con Python 3.11 o posterior y una instancia PostgreSQL accesible:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Edita `.env` con la URL de tu base de desarrollo y el administrador que deseas crear. La URL debe indicar explícitamente host y base. En PowerShell, activa con `.venv\Scripts\Activate.ps1` y copia con `Copy-Item .env.example .env`.

```bash
python -m database.init_db
python app.py
```

Comprueba `http://127.0.0.1:5000/health/db`. Para ejecutar manualmente la inicialización con las variables del backend de Railway, usa `python -m database.init_db` desde el entorno de ese servicio con acceso a su red privada. Para una ejecución desde fuera de Railway necesitarías la URL pública del proxy PostgreSQL, si está habilitado para ese servicio.

La inicialización conserva cualquier administrador existente. Si el correo configurado pertenece a otra cuenta, se detiene con un error antes de promoverla o cambiar su contraseña. En producción se requiere `SECRET_KEY` y, si todavía no hay un administrador, ambas variables del administrador. Flask conserva la inicialización automática al primer acceso para instalaciones que arrancan directamente.

## Tablas y relaciones

| Módulo | Tablas y relaciones |
| --- | --- |
| Empresas, usuarios y tickets | `companies` vincula `users` y `tickets`. `tickets` referencia al creador y al responsable en `users`. `ticket_updates` vincula el historial a cada ticket y a su autor. Al eliminar una cuenta mediante la aplicación se desvinculan las referencias operativas y se conservan nombres en el historial. |
| Actividad y chatbot | `presence`, `page_views`, `chat_sessions`, `chat_messages`, `leads`. Mensajes y prospectos se relacionan con una sesión de chat. |
| Soporte remoto | `remote_hosts` pertenece a una empresa. `remote_sessions` referencia al host, al ticket opcional y a los usuarios que intervienen. `remote_events` guarda la auditoría de cada sesión. |
| Avisos | `notifications`, `notif_state`, `push_tokens`. El estado de lectura y los tokens pertenecen al usuario. Los avisos pueden conservar datos de contexto históricos. |
| Nómina | `payroll_params`, `payroll_salaries`, `payroll_settlements`, `payroll_audit`. Cada liquidación registra el usuario, los parámetros y el salario utilizados, con una sola liquidación por usuario y periodo. Los IDs históricos de personas en nómina se conservan junto con sus nombres. |
| Catálogo | `catalog_items`, `quote_requests`, `quote_events`. Una solicitud puede vincular un ítem y una cuenta. Sus eventos se eliminan en cascada si se elimina la solicitud. |
| Integraciones | `ml_settings` registra la configuración y el consentimiento. `ml_usage` registra el uso de la integración. |
| Migraciones | `schema_migrations` registra la versión, el nombre, la suma de comprobación y la fecha de cada migración aplicada. |

Las claves e índices cubren los identificadores, el correo de usuario, el NIT, el código de personal, el token push, y las consultas de empresa, responsable e historial. Los permisos entre roles y empresas se aplican en Flask. Las fechas principales de tickets siguen en `TIMESTAMP` con sesión UTC. Los módulos que ya consumen fechas ISO de texto conservan su representación.

## Datos iniciales

- Roles de acceso en Flask: `Administrador`, `Soporte TI`, `Técnico` y `Usuario`. Los perfiles laborales en `seed_data.json` alimentan las áreas. Las categorías salen del mismo JSON. Los estados, prioridades y ANS de referencia se mantienen en la aplicación.
- ANS en horas de respuesta y solución: Crítica 1/4, Alta 4/8, Media 8/24 y Baja 24/48.
- Se reutilizan los siete borradores inéditos del catálogo, sin precio, y la única propuesta de parámetros de nómina pendiente de aprobación. Las cargas ocurren bajo bloqueo y solo si el módulo correspondiente está vacío. El inicializador deja las empresas y los tickets para su creación normal en la aplicación.

## Actualizar una base existente

1. Toma un respaldo de PostgreSQL y prueba la actualización primero con una copia en staging.
2. Apunta `DATABASE_URL` a la base que se debe actualizar. El inicializador reconoce la estructura PostgreSQL de este proyecto previa al registro de versiones. Mantén en pausa los despliegues de versiones anteriores mientras haces la primera actualización.
3. Ejecuta el inicializador y verifica `/health/db`, el historial de migraciones y los flujos de acceso. Las migraciones son transaccionales y serializadas mediante un bloqueo de PostgreSQL; se revierten si falla la instalación. El comando conserva los datos existentes y puede repetirse.
4. Para futuras versiones, añade un archivo SQL consecutivo, por ejemplo `database/migrations/0004_descripcion.sql`. Usa cambios aditivos y migraciones compatibles con los datos. Los SQL ya aplicados son inmutables. Si cambias entre Windows y Linux, conserva los finales LF de las migraciones.

Las restricciones nuevas protegen escrituras nuevas. Si una base anterior tiene referencias huérfanas, la migración conserva esas filas y deja la validación histórica pendiente para las restricciones afectadas. Puedes identificarlas con:

```sql
SELECT conrelid::regclass AS tabla, conname AS restriccion
FROM pg_constraint
WHERE connamespace = current_schema()::regnamespace
  AND contype = 'f' AND NOT convalidated;
```

Después de revisar y reconciliar esas referencias, valida cada restricción con `ALTER TABLE ... VALIDATE CONSTRAINT ...`. El respaldo histórico con SQLite del ZIP se conserva como archivo de consulta. Si tienes datos exclusivamente en SQLite, su importación es un paso aparte.

## Pruebas con PostgreSQL

Utiliza una base dedicada y desechable. Las pruebas de integración reconstruyen su esquema:

```bash
TEST_DATABASE_URL='postgresql://USUARIO:CLAVE@HOST:5432/ecosoporte_test' python -m unittest discover -s tests -v
```

Se verifican los flujos de empresas, usuarios, tickets, permisos entre empresas, API móvil, nómina, catálogo, notificaciones y módulos adicionales. La prueba de Railway se completa tras crear sus servicios y consultar el endpoint en el dominio generado.
