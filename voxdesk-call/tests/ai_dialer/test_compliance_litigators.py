"""Offline local-list tests; no vendor service or persistent storage."""
from __future__ import annotations

import io
import unittest
import uuid

from app.ai_dialer.compliance.litigators import LocalLitigatorProvider, hash_csv, number_digest
from app.ai_dialer.compliance.provider import CheckContext, CheckStatus


class LitigatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_tenant_scoped_hash_and_exact_lookup(self) -> None:
        tenant, other = uuid.uuid4(), uuid.uuid4()
        key = b"test-only-key-material-32-bytes!"
        key += b"x" * max(0, 32 - len(key))
        phone = "+12025550123"
        digests = hash_csv(io.StringIO(f"phone\n{phone}\n"), tenant_id=tenant, key=key)
        self.assertNotIn(phone, str(digests))
        self.assertNotEqual(number_digest(tenant, phone, key), number_digest(other, phone, key))
        provider = LocalLitigatorProvider(tenant, key, digests, complete=True)
        self.assertEqual((await provider.check(phone, CheckContext(str(tenant), "env"))).status, CheckStatus.FAIL)
        self.assertEqual((await provider.check("+12025550124", CheckContext(str(tenant), "env"))).status, CheckStatus.PASS)
        self.assertEqual((await provider.check(phone, CheckContext(str(other), "env"))).status, CheckStatus.ERROR)

    async def test_incomplete_snapshot_fails_closed(self) -> None:
        tenant, key = uuid.uuid4(), b"x" * 32
        provider = LocalLitigatorProvider(tenant, key, frozenset(), complete=False)
        self.assertEqual((await provider.check("+12025550123", CheckContext(str(tenant), "env"))).status, CheckStatus.ERROR)

    def test_csv_invalid_row_or_limit_rejects_whole_input(self) -> None:
        tenant, key = uuid.uuid4(), b"x" * 32
        with self.assertRaises(ValueError):
            hash_csv(io.StringIO("phone\n+12025550123\ninvalid\n"), tenant_id=tenant, key=key)
        with self.assertRaises(ValueError):
            hash_csv(io.StringIO("phone\n+12025550123\n+12025550124\n"), tenant_id=tenant, key=key, max_rows=1)
        with self.assertRaises(ValueError):
            hash_csv(io.StringIO("phone,phone\n1,2\n"), tenant_id=tenant, key=key)
        with self.assertRaises(ValueError):
            number_digest(tenant, "+12025550123", b"short")


if __name__ == "__main__":
    unittest.main()
