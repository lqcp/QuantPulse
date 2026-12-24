"""BNB fee hedge policy for the account-scoped strategy slot.

The host supplies public market data and reconciled position values. These
functions are side-effect free and have no account or execution capability.
"""
from dataclasses import dataclass
from decimal import Decimal

from .hedge import Market, plan


@dataclass(frozen=True)
class Opening:
    minimum: Decimal
    quantity: Decimal
    per_round: Decimal
    daily: Decimal


def opening(amount: str, market: Market, rounds: int) -> Opening:
    """One immutable inventory target, hedged with the same short quantity."""
    proposal = plan(amount, market, rounds)
    return Opening(proposal['minimum'], proposal['quantity'],
                   proposal['perRound'], proposal['daily'])


def margin_target(mark: Decimal, liquidation: Decimal):
    """Below a 20% gap, request a 50% gap, subject to the host's cash limit."""
    if liquidation < mark * Decimal('1.20'):
        return mark * Decimal('1.50')
    return None


def refill(target: Decimal, inventory: Decimal) -> Decimal:
    """Restore only the missing inventory after the host has reconciled fees."""
    return max(Decimal(0), target - inventory)
