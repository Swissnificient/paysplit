from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.modules.splits.engine import calculate_allocations


def make_rule(rule_id, kind, value, priority=0, active=True):
    return SimpleNamespace(
        id=rule_id,
        kind=kind,
        value=value,
        priority=priority,
        active=active,
        destination_type="wallet",
        destination_id=f"wallet-{rule_id}",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def test_fixed_and_basis_point_allocations_use_integer_kobo():
    rules = [
        make_rule("fixed", "fixed", 250),
        make_rule("percent", "percentage", 3333, priority=1),
    ]
    result = calculate_allocations(10001, rules)
    assert [allocation.amount_kobo for allocation in result] == [250, 3333]
    assert sum(allocation.amount_kobo for allocation in result) == 3583


def test_percentage_rules_floor_fractional_kobo_and_reject_overspend():
    result = calculate_allocations(3, [make_rule("one-third", "percentage", 3333)])
    assert result == []

    with pytest.raises(ValueError, match="more than the available"):
        calculate_allocations(
            1000,
            [
                make_rule("fixed", "fixed", 700),
                make_rule("percent", "percentage", 4000),
            ],
        )
