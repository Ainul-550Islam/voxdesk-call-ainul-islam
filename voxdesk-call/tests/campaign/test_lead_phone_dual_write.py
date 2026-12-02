import unittest
import uuid
import sqlalchemy as sa
from sqlalchemy.orm import Session
from app.db.models import Lead


class LeadPhoneDualWriteTests(unittest.TestCase):
    def test_orm_insert_update_and_direct_sql_bypass(self):
        engine = sa.create_engine("sqlite:///:memory:")
        Lead.__table__.create(engine)
        tenant, env = uuid.uuid4(), uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE environments (id CHAR(32) PRIMARY KEY, tenant_id CHAR(32), status VARCHAR(32))"))
            conn.execute(sa.text("INSERT INTO environments(id, tenant_id, status) VALUES (:id,:tenant,'active')"),
                         {"id": env.hex, "tenant": tenant.hex})
        try:
            with Session(engine) as session:
                lead = Lead(tenant_id=tenant, environment_id=env, phone="(202) 555-0123")
                session.add(lead)
                session.flush()
                self.assertEqual(lead.phone_e164, "+12025550123")
                lead.phone = "+442079460958"
                session.flush()
                self.assertEqual(lead.phone_e164, "+442079460958")
                lead.phone = "invalid"
                session.flush()
                self.assertIsNone(lead.phone_e164)
                lead.phone = "+12025550123"
                session.flush()
                # Direct Core SQL bypasses ORM mapper hooks. This demonstrates
                # why indexed-only DNC is unsafe until all writers are covered.
                session.execute(sa.update(Lead.__table__).where(Lead.id == lead.id).values(phone="+12025550124"))
                row = session.execute(sa.select(Lead.__table__.c.phone, Lead.__table__.c.phone_e164)).one()
                self.assertEqual(tuple(row), ("+12025550124", "+12025550123"))
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
