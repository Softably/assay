namespace Shop;

public enum OrderStatus { Pending, Paid, Shipped, Cancelled }

public sealed record Money(decimal Amount, string Currency)
{
    public static Money Zero(string currency) => new(0m, currency);

    public Money Add(Money other)
    {
        if (other.Currency != Currency)
            throw new ShopException("CURRENCY_MISMATCH", $"Cannot add {other.Currency} to {Currency}.");
        return this with { Amount = Amount + other.Amount };
    }

    public Money Multiply(decimal factor) => this with { Amount = Amount * factor };
}

public sealed class Product
{
    public required string Sku { get; init; }
    public required string Name { get; init; }
    public required Money Price { get; init; }
    public int Stock { get; set; }
}

public sealed record OrderLine(string Sku, int Quantity, Money UnitPrice)
{
    public Money Total => UnitPrice.Multiply(Quantity);
}

public sealed class Order
{
    public Guid Id { get; init; } = Guid.NewGuid();
    public required string CustomerEmail { get; init; }
    public List<OrderLine> Lines { get; } = new();
    public OrderStatus Status { get; set; } = OrderStatus.Pending;
    public DateTimeOffset CreatedAt { get; init; } = DateTimeOffset.UtcNow;
}

public sealed class ShopException : Exception
{
    public ShopException(string code, string message) : base(message) => Code = code;
    public string Code { get; }
}
