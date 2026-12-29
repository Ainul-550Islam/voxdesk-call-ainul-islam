"""Provider adapters. Registered in `app.integrations.crm.registry`."""
from app.integrations.crm.providers.activecampaign import ActiveCampaignProvider
from app.integrations.crm.providers.ghl import GoHighLevelProvider
from app.integrations.crm.providers.hubspot import HubSpotProvider
from app.integrations.crm.providers.jobber import JobberProvider
from app.integrations.crm.providers.salesforce import SalesforceProvider
from app.integrations.crm.providers.webhook import WebhookProvider

__all__ = [
    "ActiveCampaignProvider",
    "GoHighLevelProvider",
    "HubSpotProvider",
    "JobberProvider",
    "SalesforceProvider",
    "WebhookProvider",
]
