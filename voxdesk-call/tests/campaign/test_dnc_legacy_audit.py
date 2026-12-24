import unittest
import uuid
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.db.enterprise_models import DncEntry
from app.telephony.dnc_legacy_audit import audit_tenant


class LegacyAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_collisions_invalid_scope_and_limit(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        tenant, other = uuid.uuid4(), uuid.uuid4()
        try:
            async with engine.begin() as conn:
                await conn.run_sync(lambda c: DncEntry.__table__.create(c))
                await conn.execute(insert(DncEntry.__table__), [
                    dict(id=uuid.uuid4(), tenant_id=tenant, phone="+12025550123"),
                    dict(id=uuid.uuid4(), tenant_id=tenant, phone="(202) 555-0123"),
                    dict(id=uuid.uuid4(), tenant_id=tenant, phone="invalid"),
                    dict(id=uuid.uuid4(), tenant_id=other, phone="+12025550123"),
                ])
            async with async_sessionmaker(engine)() as session:
                result = await audit_tenant(session, tenant)
                self.assertEqual((result.rows, result.noncanonical, result.invalid_or_endpoint, result.collision_groups, result.colliding_rows), (3, 1, 1, 1, 2))
                self.assertFalse(result.cutover_authorized)
                self.assertNotIn("+12025550123", repr(result))
                with self.assertRaises(ValueError):
                    await audit_tenant(session, tenant, max_rows=2)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()
