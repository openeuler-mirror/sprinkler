"""Minimal MCP stdio server exposing registered sprinkler features as tools."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys

from sprinkler.mcp.adapter import call_feature_tool, tool_definitions
from sprinkler.mcp.schemas import FEATURE_GROUPS

SERVER_NAME = "sprinkler"
SERVER_VERSION = "1.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]


def _result(message_id, result):
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _error(message_id, code, message):
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}


class SprinklerMCP:
    def __init__(self, group=None):
        if group is not None and group not in FEATURE_GROUPS:
            raise ValueError(f"unknown MCP group: {group}")
        self.group = group
        self.feature_names = frozenset(FEATURE_GROUPS[group]) if group else None

    def handle(self, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(message.get("id") if isinstance(message, dict) else None,
                          -32600, "invalid request")
        method = message.get("method")
        message_id = message.get("id")
        is_notification = "id" not in message
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            params = message.get("params") or {}
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            protocol = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            return _result(message_id, {
                "protocolVersion": protocol,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": self.group or SERVER_NAME, "version": SERVER_VERSION},
            })
        if method == "ping":
            return _result(message_id, {})
        if method == "tools/list":
            return _result(message_id, {"tools": tool_definitions(self.feature_names)})
        if method == "tools/call":
            params = message.get("params") or {}
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return _error(message_id, -32602, "tools/call requires a string name")
            if self.feature_names is not None and params["name"] not in self.feature_names:
                return _error(message_id, -32602, f"unknown tool: {params['name']}")
            with contextlib.redirect_stdout(sys.stderr):
                payload = call_feature_tool(params["name"], params.get("arguments"))
            text = json.dumps(payload, ensure_ascii=False)
            return _result(message_id, {
                "content": [{"type": "text", "text": text}],
                "structuredContent": payload,
                "isError": not bool(payload.get("ok")),
            })
        if is_notification:
            return None
        return _error(message_id, -32601, f"method not found: {method}")


def _write(outstream, message):
    payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        outstream.write(payload)
    except UnicodeEncodeError:
        buffer = getattr(outstream, "buffer", None)
        if buffer is None:
            raise
        outstream.flush()
        buffer.write(payload.encode("utf-8"))
        buffer.flush()
        return
    outstream.flush()


def serve_stdio(instream=None, outstream=None, group=None):
    instream = instream if instream is not None else sys.stdin
    outstream = outstream if outstream is not None else sys.stdout
    server = SprinklerMCP(group)
    for raw in instream:
        line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            _write(outstream, _error(None, -32700, f"parse error: {exc}"))
            continue
        try:
            response = server.handle(message)
        except Exception as exc:
            message_id = message.get("id") if isinstance(message, dict) else None
            response = _error(message_id, -32603, f"internal error: {exc}")
        if response is not None:
            _write(outstream, response)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sprinkler MCP stdio server")
    parser.add_argument("--group", choices=tuple(FEATURE_GROUPS),
                        help="只暴露该中文分组下的工具；不传则暴露全部工具")
    args = parser.parse_args(argv)
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except Exception:
                pass
    serve_stdio(group=args.group)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
