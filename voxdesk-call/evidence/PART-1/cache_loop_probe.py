import asyncio
from app.core.cache import Cache
cache=Cache('redis://127.0.0.1:56379/0')
async def probe():
    try:
        print('PING=', bool(await cache._backend._get().ping()), flush=True)
    except Exception as exc:
        print('ERROR_TYPE=',type(exc).__name__,flush=True)
        print('CLOSED_LOOP_ERROR=', 'Event loop is closed' in str(exc),flush=True)
asyncio.run(probe())
asyncio.run(probe())
