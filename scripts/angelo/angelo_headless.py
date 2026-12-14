# SPDX-FileCopyrightText: 2026 Hyperbond Studio Pte. Ltd.
# SPDX-License-Identifier: GPL-2.0-or-later
"""One of Angelo's own worker Blenders, started by ``angelo_agent.worker_process`` inside ``Angelo --background``
(``angelo_agent.worker_main``). Until 2.0.1 the MCP launcher also started a headless child here; that child is gone
(doc/angelo/external_mcp.rst, "What changed")."""

import sys
from pathlib import Path

fork_scripts = Path(__file__).resolve().parents[1]
fork_addons = fork_scripts / "addons_core"
fork_pkg = str(fork_addons / "angelo_agent")
sys.path.insert(0, str(fork_addons))
if "angelo_agent" in sys.modules:
    _pkg = sys.modules["angelo_agent"]
    if hasattr(_pkg, "__path__") and fork_pkg not in list(_pkg.__path__):
        _pkg.__path__.insert(0, fork_pkg)
    for _mod in ("angelo_agent.worker_main", "angelo_agent.worker_host",
                 "angelo_agent.worker_refusals", "angelo_agent.fork_mcp_pro"):
        sys.modules.pop(_mod, None)

arguments = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
if arguments[:1] != ["--worker"]:
    sys.exit("angelo_headless.py runs only Angelo's own worker Blenders (--worker)")
from angelo_agent.worker_main import main  # noqa: E402
main(arguments[1:])
