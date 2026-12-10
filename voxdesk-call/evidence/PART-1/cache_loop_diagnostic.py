"""Evidence-only instrumentation: same cache ping outcome, exception traceback disclosed locally."""
def pytest_configure(config):
    from app.core.cache import _RedisCache
    async def diagnosed_ping(self):
        try:
            return bool(await self._get().ping())
        except Exception:
            import traceback
            traceback.print_exc()
            return False
    _RedisCache.ping=diagnosed_ping
