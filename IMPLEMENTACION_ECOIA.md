# Versión 2 – EcoIA Avanzada

## Base real inspeccionada
Parte de una copia completa del backend entregado. Conserva la interfaz y los componentes originales: Flask, PostgreSQL, `templates/base.html`, `static/css/style.css`, `static/css/extras.css`, recursos gráficos y módulos existentes.

## Módulos objetivo
- EcoIA autenticada, historial y recuperación documental (RAG).
- Consulta inteligente de tickets, ANS e historial.
- Base de conocimiento con fuentes trazables.
- Inventario de activos tecnológicos.
- Gestión de riesgos y vulnerabilidades.
- Mantenimiento preventivo/correctivo.
- Analítica operativa.
- Adaptador opcional para Ollama en servidor virtual independiente.

## Diseño de seguridad
- Validación de identidad y rol en backend.
- Aislamiento por empresa.
- Datos mínimos enviados al modelo.
- Herramientas de solo lectura como primer alcance.
- Aprobación humana antes de cambios.
- Auditoría de acciones, resultados y errores.
- No ejecutar comandos remotos ni escaneos sobre activos sin autorización.
- No exponer directamente el endpoint de Ollama a Internet.

## Datos y migraciones
Antes de crear tablas nuevas se debe revisar el esquema real. El esquema actual incluye empresas, usuarios, tickets, historial de tickets, chat público, hosts/sesiones/eventos remotos, notificaciones, nómina, catálogo, cotizaciones y tablas `ml_settings`/`ml_usage`. Por ello, no se deben duplicar esos módulos. Las entidades nuevas se deben definir mediante migraciones incrementales y reversibles después de analizar relaciones y permisos.

## No incluido como funcionalidad activa
No se afirma que Ollama, RAG, escáneres de vulnerabilidades ni gestión de mantenimiento estén ya implementados. Este paquete conserva el backend funcional y deja especificado el diseño de integración sin inventar conexiones o datos.
