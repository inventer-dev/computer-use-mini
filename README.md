# computer-use-mini

Puente MCP ligero para controlar ventanas de escritorio mediante CuaDriver. Publica dieciocho herramientas sencillas en vez de exponer directamente todas las herramientas del driver.

```text
Cliente MCP ──stdio──> cu_mini.py ──> CuaDriver ──> escritorio
                         18 tools       daemon
```

## Requisitos

- macOS para la experiencia completa y Python 3.10 o posterior. En Linux solo está soportado el subconjunto básico de CuaDriver; consulta las limitaciones.
- [Cua Driver](https://cua.ai/docs/cua-driver/quickstart) **0.88 o posterior**, instalado por separado. Es un requisito mínimo: el puente usa `mcp --legacy-mcp`, `dump-docs --type mcp` y MCP `2025-06-18`; las versiones anteriores no son compatibles.
- En macOS, permisos de **Accesibilidad** y **Grabación de pantalla** para CuaDriver en Ajustes del Sistema.

El repositorio no incluye Cua Driver. El script de arranque busca `cua-driver` en `PATH`; en macOS también busca la aplicación en `/Applications` y `~/Applications`. Si está instalada en otra ubicación, configura `CU_DRIVER` con la ruta al ejecutable.

El puente abre internamente `cua-driver mcp --legacy-mcp`: así conserva las herramientas individuales y sus tokens y capturas entre llamadas, sin exponer ese registro completo al cliente MCP.

## Instalar

```bash
git clone https://github.com/inventer-dev/computer-use-mini.git
cd computer-use-mini
```

Inicia el daemon:

```bash
./start-daemon.sh
```

El socket predeterminado es `~/Library/Caches/cu-mini/cu.sock` en macOS y `${XDG_CACHE_HOME:-~/.cache}/cu-mini/cu.sock` en Linux. Para usar otra ubicación:

```bash
CU_SOCKET="$HOME/.cache/cu-mini/cu.sock" ./start-daemon.sh
```

Si Cua Driver está instalado fuera de `PATH` y de las carpetas habituales de macOS:

```bash
CU_DRIVER="/ruta/al/ejecutable/cua-driver" ./start-daemon.sh
```

Mantén el daemon activo mientras uses el servidor MCP.

## Conectar un cliente MCP

Agrega el servidor a la configuración de cualquier cliente compatible con MCP sobre stdio. La forma exacta de la configuración depende del cliente; este es un ejemplo común:

```json
{
  "mcpServers": {
    "computer-use-mini": {
      "command": "python3",
      "args": ["/ruta/absoluta/computer-use-mini/cu_mini.py"]
    }
  }
}
```

El puente busca `cua-driver` en `PATH` y en las ubicaciones habituales de CuaDriver.app. Si no lo encuentra automáticamente, configura `CU_DRIVER` en el entorno del cliente MCP con la ruta al ejecutable. Si cambiaste el socket predeterminado, define también `CU_SOCKET` con la misma ruta que usaste al arrancar el daemon. El script de arranque incluido está preparado para macOS y Linux; Windows requiere adaptar el arranque y el endpoint.

## Herramientas

El servidor publica dieciocho herramientas en `tools/list`. Ninguna acepta propiedades de entrada adicionales.

| Herramienta | Parámetros | Función |
|---|---|---|
| `windows` | `{app?, all_spaces?}` | Lista ventanas con `window_id`, proceso, app, título, pantalla y orden visual. |
| `screen` | `{window_id, since?, max_elements?, image?, screenshot_format?, screenshot_quality?, max_image_dimension?}` | Devuelve el árbol y una captura PNG/JPEG configurable. |
| `screen_fast` | `{window_id, since?, max_elements?}` | Lee accesibilidad sin imagen, con un máximo de 6000 caracteres de árbol. |
| `wait_for` | `{window_id, text, timeout_ms?}` | Busca una subcadena literal en el árbol de accesibilidad. |
| `execute_batch` | `{window_id, steps, native?}` | Valida y ejecuta de 1 a 12 pasos; `native: true` usa `run_steps` cuando está disponible. |
| `click` | `{window_id, element? \| x?, y?, count?, capture_id?, coordinate_space?, delivery_mode?, button?}` | Hace clic en un token del árbol o en coordenadas de una captura. |
| `click_text` | `{window_id, text, case_sensitive?}` | Hace clic solo si encuentra una etiqueta exacta y única en accesibilidad u OCR local. |
| `type` | `{window_id, text, element?}` | Escribe texto en el campo enfocado o en un elemento. |
| `key` | `{window_id, key, modifiers?}` | Pulsa una tecla o combinación. |
| `scroll` | `{window_id, direction, amount?}` | Desplaza la ventana. |
| `scroll_smooth` | `{window_id, direction, amount?, steps?}` | Desplaza con fases de trackpad dirigido al proceso. |
| `drag` | `{window_id, from_x, from_y, to_x, to_y, duration_ms?, steps?, delivery_mode?, button?, coordinate_space?}` | Arrastra entre dos puntos de la ventana. |
| `swipe` | `{window_id, direction, duration_ms?, distance?, delivery_mode?}` | Ejecuta un swipe centrado, pensado para feeds. |
| `open_app` | `{name}` | Abre o activa una app por nombre. |
| `front` | `{window_id}` | Trae una ventana al frente. |
| `displays` | `{}` | Lista monitores activos, límites, escala y pantalla principal. |
| `screenshot` | `{display?, path?, window_id?}` | Guarda una captura de una pantalla o ventana como PNG. |
| `guide` | `{topic?}` | Lee la documentación del driver instalado (`overview`, `drag`, `browser`, `permissions`, `batching`, `menus`). |

`screen` devuelve un `snapshot_id`; usa el identificador de una fila como `element: "s00000003:7"` en acciones posteriores. Incluye una imagen por defecto. Pasa `image: false` para omitirla y reducir el contenido enviado al modelo. `screenshot_format` admite `png` o `jpeg`, `screenshot_quality` admite valores JPEG de 1 a 95 y `max_image_dimension` limita el lado mayor (`0` conserva el tamaño nativo). Cuando el driver no devuelve `capture_id` por una imagen redimensionada, `structuredContent` incluye `coordinate_space` y las dimensiones para que `click` y `drag` escalen correctamente los píxeles. `since: "latest"` solicita solo los cambios desde la observación más reciente. El puente resuelve el PID requerido por CuaDriver a partir de `window_id`.

`click_text` compara la etiqueta completa después de normalizar espacios. Si encuentra varias coincidencias en accesibilidad o en la imagen, o ninguna, no hace clic. En macOS usa OCR local de Apple Vision cuando la accesibilidad no encuentra la etiqueta. El OCR requiere el compilador Swift del sistema y no añade dependencias de Python. En Linux se limita a accesibilidad. Si el primer árbol está truncado, reintenta una lectura completa; si aún así está truncado o el driver no confirma el clic, devuelve error y no continúa con OCR ni con pasos del lote.

## Ruta rápida para modelos locales

Empieza con `screen_fast`. Conserva los índices y el `snapshot_id` para las acciones. Cuando `truncated` sea verdadero, consulta `screen` con `image: false` para ampliar la lectura. Para observar cambios, pasa `since: "latest"`. Si necesitas información visual, solicita `screen` con imagen.

Con el campo de edición enfocado, llama a `execute_batch` con estos argumentos de ejemplo.

```json
{
  "window_id": 12,
  "steps": [
    {"name": "type", "arguments": {"text": "Informe semanal"}},
    {"name": "wait_for", "arguments": {"text": "Informe semanal", "timeout_ms": 2000}}
  ]
}
```

Cada paso admite `click`, `click_text`, `type`, `key`, `scroll` o `wait_for` con los argumentos habituales salvo `window_id`, que se hereda del lote. El primer fallo detiene el lote. `index` empieza en cero y `completed` cuenta los pasos completados. Los efectos previos permanecen. Verifica el estado antes de reintentar. Con `native: true`, los pasos `click`, `type`, `key` y `scroll` se envían a `run_steps`; `click_text` y `wait_for` usan el executor local. Si el driver no conoce `run_steps`, se hace fallback al executor local sólo cuando la llamada falla antes de ejecutar acciones; un fallo durante la ejecución no se reintenta para evitar duplicados.

`wait_for` consulta inmediatamente y espera hasta 50 ms entre lecturas. El presupuesto por defecto es 2000 ms y el máximo 10000 ms. Cero solicita una sola lectura. Una llamada al driver en curso puede exceder el presupuesto. La búsqueda distingue mayúsculas y se limita al árbol devuelto por `screen`. Elige texto distintivo porque también puede coincidir con metadatos o contenido previo.

## Benchmarks locales

Los scripts reportan tiempos y tamaños, sin imprimir ni guardar títulos, árboles de accesibilidad, imágenes o claves.

```bash
# Selecciona explícitamente el window_id con la herramienta windows
python3 benchmarks/benchmark_mcp.py --window-id 12 --samples 5

# Endpoint OpenAI compatible. Por defecto usa http://127.0.0.1:12345/v1
LOCAL_MODEL_NAME='mi-modelo-local' python3 benchmarks/benchmark_local_model.py --samples 3 --max-tokens 64 --probe-logprobs
```

El benchmark del puente mide `windows`, `screen` sin imagen, `screen` con imagen y `screen` incremental. El benchmark de modelo usa streaming y reporta TTFT como latencia de extremo a extremo desde el envío hasta el primer contenido visible. Ese tiempo incluye prefill, solicitud y sobrecarga del servidor. Solo estima tokens/s de decode si el endpoint devuelve el uso de tokens y entrega el contenido en varios fragmentos. Si el servidor agrupa la respuesta, el decode queda sin estimar. Para autenticación, lee la variable `LOCAL_MODEL_API_KEY`; nunca muestra su valor. La prueba opcional de `logprobs` detecta lo que soporte cada endpoint. `--reasoning-effort` permite fijar el esfuerzo cuando el servidor lo admite.

### Comparación en TextEdit

[Datos históricos por ejecución](benchmarks/textedit_p0.csv) obtenidos con CuaDriver 0.52.0 en macOS; no indican compatibilidad con versiones anteriores. El requisito actual es CuaDriver 0.88 o posterior. Cada recorrido empezó con un documento temporal vacío. La tarea 1 escribió «Informe semanal» y la 2 escribió «Pedido 417» y « confirmado» en dos acciones. Se alternó el orden de los recorridos, descartando el calentamiento (ensayo 0). Las medianas corresponden a seis ejecuciones por combinación.

| Recorrido | Una escritura | Dos escrituras |
|---|---:|---:|
| base · versión anterior con capturas | 725 ms | 1317 ms |
| text · versión anterior sin capturas | 595 ms | 1169 ms |
| fast · screen_fast y execute_batch con wait_for | 588 ms | 1161 ms |

El tiempo abarca desde la primera lectura MCP hasta detectar el texto esperado. Los recorridos anteriores usaron dos lecturas de pantalla con las escrituras entre ellas. El lote terminó con una espera del texto completo. Fuera del cronómetro se comprobó mediante AppleScript el contenido exacto del documento en cada ejecución. Los bytes estiman la suma de resultados JSON serializados. Se usaron acciones predefinidas sin inferencia de modelos.

## Permisos y modo de ejecución

El daemon arranca en modo `standard`. Para sesiones desechables y bajo tu responsabilidad, puedes elegir el modo irrestricto explícitamente:

```bash
CUA_UNSAFE_MODE=1 ./start-daemon.sh
```

Ese modo usa `--dangerously-bypass-approvals`, que activa el modo unrestricted de Cua Driver y omite las aprobaciones del agente. macOS aún requiere que Cua Driver tenga sus permisos de Accesibilidad y Grabación de pantalla. Usa una cuenta y sesión de escritorio adecuadas para ese nivel de acceso.

`open_app` solo acepta nombres de aplicaciones, no rutas ni argumentos. El puente no expone las herramientas `kill_app`, `run_script` ni `clipboard_*` del driver.

## Pruebas manuales

Con CuaDriver y el daemon activos:

```bash
python3 tests/smoke.py
```

Para probar una ventana concreta, obtén su `window_id` con la herramienta `windows` y pásalo como argumento:

```bash
python3 tests/screen_test.py <window_id>
```

Las comprobaciones unitarias locales no requieren acceso al escritorio:

```bash
python3 -m unittest discover -s tests -p 'test*.py'
```

La CI ejecuta estas pruebas offline en macOS y Ubuntu con Python 3.10–3.13.

## Limitaciones

- macOS es la plataforma con soporte completo. En Linux, `displays`, `screenshot`, `scroll_smooth` y el OCR local no están disponibles; `windows` puede devolver `display: 0`.
- En algunas apps Electron o virtualizadas, el árbol de accesibilidad puede ser incompleto; usa coordenadas sobre la captura.
- Las capturas se envían como imagen base64 y pueden ocupar más de un megabyte. Usa `image: false`, JPEG o `max_image_dimension` para reducirlas.
- `click_text` solo actúa con una coincidencia exacta y única. El OCR requiere macOS y un compilador Swift disponible.
