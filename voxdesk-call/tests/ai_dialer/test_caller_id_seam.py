import unittest
from app.ai_dialer.caller_id import CallerIdContact, CallerIdError, CallerIdNumber, DefaultCallerIdResolver, ResolverRegistry


class Validator:
    def validate(self, campaign):
        return None


class CallerIdSeamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.contact = CallerIdContact("tenant", "env", "campaign", "contact")
        self.registry = ResolverRegistry()

    async def test_default_and_override_modes(self):
        async def default(session, contact):
            return CallerIdNumber("default", contact.tenant_id, contact.environment_id, contact.campaign_id, True)
        async def alternate(session, contact):
            return CallerIdNumber("alternate", contact.tenant_id, contact.environment_id, contact.campaign_id, True)
        self.registry.register("default", DefaultCallerIdResolver(default), Validator())
        self.registry.register("local_presence", DefaultCallerIdResolver(alternate), Validator())
        self.assertEqual((await self.registry.choose("default", None, self.contact)).id, "default")
        self.assertEqual((await self.registry.choose("local_presence", None, self.contact)).id, "alternate")
        self.assertIsNone(self.registry.get_validator("default").validate(None))
        with self.assertRaises(ValueError):
            self.registry.register("default", DefaultCallerIdResolver(default), Validator())

    async def test_none_unavailable_and_scope_mismatch_fail_closed(self):
        async def missing(session, contact):
            return None
        self.registry.register("missing", DefaultCallerIdResolver(missing), Validator())
        with self.assertRaisesRegex(CallerIdError, "No number available"):
            await self.registry.choose("missing", None, self.contact)
        async def wrong(session, contact):
            return CallerIdNumber("other", "other-tenant", "env", "campaign", True)
        self.registry.register("wrong", DefaultCallerIdResolver(wrong), Validator())
        with self.assertRaises(CallerIdError) as exc:
            await self.registry.choose("wrong", None, self.contact)
        self.assertEqual(exc.exception.code, "CALLER_ID_SCOPE_MISMATCH")
        async def unavailable(session, contact):
            return CallerIdNumber("n", "tenant", "env", "campaign", False)
        self.registry.register("off", DefaultCallerIdResolver(unavailable), Validator())
        with self.assertRaises(CallerIdError):
            await self.registry.choose("off", None, self.contact)
        with self.assertRaises(CallerIdError):
            await self.registry.choose("unknown", None, self.contact)


if __name__ == "__main__":
    unittest.main()
