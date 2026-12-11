"""Gallons and money, derived only for reporting (docs/ALGORITHM.md, section 9)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext

from routing.services.optimizer import Purchase

GALLONS = Decimal("0.001")
CENTS = Decimal("0.01")


@dataclass(frozen=True)
class Line:
    """One purchase as reported."""

    purchase: Purchase
    price: Decimal
    gallons: Decimal
    cost: Decimal


@dataclass(frozen=True)
class Summary:
    """Reported purchases and totals. Totals are sums of the rounded lines."""

    lines: list[Line]
    total_gallons: Decimal
    total_cost: Decimal
    remaining_gallons: Decimal


def summarize(
    purchases: list[Purchase], origin_price: Decimal, distance: int, mpg: Decimal
) -> Summary:
    """Convert exact range amounts into rounded gallons and dollars."""
    with localcontext() as context:
        context.prec = 28
        per_gallon = Decimal(100) * mpg  # hundredths of a mile in one gallon
        lines = []
        for purchase in purchases:
            price = purchase.candidate.price if purchase.candidate else origin_price
            gallons = Decimal(purchase.amount) / per_gallon
            cost = price * purchase.amount / per_gallon  # multiply first, divide once
            lines.append(Line(purchase, price, gallons.quantize(GALLONS, ROUND_HALF_UP),
                              cost.quantize(CENTS, ROUND_HALF_UP)))
        remaining = Decimal(sum(p.amount for p in purchases) - distance) / per_gallon
        return Summary(
            lines,
            sum((line.gallons for line in lines), Decimal("0.000")),
            sum((line.cost for line in lines), Decimal("0.00")),
            remaining.quantize(GALLONS, ROUND_HALF_UP),
        )
