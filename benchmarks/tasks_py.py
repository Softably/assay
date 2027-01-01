"""Python benchmark tasks (same shapes as the C# ones, written for the `shop` package fixture)."""

from benchmarks.task import Task

T = []

HEAD = """import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from shop.errors import ShopError
from shop.models import Money, Order, OrderLine, OrderStatus, Product
from shop.repositories import InMemoryOrderRepository, InMemoryProductRepository


def code_of(fn, *args):
    with pytest.raises(ShopError) as info:
        fn(*args)
    return info.value.code


def acode_of(coro):
    with pytest.raises(ShopError) as info:
        asyncio.run(coro)
    return info.value.code


def usd(x):
    return Money(Decimal(x), "USD")


class CountingProducts:
    def __init__(self, inner):
        self.inner = inner
        self.finds = self.alls = self.saves = 0

    def find_by_sku(self, sku):
        self.finds += 1
        return self.inner.find_by_sku(sku)

    def all(self):
        self.alls += 1
        return self.inner.all()

    def save(self, product):
        self.saves += 1
        self.inner.save(product)


class FixedClock:
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at

"""

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py01_subtotal", lang="python", target="shop/pricing.py",
    spec="""Write module `shop/pricing.py` with `def subtotal(order: Order) -> Money`.
- Returns the sum of all line totals.
- An order with no lines raises `ShopError` with code "EMPTY_ORDER".
- Lines in different currencies raise `ShopError` with code "CURRENCY_MISMATCH".""",
    reference='''from shop.errors import ShopError
from shop.models import Money, Order


def subtotal(order: Order) -> Money:
    if not order.lines:
        raise ShopError("EMPTY_ORDER", "Order has no lines.")
    total = Money.zero(order.lines[0].unit_price.currency)
    for line in order.lines:
        total = total.add(line.total)
    return total
''',
    tests=HEAD + '''from shop.pricing import subtotal


def test_sum():
    o = Order("a@x.io", [OrderLine("AAA-0001", 2, usd("10.25")), OrderLine("BBB-0002", 1, usd("5"))])
    assert subtotal(o) == usd("25.50")


def test_single_line_keeps_currency():
    o = Order("a@x.io", [OrderLine("AAA-0001", 3, Money(Decimal("10.25"), "EUR"))])
    assert subtotal(o) == Money(Decimal("30.75"), "EUR")


def test_empty():
    assert code_of(subtotal, Order("a@x.io")) == "EMPTY_ORDER"


def test_mixed():
    o = Order("a@x.io", [OrderLine("A", 1, usd("1")), OrderLine("B", 1, Money(Decimal("1"), "EUR"))])
    assert code_of(subtotal, o) == "CURRENCY_MISMATCH"
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py02_discount", lang="python", target="shop/discounts.py",
    spec="""Write module `shop/discounts.py` with `def apply_percent(price: Money, percent: Decimal | int) -> Money`.
- Returns the price reduced by `percent` percent, keeping the currency.
- The amount is rounded to 2 decimal places, with halves rounded away from zero.
- `percent` below 0 or above 100 raises `ValueError`.""",
    reference='''from decimal import ROUND_HALF_UP, Decimal

from shop.models import Money


def apply_percent(price: Money, percent: Decimal | int) -> Money:
    p = Decimal(percent)
    if p < 0 or p > 100:
        raise ValueError("percent must be between 0 and 100")
    amount = (price.amount * (Decimal(100) - p) / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return Money(amount, price.currency)
''',
    tests=HEAD + '''from shop.discounts import apply_percent


def test_basic():
    assert apply_percent(usd("100"), 15) == usd("85")


def test_rounds_to_cents():
    assert apply_percent(usd("19.99"), Decimal("10")).amount == Decimal("17.99")


def test_half_away_from_zero():
    assert apply_percent(usd("0.05"), 50).amount == Decimal("0.03")
    assert apply_percent(usd("0.25"), 50).amount == Decimal("0.13")


def test_full_and_none():
    assert apply_percent(usd("40"), 100).amount == 0
    assert apply_percent(Money(Decimal("40"), "EUR"), 0) == Money(Decimal("40"), "EUR")


def test_amount_stays_decimal():
    assert isinstance(apply_percent(usd("10"), 10).amount, Decimal)


@pytest.mark.parametrize("bad", [-1, Decimal("100.5")])
def test_out_of_range(bad):
    with pytest.raises(ValueError):
        apply_percent(usd("1"), bad)
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py03_inventory", lang="python", target="shop/inventory.py",
    spec="""Write module `shop/inventory.py` with class `InventoryService`, constructor
`__init__(self, products: ProductRepository)` and methods `reserve(self, sku: str, quantity: int) -> None`
and `release(self, sku: str, quantity: int) -> None`.
- Both: `quantity <= 0` raises `ValueError` (checked first); an unknown SKU raises `ShopError` code "UNKNOWN_SKU".
- reserve: if stock is lower than `quantity`, raise `ShopError` code "OUT_OF_STOCK" and leave the stock
  unchanged; otherwise subtract `quantity` from `stock`.
- release: add `quantity` to `stock`.
- After a successful change, save the product through the repository.""",
    reference='''from shop.errors import ShopError
from shop.models import Product
from shop.repositories import ProductRepository


class InventoryService:
    def __init__(self, products: ProductRepository) -> None:
        self._products = products

    def _find(self, sku: str, quantity: int) -> Product:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        product = self._products.find_by_sku(sku)
        if product is None:
            raise ShopError("UNKNOWN_SKU", sku)
        return product

    def reserve(self, sku: str, quantity: int) -> None:
        product = self._find(sku, quantity)
        if product.stock < quantity:
            raise ShopError("OUT_OF_STOCK", sku)
        product.stock -= quantity
        self._products.save(product)

    def release(self, sku: str, quantity: int) -> None:
        product = self._find(sku, quantity)
        product.stock += quantity
        self._products.save(product)
''',
    tests=HEAD + '''from shop.inventory import InventoryService


def make():
    inner = InMemoryProductRepository()
    inner.save(Product("AAA-0001", "Pen", usd("2"), 5))
    repo = CountingProducts(inner)
    return InventoryService(repo), inner, repo


def test_reserve_and_release():
    svc, inner, repo = make()
    svc.reserve("AAA-0001", 3)
    assert inner.find_by_sku("AAA-0001").stock == 2
    assert repo.saves == 1
    svc.reserve("AAA-0001", 2)
    assert inner.find_by_sku("AAA-0001").stock == 0
    svc.release("AAA-0001", 4)
    assert inner.find_by_sku("AAA-0001").stock == 4


def test_out_of_stock_keeps_stock():
    svc, inner, repo = make()
    assert code_of(svc.reserve, "AAA-0001", 6) == "OUT_OF_STOCK"
    assert inner.find_by_sku("AAA-0001").stock == 5
    assert repo.saves == 0


def test_unknown():
    svc, _, _ = make()
    assert code_of(svc.reserve, "ZZZ-9999", 1) == "UNKNOWN_SKU"
    assert code_of(svc.release, "ZZZ-9999", 1) == "UNKNOWN_SKU"


def test_quantity_checked_first():
    svc, _, _ = make()
    with pytest.raises(ValueError):
        svc.reserve("AAA-0001", 0)
    with pytest.raises(ValueError):
        svc.release("ZZZ-9999", -1)
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py04_place_order", lang="python", target="shop/order_service.py",
    spec="""Write module `shop/order_service.py` with class `OrderService`, constructor
`__init__(self, orders: OrderRepository, products: ProductRepository, clock: Clock)` and
`async def place_order(self, customer_email: str, items: list[tuple[str, int]]) -> Order`.
- No items raises `ShopError` code "EMPTY_ORDER". Any quantity <= 0 raises `ValueError`.
- An unknown SKU raises `ShopError` code "UNKNOWN_SKU"; not enough stock raises code "OUT_OF_STOCK".
- The same SKU may appear more than once: merge it into one line (first-appearance order) and check stock
  against the combined quantity.
- Validate every item before changing any stock: when the order fails, no product's stock changes.
- Each line's unit price is the product's `price`. Subtract the stock and save each changed product.
- The order has status PENDING and `created_at` equal to `clock.now()`. Save it once with
  `await orders.save(order)` and return it.""",
    reference='''from shop.errors import ShopError
from shop.models import Order, OrderLine, Product
from shop.repositories import Clock, OrderRepository, ProductRepository


class OrderService:
    def __init__(self, orders: OrderRepository, products: ProductRepository, clock: Clock) -> None:
        self._orders = orders
        self._products = products
        self._clock = clock

    async def place_order(self, customer_email: str, items: list[tuple[str, int]]) -> Order:
        if not items:
            raise ShopError("EMPTY_ORDER", "No items.")
        merged: dict[str, int] = {}
        for sku, qty in items:
            if qty <= 0:
                raise ValueError("quantity must be positive")
            merged[sku] = merged.get(sku, 0) + qty
        picked: list[tuple[Product, int]] = []
        for sku, qty in merged.items():
            product = self._products.find_by_sku(sku)
            if product is None:
                raise ShopError("UNKNOWN_SKU", sku)
            if product.stock < qty:
                raise ShopError("OUT_OF_STOCK", sku)
            picked.append((product, qty))
        order = Order(customer_email, created_at=self._clock.now())
        for product, qty in picked:
            product.stock -= qty
            self._products.save(product)
            order.lines.append(OrderLine(product.sku, qty, product.price))
        await self._orders.save(order)
        return order
''',
    tests=HEAD + '''from shop.order_service import OrderService

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def make():
    p = InMemoryProductRepository()
    p.save(Product("AAA-0001", "Pen", usd("2"), 5))
    p.save(Product("BBB-0002", "Ink", usd("7"), 1))
    counting = CountingProducts(p)
    o = InMemoryOrderRepository()
    return OrderService(o, counting, FixedClock(NOW)), p, o, counting


def test_happy_path():
    svc, p, o, counting = make()
    order = asyncio.run(svc.place_order("a@x.io", [("AAA-0001", 2), ("BBB-0002", 1), ("AAA-0001", 1)]))
    assert [(l.sku, l.quantity) for l in order.lines] == [("AAA-0001", 3), ("BBB-0002", 1)]
    assert order.lines[1].unit_price == usd("7")
    assert p.find_by_sku("AAA-0001").stock == 2 and p.find_by_sku("BBB-0002").stock == 0
    assert counting.saves == 2
    assert order.created_at == NOW
    assert order.status == OrderStatus.PENDING and order.customer_email == "a@x.io"
    assert o.save_count == 1 and asyncio.run(o.get(order.id)) is order


def test_failure_changes_nothing():
    svc, p, o, _ = make()
    assert acode_of(svc.place_order("a@x.io", [("AAA-0001", 1), ("BBB-0002", 2)])) == "OUT_OF_STOCK"
    assert p.find_by_sku("AAA-0001").stock == 5 and o.save_count == 0
    assert acode_of(svc.place_order("a@x.io", [("AAA-0001", 4), ("AAA-0001", 2)])) == "OUT_OF_STOCK"
    assert p.find_by_sku("AAA-0001").stock == 5
    assert acode_of(svc.place_order("a@x.io", [("AAA-0001", 1), ("ZZZ-9999", 1)])) == "UNKNOWN_SKU"
    assert p.find_by_sku("AAA-0001").stock == 5


def test_validation():
    svc, _, _, _ = make()
    assert acode_of(svc.place_order("a@x.io", [])) == "EMPTY_ORDER"
    with pytest.raises(ValueError):
        asyncio.run(svc.place_order("a@x.io", [("AAA-0001", 0)]))
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py05_cancel", lang="python", target="shop/cancellation.py",
    spec="""Write module `shop/cancellation.py` with class `OrderCancellation`, constructor
`__init__(self, orders: OrderRepository, products: ProductRepository)` and
`async def cancel(self, order_id: UUID) -> None`.
- An unknown order raises `ShopError` code "NOT_FOUND".
- A SHIPPED order raises `ShopError` code "INVALID_STATE".
- An order that is already CANCELLED is left alone: no stock change, no save.
- Otherwise, add each line's quantity back to its product's stock and save the product (skip lines whose
  product no longer exists), set the status to CANCELLED and save the order.""",
    reference='''from uuid import UUID

from shop.errors import ShopError
from shop.models import OrderStatus
from shop.repositories import OrderRepository, ProductRepository


class OrderCancellation:
    def __init__(self, orders: OrderRepository, products: ProductRepository) -> None:
        self._orders = orders
        self._products = products

    async def cancel(self, order_id: UUID) -> None:
        order = await self._orders.get(order_id)
        if order is None:
            raise ShopError("NOT_FOUND", str(order_id))
        if order.status == OrderStatus.CANCELLED:
            return
        if order.status == OrderStatus.SHIPPED:
            raise ShopError("INVALID_STATE", "already shipped")
        for line in order.lines:
            product = self._products.find_by_sku(line.sku)
            if product is None:
                continue
            product.stock += line.quantity
            self._products.save(product)
        order.status = OrderStatus.CANCELLED
        await self._orders.save(order)
''',
    tests=HEAD + '''from shop.cancellation import OrderCancellation


def test_cancel_flow():
    p = InMemoryProductRepository()
    p.save(Product("AAA-0001", "Pen", usd("2"), 1))
    o = InMemoryOrderRepository()
    order = Order("a@x.io", [OrderLine("AAA-0001", 3, usd("2")), OrderLine("GONE-0000", 1, usd("1"))], OrderStatus.PAID)
    asyncio.run(o.save(order))
    svc = OrderCancellation(o, p)
    asyncio.run(svc.cancel(order.id))
    assert order.status == OrderStatus.CANCELLED
    assert p.find_by_sku("AAA-0001").stock == 4
    assert o.save_count == 2
    asyncio.run(svc.cancel(order.id))
    assert p.find_by_sku("AAA-0001").stock == 4 and o.save_count == 2


def test_shipped_and_missing():
    p = InMemoryProductRepository()
    o = InMemoryOrderRepository()
    shipped = Order("a@x.io", status=OrderStatus.SHIPPED)
    asyncio.run(o.save(shipped))
    svc = OrderCancellation(o, p)
    assert acode_of(svc.cancel(shipped.id)) == "INVALID_STATE"
    assert shipped.status == OrderStatus.SHIPPED
    assert acode_of(svc.cancel(uuid4())) == "NOT_FOUND"
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py06_state_machine", lang="python", target="shop/state_machine.py",
    spec="""Write module `shop/state_machine.py` with `def can_transition(current: OrderStatus, target: OrderStatus) -> bool`
and `def transition(order: Order, target: OrderStatus) -> None`.
- Allowed moves are exactly: PENDING→PAID, PENDING→CANCELLED, PAID→SHIPPED, PAID→CANCELLED.
  Everything else (including staying in the same status) is not allowed.
- `transition` sets `order.status` when allowed, and otherwise raises `ShopError` code "INVALID_STATE"
  without changing the order.""",
    reference='''from shop.errors import ShopError
from shop.models import Order, OrderStatus

_ALLOWED = {
    (OrderStatus.PENDING, OrderStatus.PAID),
    (OrderStatus.PENDING, OrderStatus.CANCELLED),
    (OrderStatus.PAID, OrderStatus.SHIPPED),
    (OrderStatus.PAID, OrderStatus.CANCELLED),
}


def can_transition(current: OrderStatus, target: OrderStatus) -> bool:
    return (current, target) in _ALLOWED


def transition(order: Order, target: OrderStatus) -> None:
    if not can_transition(order.status, target):
        raise ShopError("INVALID_STATE", f"{order.status} -> {target}")
    order.status = target
''',
    tests=HEAD + '''from shop.state_machine import can_transition, transition

ALLOWED = {(OrderStatus.PENDING, OrderStatus.PAID), (OrderStatus.PENDING, OrderStatus.CANCELLED),
           (OrderStatus.PAID, OrderStatus.SHIPPED), (OrderStatus.PAID, OrderStatus.CANCELLED)}


def test_table():
    for a in OrderStatus:
        for b in OrderStatus:
            assert can_transition(a, b) is ((a, b) in ALLOWED), f"{a}->{b}"


def test_transition():
    o = Order("a@x.io")
    transition(o, OrderStatus.PAID)
    assert o.status == OrderStatus.PAID
    assert code_of(transition, o, OrderStatus.PENDING) == "INVALID_STATE"
    assert o.status == OrderStatus.PAID
    assert code_of(transition, o, OrderStatus.PAID) == "INVALID_STATE"
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py07_top_skus", lang="python", target="shop/stats.py",
    spec="""Write module `shop/stats.py` with `def top_skus(orders: Iterable[Order], count: int) -> list[tuple[str, int]]`.
- Sums the quantity per SKU over all orders that are not CANCELLED.
- Sorted by quantity descending, then by SKU ascending (plain string order, case-sensitive); returns at most `count`.
- `count` below 0 raises `ValueError`; 0 returns an empty list.""",
    reference='''from collections import defaultdict
from typing import Iterable

from shop.models import Order, OrderStatus


def top_skus(orders: Iterable[Order], count: int) -> list[tuple[str, int]]:
    if count < 0:
        raise ValueError("count must not be negative")
    totals: dict[str, int] = defaultdict(int)
    for order in orders:
        if order.status == OrderStatus.CANCELLED:
            continue
        for line in order.lines:
            totals[line.sku] += line.quantity
    return sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:count]
''',
    tests=HEAD + '''from shop.stats import top_skus


def O(status, *lines):
    return Order("a@x.io", [OrderLine(s, q, usd("1")) for s, q in lines], status)


ORDERS = [O(OrderStatus.PAID, ("b-1", 2), ("a-1", 1)), O(OrderStatus.PENDING, ("a-1", 1), ("C-1", 2)),
          O(OrderStatus.CANCELLED, ("z-1", 50)), O(OrderStatus.SHIPPED, ("d-1", 3))]


def test_order():
    assert top_skus(ORDERS, 10) == [("d-1", 3), ("C-1", 2), ("a-1", 2), ("b-1", 2)]


def test_limits():
    assert len(top_skus(ORDERS, 2)) == 2
    assert top_skus(ORDERS, 0) == []
    assert top_skus(iter(ORDERS), 1) == [("d-1", 3)]
    assert top_skus([], 3) == []
    with pytest.raises(ValueError):
        top_skus(ORDERS, -1)
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py08_format_money", lang="python", target="shop/formatting.py",
    spec="""Write module `shop/formatting.py` with `def format_money(money: Money) -> str`.
- Format is the currency code, a space, then the amount with a comma thousands separator, a dot decimal
  separator and exactly 2 decimals: `USD 1,234.50`.
- The amount is rounded to 2 decimals with halves rounded away from zero (`2.345` → `2.35`).
- Negative amounts put a minus sign before the currency: `-USD 5.00`.""",
    reference='''from decimal import ROUND_HALF_UP, Decimal

from shop.models import Money


def format_money(money: Money) -> str:
    amount = abs(money.amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sign = "-" if money.amount < 0 and amount != 0 else ""
    return f"{sign}{money.currency} {amount:,.2f}"
''',
    tests=HEAD + '''from shop.formatting import format_money


@pytest.mark.parametrize("amount,cur,want", [
    ("1234.5", "USD", "USD 1,234.50"), ("0", "EUR", "EUR 0.00"), ("-5", "USD", "-USD 5.00"),
    ("1000000", "TRY", "TRY 1,000,000.00"), ("2.345", "USD", "USD 2.35"), ("0.125", "USD", "USD 0.13"),
    ("-1234.565", "USD", "-USD 1,234.57"),
])
def test_format(amount, cur, want):
    assert format_money(Money(Decimal(amount), cur)) == want
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py09_sku_validator", lang="python", target="shop/sku.py",
    spec="""Write module `shop/sku.py` with `def is_valid_sku(sku: str | None) -> bool`.
- A valid SKU is exactly three uppercase ASCII letters A–Z, a hyphen, then exactly four ASCII digits 0–9,
  for example `ABC-1234`. Nothing may come before or after.
- `None` is not valid.""",
    reference='''import re

_SKU = re.compile(r"[A-Z]{3}-[0-9]{4}")


def is_valid_sku(sku: str | None) -> bool:
    return sku is not None and _SKU.fullmatch(sku) is not None
''',
    tests=HEAD + '''from shop.sku import is_valid_sku


def test_valid():
    assert is_valid_sku("ABC-1234")
    assert is_valid_sku("ZZZ-0000")


@pytest.mark.parametrize("bad", [None, "", "abc-1234", "AB-1234", "ABC-123", "ABC-12345", "ABC1234", " ABC-1234",
                                 "ABC-1234\\n", "ÇAB-1234", "ABC-١٢٣٤", "ABC-12²4", "ABC_1234", "ABCD-1234"])
def test_invalid(bad):
    assert not is_valid_sku(bad)
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py10_csv_import", lang="python", target="shop/csv_import.py",
    spec="""Write module `shop/csv_import.py` with `def parse_products(text: str) -> list[Product]`.
- The first line must be exactly `sku,name,price,currency,stock`; otherwise raise `ShopError` code "BAD_HEADER".
- Each following line is one product. Lines may end with `\\n` or `\\r\\n`. Blank lines are skipped.
- A field may be wrapped in double quotes; a quoted field may contain commas, and `""` inside it is a
  literal double quote.
- `price` becomes a `Decimal` (never a float). `stock` is a non-negative integer.
- A row with the wrong number of fields, an unparsable price or stock, or a negative stock raises
  `ShopError` code "BAD_ROW" whose message contains `line N`, where N is the 1-based line number in the input.""",
    reference='''import csv
from decimal import Decimal, InvalidOperation

from shop.errors import ShopError
from shop.models import Money, Product

HEADER = ["sku", "name", "price", "currency", "stock"]


def parse_products(text: str) -> list[Product]:
    lines = text.split("\\n")
    if lines[0].rstrip("\\r") != ",".join(HEADER):
        raise ShopError("BAD_HEADER", "bad header")
    result: list[Product] = []
    for number, raw in enumerate(lines[1:], start=2):
        line = raw.rstrip("\\r")
        if not line.strip():
            continue
        fields = next(csv.reader([line]))
        try:
            if len(fields) != 5:
                raise ValueError
            price = Decimal(fields[2])
            if not price.is_finite():
                raise ValueError
            stock = int(fields[4])
            if stock < 0:
                raise ValueError
        except (ValueError, InvalidOperation):
            raise ShopError("BAD_ROW", f"bad row on line {number}") from None
        result.append(Product(fields[0], fields[1], Money(price, fields[3]), stock))
    return result
''',
    tests=HEAD + '''from shop.csv_import import parse_products


def test_parse():
    text = 'sku,name,price,currency,stock\\r\\nAAA-0001,Pen,2.50,USD,10\\r\\n\\r\\nBBB-0002,"Ink, blue ""deluxe""",12.00,EUR,0\\r\\n'
    items = parse_products(text)
    assert len(items) == 2
    assert items[0].sku == "AAA-0001" and items[0].price == usd("2.50") and items[0].stock == 10
    assert isinstance(items[0].price.amount, Decimal)
    assert items[1].name == 'Ink, blue "deluxe"'
    assert items[1].price.currency == "EUR" and items[1].stock == 0


def test_header_only_and_bad_header():
    assert parse_products("sku,name,price,currency,stock") == []
    assert code_of(parse_products, "sku,name,price\\nA,B,1") == "BAD_HEADER"


@pytest.mark.parametrize("body", ["BBB-0002,Ink,abc,USD,1", "BBB-0002,Ink,1.00,USD,-1",
                                  "BBB-0002,Ink,1.00,USD", "BBB-0002,Ink,1.00,USD,1,extra", "BBB-0002,Ink,1.00,USD,1.5"])
def test_bad_rows(body):
    with pytest.raises(ShopError) as info:
        parse_products("sku,name,price,currency,stock\\nAAA-0001,Pen,1.00,USD,1\\n" + body)
    assert info.value.code == "BAD_ROW"
    assert "line 3" in str(info.value)
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py11_shipping", lang="python", target="shop/shipping.py",
    spec="""Write module `shop/shipping.py` with `def shipping_cost(order: Order, country_code: str) -> Money`.
- The cost is in the order's currency. An order with no lines raises `ShopError` code "EMPTY_ORDER";
  lines in different currencies raise code "CURRENCY_MISMATCH".
- `country_code` is case-insensitive and may have surrounding spaces. Empty or whitespace raises `ValueError`.
- Rates: "TR" costs 3.00; "DE", "FR" and "NL" cost 7.50; every other country costs 15.00.
- Shipping is free (0) when the order subtotal is 50 or more and the country is TR, DE, FR or NL.
- Amounts are `Decimal`.""",
    reference='''from decimal import Decimal

from shop.errors import ShopError
from shop.models import Money, Order

_NEAR = {"TR": Decimal("3.00"), "DE": Decimal("7.50"), "FR": Decimal("7.50"), "NL": Decimal("7.50")}


def shipping_cost(order: Order, country_code: str) -> Money:
    if not country_code or not country_code.strip():
        raise ValueError("country required")
    if not order.lines:
        raise ShopError("EMPTY_ORDER", "empty order")
    total = Money.zero(order.lines[0].unit_price.currency)
    for line in order.lines:
        total = total.add(line.total)
    code = country_code.strip().upper()
    if code in _NEAR:
        rate = Decimal("0") if total.amount >= 50 else _NEAR[code]
    else:
        rate = Decimal("15.00")
    return Money(rate, total.currency)
''',
    tests=HEAD + '''from shop.shipping import shipping_cost


def O(unit, qty, cur="EUR"):
    return Order("a@x.io", [OrderLine("AAA-0001", qty, Money(Decimal(unit), cur))])


def test_rates():
    assert shipping_cost(O("10", 1), "TR") == Money(Decimal("3.00"), "EUR")
    assert shipping_cost(O("10", 1), " de ") == Money(Decimal("7.50"), "EUR")
    assert shipping_cost(O("10", 1, "USD"), "US") == Money(Decimal("15.00"), "USD")
    assert isinstance(shipping_cost(O("10", 1), "TR").amount, Decimal)


def test_free():
    assert shipping_cost(O("25", 2), "nl").amount == 0
    assert shipping_cost(O("49.99", 1), "FR").amount == Decimal("7.50")
    assert shipping_cost(O("100", 1), "US").amount == Decimal("15.00")
    two = Order("a@x.io", [OrderLine("A", 1, Money(Decimal("30"), "EUR")), OrderLine("B", 1, Money(Decimal("20"), "EUR"))])
    assert shipping_cost(two, "tr").amount == 0


def test_errors():
    assert code_of(shipping_cost, Order("a@x.io"), "TR") == "EMPTY_ORDER"
    mixed = Order("a@x.io", [OrderLine("A", 1, Money(Decimal("1"), "EUR")), OrderLine("B", 1, usd("1"))])
    assert code_of(shipping_cost, mixed, "TR") == "CURRENCY_MISMATCH"
    with pytest.raises(ValueError):
        shipping_cost(O("1", 1), "  ")
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py12_caching_repo", lang="python", target="shop/caching.py",
    spec="""Write module `shop/caching.py` with class `CachingProductRepository` (satisfying the
`ProductRepository` protocol) and constructor `__init__(self, inner: ProductRepository)`.
- `find_by_sku` asks `inner` only the first time for each SKU and then answers from a cache. A SKU that was
  not found is cached too (later lookups return None without asking `inner`).
- `save` writes through to `inner` and updates the cache, so a later `find_by_sku` returns the saved product
  without asking `inner`.
- `all` always delegates to `inner`.""",
    reference='''from shop.models import Product
from shop.repositories import ProductRepository


class CachingProductRepository:
    def __init__(self, inner: ProductRepository) -> None:
        self._inner = inner
        self._cache: dict[str, Product | None] = {}

    def find_by_sku(self, sku: str) -> Product | None:
        if sku not in self._cache:
            self._cache[sku] = self._inner.find_by_sku(sku)
        return self._cache[sku]

    def all(self) -> list[Product]:
        return self._inner.all()

    def save(self, product: Product) -> None:
        self._inner.save(product)
        self._cache[product.sku] = product
''',
    tests=HEAD + '''from shop.caching import CachingProductRepository


def test_cache():
    mem = InMemoryProductRepository()
    mem.save(Product("AAA-0001", "Pen", usd("2"), 1))
    inner = CountingProducts(mem)
    repo = CachingProductRepository(inner)
    assert repo.find_by_sku("AAA-0001").name == "Pen"
    repo.find_by_sku("AAA-0001")
    assert inner.finds == 1
    assert repo.find_by_sku("ZZZ-9999") is None and repo.find_by_sku("ZZZ-9999") is None
    assert inner.finds == 2
    ink = Product("ZZZ-9999", "Ink", usd("7"))
    repo.save(ink)
    assert inner.saves == 1 and mem.find_by_sku("ZZZ-9999") is ink
    assert repo.find_by_sku("ZZZ-9999") is ink and inner.finds == 2
    repo.all()
    repo.all()
    assert inner.alls == 2 and len(repo.all()) == 2
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py13_retry", lang="python", target="shop/retry.py",
    spec="""Write module `shop/retry.py` with
`async def retry_async(operation: Callable[[], Awaitable[T]], max_attempts: int) -> T` (generic in `T`).
- `max_attempts` below 1 raises `ValueError`.
- Awaits `operation()` up to `max_attempts` times and returns the first successful result. No delay between attempts.
- `asyncio.CancelledError` is never retried; it propagates immediately.
- Any other exception (a subclass of `Exception`) is retried. When every attempt fails, re-raise the last
  exception itself (same object, not wrapped).""",
    reference='''from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


async def retry_async(operation: Callable[[], Awaitable[T]], max_attempts: int) -> T:
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    for attempt in range(1, max_attempts + 1):
        try:
            return await operation()
        except Exception:
            if attempt == max_attempts:
                raise
    raise AssertionError("unreachable")
''',
    tests=HEAD + '''from shop.retry import retry_async


def test_succeeds_on_third():
    calls = []

    async def op():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("x")
        return 42

    assert asyncio.run(retry_async(op, 3)) == 42 and len(calls) == 3


def test_reraises_last_unwrapped():
    errors = []

    async def op():
        e = TimeoutError(f"t{len(errors) + 1}")
        errors.append(e)
        raise e

    with pytest.raises(TimeoutError) as info:
        asyncio.run(retry_async(op, 2))
    assert info.value is errors[-1] and len(errors) == 2


def test_cancel_not_retried():
    calls = []

    async def op():
        calls.append(1)
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(retry_async(op, 5))
    assert len(calls) == 1


def test_bad_attempts():
    async def op():
        return 1

    with pytest.raises(ValueError):
        asyncio.run(retry_async(op, 0))
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py14_date_range", lang="python", target="shop/search.py",
    spec="""Write module `shop/search.py` with
`def orders_between(orders: Iterable[Order], start: datetime, end: datetime) -> list[Order]`.
- Returns orders whose `created_at` is at or after `start` and before `end`, comparing points in time
  (all values are timezone-aware but may use different UTC offsets).
- Sorted by `created_at` ascending; orders with the same time keep their input order.
- `start` later than `end` raises `ValueError`.""",
    reference='''from datetime import datetime
from typing import Iterable

from shop.models import Order


def orders_between(orders: Iterable[Order], start: datetime, end: datetime) -> list[Order]:
    if start > end:
        raise ValueError("start is after end")
    return sorted((o for o in orders if start <= o.created_at < end), key=lambda o: o.created_at)
''',
    tests=HEAD + '''from shop.search import orders_between

UTC = timezone.utc
IST = timezone(timedelta(hours=3))


def test_range():
    start = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    end = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    orders = [Order("late", created_at=datetime(2026, 1, 2, 14, 59, tzinfo=IST)),
              Order("edge-from", created_at=datetime(2026, 1, 1, 15, 0, tzinfo=IST)),
              Order("edge-to", created_at=datetime(2026, 1, 2, 15, 0, tzinfo=IST)),
              Order("before", created_at=datetime(2026, 1, 1, 14, 59, tzinfo=IST)),
              Order("same-a", created_at=datetime(2026, 1, 1, 18, 0, tzinfo=UTC)),
              Order("same-b", created_at=datetime(2026, 1, 1, 21, 0, tzinfo=IST))]
    got = [o.customer_email for o in orders_between(orders, start, end)]
    assert got == ["edge-from", "same-a", "same-b", "late"]
    assert orders_between(iter(orders), start, start) == []
    with pytest.raises(ValueError):
        orders_between(orders, end, start)
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py15_invoice", lang="python", target="shop/invoice.py",
    spec="""Write module `shop/invoice.py` with `def build_invoice(order: Order) -> str`.
- One line per order line: `{sku} x{quantity} @ {unit price} = {line total} {currency}`, e.g.
  `AAA-0001 x2 @ 10.25 = 20.50 USD`.
- Then a last line `TOTAL {sum} {currency}`, e.g. `TOTAL 25.50 USD`.
- Amounts have exactly 2 decimals (halves rounded away from zero), a dot separator and no thousands separator.
- Lines are joined with `\\n`, with no trailing newline.
- No lines raises `ShopError` code "EMPTY_ORDER"; mixed currencies raise code "CURRENCY_MISMATCH".""",
    reference='''from decimal import ROUND_HALF_UP, Decimal

from shop.errors import ShopError
from shop.models import Money, Order


def _f(d: Decimal) -> str:
    return str(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def build_invoice(order: Order) -> str:
    if not order.lines:
        raise ShopError("EMPTY_ORDER", "empty order")
    total = Money.zero(order.lines[0].unit_price.currency)
    out = []
    for line in order.lines:
        total = total.add(line.total)
        out.append(f"{line.sku} x{line.quantity} @ {_f(line.unit_price.amount)} = {_f(line.total.amount)} {line.unit_price.currency}")
    out.append(f"TOTAL {_f(total.amount)} {total.currency}")
    return "\\n".join(out)
''',
    tests=HEAD + '''from shop.invoice import build_invoice


def test_invoice():
    o = Order("a@x.io", [OrderLine("AAA-0001", 2, usd("10.25")), OrderLine("BBB-0002", 1, usd("1500")),
                         OrderLine("CCC-0003", 3, usd("0.125"))])
    assert build_invoice(o) == ("AAA-0001 x2 @ 10.25 = 20.50 USD\\n"
                                "BBB-0002 x1 @ 1500.00 = 1500.00 USD\\n"
                                "CCC-0003 x3 @ 0.13 = 0.38 USD\\n"
                                "TOTAL 1520.88 USD")


def test_errors():
    assert code_of(build_invoice, Order("a@x.io")) == "EMPTY_ORDER"
    mixed = Order("a@x.io", [OrderLine("A", 1, usd("1")), OrderLine("B", 1, Money(Decimal("1"), "EUR"))])
    assert code_of(build_invoice, mixed) == "CURRENCY_MISMATCH"
'''))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="py16_email", lang="python", target="shop/emails.py",
    spec="""Write module `shop/emails.py` with `def normalize_email(email: str | None) -> str`.
- Trim surrounding whitespace.
- The address must contain exactly one `@`, with a non-empty part before it and a domain after it.
  The domain must contain a `.` that is not its first or last character, and no whitespace is allowed anywhere.
- Return the local part unchanged and the domain lower-cased.
- Anything invalid, including None, raises `ValueError`.""",
    reference='''def normalize_email(email: str | None) -> str:
    if email is None:
        raise ValueError("email required")
    e = email.strip()
    if e.count("@") != 1 or any(c.isspace() for c in e):
        raise ValueError("invalid email")
    local, domain = e.split("@")
    if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        raise ValueError("invalid email")
    return f"{local}@{domain.lower()}"
''',
    tests=HEAD + '''from shop.emails import normalize_email


def test_valid():
    assert normalize_email("  John.Doe@Example.COM ") == "John.Doe@example.com"
    assert normalize_email("x@sub.domain.org") == "x@sub.domain.org"


@pytest.mark.parametrize("bad", [None, "", "   ", "noat", "@x.io", "a@", "a@@x.io", "a@b@x.io", "a@nodot",
                                 "a@.io", "a@x.", "a b@x.io", "a@x .io", "a@x\\t.io"])
def test_invalid(bad):
    with pytest.raises(ValueError):
        normalize_email(bad)
'''))

TASKS = T
