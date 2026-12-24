"""Exhaustive finite-domain tests for the isolated AI Dialer state graph."""
from __future__ import annotations

import unittest

from app.ai_dialer.stages import (
    ALLOWED_TRANSITIONS,
    CAMPAIGN_TRANSITIONS,
    CONTACT_TRANSITIONS,
    CampaignStatus,
    ContactStage,
    InvalidTransition,
    transition,
)


class StateTransitionTests(unittest.TestCase):
    def test_campaign_graph_matches_reviewed_edges(self) -> None:
        expected = {
            CampaignStatus.DRAFT: {CampaignStatus.LAUNCHING},
            CampaignStatus.LAUNCHING: {
                CampaignStatus.SCHEDULED, CampaignStatus.RUNNING, CampaignStatus.STOPPED,
            },
            CampaignStatus.SCHEDULED: {
                CampaignStatus.RUNNING, CampaignStatus.PAUSED, CampaignStatus.STOPPED,
            },
            CampaignStatus.RUNNING: {
                CampaignStatus.PAUSED, CampaignStatus.STOPPED, CampaignStatus.COMPLETED,
            },
            CampaignStatus.PAUSED: {
                CampaignStatus.RUNNING, CampaignStatus.STOPPED, CampaignStatus.COMPLETED,
            },
            CampaignStatus.STOPPED: set(),
            CampaignStatus.COMPLETED: set(),
        }
        self.assertEqual(dict(CAMPAIGN_TRANSITIONS), expected)
        self._assert_all_pairs(CampaignStatus, expected)

    def test_contact_graph_matches_reviewed_edges(self) -> None:
        expected = {
            ContactStage.VALIDATING: {
                ContactStage.ENROLLED, ContactStage.ENROLL_FAILED,
                ContactStage.STOPPED, ContactStage.FAILED,
            },
            ContactStage.ENROLLED: {
                ContactStage.IN_PROGRESS, ContactStage.STOPPED, ContactStage.FAILED,
            },
            ContactStage.IN_PROGRESS: {
                ContactStage.ENROLLED, ContactStage.COMPLETED,
                ContactStage.STOPPED, ContactStage.FAILED,
            },
            ContactStage.COMPLETED: set(),
            ContactStage.ENROLL_FAILED: set(),
            ContactStage.STOPPED: set(),
            ContactStage.FAILED: set(),
        }
        self.assertEqual(dict(CONTACT_TRANSITIONS), expected)
        self._assert_all_pairs(ContactStage, expected)

    def _assert_all_pairs(self, domain, expected) -> None:
        for current in domain:
            for target in domain:
                with self.subTest(domain=domain.__name__, current=current, target=target):
                    if target in expected[current]:
                        self.assertIs(transition(current, target), target)
                    else:
                        with self.assertRaises(InvalidTransition):
                            transition(current, target)

    def test_terminal_states_have_no_outgoing_transitions(self) -> None:
        for state in (CampaignStatus.STOPPED, CampaignStatus.COMPLETED):
            self.assertEqual(CAMPAIGN_TRANSITIONS[state], frozenset())
        for state in (
            ContactStage.COMPLETED, ContactStage.ENROLL_FAILED,
            ContactStage.STOPPED, ContactStage.FAILED,
        ):
            self.assertEqual(CONTACT_TRANSITIONS[state], frozenset())

    def test_cross_domain_states_and_raw_strings_are_rejected(self) -> None:
        # str-based enum values compare equal across types; type checks must
        # prevent that equality from accidentally authorizing a transition.
        self.assertEqual(CampaignStatus.STOPPED, ContactStage.STOPPED)
        for source, target in (
            (CampaignStatus.RUNNING, ContactStage.STOPPED),
            (ContactStage.IN_PROGRESS, CampaignStatus.COMPLETED),
            ("running", CampaignStatus.PAUSED),
            (CampaignStatus.RUNNING, "paused"),
            (None, None),
        ):
            with self.subTest(source=source, target=target):
                with self.assertRaises(InvalidTransition):
                    transition(source, target)

    def test_transition_tables_cannot_be_mutated(self) -> None:
        with self.assertRaises(TypeError):
            CAMPAIGN_TRANSITIONS[CampaignStatus.DRAFT] = frozenset()
        with self.assertRaises(TypeError):
            CONTACT_TRANSITIONS[ContactStage.ENROLLED] = frozenset()
        with self.assertRaises(TypeError):
            ALLOWED_TRANSITIONS[CampaignStatus] = {}
        with self.assertRaises(AttributeError):
            CAMPAIGN_TRANSITIONS[CampaignStatus.DRAFT].add(CampaignStatus.STOPPED)

    def test_representative_paths(self) -> None:
        campaign = CampaignStatus.DRAFT
        for next_state in (
            CampaignStatus.LAUNCHING, CampaignStatus.SCHEDULED,
            CampaignStatus.RUNNING, CampaignStatus.PAUSED,
            CampaignStatus.RUNNING, CampaignStatus.COMPLETED,
        ):
            campaign = transition(campaign, next_state)
        self.assertIs(campaign, CampaignStatus.COMPLETED)
        contact = ContactStage.VALIDATING
        for next_state in (
            ContactStage.ENROLLED, ContactStage.IN_PROGRESS,
            ContactStage.ENROLLED, ContactStage.IN_PROGRESS, ContactStage.COMPLETED,
        ):
            contact = transition(contact, next_state)
        self.assertIs(contact, ContactStage.COMPLETED)


if __name__ == "__main__":
    unittest.main()
