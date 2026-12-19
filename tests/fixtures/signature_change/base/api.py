from agent import ask


async def chat(session, name, args):
    return await ask(session, name, args)
