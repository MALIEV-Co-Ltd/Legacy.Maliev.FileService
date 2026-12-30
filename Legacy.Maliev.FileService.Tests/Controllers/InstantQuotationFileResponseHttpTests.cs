using System.Net;
using System.Security.Claims;
using System.Text.Encodings.Web;
using System.Text.Json;
using Asp.Versioning;
using Legacy.Maliev.FileService.Api.Authorization;
using Legacy.Maliev.FileService.Api.Controllers;
using Legacy.Maliev.FileService.Api.Http;
using Legacy.Maliev.FileService.Application.Interfaces;
using Legacy.Maliev.FileService.Application.Models;
using Maliev.Aspire.ServiceDefaults.Authorization;
using Microsoft.AspNetCore.Authentication;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using Moq;

namespace Legacy.Maliev.FileService.Tests.Controllers;

/// <summary>Checks the public errors returned by the separate quotation file removal and content routes.</summary>
public sealed class InstantQuotationFileResponseHttpTests
{
    private static readonly Guid SessionId = Guid.Parse("1662f86b-f41c-4146-a508-bac890612f36");
    private static readonly Guid FileId = Guid.Parse("49bb7d6a-0942-4bd1-a0f7-6e2f3c577370");
    private static readonly InstantQuoteOwner Owner = new("fixture|customer", true);
    private const string SessionHeader = "synthetic-session";
    private const string InternalDetail = "internal fixture detail";
    private static string Route => $"/file/v1/instant-quotation/sessions/{SessionId}/files/{FileId}";

    /// <summary>Removing a pending upload returns a retryable conflict without reporting successful deletion.</summary>
    [Fact]
    public async Task Remove_PendingUploadReturnsConflictWithoutRetry()
    {
        var service = new Mock<IInstantQuoteFileService>(MockBehavior.Strict);
        service.Setup(value => value.RemoveAsync(SessionId, Owner, SessionHeader, FileId, It.IsAny<CancellationToken>()))
            .ThrowsAsync(new InstantQuoteUploadInProgressException(InternalDetail));
        await using var app = await StartAsync(service.Object, FilePermissions.Delete);
        using var client = app.GetTestClient();
        client.DefaultRequestHeaders.Add("X-Quote-Session-Token", SessionHeader);

        using var response = await client.DeleteAsync(Route);

        await AssertProblemAsync(response, HttpStatusCode.Conflict, "upload_in_progress",
            "Instant quotation operation is in progress", "Retry the identical request with the same idempotency key.");
        service.Verify(value => value.RemoveAsync(SessionId, Owner, SessionHeader, FileId, It.IsAny<CancellationToken>()), Times.Once);
        service.VerifyNoOtherCalls();
    }

    /// <summary>A temporarily unavailable content read preserves the private response headers and returns a problem.</summary>
    [Fact]
    public async Task ReadClean_UnavailableReturnsServiceUnavailableWithPrivateHeaders()
    {
        var service = new Mock<IInstantQuoteFileService>(MockBehavior.Strict);
        service.Setup(value => value.ReadCleanAsync(SessionId, Owner, SessionHeader, FileId, It.IsAny<CancellationToken>()))
            .ThrowsAsync(new InstantQuoteDependencyUnavailableException(InternalDetail));
        await using var app = await StartAsync(service.Object, FilePermissions.Read);
        using var client = app.GetTestClient();
        client.DefaultRequestHeaders.Add("X-Quote-Session-Token", SessionHeader);

        using var response = await client.GetAsync($"{Route}/content");

        await AssertProblemAsync(response, HttpStatusCode.ServiceUnavailable, "dependency_unavailable",
            "Instant quotation upload is unavailable", "A required upload dependency is temporarily unavailable.");
        Assert.True(response.Headers.CacheControl?.NoStore);
        Assert.Equal("nosniff", Assert.Single(response.Headers.GetValues("X-Content-Type-Options")));
        service.Verify(value => value.ReadCleanAsync(SessionId, Owner, SessionHeader, FileId, It.IsAny<CancellationToken>()), Times.Once);
        service.VerifyNoOtherCalls();
    }

    private static async Task AssertProblemAsync(HttpResponseMessage response, HttpStatusCode status, string code, string title, string detail)
    {
        Assert.Equal(status, response.StatusCode);
        Assert.Equal("application/problem+json", response.Content.Headers.ContentType?.MediaType);
        var body = await response.Content.ReadAsStringAsync();
        Assert.DoesNotContain(InternalDetail, body, StringComparison.Ordinal);
        Assert.DoesNotContain(SessionHeader, body, StringComparison.Ordinal);
        using var document = JsonDocument.Parse(body);
        var problem = document.RootElement;
        Assert.Equal((int)status, problem.GetProperty("status").GetInt32());
        Assert.Equal(code, problem.GetProperty("code").GetString());
        Assert.Equal($"https://docs.maliev.com/problems/{code}", problem.GetProperty("type").GetString());
        Assert.Equal(title, problem.GetProperty("title").GetString());
        Assert.Equal(detail, problem.GetProperty("detail").GetString());
    }

    private static async Task<WebApplication> StartAsync(IInstantQuoteFileService service, string permission)
    {
        var builder = WebApplication.CreateBuilder();
        builder.WebHost.UseTestServer();
        builder.Services.AddApiVersioning(options => options.ApiVersionReader = new UrlSegmentApiVersionReader()).AddMvc();
        builder.Services.AddControllers().AddApplicationPart(typeof(InstantQuotationFilesController).Assembly);
        builder.Services.AddAuthentication(permission).AddScheme<AuthenticationSchemeOptions, FixtureIdentity>(permission, _ => { });
        builder.Services.AddAuthorization(options => options.AddPolicy(new RequirePermissionAttribute(permission).Policy!,
            policy => policy.RequireAuthenticatedUser().RequireClaim("permission", permission)));
        builder.Services.AddSingleton(service);
        builder.Services.AddSingleton(Mock.Of<IInstantQuoteMultipartReader>(MockBehavior.Strict));
        var app = builder.Build();
        app.UseRouting();
        app.UseAuthentication();
        app.UseAuthorization();
        app.MapControllers();
        await app.StartAsync();
        return app;
    }

    private sealed class FixtureIdentity(IOptionsMonitor<AuthenticationSchemeOptions> options, ILoggerFactory logger, UrlEncoder encoder)
        : AuthenticationHandler<AuthenticationSchemeOptions>(options, logger, encoder)
    {
        protected override Task<AuthenticateResult> HandleAuthenticateAsync()
        {
            var identity = new ClaimsIdentity(
                [new Claim("iss", "fixture"), new Claim("sub", "customer"), new Claim("permission", Scheme.Name)], Scheme.Name);
            return Task.FromResult(AuthenticateResult.Success(new AuthenticationTicket(new ClaimsPrincipal(identity), Scheme.Name)));
        }
    }
}
