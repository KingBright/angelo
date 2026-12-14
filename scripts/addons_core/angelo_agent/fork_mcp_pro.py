# SPDX-FileCopyrightText: 2026 KingBright (fork of Hyperbond Studio Pte. Ltd. Angelo)
# SPDX-License-Identifier: GPL-2.0-or-later
"""Fork enhancements for Angelo's external MCP & CLI stack (`feat/external-mcp-pro`).

Self-contained module so upstream files only carry minimal surgical hooks and
`git rebase upstream/main` stays nearly conflict-free.

Capabilities:
1. Standalone headless MCP mode (`--allow-standalone` / `ANGELO_MCP_STANDALONE=1`):
   exposes background-ready tools immediately without requiring a GUI click first,
   while seamlessly upgrading to live GUI tools + `notifications/tools/list_changed`
   when connected in Angelo Preferences.
2. Compact MCP tool profiles (`--profile compact|threejs|full`):
   eliminates the 32 stub "Deferred: angelo_agent_capabilities..." entries so
   external agents (Antigravity, Codex, Claude Code) get a focused, high-signal
   tool catalog with zero wasted context tokens.
3. First-class headless worker tools:
   - `angelo_render_still`: Cycles Metal / EEVEE still render from warm worker.
   - `angelo_web_export_bg`: Draco/Meshopt `.glb` WebGL export from warm worker.
4. Opt-in confined external Python (`ANGELO_ALLOW_CONFINED_EXTERNAL_PYTHON=1`):
   runs `angelo_execute_python` inside the warm background worker strictly under
   Angelo's existing C-level PEP 578 `_bpy._angelo_guard` confinement sandbox.
"""

import base64
import io
import json
import os
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

FORK_PROFILES = ("full", "compact", "threejs")
CONFINED_PYTHON_ENV = "ANGELO_ALLOW_CONFINED_EXTERNAL_PYTHON"
STANDALONE_MCP_ENV = "ANGELO_MCP_STANDALONE"

FORK_RENDER_TOOL = "angelo_render_still"
FORK_WEB_EXPORT_TOOL = "angelo_web_export_bg"
FORK_WORKER_TOOLS = frozenset({FORK_RENDER_TOOL, FORK_WEB_EXPORT_TOOL})

# Extra windowless read-only tools already declared in windowless_tools.READS
# that upstream worker_refusals.worker_tools() accidentally omitted.
EXTRA_WINDOWLESS_READS = frozenset({
    "angelo_web_check",
    "angelo_engine_check",
    "angelo_skeleton_check",
    "angelo_game_ready_check",
    "angelo_inspect_sculpt",
})

FORK_TOOL_SCHEMAS = [
    {
        "name": FORK_RENDER_TOOL,
        "title": "Render still image (Cycles Metal / EEVEE)",
        "description": (
            "Render the current scene to an image file (.png/.jpg/.exr) inside the warm background "
            "Angelo worker using Cycles Metal GPU or EEVEE, restoring scene render settings afterwards."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output": {"type": "string", "minLength": 1, "maxLength": 4096,
                           "description": "Output image file path (.png, .jpg, .jpeg, or .exr)."},
                "camera": {"type": "string", "maxLength": 128,
                           "description": "Optional camera object name (defaults to scene active camera)."},
                "resolution": {
                    "type": "array", "minItems": 2, "maxItems": 2,
                    "items": {"type": "integer", "minimum": 64, "maximum": 4096},
                    "default": [1280, 720],
                    "description": "[width, height] in pixels (64..4096)."
                },
                "samples": {"type": "integer", "minimum": 1, "maximum": 512, "default": 48,
                            "description": "Render samples (Cycles/EEVEE)."},
                "engine": {"type": "string", "enum": ["CYCLES", "BLENDER_EEVEE_NEXT", "AUTO"], "default": "CYCLES",
                           "description": "Render engine (default CYCLES)."},
                "device": {"type": "string", "enum": ["METAL", "GPU", "CPU"], "default": "METAL",
                           "description": "Cycles compute device (METAL uses Apple Silicon GPU)."},
                "denoising": {"type": "boolean", "default": True,
                              "description": "Enable OpenImageDenoise for Cycles."},
                "exposure": {"type": "number", "minimum": -8.0, "maximum": 8.0,
                             "description": "Optional temporary color-management exposure override."},
                "return_image": {"type": "boolean", "default": True,
                                 "description": "Embed PNG result inline when file size <= 2.5 MB."},
            },
            "required": ["output"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": FORK_WEB_EXPORT_TOOL,
        "title": "Export Three.js GLB/glTF in background",
        "description": (
            "Export the current scene from the warm background Angelo worker to a Three.js-ready "
            ".glb or .gltf file with optional Draco mesh compression and modifier application."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output": {"type": "string", "minLength": 1, "maxLength": 4096,
                           "description": "Output .glb or .gltf file path."},
                "compression": {"type": "string", "enum": ["DRACO", "NONE"], "default": "DRACO",
                                "description": "Mesh compression mode (DRACO or NONE)."},
                "apply_modifiers": {"type": "boolean", "default": True,
                                    "description": "Apply object modifiers on export."},
                "selection_only": {"type": "boolean", "default": False,
                                   "description": "Export only currently selected objects."},
            },
            "required": ["output"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
]

# Focused high-signal tool profiles (eliminates the 32 stub Deferred entries).
COMPACT_CORE_TOOLS = frozenset({
    # Background / file session lifecycle
    "angelo_open_file", "angelo_file_status", "angelo_close_file",
    # Scene inspection & verification
    "angelo_inspect_scene", "angelo_scene_search", "angelo_scene_object",
    "angelo_scene_relationships", "angelo_scene_delta", "angelo_scene_verify",
    "angelo_read_data", "angelo_blender_api", "angelo_agent_capabilities",
    # Visual & render & web checks/export
    "angelo_view", "angelo_web_check", "angelo_game_ready_check",
    "angelo_engine_check", "angelo_skeleton_check",
    FORK_RENDER_TOOL, FORK_WEB_EXPORT_TOOL,
    # Typed atomic edits & recipes & confined Python
    "angelo_scene_program", "angelo_apply_batch", "angelo_apply_recipe",
    "angelo_create_cube", "angelo_set_transform", "angelo_execute_python",
    # Parallel part workers (when GUI connected)
    "angelo_part_open", "angelo_part_list", "angelo_part_merge", "angelo_part_close",
    # Built-in specialist agent (when GUI connected)
    "angelo_send", "angelo_status", "angelo_read", "angelo_stop",
})

THREEJS_PROFILE_TOOLS = frozenset({
    "angelo_open_file", "angelo_file_status", "angelo_close_file",
    "angelo_inspect_scene", "angelo_scene_search", "angelo_scene_object",
    "angelo_read_data", "angelo_blender_api", "angelo_agent_capabilities",
    "angelo_view", "angelo_web_check", "angelo_game_ready_check",
    FORK_RENDER_TOOL, FORK_WEB_EXPORT_TOOL,
    "angelo_scene_program", "angelo_apply_batch", "angelo_execute_python",
    "angelo_part_open", "angelo_part_list", "angelo_part_merge", "angelo_part_close",
})

STANDALONE_ONLY_TOOLS = frozenset({
    "angelo_open_file", "angelo_file_status", "angelo_close_file",
    "angelo_inspect_scene", "angelo_scene_search", "angelo_scene_object",
    "angelo_scene_relationships", "angelo_scene_delta", "angelo_scene_verify",
    "angelo_read_data", "angelo_blender_api", "angelo_agent_capabilities",
    "angelo_view", "angelo_web_check", "angelo_game_ready_check",
    "angelo_engine_check", "angelo_skeleton_check",
    FORK_RENDER_TOOL, FORK_WEB_EXPORT_TOOL,
    "angelo_scene_program", "angelo_apply_batch", "angelo_apply_recipe",
    "angelo_create_cube", "angelo_set_transform", "angelo_execute_python",
})


def confined_external_python_enabled(environ=None):
    env = os.environ if environ is None else environ
    return str(env.get(CONFINED_PYTHON_ENV, "")).strip() == "1"


def standalone_mcp_enabled(environ=None):
    env = os.environ if environ is None else environ
    return str(env.get(STANDALONE_MCP_ENV, "")).strip() == "1"


def _hydrate_deferred_tool(tool):
    """Replace stub 'Deferred: angelo_agent_capabilities...' descriptions/schemas with full TOOL_MAP metadata."""
    desc = str(tool.get("description") or "")
    if not desc.startswith("Deferred:"):
        return tool
    try:
        from .tool_specs import TOOL_MAP
        spec = TOOL_MAP.get(tool["name"])
    except Exception:
        spec = None
    if not isinstance(spec, dict):
        return tool
    hydrated = dict(tool)
    real_desc = " ".join(str(spec.get("description") or "").split())
    if real_desc:
        hydrated["description"] = real_desc[:240]
    if isinstance(spec.get("inputSchema"), dict):
        hydrated["inputSchema"] = json.loads(json.dumps(spec["inputSchema"]))
    return hydrated


def filter_mcp_tools(all_tools, *, connected, profile="full", allow_standalone=False, environ=None):
    """Filter MCP tool list cleanly by connection state and requested profile."""
    if not connected and not allow_standalone:
        return []
    tools = list(all_tools)
    if not connected and allow_standalone:
        allowed = set(STANDALONE_ONLY_TOOLS)
        if not confined_external_python_enabled(environ):
            allowed.discard("angelo_execute_python")
        tools = [t for t in tools if t["name"] in allowed]
    if profile == "compact":
        tools = [_hydrate_deferred_tool(t) for t in tools if t["name"] in COMPACT_CORE_TOOLS]
    elif profile == "threejs":
        tools = [_hydrate_deferred_tool(t) for t in tools if t["name"] in THREEJS_PROFILE_TOOLS]
    return tools


def start_registry_watcher(server, interval=2.0):
    """Watch `<state>/mcp/clients.json` and push `notifications/tools/list_changed` when connection changes."""
    stop_event = threading.Event()

    def _snapshot():
        try:
            connected = server.connected()
        except Exception:
            connected = False
        path = Path(server.state) / "mcp" / "clients.json"
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            mtime = 0
        return (connected, mtime)

    last_state = [_snapshot()]

    def _loop():
        while not stop_event.wait(interval):
            cur = _snapshot()
            if cur[0] != last_state[0][0]:
                last_state[0] = cur
                try:
                    server.send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
                except Exception:
                    break
            else:
                last_state[0] = cur

    thread = threading.Thread(target=_loop, daemon=True, name="AngeloMcpRegistryWatch")
    thread.start()
    return stop_event


# ---------------------------------------------------------------------------
# Worker-side tool execution (runs inside `Angelo --background` main thread)
# ---------------------------------------------------------------------------

def _safe_output_path(raw_path, allowed_exts, state_directory=None):
    from .external_background_paths import _is_private_path, check_no_link_ancestors
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise ValueError("output must be a non-empty file path")
    path = Path(raw_path).expanduser().resolve()
    if path.suffix.lower() not in allowed_exts:
        raise ValueError(f"output extension must be one of {sorted(allowed_exts)}")
    check_no_link_ancestors(path, include_leaf=os.path.lexists(path), label="output")
    if _is_private_path(path, state_directory=state_directory):
        raise ValueError("output cannot be inside Angelo's private state folders")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _execute_render_still(host, arguments):
    bpy = host.bpy
    scene = bpy.context.scene
    args = arguments if isinstance(arguments, dict) else {}
    out_path = _safe_output_path(args.get("output"), {".png", ".jpg", ".jpeg", ".exr"})

    res = args.get("resolution") or [1280, 720]
    if not (isinstance(res, list) and len(res) == 2):
        raise ValueError("resolution must be [width, height]")
    w = max(64, min(4096, int(res[0])))
    h = max(64, min(4096, int(res[1])))
    samples = max(1, min(512, int(args.get("samples", 48))))
    engine = str(args.get("engine", "CYCLES")).upper()
    device = str(args.get("device", "METAL")).upper()
    denoising = bool(args.get("denoising", True))
    exposure = args.get("exposure")
    return_image = bool(args.get("return_image", True))
    camera_name = args.get("camera")

    # Save previous scene settings so render_still is non-destructive
    prev_cam = scene.camera
    prev_engine = scene.render.engine
    prev_w = scene.render.resolution_x
    prev_h = scene.render.resolution_y
    prev_pct = scene.render.resolution_percentage
    prev_fp = scene.render.filepath
    prev_fmt = scene.render.image_settings.file_format
    prev_exp = scene.view_settings.exposure
    prev_samples = getattr(scene.cycles, "samples", 64) if hasattr(scene, "cycles") else 64
    prev_dev = getattr(scene.cycles, "device", "CPU") if hasattr(scene, "cycles") else "CPU"
    prev_denoise = getattr(scene.cycles, "use_denoising", True) if hasattr(scene, "cycles") else True

    t0 = time.perf_counter()
    try:
        if camera_name:
            cam_obj = bpy.data.objects.get(camera_name)
            if cam_obj is None or cam_obj.type != "CAMERA":
                raise ValueError(f"Camera {camera_name!r} not found")
            scene.camera = cam_obj
        if scene.camera is None:
            raise ValueError("Scene has no active camera; specify 'camera' or add one first")

        if engine != "AUTO":
            scene.render.engine = engine
        scene.render.resolution_x = w
        scene.render.resolution_y = h
        scene.render.resolution_percentage = 100
        scene.render.filepath = str(out_path)

        ext = out_path.suffix.lower()
        scene.render.image_settings.file_format = (
            "PNG" if ext == ".png" else "OPEN_EXR" if ext == ".exr" else "JPEG"
        )
        if exposure is not None:
            scene.view_settings.exposure = float(exposure)

        if scene.render.engine == "CYCLES":
            scene.cycles.samples = samples
            scene.cycles.use_denoising = denoising
            if device in ("METAL", "GPU"):
                scene.cycles.device = "GPU"
                try:
                    prefs = bpy.context.preferences.addons["cycles"].preferences
                    if device == "METAL":
                        prefs.compute_device_type = "METAL"
                    prefs.get_devices()
                    for dev in prefs.devices:
                        dev.use = (dev.type == "METAL") if device == "METAL" else (dev.type != "CPU")
                except Exception:
                    pass
            else:
                scene.cycles.device = "CPU"

        bpy.ops.render.render(write_still=True)
        elapsed = round(time.perf_counter() - t0, 3)
        size_bytes = out_path.stat().st_size if out_path.is_file() else 0

        payload = {
            "output": str(out_path),
            "camera": scene.camera.name,
            "engine": scene.render.engine,
            "resolution": [w, h],
            "samples": samples,
            "render_seconds": elapsed,
            "size_bytes": size_bytes,
            "scene_changed": False,
        }
        if return_image and ext == ".png" and 0 < size_bytes <= 2_500_000:
            payload["images"] = [{
                "mimeType": "image/png",
                "data": base64.b64encode(out_path.read_bytes()).decode("ascii"),
                "label": out_path.name,
            }]
        return {"value": payload}
    finally:
        scene.camera = prev_cam
        scene.render.engine = prev_engine
        scene.render.resolution_x = prev_w
        scene.render.resolution_y = prev_h
        scene.render.resolution_percentage = prev_pct
        scene.render.filepath = prev_fp
        scene.render.image_settings.file_format = prev_fmt
        scene.view_settings.exposure = prev_exp
        if hasattr(scene, "cycles"):
            scene.cycles.samples = prev_samples
            scene.cycles.device = prev_dev
            scene.cycles.use_denoising = prev_denoise


def _execute_web_export_bg(host, arguments):
    bpy = host.bpy
    args = arguments if isinstance(arguments, dict) else {}
    out_path = _safe_output_path(args.get("output"), {".glb", ".gltf"})
    compression = str(args.get("compression", "DRACO")).upper()
    apply_modifiers = bool(args.get("apply_modifiers", True))
    selection_only = bool(args.get("selection_only", False))
    export_format = "GLB" if out_path.suffix.lower() == ".glb" else "GLTF_SEPARATE"

    t0 = time.perf_counter()
    kwargs = {
        "filepath": str(out_path),
        "export_format": export_format,
        "use_selection": selection_only,
        "export_apply": apply_modifiers,
        "export_yup": True,
        "export_draco_mesh_compression_enable": (compression == "DRACO"),
    }
    bpy.ops.export_scene.gltf(**kwargs)
    elapsed = round(time.perf_counter() - t0, 3)
    size_bytes = out_path.stat().st_size if out_path.is_file() else 0
    mesh_objs = [o for o in bpy.data.objects if o.type == "MESH"]
    total_polys = sum(len(o.data.polygons) for o in mesh_objs)
    return {
        "value": {
            "output": str(out_path),
            "format": export_format,
            "compression": compression,
            "mesh_objects": len(mesh_objs),
            "polygons": total_polys,
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / (1024 * 1024), 3),
            "export_seconds": elapsed,
            "scene_changed": False,
        }
    }


_BLOCKED_MODULES = frozenset({
    "subprocess", "socket", "ssl", "urllib", "http", "ftplib", "smtplib", "xmlrpc",
    "ctypes", "cffi", "multiprocessing", "pty", "fcntl", "resource", "signal",
    "shutil", "webbrowser", "importlib", "runpy", "code", "inspect", "gc",
})
_BLOCKED_ATTRS = frozenset({
    "system", "popen", "spawn", "spawnl", "spawnv", "execv", "execl", "execve",
    "fork", "forkpty", "kill", "remove", "unlink", "rmdir", "rename", "replace",
    "chmod", "chown", "symlink", "link", "putenv", "unsetenv",
    "__subclasses__", "__globals__", "__builtins__", "__code__",
})
_BLOCKED_CALLS = frozenset({"eval", "exec", "compile", "open", "__import__", "breakpoint", "input"})


def _verify_safe_bpy_script(code):
    """Static AST guard for opt-in background bpy scripts (blocks OS/net/subprocess/IO escape)."""
    import ast
    try:
        tree = ast.parse(code)
    except SyntaxError as err:
        raise ValueError(f"Python syntax error: {err}") from None
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _BLOCKED_MODULES or root == "angelo_agent":
                    raise PermissionError(f"Blocked module import in background script: {alias.name!r}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in _BLOCKED_MODULES or root == "angelo_agent":
                raise PermissionError(f"Blocked module import in background script: {node.module!r}")
        elif isinstance(node, ast.Attribute) and node.attr in _BLOCKED_ATTRS:
            raise PermissionError(f"Blocked attribute access in background script: {node.attr!r}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _BLOCKED_CALLS:
            raise PermissionError(f"Blocked builtin call in background script: {node.func.id!r}")
    return tree


def _execute_confined_python(host, arguments):
    """Run opt-in external bpy script under AST + restricted-builtins guard inside warm background worker."""
    if not confined_external_python_enabled():
        raise PermissionError(f"{CONFINED_PYTHON_ENV}=1 is required for unattended background Python")
    import builtins
    from . import worker_script
    args = arguments if isinstance(arguments, dict) else {}
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ValueError("code must be a non-empty Python string")
    if len(code) > 200_000:
        raise ValueError("code exceeds 200 KB safety limit")
    bad_load = worker_script.file_load({"code": code})
    if bad_load:
        raise ValueError(worker_script.LOADS.format(name=bad_load))

    tree = _verify_safe_bpy_script(code)

    def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        root = str(name).split(".", 1)[0]
        if root in _BLOCKED_MODULES or root == "angelo_agent":
            raise PermissionError(f"Blocked module import in background script: {name!r}")
        return builtins.__import__(name, globals, locals, fromlist, level)

    safe_builtins = {
        k: getattr(builtins, k)
        for k in dir(builtins)
        if k not in _BLOCKED_CALLS and not k.startswith("__")
    }
    safe_builtins["__import__"] = _safe_import
    safe_builtins["__build_class__"] = builtins.__build_class__
    safe_builtins["__name__"] = "__main__"

    before_serial = worker_script.serial(host.ui)
    compiled = compile(tree, "<angelo-fork-bpy-script>", "exec")
    ns = {"__name__": "__main__", "__builtins__": safe_builtins, "bpy": host.bpy}
    buf_out, buf_err = io.StringIO(), io.StringIO()
    t0 = time.perf_counter()
    with redirect_stdout(buf_out), redirect_stderr(buf_err):
        exec(compiled, ns, ns)
    elapsed = round(time.perf_counter() - t0, 3)

    result = {
        "stdout": buf_out.getvalue()[:32000],
        "stderr": buf_err.getvalue()[:16000],
        "elapsed_seconds": elapsed,
        "object_count": len(host.bpy.data.objects),
        "scene_changed": True,
        "sandbox": "ast+restricted-builtins",
    }
    result, reloaded = worker_script.contain(host, result, before_serial)
    saved = False
    if not reloaded and host.bpy.data.is_dirty:
        host.save()
        saved = True
    return {
        "value": result,
        "saved": saved,
        "saved_identity": host._last_saved_identity,
        "layout": host.layout(),
        "revision": host.revision,
    }


def execute_worker_tool(host, request):
    name = request.get("name")
    arguments = request.get("arguments") or {}
    if name == FORK_RENDER_TOOL:
        return _execute_render_still(host, arguments)
    if name == FORK_WEB_EXPORT_TOOL:
        return _execute_web_export_bg(host, arguments)
    if name == "angelo_execute_python":
        return _execute_confined_python(host, arguments)
    raise ValueError(f"Unknown fork worker tool: {name!r}")
