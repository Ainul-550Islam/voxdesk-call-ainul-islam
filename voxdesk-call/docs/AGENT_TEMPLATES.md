# Agent starter template catalog

The application reads the template IDs and metadata from `app/agent_templates/catalog.py` and the YAML files in `app/agent_templates/templates/`. The authoritative current list is `REQUIRED_TEMPLATE_IDS`; the gallery gets its list and count from the API rather than a hard-coded number.

The catalog contains these starter IDs:

- `receptionist`
- `appointment_setter`
- `lead_qualification`
- `customer_support`
- `debt_collection`
- `survey_nps`
- `dispatch`
- `healthcare_intake_screening`
- `insurance_quote_qualification`
- `restaurant_ordering_reservations`
- `travel_hospitality_concierge`
- `retail_order_status_returns`
- `real_estate_lead_followup`
- `after_hours_answering_service`
- `ivr_replacement_router`

## Important: drafts, not operational controls

The eight newly introduced templates are **conversational scaffolds**. Their flows consist of a single conversation node and do not enforce conditional emergency handling, identity verification, consent, opt-out, caller routing, tool use, bookings or confirmation. Instructions in prompts can fail. Human escalation, safety mechanisms, a consent/DNC gate, logging controls, language support and all integrations must be independently configured and tested. A schema field does not ensure data was collected or an action succeeded.

Any tools listed by a new template are explicitly marked `SAMPLE ONLY`: descriptions do not register an executor or provide an endpoint. The sample flows do not call them. Never treat them as connected. Replace with tenant-owned, authorized integrations only after access-control and execution testing.

The `simulation_cases` in the new files are scenario **definitions**, not evidence of executed simulations. They point to the conversation node and do not verify that the model makes the desired safety decisions. Static loader validation establishes basic graph and metadata structure only. Before enabling a template, run appropriate fake-model and adversarial tests as well as real integration tests and review with domain experts and counsel.

For healthcare, do not use these samples to diagnose, provide medical advice, or handle emergencies without a separately designed and validated escalation system. Consider recording consent, data minimization and PHI retention, as well as any necessary BAAs. For outbound use, independently enforce applicable consent, opt-out and calling-hour rules. None of these notes constitutes legal advice or a compliance certification.

Instantiation creates a draft under the existing route behavior. Deployment, privacy and regulatory obligations remain with the operator. Existing templates also require their own review; adding the new draft data does not certify the old catalog.
