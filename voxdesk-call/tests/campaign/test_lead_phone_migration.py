import importlib.util
from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa


class LeadPhoneMigrationTests(unittest.TestCase):
    def test_sqlite_upgrade_downgrade_and_revision(self):
        migration = Path(__file__).resolve().parents[2] / "alembic/versions/0096_lead_phone_e164.py"
        spec = importlib.util.spec_from_file_location("lead_phone_migration", migration)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.down_revision, "0092_postgres_model_alignment")
        engine = sa.create_engine("sqlite:///:memory:")
        try:
            with engine.begin() as connection:
                connection.execute(sa.text("CREATE TABLE leads (id INTEGER PRIMARY KEY, phone VARCHAR(32))"))
                with Operations.context(MigrationContext.configure(connection)):
                    module.upgrade()
                    columns = {c["name"]: c for c in sa.inspect(connection).get_columns("leads")}
                    self.assertTrue(columns["phone_e164"]["nullable"])
                    self.assertEqual(columns["phone_e164"]["type"].length, 32)
                    module.downgrade()
                self.assertNotIn("phone_e164", {c["name"] for c in sa.inspect(connection).get_columns("leads")})
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
