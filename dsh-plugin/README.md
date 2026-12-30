# Puente de escritorio computer-use-mini

Este bundle conecta el servidor MCP local de `computer-use-mini` con DeepSeek Harness mediante transporte stdio.

## Uso

1. Desde la raíz de cualquier checkout, exporta su ruta y mantén activo el daemon:

   ```bash
   cd /ruta/al/repositorio
   export COMPUTER_USE_MINI_ROOT="$PWD"
   ./start-daemon.sh
   ```

   Inicia DSH con el mismo entorno. Si no defines `COMPUTER_USE_MINI_ROOT`, el bundle usa el directorio actual. `PYTHON`, `CU_DRIVER` y `CU_SOCKET` también pueden exportarse antes de iniciar DSH.

2. Las herramientas aparecen como `mcp__computer_use_mini__<herramienta>`.
   Empieza con `windows` para obtener un `window_id` y usa `screen_fast` para leer accesibilidad sin imagen.
   Usa `screen` con imagen cuando necesites contexto visual y `execute_batch` para encadenar acciones.

3. Si el bundle está desactivado, sus herramientas desaparecen del agente.

## Requisitos

- Python 3.10 o posterior.
- macOS para la experiencia completa; en Linux el bundle sólo cubre el subconjunto básico de CuaDriver.
- CuaDriver 0.88 o posterior, instalado con permisos de Accesibilidad y Grabación de pantalla.
- El daemon de `computer-use-mini` debe seguir activo mientras uses sus herramientas.

Las llamadas usan `CU_SOCKET` si está exportado; si no, `cu_mini.py` aplica su socket predeterminado por plataforma. El bundle no fija rutas de Python, repositorio, driver o socket.

## Validación

Desde la raíz del repositorio, ejecuta:

```bash
python3 dsh-plugin/validate.py
```

El validador no cambia la configuración: comprueba el checkout, Python 3.10+, CuaDriver 0.88+ y un `CU_SOCKET` personalizado válido.
