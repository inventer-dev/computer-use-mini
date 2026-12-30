#!/usr/bin/env python3
"""computer-use-mini — puente MCP flaco sobre CuaDriver.

Expone dieciocho herramientas MCP con esquemas simples y reenvía las acciones
al daemon CuaDriver.

Protocolo: MCP sobre stdio, JSON-RPC 2.0, un mensaje JSON por línea.
"""
from __future__ import annotations

import json
import base64
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time

import fast_tools


def find_driver() -> str:
    """Busca Cua Driver sin depender de una ruta de instalación personal."""
    configured = os.environ.get("CU_DRIVER")
    if configured:
        return os.path.expanduser(configured)

    on_path = shutil.which("cua-driver")
    if on_path:
        return on_path

    for app in ("/Applications/CuaDriver.app", "~/Applications/CuaDriver.app"):
        bundled = os.path.expanduser(
            os.path.join(app, "Contents", "MacOS", "cua-driver")
        )
        if os.path.isfile(bundled) and os.access(bundled, os.X_OK):
            return bundled

    # Keep the eventual error actionable if the dependency is not installed.
    return "cua-driver"


CUA = find_driver()
if sys.platform == "darwin":
    DEFAULT_CACHE = os.path.expanduser("~/Library/Caches")
else:
    DEFAULT_CACHE = os.environ.get(
        "XDG_CACHE_HOME", os.path.expanduser("~/.cache")
    )
SOCKET = os.environ.get("CU_SOCKET", os.path.join(DEFAULT_CACHE, "cu-mini", "cu.sock"))
TIMEOUT = int(os.environ.get("CU_TIMEOUT", "120"))
SERVER_INFO = {"name": "computer-use-mini", "version": "0.1.0"}
PROTOCOL_FALLBACK = "2025-06-18"

TOKEN_RE = re.compile(r"^s[0-9a-f]{8}:\d+$")
SNAPSHOT_RE = re.compile(r"^s[0-9a-f]{8}$")


def tool(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": props,
            "required": required,
            "additionalProperties": False,
        },
    }


def _error_reply(message: str) -> dict:
    return {"content": [{"type": "text", "text": f"ERROR: {message}"}],
            "structuredContent": {"error": message}, "isError": True}


WINDOW_ID = {"type": "integer", "description": "window_id de `windows` o `screen`"}
COORDINATE_SPACE = {
    "type": "object",
    "properties": {
        "width": {"type": "number", "description": "Ancho de la imagen de referencia"},
        "height": {"type": "number", "description": "Alto de la imagen de referencia"},
    },
    "required": ["width", "height"],
    "additionalProperties": False,
}

TOOLS = [
    tool(
        "windows",
        "Lista las ventanas visibles con su app, titulo, pid y window_id. "
        "Empieza por aqui para saber donde actuar.",
        {
            "app": {"type": "string", "description": "Filtra por nombre de app (opcional)"},
            "all_spaces": {
                "type": "boolean",
                "description": "Incluye ventanas de otros Spaces/minimizadas (default false)",
            },
        },
        [],
    ),
    tool(
        "screen",
        "Snapshot de una ventana: arbol de accesibilidad numerado + screenshot. "
        "Cada fila [N] se usa como `element` = '<snapshot_id>:N'. "
        "Usa since='latest' tras actuar para recibir solo los cambios.",
        {
            "window_id": WINDOW_ID,
            "since": {
                "type": "string",
                "description": "'latest' o un snapshot_id anterior (solo cambios)",
            },
            "max_elements": {
                "type": "integer",
                "description": "Nodos maximos del arbol (default 120)",
            },
            "image": {
                "type": "boolean",
                "description": "Incluir screenshot (default true; false ahorra tokens)",
            },
            "screenshot_format": {
                "type": "string", "enum": ["png", "jpeg"],
                "description": "Formato de imagen (default png)",
            },
            "screenshot_quality": {
                "type": "integer", "minimum": 1, "maximum": 95,
                "description": "Calidad JPEG 1..95 (opcional)",
            },
            "max_image_dimension": {
                "type": "integer", "minimum": 0,
                "description": "Lado mayor máximo de la imagen; 0 = tamaño nativo",
            },
        },
        ["window_id"],
    ),
    tool(
        "click",
        "Click en un elemento del snapshot (recomendado) o en coordenadas de la ventana.",
        {
            "window_id": WINDOW_ID,
            "element": {"type": "string", "description": "Token '<snapshot_id>:N'"},
            "x": {"type": "number"},
            "y": {"type": "number"},
            "count": {"type": "integer", "description": "1 (default) o 2 para doble click"},
            "capture_id": {"type": "string",
                           "description": "ID de captura que devuelve `screen` (structuredContent.capture_id). "
                                          "Úsalo con x,y para clics por píxel."},
            "coordinate_space": COORDINATE_SPACE,
            "delivery_mode": {"type": "string", "enum": ["background", "foreground"]},
            "button": {"type": "string", "enum": ["left", "right", "middle"]},
        },
        ["window_id"],
    ),
    tool(
        "click_text",
        "Hace clic solo si encuentra una etiqueta visible exacta y unica. Busca primero en "
        "accesibilidad y, en macOS, usa OCR local de Apple Vision si hace falta.",
        {
            "window_id": WINDOW_ID,
            "text": {"type": "string", "description": "Etiqueta visible exacta que se debe pulsar."},
            "case_sensitive": {"type": "boolean", "description": "Distingue mayusculas y minusculas (default false)."},
        },
        ["window_id", "text"],
    ),
    tool(
        "type",
        "Escribe texto en el elemento enfocado o en uno indicado por token.",
        {
            "window_id": WINDOW_ID,
            "text": {"type": "string"},
            "element": {"type": "string", "description": "Token opcional"},
        },
        ["window_id", "text"],
    ),
    tool(
        "key",
        "Pulsa una tecla o combinacion: 'return', 'escape', 'tab', 'a' + ['cmd'].",
        {
            "window_id": WINDOW_ID,
            "key": {"type": "string"},
            "modifiers": {
                "type": "array",
                "items": {"type": "string"},
                "description": "cmd, shift, option, ctrl, fn",
            },
        },
        ["window_id", "key"],
    ),
    tool(
        "scroll",
        "Desplaza la ventana. Para gestos tipo swipe (feed vertical) usa `drag`.",
        {
            "window_id": WINDOW_ID,
            "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
            "amount": {"type": "integer", "description": "Unidades de scroll (default 3)"},
        },
        ["window_id", "direction"],
    ),
    tool(
        "scroll_smooth",
        "Scroll con fases de trackpad (gesto de dos dedos) dirigido al proceso. Solo macOS. Mejor que `scroll` "
        "en apps normales. OJO: en iPhone Mirroring NO hace avanzar el feed vertical de TikTok/Reels "
        "— ahí solo funcionan los taps; el pager ignora scroll y arrastres sintéticos.",
        {
            "window_id": WINDOW_ID,
            "direction": {"type": "string", "enum": ["up", "down", "left", "right"],
                          "description": "down = avanzar hacia abajo"},
            "amount": {"type": "integer", "description": "Píxeles totales (default 400)"},
            "steps": {"type": "integer", "description": "Eventos intermedios (default 14)"},
        },
        ["window_id"],
    ),
    tool(
        "drag",
        "Arrastre con presionar-mover-soltar entre dos puntos de la captura de la ventana. "
        "Para swipe (feed tipo TikTok) usa `swipe`: es más simple y rápido.",
        {
            "window_id": WINDOW_ID,
            "from_x": {"type": "number"},
            "from_y": {"type": "number"},
            "to_x": {"type": "number"},
            "to_y": {"type": "number"},
            "duration_ms": {"type": "integer", "description": "Duración del gesto (default 500)"},
            "steps": {"type": "integer", "description": "Eventos intermedios (default 20)"},
            "delivery_mode": {"type": "string", "enum": ["background", "foreground"]},
            "button": {"type": "string", "enum": ["left", "right", "middle"]},
            "coordinate_space": COORDINATE_SPACE,
        },
        ["window_id", "from_x", "from_y", "to_x", "to_y"],
    ),
    tool(
        "swipe",
        "Swipe vertical u horizontal en el centro de la ventana. Pensado para feeds (TikTok, "
        "Reels) y apps que reenvían el gesto al teléfono (iPhone Mirroring): usa foreground y un "
        "gesto rápido por defecto.",
        {
            "window_id": WINDOW_ID,
            "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
            "duration_ms": {"type": "integer", "description": "Duración del gesto (default 120)"},
            "distance": {"type": "number", "description": "Fracción de la ventana a recorrer (0-1, default 0.5)"},
            "delivery_mode": {"type": "string", "enum": ["background", "foreground"]},
        },
        ["window_id", "direction"],
    ),
    tool(
        "open_app",
        "Abre (o activa) una app por nombre, p.ej. 'TextEdit'. No garantiza que su ventana quede al frente.",
        {"name": {"type": "string"}},
        ["name"],
    ),
    tool(
        "front",
        "Trae al frente una ventana concreta y la deja enfocada. Úsalo cuando el juego o la app "
        "esté detrás de otra ventana o en otro monitor.",
        {"window_id": WINDOW_ID},
        ["window_id"],
    ),
    tool(
        "displays",
        "Lista los monitores activos con sus límites, escala y cuál es el principal. Solo macOS.",
        {},
        [],
    ),
    tool(
        "screenshot",
        "Captura una pantalla completa a un PNG (por defecto la principal). Solo macOS. Devuelve ruta y tamaño. "
        "Usa `display` para elegir monitor.",
        {
            "display": {"type": "integer", "description": "Índice de pantalla (1 = principal)."},
            "path": {"type": "string", "description": "Ruta de salida del PNG."},
            "window_id": {"type": "integer",
                          "description": "Captura solo esa ventana recortando la pantalla. "
                                         "Úsalo para iPhone Mirroring, que no se deja capturar directo."},
        },
        [],
    ),
    tool(
        "guide",
        "Guia del driver bajo demanda (topic: overview, drag, browser, permissions, batching, menus).",
        {"topic": {"type": "string"}},
        [],
    ),
]

fast_tools.register(tool, WINDOW_ID, TOOLS)

# nombre publico -> (tool del driver, campos permitidos)
ROUTES = {
    "windows": ("list_windows", {"app", "all_spaces"}),
    "screen": ("get_window_state", {"window_id", "since", "max_elements", "image",
                                      "screenshot_format", "screenshot_quality",
                                      "max_image_dimension"}),
    "click": ("click", {"window_id", "element", "x", "y", "count", "capture_id",
                          "coordinate_space", "delivery_mode", "button"}),
    "type": ("type_text", {"window_id", "text", "element"}),
    "key": ("press_key", {"window_id", "key", "modifiers"}),
    "scroll": ("scroll", {"window_id", "direction", "amount"}),
    "drag": ("drag", {"window_id", "from_x", "from_y", "to_x", "to_y", "duration_ms",
                      "steps", "delivery_mode", "button", "modifier", "coordinate_space"}),
    "open_app": ("launch_app", {"name"}),
    "front": ("bring_to_front", {"window_id", "session"}),
}

# La guía se lee del propio binario instalado (`dump-docs`): CuaDriver 0.88
# ya no publica la herramienta MCP `get_guide`, pero sí documenta su catálogo.
GUIDE_TOPICS = {
    "overview": (
        ["list_windows", "get_window_state", "click", "type_text", "press_key", "run_steps"],
        "Empieza con `windows` para obtener window_id y usa `screen_fast` sin imagen. "
        "Las acciones se dirigen en segundo plano por defecto; si una app no responde, "
        "prueba `delivery_mode: foreground`. Los tokens de elemento caducan con cada nueva lectura.",
    ),
    "drag": (
        ["drag", "scroll", "hover"],
        "El arrastre usa coordenadas de la captura de la ventana; scroll y hover se dirigen "
        "al proceso, con soporte para scroll suave mediante `scroll_smooth`.",
    ),
    "browser": (
        ["get_browser_state", "browser_prepare", "browser_cdp"],
        "Prepara el navegador, vincula una pestaña concreta y envía comandos CDP "
        "filtrados por la política del driver.",
    ),
    "permissions": (
        ["check_permissions", "health_report"],
        "En macOS, Accesibilidad y Grabación de pantalla deben estar concedidas para "
        "CuaDriver; `check_permissions` informa del estado TCC y de Secure Event Input.",
    ),
    "batching": (
        ["run_steps"],
        "Ejecuta hasta 64 acciones conocidas en orden dentro de un presupuesto de 60 s; "
        "la interfaz del puente limita `execute_batch` a 12 pasos.",
    ),
    "menus": (
        ["invoke_menu", "launch_app", "list_apps"],
        "`invoke_menu` resuelve un menú nativo por ruta y `launch_app` no trae la app al frente.",
    ),
}
_GUIDE_CACHE = {"t": 0.0, "v": None}


def _valid_guide_docs(docs) -> bool:
    return (isinstance(docs, dict) and isinstance(docs.get("tools"), list)
            and all(isinstance(t, dict) and isinstance(t.get("name"), str)
                    for t in docs["tools"]))


def _guide_error(message: str) -> dict:
    return {"content": [{"type": "text", "text": f"ERROR: {message}"}],
            "structuredContent": {"error": message}, "isError": True}


def _invalid_guide_docs() -> dict:
    return _guide_error(
        "documentación inválida del driver: se esperaba un objeto con tools[]")


def _guide(args: dict) -> dict:
    """Documentación del driver instalado; los temas son los de GUIDE_TOPICS."""
    topic = str((args or {}).get("topic") or "overview").strip().lower()
    if topic not in GUIDE_TOPICS:
        return _guide_error("tema desconocido %s; usa: %s" %
                            (topic, ", ".join(GUIDE_TOPICS)))
    now = time.time()
    docs = _GUIDE_CACHE["v"]
    if docs is None or now - _GUIDE_CACHE["t"] >= 60:
        try:
            proc = subprocess.run([CUA, "dump-docs", "--type", "mcp"],
                                  capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            return _guide_error("no pude leer la documentación del driver: %s" % exc)
        if proc.returncode != 0 or not proc.stdout.strip():
            return _guide_error(
                "no pude leer la documentación del driver: %s" %
                (proc.stderr or "").strip()[:300])
        try:
            docs = json.loads(proc.stdout)
        except ValueError as exc:
            return _guide_error("documentación inválida del driver: %s" % exc)
        if not _valid_guide_docs(docs):
            return _invalid_guide_docs()
        _GUIDE_CACHE.update({"t": now, "v": docs})
    if not _valid_guide_docs(docs):
        return _invalid_guide_docs()
    names, note = GUIDE_TOPICS[topic]
    tools = [t for t in docs["tools"] if t["name"] in names]
    info = {"topic": topic, "version": docs.get("version"), "note": note, "tools": tools}
    return {"content": [{"type": "text", "text": json.dumps(info, ensure_ascii=False)}],
            "structuredContent": info}

_JXA_SCREENS = """
ObjC.import("AppKit");
var arr = $.NSScreen.screens, n = arr.count, out = [];
var m = $.NSScreen.mainScreen.frame;
for (var i = 0; i < n; i++) {
  var s = arr.objectAtIndex(i), f = s.frame;
  var isMain = (f.origin.x == m.origin.x && f.origin.y == m.origin.y &&
                f.size.width == m.size.width && f.size.height == m.size.height);
  out.push({index:i, x:f.origin.x, y:f.origin.y, w:f.size.width, h:f.size.height,
            scale:s.backingScaleFactor, main:isMain});
}
JSON.stringify({main_w:m.size.width, main_h:m.size.height, screens:out});
"""

_SCREENS_CACHE = {"t": 0.0, "v": None}


def screens():
    """Pantallas activas vía NSScreen (JXA). Cache de 5 s."""
    now = time.time()
    if _SCREENS_CACHE["v"] and now - _SCREENS_CACHE["t"] < 5:
        return _SCREENS_CACHE["v"]
    out = subprocess.run(["osascript", "-l", "JavaScript", "-e", _JXA_SCREENS],
                         capture_output=True, text=True, timeout=10).stdout.strip()
    data = json.loads(out) if out else {"screens": [], "main_h": 0}
    _SCREENS_CACHE.update({"t": now, "v": data})
    return data


def display_of(bounds):
    """Índice de pantalla (1-based) que contiene el centro de la ventana, o 0."""
    try:
        d = screens()
        main_h = float(d.get("main_h") or 0)
        cx = float(bounds.get("x", 0)) + float(bounds.get("width", 0)) / 2
        cy = float(bounds.get("y", 0)) + float(bounds.get("height", 0)) / 2
        for s in d.get("screens", []):
            # NSScreen: origen abajo-izquierda; CGWindow: arriba-izquierda.
            top = main_h - (float(s["y"]) + float(s["h"]))
            if float(s["x"]) <= cx <= float(s["x"]) + float(s["w"]) and top <= cy <= top + float(s["h"]):
                return int(s["index"]) + 1
    except Exception:
        pass
    return 0


class _DriverSession:
    """Sesión MCP persistente contra `cua-driver mcp`."""

    def __init__(self):
        # CuaDriver 0.88's default MCP exposes only apps/computer/browser.
        # The bridge calls the individual tools and needs their persistent
        # snapshot/capture session, so explicitly request the full registry.
        cmd = [CUA, "mcp", "--legacy-mcp"]
        if SOCKET:
            cmd += ["--socket", SOCKET]
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        self._id = 0
        self.request("initialize", {
            "protocolVersion": PROTOCOL_FALLBACK,
            "capabilities": {},
            "clientInfo": {"name": "computer-use-mini", "version": "0.2.0"},
        })
        self.notify("notifications/initialized")

    def alive(self) -> bool:
        return self.proc.poll() is None

    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        self._id += 1
        mid = self._id
        msg = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        deadline = time.time() + (timeout if timeout is not None else TIMEOUT)
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise RuntimeError(f"{method}: timeout")
            ready, _, _ = select.select([self.proc.stdout], [], [], left)
            if not ready:
                raise RuntimeError(f"{method}: timeout")
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError(f"{method}: el driver cerró la sesión")
            try:
                resp = json.loads(line)
            except json.JSONDecodeError:
                continue
            if resp.get("id") == mid:
                return resp


_DRIVER: "_DriverSession | None" = None


def _session() -> "_DriverSession":
    global _DRIVER
    if _DRIVER is None or not _DRIVER.alive():
        _DRIVER = _DriverSession()
    return _DRIVER


def _has_driver_error(value) -> bool:
    return fast_tools.reply_has_error(value)


def _driver_error_message(value, fallback: str = "Driver error") -> str:
    """Extract an error message from any supported driver envelope shape."""
    if not isinstance(value, dict):
        return fallback
    for key in ("refusal", "error"):
        if key not in value or value[key] is None:
            continue
        item = value[key]
        if isinstance(item, dict):
            message = item.get("message") or item.get("error") or item.get("code")
        else:
            message = item
        if message:
            return str(message)
    for key in ("structuredContent", "result"):
        nested = value.get(key)
        if isinstance(nested, dict) and _has_driver_error(nested):
            message = _driver_error_message(nested, "")
            if message:
                return message
    if value.get("detail"):
        return str(value["detail"])
    if value.get("message"):
        return str(value["message"])
    if value.get("text"):
        return str(value["text"])
    return fallback


def cua_call(driver_tool: str, args: dict) -> dict:
    """Llama una tool del driver dentro de una sesión MCP persistente.

    Importante: `cua-driver call` crea una sesión nueva por invocación, así que los
    `capture_id` y `element_token` mueren entre llamadas. Mantener un `cua-driver mcp`
    vivo permite snapshot -> click sobre la misma sesión.
    """
    res = _session().request("tools/call", {"name": driver_tool, "arguments": args})
    if not isinstance(res, dict):
        raise RuntimeError("driver returned invalid MCP response")
    if any(key in res and res[key] is not None for key in ("error", "refusal")):
        raise RuntimeError(_driver_error_message(res, "driver error"))
    result = res.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("driver returned invalid MCP result")
    structured = result.get("structuredContent")
    if structured is not None and not isinstance(structured, dict):
        raise RuntimeError("driver returned invalid structuredContent")
    out = dict(structured or {})
    for key in ("error", "refusal"):
        if key in result and result[key] is not None:
            out[key] = result[key]
    for block in result.get("content") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image" and block.get("data"):
            out["screenshot_png_b64"] = block["data"]
            out.setdefault("screenshot_mime_type", block.get("mimeType", "image/png"))
    if not out:
        out = {"text": "".join(
            b.get("text", "") for b in result.get("content") or []
            if isinstance(b, dict))}
    if _has_driver_error(result) or _has_driver_error(out):
        out["isError"] = True
    if _has_driver_error(out) and not out.get("text"):
        out["text"] = _driver_error_message(out, "driver error")
    return out


_PID_CACHE: dict[int, int] = {}


def resolve_pid(window_id: int) -> int | None:
    """El driver pide pid ademas de window_id; lo resolvemos por el modelo."""
    if window_id in _PID_CACHE:
        return _PID_CACHE[window_id]
    try:
        res = cua_call("list_windows", {})
    except Exception:  # noqa: BLE001
        return None
    for w in res.get("windows") or []:
        if w.get("window_id") == window_id and w.get("pid"):
            _PID_CACHE[window_id] = int(w["pid"])
            return int(w["pid"])
    return None


def normalize_label(value: str) -> str:
    """Collapse whitespace before comparing labels."""
    return " ".join(str(value or "").split())


def _label_equal(left: str, right: str, case_sensitive: bool) -> bool:
    left, right = normalize_label(left), normalize_label(right)
    if not case_sensitive:
        left, right = left.casefold(), right.casefold()
    return bool(left) and left == right


_AX_METADATA_KEYS = {"id", "help", "actions", "enabled", "custom_actions"}


def _accessibility_label_prefix(body: str) -> str:
    """Keep the visible-label portion and exclude serialized AX metadata."""
    quote = None
    escaped = False
    index = 0
    while index < len(body):
        char = body[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\":
            escaped = True
            index += 1
            continue
        if char in ('"', "“", "”"):
            if quote is None:
                quote = char
            elif quote == char or (quote == "“" and char == "”"):
                quote = None
            index += 1
            continue
        if quote is None:
            if char == "[":
                bracket = re.match(r"\[([A-Za-z_][A-Za-z0-9_-]*)\b", body[index:])
                if bracket and (re.match(r"\[[A-Za-z_][A-Za-z0-9_-]*\s*=", body[index:])
                                or bracket.group(1) in _AX_METADATA_KEYS):
                    return body[:index].strip()
            if char.isspace():
                cursor = index
                while cursor < len(body) and body[cursor].isspace():
                    cursor += 1
                rest = body[cursor:]
                if re.match(r"[A-Za-z_][A-Za-z0-9_-]*\s*=", rest):
                    return body[:index].strip()
                key = re.match(r"([A-Za-z_][A-Za-z0-9_-]*)\b", rest)
                if key and key.group(1) in _AX_METADATA_KEYS:
                    return body[:index].strip()
        index += 1
    return body.strip()


def _first_quoted_label(text: str):
    """Return one complete quoted label, honoring backslash escapes."""
    quote = None
    escaped = False
    current = []
    for char in text:
        if quote is None:
            if char in ('"', '“'):
                quote = char
                current = []
                escaped = False
            continue
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if ((quote == '"' and char == '"')
                or (quote == '“' and char == '”')):
            label = "".join(current).strip()
            return label or None
        current.append(char)
    return None


def accessibility_rows(tree: str, snapshot_id: str) -> list[dict]:
    """Extract only numbered accessibility rows that can form valid element tokens."""
    if not SNAPSHOT_RE.fullmatch(str(snapshot_id or "")):
        return []
    rows = []
    for line in (tree or "").splitlines():
        match = re.match(r"^\s*(?:-\s+)?\[(\d+)\]\s*(.*?)\s*$", line)
        if not match:
            continue
        index, body = int(match.group(1)), match.group(2)
        token = f"{snapshot_id}:{index}"
        if not TOKEN_RE.fullmatch(token):
            continue
        prefix = _accessibility_label_prefix(body)
        role = re.match(r"^AX[A-Za-z0-9]+\b", prefix)
        if not role:
            continue
        label_text = prefix[role.end():].strip()
        label_text = re.sub(r"^(?:=|:|-)\s*", "", label_text).strip()
        labels = []
        label = (_first_quoted_label(label_text)
                 if label_text.startswith(('"', '“')) else None)
        if label and normalize_label(label):
            labels.append(normalize_label(label))
        # Bare labels are accepted only when they contain no serialized
        # metadata, quotes, or role-like punctuation.
        if (not labels and normalize_label(label_text)
                and not re.search(r"[\[\]=()\"“”]", label_text)):
            labels.append(normalize_label(label_text))
        rows.append({"token": token, "labels": list(dict.fromkeys(labels))})
    return rows


def exact_accessibility_matches(tree: str, snapshot_id: str, target: str,
                                case_sensitive: bool = False) -> list[dict]:
    """Find exact accessible labels, returning each matching element once."""
    target = normalize_label(target)
    if not target:
        return []
    return [row for row in accessibility_rows(tree, snapshot_id)
            if any(_label_equal(label, target, case_sensitive) for label in row["labels"])]


def exact_ocr_matches(items: list[dict], target: str,
                      case_sensitive: bool = False) -> list[dict]:
    target = normalize_label(target)
    if not target:
        return []
    return [item for item in (items or [])
            if _label_equal(str(item.get("text", "")), target, case_sensitive)]


def ocr_box_center(box: dict, width: int, height: int) -> tuple[int, int] | None:
    """Convert a Vision normalized bottom-left box to screenshot pixel coordinates."""
    try:
        x0, y0 = float(box["x"]), float(box["y"])
        bw, bh = float(box["width"]), float(box["height"])
    except (KeyError, TypeError, ValueError):
        return None
    if (width <= 0 or height <= 0 or bw <= 0 or bh <= 0 or
            x0 < 0 or y0 < 0 or x0 + bw > 1 or y0 + bh > 1):
        return None
    return round((x0 + bw / 2) * width), round((1 - (y0 + bh / 2)) * height)


def _vision_binary() -> str | None:
    """Build the bundled macOS Vision helper once in the private cache directory."""
    if sys.platform != "darwin":
        return None
    swiftc = shutil.which("swiftc")
    helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vision_ocr.swift")
    if not swiftc or not os.path.isfile(helper):
        return None
    cache_dir = os.path.join(DEFAULT_CACHE, "cu-mini")
    try:
        os.makedirs(cache_dir, mode=0o700, exist_ok=True)
        os.chmod(cache_dir, 0o700)
        binary = os.path.join(cache_dir, "vision-ocr")
        if (not os.path.isfile(binary) or
                os.path.getmtime(helper) > os.path.getmtime(binary)):
            fd, temporary = tempfile.mkstemp(prefix=".vision-ocr-build-", dir=cache_dir)
            os.close(fd)
            os.unlink(temporary)
            try:
                compiled = subprocess.run([swiftc, "-O", helper, "-o", temporary],
                                          capture_output=True, text=True, timeout=180)
                if compiled.returncode != 0 or not os.path.isfile(temporary):
                    return None
                os.chmod(temporary, 0o700)
                os.replace(temporary, binary)
            finally:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
        return binary
    except (OSError, subprocess.SubprocessError):
        return None


def local_vision_ocr(image_b64: str, target: str,
                     case_sensitive: bool = False) -> list[dict] | None:
    """Recognize only exact target labels with Apple Vision; None means unavailable."""
    binary = _vision_binary()
    if not binary or not image_b64:
        return None
    temporary = None
    try:
        image = base64.b64decode(image_b64, validate=True)
        if not image.startswith(b"\x89PNG\r\n\x1a\n"):
            return None
        cache_dir = os.path.join(DEFAULT_CACHE, "cu-mini")
        fd, temporary = tempfile.mkstemp(prefix=".cu-ocr-", suffix=".png", dir=cache_dir)
        with os.fdopen(fd, "wb") as handle:
            handle.write(image)
        request = json.dumps({"text": normalize_label(target),
                              "case_sensitive": bool(case_sensitive)})
        result = subprocess.run([binary, temporary], input=request, capture_output=True,
                                text=True, timeout=60)
        if result.returncode != 0:
            return None
        parsed = json.loads(result.stdout)
        if not isinstance(parsed, list):
            return None
        return exact_ocr_matches(parsed, target, case_sensitive)
    except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError):
        return None
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _click_text_reply(payload: dict, is_error: bool = False) -> dict:
    text = json.dumps(payload, ensure_ascii=False)
    result = {"content": [{"type": "text", "text": text}],
              "structuredContent": payload}
    if is_error:
        result["isError"] = True
    return result


def _click_text_read_error(result, fallback: str):
    """Convert driver read failures/refusals before trusting partial data."""
    if not isinstance(result, dict):
        return _click_text_reply({"status": "error", "message": fallback}, True)
    if not _has_driver_error(result):
        return None
    message = _driver_error_message(result, fallback)
    return _click_text_reply({"status": "error", "message": message}, True)


def _click_reply_succeeded(reply) -> bool:
    return fast_tools.click_confirmed(reply)


def _click_text_click_error(reply) -> dict:
    if not isinstance(reply, dict):
        return _click_text_reply({"status": "error",
                                  "message": "el driver no confirmó el clic"}, True)
    if _has_driver_error(reply):
        message = _driver_error_message(reply, "")
        if not message:
            for block in reply.get("content") or []:
                if (isinstance(block, dict) and block.get("type") == "text"
                        and block.get("text")):
                    message = block["text"]
                    break
        return _click_text_reply({"status": "error",
                                  "message": message or "el driver rechazó el clic"}, True)
    return _click_text_reply({"status": "error",
                              "message": "el driver no confirmó el clic"}, True)


def _read_click_state(pid: int, window_id: int, include_screenshot: bool) -> dict:
    """Read a complete state, retrying once with full output if truncated."""
    args = {"pid": pid, "window_id": window_id,
            "include_screenshot": include_screenshot, "tree_format": "markdown"}
    state = cua_call("get_window_state", args)
    if not _has_driver_error(state) and state.get("truncated"):
        args.update({"max_elements": 10000, "full_output": True})
        state = cua_call("get_window_state", args)
    return state


def _click_text(args: dict) -> dict:
    """Resolve an exact visible label and click only a single fresh target."""
    args = args or {}
    target = normalize_label(args.get("text", ""))
    if not target or args.get("window_id") is None:
        return _click_text_reply({"status": "error",
                                  "message": "click_text requiere window_id y text"}, True)
    try:
        window_id = int(args["window_id"])
    except (TypeError, ValueError):
        return _click_text_reply({"status": "error", "message": "window_id debe ser entero"}, True)
    case_sensitive = bool(args.get("case_sensitive", False))
    pid = resolve_pid(window_id)
    if pid is None:
        return _click_text_reply({"status": "error", "message": "ventana no encontrada"}, True)

    try:
        state = _read_click_state(pid, window_id, False)
    except Exception:  # noqa: BLE001
        return _click_text_reply({"status": "error", "message": "no se pudo leer accesibilidad"}, True)
    read_error = _click_text_read_error(state, "no se pudo leer accesibilidad")
    if read_error:
        return read_error
    if state.get("truncated"):
        return _click_text_reply({"status": "error",
                                  "message": "árbol truncado; no se puede garantir un destino único"}, True)
    snapshot_id = str(state.get("snapshot_id") or "")
    matches = exact_accessibility_matches(state.get("tree_markdown", ""),
                                          snapshot_id, target, case_sensitive)
    if len(matches) > 1:
        return _click_text_reply({"status": "ambiguous", "source": "accessibility",
                                  "text": target,
                                  "candidates": [{"element": row["token"]} for row in matches[:8]]}, True)
    if len(matches) == 1:
        clicked = call_tool("click", {"window_id": window_id,
                                      "element": matches[0]["token"]})
        if not _click_reply_succeeded(clicked):
            return _click_text_click_error(clicked)
        return _click_text_reply({"status": "clicked", "source": "accessibility",
                                  "text": target, "element": matches[0]["token"]})

    if sys.platform != "darwin":
        return _click_text_reply({"status": "not_found", "source": "accessibility",
                                  "text": target,
                                  "message": "OCR local solo esta disponible en macOS"}, True)

    try:
        fresh = _read_click_state(pid, window_id, True)
    except Exception:  # noqa: BLE001
        return _click_text_reply({"status": "error", "message": "no se pudo capturar la ventana"}, True)
    read_error = _click_text_read_error(fresh, "no se pudo capturar la ventana")
    if read_error:
        return read_error
    if fresh.get("truncated"):
        return _click_text_reply({"status": "error",
                                  "message": "árbol truncado; no se puede garantir un OCR único"}, True)
    capture_id = fresh.get("capture_id")
    image = fresh.get("screenshot_png_b64")
    if not capture_id or not image:
        return _click_text_reply({"status": "error",
                                  "message": "la captura no incluye capture_id o imagen"}, True)
    items = local_vision_ocr(image, target, case_sensitive)
    if items is None:
        return _click_text_reply({"status": "ocr_unavailable",
                                  "text": target,
                                  "message": "Apple Vision no esta disponible o fallo"}, True)
    matches = exact_ocr_matches(items, target, case_sensitive)
    if len(matches) > 1:
        return _click_text_reply({"status": "ambiguous", "source": "vision",
                                  "text": target,
                                  "candidates": [{"box": item.get("box")} for item in matches[:8]]}, True)
    if not matches:
        return _click_text_reply({"status": "not_found", "source": "vision", "text": target}, True)

    item = matches[0]
    box = item.get("box") or {}
    width = int(fresh.get("screenshot_width") or 0)
    height = int(fresh.get("screenshot_height") or 0)
    point = ocr_box_center(box, width, height)
    if point is None:
        return _click_text_reply({"status": "error", "message": "Vision devolvio una caja fuera de pantalla"}, True)
    x, y = point
    clicked = call_tool("click", {"window_id": window_id, "x": x, "y": y,
                                   "capture_id": capture_id})
    if not _click_reply_succeeded(clicked):
        return _click_text_click_error(clicked)
    return _click_text_reply({"status": "clicked", "source": "vision", "text": target,
                              "box": box, "capture_id": capture_id})


def as_content(public: str, result: dict) -> dict:
    """Convierte la respuesta del driver en bloques MCP."""
    if not isinstance(result, dict):
        message = "invalid driver result"
        return {"content": [{"type": "text", "text": f"ERROR: {message}"}],
                "structuredContent": {"error": message}, "isError": True}

    if _has_driver_error(result):
        message = _driver_error_message(result)
        return {"content": [{"type": "text", "text": f"ERROR: {message}"}],
                "structuredContent": {"error": message}, "isError": True}
    blocks: list[dict] = []
    rows: list[dict] = []
    tree = result.get("tree_markdown")
    if tree:
        header = f"snapshot_id: {result.get('snapshot_id')} | window_id: {result.get('window_id')}"
        blocks.append({"type": "text", "text": header + "\n" + tree})
        if result.get("truncated"):
            blocks.append({"type": "text", "text": result.get("truncation_hint", "")})
    elif public == "windows":
        rows = []
        for w in (result.get("windows") or []):
            if w.get("layer") != 0:
                continue
            b = w.get("bounds") or {}
            if not b.get("width") or not b.get("height"):
                continue
            rows.append({
                "window_id": w.get("window_id"),
                "pid": w.get("pid"),
                "app": w.get("app_name"),
                "title": w.get("title"),
                "on_screen": bool(w.get("is_on_screen")),
                "display": display_of(b),
                "z": w.get("z_index"),
            })
        rows.sort(key=lambda r: (r.get("z") is None, r.get("z") or 0))
        blocks.append({"type": "text", "text": json.dumps(rows, ensure_ascii=False)})
    else:
        slim = {
            k: v
            for k, v in result.items()
            if k != "screenshot_png_b64" and (not isinstance(v, str) or len(v) < 400)
        }
        blocks.append({"type": "text", "text": json.dumps(slim, ensure_ascii=False)[:2000]})

    png = result.get("screenshot_png_b64")
    if png:
        blocks.append(
            {
                "type": "image",
                "data": png,
                "mimeType": result.get("screenshot_mime_type", "image/png"),
            }
        )
    structured = {"snapshot_id": result.get("snapshot_id"),
                  "window_id": result.get("window_id"),
                  "capture_id": result.get("capture_id")}
    # Algunos clientes (opencode) solo exponen structuredContent al modelo.
    # Incluir el payload real evita que la llamada se vea vacía.
    if public == "windows":
        structured["windows"] = rows
    elif tree:
        structured["tree"] = tree[:20000]
        structured["truncated"] = bool(result.get("truncated") or len(tree) > 20000)
    else:
        structured["result"] = {k: v for k, v in result.items()
                                if k != "screenshot_png_b64" and
                                (not isinstance(v, str) or len(v) < 4000)}
    if public == "screen":
        for key in ("coordinate_space", "screenshot_width", "screenshot_height",
                    "screenshot_original_width", "screenshot_original_height",
                    "frame_scale", "screenshot_scale"):
            if key in result:
                structured[key] = result[key]
    return {"content": blocks, "structuredContent": structured}


def png_size(path: str):
    try:
        with open(path, "rb") as fh:
            head = fh.read(24)
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            return (0, 0)
        return (int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big"))
    except Exception:
        return (0, 0)


_CG = None


def _coregraphics():
    """Carga CoreGraphics por ctypes (sin dependencias) y fija firmas."""
    global _CG
    if _CG is not None:
        return _CG
    import ctypes
    import ctypes.util
    cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))
    cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
    cg.CGEventCreateScrollWheelEvent2.restype = ctypes.c_void_p
    cg.CGEventCreateScrollWheelEvent2.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                  ctypes.c_uint32, ctypes.c_int32,
                                                  ctypes.c_int32, ctypes.c_int32]
    cg.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
    cg.CGEventPostToPid.argtypes = [ctypes.c_int32, ctypes.c_void_p]
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    _CG = (cg, cf)
    return _CG


def smooth_scroll(pid, dy, dx=0, steps=14, ms=12):
    """Scroll con fases de trackpad (began/changed/ended) + inercia, dirigido al pid.

    Es lo que sí interpreta iPhone Mirroring; la rueda discreta casi nunca.
    """
    import time as _t
    cg, cf = _coregraphics()
    IS_CONTINUOUS, SCROLL_PHASE, MOMENTUM_PHASE = 88, 99, 123
    BEGAN, CHANGED, ENDED, M_END = 1, 2, 4, 4

    def make(y, x, phase=0, momentum=0):
        ev = cg.CGEventCreateScrollWheelEvent2(None, 0, 2, int(y), int(x), 0)
        cg.CGEventSetIntegerValueField(ev, IS_CONTINUOUS, 1)
        if phase:
            cg.CGEventSetIntegerValueField(ev, SCROLL_PHASE, phase)
        if momentum:
            cg.CGEventSetIntegerValueField(ev, MOMENTUM_PHASE, momentum)
        return ev

    def post(ev):
        cg.CGEventPostToPid(pid, ev)
        cf.CFRelease(ev)

    post(make(0, 0, phase=BEGAN))
    _t.sleep(ms / 1000.0)
    sy, sx = dy / float(steps), dx / float(steps)
    for _ in range(steps):
        post(make(sy, sx, phase=CHANGED))
        _t.sleep(ms / 1000.0)
    post(make(0, 0, phase=ENDED))
    _t.sleep(0.02)
    for frac in (0.45, 0.30, 0.15, 0.06):
        post(make(sy * frac, sx * frac, momentum=2))
        _t.sleep(0.03)
    post(make(0, 0, momentum=M_END))


_NATIVE_BATCH_TOOLS = {"click": "click", "type": "type_text",
                       "key": "press_key", "scroll": "scroll"}


def _unsupported_driver_error(value) -> bool:
    if isinstance(value, dict):
        parts = [value.get(k) for k in ("code", "detail", "message", "text", "error", "refusal")]
    else:
        parts = [value]
    text = " ".join(str(part) for part in parts if part is not None).lower()
    return any(marker in text for marker in (
        "unknown tool", "tool not found", "unknown method", "method not found", "not supported"))


def _native_batch_failure(result, expected: int):
    if not isinstance(result, dict) or result.get("ok") is not True:
        return _driver_error_message(result, "native batch was not confirmed")
    if "executed" in result and result["executed"] != expected:
        return "native batch did not complete every step"
    steps = result.get("steps")
    if not isinstance(steps, list) or len(steps) != expected:
        return "native batch returned incomplete step results"
    for step in steps:
        if not isinstance(step, dict):
            return "native batch returned an invalid step result"
        if step.get("ok") is not True:
            return step.get("message") or "native batch step was not confirmed"
        message = str(step.get("message") or "")
        if "not verified" in message.lower() or "unverifiable" in message.lower():
            return "native batch included an unconfirmed action"
        if "effect" in step and step["effect"] != "confirmed":
            return "native batch included an unconfirmed action"
    return None


def _execute_native_batch(args: dict) -> dict:
    window_id = args.get("window_id")
    steps = args.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= fast_tools.BATCH_MAX:
        return fast_tools._err("expected 1..12 steps")
    catalog = {t["name"]: t["inputSchema"] for t in TOOLS}
    for i, step in enumerate(steps):
        if not fast_tools.valid_step(step, catalog):
            return fast_tools._out({"error": "invalid step", "index": i, "completed": 0}, True)
        if step["name"] not in _NATIVE_BATCH_TOOLS:
            # These public helpers need polling/OCR and must use the safe local executor.
            return fast_tools.execute_batch(window_id, steps, call_tool, TOOLS)
    pid = resolve_pid(window_id)
    if pid is None:
        return _error_reply(f"no encuentro pid para window_id {window_id}")
    driver_steps = []
    for step in steps:
        step_args = dict(step["arguments"])
        if "element" in step_args:
            step_args["element_token"] = step_args.pop("element")
        driver_steps.append({"tool": _NATIVE_BATCH_TOOLS[step["name"]], "args": step_args})
    payload = {"pid": pid, "window_id": window_id, "steps": driver_steps, "observe": {}}
    try:
        result = cua_call("run_steps", payload)
    except Exception as exc:  # noqa: BLE001
        if _unsupported_driver_error(exc):
            return fast_tools.execute_batch(window_id, steps, call_tool, TOOLS)
        return _error_reply(str(exc))
    if (isinstance(result, dict) and not result.get("executed")
            and _unsupported_driver_error(result)):
        return fast_tools.execute_batch(window_id, steps, call_tool, TOOLS)
    failure = _native_batch_failure(result, len(steps))
    if failure:
        return _error_reply(failure)
    return fast_tools._out({"completed": len(steps), "native": True,
                            "executed": result.get("executed", len(steps))})


def call_tool(name: str, args: dict) -> dict:
    if name in fast_tools.FAST_NAMES:
        return fast_tools.dispatch(name, args, call_tool, TOOLS,
                                   native_call=_execute_native_batch)
    if name == "click_text":
        return _click_text(args or {})

    if name == "guide":
        return _guide(args or {})

    if name == "displays":
        rows = [{"display": s["index"] + 1, "main": bool(s.get("main")),
                 "x": s["x"], "y": s["y"], "w": s["w"], "h": s["h"], "scale": s["scale"]}
                for s in screens().get("screens", [])]
        return {"content": [{"type": "text", "text": json.dumps(rows)}],
                "structuredContent": {"displays": rows}}

    if name == "screenshot":
        disp = int((args or {}).get("display") or 0)
        wid = (args or {}).get("window_id")
        path = (args or {}).get("path")
        if wid:
            # Captura por región: sirve para ventanas que no se dejan capturar
            # directo (iPhone Mirroring devuelve una composición con otras ventanas).
            pid = resolve_pid(int(wid))
            raw = cua_call("list_windows", {})
            win = next((w for w in (raw.get("windows") or [])
                        if w.get("window_id") == int(wid)), None)
            if not win:
                return {"content": [{"type": "text", "text": "ERROR: ventana no encontrada"}],
                        "isError": True}
            b = win.get("bounds") or {}
            d = screens().get("screens", [])
            cx = float(b.get("x", 0)) + float(b.get("width", 0)) / 2
            cy = float(b.get("y", 0)) + float(b.get("height", 0)) / 2
            target = None
            for s in d:
                top = float(screens().get("main_h") or 0) - (float(s["y"]) + float(s["h"]))
                if float(s["x"]) <= cx <= float(s["x"]) + float(s["w"]) and top <= cy <= top + float(s["h"]):
                    target = s
                    break
            if target is None:
                target = d[0] if d else {"index": 0, "x": 0, "y": 0, "w": 1920, "h": 1080}
            disp = int(target["index"]) + 1
            path = path or os.path.join(tempfile.gettempdir(), "cu-win-%s.png" % wid)
            proc = subprocess.run(["screencapture", "-x", "-D", str(disp), path],
                                  capture_output=True, text=True)
            if proc.returncode != 0 or not os.path.exists(path):
                return {"content": [{"type": "text", "text": "ERROR: screencapture falló"}],
                        "isError": True}
            try:
                from PIL import Image
                im = Image.open(path)
                scale = im.width / float(target["w"]) if target.get("w") else 1.0
                top = float(screens().get("main_h") or 0) - (float(target["y"]) + float(target["h"]))
                left = (float(b.get("x", 0)) - float(target["x"])) * scale
                upper = (float(b.get("y", 0)) - top) * scale
                right = left + float(b.get("width", 0)) * scale
                lower = upper + float(b.get("height", 0)) * scale
                im.crop((int(left), int(upper), int(right), int(lower))).save(path)
            except Exception as exc:  # noqa: BLE001
                return {"content": [{"type": "text", "text": "ERROR recortando: %s" % exc}],
                        "isError": True}
        else:
            disp = disp or 1
            path = path or os.path.join(tempfile.gettempdir(), "cu-screen-%d.png" % disp)
            proc = subprocess.run(["screencapture", "-x", "-D", str(disp), path],
                                  capture_output=True, text=True)
            if proc.returncode != 0 or not os.path.exists(path):
                return {"content": [{"type": "text", "text":
                                     "ERROR: screencapture falló: %s" % (proc.stderr or "")[:200]}],
                        "isError": True}
        w, h = png_size(path)
        info = {"path": path, "display": disp, "width": w, "height": h,
                "window_id": wid or None}
        return {"content": [{"type": "text", "text": json.dumps(info)}],
                "structuredContent": info}

    if name == "swipe":
        wid = int((args or {}).get("window_id"))
        direction = (args or {}).get("direction") or "up"
        dur = int((args or {}).get("duration_ms") or 120)
        dist = float((args or {}).get("distance") or 0.5)
        dm = (args or {}).get("delivery_mode") or "foreground"
        pid = resolve_pid(wid)
        if pid is None:
            return {"content": [{"type": "text", "text":
                                 "ERROR: no encuentro pid para window_id %s" % wid}], "isError": True}
        state = cua_call("get_window_state", {"pid": pid, "window_id": wid,
                                              "include_screenshot": True, "tree_format": "markdown"})
        w = state.get("screenshot_width") or 400
        h = state.get("screenshot_height") or 800
        cx, cy = w / 2.0, h / 2.0
        # El recorrido se mide sobre el eje del gesto: en vertical manda el alto
        # (si no, en ventanas verticales el swipe queda demasiado corto y iOS lo ignora).
        span = max(60.0, dist * (h if direction in ("up", "down") else w))
        # En feeds (TikTok) el centro cae sobre el caption/links y puede abrir un
        # enlace en vez de deslizar: el gesto vertical arranca abajo.
        if direction == "up":
            frm, to = (cx, h * 0.80), (cx, h * 0.80 - span)
        elif direction == "down":
            frm, to = (cx, h * 0.25), (cx, h * 0.25 + span)
        elif direction == "left":
            frm, to = (cx + span / 2, h * 0.62), (cx - span / 2, h * 0.62)
        else:
            frm, to = (cx - span / 2, h * 0.62), (cx + span / 2, h * 0.62)
        drag_args = {"pid": pid, "window_id": wid,
                     "from_x": frm[0], "from_y": frm[1],
                     "to_x": to[0], "to_y": to[1],
                     "duration_ms": dur, "steps": max(4, dur // 20),
                     "delivery_mode": dm}
        if state.get("capture_id"):
            drag_args["capture_id"] = state["capture_id"]
        if state.get("coordinate_space"):
            drag_args["coordinate_space"] = state["coordinate_space"]
        res = cua_call("drag", drag_args)
        out = as_content(name, res)
        out.setdefault("structuredContent", {})["gesture"] = {
            "from": [round(frm[0], 1), round(frm[1], 1)],
            "to": [round(to[0], 1), round(to[1], 1)],
            "duration_ms": dur, "delivery_mode": dm}
        return out

    if name == "scroll_smooth":
        wid = int((args or {}).get("window_id"))
        pid = resolve_pid(wid)
        if pid is None:
            return {"content": [{"type": "text", "text":
                                 "ERROR: no encuentro pid para window_id %s" % wid}], "isError": True}
        direction = (args or {}).get("direction") or "down"
        amount = int((args or {}).get("amount") or 400)
        steps = int((args or {}).get("steps") or 14)
        if direction == "down":
            dy, dx = -amount, 0
        elif direction == "up":
            dy, dx = amount, 0
        elif direction == "left":
            dy, dx = 0, amount
        else:
            dy, dx = 0, -amount
        smooth_scroll(pid, dy, dx, steps=steps)
        info = {"window_id": wid, "pid": pid, "direction": direction,
                "dy": dy, "dx": dx, "steps": steps}
        return {"content": [{"type": "text", "text": json.dumps(info)}],
                "structuredContent": info}

    route = ROUTES.get(name)
    if route is None:
        return {"content": [{"type": "text", "text": f"ERROR: tool desconocido {name}"}],
                "isError": True}
    driver_tool, allowed = route
    payload = {k: v for k, v in (args or {}).items() if k in allowed}

    if name == "screen":
        image_format = payload.get("screenshot_format")
        if image_format is not None and image_format not in ("png", "jpeg"):
            return _error_reply("screenshot_format debe ser png o jpeg")
        quality = payload.get("screenshot_quality")
        if quality is not None and (type(quality) is not int or not 1 <= quality <= 95):
            return _error_reply("screenshot_quality debe ser un entero 1..95")
        max_dimension = payload.get("max_image_dimension")
        if max_dimension is not None and (type(max_dimension) is not int or max_dimension < 0):
            return _error_reply("max_image_dimension debe ser un entero >= 0")
        payload.setdefault("max_elements", 120)
        include = payload.pop("image", True)
        payload["include_screenshot"] = bool(include)
        payload["tree_format"] = "markdown"
        if "since" in payload and payload["since"]:
            pass  # el driver lo entiende tal cual
        else:
            payload.pop("since", None)
    if name == "windows":
        # No filtrar en el driver: con pantallas duplicadas/extendidas `is_on_screen`
        # puede venir siempre en false. Devolvemos todas las layer 0 y marcamos el estado.
        payload.pop("all_spaces", None)
    if name in ("click", "type") and payload.get("element"):
        if not TOKEN_RE.match(str(payload["element"])):
            return {
                "content": [{"type": "text", "text":
                             "ERROR: `element` debe ser '<snapshot_id>:N', p.ej. s00000001:7"}],
                "isError": True,
            }
    if name == "click" and not payload.get("element"):
        if "x" not in payload or "y" not in payload:
            return {"content": [{"type": "text", "text":
                                 "ERROR: pasa `element` o `x`+`y`"}], "isError": True}
    if name == "open_app":
        name_arg = str(payload.get("name") or "").strip()
        if not name_arg or "/" in name_arg or name_arg.startswith("-"):
            return {"content": [{"type": "text", "text":
                                 "ERROR: nombre de app invalido"}], "isError": True}

    if "window_id" in payload and driver_tool in (
        "get_window_state", "click", "type_text", "press_key", "scroll", "bring_to_front", "drag"
    ) and not payload.get("pid"):
        pid = resolve_pid(int(payload["window_id"]))
        if pid is None:
            return {"content": [{"type": "text", "text":
                                 f"ERROR: no encuentro pid para window_id {payload['window_id']}"}],
                    "isError": True}
        payload["pid"] = pid

    # CuaDriver 0.88+ espera `element_token`; la API pública usa `element`.
    if payload.get("element"):
        payload["element_token"] = payload.pop("element")

    try:
        result = cua_call(driver_tool, payload)
    except Exception as exc:  # noqa: BLE001
        return {"content": [{"type": "text", "text": f"ERROR: {exc}"}], "isError": True}
    return as_content(name, result)


def _ensure_structured_error(reply):
    if (not isinstance(reply, dict) or not reply.get("isError")
            or isinstance(reply.get("structuredContent"), dict)):
        return reply
    message = "Driver error"
    for block in reply.get("content") or []:
        if (isinstance(block, dict) and block.get("type") == "text"
                and block.get("text")):
            message = block["text"]
            break
    out = dict(reply)
    out["structuredContent"] = {"error": message}
    return out


def handle(msg: dict) -> dict | None:
    method = msg.get("method")
    mid = msg.get("id")
    if method is None:
        return None  # notificacion
    if method == "initialize":
        params = msg.get("params") or {}
        requested = params.get("protocolVersion")
        protocol = (requested if requested in {"2024-11-05", PROTOCOL_FALLBACK}
                    else PROTOCOL_FALLBACK)
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": _ensure_structured_error(
                call_tool(params.get("name", ""), params.get("arguments") or {})),
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    return {
        "jsonrpc": "2.0",
        "id": mid,
        "error": {"code": -32601, "message": f"Metodo no soportado: {method}"},
    }


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle(msg)
        if reply is not None and msg.get("id") is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
