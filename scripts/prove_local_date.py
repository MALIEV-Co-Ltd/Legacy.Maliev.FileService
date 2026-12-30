"""Ordinary hosted causal proof; no local SDK execution or real provider calls."""
import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

CLASS = "Legacy.Maliev.FileService.Tests.Application.ObjectNamePolicyTests"
METHOD = "BuildFinalObjectName_DefaultPrefix_UsesMachineLocalDateWithoutChangingCustomPrefix"
CASES = [("2026-07-15T18:00:00Z", 7, "2026-7-16"), ("2026-07-31T18:00:00Z", 7, "2026-8-1"),
         ("2026-12-31T18:00:00Z", 7, "2027-1-1"), ("2026-07-15T02:00:00Z", -8, "2026-7-14"),
         ("2026-08-01T02:00:00Z", -8, "2026-7-31"), ("2027-01-01T02:00:00Z", -8, "2026-12-31"),
         ("2026-07-15T18:00:00Z", 0, "2026-7-15"), ("2026-08-01T02:00:00Z", 0, "2026-8-1"),
         ("2027-01-01T02:00:00Z", 0, "2027-1-1")]
OLD = "9bf31c5ab0f72ef1fcbd6afbde4d51da59ec6826"
CONTROLLER = "Legacy.Maliev.FileService.Application/Services/ObjectNamePolicy.cs"
TEST = "Legacy.Maliev.FileService.Tests/Application/ObjectNamePolicyTests.cs"
BASELINE_BLOB = "ef56c94c81e3f70285df9ec102ee070935990f18"
BASELINE_SHA256 = "581a73156f78913cff6acd86f375ddf9f777d6a0458959fd17e182e629a655db"
NS = {"t": "http://microsoft.com/schemas/VisualStudio/TeamTest/2010"}
NONPASSING_COUNTERS = {"error", "timeout", "aborted", "inconclusive", "passedButRunAborted",
                      "notRunnable", "notExecuted", "disconnected", "warning", "completed", "inProgress", "pending"}


# Keep the historical inventory immutable. Only the .NET 11 hosted lane opts
# in to the reviewed fixture bytes, seven Redis cases, one metrics case and two file responses.
_NATIVE_FIXTURES = False
HISTORICAL_FIXTURE_COMMIT = "8d75362ab65770539340310db2026832056d45bd"
NATIVE_TEST_SOURCE_SHA256 = {
    "Legacy.Maliev.FileService.Tests/Controllers/InstantQuotationFileResponseHttpTests.cs":
        "464baba73f4f6b4d07e33241b81cbbab2ce6e75e196c3fb55e012aac0bf893a6",
    "Legacy.Maliev.FileService.Tests/OpenApi/LegacyUploadHealthHttpTests.cs":
        "e002c9b336c073297e5657e6012dc2b32741df66bf2e13f687361614551c6080",
    "Legacy.Maliev.FileService.Tests/Data/RedisUploadAcquisitionOutcomeTests.cs":
        "238dffefa612d3ccedd66059a3cba7414f4872d7faa96467b087f7cbdff8417f",
    "Legacy.Maliev.FileService.Tests/Integration/LegacyLiteralDeleteHttpBoundaryTests.cs":
        "bdbb0567f52d8b49ed485224db25d03ad0a89ce275cb35127c3e24c8dab02d84",
    "Legacy.Maliev.FileService.Tests/Data/RedisUploadIdempotencyStoreTests.cs":
        "d4ea62480643be01189faa8b9e8c2886a027a22ef5f9166f07fe6a24032bf633",
    "Legacy.Maliev.FileService.Tests/Data/RedisUploadIdempotencyTransportDiagnosticsTests.cs":
        "7215e1a9552d60957cbd879e70c75c6ebb83e3e250a083b574332d0bbba24f86",
}
FILE_RESPONSE_CLASS = "Legacy.Maliev.FileService.Tests.Controllers.InstantQuotationFileResponseHttpTests"
FILE_RESPONSE_METHODS = {
    "Remove_PendingUploadReturnsConflictWithoutRetry": "a6f51810-671a-6082-054f-8f693323bf32",
    "ReadClean_UnavailableReturnsServiceUnavailableWithPrivateHeaders": "0964a43a-6c1a-c41a-7c68-e6801eef58cc",
}
REDIS_MODEL_CLASS = "Legacy.Maliev.FileService.Tests.Data.RedisUploadAcquisitionOutcomeTests"
NATIVE_REDIS_MODEL_METHOD = "PendingMissingLease_FailsClosedWhenGuardedWritesKeepLosingTheRace"
NATIVE_REDIS_DIAGNOSTICS = "Legacy.Maliev.FileService.Tests.Data.RedisUploadIdempotencyTransportDiagnosticsTests"


def native_additions():
    def identity(cls, method, case=""):
        return cls, method, cls + "." + method + case
    identities = [
        identity(REDIS_REAL_CLASS, "ExpiryTransition_RechecksLeaseAndSnapshotAtomically"),
        identity(REDIS_REAL_CLASS, "Acquire_AfterLeaseReadCannotDowngradeAReappearingOwner"),
        identity(REDIS_MODEL_CLASS, NATIVE_REDIS_MODEL_METHOD),
    ]
    identities.extend(identity(NATIVE_REDIS_DIAGNOSTICS, "FirstAcquire_ReportsBothSidesOfRedisConditionWait",
                               '(scenario: "' + value + '")')
                      for value in ("cold", "occupied", "ping", "ping-empty"))
    return Counter(identities)


def require_native_fixtures(root):
    for path, reviewed in NATIVE_TEST_SOURCE_SHA256.items():
        require(digest((root / path).read_bytes()) == reviewed, "Native fixture source changed: " + path)


def require_native_trx(path):
    require(path.name.endswith("_net11.0.trx"), "Expected native .NET 11 TRX")


def reviewed_fixture_hash(relative, historical_hash, source_root):
    return (NATIVE_TEST_SOURCE_SHA256.get(relative, historical_hash)
            if _NATIVE_FIXTURES and source_root is None else historical_hash)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def trx_guid(value):
    require(isinstance(value, str) and re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value),
        "Invalid TRX GUID identity")
    return value.lower()


def read_trx(path, strict_clean_run=True):
    tree = ET.parse(path)
    definitions = tree.findall("./t:TestDefinitions/t:UnitTest", NS)
    results = tree.findall("./t:Results/t:UnitTestResult", NS)
    entries = tree.findall("./t:TestEntries/t:TestEntry", NS)
    require(len(definitions) == len(results) == len(entries), "Definition/result/entry cardinality mismatch")
    identities, execution_ids = {}, set()
    for definition in definitions:
        method = definition.find("t:TestMethod", NS)
        execution = definition.find("t:Execution", NS)
        identity = trx_guid(definition.get("id"))
        require(identity and identity not in identities and method is not None and execution is not None, "Invalid definition identity")
        require(len(definition.findall("t:TestMethod", NS)) == 1 and len(definition.findall("t:Execution", NS)) == 1,
                "Duplicated definition method/execution")
        execution_id = trx_guid(execution.get("id"))
        require(execution_id and execution_id not in execution_ids, "Duplicate execution identity")
        execution_ids.add(execution_id)
        identities[identity] = (method.get("className", "").split(",", 1)[0].strip(), method.get("name"), definition.get("name"), execution_id)
    entry_ids, entry_executions = set(), set()
    for entry in entries:
        identity = trx_guid(entry.get("testId"))
        execution_id = trx_guid(entry.get("executionId"))
        require(identity in identities and identity not in entry_ids and execution_id not in entry_executions,
                "Invalid/duplicate entry join")
        require(execution_id == identities[identity][3], "Entry execution identity mismatch")
        entry_ids.add(identity)
        entry_executions.add(execution_id)
    require(entry_ids == set(identities) and entry_executions == execution_ids, "Entry/definition bijection mismatch")
    rows, seen = [], set()
    for result in results:
        identity = trx_guid(result.get("testId"))
        require(identity in identities and identity not in seen, "Invalid/duplicate result join")
        seen.add(identity)
        cls, method, name, execution_id = identities[identity]
        if _NATIVE_FIXTURES and cls == FILE_RESPONSE_CLASS:
            require(FILE_RESPONSE_METHODS.get(method) == identity, "Unexpected file response test identity")
        require(trx_guid(result.get("executionId")) == execution_id and result.get("testName") == name, "Result identity mismatch")
        rows.append({"class": cls, "method": method, "name": name, "outcome": result.get("outcome"),
                     "message": result.findtext("t:Output/t:ErrorInfo/t:Message", default="", namespaces=NS).strip(),
                     "stack": result.findtext("t:Output/t:ErrorInfo/t:StackTrace", default="", namespaces=NS),
                     "errorInfo": result.find("t:Output/t:ErrorInfo", NS) is not None})
    require(seen == entry_ids, "Result/entry bijection mismatch")
    summaries = tree.findall("./t:ResultSummary", NS)
    require(len(summaries) == 1, "Expected exactly one result summary")
    summary = summaries[0]
    counter_nodes = summary.findall("t:Counters", NS)
    require(len(counter_nodes) == 1, "Expected exactly one counters element")
    counters = counter_nodes[0]
    require(not summary.findall(".//t:ErrorInfo", NS), "Run summary contains ErrorInfo")
    require(({"total", "executed", "passed", "failed"} | NONPASSING_COUNTERS).issubset(counters.attrib),
            "Missing mandatory counters")
    expected = {"total": len(rows), "executed": len(rows), "passed": sum(r["outcome"] == "Passed" for r in rows),
                "failed": sum(r["outcome"] == "Failed" for r in rows)}
    for identity, value in counters.attrib.items():
        require(int(value) == expected.get(identity, 0), "Counter mismatch/skip/timeout")
    require(summary.get("outcome") == ("Failed" if expected["failed"] else "Completed"), "Summary outcome mismatch")
    if strict_clean_run:
        require(expected["failed"] == 0 and summary.get("outcome") == "Completed",
                "Focus run must be clean Completed")
        for info in tree.findall(".//t:RunInfo", NS):
            require(info.get("outcome") in {"Passed", "Completed", "Information"}
                    and not info.findall(".//t:ErrorInfo", NS), "Adverse focus RunInfo")
    return rows


def verify_focus(path, baseline):
    rows = read_trx(path, strict_clean_run=not baseline)
    return verify_focus_rows(rows, baseline)


def case_name(instant, offset, date):
    return CLASS + "." + METHOD + f'(utcInstant: "{instant}", offsetHours: {offset}, expectedDate: "{date}")'


def new_identities():
    return Counter((CLASS, METHOD, case_name(*case)) for case in CASES)


def prior_inventory():
    return json.loads(Path("docs/local-date-prior1567-inventory.json").read_text())


def verify_focus_rows(rows, baseline, inventory=None):
    if inventory is None:
        inventory = prior_inventory()
    prior = Counter({(r["className"], r["method"], r["testName"]): r["executions"] for r in inventory["rows"] if r["className"] == CLASS})
    require(sum(prior.values()) == 5, "Accepted focus must contain five prior executions")
    require(Counter((r["class"], r["method"], r["name"]) for r in rows) == prior + new_identities(), "Focus roster differs from exact fourteen")
    cases = {case_name(*case): case for case in CASES}
    for row in rows:
        case = cases.get(row["name"])
        failed = baseline and case is not None and case[1] != 0
        require(row["outcome"] == ("Failed" if failed else "Passed"), "Unexpected focus outcome")
        if failed:
            instant, offset, date = case
            utc = datetime.fromisoformat(instant.replace("Z", "+00:00"))
            actual_date = f"{utc.year}-{utc.month}-{utc.day}"
            suffix = "/01234567-89ab-cdef-0123-456789abcdef/part.stl"
            message = f"Legacy upload date path mismatch; expected path=uploads/{date}{suffix}; actual path=uploads/{actual_date}{suffix}."
            require(row["message"] == message and CLASS + "." + METHOD in row["stack"], "Failure is not exact local-date path mismatch")
        else:
            require(not row["errorInfo"], "Passing control contains error")
    return rows



UPLOAD_PREFIX_INVENTORY = "docs/upload-prefix18-inventory.json"
UPLOAD_PREFIX_INVENTORY_SHA256 = "99aa875fdecc1b9e1e0539879d09c4d3e5671748fa7b12aaaf54e6caa62a191c"


def upload_prefix_inventory(inventory_path=None):
    raw = Path(inventory_path or UPLOAD_PREFIX_INVENTORY).read_bytes()
    require(digest(raw) == UPLOAD_PREFIX_INVENTORY_SHA256, "Reviewed upload prefix inventory changed")
    inventory = json.loads(raw)
    require(inventory["schemaVersion"] == 1 and inventory["baselineFullCount"] == 1669
            and inventory["additionalCases"] == 18 and inventory["expectedFullCount"] == 1687
            and len(inventory["sources"]) == 5, "Reviewed upload prefix scope changed")
    return inventory


def upload_prefix_correction_disabled(path, corrected, inventory_path=None):
    inventory = upload_prefix_inventory(inventory_path)
    matches = [source for source in inventory["sources"] if source["path"] == path]
    require(len(matches) == 1, "Unknown reviewed upload prefix source")
    source = matches[0]
    # Historical proof controls can supply the exact immutable predecessor.
    if digest(corrected) == source["preSha256"] and len(corrected) == source["preBytes"]:
        return corrected
    require(digest(corrected) == source["postSha256"] and len(corrected) == source["postBytes"],
            "Reviewed upload prefix source changed")
    disabled = corrected
    for operation in source["inverse"]:
        after, before = operation["post"].encode("utf-8"), operation["pre"].encode("utf-8")
        require(after and disabled.count(after) == 1, "Reviewed upload prefix inverse block changed")
        disabled = disabled.replace(after, before, 1)
    require(digest(disabled) == source["preSha256"] and len(disabled) == source["preBytes"],
            "Upload prefix inverse differs from immutable predecessor")
    return disabled


def reviewed_upload_prefix_additions(inventory_path=None, source_root=None):
    inventory = upload_prefix_inventory(inventory_path)
    root = Path(source_root or ".")
    for source in inventory["sources"]:
        current = (root / source["path"]).read_bytes()
        require(digest(current) == source["postSha256"] and len(current) == source["postBytes"],
                "Reviewed upload prefix source changed")
        upload_prefix_correction_disabled(source["path"], current, inventory_path)
    identities = Counter()
    for row in inventory["rows"]:
        identity = (row["class"], row["method"], row["testName"])
        require(row["executions"] == 1 and identity not in identities, "Duplicate upload prefix identity")
        identities[identity] = 1
    require(sum(identities.values()) == 18, "Exact eighteen upload prefix identities required")
    return identities


def upload_prefix_focus_filter(inventory_path=None):
    inventory = upload_prefix_inventory(inventory_path)
    methods = sorted({row["class"] + "." + row["method"] for row in inventory["rows"]})
    require(len(methods) == 6, "Exact six upload prefix methods required")
    return "|".join("FullyQualifiedName=" + method for method in methods)


def local_date_focus_filter(inventory):
    methods = sorted({row["className"] + "." + row["method"] for row in inventory["rows"]
                      if row["className"] == CLASS} | {CLASS + "." + METHOD})
    return "|".join("FullyQualifiedName=" + method for method in methods)


def compose_upload_prefix_date_baseline(corrected, immutable):
    require(verify_baseline_identity(OLD, BASELINE_BLOB, immutable) == immutable,
            "Immutable UTC baseline identity changed")
    prior = upload_prefix_correction_disabled(CONTROLLER, corrected)
    require(prior.count(b"timeProvider.GetLocalNow()") == 1
            and prior.replace(b"timeProvider.GetLocalNow()", b"timeProvider.GetUtcNow()") == immutable,
            "Prefix inverse does not restore immutable UTC baseline")
    require(corrected.count(b"timeProvider.GetLocalNow()") == 1, "Exact local date call required")
    composed = corrected.replace(b"timeProvider.GetLocalNow()", b"timeProvider.GetUtcNow()")
    require(digest(composed) == upload_prefix_inventory()["dateBaseline"]["composedBaselineSha256"],
            "Composed UTC baseline with prefix overload changed")
    return composed


def verify_upload_prefix_focus(path):
    rows = read_trx(path, strict_clean_run=True)
    expected = reviewed_upload_prefix_additions()
    require(len(rows) == 18 and Counter((row["class"], row["method"], row["name"]) for row in rows) == expected,
            "Exact eighteen joined upload prefix cases required")
    require(all(row["outcome"] == "Passed" and not row["errorInfo"] for row in rows),
            "Upload prefix focus must pass without errors or skips")
    return rows


def prove_upload_prefix_focus(repo, output, run, tests, head):
    output.mkdir(exist_ok=False)
    inventory = upload_prefix_inventory()
    sources = {source["path"]: (repo / source["path"]).read_bytes() for source in inventory["sources"]}
    reviewed_upload_prefix_additions(source_root=repo)
    for path, content in sources.items():
        require(subprocess.check_output(["git", "show", head + ":" + path], timeout=20) == content,
                "Upload prefix source differs from proposed head")
    require(run("upload-prefix18", tests + ["--filter", upload_prefix_focus_filter(),
            "--logger", "trx;LogFileName=prefix18.trx", "--results-directory", str(output)], 120, output) == 0,
            "Upload prefix focus failed")
    rows = verify_upload_prefix_focus(output / "prefix18.trx")
    require(all((repo / path).read_bytes() == content for path, content in sources.items()),
            "Upload prefix focus changed source")
    receipt = {"head": head, "exactJoinedCasesPassed": len(rows), "baselineFullCount": 1669,
               "expectedFullCount": 1687, "inventorySha256": UPLOAD_PREFIX_INVENTORY_SHA256,
               "sourceSha256": {path: digest(content) for path, content in sources.items()},
               "sourceUnchanged": True, "providerCallsProven": False,
               "rawFiles": {p.name: digest(p.read_bytes()) for p in output.iterdir()
                            if p.suffix in {".trx", ".log"}}}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return rows

UPLOAD_SIZE_INVENTORY = "docs/upload-name-size18-inventory.json"
UPLOAD_SIZE_INVENTORY_SHA256 = "eff17d7d68e4c2edc95dd5663bf7d274a2e983ff658953607eed303ed30eb147"


def upload_size_inventory(inventory_path=None):
    raw = Path(inventory_path or UPLOAD_SIZE_INVENTORY).read_bytes()
    require(digest(raw) == UPLOAD_SIZE_INVENTORY_SHA256, "Reviewed upload name size inventory changed")
    inventory = json.loads(raw)
    require(inventory["schemaVersion"] == 1 and inventory["baselineFullCount"] == 1687
            and inventory["additionalCases"] == 18 and inventory["expectedFullCount"] == 1705
            and len(inventory["sources"]) == 4, "Reviewed upload name size scope changed")
    return inventory


def upload_size_correction_disabled(path, corrected, inventory_path=None):
    matches = [source for source in upload_size_inventory(inventory_path)["sources"] if source["path"] == path]
    require(len(matches) == 1, "Unknown reviewed upload name size source")
    source = matches[0]
    require(digest(corrected) == source["postSha256"] and len(corrected) == source["postBytes"],
            "Reviewed upload name size source changed")
    disabled = corrected
    for operation in source["inverse"]:
        after, before = operation["post"].encode("utf-8"), operation["pre"].encode("utf-8")
        require(after and disabled.count(after) == 1, "Reviewed upload name size inverse changed")
        disabled = disabled.replace(after, before, 1)
    require(digest(disabled) == source["preSha256"] and len(disabled) == source["preBytes"],
            "Upload name size inverse differs from immutable predecessor")
    return disabled


def reviewed_upload_size_additions(inventory_path=None, source_root=None):
    inventory = upload_size_inventory(inventory_path)
    root = Path(source_root or ".")
    for source in inventory["sources"]:
        upload_size_correction_disabled(source["path"], (root / source["path"]).read_bytes(), inventory_path)
    identities = Counter()
    for row in inventory["rows"]:
        identity = (row["class"], row["method"], row["testName"])
        require(row["executions"] == 1 and identity not in identities, "Duplicate upload name size identity")
        identities[identity] = 1
    require(sum(identities.values()) == 18, "Exact eighteen upload name size identities required")
    return identities


def upload_size_focus_filter(inventory_path=None):
    methods = sorted({row["class"] + "." + row["method"] for row in upload_size_inventory(inventory_path)["rows"]})
    require(len(methods) == 5, "Exact five upload name size methods required")
    return "|".join("FullyQualifiedName=" + method for method in methods)


def verify_upload_size_focus(path):
    rows = read_trx(path, strict_clean_run=True)
    expected = reviewed_upload_size_additions()
    require(len(rows) == 18 and Counter((row["class"], row["method"], row["name"]) for row in rows) == expected
            and all(row["outcome"] == "Passed" and not row["errorInfo"] for row in rows),
            "Exact eighteen joined upload name size cases must pass without errors or skips")
    return rows


def prove_upload_size_focus(repo, output, run, tests, head):
    output.mkdir(exist_ok=False)
    inventory = upload_size_inventory()
    sources = {source["path"]: (repo / source["path"]).read_bytes() for source in inventory["sources"]}
    reviewed_upload_size_additions(source_root=repo)
    for path, content in sources.items():
        require(subprocess.check_output(["git", "show", head + ":" + path], timeout=20) == content,
                "Upload name size source differs from proposed head")
    require(run("upload-name-size18", tests + ["--filter", upload_size_focus_filter(),
            "--logger", "trx;LogFileName=name-size18.trx", "--results-directory", str(output)], 120, output) == 0,
            "Upload name size focus failed")
    rows = verify_upload_size_focus(output / "name-size18.trx")
    require(all((repo / path).read_bytes() == content for path, content in sources.items()),
            "Upload name size focus changed source")
    receipt = {"head": head, "exactJoinedCasesPassed": len(rows), "baselineFullCount": 1687,
               "expectedFullCount": 1705, "inventorySha256": UPLOAD_SIZE_INVENTORY_SHA256,
               "sourceSha256": {path: digest(content) for path, content in sources.items()},
               "sourceUnchanged": True, "providerCallsProven": False,
               "rawFiles": {p.name: digest(p.read_bytes()) for p in output.iterdir()
                            if p.suffix in {".trx", ".log"}}}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return rows


UPLOAD_COORDINATE_INVENTORY = "docs/upload-coordinate25-inventory.json"
UPLOAD_COORDINATE_INVENTORY_SHA256 = "7f5a674e1c538bc5cd989e4001f1674aab4717382175175c7d09e7e82ac87972"
UPLOAD_COORDINATE_TEST = "Legacy.Maliev.FileService.Tests/Api/FileUploadRouteHttpAdmissionTests.cs"
UPLOAD_COORDINATE_TEST_SHA256 = "8eee7c6b4b839e9dfb90451a9302834e6552670707e84d161dc6eca116522662"


def reviewed_upload_additions(inventory_path=None, source_path=None):
    raw = Path(inventory_path or UPLOAD_COORDINATE_INVENTORY).read_bytes()
    require(digest(raw) == UPLOAD_COORDINATE_INVENTORY_SHA256, "Reviewed upload inventory changed")
    additions = json.loads(raw)
    require(digest(Path(source_path or UPLOAD_COORDINATE_TEST).read_bytes()) == UPLOAD_COORDINATE_TEST_SHA256,
            "Reviewed upload test source changed")
    require(additions["sourcePath"] == UPLOAD_COORDINATE_TEST
            and additions["sourceSha256"] == UPLOAD_COORDINATE_TEST_SHA256
            and additions["baselineFullCount"] == 1576 and additions["additionalCases"] == 25
            and additions["expectedFullCount"] == 1601, "Unexpected reviewed upload scope")
    identities = Counter()
    methods = Counter()
    for row in additions["rows"]:
        require(row["class"] == "Legacy.Maliev.FileService.Tests.Api.FileUploadRouteHttpAdmissionTests"
                and row["executions"] == 1, "Unexpected reviewed upload identity")
        identity = (row["class"], row["method"], row["testName"])
        require(identity not in identities, "Duplicate reviewed upload identity")
        identities[identity] = 1
        methods[row["method"]] += 1
    require(methods == Counter({"RepeatedUploadCoordinate_PreservesActualAuthorityBeforeStorageOrReplay": 12,
                               "RepeatedUploadCoordinate_PreservesAuthenticationAndWriteGatePrecedence": 8,
                               "SingleUploadCoordinates_PreserveOptionalPathMultipartBytesAndCreatedWireShape": 3,
                               "RepeatedUploadCoordinate_PreservesExistingFileValidationResponse": 2}),
            "Reviewed upload case groups changed")
    return identities


RECONCILE_GENERATION_INVENTORY = "docs/reconcile-generation6-inventory.json"
RECONCILE_GENERATION_INVENTORY_SHA256 = "fca5af6bcc2a7e65a25679e1ef16fb4ce19dd5e8388b554aa81fbf9b3b5b02e2"
RECONCILE_GENERATION_TEST = "Legacy.Maliev.FileService.Tests/Application/FileApplicationServiceTests.cs"
RECONCILE_GENERATION_TEST_SHA256 = "f95d5660453e415061b12fc3923caeaa761bae1bef4842387487b1de373f7725"


# The accepted reconciliation inventory remains pinned to its immutable pre-132 bytes.
# Admit only this reviewed successor, and prove its exact inverse before reusing that inventory.
NULL_SIGNING_TEST_SHA256 = "d85a574d93ed0c409bf9e291ef66dec80eb031c9a5a4063025c95e3a90b4e9c9"
NULL_SIGNING_SERVICE_SHA256 = "971371b3fb0531a7a0f76399779a3de9ce73675f44e8c45bb9317c2369ce90bd"
NULL_SIGNING_PRIOR_SERVICE_SHA256 = "1da302c98931d0036ab402bdae4aaf42e21ca957760c4e1f34f396a06dcf5968"
NULL_SIGNING_CLASS = "Legacy.Maliev.FileService.Tests.Application.FileApplicationServiceTests"
NULL_SIGNING_METHODS = (
    "UploadAsync_NullSignedUri_CompensatesEveryExactPromotionBeforeMetadata",
    "UploadAsync_NullSignedUriAndCleanupFailure_RetainsBothCausesWithoutMetadata",
)


def null_signing_tests_disabled(corrected):
    corrected = upload_prefix_correction_disabled(RECONCILE_GENERATION_TEST, corrected)
    require(digest(corrected) == NULL_SIGNING_TEST_SHA256, "Reviewed reconciliation test source changed")
    first = b"\n    [Fact]\n    public async Task " + NULL_SIGNING_METHODS[0].encode() + b"()"
    following = b"\n    [Fact]\n    public async Task UploadAsync_ConfirmedSigningFailure_CompensatesExactPromotedGenerationsBeforeMetadata()"
    require(corrected.count(first) == corrected.count(following) == 1
            and corrected.count(NULL_SIGNING_METHODS[1].encode() + b"()") == 1,
            "Reviewed null signing test blocks changed")
    start, stop = corrected.index(first), corrected.index(following)
    require(start < stop, "Reviewed null signing test order changed")
    disabled = corrected[:start] + corrected[stop:]
    field = b"        public int NullSignedUriCall { get; init; }\n"
    mode = b'''            // Deliberately broken signer boundary: nonnullable annotation is not a runtime guarantee.
            if (Signed.Count == NullSignedUriCall) return Task.FromResult<Uri>(null!);

'''
    require(disabled.count(field) == disabled.count(mode) == 1, "Reviewed null signer fake changed")
    disabled = disabled.replace(field, b"").replace(mode, b"")
    require(digest(disabled) == RECONCILE_GENERATION_TEST_SHA256,
            "Null signing test inverse differs from immutable reconciliation source")
    return disabled


def null_signing_correction_disabled(corrected):
    corrected = upload_prefix_correction_disabled(DELETE_SERVICE, corrected)
    require(digest(corrected) == NULL_SIGNING_SERVICE_SHA256, "Reviewed null signing service source changed")
    guarded = b'''                    var uri = await storage.CreateSignedReadUriAsync(uploadBucket, uploadName, duration, cancellationToken)
                        ?? throw new InvalidOperationException("Upload signing returned no URI.");'''
    original = b"                    var uri = await storage.CreateSignedReadUriAsync(uploadBucket, uploadName, duration, cancellationToken);"
    require(corrected.count(guarded) == 1, "Reviewed null signing correction differs")
    disabled = corrected.replace(guarded, original)
    require(digest(disabled) == NULL_SIGNING_PRIOR_SERVICE_SHA256,
            "Null signing correction inverse differs from reviewed pre-132 source")
    return disabled


def reviewed_null_signing_additions(source_root=None):
    root = Path(source_root or ".")
    null_signing_tests_disabled((root / RECONCILE_GENERATION_TEST).read_bytes())
    null_signing_correction_disabled((root / DELETE_SERVICE).read_bytes())
    return Counter((NULL_SIGNING_CLASS, method, NULL_SIGNING_CLASS + "." + method)
                   for method in NULL_SIGNING_METHODS)


def reviewed_reconcile_additions(inventory_path=None, source_path=None):
    raw = Path(inventory_path or RECONCILE_GENERATION_INVENTORY).read_bytes()
    require(digest(raw) == RECONCILE_GENERATION_INVENTORY_SHA256, "Reviewed reconciliation inventory changed")
    additions = json.loads(raw)
    require(digest(null_signing_tests_disabled(Path(source_path or RECONCILE_GENERATION_TEST).read_bytes())) == RECONCILE_GENERATION_TEST_SHA256,
            "Reviewed reconciliation test source changed")
    require(additions["sourcePath"] == RECONCILE_GENERATION_TEST
            and additions["sourceSha256"] == RECONCILE_GENERATION_TEST_SHA256
            and additions["baselineFullCount"] == 1601 and additions["additionalCases"] == 6
            and additions["expectedFullCount"] == 1607, "Unexpected reviewed reconciliation scope")
    identities = Counter()
    methods = Counter()
    for row in additions["rows"]:
        require(row["class"] == "Legacy.Maliev.FileService.Tests.Application.FileApplicationServiceTests"
                and row["executions"] == 1, "Unexpected reviewed reconciliation identity")
        identity = (row["class"], row["method"], row["testName"])
        require(identity not in identities, "Duplicate reviewed reconciliation identity")
        identities[identity] = 1
        methods[row["method"]] += 1
    require(methods == Counter({"ReconcileUploadAsync_ReplacementAfterEvidenceRead_SignsOnlyAcknowledgedGeneration": 2,
                               "ReconcileUploadAsync_StableEvidence_UsesGenerationSigner": 1,
                               "ReconcileUploadAsync_NonpositiveJournalGeneration_RefusesBeforeReadingOrSigning": 2,
                               "ReconcileUploadAsync_GenerationSignerFailure_PreservesCauseAndRecoveryObjects": 1}),
            "Reviewed reconciliation case groups changed")
    return identities


STARTUP_OBSERVATION_INVENTORY = "docs/startup-observation7-inventory.json"
STARTUP_OBSERVATION_INVENTORY_SHA256 = "f10a21a02d7b1d0b2c06362b2de2f8b9d3688a1bd4ab3f25e4ba2596eb4ca8a6"
STARTUP_OBSERVATION_TEST = "Legacy.Maliev.FileService.Tests/Startup/FileStartupBoundaryTests.cs"
STARTUP_OBSERVATION_TEST_SHA256 = "a471b810b4e67bc922dded9c6ba010a0f64334d145dea6021b4c3e41ebc7b03d"
STARTUP_OBSERVATION_METHODS = (
    "ExecutableObservation_PresentModuleRecordsObservedIdentity",
    "ExecutableObservation_AbsentModuleRequiresVerifiedExit",
    "ExecutableObservation_AbsentLiveModuleFailsWithoutLaunchFallback",
    "ExecutableObservation_ExitQueryFailurePreservesCause",
    "ExecutableObservation_ModuleQueryFailurePreservesCause",
    "ExecutableObservation_ExitBetweenObservationsPreventsTerminationDecision",
    "ExecutableObservation_PrimaryPrecedesCleanupObservationFailure",
)


def reviewed_startup_additions(inventory_path=None, source_path=None):
    raw = Path(inventory_path or STARTUP_OBSERVATION_INVENTORY).read_bytes()
    require(digest(raw) == STARTUP_OBSERVATION_INVENTORY_SHA256, "Reviewed startup inventory changed")
    additions = json.loads(raw)
    require(digest(Path(source_path or STARTUP_OBSERVATION_TEST).read_bytes()) == STARTUP_OBSERVATION_TEST_SHA256,
            "Reviewed startup test source changed")
    require(additions["sourcePath"] == STARTUP_OBSERVATION_TEST
            and additions["sourceSha256"] == STARTUP_OBSERVATION_TEST_SHA256
            and additions["baselineFullCount"] == 1607 and additions["additionalCases"] == 7
            and additions["expectedFullCount"] == 1614, "Unexpected reviewed startup scope")
    cls = "Legacy.Maliev.FileService.Tests.Startup.FileStartupBoundaryTests"
    expected = Counter((cls, method, cls + "." + method) for method in STARTUP_OBSERVATION_METHODS)
    actual = Counter()
    for row in additions["rows"]:
        identity = (row["class"], row["method"], row["testName"])
        require(row["executions"] == 1 and identity not in actual, "Duplicate/invalid startup identity")
        actual[identity] = 1
    require(actual == expected, "Reviewed startup identities changed")
    return actual


DELETE_LITERAL_INVENTORY = "docs/delete-literal23-inventory.json"
DELETE_LITERAL_INVENTORY_SHA256 = "11252f406b1c0ed1377f842ec69b3e1827b5463d6e20855e446ac2214fd20c3a"


def reviewed_delete_additions(inventory_path=None, source_root=None):
    raw = Path(inventory_path or DELETE_LITERAL_INVENTORY).read_bytes()
    require(digest(raw) == DELETE_LITERAL_INVENTORY_SHA256, "Reviewed literal delete inventory changed")
    additions = json.loads(raw)
    require(additions["baselineFullCount"] == 1614 and additions["additionalCases"] == 23
            and additions["expectedFullCount"] == 1637, "Unexpected literal delete scope")
    expected_sources = {
        "Legacy.Maliev.FileService.Tests/Application/FileDeleteLiteralIdentityTests.cs",
        "Legacy.Maliev.FileService.Tests/Integration/LegacyLiteralDeleteHttpBoundaryTests.cs",
    }
    require(len(additions["sources"]) == 2 and {row["path"] for row in additions["sources"]} == expected_sources,
            "Unexpected literal delete source scope")
    for source in additions["sources"]:
        require(digest((Path(source_root or ".") / source["path"]).read_bytes())
                == reviewed_fixture_hash(source["path"], source["sha256"], source_root),
                "Reviewed literal delete test source changed")
    identities = Counter()
    for row in additions["rows"]:
        require(row["class"] in {
            "Legacy.Maliev.FileService.Tests.Application.FileDeleteLiteralIdentityTests",
            "Legacy.Maliev.FileService.Tests.Integration.LegacyLiteralDeleteHttpBoundaryTests",
        } and row["executions"] == 1 and row["testName"] == row["class"] + "." + row["method"],
                "Unexpected literal delete identity")
        identity = (row["class"], row["method"], row["testName"])
        require(identity not in identities, "Duplicate literal delete identity")
        identities[identity] = 1
    require(sum(identities.values()) == 23
            and Counter(identity[0] for identity in identities) == Counter({
                "Legacy.Maliev.FileService.Tests.Application.FileDeleteLiteralIdentityTests": 20,
                "Legacy.Maliev.FileService.Tests.Integration.LegacyLiteralDeleteHttpBoundaryTests": 3,
            }), "Unexpected literal delete case groups")
    return identities

SIGNED_DOWNLOAD_INVENTORY = "docs/signed-download-async3-inventory.json"
SIGNED_DOWNLOAD_INVENTORY_SHA256 = "152d869771086d16a527d2cb9bb94518e86603ec37ab5e1299914362a4d95a68"
SIGNED_DOWNLOAD_CLASS = "Legacy.Maliev.FileService.Tests.Data.LegacySignedDownloadAsyncBoundaryTests"
SIGNED_DOWNLOAD_METHODS = {
    "AsyncSigning_WaitsForSignatureAndPreservesLiteralThaiIdentity",
    "AsyncSigning_CancellationReachesPendingSignatureAndSettlesCaller",
    "AsyncGenerationSigning_BindsGenerationAndSevenDayExpiryWithoutChangingObjectIdentity",
}
SIGNED_EXISTING_CLASS = "Legacy.Maliev.FileService.Tests.Data.GoogleCloudObjectStorageSignedUrlTests"
SIGNED_EXISTING_TEST = "Legacy.Maliev.FileService.Tests/Data/GoogleCloudObjectStorageSignedUrlTests.cs"
SIGNED_EXISTING_TEST_SHA256 = "c834b82b19ec938339dd7efc91a527171986d86640e29798b715b133c132abb8"


def reviewed_signed_download_additions(inventory_path=None, source_root=None):
    raw = Path(inventory_path or SIGNED_DOWNLOAD_INVENTORY).read_bytes()
    require(digest(raw) == SIGNED_DOWNLOAD_INVENTORY_SHA256, "Reviewed signed download inventory changed")
    additions = json.loads(raw)
    require(additions["baselineFullCount"] == 1637 and additions["additionalCases"] == 3
            and additions["expectedFullCount"] == 1640, "Unexpected signed download scope")
    source = "Legacy.Maliev.FileService.Tests/Data/LegacySignedDownloadAsyncBoundaryTests.cs"
    require(len(additions["sources"]) == 1 and additions["sources"][0]["path"] == source,
            "Unexpected signed download source scope")
    require(digest((Path(source_root or ".") / source).read_bytes()) == additions["sources"][0]["sha256"],
            "Reviewed signed download source changed")
    actual = Counter()
    for row in additions["rows"]:
        identity = (row["class"], row["method"], row["testName"])
        require(row["executions"] == 1 and identity not in actual, "Duplicate signed download identity")
        actual[identity] = 1
    expected = Counter((SIGNED_DOWNLOAD_CLASS, method, SIGNED_DOWNLOAD_CLASS + "." + method)
                       for method in SIGNED_DOWNLOAD_METHODS)
    require(actual == expected, "Reviewed signed download identities changed")
    return actual


def reviewed_existing_signing_identities(source_root=None):
    require(digest((Path(source_root or ".") / SIGNED_EXISTING_TEST).read_bytes()) == SIGNED_EXISTING_TEST_SHA256,
            "Reviewed existing signing test source changed")
    expected = Counter({(row["className"], row["method"], row["testName"]): row["executions"]
                        for row in prior_inventory()["rows"] if row["className"] == SIGNED_EXISTING_CLASS})
    require(sum(expected.values()) == 8 and all(count == 1 for count in expected.values()),
            "Accepted signing eight identities changed")
    return expected


def verify_signing_focus(path, include_synchronous_signing=True):
    rows = read_trx(path, strict_clean_run=True)
    expected = reviewed_existing_signing_identities() + reviewed_signed_download_additions()
    if include_synchronous_signing:
        expected += reviewed_synchronous_signing_additions()
    require(len(rows) == sum(expected.values()) and Counter((row["class"], row["method"], row["name"]) for row in rows) == expected
            and all(row["outcome"] == "Passed" and not row["errorInfo"] for row in rows),
            "Signing focus must pass exact reviewed signing roster")
    return rows


CREDENTIAL_CLASS = "Legacy.Maliev.FileService.Tests.Api.CredentialRegistrationCompatibilityTests"
CREDENTIAL_TEST = "Legacy.Maliev.FileService.Tests/Api/CredentialRegistrationCompatibilityTests.cs"
REGISTRATION_TEST_SOURCE_SHA256 = "0c82ad1747057c56962aeb539dd68112861f370f7ccb787879550b9b3dad0922"


def verify_credential_focus(path):
    require(digest(Path(CREDENTIAL_TEST).read_bytes()) == REGISTRATION_TEST_SOURCE_SHA256,
            "Accepted credential test source changed")
    expected = Counter({(row["className"], row["method"], row["testName"]): row["executions"]
                        for row in prior_inventory()["rows"] if row["className"] == CREDENTIAL_CLASS})
    rows = read_trx(path, strict_clean_run=True)
    require(sum(expected.values()) == 6 and len(rows) == 6
            and Counter((row["class"], row["method"], row["name"]) for row in rows) == expected
            and all(row["outcome"] == "Passed" and not row["errorInfo"] for row in rows),
            "Credential focus must pass exact accepted six")
    return rows


MOVE_LITERAL_INVENTORY = "docs/move-literal8-inventory.json"
MOVE_LITERAL_INVENTORY_SHA256 = "a453c8d726b41103c203f2310e0139eaff11209ec1c14b7dd68451d155dd3f73"


def reviewed_move_additions(inventory_path=None, source_root=None):
    raw = Path(inventory_path or MOVE_LITERAL_INVENTORY).read_bytes()
    require(digest(raw) == MOVE_LITERAL_INVENTORY_SHA256, "Reviewed literal move inventory changed")
    additions = json.loads(raw)
    require((additions["baselineFullCount"], additions["additionalCases"], additions["expectedFullCount"])
            == (1640, 8, 1648), "Unexpected literal move scope")
    source = "Legacy.Maliev.FileService.Tests/Integration/LegacyFileMoveHttpBoundaryTests.cs"
    require(len(additions["sources"]) == 1 and additions["sources"][0]["path"] == source,
            "Unexpected literal move source scope")
    require(digest((Path(source_root or ".") / source).read_bytes()) == additions["sources"][0]["sha256"],
            "Reviewed literal move source changed")
    expected_class = "Legacy.Maliev.FileService.Tests.Integration.LegacyFileMoveHttpBoundaryTests"
    groups = Counter()
    identities = Counter()
    for row in additions["rows"]:
        identity = (row["class"], row["method"], row["testName"])
        require(row["class"] == expected_class and row["executions"] == 1 and identity not in identities
                and row["testName"].startswith(expected_class + "." + row["method"] + "("),
                "Unexpected literal move identity")
        identities[identity] = 1
        groups[row["method"]] += 1
    require(groups == Counter({
        "CurrentLiteralMove_PreservesBothNormalizedSiblingsAndExactGenerationBoundCoordinates": 4,
        "CurrentLiteralMove_SafetyAdmissionPreservesSourceBeforeAnySdkEffect": 4,
    }), "Unexpected literal move groups")
    return identities


REDIS_MODEL_INVENTORY = "docs/redis-acquisition7-inventory.json"
REDIS_MODEL_INVENTORY_SHA256 = "6dd4157fec727c4cd9727d7c2b600f877b290fa8a4b6fecb164abdd101ee1998"
REDIS_REAL_CLASS = "Legacy.Maliev.FileService.Tests.Data.RedisUploadIdempotencyStoreTests"


def reviewed_redis_additions(inventory_path=None, source_root=None):
    raw = Path(inventory_path or REDIS_MODEL_INVENTORY).read_bytes()
    require(digest(raw) == REDIS_MODEL_INVENTORY_SHA256, "Reviewed Redis model inventory changed")
    additions = json.loads(raw)
    require((additions["baselineFullCount"], additions["additionalCases"], additions["expectedFullCount"])
            == (1648, 7, 1655), "Unexpected Redis model scope")
    model = "Legacy.Maliev.FileService.Tests/Data/RedisUploadAcquisitionOutcomeTests.cs"
    expected_sources = {model, "Legacy.Maliev.FileService.Tests/Data/RedisUploadIdempotencyStoreTests.cs"}
    require(len(additions["sources"]) == 2 and {row["path"] for row in additions["sources"]} == expected_sources,
            "Unexpected Redis source scope")
    for row in additions["sources"]:
        require(digest((Path(source_root or ".") / row["path"]).read_bytes())
                == reviewed_fixture_hash(row["path"], row["sha256"], source_root),
                "Reviewed Redis source changed")
    content = (Path(source_root or ".") / model).read_text()
    methods = re.findall(r"public async Task (\w+)\(", content)
    native_model = _NATIVE_FIXTURES and source_root is None
    extra = [NATIVE_REDIS_MODEL_METHOD] if native_model else []
    require(methods.count(NATIVE_REDIS_MODEL_METHOD) == len(extra),
            "Unexpected native Redis acquisition identity")
    historical_methods = [method for method in methods if method not in extra]
    expected = Counter((REDIS_MODEL_CLASS, method, REDIS_MODEL_CLASS + "." + method)
                       for method in historical_methods)
    actual = Counter((row["class"], row["method"], row["testName"]) for row in additions["rows"])
    require(len(historical_methods) == 7 and content.count("[Fact]") == 7 + len(extra) and actual == expected
            and all(row["executions"] == 1 for row in additions["rows"]), "Unexpected Redis model identities")
    return actual


SYNC_SIGNING_INVENTORY = "docs/signed-download-sync6-inventory.json"
SYNC_SIGNING_INVENTORY_SHA256 = "8b68ef89e54540d7382231cafc8f31ac0e0f9883a5967d210c6d9050c3907629"
SYNC_SIGNING_CLASS = "Legacy.Maliev.FileService.Tests.Data.LegacySignedDownloadSynchronousBoundaryTests"


def reviewed_synchronous_signing_additions(inventory_path=None, source_root=None):
    raw = Path(inventory_path or SYNC_SIGNING_INVENTORY).read_bytes()
    require(digest(raw) == SYNC_SIGNING_INVENTORY_SHA256, "Reviewed synchronous signing inventory changed")
    additions = json.loads(raw)
    require((additions["baselineFullCount"], additions["additionalCases"], additions["expectedFullCount"],
             additions["expectedSigningFocus"]) == (1655, 6, 1661, 17), "Unexpected synchronous signing scope")
    test = "Legacy.Maliev.FileService.Tests/Data/LegacySignedDownloadSynchronousBoundaryTests.cs"
    expected_sources = {test, "Legacy.Maliev.FileService.Data/GoogleCloudObjectStorage.cs"}
    require(len(additions["sources"]) == 2 and {row["path"] for row in additions["sources"]} == expected_sources,
            "Unexpected synchronous signing source scope")
    for row in additions["sources"]:
        require(digest((Path(source_root or ".") / row["path"]).read_bytes()) == row["sha256"],
                "Reviewed synchronous signing source changed")
    content = (Path(source_root or ".") / test).read_text()
    theory = "SynchronousSigning_UsesSyncSdkAndLiteralIdentityWithBoundedV4"
    facts = ["SynchronousSigning_ProducesVerifiableSyntheticRsaSignatureWithoutTransport",
             "SynchronousSigning_PropagatesExactFailureWithoutNullOrAsyncFallback"]
    require(content.count("[Theory]") == 1 and content.count("[Fact]") == 2
            and re.findall(r"public void (\w+)\(", content) == [theory] + facts
            and re.findall(r"\[InlineData\((\d+), (\d+)\)\]", content)
            == [("1", "3600"), ("168", "604800"), ("169", "604800"), ("720", "604800")],
            "Synchronous signing source identities changed")
    expected = Counter((SYNC_SIGNING_CLASS, theory,
                        f"{SYNC_SIGNING_CLASS}.{theory}(hours: {hours}, expectedSeconds: {seconds})")
                       for hours, seconds in [(1, 3600), (168, 604800), (169, 604800), (720, 604800)])
    expected += Counter((SYNC_SIGNING_CLASS, name, SYNC_SIGNING_CLASS + "." + name) for name in facts)
    actual = Counter((row["class"], row["method"], row["testName"]) for row in additions["rows"])
    require(actual == expected and all(row["executions"] == 1 for row in additions["rows"]),
            "Unexpected synchronous signing identities")
    return actual


REQUEST_OBSERVATION_TEST = "Legacy.Maliev.FileService.Tests/OpenApi/FileHostTransportHttpTests.cs"
REQUEST_OBSERVATION_TEST_SHA256 = "ce3c214a821039e2d99209b702ae224fd3defe8a624ccf3e04d124d641a4ae45"
REQUEST_OBSERVATION_CLASS = "Legacy.Maliev.FileService.Tests.OpenApi.FileHostTransportHttpTests"
REQUEST_OBSERVATION_METHODS = (
    "RegisteredGetHealth_IdentifiesOnlyItsHostWithoutSuccessfulProbeIncidents",
    "SyntheticObservation_RequiresNativeLoopbackAndOneNonceAndPreservesThrottling",
    "DisabledSignedRead_ProducesOneSanitizedIncidentWithoutSyntheticOrHealthIdentity",
)


def reviewed_request_observation_additions(source_root=None):
    content = (Path(source_root or ".") / REQUEST_OBSERVATION_TEST).read_bytes()
    require(digest(content) == REQUEST_OBSERVATION_TEST_SHA256, "Reviewed request observation source changed")
    return Counter((REQUEST_OBSERVATION_CLASS, method, REQUEST_OBSERVATION_CLASS + "." + method)
                   for method in REQUEST_OBSERVATION_METHODS)


VALIDATION_LOGGING_TEST = "Legacy.Maliev.FileService.Tests/Controllers/SignedUrlValidationLoggingTests.cs"
VALIDATION_LOGGING_TEST_SHA256 = "154e7dd2f1e8f1b6d969aec5e12e466293af7c6765c5afe97fcd4e7c6aeaa5dd"
VALIDATION_LOGGING_CLASS = "Legacy.Maliev.FileService.Tests.Controllers.SignedUrlValidationLoggingTests"
VALIDATION_LOGGING_METHODS = (
    "MissingCoordinates_EmitOriginalPrivateWarningWithoutCallingService",
    "AmbiguousCoordinates_PreserveBadRequestWithoutClaimingMissingInput",
    "PresentCoordinates_PreserveExistingServiceResultsWithoutMissingWarning",
)


def reviewed_validation_logging_additions(source_root=None):
    content = (Path(source_root or ".") / VALIDATION_LOGGING_TEST).read_bytes()
    require(digest(content) == VALIDATION_LOGGING_TEST_SHA256, "Reviewed signed-read validation source changed")
    return Counter((VALIDATION_LOGGING_CLASS, method, VALIDATION_LOGGING_CLASS + "." + method)
                   for method in VALIDATION_LOGGING_METHODS)



PRIVATE_CONSOLE_INVENTORY = "docs/file-private-console7-inventory.json"
PRIVATE_CONSOLE_INVENTORY_SHA256 = "1fdf4cf83ed0584cb9090f0f8ac790c11b3661ad50a06b467d729f398a0092ef"
PRIVATE_CONSOLE_PROGRAM = "Legacy.Maliev.FileService.Api/Program.cs"
PRIVATE_CONSOLE_TEST = "Legacy.Maliev.FileService.Tests/Api/FilePrivateConsoleConsumerTests.cs"
PRIVATE_CONSOLE_DOC = "docs/file-private-console-source-449.md"


def private_console_inventory(inventory_path=None):
    raw = Path(inventory_path or PRIVATE_CONSOLE_INVENTORY).read_bytes()
    require(digest(raw) == PRIVATE_CONSOLE_INVENTORY_SHA256, "Reviewed private console inventory changed")
    inventory = json.loads(raw)
    require(inventory["schemaVersion"] == 1 and inventory["baselineFullCount"] == 1705
            and inventory["additionalCases"] == 7 and inventory["expectedFullCount"] == 1712,
            "Reviewed private console scope changed")
    sources = inventory["sources"]
    require(len(sources) == 3 and {source["path"] for source in sources}
            == {PRIVATE_CONSOLE_PROGRAM, PRIVATE_CONSOLE_TEST, PRIVATE_CONSOLE_DOC},
            "Reviewed private console source roster changed")
    return inventory


def private_console_program_disabled(corrected, inventory_path=None):
    source = next(source for source in private_console_inventory(inventory_path)["sources"]
                  if source["path"] == PRIVATE_CONSOLE_PROGRAM)
    require(digest(corrected) == source["postSha256"] and len(corrected) == source["postBytes"],
            "Reviewed private console Program changed")
    require(len(source["inverse"]) == 1, "Exact private console insertion required")
    operation = source["inverse"][0]
    after, before = operation["post"].encode("utf-8"), operation["pre"].encode("utf-8")
    require(len(after) == 600 and not before and corrected.count(after) == 1,
            "Unique 600-byte private console insertion changed")
    restored = corrected.replace(after, before, 1)
    require(digest(restored) == source["preSha256"] and len(restored) == source["preBytes"],
            "Private console inverse differs from immutable Program")
    return restored


def reviewed_private_console_additions(inventory_path=None, source_root=None):
    inventory = private_console_inventory(inventory_path)
    root = Path(source_root or ".")
    for source in inventory["sources"]:
        current = (root / source["path"]).read_bytes()
        require(digest(current) == source["postSha256"] and len(current) == source["postBytes"],
                "Reviewed private console source changed")
        if source["path"] == PRIVATE_CONSOLE_PROGRAM:
            private_console_program_disabled(current, inventory_path)
    identities = Counter()
    for row in inventory["rows"]:
        identity = (row["class"], row["method"], row["testName"])
        require(row["executions"] == 1 and identity not in identities, "Duplicate private console identity")
        identities[identity] = 1
    require(sum(identities.values()) == 7, "Exact seven private console identities required")
    return identities


def private_console_focus_filter(inventory_path=None):
    methods = sorted({row["class"] + "." + row["method"]
                      for row in private_console_inventory(inventory_path)["rows"]})
    require(len(methods) == 2, "Exact two private console methods required")
    return "|".join("FullyQualifiedName=" + method for method in methods)


def verify_private_console_focus(path):
    rows = read_trx(path, strict_clean_run=True)
    expected = reviewed_private_console_additions()
    require(len(rows) == 7 and Counter((row["class"], row["method"], row["name"]) for row in rows) == expected
            and all(row["outcome"] == "Passed" and not row["errorInfo"] for row in rows),
            "Exact seven joined private console cases must pass without errors or skips")
    return rows


def prove_private_console_focus(repo, output, run, tests, head):
    output.mkdir(exist_ok=False)
    inventory = private_console_inventory()
    sources = {source["path"]: (repo / source["path"]).read_bytes() for source in inventory["sources"]}
    reviewed_private_console_additions(source_root=repo)
    for path, content in sources.items():
        require(subprocess.check_output(["git", "show", head + ":" + path], timeout=20) == content,
                "Private console source differs from proposed head")
    require(run("private-console7", tests + ["--filter", private_console_focus_filter(),
            "--logger", "trx;LogFileName=private-console7.trx", "--results-directory", str(output)], 120, output) == 0,
            "Private console focus failed")
    rows = verify_private_console_focus(output / "private-console7.trx")
    require(all((repo / path).read_bytes() == content for path, content in sources.items()),
            "Private console focus changed source")
    receipt = {"head": head, "exactJoinedCasesPassed": len(rows), "baselineFullCount": 1705,
               "expectedFullCount": 1712, "inventorySha256": PRIVATE_CONSOLE_INVENTORY_SHA256,
               "sourceSha256": {path: digest(content) for path, content in sources.items()},
               "sourceUnchanged": True, "providerCallsProven": False,
               "rawFiles": {p.name: digest(p.read_bytes()) for p in output.iterdir()
                            if p.suffix in {".trx", ".log"}}}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return rows


LEGACY_HEALTH_SOURCES = {
    "Legacy.Maliev.FileService.Api/Http/FileHostTransportPolicy.cs": "85ef07c266f2dff726d30f7e8d61e0b1b4a0577bdd5dd1e6bcffb2c0c337f81c",
    "Legacy.Maliev.FileService.Api/Controllers/LegacyUploadHealthController.cs": "9c88fccbc710c71572d5f5ccb01392e407de28863c27404f9fb916871574dce1",
    "Legacy.Maliev.FileService.Tests/OpenApi/LegacyUploadHealthHttpTests.cs": "1fccbb62c46f99ecba8590507b8d65c897c7cb284d94339820379edd0120c39b",
}
LEGACY_HEALTH_CLASS = "Legacy.Maliev.FileService.Tests.OpenApi.LegacyUploadHealthHttpTests"
METRICS_METHOD = "Metrics_MixedInstruments_ServeNumericSamplesWithoutProbingDependencies"
LEGACY_HEALTH_METHODS = (
    "LegacyAndCurrentLiveness_StayAnonymousAndNeverEvaluateDependencies",
    "LegacyReadiness_PreservesUnhealthyStatusAndHidesPrivateDetails",
    "LegacyReadiness_EvaluatesUntaggedChecksUnderCurrentStrongerPolicy",
    "TrustedHttpEdge_ExactLegacyProbesRemainReachableForEveryUnprovenScheme",
    "TrustedHttpEdge_NearHealthAndBusinessPathsRemainHttpsGatedBeforeAuthentication",
)


def reviewed_legacy_health_additions(source_root=None):
    root = Path(source_root or ".")
    for path, expected_hash in LEGACY_HEALTH_SOURCES.items():
        reviewed = reviewed_fixture_hash(path, expected_hash, source_root)
        require(digest((root / path).read_bytes()) == reviewed, "Reviewed legacy health source changed")
    return Counter((LEGACY_HEALTH_CLASS, method, LEGACY_HEALTH_CLASS + "." + method)
                   for method in LEGACY_HEALTH_METHODS)


def verify_full(path, inventory, include_literal_delete=True, include_signed_download=True, include_literal_move=True,
                include_redis_models=True, include_synchronous_signing=True, include_null_signing=True, include_request_observation=True,
                include_validation_logging=True, include_upload_prefix=True, include_upload_size=True, include_private_console=True, include_legacy_health=True):
    rows = read_trx(path, strict_clean_run=True)
    additions = reviewed_upload_additions()
    reconcile_additions = reviewed_reconcile_additions()
    startup_additions = reviewed_startup_additions()
    literal_additions = reviewed_delete_additions() if include_literal_delete else Counter()
    signed_additions = reviewed_signed_download_additions() if include_literal_delete and include_signed_download else Counter()
    move_additions = reviewed_move_additions() if signed_additions and include_literal_move else Counter()
    redis_additions = reviewed_redis_additions() if move_additions and include_redis_models else Counter()
    sync_additions = reviewed_synchronous_signing_additions() if redis_additions and include_synchronous_signing else Counter()
    null_additions = reviewed_null_signing_additions() if sync_additions and include_null_signing else Counter()
    observation_additions = reviewed_request_observation_additions() if null_additions and include_request_observation else Counter()
    validation_additions = reviewed_validation_logging_additions() if observation_additions and include_validation_logging else Counter()
    prefix_additions = reviewed_upload_prefix_additions() if validation_additions and include_upload_prefix else Counter()
    size_additions = reviewed_upload_size_additions() if prefix_additions and include_upload_size else Counter()
    console_additions = reviewed_private_console_additions() if size_additions and include_private_console else Counter()
    health_additions = reviewed_legacy_health_additions() if console_additions and include_legacy_health else Counter()
    expected_count = 1717 if health_additions else 1712 if console_additions else 1705 if size_additions else 1687 if prefix_additions else 1669 if validation_additions else 1666 if observation_additions else 1663 if null_additions else 1661 if sync_additions else 1655 if redis_additions else 1648 if move_additions else 1640 if signed_additions else 1637 if include_literal_delete else 1614
    native = native_additions() if _NATIVE_FIXTURES else Counter()
    metrics = Counter()
    responses = Counter()
    if _NATIVE_FIXTURES:
        require_native_fixtures(Path.cwd())
        require(expected_count == 1717, "Native acceptance must retain the entire historical roster")
        metrics[(LEGACY_HEALTH_CLASS, METRICS_METHOD, LEGACY_HEALTH_CLASS + "." + METRICS_METHOD)] = 1
        responses = Counter((FILE_RESPONSE_CLASS, method, FILE_RESPONSE_CLASS + "." + method)
                            for method in FILE_RESPONSE_METHODS)
        expected_count += sum(native.values()) + 1 + sum(responses.values())
        require(len(responses) == 2 and expected_count == 1727, "Expected both file responses and the prior native suite")
    require(len(rows) == expected_count and all(r["outcome"] == "Passed" and not r["errorInfo"] for r in rows), "Full suite must pass exact reviewed roster")
    prior = Counter({(r["className"], r["method"], r["testName"]): r["executions"] for r in inventory["rows"]})
    expected = prior + new_identities() + additions + reconcile_additions + startup_additions + literal_additions + signed_additions + move_additions + redis_additions + sync_additions + null_additions + observation_additions + validation_additions + prefix_additions + size_additions + console_additions + health_additions + native + metrics + responses
    require(sum(prior.values()) == 1567 and sum(expected.values()) == expected_count
            and Counter((r["class"], r["method"], r["name"]) for r in rows) == expected,
            "Full suite changed accepted1637 or reviewed signed download identities")
    verify_focus_rows([r for r in rows if r["class"] == CLASS
                       and (r["class"], r["method"], r["name"]) not in prefix_additions + size_additions], False, inventory)
    return rows


def build_ok(log):
    text = Path(log).read_text()
    require("Build succeeded." in text and "0 Warning(s)" in text and "0 Error(s)" in text
            and not re.search(r"\b(?:warning|error) [A-Z]+\d+", text, re.I), "Build not zero-warning/error")


def wait_group_absent(group_id, probe=None, now=time.monotonic, pause=time.sleep, observations=None):
    if probe is None:
        probe = os.killpg
    started = now()
    deadline = started + 15
    while True:
        observed = {"elapsedSeconds": now() - started, "signal": 0, "groupId": group_id}
        if observations is not None:
            observations.append(observed)
        try:
            probe(group_id, 0)
        except ProcessLookupError:
            observed["state"] = "absent"
            return True
        except BaseException as exception:
            observed["state"] = "error"
            observed["errorType"] = type(exception).__name__
            raise
        observed["state"] = "present"
        if now() >= deadline:
            return False
        pause(0.1)


def record_group_exit(record, receipt, commands, probe=None, now=time.monotonic, pause=time.sleep):
    record["groupObservationStartedUtc"] = datetime.now(timezone.utc).isoformat()
    record["groupObservations"] = []
    try:
        record["ownedTimeoutGroupAbsent"] = wait_group_absent(
            record["pid"], probe, now, pause, record["groupObservations"])
        require(record["ownedTimeoutGroupAbsent"], "Owned command group did not exit; do not start another worker")
    finally:
        record["groupObservationEndedUtc"] = datetime.now(timezone.utc).isoformat()
        record["endedUtc"] = datetime.now(timezone.utc).isoformat()
        receipt.write_text(json.dumps(commands, indent=2) + "\n")


def verify_baseline_identity(commit, blob_identity, data):
    require(commit == OLD, "Fetched baseline commit differs from immutable pin")
    require(blob_identity == BASELINE_BLOB and digest(data) == BASELINE_SHA256,
            "Accepted baseline policy blob/hash mismatch")
    return data


def fetch_baseline(output):
    timeout = shutil.which("timeout")
    git = shutil.which("git")
    require(timeout and git, "Missing bounded provenance tools")
    command = [timeout, "--signal=TERM", "--kill-after=5s", "30s", git, "fetch", "--no-tags",
               "--no-recurse-submodules", "--depth=1",
               "https://github.com/MALIEV-Co-Ltd/Legacy.Maliev.FileService.git", OLD]
    record = {"name": "immutable-baseline-fetch", "command": command,
              "startedUtc": datetime.now(timezone.utc).isoformat()}
    with (output / "baseline-fetch.log").open("wb") as log:
        with subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT) as process:
            record["pid"] = process.pid
            stat = Path(f"/proc/{process.pid}/stat").read_text()
            record["kernelStartTicks"] = stat[stat.rfind(")") + 2:].split()[19]
            record["executable"] = os.readlink(f"/proc/{process.pid}/exe")
            record["returnCode"] = process.wait()
            record["exitVerified"] = process.poll() is not None
            record_group_exit(record, output / "baseline-fetch-custody.json", [record])
    require(record["returnCode"] == 0, "Immutable baseline fetch failed")
    commit = subprocess.check_output([git, "rev-parse", "FETCH_HEAD"], timeout=20).decode().strip()
    blob_identity = subprocess.check_output([git, "rev-parse", OLD + ":" + CONTROLLER], timeout=20).decode().strip()
    data = subprocess.check_output([git, "show", OLD + ":" + CONTROLLER], timeout=20)
    original = verify_baseline_identity(commit, blob_identity, data)
    (output / "baseline-provenance.json").write_text(json.dumps(
        {"commit": commit, "blob": blob_identity, "sha256": digest(original)}, indent=2) + "\n")
    return original


DELETE_BASELINE_COMMIT = "1e0844ec72974ad1905b45461fef33e22f403640"
DELETE_SERVICE = "Legacy.Maliev.FileService.Application/Services/FileApplicationService.cs"
DELETE_BASELINE_BLOB = "9da9db6f483a9099daa44383f1c25a9eec16b73e"
DELETE_BASELINE_SHA256 = "78460169e33179b87cd97c6eac03aab44148e920f640f500d8a11fca51344cc7"
DELETE_UNIT_FAILURES = {
    "Delete_LeadingSpace_PreservesLiteralIdentity",
    "Delete_TrailingSpace_PreservesLiteralIdentity",
    "Delete_Backslash_PreservesLiteralIdentity",
    "Delete_LeadingSlash_PreservesLiteralIdentity",
    "Delete_RepeatedSlash_PreservesLiteralIdentity",
    "Delete_TrailingSlash_PreservesLiteralIdentity",
    "Delete_ControlPrefix_RejectsBeforeBoundaryCalls",
    "Delete_ControlSuffix_RejectsBeforeBoundaryCalls",
    "Delete_MissingMetadata_PreservesMetadata",
    "Delete_ProviderFailure_PreservesMetadata",
}
DELETE_HTTP_FAILURES = {
    "LiteralOnly_DeletesExactObjectAndMetadata",
    "LiteralAndDecoy_DeletesLiteralAndRetainsDecoy",
    "MissingLiteralWithDecoy_LeavesProviderAndMetadataUntouched",
}


def verify_delete_baseline_identity(commit, blob, data):
    require(commit == DELETE_BASELINE_COMMIT and blob == DELETE_BASELINE_BLOB
            and digest(data) == DELETE_BASELINE_SHA256, "Delete baseline identity differs from immutable pin")
    return data


def delete_http_failure_message(method, coordinate_id="0123456789abcdef0123456789abcdef"):
    # Source-derived xunit.assert 2.9.3 formatting; this is not runtime evidence.
    if method != "LiteralAndDecoy_DeletesLiteralAndRetainsDecoy":
        expected, actual = (("NoContent", "BadRequest") if method ==
            "LiteralOnly_DeletesExactObjectAndMetadata" else ("BadRequest", "NoContent"))
        return f"Assert.Equal() Failure: Values differ\nExpected: {expected}\nActual:   {actual}"
    normalized = "orders/" + coordinate_id + "/ชิ้นงาน-cafe\u0301.step"
    literal = "  " + normalized + "  "
    preview = lambda value: '"' + value[:50] + '"···'
    pointer = " " * 24
    return ("Assert.Equal() Failure: Collections differ\n" + pointer + "↓ (pos 0)\n"
            + "Expected: string[]     [" + preview(literal) + "]\n"
            + "Actual:   List<string> [" + preview(normalized) + "]\n"
            + pointer + "↑ (pos 0)")


def delete_http_assertion_frame(stack, test_class, stage):
    frame = re.compile(rf"^[ \t]*at {re.escape(test_class)}\.AssertDeleteAsync"
                       rf"\([^\r\n]*\) in [^\r\n]*LegacyLiteralDeleteHttpBoundaryTests\.cs:line {stage}[ \t]*$")
    return any(frame.fullmatch(line) for line in stack.splitlines())


def verify_delete_focus_rows(rows, baseline):
    expected = reviewed_delete_additions()
    require(len(rows) == 23 and Counter((r["class"], r["method"], r["name"]) for r in rows) == expected,
            "Delete focus changed frozen23 identities")
    failures = 0
    for row in rows:
        unit = row["class"].endswith(".FileDeleteLiteralIdentityTests")
        failed = baseline and row["method"] in (DELETE_UNIT_FAILURES if unit else DELETE_HTTP_FAILURES)
        require(row["outcome"] == ("Failed" if failed else "Passed"), "Unexpected delete causal outcome")
        if failed:
            failures += 1
            require(row["errorInfo"], "Delete baseline failure lacks ErrorInfo")
            if unit:
                helper = ("AssertRejectedAsync" if "Control" in row["method"] else
                          "AssertFailureAsync" if row["method"] in {
                              "Delete_MissingMetadata_PreservesMetadata",
                              "Delete_ProviderFailure_PreservesMetadata"} else "AssertLiteralAsync")
                require(row["class"] + "." + helper in row["stack"],
                        "Delete baseline failure lacks reviewed helper stack")
                require("Moq.MockException" in row["message"] and "ExistsAsync" in row["message"],
                        "Delete baseline did not fail at exact metadata coordinate boundary")
            else:
                stage = 52 if row["method"] == "LiteralAndDecoy_DeletesLiteralAndRetainsDecoy" else 51
                if _NATIVE_FIXTURES:
                    # The separately hash-pinned native HTTP fixture adds four
                    # setup lines; the assertion and its expected outcome are unchanged.
                    stage += 4
                require(delete_http_assertion_frame(row["stack"], row["class"], stage),
                        "Delete HTTP baseline failed at wrong assertion stage")
                message = row["message"].replace("\r\n", "\n")
                coordinate = re.search(r'Expected: string\[\]     \["  orders/([0-9a-f]{32})/', message)
                require(message == delete_http_failure_message(row["method"],
                        coordinate.group(1) if coordinate else "0123456789abcdef0123456789abcdef"),
                        "Delete HTTP baseline failure is not the expected coordinate/status assertion")
        else:
            require(not row["errorInfo"], "Delete passing control contains ErrorInfo")
    require(failures == (13 if baseline else 0), "Delete baseline failure count differs")
    return rows


def fetch_delete_baseline(output):
    timeout, git = shutil.which("timeout"), shutil.which("git")
    require(timeout and git, "Missing bounded delete provenance tools")
    command = [timeout, "--signal=TERM", "--kill-after=5s", "30s", git, "fetch", "--no-tags",
               "--no-recurse-submodules", "--depth=1",
               "https://github.com/MALIEV-Co-Ltd/Legacy.Maliev.FileService.git", DELETE_BASELINE_COMMIT]
    record = {"name": "immutable-delete-baseline-fetch", "command": command,
              "startedUtc": datetime.now(timezone.utc).isoformat()}
    with (output / "baseline-fetch.log").open("wb") as log:
        with subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT) as process:
            record["pid"] = process.pid
            stat = Path(f"/proc/{process.pid}/stat").read_text()
            record["kernelStartTicks"] = stat[stat.rfind(")") + 2:].split()[19]
            record["executable"] = os.readlink(f"/proc/{process.pid}/exe")
            record["returnCode"] = process.wait()
            record["exitVerified"] = process.poll() is not None
            record_group_exit(record, output / "baseline-fetch-custody.json", [record])
    require(record["returnCode"] == 0, "Immutable delete baseline fetch failed")
    commit = subprocess.check_output([git, "rev-parse", "FETCH_HEAD"], timeout=20).decode().strip()
    blob = subprocess.check_output([git, "rev-parse", DELETE_BASELINE_COMMIT + ":" + DELETE_SERVICE], timeout=20).decode().strip()
    data = subprocess.check_output([git, "show", DELETE_BASELINE_COMMIT + ":" + DELETE_SERVICE], timeout=20)
    original = verify_delete_baseline_identity(commit, blob, data)
    (output / "baseline-provenance.json").write_text(json.dumps(
        {"commit": commit, "blob": blob, "sha256": digest(original)}, indent=2) + "\n")
    return original


def delete_correction_disabled(corrected):
    # Remove only the reviewed independent null-signing guard before the older delete/move inverse.
    corrected = null_signing_correction_disabled(corrected)
    helper = b'''    private string RequireExistingObjectIdentity(string objectName)
    {
        var safetyName = names.RequireObjectName(objectName);
        RequireGenericObject(safetyName);
        if (objectName.Any(char.IsControl))
        {
            throw new FileUploadValidationException("Object name is invalid");
        }

        return objectName;
    }

'''
    call = b"objectName = RequireExistingObjectIdentity(objectName);"
    require(corrected.count(helper) == 1 and corrected.count(call) == 1,
            "Delete correction block/call count differs")
    disabled = corrected.replace(helper, b"").replace(call,
        b"objectName = names.RequireObjectName(objectName);\n        RequireGenericObject(objectName);")
    # The immutable whole-file DELETE baseline predates the independent move fix.
    # Reverse only its exact reviewed hunk for historical source reconstruction;
    # the finally path restores the entire current corrected file before full tests.
    move = b'''        var sourceSafetyName = names.RequireObjectName(sourceObjectName);
        var destinationSafetyName = names.RequireObjectName(destinationObjectName);
        RequireGenericObject(sourceSafetyName);
        RequireGenericObject(destinationSafetyName);
        if (sourceObjectName.Any(char.IsControl) || destinationObjectName.Any(char.IsControl))
            throw new FileUploadValidationException("Object name is invalid");'''
    require(disabled.count(move) == 1, "Reviewed move correction block differs")
    disabled = disabled.replace(move, b'''        sourceObjectName = names.RequireObjectName(sourceObjectName);
        destinationObjectName = names.RequireObjectName(destinationObjectName);
        RequireGenericObject(sourceObjectName);
        RequireGenericObject(destinationObjectName);''')
    require(digest(disabled) == DELETE_BASELINE_SHA256, "Delete correction-disabled source differs from immutable baseline")
    return disabled


def verify_delete_focus(path, baseline):
    return verify_delete_focus_rows(read_trx(path, strict_clean_run=not baseline), baseline)


def prove_delete_causal(repo, output, run, build, tests, head, inventory):
    output.mkdir(exist_ok=False)
    service = repo / DELETE_SERVICE
    corrected = service.read_bytes()
    additions = json.loads(Path(DELETE_LITERAL_INVENTORY).read_text())
    frozen = {row["path"]: (repo / row["path"]).read_bytes() for row in additions["sources"]}
    reviewed_delete_additions()
    require(subprocess.check_output(["git", "show", head + ":" + DELETE_SERVICE], timeout=20) == corrected,
            "Delete candidate source differs from proposed head")
    original = fetch_delete_baseline(output)
    require(delete_correction_disabled(corrected) == original, "Delete disabled source is not exact accepted baseline")
    focus = tests + ["--filter", "FullyQualifiedName~FileDeleteLiteralIdentityTests|FullyQualifiedName~LegacyLiteralDeleteHttpBoundaryTests"]
    error = None
    try:
        require(run("delete-candidate-focus", focus + ["--logger", "trx;LogFileName=candidate.trx", "--results-directory", str(output)], 120, output) == 0,
                "Delete candidate focus failed")
        verify_delete_focus(output / "candidate.trx", False)
        service.write_bytes(original)
        require(run("delete-baseline-build", build, 180, output) == 0, "Delete baseline build failed")
        build_ok(output / "delete-baseline-build.log")
        require(service.read_bytes() == original and all((repo / path).read_bytes() == data for path, data in frozen.items()),
                "Delete baseline source/tests changed")
        require(run("delete-baseline-focus", focus + ["--logger", "trx;LogFileName=baseline.trx", "--results-directory", str(output)], 120, output) == 1,
                "Delete baseline exit is not exactly one")
        verify_delete_focus(output / "baseline.trx", True)
    except BaseException as exception:
        error = exception
    finally:
        service.write_bytes(corrected)
        require(service.read_bytes() == corrected and all((repo / path).read_bytes() == data for path, data in frozen.items()),
                "Delete corrected source/test restore failed")
    if error:
        raise error
    require(run("delete-restored-build", build, 180, output) == 0, "Delete restored build failed")
    build_ok(output / "delete-restored-build.log")
    require(run("delete-restored-full", tests + ["--logger", "trx;LogFileName=restored-full.trx", "--results-directory", str(output)], 600, output) == 0,
            "Delete restored full suite failed")
    restored = verify_full(output / "restored-full.trx", inventory)
    require(service.read_bytes() == corrected and all((repo / path).read_bytes() == data for path, data in frozen.items()),
            "Delete final source custody changed")
    receipt = {"head": head, "baselineCommit": DELETE_BASELINE_COMMIT, "baselineBlob": DELETE_BASELINE_BLOB,
               "baselineServiceSha256": digest(original), "candidateServiceSha256": digest(corrected),
               "immutableTests": {path: digest(data) for path, data in frozen.items()},
               "baselineTenControlsPassedThirteenExpectedFailures": True, "candidate23Passed": True,
               "restoredFullPassed": len(restored), "sourceRestored": True,
               "rawFiles": {p.name: digest(p.read_bytes()) for p in output.iterdir() if p.suffix in {".trx", ".log"}}}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")

def prove_credential_focus(repo, output, run, tests, head):
    output.mkdir(exist_ok=False)
    frozen = {path: (repo / path).read_bytes() for path in
              (CREDENTIAL_TEST, "Legacy.Maliev.FileService.Api/FileServiceRuntimeRegistration.cs")}
    require(run("credential6", tests + ["--filter", "FullyQualifiedName~CredentialRegistrationCompatibilityTests",
                "--logger", "trx;LogFileName=credential6.trx", "--results-directory", str(output)],
                120, output) == 0, "Credential focus execution failed")
    rows = verify_credential_focus(output / "credential6.trx")
    require(all((repo / path).read_bytes() == content for path, content in frozen.items()),
            "Credential focused source custody changed")
    receipt = {"head": head, "acceptedSixPassed": len(rows), "sourceUnchanged": True,
               "immutableTests": {path: digest(data) for path, data in frozen.items()},
               "rawFiles": {path.name: digest(path.read_bytes()) for path in output.iterdir()
                            if path.suffix in {".trx", ".log"}}}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


def prove_signing_focus(repo, output, run, tests, head):
    output.mkdir(exist_ok=False)
    reviewed_existing_signing_identities()
    reviewed_signed_download_additions()
    reviewed_synchronous_signing_additions()
    additional_source = json.loads(Path(SIGNED_DOWNLOAD_INVENTORY).read_text())["sources"][0]["path"]
    sync_sources = [row["path"] for row in json.loads(Path(SYNC_SIGNING_INVENTORY).read_text())["sources"]]
    frozen = {path: (repo / path).read_bytes() for path in (SIGNED_EXISTING_TEST, additional_source, *sync_sources)}
    require(run("signing17", tests + ["--filter",
                "FullyQualifiedName~LegacySignedDownloadAsyncBoundaryTests|FullyQualifiedName~GoogleCloudObjectStorageSignedUrlTests|FullyQualifiedName~LegacySignedDownloadSynchronousBoundaryTests",
                "--logger", "trx;LogFileName=signing17.trx", "--results-directory", str(output)],
                120, output) == 0, "Signing focus execution failed")
    rows = verify_signing_focus(output / "signing17.trx")
    require(all((repo / path).read_bytes() == content for path, content in frozen.items()),
            "Signing focused source custody changed")
    receipt = {"head": head, "acceptedEightPlusThreePlusSixPassed": len(rows),
               "immutableTests": {path: digest(data) for path, data in frozen.items()},
               "rawFiles": {path.name: digest(path.read_bytes()) for path in output.iterdir()
                            if path.suffix in {".trx", ".log"}}, "sourceUnchanged": True}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


def verify_move_focus(path):
    rows = read_trx(path, strict_clean_run=True)
    require(len(rows) == 8 and Counter((row["class"], row["method"], row["name"]) for row in rows)
            == reviewed_move_additions() and all(row["outcome"] == "Passed" and not row["errorInfo"] for row in rows),
            "Move focus must pass exact reviewed eight")
    return rows


def prove_move_focus(repo, output, run, tests, head):
    output.mkdir(exist_ok=False)
    reviewed_move_additions()
    source = json.loads(Path(MOVE_LITERAL_INVENTORY).read_text())["sources"][0]["path"]
    frozen = (repo / source).read_bytes()
    require(run("move8", tests + ["--filter", "FullyQualifiedName~CurrentLiteralMove_",
                "--logger", "trx;LogFileName=move8.trx", "--results-directory", str(output)],
                120, output) == 0, "Move focus execution failed")
    rows = verify_move_focus(output / "move8.trx")
    require((repo / source).read_bytes() == frozen, "Move focused source custody changed")
    receipt = {"head": head, "reviewedMoveEightPassed": len(rows), "immutableTest": {source: digest(frozen)},
               "rawFiles": {path.name: digest(path.read_bytes()) for path in output.iterdir()
                            if path.suffix in {".trx", ".log"}}, "sourceUnchanged": True}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


def verify_redis_focus(path):
    rows = read_trx(path, strict_clean_run=True)
    original = Counter({(row["className"], row["method"], row["testName"]): row["executions"]
                        for row in prior_inventory()["rows"] if row["className"] == REDIS_REAL_CLASS})
    native = native_additions() if _NATIVE_FIXTURES else Counter()
    expected = original + reviewed_redis_additions() + native
    require(sum(original.values()) == 9 and len(rows) == 16 + sum(native.values())
            and Counter((row["class"], row["method"], row["name"]) for row in rows) == expected
            and all(row["outcome"] == "Passed" and not row["errorInfo"] for row in rows),
            "Redis focus must pass exact original nine plus seven model cases")
    return rows


def prove_redis_focus(repo, output, run, tests, head):
    output.mkdir(exist_ok=False)
    reviewed_redis_additions()
    sources = json.loads(Path(REDIS_MODEL_INVENTORY).read_text())["sources"]
    frozen = {row["path"]: (repo / row["path"]).read_bytes() for row in sources}
    redis_filter = "FullyQualifiedName~RedisUploadIdempotencyStoreTests|FullyQualifiedName~RedisUploadAcquisitionOutcomeTests"
    if _NATIVE_FIXTURES:
        diagnostics = next(p for p in NATIVE_TEST_SOURCE_SHA256 if p.endswith("TransportDiagnosticsTests.cs"))
        frozen[diagnostics] = (repo / diagnostics).read_bytes()
        redis_filter += "|FullyQualifiedName~RedisUploadIdempotencyTransportDiagnosticsTests"
    require(run("redis16", tests + ["--filter", redis_filter,
                "--logger", "trx;LogFileName=redis16.trx", "--results-directory", str(output)],
                120, output) == 0, "Redis diagnostic focus execution failed")
    rows = verify_redis_focus(output / "redis16.trx")
    require(all((repo / path).read_bytes() == data for path, data in frozen.items()), "Redis focused source changed")
    receipt = {"head": head, "originalNinePlusSevenModelsPassed": 16,
               "additionalNativePasses": len(rows) - 16,
               "immutableTests": {path: digest(data) for path, data in frozen.items()},
               "rawFiles": {path.name: digest(path.read_bytes()) for path in output.iterdir()
                            if path.suffix in {".trx", ".log"}}, "sourceUnchanged": True,
               "runtimeCauseConfirmed": False}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


def main():
    global _NATIVE_FIXTURES
    require(sys.platform == "linux" and os.environ.get("GITHUB_ACTIONS") == "true", "Hosted ordinary runner only; no local SDK custody")
    root = Path(sys.argv[1]).resolve()
    repo = Path.cwd()
    require_native_fixtures(repo)
    _NATIVE_FIXTURES = True
    require(root == repo / "runner-results", "Unexpected evidence root")
    output = root / "local-date-causal"
    output.mkdir(exist_ok=False)
    controller, test = repo / CONTROLLER, repo / TEST
    corrected, test_bytes = controller.read_bytes(), test.read_bytes()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], timeout=20).decode().strip()
    require(subprocess.check_output(["git", "show", head + ":" + CONTROLLER], timeout=20) == corrected
            and subprocess.check_output(["git", "show", head + ":" + TEST], timeout=20) == test_bytes, "Dirty source inputs")
    original = fetch_baseline(output)
    composed_baseline = compose_upload_prefix_date_baseline(corrected, original)
    inventory = json.loads((repo / "docs/local-date-prior1567-inventory.json").read_text())
    original_full = [p for p in root.rglob("*.trx") if output not in p.parents]
    require(len(original_full) == 1, "Expected one original full-suite TRX")
    require_native_trx(original_full[0])
    verify_full(original_full[0], inventory)
    commands = []
    dotnet, timeout = shutil.which("dotnet"), shutil.which("timeout")
    require(dotnet and timeout, "Missing ordinary runner tools")

    def run(name, arguments, seconds, evidence_output=None):
        directory = output if evidence_output is None else evidence_output
        available = next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:"))
        require(int(available) >= 4194304, "Fixed 4GiB memory admission blocked")
        command = [timeout, "--signal=TERM", "--kill-after=15s", str(seconds) + "s", dotnet, *arguments]
        record = {"name": name, "command": command, "startedUtc": datetime.now(timezone.utc).isoformat()}
        commands.append(record)
        with (directory / (name + ".log")).open("wb") as log:
            # GNU timeout owns the bounded process group; no detached SDK workers or imported job roles.
            with subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT) as process:
                record["pid"] = process.pid
                stat = Path(f"/proc/{process.pid}/stat").read_text()
                record["kernelStartTicks"] = stat[stat.rfind(")") + 2:].split()[19]
                record["executable"] = os.readlink(f"/proc/{process.pid}/exe")
                record["returnCode"] = process.wait()
                record["exitVerified"] = process.poll() is not None
                record_group_exit(record, directory / "command-custody.json", commands)
        return record["returnCode"]

    build = ["build", "Legacy.Maliev.FileService.slnx", "--configuration", "Release", "--no-restore", "--disable-build-servers",
             "-p:UseLocalMalievDependencies=true", "-p:GITHUB_ACTIONS=false", "-p:UseSharedCompilation=false", "-nodeReuse:false", "-warnaserror"]
    tests = ["test", "Legacy.Maliev.FileService.Tests/Legacy.Maliev.FileService.Tests.csproj", "--configuration", "Release",
             "--no-build", "--no-restore", "--disable-build-servers", "-p:UseLocalMalievDependencies=true", "-p:GITHUB_ACTIONS=false", "-p:VSTestCollect="]
    prove_upload_prefix_focus(repo, root / "upload-prefix-focus", run, tests, head)
    commands = []
    prove_upload_size_focus(repo, root / "upload-name-size-focus", run, tests, head)
    commands = []
    prove_private_console_focus(repo, root / "private-console-focus", run, tests, head)
    commands = []
    date_filter = local_date_focus_filter(inventory)
    error = None
    try:
        require(run("candidate-focus", tests + ["--filter", date_filter, "--logger", "trx;LogFileName=candidate.trx", "--results-directory", str(output)], 120) == 0, "Candidate focus failed")
        verify_focus(output / "candidate.trx", False)
        controller.write_bytes(composed_baseline)
        require(run("baseline-build", build, 180) == 0, "Baseline build failed")
        build_ok(output / "baseline-build.log")
        require(test.read_bytes() == test_bytes and controller.read_bytes() == composed_baseline, "Baseline source changed")
        require(run("baseline-focus", tests + ["--filter", date_filter, "--logger", "trx;LogFileName=baseline.trx", "--results-directory", str(output)], 120) == 1, "Baseline exit is not exactly one")
        verify_focus(output / "baseline.trx", True)
    except BaseException as exception:
        error = exception
    finally:
        controller.write_bytes(corrected)
        require(controller.read_bytes() == corrected and test.read_bytes() == test_bytes, "Corrected source restore failed")
        (output / "command-custody.json").write_text(json.dumps(commands, indent=2) + "\n")
    # A failed baseline still restores source; it cannot be treated as a green causal proof.
    if error:
        raise error
    require(run("restored-build", build, 180) == 0, "Restored build failed")
    build_ok(output / "restored-build.log")
    require(run("restored-full", tests + ["--logger", "trx;LogFileName=restored-full.trx", "--results-directory", str(output)], 600) == 0, "Restored full suite failed")
    restored = verify_full(output / "restored-full.trx", inventory)
    require(controller.read_bytes() == corrected and test.read_bytes() == test_bytes, "Final source identity changed")
    receipt = {"head": head, "baselineControllerSource": OLD, "correctedControllerSha256": digest(corrected),
               "baselineControllerSha256": digest(composed_baseline),
               "immutableBaselineControllerSha256": digest(original), "immutableBaselineBlob": BASELINE_BLOB,
               "baselineComposition": "Reviewed prefix overload retained; only GetLocalNow changed to GetUtcNow",
               "immutableTestSha256": digest(test_bytes),
               "baselineSixLocalFailedEightControlsPassed": True, "candidateFourteenPassed": True, "restoredFullPassed": len(restored),
               "prior1567IdentitiesRetained": True, "originalFullTrxSha256": digest(original_full[0].read_bytes()),
               "sourceRestored": True, "commands": commands,
               "rawFiles": {p.name: digest(p.read_bytes()) for p in output.iterdir() if p.suffix in {".trx", ".log"}}}
    (output / "command-custody.json").write_text(json.dumps(commands, indent=2) + "\n")
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    commands = []
    prove_delete_causal(repo, root / "delete-literal-causal", run, build, tests, head, inventory)
    commands = []
    prove_signing_focus(repo, root / "signed-download-focus", run, tests, head)
    commands = []
    prove_credential_focus(repo, root / "credential-registration-focus", run, tests, head)
    commands = []
    prove_move_focus(repo, root / "literal-move-focus", run, tests, head)
    commands = []
    prove_redis_focus(repo, root / "redis-acquisition-focus", run, tests, head)


if __name__ == "__main__":
    main()
