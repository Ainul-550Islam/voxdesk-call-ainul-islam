import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.telephony.dnc import DncVerdict
from app.telephony.dnc_lead_screen import LeadScreenError, screen_leads


class LeadScreenFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_bad_results_and_provider_error_never_return_a_partial_map(self):
        tenant, env = uuid.uuid4(), uuid.uuid4()
        lead = SimpleNamespace(id=uuid.uuid4(), tenant_id=tenant, environment_id=env, phone="+12025550123")
        malformed = [None, {}, {lead.phone: None}, {lead.phone: DncVerdict(False, "reason", lead.phone)},
                     {lead.phone: DncVerdict(False, None, "+12025550000")},
                     {lead.phone: DncVerdict(True, "", lead.phone)},
                     {lead.phone: DncVerdict(False, None, lead.phone), "extra": None}]
        for response in malformed:
            with patch("app.telephony.dnc.evaluate_dnc_many", new=AsyncMock(return_value=response)):
                with self.assertRaises(LeadScreenError):
                    await screen_leads(None, tenant_id=tenant, environment_id=env, leads=[lead])
        with patch("app.telephony.dnc.evaluate_dnc_many", new=AsyncMock(side_effect=RuntimeError("unavailable"))):
            with self.assertRaises(RuntimeError):
                await screen_leads(None, tenant_id=tenant, environment_id=env, leads=[lead])

    async def test_failure_on_later_page_does_not_return_first_page(self):
        tenant, env = uuid.uuid4(), uuid.uuid4()
        leads = [SimpleNamespace(id=uuid.uuid4(), tenant_id=tenant, environment_id=env, phone=f"+1202555012{i}") for i in (1, 2)]
        with patch("app.telephony.dnc.evaluate_dnc_many", new=AsyncMock(side_effect=[
            {leads[0].phone: DncVerdict(False, None, leads[0].phone)}, RuntimeError("failed")
        ])):
            with self.assertRaises(RuntimeError):
                await screen_leads(None, tenant_id=tenant, environment_id=env, leads=leads, page_size=1)
