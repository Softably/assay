from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from uuid import UUID, uuid4

from shop.errors import ShopError


class OrderStatus(Enum):
    PENDING = "pending"
    PAID = "paid"
    SHIPPED = "shipped"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str

    @staticmethod
    def zero(currency: str) -> Money:
        return Money(Decimal("0"), currency)

    def add(self, other: Money) -> Money:
        if other.currency != self.currency:
            raise ShopError("CURRENCY_MISMATCH", f"Cannot add {other.currency} to {self.currency}.")
        return replace(self, amount=self.amount + other.amount)

    def multiply(self, factor: Decimal | int) -> Money:
        return replace(self, amount=self.amount * Decimal(factor))


@dataclass
class Product:
    sku: str
    name: str
    price: Money
    stock: int = 0


@dataclass(frozen=True)
class OrderLine:
    sku: str
    quantity: int
    unit_price: Money

    @property
    def total(self) -> Money:
        return self.unit_price.multiply(self.quantity)


@dataclass
class Order:
    customer_email: str
    lines: list[OrderLine] = field(default_factory=list)
    status: OrderStatus = OrderStatus.PENDING
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: UUID = field(default_factory=uuid4)
