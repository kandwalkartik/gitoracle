from bridge import call_mcp_tool


async def ask(session, name, args):
    return await call_mcp_tool(session, name, args)
