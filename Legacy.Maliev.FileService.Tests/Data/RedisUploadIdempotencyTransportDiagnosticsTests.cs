using System.Diagnostics;
using System.Text.Json;
using DotNet.Testcontainers.Builders;
using DotNet.Testcontainers.Containers;
using Legacy.Maliev.FileService.Application.Interfaces;
using Legacy.Maliev.FileService.Data;
using StackExchange.Redis;
using StackExchange.Redis.Profiling;
using Xunit.Abstractions;

namespace Legacy.Maliev.FileService.Tests.Data;

// Isolated diagnostic only. Original lease/fencing tests are not replaced or changed.
public sealed class RedisUploadIdempotencyTransportDiagnosticsTests(ITestOutputHelper output) : IAsyncLifetime
{
    // xUnit v2 creates a fresh instance for every row. The observer is not
    // connected during fixture initialization or during cold acquisition.
    private readonly IContainer container = new ContainerBuilder("redis:8-alpine")
        .WithCommand("redis-server", "--slowlog-log-slower-than", "0", "--slowlog-max-len", "256")
        .WithPortBinding(6379, true)
        .WithWaitStrategy(Wait.ForUnixContainer().UntilInternalTcpPortIsAvailable(6379))
        .Build();
    private IConnectionMultiplexer? connection;

    public async Task InitializeAsync()
    {
        await container.StartAsync();
        connection = await ConnectionMultiplexer.ConnectAsync(
            $"{container.Hostname}:{container.GetMappedPublicPort(6379)},abortConnect=false");
    }

    public async Task DisposeAsync()
    {
        try
        {
            if (connection is not null)
            {
                await connection.CloseAsync();
                connection.Dispose();
            }
        }
        finally
        {
            await container.DisposeAsync();
        }
    }

    [Theory]
    [InlineData("cold")]
    [InlineData("ping")]
    [InlineData("ping-empty")]
    [InlineData("occupied")]
    public async Task FirstAcquire_ReportsBothSidesOfRedisConditionWait(string scenario)
    {
        const string identity = "DIAGNOSTIC-FIRST-ACQUIRE";
        const string fingerprint = "diagnostic-fingerprint";
        const string path = "orders/diagnostic";
        const string seededReservation = "occupied-reservation";
        RedisKey checkpoint = $"legacy:file:idempotency:v1:{identity}";
        RedisKey lease = $"legacy:file:idempotency:v1:{identity}:lease";
        var occupied = scenario == "occupied";

        var redis = connection!;
        var database = redis.GetDatabase();
        var phase = "connected";
        var timer = Stopwatch.StartNew();
        var probeTimings = new List<(string Phase, double Ms)>();
        var profile = new ProfilingSession(null);
        var profileEnabled = 0;
        redis.RegisterProfiler(() => Volatile.Read(ref profileEnabled) != 0 ? profile : null);
        string? failureType = null;
        string? resultState = null;
        long acquisitionServerAnchor = 0;
        double? acquisitionElapsedMs = null;
        RedisValue seededCheckpoint = RedisValue.Null;

        try
        {
            if (scenario != "cold")
            {
                phase = "ping";
                var ping = await database.PingAsync();
                probeTimings.Add((phase, ping.TotalMilliseconds));
            }
            if (scenario == "ping-empty" || occupied)
            {
                phase = "probe-empty-keys";
                Assert.False(await database.KeyExistsAsync(checkpoint));
                Assert.False(await database.KeyExistsAsync(lease));
                probeTimings.Add((phase, timer.Elapsed.TotalMilliseconds));
            }
            if (occupied)
            {
                phase = "seed-occupied-keys";
                seededCheckpoint = JsonSerializer.Serialize(new
                {
                    fingerprint,
                    reservationId = seededReservation,
                    state = "pending",
                    response = (object?)null,
                    effectivePath = path,
                });
                Assert.True(await database.StringSetAsync(checkpoint, seededCheckpoint, TimeSpan.FromHours(24)));
                Assert.True(await database.StringSetAsync(lease, seededReservation, TimeSpan.FromMinutes(1)));
                probeTimings.Add((phase, timer.Elapsed.TotalMilliseconds));
            }

            phase = "acquire";
            acquisitionServerAnchor = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
            Volatile.Write(ref profileEnabled, 1);
            var acquisitionTimer = Stopwatch.StartNew();
            UploadAcquireResult result;
            try
            {
                var store = new RedisUploadIdempotencyStore(redis);
                result = await store.AcquireAsync(identity, fingerprint, path, default);
            }
            finally
            {
                acquisitionElapsedMs = acquisitionTimer.Elapsed.TotalMilliseconds;
                Volatile.Write(ref profileEnabled, 0);
            }
            resultState = result.State.ToString();
            phase = "assert-result";
            Assert.Equal(occupied ? UploadAcquireState.InProgress : UploadAcquireState.Acquired, result.State);
            Assert.Equal(path, result.EffectivePath);
            if (occupied)
            {
                Assert.Equal(seededCheckpoint, await database.StringGetAsync(checkpoint));
                Assert.Equal(seededReservation, (string?)await database.StringGetAsync(lease));
            }
            else
            {
                Assert.NotNull(result.ReservationId);
                Assert.Equal(result.ReservationId, (string?)await database.StringGetAsync(lease));
            }
            phase = "complete";
        }
        catch (Exception failure)
        {
            failureType = failure.GetType().Name;
            throw;
        }
        finally
        {
            RedisSlowlogReadback.Sample[]? server = null;
            string? serverReadbackError = null;
            try
            {
                using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(15));
                var receipt = await container.ExecAsync(
                    ["redis-cli", "--json", "SLOWLOG", "GET", "128"], deadline.Token);
                if (receipt.ExitCode != 0)
                    serverReadbackError = "RedisCliNonZeroExit";
                else
                    server = RedisSlowlogReadback.Parse(receipt.Stdout, acquisitionServerAnchor);
            }
            catch (Exception failure)
            {
                serverReadbackError = failure.GetType().Name;
            }
            try
            {
                var client = profile.FinishProfiling().Take(24).Select(command => new
                {
                    command = command.Command,
                    preSendMs = command.EnqueuedToSending.TotalMilliseconds,
                    responseMs = command.SentToResponse.TotalMilliseconds,
                }).ToArray();
                output.WriteLine(JsonSerializer.Serialize(new
                {
                    diagnostic = "redis-condition-server-and-client",
                    scenario,
                    phase,
                    failureType,
                    resultState,
                    acquisitionServerAnchor,
                    acquisitionElapsedMs,
                    connected = redis.IsConnected,
                    probes = probeTimings.Select(p => new { phase = p.Phase, ms = p.Ms }),
                    fiveSecondAbortSignature = client.Any(command =>
                        command.command == "UNWATCH" && command.preSendMs >= 4500),
                    client,
                    server,
                    serverReadbackError,
                }));
            }
            catch (Exception diagnosticFailure) when (failureType is not null)
            {
                // Never replace an original acquisition timeout with supplemental
                // serializer, profile, or output failure.
                try { output.WriteLine($"Supplemental diagnostic failed: {diagnosticFailure.GetType().Name}"); }
                catch { }
            }
            if (failureType is null)
            {
                Assert.True(serverReadbackError is null && server is not null, "Missing sanitized Redis server evidence.");
                var transaction = server!.SkipWhile(sample => sample.Command != "WATCH")
                    .Where(sample => sample.Command is "WATCH" or "EXISTS" or "MULTI" or "UNWATCH")
                    .Select(sample => sample.Command)
                    .ToArray();
                Assert.Equal(new[] { "WATCH", "EXISTS", "WATCH", "EXISTS", occupied ? "UNWATCH" : "MULTI" }, transaction);
            }
        }
    }
}
