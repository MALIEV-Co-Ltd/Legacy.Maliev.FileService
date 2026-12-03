using System.Text.Json;

namespace Legacy.Maliev.FileService.Tests.Data;

internal static class RedisSlowlogReadback
{
    internal sealed record Sample(long Id, long ServerSecond, long ExecutionMicroseconds, string Command);

    internal static Sample[] Parse(string stdout, long notBefore)
    {
        // SLOWLOG GET returns newest first and includes arguments and client fields.
        // Retain only timestamp, execution duration, and a known command name.
        using var doc = JsonDocument.Parse(stdout);
        var rows = new List<Sample>();
        foreach (var row in doc.RootElement.EnumerateArray())
        {
            if (row.ValueKind != JsonValueKind.Array || row.GetArrayLength() < 4 ||
                row[3].ValueKind != JsonValueKind.Array || row[3].GetArrayLength() == 0)
                throw new JsonException("Unexpected SLOWLOG row.");

            var second = row[1].GetInt64();
            if (second < notBefore)
                continue;
            var command = row[3][0].GetString()?.ToUpperInvariant();
            if (command is not ("PING" or "WATCH" or "EXISTS" or "MULTI" or "SET" or "UNWATCH" or "GET"))
                continue;

            rows.Add(new(row[0].GetInt64(), second, row[2].GetInt64(), command));
        }
        return rows.OrderBy(x => x.Id).ToArray();
    }
}
