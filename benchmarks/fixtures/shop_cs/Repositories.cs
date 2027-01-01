namespace Shop;

public interface IClock
{
    DateTimeOffset UtcNow { get; }
}

public interface IProductRepository
{
    Product? FindBySku(string sku);
    IReadOnlyCollection<Product> All();
    void Save(Product product);
}

public interface IOrderRepository
{
    Task<Order?> GetAsync(Guid id, CancellationToken cancellationToken = default);
    Task SaveAsync(Order order, CancellationToken cancellationToken = default);
    Task<IReadOnlyList<Order>> ListByCustomerAsync(string customerEmail, CancellationToken cancellationToken = default);
}

public sealed class InMemoryProductRepository : IProductRepository
{
    private readonly Dictionary<string, Product> _items = new(StringComparer.Ordinal);
    public Product? FindBySku(string sku) => _items.GetValueOrDefault(sku);
    public IReadOnlyCollection<Product> All() => _items.Values.ToList();
    public void Save(Product product) => _items[product.Sku] = product;
}

public sealed class InMemoryOrderRepository : IOrderRepository
{
    private readonly Dictionary<Guid, Order> _items = new();
    public int SaveCount { get; private set; }

    public Task<Order?> GetAsync(Guid id, CancellationToken cancellationToken = default)
        => Task.FromResult(_items.GetValueOrDefault(id));

    public Task SaveAsync(Order order, CancellationToken cancellationToken = default)
    {
        cancellationToken.ThrowIfCancellationRequested();
        _items[order.Id] = order;
        SaveCount++;
        return Task.CompletedTask;
    }

    public Task<IReadOnlyList<Order>> ListByCustomerAsync(string customerEmail, CancellationToken cancellationToken = default)
        => Task.FromResult<IReadOnlyList<Order>>(_items.Values.Where(o => o.CustomerEmail == customerEmail).ToList());
}
