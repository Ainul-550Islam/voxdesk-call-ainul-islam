import unittest
import uuid
import sqlalchemy as sa
from scripts.check_lead_phone_cutover import audit_batch


class LeadPhoneCutoverTests(unittest.TestCase):
    def test_clean_or_dirty_page_never_authorizes_cutover(self):
        engine = sa.create_engine("sqlite:///:memory:")
        tenant, env = uuid.uuid4(), uuid.uuid4()
        metadata = sa.MetaData()
        leads = sa.Table("leads", metadata, sa.Column("id", sa.Uuid, primary_key=True),
                         sa.Column("tenant_id", sa.Uuid), sa.Column("environment_id", sa.Uuid),
                         sa.Column("phone", sa.String), sa.Column("phone_e164", sa.String))
        metadata.create_all(engine)
        try:
            with engine.begin() as conn:
                conn.execute(leads.insert(), dict(id=uuid.uuid4(), tenant_id=tenant, environment_id=env,
                                                   phone="2025550123", phone_e164="+12025550123"))
                result = audit_batch(conn, tenant_id=tenant, environment_id=env)
                self.assertEqual(result["batch"]["changed"], 0)
                self.assertFalse(result["cutover_authorized"])
                conn.execute(leads.update().values(phone_e164=None))
                result = audit_batch(conn, tenant_id=tenant, environment_id=env)
                self.assertEqual(result["batch"]["changed"], 1)
                self.assertFalse(result["cutover_authorized"])
                self.assertIsNone(conn.execute(sa.select(leads.c.phone_e164)).scalar_one())
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
