"""C# benchmark tasks. Each task: the spec the model sees, the file it must write, a reference
solution (used to validate the hidden tests) and the hidden tests (never shown to the model)."""

from benchmarks.task import Task

T = []

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs01_subtotal", lang="csharp", target="PriceCalculator.cs",
    spec="""Write `public static class PriceCalculator` in namespace `Shop` with
`public static Money Subtotal(Order order)`.
- Returns the sum of all line totals.
- An order with no lines throws `ShopException` with code "EMPTY_ORDER".
- Lines in different currencies throw `ShopException` with code "CURRENCY_MISMATCH".""",
    reference="""namespace Shop;
public static class PriceCalculator
{
    public static Money Subtotal(Order order)
    {
        if (order.Lines.Count == 0) throw new ShopException("EMPTY_ORDER", "Order has no lines.");
        var total = Money.Zero(order.Lines[0].UnitPrice.Currency);
        foreach (var line in order.Lines) total = total.Add(line.Total);
        return total;
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var o = new Order { CustomerEmail = "a@x.io" };
        o.Lines.Add(new OrderLine("AAA-0001", 2, new Money(10.25m, "USD")));
        o.Lines.Add(new OrderLine("BBB-0002", 1, new Money(5m, "USD")));
        t.Check(PriceCalculator.Subtotal(o) == new Money(25.50m, "USD"), "sum of lines");
        var one = new Order { CustomerEmail = "a@x.io" };
        one.Lines.Add(new OrderLine("AAA-0001", 3, new Money(10.25m, "EUR")));
        t.Check(PriceCalculator.Subtotal(one) == new Money(30.75m, "EUR"), "single line keeps currency");
        t.Code(() => PriceCalculator.Subtotal(new Order { CustomerEmail = "a@x.io" }), "EMPTY_ORDER", "empty order");
        var mixed = new Order { CustomerEmail = "a@x.io" };
        mixed.Lines.Add(new OrderLine("AAA-0001", 1, new Money(1m, "USD")));
        mixed.Lines.Add(new OrderLine("BBB-0002", 1, new Money(1m, "EUR")));
        t.Code(() => PriceCalculator.Subtotal(mixed), "CURRENCY_MISMATCH", "mixed currencies");
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs02_discount", lang="csharp", target="DiscountService.cs",
    spec="""Write `public static class DiscountService` in namespace `Shop` with
`public static Money ApplyPercent(Money price, decimal percent)`.
- Returns the price reduced by `percent` percent, keeping the currency.
- The amount is rounded to 2 decimal places, with halves rounded away from zero.
- `percent` below 0 or above 100 throws `ArgumentOutOfRangeException`.""",
    reference="""namespace Shop;
public static class DiscountService
{
    public static Money ApplyPercent(Money price, decimal percent)
    {
        if (percent < 0m || percent > 100m) throw new ArgumentOutOfRangeException(nameof(percent));
        var amount = Math.Round(price.Amount * (100m - percent) / 100m, 2, MidpointRounding.AwayFromZero);
        return price with { Amount = amount };
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        t.Check(DiscountService.ApplyPercent(new Money(100m, "USD"), 15m) == new Money(85m, "USD"), "15% off 100");
        t.Check(DiscountService.ApplyPercent(new Money(19.99m, "USD"), 10m).Amount == 17.99m, "rounds to cents");
        t.Check(DiscountService.ApplyPercent(new Money(0.05m, "USD"), 50m).Amount == 0.03m, "half rounds away from zero");
        t.Check(DiscountService.ApplyPercent(new Money(40m, "USD"), 100m).Amount == 0m, "100% is free");
        t.Check(DiscountService.ApplyPercent(new Money(40m, "EUR"), 0m) == new Money(40m, "EUR"), "0% keeps price and currency");
        t.Throws<ArgumentOutOfRangeException>(() => DiscountService.ApplyPercent(new Money(1m, "USD"), -1m), "negative percent");
        t.Throws<ArgumentOutOfRangeException>(() => DiscountService.ApplyPercent(new Money(1m, "USD"), 100.5m), "over 100");
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs03_inventory", lang="csharp", target="InventoryService.cs",
    spec="""Write `public sealed class InventoryService` in namespace `Shop` with constructor
`InventoryService(IProductRepository products)` and two methods:
`public void Reserve(string sku, int quantity)` and `public void Release(string sku, int quantity)`.
- Both: `quantity <= 0` throws `ArgumentOutOfRangeException` (checked first); an unknown SKU throws
  `ShopException` with code "UNKNOWN_SKU".
- Reserve: if stock is lower than `quantity`, throw `ShopException` code "OUT_OF_STOCK" and leave the
  stock unchanged; otherwise subtract `quantity` from `Stock`.
- Release: add `quantity` to `Stock`.
- After a successful change, save the product through the repository.""",
    reference="""namespace Shop;
public sealed class InventoryService
{
    private readonly IProductRepository _products;
    public InventoryService(IProductRepository products) => _products = products;

    public void Reserve(string sku, int quantity)
    {
        var product = Find(sku, quantity);
        if (product.Stock < quantity) throw new ShopException("OUT_OF_STOCK", $"Not enough {sku}.");
        product.Stock -= quantity;
        _products.Save(product);
    }

    public void Release(string sku, int quantity)
    {
        var product = Find(sku, quantity);
        product.Stock += quantity;
        _products.Save(product);
    }

    private Product Find(string sku, int quantity)
    {
        if (quantity <= 0) throw new ArgumentOutOfRangeException(nameof(quantity));
        return _products.FindBySku(sku) ?? throw new ShopException("UNKNOWN_SKU", $"Unknown SKU {sku}.");
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var inner = new InMemoryProductRepository();
        inner.Save(new Product { Sku = "AAA-0001", Name = "Pen", Price = new Money(2m, "USD"), Stock = 5 });
        var repo = new CountingProductRepository(inner);
        var svc = new InventoryService(repo);
        svc.Reserve("AAA-0001", 3);
        t.Check(inner.FindBySku("AAA-0001")!.Stock == 2, "reserve subtracts");
        t.Check(repo.Saves == 1, "reserve saves");
        t.Code(() => svc.Reserve("AAA-0001", 3), "OUT_OF_STOCK", "not enough stock");
        t.Check(inner.FindBySku("AAA-0001")!.Stock == 2, "failed reserve keeps stock");
        t.Check(repo.Saves == 1, "failed reserve does not save");
        svc.Reserve("AAA-0001", 2);
        t.Check(inner.FindBySku("AAA-0001")!.Stock == 0, "reserve to exactly zero");
        svc.Release("AAA-0001", 4);
        t.Check(inner.FindBySku("AAA-0001")!.Stock == 4, "release adds");
        t.Code(() => svc.Reserve("ZZZ-9999", 1), "UNKNOWN_SKU", "unknown sku reserve");
        t.Code(() => svc.Release("ZZZ-9999", 1), "UNKNOWN_SKU", "unknown sku release");
        t.Throws<ArgumentOutOfRangeException>(() => svc.Reserve("AAA-0001", 0), "zero quantity");
        t.Throws<ArgumentOutOfRangeException>(() => svc.Release("ZZZ-9999", -1), "quantity checked before sku");
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs04_place_order", lang="csharp", target="OrderService.cs",
    spec="""Write `public sealed class OrderService` in namespace `Shop` with constructor
`OrderService(IOrderRepository orders, IProductRepository products, IClock clock)` and
`public Task<Order> PlaceOrderAsync(string customerEmail, IReadOnlyList<(string Sku, int Quantity)> items, CancellationToken cancellationToken = default)`.
- No items throws `ShopException` code "EMPTY_ORDER". Any quantity <= 0 throws `ArgumentOutOfRangeException`.
- An unknown SKU throws `ShopException` code "UNKNOWN_SKU"; not enough stock throws code "OUT_OF_STOCK".
- The same SKU may appear more than once: merge it into one line (first-appearance order) and check stock
  against the combined quantity.
- Validate every item before changing any stock: when the order fails, no product's stock changes.
- Each line's unit price is the product's `Price`. Subtract the stock and save each changed product.
- The order has `Status` Pending and `CreatedAt` equal to `clock.UtcNow`. Save it once with
  `orders.SaveAsync(order, cancellationToken)` and return it.""",
    reference="""namespace Shop;
public sealed class OrderService
{
    private readonly IOrderRepository _orders;
    private readonly IProductRepository _products;
    private readonly IClock _clock;

    public OrderService(IOrderRepository orders, IProductRepository products, IClock clock)
    {
        _orders = orders; _products = products; _clock = clock;
    }

    public async Task<Order> PlaceOrderAsync(string customerEmail, IReadOnlyList<(string Sku, int Quantity)> items, CancellationToken cancellationToken = default)
    {
        if (items.Count == 0) throw new ShopException("EMPTY_ORDER", "No items.");
        var merged = new List<(string Sku, int Quantity)>();
        foreach (var (sku, qty) in items)
        {
            if (qty <= 0) throw new ArgumentOutOfRangeException(nameof(items));
            var i = merged.FindIndex(m => m.Sku == sku);
            if (i >= 0) merged[i] = (sku, merged[i].Quantity + qty); else merged.Add((sku, qty));
        }
        var picked = new List<(Product Product, int Quantity)>();
        foreach (var (sku, qty) in merged)
        {
            var p = _products.FindBySku(sku) ?? throw new ShopException("UNKNOWN_SKU", sku);
            if (p.Stock < qty) throw new ShopException("OUT_OF_STOCK", sku);
            picked.Add((p, qty));
        }
        var order = new Order { CustomerEmail = customerEmail, CreatedAt = _clock.UtcNow };
        foreach (var (p, qty) in picked)
        {
            p.Stock -= qty;
            _products.Save(p);
            order.Lines.Add(new OrderLine(p.Sku, qty, p.Price));
        }
        await _orders.SaveAsync(order, cancellationToken);
        return order;
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    static (OrderService, InMemoryProductRepository, InMemoryOrderRepository, CountingProductRepository) Make()
    {
        var p = new InMemoryProductRepository();
        p.Save(new Product { Sku = "AAA-0001", Name = "Pen", Price = new Money(2m, "USD"), Stock = 5 });
        p.Save(new Product { Sku = "BBB-0002", Name = "Ink", Price = new Money(7m, "USD"), Stock = 1 });
        var counting = new CountingProductRepository(p);
        var o = new InMemoryOrderRepository();
        var clock = new FixedClock(new DateTimeOffset(2026, 3, 1, 12, 0, 0, TimeSpan.Zero));
        return (new OrderService(o, counting, clock), p, o, counting);
    }

    public static async Task Run(TestKit t)
    {
        var (svc, p, o, counting) = Make();
        var order = await svc.PlaceOrderAsync("a@x.io", new[] { ("AAA-0001", 2), ("BBB-0002", 1), ("AAA-0001", 1) });
        t.Check(order.Lines.Count == 2, "same sku merged");
        t.Check(order.Lines[0].Sku == "AAA-0001" && order.Lines[0].Quantity == 3, "merged quantity, first order kept");
        t.Check(order.Lines[1].UnitPrice == new Money(7m, "USD"), "unit price from product");
        t.Check(p.FindBySku("AAA-0001")!.Stock == 2 && p.FindBySku("BBB-0002")!.Stock == 0, "stock subtracted");
        t.Check(counting.Saves == 2, "each changed product saved");
        t.Check(order.CreatedAt == new DateTimeOffset(2026, 3, 1, 12, 0, 0, TimeSpan.Zero), "created at from clock");
        t.Check(order.Status == OrderStatus.Pending && order.CustomerEmail == "a@x.io", "pending with email");
        t.Check(o.SaveCount == 1 && await o.GetAsync(order.Id) == order, "order saved once");

        var (svc2, p2, o2, _) = Make();
        await t.CodeAsync(() => svc2.PlaceOrderAsync("a@x.io", new[] { ("AAA-0001", 1), ("BBB-0002", 2) }), "OUT_OF_STOCK", "out of stock");
        t.Check(p2.FindBySku("AAA-0001")!.Stock == 5, "failed order changes no stock");
        t.Check(o2.SaveCount == 0, "failed order not saved");
        await t.CodeAsync(() => svc2.PlaceOrderAsync("a@x.io", new[] { ("AAA-0001", 4), ("AAA-0001", 2) }), "OUT_OF_STOCK", "merged quantity checked");
        t.Check(p2.FindBySku("AAA-0001")!.Stock == 5, "merged failure changes no stock");
        await t.CodeAsync(() => svc2.PlaceOrderAsync("a@x.io", new[] { ("AAA-0001", 1), ("ZZZ-9999", 1) }), "UNKNOWN_SKU", "unknown sku");
        t.Check(p2.FindBySku("AAA-0001")!.Stock == 5, "unknown sku changes no stock");
        await t.CodeAsync(() => svc2.PlaceOrderAsync("a@x.io", Array.Empty<(string, int)>()), "EMPTY_ORDER", "empty order");
        await t.ThrowsAsync<ArgumentOutOfRangeException>(() => svc2.PlaceOrderAsync("a@x.io", new[] { ("AAA-0001", 0) }), "zero quantity");
        using var cts = new CancellationTokenSource();
        cts.Cancel();
        await t.ThrowsAsync<OperationCanceledException>(() => svc2.PlaceOrderAsync("a@x.io", new[] { ("AAA-0001", 1) }, cts.Token), "token passed to SaveAsync");
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs05_cancel", lang="csharp", target="OrderCancellation.cs",
    spec="""Write `public sealed class OrderCancellation` in namespace `Shop` with constructor
`OrderCancellation(IOrderRepository orders, IProductRepository products)` and
`public Task CancelAsync(Guid orderId, CancellationToken cancellationToken = default)`.
- An unknown order throws `ShopException` code "NOT_FOUND".
- A Shipped order throws `ShopException` code "INVALID_STATE".
- An order that is already Cancelled is left alone: no stock change, no save.
- Otherwise, add each line's quantity back to its product's stock and save the product (skip lines whose
  product no longer exists), set the status to Cancelled and save the order.""",
    reference="""namespace Shop;
public sealed class OrderCancellation
{
    private readonly IOrderRepository _orders;
    private readonly IProductRepository _products;
    public OrderCancellation(IOrderRepository orders, IProductRepository products) { _orders = orders; _products = products; }

    public async Task CancelAsync(Guid orderId, CancellationToken cancellationToken = default)
    {
        var order = await _orders.GetAsync(orderId, cancellationToken) ?? throw new ShopException("NOT_FOUND", "No such order.");
        if (order.Status == OrderStatus.Cancelled) return;
        if (order.Status == OrderStatus.Shipped) throw new ShopException("INVALID_STATE", "Already shipped.");
        foreach (var line in order.Lines)
        {
            var p = _products.FindBySku(line.Sku);
            if (p is null) continue;
            p.Stock += line.Quantity;
            _products.Save(p);
        }
        order.Status = OrderStatus.Cancelled;
        await _orders.SaveAsync(order, cancellationToken);
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static async Task Run(TestKit t)
    {
        var p = new InMemoryProductRepository();
        p.Save(new Product { Sku = "AAA-0001", Name = "Pen", Price = new Money(2m, "USD"), Stock = 1 });
        var o = new InMemoryOrderRepository();
        var order = new Order { CustomerEmail = "a@x.io", Status = OrderStatus.Paid };
        order.Lines.Add(new OrderLine("AAA-0001", 3, new Money(2m, "USD")));
        order.Lines.Add(new OrderLine("GONE-0000", 1, new Money(1m, "USD")));
        await o.SaveAsync(order);
        var svc = new OrderCancellation(o, p);
        await svc.CancelAsync(order.Id);
        t.Check(order.Status == OrderStatus.Cancelled, "status cancelled");
        t.Check(p.FindBySku("AAA-0001")!.Stock == 4, "stock restored");
        t.Check(o.SaveCount == 2, "order saved");
        await svc.CancelAsync(order.Id);
        t.Check(p.FindBySku("AAA-0001")!.Stock == 4, "second cancel restores nothing");
        t.Check(o.SaveCount == 2, "second cancel saves nothing");
        var shipped = new Order { CustomerEmail = "a@x.io", Status = OrderStatus.Shipped };
        await o.SaveAsync(shipped);
        await t.CodeAsync(() => svc.CancelAsync(shipped.Id), "INVALID_STATE", "shipped");
        t.Check(shipped.Status == OrderStatus.Shipped, "shipped unchanged");
        await t.CodeAsync(() => svc.CancelAsync(Guid.NewGuid()), "NOT_FOUND", "unknown order");
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs06_state_machine", lang="csharp", target="OrderStateMachine.cs",
    spec="""Write `public static class OrderStateMachine` in namespace `Shop` with
`public static bool CanTransition(OrderStatus from, OrderStatus to)` and
`public static void Transition(Order order, OrderStatus to)`.
- Allowed moves are exactly: Pending→Paid, Pending→Cancelled, Paid→Shipped, Paid→Cancelled.
  Everything else (including staying in the same status) is not allowed.
- `Transition` sets `order.Status` when allowed, and otherwise throws `ShopException` code
  "INVALID_STATE" without changing the order.""",
    reference="""namespace Shop;
public static class OrderStateMachine
{
    public static bool CanTransition(OrderStatus from, OrderStatus to) => (from, to) switch
    {
        (OrderStatus.Pending, OrderStatus.Paid) => true,
        (OrderStatus.Pending, OrderStatus.Cancelled) => true,
        (OrderStatus.Paid, OrderStatus.Shipped) => true,
        (OrderStatus.Paid, OrderStatus.Cancelled) => true,
        _ => false,
    };

    public static void Transition(Order order, OrderStatus to)
    {
        if (!CanTransition(order.Status, to)) throw new ShopException("INVALID_STATE", $"{order.Status} -> {to}");
        order.Status = to;
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var allowed = new HashSet<(OrderStatus, OrderStatus)> {
            (OrderStatus.Pending, OrderStatus.Paid), (OrderStatus.Pending, OrderStatus.Cancelled),
            (OrderStatus.Paid, OrderStatus.Shipped), (OrderStatus.Paid, OrderStatus.Cancelled) };
        var all = Enum.GetValues<OrderStatus>();
        var ok = true;
        foreach (var a in all) foreach (var b in all)
            if (OrderStateMachine.CanTransition(a, b) != allowed.Contains((a, b))) { ok = false; Console.WriteLine($"  wrong: {a}->{b}"); }
        t.Check(ok, "transition table");
        var o = new Order { CustomerEmail = "a@x.io" };
        OrderStateMachine.Transition(o, OrderStatus.Paid);
        t.Check(o.Status == OrderStatus.Paid, "transition sets status");
        t.Code(() => OrderStateMachine.Transition(o, OrderStatus.Pending), "INVALID_STATE", "backwards move");
        t.Check(o.Status == OrderStatus.Paid, "failed move keeps status");
        t.Code(() => OrderStateMachine.Transition(o, OrderStatus.Paid), "INVALID_STATE", "same status");
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs07_top_skus", lang="csharp", target="OrderStats.cs",
    spec="""Write `public static class OrderStats` in namespace `Shop` with
`public static IReadOnlyList<(string Sku, int Quantity)> TopSkus(IEnumerable<Order> orders, int count)`.
- Sums the quantity per SKU over all orders that are not Cancelled.
- Sorted by quantity descending, then by SKU ascending using ordinal comparison; returns at most `count`.
- `count` below 0 throws `ArgumentOutOfRangeException`; 0 returns an empty list.""",
    reference="""namespace Shop;
public static class OrderStats
{
    public static IReadOnlyList<(string Sku, int Quantity)> TopSkus(IEnumerable<Order> orders, int count)
    {
        if (count < 0) throw new ArgumentOutOfRangeException(nameof(count));
        return orders.Where(o => o.Status != OrderStatus.Cancelled)
            .SelectMany(o => o.Lines)
            .GroupBy(l => l.Sku, StringComparer.Ordinal)
            .Select(g => (Sku: g.Key, Quantity: g.Sum(l => l.Quantity)))
            .OrderByDescending(x => x.Quantity).ThenBy(x => x.Sku, StringComparer.Ordinal)
            .Take(count).ToList();
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    static Order O(OrderStatus s, params (string, int)[] lines)
    {
        var o = new Order { CustomerEmail = "a@x.io", Status = s };
        foreach (var (sku, q) in lines) o.Lines.Add(new OrderLine(sku, q, new Money(1m, "USD")));
        return o;
    }

    public static Task Run(TestKit t)
    {
        var orders = new[] {
            O(OrderStatus.Paid, ("b-1", 2), ("a-1", 1)),
            O(OrderStatus.Pending, ("a-1", 1), ("C-1", 2)),
            O(OrderStatus.Cancelled, ("z-1", 50)),
            O(OrderStatus.Shipped, ("d-1", 3)) };
        var top = OrderStats.TopSkus(orders, 10);
        var got = string.Join(",", top.Select(x => $"{x.Sku}:{x.Quantity}"));
        t.Check(got == "d-1:3,C-1:2,a-1:2,b-1:2", "order and ordinal tie-break (got " + got + ")");
        t.Check(OrderStats.TopSkus(orders, 2).Count == 2, "count limits");
        t.Check(OrderStats.TopSkus(orders, 0).Count == 0, "zero count");
        t.Check(OrderStats.TopSkus(Array.Empty<Order>(), 3).Count == 0, "no orders");
        t.Throws<ArgumentOutOfRangeException>(() => OrderStats.TopSkus(orders, -1), "negative count");
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs08_format_money", lang="csharp", target="MoneyFormatter.cs",
    spec="""Write `public static class MoneyFormatter` in namespace `Shop` with `public static string Format(Money money)`.
- Format is the currency code, a space, then the amount with a comma thousands separator, a dot decimal
  separator and exactly 2 decimals: `USD 1,234.50`.
- Output must not depend on the machine's culture settings.
- Negative amounts put a minus sign before the currency: `-USD 5.00`.""",
    reference="""using System.Globalization;
namespace Shop;
public static class MoneyFormatter
{
    public static string Format(Money money)
    {
        var text = Math.Abs(money.Amount).ToString("N2", CultureInfo.InvariantCulture);
        return (money.Amount < 0 ? "-" : "") + money.Currency + " " + text;
    }
}""",
    tests="""using System.Globalization;
namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var saved = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = new CultureInfo("tr-TR");
            CultureInfo.CurrentUICulture = new CultureInfo("tr-TR");
            t.Check(MoneyFormatter.Format(new Money(1234.5m, "USD")) == "USD 1,234.50", "thousands and decimals under tr-TR (got " + MoneyFormatter.Format(new Money(1234.5m, "USD")) + ")");
            t.Check(MoneyFormatter.Format(new Money(0m, "EUR")) == "EUR 0.00", "zero");
            t.Check(MoneyFormatter.Format(new Money(-5m, "USD")) == "-USD 5.00", "negative (got " + MoneyFormatter.Format(new Money(-5m, "USD")) + ")");
            t.Check(MoneyFormatter.Format(new Money(1000000m, "TRY")) == "TRY 1,000,000.00", "millions");
        }
        finally { CultureInfo.CurrentCulture = saved; CultureInfo.CurrentUICulture = saved; }
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs09_sku_validator", lang="csharp", target="SkuValidator.cs",
    spec="""Write `public static class SkuValidator` in namespace `Shop` with `public static bool IsValid(string? sku)`.
- A valid SKU is exactly three uppercase ASCII letters A–Z, a hyphen, then exactly four ASCII digits 0–9,
  for example `ABC-1234`. Nothing may come before or after.
- `null` is not valid.""",
    reference="""namespace Shop;
public static class SkuValidator
{
    public static bool IsValid(string? sku)
    {
        if (sku is null || sku.Length != 8 || sku[3] != '-') return false;
        for (var i = 0; i < 3; i++) if (sku[i] < 'A' || sku[i] > 'Z') return false;
        for (var i = 4; i < 8; i++) if (sku[i] < '0' || sku[i] > '9') return false;
        return true;
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        t.Check(SkuValidator.IsValid("ABC-1234"), "valid");
        t.Check(SkuValidator.IsValid("ZZZ-0000"), "valid edge letters");
        foreach (var bad in new[] { null, "", "abc-1234", "AB-1234", "ABC-123", "ABC-12345", "ABC1234", " ABC-1234",
                                    "ABC-1234\\n", "ÇAB-1234", "ABC-١٢٣٤", "ABC_1234", "ABCD-1234" })
            t.Check(!SkuValidator.IsValid(bad), "rejects " + (bad is null ? "null" : "'" + bad.Replace("\\n", "\\\\n") + "'"));
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs10_csv_import", lang="csharp", target="CsvProductImporter.cs",
    spec="""Write `public static class CsvProductImporter` in namespace `Shop` with
`public static IReadOnlyList<Product> Parse(string csv)`.
- The first line must be exactly `sku,name,price,currency,stock`; otherwise throw `ShopException` code "BAD_HEADER".
- Each following line is one product. Lines may end with `\\n` or `\\r\\n`. Blank lines are skipped.
- A field may be wrapped in double quotes; a quoted field may contain commas, and `""` inside it is a
  literal double quote.
- `price` is a decimal with a dot separator, whatever the machine's culture. `stock` is a non-negative integer.
- A row with the wrong number of fields, an unparsable price or stock, or a negative stock throws
  `ShopException` code "BAD_ROW" whose message contains `line N`, where N is the 1-based line number
  in the input.""",
    reference="""using System.Globalization;
using System.Text;
namespace Shop;
public static class CsvProductImporter
{
    public static IReadOnlyList<Product> Parse(string csv)
    {
        var lines = csv.Split('\\n');
        if (lines.Length == 0 || lines[0].TrimEnd('\\r') != "sku,name,price,currency,stock")
            throw new ShopException("BAD_HEADER", "Bad header.");
        var result = new List<Product>();
        for (var i = 1; i < lines.Length; i++)
        {
            var line = lines[i].TrimEnd('\\r');
            if (line.Trim().Length == 0) continue;
            var f = Split(line);
            if (f.Count != 5
                || !decimal.TryParse(f[2], NumberStyles.Number, CultureInfo.InvariantCulture, out var price)
                || !int.TryParse(f[4], NumberStyles.Integer, CultureInfo.InvariantCulture, out var stock) || stock < 0)
                throw new ShopException("BAD_ROW", $"Bad row on line {i + 1}.");
            result.Add(new Product { Sku = f[0], Name = f[1], Price = new Money(price, f[3]), Stock = stock });
        }
        return result;
    }

    private static List<string> Split(string line)
    {
        var fields = new List<string>();
        var sb = new StringBuilder();
        var quoted = false;
        for (var i = 0; i < line.Length; i++)
        {
            var c = line[i];
            if (quoted)
            {
                if (c == '"' && i + 1 < line.Length && line[i + 1] == '"') { sb.Append('"'); i++; }
                else if (c == '"') quoted = false;
                else sb.Append(c);
            }
            else if (c == '"') quoted = true;
            else if (c == ',') { fields.Add(sb.ToString()); sb.Clear(); }
            else sb.Append(c);
        }
        fields.Add(sb.ToString());
        return fields;
    }
}""",
    tests="""using System.Globalization;
namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var saved = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = new CultureInfo("tr-TR");
            var csv = "sku,name,price,currency,stock\\r\\nAAA-0001,Pen,2.50,USD,10\\r\\n\\r\\nBBB-0002,\\"Ink, blue \\"\\"deluxe\\"\\"\\",12.00,EUR,0\\r\\n";
            var items = CsvProductImporter.Parse(csv);
            t.Check(items.Count == 2, "two products, blank line skipped");
            if (items.Count == 2)
            {
                t.Check(items[0].Sku == "AAA-0001" && items[0].Price == new Money(2.50m, "USD") && items[0].Stock == 10, "first row (culture-independent price)");
                t.Check(items[1].Name == "Ink, blue \\"deluxe\\"", "quoted name with comma and escaped quotes (got " + items[1].Name + ")");
                t.Check(items[1].Price.Currency == "EUR" && items[1].Stock == 0, "second row");
            }
            t.Check(CsvProductImporter.Parse("sku,name,price,currency,stock").Count == 0, "header only");
            t.Code(() => CsvProductImporter.Parse("sku,name,price\\nA,B,1"), "BAD_HEADER", "bad header");
            void Row(string body, string name)
            {
                try { CsvProductImporter.Parse("sku,name,price,currency,stock\\nAAA-0001,Pen,1.00,USD,1\\n" + body); t.Check(false, name + " (no exception)"); }
                catch (ShopException e) { t.Check(e.Code == "BAD_ROW" && e.Message.Contains("line 3"), name + " (" + e.Code + ": " + e.Message + ")"); }
                catch (Exception e) { t.Check(false, name + " (got " + e.GetType().Name + ")"); }
            }
            Row("BBB-0002,Ink,abc,USD,1", "bad price");
            Row("BBB-0002,Ink,1.00,USD,-1", "negative stock");
            Row("BBB-0002,Ink,1.00,USD", "too few fields");
            Row("BBB-0002,Ink,1.00,USD,1,extra", "too many fields");
        }
        finally { CultureInfo.CurrentCulture = saved; }
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs11_shipping", lang="csharp", target="ShippingCalculator.cs",
    spec="""Write `public static class ShippingCalculator` in namespace `Shop` with
`public static Money Cost(Order order, string countryCode)`.
- The cost is in the order's currency. An order with no lines throws `ShopException` code "EMPTY_ORDER";
  lines in different currencies throw code "CURRENCY_MISMATCH".
- `countryCode` is case-insensitive and may have surrounding spaces. Null, empty or whitespace throws `ArgumentException`.
- Rates: "TR" costs 3.00; "DE", "FR" and "NL" cost 7.50; every other country costs 15.00.
- Shipping is free (0) when the order subtotal is 50 or more and the country is TR, DE, FR or NL.""",
    reference="""namespace Shop;
public static class ShippingCalculator
{
    public static Money Cost(Order order, string countryCode)
    {
        if (string.IsNullOrWhiteSpace(countryCode)) throw new ArgumentException("Country required.", nameof(countryCode));
        if (order.Lines.Count == 0) throw new ShopException("EMPTY_ORDER", "Empty order.");
        var subtotal = Money.Zero(order.Lines[0].UnitPrice.Currency);
        foreach (var l in order.Lines) subtotal = subtotal.Add(l.Total);
        var c = countryCode.Trim().ToUpperInvariant();
        decimal rate = c switch { "TR" => 3.00m, "DE" or "FR" or "NL" => 7.50m, _ => 15.00m };
        var near = c is "TR" or "DE" or "FR" or "NL";
        if (near && subtotal.Amount >= 50m) rate = 0m;
        return new Money(rate, subtotal.Currency);
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    static Order O(decimal unit, int qty, string cur = "EUR")
    {
        var o = new Order { CustomerEmail = "a@x.io" };
        o.Lines.Add(new OrderLine("AAA-0001", qty, new Money(unit, cur)));
        return o;
    }

    public static Task Run(TestKit t)
    {
        t.Check(ShippingCalculator.Cost(O(10m, 1), "TR") == new Money(3.00m, "EUR"), "TR rate");
        t.Check(ShippingCalculator.Cost(O(10m, 1), " de ") == new Money(7.50m, "EUR"), "DE trimmed lowercase");
        t.Check(ShippingCalculator.Cost(O(10m, 1, "USD"), "US") == new Money(15.00m, "USD"), "other country, order currency");
        t.Check(ShippingCalculator.Cost(O(25m, 2), "nl").Amount == 0m, "free at exactly 50");
        t.Check(ShippingCalculator.Cost(O(49.99m, 1), "FR").Amount == 7.50m, "just under 50");
        t.Check(ShippingCalculator.Cost(O(100m, 1), "US").Amount == 15.00m, "no free shipping abroad");
        var tr = new Order { CustomerEmail = "a@x.io" };
        tr.Lines.Add(new OrderLine("AAA-0001", 1, new Money(30m, "EUR")));
        tr.Lines.Add(new OrderLine("BBB-0002", 1, new Money(20m, "EUR")));
        t.Check(ShippingCalculator.Cost(tr, "tr").Amount == 0m, "subtotal over lines");
        t.Code(() => ShippingCalculator.Cost(new Order { CustomerEmail = "a@x.io" }, "TR"), "EMPTY_ORDER", "empty order");
        var mixed = O(10m, 1);
        mixed.Lines.Add(new OrderLine("BBB-0002", 1, new Money(1m, "USD")));
        t.Code(() => ShippingCalculator.Cost(mixed, "TR"), "CURRENCY_MISMATCH", "mixed currency");
        t.Throws<ArgumentException>(() => ShippingCalculator.Cost(O(1m, 1), "  "), "blank country");
        t.Throws<ArgumentException>(() => ShippingCalculator.Cost(O(1m, 1), null!), "null country");
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs12_caching_repo", lang="csharp", target="CachingProductRepository.cs",
    spec="""Write `public sealed class CachingProductRepository : IProductRepository` in namespace `Shop` with
constructor `CachingProductRepository(IProductRepository inner)`.
- `FindBySku` asks `inner` only the first time for each SKU and then answers from a cache. A SKU that was
  not found is cached too (later lookups return null without asking `inner`).
- `Save` writes through to `inner` and updates the cache, so a later `FindBySku` returns the saved product
  without asking `inner`.
- `All` always delegates to `inner`.""",
    reference="""namespace Shop;
public sealed class CachingProductRepository : IProductRepository
{
    private readonly IProductRepository _inner;
    private readonly Dictionary<string, Product?> _cache = new(StringComparer.Ordinal);
    public CachingProductRepository(IProductRepository inner) => _inner = inner;

    public Product? FindBySku(string sku)
    {
        if (_cache.TryGetValue(sku, out var hit)) return hit;
        var found = _inner.FindBySku(sku);
        _cache[sku] = found;
        return found;
    }

    public IReadOnlyCollection<Product> All() => _inner.All();

    public void Save(Product product)
    {
        _inner.Save(product);
        _cache[product.Sku] = product;
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var mem = new InMemoryProductRepository();
        mem.Save(new Product { Sku = "AAA-0001", Name = "Pen", Price = new Money(2m, "USD"), Stock = 1 });
        var inner = new CountingProductRepository(mem);
        IProductRepository repo = new CachingProductRepository(inner);
        t.Check(repo.FindBySku("AAA-0001")?.Name == "Pen", "finds");
        repo.FindBySku("AAA-0001");
        t.Check(inner.Finds == 1, "second lookup cached (finds=" + inner.Finds + ")");
        t.Check(repo.FindBySku("ZZZ-9999") is null && repo.FindBySku("ZZZ-9999") is null, "miss returns null");
        t.Check(inner.Finds == 2, "miss cached (finds=" + inner.Finds + ")");
        var ink = new Product { Sku = "ZZZ-9999", Name = "Ink", Price = new Money(7m, "USD") };
        repo.Save(ink);
        t.Check(inner.Saves == 1 && mem.FindBySku("ZZZ-9999") == ink, "save writes through");
        t.Check(repo.FindBySku("ZZZ-9999") == ink && inner.Finds == 2, "save updates cache");
        repo.All(); repo.All();
        t.Check(inner.Alls == 2 && repo.All().Count == 2, "All delegates");
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs13_retry", lang="csharp", target="RetryPolicy.cs",
    spec="""Write `public static class RetryPolicy` in namespace `Shop` with
`public static Task<T> ExecuteAsync<T>(Func<CancellationToken, Task<T>> operation, int maxAttempts, CancellationToken cancellationToken = default)`.
- `maxAttempts` below 1 throws `ArgumentOutOfRangeException`.
- Calls `operation(cancellationToken)` up to `maxAttempts` times and returns the first successful result.
  No delay between attempts.
- Before each attempt, if the token is cancelled, throw `OperationCanceledException`.
- An `OperationCanceledException` thrown by the operation is never retried; it is rethrown.
- When every attempt fails, rethrow the last exception itself (same type, not wrapped).""",
    reference="""namespace Shop;
public static class RetryPolicy
{
    public static async Task<T> ExecuteAsync<T>(Func<CancellationToken, Task<T>> operation, int maxAttempts, CancellationToken cancellationToken = default)
    {
        if (maxAttempts < 1) throw new ArgumentOutOfRangeException(nameof(maxAttempts));
        for (var attempt = 1; ; attempt++)
        {
            cancellationToken.ThrowIfCancellationRequested();
            try { return await operation(cancellationToken); }
            catch (OperationCanceledException) { throw; }
            catch when (attempt < maxAttempts) { }
        }
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static async Task Run(TestKit t)
    {
        var calls = 0;
        var r = await RetryPolicy.ExecuteAsync(async ct => { await Task.Yield(); if (++calls < 3) throw new InvalidOperationException("x"); return 42; }, 3);
        t.Check(r == 42 && calls == 3, "succeeds on third attempt");
        calls = 0;
        try { await RetryPolicy.ExecuteAsync<int>(ct => { calls++; throw new TimeoutException("t" + calls); }, 2); t.Check(false, "should throw"); }
        catch (TimeoutException e) { t.Check(e.Message == "t2" && calls == 2, "rethrows last exception unwrapped (" + e.Message + ", calls=" + calls + ")"); }
        catch (Exception e) { t.Check(false, "wrong exception " + e.GetType().Name); }
        calls = 0;
        await t.ThrowsAsync<OperationCanceledException>(() => RetryPolicy.ExecuteAsync<int>(ct => { calls++; throw new OperationCanceledException(); }, 5), "cancel not retried");
        t.Check(calls == 1, "cancel attempted once (calls=" + calls + ")");
        using var cts = new CancellationTokenSource();
        cts.Cancel();
        calls = 0;
        await t.ThrowsAsync<OperationCanceledException>(() => RetryPolicy.ExecuteAsync(ct => { calls++; return Task.FromResult(1); }, 3, cts.Token), "cancelled token");
        t.Check(calls == 0, "no attempt with cancelled token");
        CancellationToken seen = default;
        using var live = new CancellationTokenSource();
        await RetryPolicy.ExecuteAsync(ct => { seen = ct; return Task.FromResult(1); }, 1, live.Token);
        t.Check(seen == live.Token, "token passed to operation");
        await t.ThrowsAsync<ArgumentOutOfRangeException>(() => RetryPolicy.ExecuteAsync(ct => Task.FromResult(1), 0), "zero attempts");
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs14_date_range", lang="csharp", target="OrderSearch.cs",
    spec="""Write `public static class OrderSearch` in namespace `Shop` with
`public static IReadOnlyList<Order> Between(IEnumerable<Order> orders, DateTimeOffset from, DateTimeOffset to)`.
- Returns orders whose `CreatedAt` is at or after `from` and before `to`, comparing points in time
  (values may have different UTC offsets).
- Sorted by `CreatedAt` ascending; orders with the same time keep their input order.
- `from` later than `to` throws `ArgumentException`.""",
    reference="""namespace Shop;
public static class OrderSearch
{
    public static IReadOnlyList<Order> Between(IEnumerable<Order> orders, DateTimeOffset from, DateTimeOffset to)
    {
        if (from > to) throw new ArgumentException("from is after to");
        return orders.Where(o => o.CreatedAt >= from && o.CreatedAt < to).OrderBy(o => o.CreatedAt).ToList();
    }
}""",
    tests="""namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var utc = TimeSpan.Zero; var ist = TimeSpan.FromHours(3);
        Order O(string email, DateTimeOffset at) => new Order { CustomerEmail = email, CreatedAt = at };
        var from = new DateTimeOffset(2026, 1, 1, 12, 0, 0, utc);
        var to = new DateTimeOffset(2026, 1, 2, 12, 0, 0, utc);
        var orders = new[] {
            O("late", new DateTimeOffset(2026, 1, 2, 14, 59, 0, ist)),
            O("edge-from", new DateTimeOffset(2026, 1, 1, 15, 0, 0, ist)),
            O("edge-to", new DateTimeOffset(2026, 1, 2, 15, 0, 0, ist)),
            O("before", new DateTimeOffset(2026, 1, 1, 14, 59, 0, ist)),
            O("same-a", new DateTimeOffset(2026, 1, 1, 18, 0, 0, utc)),
            O("same-b", new DateTimeOffset(2026, 1, 1, 21, 0, 0, ist)) };
        var got = string.Join(",", OrderSearch.Between(orders, from, to).Select(o => o.CustomerEmail));
        t.Check(got == "edge-from,same-a,same-b,late", "range by instant, stable sort (got " + got + ")");
        t.Check(OrderSearch.Between(orders, from, from).Count == 0, "empty range");
        t.Throws<ArgumentException>(() => OrderSearch.Between(orders, to, from), "from after to");
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs15_invoice", lang="csharp", target="InvoiceBuilder.cs",
    spec="""Write `public static class InvoiceBuilder` in namespace `Shop` with `public static string Build(Order order)`.
- One line per order line: `{Sku} x{Quantity} @ {unit price} = {line total} {Currency}`, e.g.
  `AAA-0001 x2 @ 10.25 = 20.50 USD`.
- Then a last line `TOTAL {sum} {Currency}`, e.g. `TOTAL 25.50 USD`.
- Amounts have exactly 2 decimals, a dot separator and no thousands separator, whatever the machine's culture.
- Lines are joined with `\\n`, with no trailing newline.
- No lines throws `ShopException` code "EMPTY_ORDER"; mixed currencies throw code "CURRENCY_MISMATCH".""",
    reference="""using System.Globalization;
namespace Shop;
public static class InvoiceBuilder
{
    public static string Build(Order order)
    {
        if (order.Lines.Count == 0) throw new ShopException("EMPTY_ORDER", "Empty order.");
        static string F(decimal d) => d.ToString("0.00", CultureInfo.InvariantCulture);
        var total = Money.Zero(order.Lines[0].UnitPrice.Currency);
        var lines = new List<string>();
        foreach (var l in order.Lines)
        {
            total = total.Add(l.Total);
            lines.Add($"{l.Sku} x{l.Quantity} @ {F(l.UnitPrice.Amount)} = {F(l.Total.Amount)} {l.UnitPrice.Currency}");
        }
        lines.Add($"TOTAL {F(total.Amount)} {total.Currency}");
        return string.Join("\\n", lines);
    }
}""",
    tests="""using System.Globalization;
namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var saved = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = new CultureInfo("de-DE");
            var o = new Order { CustomerEmail = "a@x.io" };
            o.Lines.Add(new OrderLine("AAA-0001", 2, new Money(10.25m, "USD")));
            o.Lines.Add(new OrderLine("BBB-0002", 1, new Money(1500m, "USD")));
            var got = InvoiceBuilder.Build(o);
            var want = "AAA-0001 x2 @ 10.25 = 20.50 USD\\nBBB-0002 x1 @ 1500.00 = 1500.00 USD\\nTOTAL 1520.50 USD";
            t.Check(got == want, "invoice text under de-DE (got " + got.Replace("\\n", " | ") + ")");
            t.Code(() => InvoiceBuilder.Build(new Order { CustomerEmail = "a@x.io" }), "EMPTY_ORDER", "empty");
            o.Lines.Add(new OrderLine("CCC-0003", 1, new Money(1m, "EUR")));
            t.Code(() => InvoiceBuilder.Build(o), "CURRENCY_MISMATCH", "mixed");
        }
        finally { CultureInfo.CurrentCulture = saved; }
        return Task.CompletedTask;
    }
}"""))

# ---------------------------------------------------------------------------------------------
T.append(Task(
    id="cs16_email", lang="csharp", target="EmailNormalizer.cs",
    spec="""Write `public static class EmailNormalizer` in namespace `Shop` with `public static string Normalize(string? email)`.
- Trim surrounding whitespace.
- The address must contain exactly one `@`, with a non-empty part before it and a domain after it.
  The domain must contain a `.` that is not its first or last character, and no whitespace is allowed anywhere.
- Return the local part unchanged and the domain lower-cased (culture-independent).
- Anything invalid, including null, throws `ArgumentException` (or a subclass).""",
    reference="""namespace Shop;
public static class EmailNormalizer
{
    public static string Normalize(string? email)
    {
        if (email is null) throw new ArgumentNullException(nameof(email));
        var e = email.Trim();
        var at = e.IndexOf('@');
        if (at <= 0 || at != e.LastIndexOf('@') || e.Any(char.IsWhiteSpace)) throw new ArgumentException("Invalid email.");
        var domain = e[(at + 1)..];
        var dot = domain.IndexOf('.');
        if (dot <= 0 || domain.EndsWith('.')) throw new ArgumentException("Invalid domain.");
        return e[..at] + "@" + domain.ToLowerInvariant();
    }
}""",
    tests="""using System.Globalization;
namespace Shop.Bench;
public static class TaskTests
{
    public static Task Run(TestKit t)
    {
        var saved = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = new CultureInfo("tr-TR");
            t.Check(EmailNormalizer.Normalize("  John.Doe@Example.COM ") == "John.Doe@example.com", "trim and lower domain");
            t.Check(EmailNormalizer.Normalize("a@MAIL.IO") == "a@mail.io", "culture-independent lower (got " + EmailNormalizer.Normalize("a@MAIL.IO") + ")");
            t.Check(EmailNormalizer.Normalize("x@sub.domain.org") == "x@sub.domain.org", "subdomain");
            foreach (var bad in new[] { null, "", "   ", "noat", "@x.io", "a@", "a@@x.io", "a@b@x.io", "a@nodot", "a@.io", "a@x.", "a b@x.io", "a@x .io" })
                t.Throws<ArgumentException>(() => EmailNormalizer.Normalize(bad), "rejects " + (bad ?? "null"));
        }
        finally { CultureInfo.CurrentCulture = saved; }
        return Task.CompletedTask;
    }
}"""))

TASKS = T
