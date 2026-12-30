# Instant quotation files API v1

This Web-facing API creates an upload session, streams one CAD file at a time, and finalizes selected clean files for a quotation request. FileService returns file and link authority only. GeometryService and the quotation backend own authoritative geometry/DFM analysis and quotation decisions; FileService never calculates geometry, DFM, or price. This API has no price, amount, currency, or quotation-calculation fields.

All JSON property names are camelCase. Customer filenames are metadata only and never become storage object basenames. Temporary private object names, storage credentials, browser/service credentials, stack traces, and dependency details are never returned. The finalized bucket and objectName coordinates are returned only on this authenticated FileService-to-BFF boundary so the BFF can create the existing QuotationRequest file link; the BFF must never return those coordinates to a browser or public client. The `sessionToken` is an opaque, time-limited capability returned only when its session is created.

## Authentication and browser boundary

Browsers do not call FileService and never receive a FileService JWT, service credential, Google credential, bucket, or object name. The browser calls the same-origin Web BFF using the Web application's anonymous or member session and normal request-forgery protections.

- For both anonymous and member workflows, the BFF calls FileService with the Web service's short-lived platform JWT. Session creation, upload, and finalization require `legacy-file.uploads.create`; removal requires `legacy-file.uploads.delete`; a protected content read requires `legacy-file.uploads.read`. The current Web integration does not delegate the member subject to FileService.
- FileService binds the upload session to that Web service identity and the opaque quote-session capability. The BFF separately retains and binds the capability in server-side session state for the correct anonymous or member Web session.
- The BFF proxies upload, removal, finalization, and any protected content read. It binds the FileService session to the same Web quote session and does not place `X-Quote-Session-Token` in browser storage or URLs.
- Google Cloud Storage uses ADC/Workload Identity only inside FileService. Neither Web nor a browser supplies Google credentials.

## Create a session

`POST /file/v1/instant-quotation/sessions`

Success: `201 Created`

```json
{
  "sessionId": "11111111-1111-1111-1111-111111111111",
  "sessionToken": "opaque-session-capability",
  "expiresAt": "2026-07-18T12:00:00+00:00",
  "maxUploadBytes": 104857600,
  "maxFilesPerSession": 100,
  "supportedExtensions": [".stl", ".obj", ".3mf", ".step", ".stp", ".iges", ".igs", ".glb", ".gltf"]
}
```

The BFF keeps the token only for the active quote-upload workflow. It proves ownership for upload, removal, and finalization calls and cannot be recovered later. A session accepts at most 100 file reservations; an identical idempotent retry does not consume another slot.

## Upload one file

`POST /file/v1/instant-quotation/sessions/{sessionId}/files`

Required headers:

- `X-Quote-Session-Token`: the token returned when the session was created.
- `Idempotency-Key`: a caller-generated key unique to this upload operation.
- `X-Content-SHA256`: the hexadecimal SHA-256 digest of the exact file bytes.
- `Content-Type: multipart/form-data; boundary=...`

The multipart body must contain exactly one part named `files`. The file is streamed; the endpoint does not use `IFormFile` buffering. End-of-file validates the terminal multipart boundary before storage acceptance can become `clean`, so zero parts, extra parts, a different field name, an empty file, or an invalid digest is rejected without an accepted object.

Upload progress is the number of request-body bytes observed by the browser or BFF while sending this request. FileService does not expose a separate progress endpoint or publish server-side progress state.

This is the normative multipart example represented by generated OpenAPI. The example file bytes are exactly `solid example\nendsolid example\n` in UTF-8, whose SHA-256 is shown below; production callers send the exact selected file bytes and their matching digest.

```http
POST /file/v1/instant-quotation/sessions/11111111-1111-1111-1111-111111111111/files HTTP/1.1
Authorization: Bearer <web-service-token>
X-Quote-Session-Token: <opaque-session-capability>
Idempotency-Key: upload-2222222222222222
X-Content-SHA256: dd75bf848e9a50028634377f2fad2b571fdd40b0461ee62359a95e27bbc62498
Content-Type: multipart/form-data; boundary=quote-boundary

--quote-boundary
Content-Disposition: form-data; name="files"; filename="customer-part.stl"
Content-Type: model/stl

solid example
endsolid example
--quote-boundary--
```

Success: `201 Created`

```json
{
  "fileId": "22222222-2222-2222-2222-222222222222",
  "fileName": "customer-part.stl",
  "contentType": "model/stl",
  "sizeBytes": 123456,
  "sha256": "8f0d...64-hex-characters",
  "status": "clean"
}
```

New uploads may not exceed 104,857,600 bytes (100 MiB). Files accepted before this limit changed remain readable and recoverable up to their original 200 MiB ceiling. Supported extensions, matched case-insensitively, are exactly `.stl`, `.obj`, `.3mf`, `.step`, `.stp`, `.iges`, `.igs`, `.glb`, and `.gltf`.

The declared part media type must match this matrix. `application/octet-stream` is also accepted for every listed extension because browsers do not consistently identify CAD formats.

| Extension | Accepted declared media types |
|---|---|
| `.stl` | `model/stl`, `application/sla`, `application/vnd.ms-pki.stl`, `application/octet-stream` |
| `.obj` | `model/obj`, `text/plain`, `application/x-tgif`, `application/octet-stream` |
| `.3mf` | `application/vnd.ms-package.3dmanufacturing-3dmodel+xml`, `application/octet-stream` |
| `.step`, `.stp` | `model/step`, `application/step`, `application/octet-stream` |
| `.iges`, `.igs` | `model/iges`, `application/iges`, `application/octet-stream` |
| `.glb` | `model/gltf-binary`, `application/octet-stream` |
| `.gltf` | `model/gltf+json`, `application/octet-stream` |

Retrying an identical upload while its reservation is active returns `409 upload_in_progress`. After the configured operation lease expires, an identical upload retry can claim the stale PostgreSQL `xmin` version atomically and reconcile the exact object generation before resuming work. When enabled, background reconciliation checks the digest, signature, and scanner result before admitting recovered content from stale `pending`, `uploaded`, or `unknown` records. Deletion always requires an exact stored generation.

## Read an admitted clean upload

`GET /file/v1/instant-quotation/sessions/{sessionId}/files/{fileId}/content`

This server-to-server endpoint requires the Web service's authenticated platform JWT with `legacy-file.uploads.read` and the same `X-Quote-Session-Token` capability used for upload. It does not accept a bucket, object name, generation, customer filename, or signed URL from the caller. The BFF must separately bind its own browser session to this FileService session before invoking it; browsers never call this route or receive its platform JWT or quote-session capability.

Only an unexpired, owner-matched session and an exact session-owned `clean` file may be read. FileService downloads only the recorded private object generation, bounds the download by its persisted size and the 200 MiB historical stored-file limit, verifies exact length and SHA-256, and rechecks session and PostgreSQL file state before returning bytes. New uploads are capped at 100 MiB. Finalized, removed, pending, and missing files are not readable through this route. A concurrent state/version change rejects the read. This is a byte-access contract only: it does not authorize geometry, simulation, DFM, or pricing decisions.

Success is `200 OK` with the previously validated media type, binary content, `Cache-Control: no-store`, and `X-Content-Type-Options: nosniff`. The BFF should close the stream promptly and must not cache or publish the bytes. Authentication, permission, capability, and dependency failures use the same stable problem contract as the other routes; a missing file is indistinguishable from a foreign file.

If the content read returns `503 dependency_unavailable`, the problem response also carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

## Finalize selected files

`POST /file/v1/instant-quotation/sessions/{sessionId}/finalizations`

Required headers are `X-Quote-Session-Token` and `Idempotency-Key`.

```json
{
  "quotationRequestId": 417,
  "fileIds": ["22222222-2222-2222-2222-222222222222"]
}
```

Success: `200 OK`

```json
{
  "quotationRequestId": 417,
  "files": [
    {
      "fileId": "22222222-2222-2222-2222-222222222222",
      "bucket": "private-upload-bucket",
      "objectName": "instant-quotation/417/22222222222222222222222222222222.stl",
      "fileName": "customer-part.stl",
      "contentType": "model/stl",
      "sizeBytes": 123456,
      "sha256": "8f0d...64-hex-characters",
      "status": "finalized"
    }
  ]
}
```

Only file IDs owned by the same unexpired session and already recorded clean can be finalized. A file or token from another session is rejected without disclosing whether that resource exists.

`quotationRequestId` is a required positive JSON integer. It is the authoritative legacy `Request.ID` created by QuotationRequestService and later stored unchanged as `RequestFile.RequestID`. At the Web checkpoint, Web first creates the legacy quotation request, reads that returned integer ID, and passes the same value unchanged to this finalization endpoint. FileService uses it only to bind and idempotently finalize the selected files.

The value is not a UUID, quote-session ID, hash, string encoding, submission identifier, or FileService-generated identifier. Web and FileService must not derive or substitute another value. The legacy database remains the source of truth for `Request.ID` and `RequestFile.RequestID`; this API does not write, migrate, or otherwise alter that legacy database.

`bucket` and `objectName` are server-only linking coordinates for the BFF's existing QuotationRequest integration. They are not download URLs or public object identifiers and must be removed from any browser-facing response. Replacing these coordinates with an opaque cross-service link requires a coordinated QuotationRequest API change and is outside this compatibility contract.

## Remove a pre-finalization file

`DELETE /file/v1/instant-quotation/sessions/{sessionId}/files/{fileId}`

Required header: `X-Quote-Session-Token`.

Required platform permission: `legacy-file.uploads.delete`. The three POST operations use `legacy-file.uploads.create`.

A `204 No Content` response confirms removal from the session. Temporary object cleanup may still be pending when an authorized retry returns 204.

| Recorded file state | Removal result |
|---|---|
| `clean`, `failed`, `unknown` | Save `removed` first. If a temporary object generation is recorded, conditionally delete that exact generation and save the cleanup result. If the recorded generation is already absent, the storage deletion counts as successful. Return 204 on success. |
| `removed` | Return 204 without another storage operation. |
| `pending`, `uploaded` | Return `409 upload_in_progress` without changing the file or deleting the object. Wait for the upload to finish before retrying DELETE. |
| `finalized` | Return 403 `session_forbidden`; never delete a file already linked to a quotation request. |

An HTTP request abort cancels the in-flight operation through the request cancellation token. It is not converted to a 2xx response or a definitive failed state. Cancellation does not undo a removal that was already saved. If the durable outcome is ambiguous, retry the identical operation using its original idempotency key where that route requires one.

If the conditional deletion or the cleanup update fails after removal for a reason other than cancellation, FileService returns `503 dependency_unavailable`. When background cleanup is enabled, a later sweep can retry the recorded generation once the file record has been inactive for at least the configured operation lease (`OperationLeaseTimeout`). Retry DELETE with backoff to confirm removal from the session.

For every DELETE retry, including after `409 upload_in_progress` or `503 outcome_unknown`, use the same session, file and `X-Quote-Session-Token`. The shared problem detail mentions an idempotency key. DELETE has no `Idempotency-Key` header.

## Errors

Errors use `application/problem+json` and RFC ProblemDetails with a stable `code` extension. Titles and details are safe public text.

| Status | `code` | Meaning |
|---:|---|---|
| 400 | `validation_error` | Headers, filename metadata, multipart shape, digest syntax, or selection is invalid. |
| 401 | `platform_authentication_required` | The caller has no accepted authenticated platform identity. |
| 403 | `permission_forbidden` | The authenticated platform identity lacks the required create, read or delete permission. |
| 403 | `session_forbidden` | The session or file cannot be authorized for this operation. This includes attempts to remove a finalized file. |
| 409 | `idempotency_conflict` | The same idempotency key was already bound to a different request fingerprint. |
| 409 | `upload_in_progress` | An identical upload or finalization is in progress, or DELETE targets a `pending` or `uploaded` file. |
| 413 | `payload_too_large` | Actual streamed file bytes exceed 100 MiB. |
| 415 | `unsupported_media_type` | The declared media type is invalid, unsupported, or mismatched with the extension. |
| 422 | `unsafe_content` | The file signature, digest, or malware scan made the upload unsafe to accept. |
| 503 | `dependency_unavailable` | Required storage, scanning, or durable state is temporarily unavailable. |
| 503 | `outcome_unknown` | A failure left an ambiguous result that requires identical replay. |

Every problem has this exact shape; generated OpenAPI publishes a named example for every code reachable by each operation.

```json
{
  "type": "https://docs.maliev.com/problems/idempotency_conflict",
  "title": "Idempotency replay conflict",
  "status": 409,
  "detail": "The idempotency key is already associated with a different request.",
  "code": "idempotency_conflict"
}
```

Authentication also produces `WWW-Authenticate: Bearer`. Permission denial uses `permission_forbidden`; a valid platform caller that cannot prove ownership of a particular session receives `session_forbidden` instead.

## Ownership and retry rules

- Treat `sessionToken` and every idempotency key as secrets; keep the session token at the BFF and do not put either value in URLs or logs.
- Retry an interrupted upload or finalization with the same session, token, idempotency key, and identical request content.
- An identical completed retry returns the recorded result. Reusing a key with changed bytes, digest, metadata, quotation request, or file selection returns `idempotency_conflict`.
- For `outcome_unknown`, retry the identical request. Reuse the original idempotency key for upload or finalization. Follow the [removal instructions](#remove-a-pre-finalization-file) for DELETE.
- For `dependency_unavailable`, retry with backoff. Cancellation is driven by the HTTP request abort token, remains a request abort, and is not rewritten as a successful or definitive failed outcome.
