import unittest
import uuid
import sqlalchemy as sa
from scripts.backfill_lead_phone_e164 import backfill_batch


class LeadBackfillTests(unittest.TestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite:///:memory:")
        metadata = sa.MetaData()
        self.leads = sa.Table("leads", metadata, sa.Column("id", sa.Uuid, primary_key=True),
                              sa.Column("tenant_id", sa.Uuid, nullable=False),
                              sa.Column("environment_id", sa.Uuid, nullable=False),
                              sa.Column("phone", sa.String), sa.Column("phone_e164", sa.String))
        metadata.create_all(self.engine)
        self.tenant, self.env, self.other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        self.one, self.two, self.three = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)
        with self.engine.begin() as conn:
            conn.execute(self.leads.insert(), [
                dict(id=self.one, tenant_id=self.tenant, environment_id=self.env, phone="good", phone_e164=None),
                dict(id=self.two, tenant_id=self.tenant, environment_id=self.env, phone="bad", phone_e164="stale"),
                dict(id=self.three, tenant_id=self.other, environment_id=self.env, phone="good", phone_e164=None),
            ])

    def tearDown(self):
        self.engine.dispose()

    @staticmethod
    def normalize(value):
        return "+12025550123" if value == "good" else None

    def test_dry_run_then_commit_and_resume_is_idempotent(self):
        with self.engine.begin() as conn:
            dry = backfill_batch(conn, tenant_id=self.tenant, environment_id=self.env, limit=1, normalizer=self.normalize)
            self.assertEqual((dry.scanned, dry.changed, dry.dry_run), (1, 1, True))
            self.assertIsNone(conn.execute(sa.select(self.leads.c.phone_e164).where(self.leads.c.id == self.one)).scalar_one())
            first = backfill_batch(conn, tenant_id=self.tenant, environment_id=self.env, limit=1, dry_run=False, normalizer=self.normalize)
            second = backfill_batch(conn, tenant_id=self.tenant, environment_id=self.env, after=uuid.UUID(first.last_id), dry_run=False, normalizer=self.normalize)
            self.assertEqual((second.scanned, second.changed, second.invalid), (1, 1, 1))
            again = backfill_batch(conn, tenant_id=self.tenant, environment_id=self.env, dry_run=False, normalizer=self.normalize)
            self.assertEqual((again.changed, again.invalid), (0, 1))
            result = dict(conn.execute(sa.select(self.leads.c.id, self.leads.c.phone_e164)).all())
            self.assertEqual(result[self.one], "+12025550123")
            self.assertIsNone(result[self.two])
            self.assertIsNone(result[self.three])

    def test_compare_and_set_detects_concurrent_change(self):
        with self.engine.begin() as conn:
            def changes_phone(value):
                if value == "good":
                    conn.execute(self.leads.update().where(self.leads.c.id == self.one).values(phone="new"))
                return self.normalize(value)
            report = backfill_batch(conn, tenant_id=self.tenant, environment_id=self.env, limit=1, dry_run=False, normalizer=changes_phone)
            self.assertEqual((report.changed, report.conflicts), (0, 1))
            self.assertIsNone(conn.execute(sa.select(self.leads.c.phone_e164).where(self.leads.c.id == self.one)).scalar_one())

    def test_limit_and_scope_validation(self):
        with self.engine.connect() as conn:
            for limit in (0, 5001, True):
                with self.assertRaises(ValueError):
                    backfill_batch(conn, tenant_id=self.tenant, environment_id=self.env, limit=limit)
            result = backfill_batch(conn, tenant_id=self.tenant, environment_id=self.other, normalizer=self.normalize)
            self.assertEqual(result.scanned, 0)


if __name__ == "__main__":
    unittest.main()
