import os
import unittest
import uuid
import sqlalchemy as sa
from scripts.create_lead_phone_index import create_or_inspect


class IndexInputTests(unittest.TestCase):
    def test_nonpostgres_and_unsafe_schema_rejected(self):
        engine = sa.create_engine("sqlite:///:memory:")
        try:
            with self.assertRaises(ValueError):
                create_or_inspect(engine, schema="public", create=True)
            with self.assertRaises(ValueError):
                create_or_inspect(engine, schema="public;DROP TABLE leads")
        finally:
            engine.dispose()


@unittest.skipUnless(os.getenv("VOXDESK_TEST_POSTGRES_URL"), "requires disposable PostgreSQL URL")
class PostgresConcurrentIndexTests(unittest.TestCase):
    def setUp(self):
        # alembic (env.py) needs the asyncpg URL; these synchronous checks need psycopg.
        self.engine = sa.create_engine(os.environ["VOXDESK_TEST_POSTGRES_URL"].replace("+asyncpg", "+psycopg", 1))
        self.schema = "voxdesk_test_" + uuid.uuid4().hex[:16]
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE SCHEMA "{self.schema}"')
            conn.exec_driver_sql(f'CREATE TABLE "{self.schema}".leads (id uuid PRIMARY KEY, tenant_id uuid, environment_id uuid, phone_e164 varchar(32))')

    def tearDown(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA "{self.schema}" CASCADE')
        self.engine.dispose()

    def test_concurrent_create_recheck_and_repeat(self):
        self.assertEqual(create_or_inspect(self.engine, schema=self.schema)["state"], "absent")
        result = create_or_inspect(self.engine, schema=self.schema, create=True)
        self.assertEqual(result["state"], "ready")
        self.assertFalse(result["cutover_authorized"])
        self.assertEqual(create_or_inspect(self.engine, schema=self.schema, create=True)["state"], "ready")

    def test_nondefault_operator_class_is_not_accepted(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE INDEX ix_leads_tenant_env_phone_e164 ON "{self.schema}".leads (tenant_id, environment_id, phone_e164 varchar_pattern_ops)')
        self.assertEqual(create_or_inspect(self.engine, schema=self.schema)["state"], "invalid_or_unexpected")
        with self.assertRaises(RuntimeError):
            create_or_inspect(self.engine, schema=self.schema, create=True)

    def test_wrong_existing_index_is_not_replaced(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE INDEX ix_leads_tenant_env_phone_e164 ON "{self.schema}".leads (tenant_id)')
        self.assertEqual(create_or_inspect(self.engine, schema=self.schema)["state"], "invalid_or_unexpected")
        with self.assertRaises(RuntimeError):
            create_or_inspect(self.engine, schema=self.schema, create=True)
        self.assertEqual(create_or_inspect(self.engine, schema=self.schema)["state"], "invalid_or_unexpected")


if __name__ == "__main__":
    unittest.main()
