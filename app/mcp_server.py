"""Standalone Stdio MCP Server for ClassCast Pro (works offline even when Teacher GUI is closed).

Usage in mcp_config.json (Antigravity / Claude Desktop / Cursor / Windsurf / etc.):
{
  "mcpServers": {
    "classcast-pro": {
      "command": "python",
      "args": ["<repo>/app/mcp_server.py"]
    }
  }
}
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Ensure app/ is on sys.path before importing common.*
_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from common.mcp_core import ClassCastMcpEngine


def run_stdio_server(data_dir: Path | None = None) -> None:
    """Line-delimited JSON-RPC 2.0 loop over stdin/stdout (MCP Stdio transport)."""
    # Force UTF-8 on Windows stdio so Chinese classroom content never corrupts!
    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        except Exception:
            pass

    engine = ClassCastMcpEngine(data_dir=data_dir)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except Exception as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        if isinstance(payload, list):
            responses = []
            for item in payload:
                resp = engine.handle_jsonrpc(item)
                if resp is not None:
                    responses.append(resp)
            if responses:
                sys.stdout.write(json.dumps(responses, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        else:
            resp = engine.handle_jsonrpc(payload)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    custom_dir = Path(os.environ["CLASSCAST_DATA_DIR"]) if os.environ.get("CLASSCAST_DATA_DIR") else None
    run_stdio_server(custom_dir)
