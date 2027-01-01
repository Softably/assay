var kit = new Shop.Bench.TestKit();
try { await Shop.Bench.TaskTests.Run(kit); }
catch (Exception e) { kit.Failed++; Console.WriteLine("CRASH: " + e.GetType().Name + ": " + e.Message); }
Console.WriteLine($"passed={kit.Passed} failed={kit.Failed}");
return kit.Failed == 0 && kit.Passed > 0 ? 0 : 1;
