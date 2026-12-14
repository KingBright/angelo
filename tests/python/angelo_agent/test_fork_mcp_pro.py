# SPDX-FileCopyrightText: 2026 KingBright (fork of Hyperbond Studio Pte. Ltd. Angelo)
# SPDX-License-Identifier: GPL-2.0-or-later
"""Unit tests for `feat/external-mcp-pro` fork enhancements (no bpy required)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "addons_core"))

from angelo_agent import external_background, external_mcp, external_mcp_tools, fork_mcp_pro, worker_refusals


class ForkMcpProUnitTests(unittest.TestCase):
    def test_windowless_read_checks_restored(self):
        reads, _edits = worker_refusals.worker_tools()
        for expected in (
            "angelo_web_check",
            "angelo_engine_check",
            "angelo_skeleton_check",
            "angelo_game_ready_check",
            "angelo_inspect_sculpt",
        ):
            self.assertIn(expected, reads, f"{expected} should be allowed in worker reads")

    def test_fork_tools_registered_in_mcp_catalog(self):
        self.assertIn(fork_mcp_pro.FORK_RENDER_TOOL, external_mcp_tools.DIRECT_NAMES)
        self.assertIn(fork_mcp_pro.FORK_WEB_EXPORT_TOOL, external_mcp_tools.DIRECT_NAMES)
        reads, edits = external_background.background_tools({})
        self.assertIn(fork_mcp_pro.FORK_RENDER_TOOL, reads)
        self.assertIn(fork_mcp_pro.FORK_WEB_EXPORT_TOOL, reads)
        self.assertNotIn("angelo_execute_python", edits)

    def test_confined_python_opt_in_only(self):
        _reads, edits_off = external_background.background_tools({})
        self.assertNotIn("angelo_execute_python", edits_off)
        _reads, edits_on = external_background.background_tools({fork_mcp_pro.CONFINED_PYTHON_ENV: "1"})
        self.assertIn("angelo_execute_python", edits_on)

    def test_initialize_advertises_list_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            srv = external_mcp.Server("test-client", tmp, profile="compact", allow_standalone=True)
            init = srv.answer("initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "unit"}})
            self.assertTrue(init["capabilities"]["tools"]["listChanged"])

    def test_standalone_compact_profile_filters_deferred_stubs(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Default upstream mode (allow_standalone=False) returns 0 tools when disconnected
            srv_default = external_mcp.Server("test-client", tmp, profile="full", allow_standalone=False)
            self.assertEqual(srv_default.answer("tools/list", {})["tools"], [])

            # Standalone + compact exposes clean high-signal background tools with zero Deferred stubs
            srv_compact = external_mcp.Server("test-client", tmp, profile="compact", allow_standalone=True)
            tools = srv_compact.answer("tools/list", {})["tools"]
            names = {t["name"] for t in tools}
            self.assertIn("angelo_open_file", names)
            self.assertIn("angelo_inspect_scene", names)
            self.assertIn("angelo_web_check", names)
            self.assertIn(fork_mcp_pro.FORK_RENDER_TOOL, names)
            self.assertIn(fork_mcp_pro.FORK_WEB_EXPORT_TOOL, names)
            self.assertNotIn("angelo_send", names)  # GUI-only until connected
            # No stub Deferred tools in compact mode
            for t in tools:
                self.assertNotIn("Deferred: angelo_agent_capabilities", t.get("description", ""),
                                 f"Compact profile should not expose stub description for {t['name']}")


if __name__ == "__main__":
    unittest.main()
