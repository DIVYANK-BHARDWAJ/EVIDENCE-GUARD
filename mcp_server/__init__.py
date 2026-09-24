"""MCP server package exposing the video search system as agent-callable tools.

Mirrors NVIDIA's VSS blueprint, which exposes its search agent over the
Model Context Protocol (MCP). See :mod:`mcp_server.server` for the server
definition and :func:`mcp_server.server.build_server` for the factory.
"""

from mcp_server.server import build_server, run_search

__all__ = ["build_server", "run_search"]
