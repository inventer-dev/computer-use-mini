"""Compact observations and bounded, single-window MCP actions."""
import json
import re
import time

MAX_CHARS = 6000
POLL_MS = 50
DEFAULT_TIMEOUT_MS = 2000
MAX_TIMEOUT_MS = 10000
BATCH_MAX = 12
ALLOWED = {"click", "click_text", "type", "key", "scroll", "wait_for"}
FAST_NAMES = ("screen_fast", "wait_for", "execute_batch")
WINDOW_KEY = "window_id"
SCREEN_TOOL = "screen"


def mapping_has_error(value) -> bool:
    """Recognize present MCP/driver errors, including empty error objects."""
    if not isinstance(value, dict):
        return False
    if bool(value.get("isError")):
        return True
    return any(key in value and value[key] is not None
               for key in ("error", "refusal"))


def reply_has_error(reply) -> bool:
    """Recursively inspect MCP envelopes and structuredContent payloads."""
    if not isinstance(reply, dict):
        return True
    if mapping_has_error(reply):
        return True
    for key in ("structuredContent", "result"):
        nested = reply.get(key)
        if isinstance(nested, dict) and reply_has_error(nested):
            return True
    return False


def click_confirmed(reply) -> bool:
    """Require an explicit confirmed click, not merely a non-error envelope."""
    if reply_has_error(reply) or not isinstance(reply.get("content"), list):
        return False
    structured = reply.get("structuredContent")
    if not isinstance(structured, dict):
        return False
    result = structured.get("result")
    if isinstance(result, dict) and "effect" in result:
        return result["effect"] == "confirmed"
    return structured.get("status") == "clicked"


def register(tool, window_id, tools):
    tools.extend([
        tool(
            "screen_fast",
            "Fast screen read: compact text tree, no image.",
            dict({"window_id": window_id},
                 since={"type": "string",
                        "description": "incremental snapshot id"},
                 max_elements={"type": "integer"}),
            [WINDOW_KEY],
        ),
        tool(
            "wait_for",
            "Poll the screen until a literal substring appears.",
            dict({"window_id": window_id},
                 text={"type": "string",
                       "description": "literal substring to look for"},
                 timeout_ms={"type": "integer",
                             "description": "poll budget, 0..%d" % MAX_TIMEOUT_MS}),
            [WINDOW_KEY, "text"],
        ),
        tool(
            "execute_batch",
            "Prevalidate and run 1..%d steps on one window in order. Stop on failure without rollback. Omit window_id in steps." % BATCH_MAX,
            dict({"window_id": window_id},
                 steps={"type": "array",
                        "minItems": 1, "maxItems": BATCH_MAX,
                        "items": {"type": "object",
                                  "properties": {"name": {"type": "string", "enum": sorted(ALLOWED)},
                                                 "arguments": {"type": "object"}},
                                  "required": ["name", "arguments"]}},
                 native={"type": "boolean",
                         "description": "Usar run_steps del driver cuando esté disponible (default false)"}),
            [WINDOW_KEY, "steps"],
        ),
    ])
    return tools


def _out(body, error=False):
    reply = {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}],
             "structuredContent": body}
    if error:
        reply["isError"] = True
    return reply


def _err(message):
    return _out({"error": message}, True)


def dispatch(name, args, call_tool, tools, native_call=None):
    if not isinstance(args, dict) or type(args.get("window_id")) is not int:
        return _err("integer window_id required")
    if name == "screen_fast":
        return screen_fast(args.get(WINDOW_KEY),
                           args.get("since"),
                           args.get("max_elements"),
                           call_tool)
    if name == "wait_for":
        return wait_for(args.get(WINDOW_KEY),
                        args.get("text"),
                        args.get("timeout_ms"),
                        call_tool)
    if name == "execute_batch":
        if "native" in args and type(args["native"]) is not bool:
            return _err("native must be boolean")
        if args.get("native"):
            if native_call is None:
                return _err("native executor unavailable")
            return native_call(args)
        return execute_batch(args.get(WINDOW_KEY),
                             args.get("steps"),
                             call_tool,
                             tools)
    # Fast names must never be forwarded through call_tool (recursion guard).
    return _err("unknown fast tool: %r" % (name,))


def screen_fast(window_id, since=None, max_elements=None, call_tool=None):
    if call_tool is None:
        raise ValueError("screen_fast requires call_tool")
    if since is not None and not isinstance(since, str):
        return _err("since must be a string")
    if max_elements is not None and (type(max_elements) is not int or max_elements < 1):
        return _err("max_elements must be positive")

    args = {WINDOW_KEY: window_id, "image": False}
    if since:
        args["since"] = since
    if max_elements is not None:
        args["max_elements"] = max_elements

    res = call_tool(SCREEN_TOOL, args)          # underlying tool, not recursive
    if reply_has_error(res):
        return res
    state = res["structuredContent"]
    tree = state.get("tree")
    if tree is None:
        tree = json.dumps(state.get("result", {}), ensure_ascii=False)
    compact = "\n".join(line.strip() for line in tree.splitlines() if line.strip())
    return _out({"snapshot_id": state.get("snapshot_id"),
                 "truncated": bool(state.get("truncated") or len(compact) > MAX_CHARS),
                 "tree": compact[:MAX_CHARS]})


def _full_screen_tree(res: dict) -> str:
    """Extract the uncapped tree from screen's text block for internal searches."""
    state = res.get("structuredContent") or {}
    for block in res.get("content") or []:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        text = block.get("text") or ""
        if text.startswith("snapshot_id:"):
            _, separator, tree = text.partition("\n")
            if separator and tree:
                return tree
    return state.get("tree") or ""


def wait_for(window_id, text, timeout_ms=None, call_tool=None):
    if not isinstance(text, str) or not text.strip():
        return _err("nonempty text required")
    timeout = DEFAULT_TIMEOUT_MS if timeout_ms is None else timeout_ms
    if type(timeout) is not int or not 0 <= timeout <= MAX_TIMEOUT_MS:
        return _err("timeout_ms must be 0..10000")
    deadline = time.monotonic() + timeout / 1000
    while True:
        res = call_tool("screen", {"window_id": window_id, "image": False})
        if reply_has_error(res):
            return res
        state = res.get("structuredContent") or {}
        # screen's structured tree is capped for token economy, while its text
        # block contains the complete tree. Search both for mocked/old callers.
        if (text in _full_screen_tree(res)
                or text in (state.get("tree") or "")):
            return _out({"found": True, "snapshot_id": state.get("snapshot_id")})
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(remaining, POLL_MS / 1000))
        if time.monotonic() >= deadline:
            break
    return _out({"found": False, "error": "timeout"}, True)


def valid_step(step, catalog):
    if not isinstance(step, dict) or set(step) != {"name", "arguments"}:
        return False
    name, args = step["name"], step["arguments"]
    if not isinstance(name, str) or name not in ALLOWED or not isinstance(args, dict):
        return False
    schema = catalog[name]
    props = schema["properties"]
    if "window_id" in args or set(args) - props.keys():
        return False
    if set(schema["required"]) - {"window_id"} - args.keys():
        return False
    types = {"integer": (int,), "number": (int, float), "boolean": (bool,),
             "string": (str,), "array": (list,), "object": (dict,)}
    for key, value in args.items():
        spec = props[key]
        expected = types.get(spec["type"])
        if expected is None or type(value) not in expected:
            return False
        if "enum" in spec and value not in spec["enum"]:
            return False
    if "element" in args and not re.fullmatch(r"s[0-9a-f]{8}:\d+", args["element"]):
        return False
    if name == "click":
        return set(args) & {"element", "x", "y"} in ({"element"}, {"x", "y"})
    if name in ("wait_for", "click_text") and not args["text"].strip():
        return False
    return (0 <= args.get("timeout_ms", 0) <= MAX_TIMEOUT_MS
            and all(isinstance(m, str) for m in args.get("modifiers", [])))


def execute_batch(window_id, steps, call_tool, tools):
    if not isinstance(steps, list) or not 1 <= len(steps) <= BATCH_MAX:
        return _err("expected 1..12 steps")
    catalog = {t["name"]: t["inputSchema"] for t in tools}
    for i, step in enumerate(steps):
        if not valid_step(step, catalog):
            return _out({"error": "invalid step", "index": i, "completed": 0}, True)
    for i, step in enumerate(steps):
        try:
            reply = call_tool(step["name"], dict(step["arguments"], window_id=window_id))
        except Exception:
            return _out({"error": "execution error", "index": i, "completed": i}, True)
        if (reply_has_error(reply)
                or (step["name"] == "click" and not click_confirmed(reply))):
            return _out({"error": "step failed", "index": i, "completed": i}, True)
    return _out({"completed": len(steps)})
