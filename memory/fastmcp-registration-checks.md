---
gist: "Read when: writing or debugging a test that verifies MCP tool registration."
---

# MCP registration checks

- 2026-12-30 - With MCP SDK 2.x, `MetadataMCP` extends `MCPServer`. In
  [the contract test](../tests/test_tool_contract.py), iterate over
  `await server.mcp.list_tools()` and use `tool.input_schema`. In
  [the stdio smoke test](../tests/smoke_stdio.py), iterate over
  `(await session.list_tools()).tools`. Keep both checks. The second
  starts the server through the client transport.

## Earlier FastMCP behavior

- 2026-09-20 - Registration checks must call `await mcp.list_tools()`; `mcp.get_tools()` raises `AttributeError`.
