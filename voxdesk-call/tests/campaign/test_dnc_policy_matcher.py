import unittest
from app.telephony.dnc_policy_matcher import PolicySnapshot, compile_policies


class PolicyMatcherTests(unittest.TestCase):
    def test_exact_normalization_prefix_and_agent_scope(self):
        policies = [PolicySnapshot("agent-a", {"blocked_numbers": ["(202) 555-0123"]}),
                    PolicySnapshot("agent-b", {"blocked_prefixes": ["+44"]}),
                    PolicySnapshot("", {"phones": ["invalid"]})]
        a = compile_policies(policies, agent_id="agent-a")
        self.assertTrue(a.matches("+12025550123"))
        self.assertTrue(a.matches("invalid"))
        self.assertFalse(a.matches("+442079460958"))
        self.assertTrue(compile_policies(policies, agent_id=None).matches("+442079460958"))
        self.assertNotIn("+12025550123", repr(a))

    def test_legacy_empty_prefix_and_precedence(self):
        self.assertTrue(compile_policies([PolicySnapshot(None, {"blocked_prefixes": ["  "]})], agent_id=None).matches("any"))
        matcher = compile_policies([PolicySnapshot(None, {"blocked_numbers": ["+12025550123"], "phones": ["+12025550124"]})], agent_id=None)
        self.assertFalse(matcher.matches("+12025550124"))


if __name__ == "__main__":
    unittest.main()
