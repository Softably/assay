namespace Shop.Bench;

public sealed class TestKit
{
    public int Passed;
    public int Failed;

    public void Check(bool condition, string name)
    {
        if (condition) { Passed++; return; }
        Failed++;
        Console.WriteLine("FAIL: " + name);
    }

    public void Throws<TException>(Action action, string name) where TException : Exception
    {
        try { action(); Check(false, name + " (no exception)"); }
        catch (TException) { Passed++; }
        catch (Exception e) { Check(false, name + " (got " + e.GetType().Name + ")"); }
    }

    public async Task ThrowsAsync<TException>(Func<Task> action, string name) where TException : Exception
    {
        try { await action(); Check(false, name + " (no exception)"); }
        catch (TException) { Passed++; }
        catch (Exception e) { Check(false, name + " (got " + e.GetType().Name + ")"); }
    }

    public void Code(Action action, string code, string name)
    {
        try { action(); Check(false, name + " (no exception)"); }
        catch (ShopException e) { Check(e.Code == code, name + " (code " + e.Code + ")"); }
        catch (Exception e) { Check(false, name + " (got " + e.GetType().Name + ")"); }
    }

    public async Task CodeAsync(Func<Task> action, string code, string name)
    {
        try { await action(); Check(false, name + " (no exception)"); }
        catch (ShopException e) { Check(e.Code == code, name + " (code " + e.Code + ")"); }
        catch (Exception e) { Check(false, name + " (got " + e.GetType().Name + ")"); }
    }
}

public sealed class FixedClock : IClock
{
    public FixedClock(DateTimeOffset now) => UtcNow = now;
    public DateTimeOffset UtcNow { get; set; }
}

public sealed class CountingProductRepository : IProductRepository
{
    private readonly IProductRepository _inner;
    public CountingProductRepository(IProductRepository inner) => _inner = inner;
    public int Finds, Alls, Saves;
    public Product? FindBySku(string sku) { Finds++; return _inner.FindBySku(sku); }
    public IReadOnlyCollection<Product> All() { Alls++; return _inner.All(); }
    public void Save(Product product) { Saves++; _inner.Save(product); }
}
