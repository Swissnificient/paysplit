from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Allocation:
    rule_id: str
    destination_type: str
    destination_id: str
    amount_kobo: int


def calculate_allocations(amount_kobo: int, rules: Iterable) -> list[Allocation]:
    if amount_kobo <= 0:
        raise ValueError("available amount must be positive")

    allocations = []
    total = 0
    for rule in sorted(
        rules, key=lambda item: (item.priority, item.created_at, item.id)
    ):
        if not rule.active:
            continue
        amount = (
            rule.value if rule.kind == "fixed" else amount_kobo * rule.value // 10000
        )
        if amount <= 0:
            continue
        total += amount
        if total > amount_kobo:
            raise ValueError(
                "active split rules allocate more than the available pay-in"
            )
        allocations.append(
            Allocation(
                rule_id=rule.id,
                destination_type=rule.destination_type,
                destination_id=rule.destination_id,
                amount_kobo=amount,
            )
        )
    return allocations
