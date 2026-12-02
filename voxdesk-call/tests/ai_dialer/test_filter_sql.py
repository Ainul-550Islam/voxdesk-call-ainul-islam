import unittest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, select
from app.ai_dialer.filter_sql import compile_prefilter
from app.ai_dialer.filters import FilterTerm, matches_contact


class FilterSqlTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        self.table = Table("leads", MetaData(), Column("id", Integer, primary_key=True),
                           Column("tenant", String), Column("score", Integer), Column("name", String))
        self.table.metadata.create_all(self.engine)
        with self.engine.begin() as db:
            db.execute(self.table.insert(), [{"id": 1, "tenant": "a", "score": 9, "name": "YES"},
                                             {"id": 2, "tenant": "a", "score": 2, "name": "yes"},
                                             {"id": 3, "tenant": "b", "score": 20, "name": "yes"},
                                             {"id": 4, "tenant": "a", "score": None, "name": "yes"}])
        self.allowed = frozenset({"score", "name", "custom.city"})

    def tearDown(self):
        self.engine.dispose()

    def test_sql_is_only_a_prefilter_and_tenant_scope_remains_explicit(self):
        terms = (FilterTerm("score", ">", 3), FilterTerm("name", "=", "yes"))
        compiled = compile_prefilter(terms, allowed_fields=self.allowed, columns={"score": self.table.c.score, "name": self.table.c.name})
        self.assertEqual((compiled.compiled_terms, compiled.total_terms), (1, 2))
        statement = select(self.table).where(self.table.c.tenant == "a", compiled.predicate)
        with self.engine.connect() as db:
            rows = [dict(row._mapping) for row in db.execute(statement)]
        self.assertEqual([row["id"] for row in rows if matches_contact(terms, row, allowed_fields=self.allowed)], [1])
        self.assertNotIn("9", str(statement))

    def test_integer_prefilter_never_drops_python_matches_on_fixture(self):
        with self.engine.connect() as db:
            all_rows = [dict(row._mapping) for row in db.execute(select(self.table))]
            for operator in (">", "≥", "<", "≤", "exists", "not_exists", "=", "≠"):
                for value in (-1, 0, 2, 9, 20, 21):
                    terms = (FilterTerm("score", operator, value),)
                    compiled = compile_prefilter(terms, allowed_fields=self.allowed, columns={"score": self.table.c.score})
                    sql_ids = set(db.execute(select(self.table.c.id).where(compiled.predicate)).scalars())
                    python_ids = {row["id"] for row in all_rows if matches_contact(terms, row, allowed_fields=self.allowed)}
                    self.assertLessEqual(python_ids, sql_ids, (operator, value))

    def test_null_custom_unsafe_and_invalid_mapping(self):
        for term, expected in ((FilterTerm("score", "exists"), [1, 2, 3]), (FilterTerm("score", "not_exists"), [4])):
            compiled = compile_prefilter((term,), allowed_fields=self.allowed, columns={"score": self.table.c.score})
            with self.engine.connect() as db:
                ids = list(db.execute(select(self.table.c.id).where(compiled.predicate)).scalars())
            self.assertEqual(ids, expected)
        result = compile_prefilter((FilterTerm("custom.city", "=", "Dhaka"),), allowed_fields=self.allowed, columns={})
        self.assertEqual(result.compiled_terms, 0)
        with self.assertRaises(ValueError):
            compile_prefilter((), allowed_fields=self.allowed, columns={"not_allowed": self.table.c.score})
        with self.assertRaises(ValueError):
            compile_prefilter((), allowed_fields=self.allowed, columns={"name": "name;drop"})


if __name__ == "__main__":
    unittest.main()
