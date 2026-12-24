"""Synthetic matrix fixtures; never use real caller information in tests."""
from bench.matrix_plan import build_plan


def scenarios(n=2):
    return [{'id': f'case_{i}', 'vertical': 'ecommerce_support',
             'persona': f'synthetic customer {i}', 'goal': 'Check order status',
             'context_variables': {'order_id': f'fake-order-{i}'},
             'expected_tool_calls': [], 'pass_criteria': ['Provide order status']}
            for i in range(n)]


def plan_for(items=None, seeds=None, budget=2, units=1, fingerprint='a' * 64):
    return build_plan(items if items is not None else scenarios(),
                      seeds if seeds is not None else [1], budget_units=budget,
                      units_per_case=units, max_turns=2, noisy_error_rate=0.0,
                      engine_fingerprint=fingerprint)
