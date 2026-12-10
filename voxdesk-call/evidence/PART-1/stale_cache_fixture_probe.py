"""Diagnostic test setup: reproduce a module singleton surviving its creating loop."""
import pytest
@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    if item.name != 'test_database_and_redis_faults_during_active_calls_and_readiness_probes':
        return
    import asyncio
    from app.core import cache as module
    module._cache = module.Cache(module.settings.redis_url)
    assert asyncio.run(module._cache.ping()), 'disposable Redis must initially be reachable'
