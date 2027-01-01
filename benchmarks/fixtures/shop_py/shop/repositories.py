from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from shop.models import Order, Product


class Clock(Protocol):
    def now(self) -> datetime: ...


class ProductRepository(Protocol):
    def find_by_sku(self, sku: str) -> Product | None: ...
    def all(self) -> list[Product]: ...
    def save(self, product: Product) -> None: ...


class OrderRepository(Protocol):
    async def get(self, order_id: UUID) -> Order | None: ...
    async def save(self, order: Order) -> None: ...
    async def list_by_customer(self, customer_email: str) -> list[Order]: ...


class InMemoryProductRepository:
    def __init__(self) -> None:
        self._items: dict[str, Product] = {}

    def find_by_sku(self, sku: str) -> Product | None:
        return self._items.get(sku)

    def all(self) -> list[Product]:
        return list(self._items.values())

    def save(self, product: Product) -> None:
        self._items[product.sku] = product


class InMemoryOrderRepository:
    def __init__(self) -> None:
        self._items: dict[UUID, Order] = {}
        self.save_count = 0

    async def get(self, order_id: UUID) -> Order | None:
        return self._items.get(order_id)

    async def save(self, order: Order) -> None:
        self._items[order.id] = order
        self.save_count += 1

    async def list_by_customer(self, customer_email: str) -> list[Order]:
        return [o for o in self._items.values() if o.customer_email == customer_email]
