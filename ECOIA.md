# EcoIA para EcoSoporte Digital

Entra en la web con tu cuenta y pulsa EcoIA junto a Panel. Prueba «Mis tickets» o el código de un ticket visible. El servidor devuelve hasta cinco registros ordenados por actualización. Usuario ve su empresa, Técnico sus asignaciones, Administrador y Soporte TI el conjunto global. Crear ticket abre el formulario habitual. El asistente no cambia datos.

## Orientación técnica

Instala Ollama en la máquina de Flask y arranca el servicio (ollama serve si aún no está activo). Ejecuta en otra terminal:

    ollama pull qwen2.5:3b

Inicia Flask como indica README.md. Prueba «Mi equipo va lento». El modelo recibe cada pregunta técnica por separado. La consulta de tickets funciona sin Ollama. El historial visual se pierde al recargar.

Configuración opcional en .env

    OLLAMA_URL=http://127.0.0.1:11434
    OLLAMA_MODEL=qwen2.5:3b

Si Flask corre en un servidor virtual, usa la dirección privada de Ollama accesible desde ese servidor mediante una VPN. Limita el acceso al backend. No publiques el puerto de Ollama en Internet. Para producción revisa los límites de peticiones y los tiempos de espera del servidor web.

## Verificación

    python -m unittest tests.test_ecoia -v

Las pruebas usan SQLite en memoria y simulan Ollama. No se requiere una migración. Si tienes una copia local con cambios propios, usa el parche desde la raíz de la versión base 39be33e, previa revisión con git apply --check EcoIA.patch. Para aplicarlo ejecuta git apply EcoIA.patch. El ZIP completo ya incluye los cambios.
