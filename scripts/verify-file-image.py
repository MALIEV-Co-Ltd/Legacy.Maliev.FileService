"""Branch-only proof of the FileService Dockerfile. No runtime or publication."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import sys
import tarfile

REPOSITORY = "MALIEV-Co-Ltd/Legacy.Maliev.FileService"
BRANCH = "refs/heads/codex/file-image-proof-156"
WORKFLOW = ".github/workflows/file-image-proof.yml"
ADDED = {WORKFLOW, "scripts/verify-file-image.py", "scripts/test_verify_file_image.py"}
HELPER = "scripts/verify-intranet-build-context.py"
HELPER_COMMIT = "78090596e160d7dcab77feffaede4e183afdda55"
HELPER_TREE = "9e5fb6f72744a1ae5cedc258e3f21767d0829170"
HELPER_DIGEST = "c40db97ee8149f47214b630a5d248b4a3c0684881e58fbf4f7f348b6c28bccd2"
API = "Legacy.Maliev.FileService.Api"
DOCKERFILE = API + "/Dockerfile"
SOURCE = "efce8b5aecb7d4c8319cb1f763213021d83abcf3"
LIBRARY_DIGEST = "194106fecead84b21ae8d5d9f4ea006ebf37ff22bc6d02e24bb99597a903639f"
ROOTS = {
    "controller": ("", SOURCE, "abf5f76ee9b11065d0f8516d6dbaf10a758a2b56", 349,
                   "a147597e93b9f7a780b0e05f223ca70d98d0fa742056575c62f25ec28dbcf46a"),
    "defaults": (".dependencies/Legacy.Maliev.ServiceDefaults", "abfd1a32cd6b4e96cd7657eb662d90f0d3dd9de0",
                 "df23f958efb9525f3e519b6e92e4bb0032812d6d", 194,
                 "b50edc59c8ae557bfaa0fce09be4e158358a69982a6acd0ee4a175c5579a50b5"),
    "contracts": (".dependencies/Legacy.Maliev.CompatibilityContracts", "fe17b8cea8ace3eef5434f8b29c9038f5c975613",
                  "2d3bcdc7f093fac096128dfb00193aa145776c5b", 33,
                  "2e7f25ed8c47c255b34a685144d379c2fa70d86fc7db8a528b03ef217ba4f8f3"),
}
ASSEMBLIES = (API, "Legacy.Maliev.FileService.Application", "Legacy.Maliev.FileService.Data",
              "Legacy.Maliev.FileService.Domain", "Legacy.Maliev.CompatibilityContracts",
              "Legacy.Maliev.ServiceDefaults")
RUNTIMES = ("Microsoft.NETCore.App", "Microsoft.AspNetCore.App")
PINNED = ("Microsoft.Bcl.Cryptography/10.0.16", "Microsoft.EntityFrameworkCore/10.0.15",
          "Npgsql.EntityFrameworkCore.PostgreSQL/10.0.3", "StackExchange.Redis/3.4.31",
          "Google.Apis.Auth/1.77.0")


def require(condition, name):
    if not condition:
        raise ValueError(name)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(data):
    return digest(json.dumps(data, sort_keys=True).encode())


def git(path, *args):
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(path), *args],
                            env={"PATH": "/usr/bin:/bin", "GIT_TERMINAL_PROMPT": "0",
                                 "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
                            check=True, timeout=45, capture_output=True, stdin=subprocess.DEVNULL)
    return result.stdout


def require_clean(path, commit, tree):
    require(path.is_dir() and path.resolve() == path, "invalid_workspace")
    require(git(path, "rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines() == [commit, tree]
            and not git(path, "status", "--porcelain"), "checkout_not_exact")


def custody(root):
    directory = root / "custody"
    require_clean(directory, HELPER_COMMIT, HELPER_TREE)
    path = directory / HELPER
    require(path.is_file() and path.resolve() == path and digest(path.read_bytes()) == HELPER_DIGEST,
            "lifecycle_helper_not_exact")
    desc = importlib.util.spec_from_file_location("reviewed_owner", path)
    helper = importlib.util.module_from_spec(desc)
    desc.loader.exec_module(helper)
    return helper


def controller(path, revision):
    require(re.fullmatch("[0-9a-f]{40}", revision), "invalid_revision")
    require(git(path, "rev-list", "-1", "--parents", "HEAD").decode().split() == [revision, SOURCE]
            and not git(path, "status", "--porcelain"), "controller_parent_changed")
    rows = git(path, "diff", "--no-renames", "--name-status", SOURCE, revision).decode().splitlines()
    require(len(rows) == len(ADDED) and set(rows) == {"A\t" + p for p in ADDED}, "controller_scope_changed")
    for name in ADDED:
        child = path / name
        require(child.resolve() == child and child.is_file()
                and child.read_bytes() == git(path, "show", revision + ":" + name), "controller_bytes_changed")


def materialize(source, destination, count, expected):
    require(len(source) <= 10 * 1024 * 1024, "source_archive_too_large")
    files = {}
    with tarfile.open(fileobj=io.BytesIO(source), mode="r:") as archive:
        for entry in archive:
            name = entry.name
            path = PurePosixPath(name)
            require(path.parts and not path.is_absolute() and ".." not in path.parts
                    and "\\" not in name and path.as_posix() == name and ".git" not in path.parts
                    and ".dependencies" not in path.parts, "unsafe_source_path")
            if entry.isdir():
                continue
            require(entry.isfile() and name not in files and len(files) < count
                    and not name.lower().endswith((".pfx", ".pem", ".key", ".env")), "unsafe_source_member")
            stream = archive.extractfile(entry)
            value = stream.read()
            files[name] = digest(value)
            target = destination / name
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with target.open("xb") as output:
                output.write(value)
    require(len(files) == count and fingerprint(files) == expected, "wrong_context")
    return files


def context(root, destination):
    destination.mkdir(mode=0o700)
    receipts = {}
    for checkout, (prefix, sha, tree, count, expected) in ROOTS.items():
        source = root / checkout
        if checkout != "controller":
            require_clean(source, sha, tree)
        require(git(source, "rev-parse", sha + "^{tree}").decode().strip() == tree, "tree_changed")
        files = materialize(git(source, "archive", "--format=tar", sha), destination / prefix, count, expected)
        receipts[checkout] = {"commit": sha, "tree": tree, "files": len(files), "sha256": fingerprint(files)}
    verify_context(destination)
    return receipts


def verify_context(destination):
    for name, expected in ((DOCKERFILE, "4669babf44828b77106fa1d7316f7ab591347ed5a8090650fd385a57cec86861"),
                           (".dockerignore", "5984866d3f136fd22a64d3147c942eac8423638bf2f5703232c2d11cc1ed0db5"),
                           (".github/workflows/publish-image.yml",
                            "43571eeabb72ed1a1e2508fcaadd225f95e3941b640bc438e572252ba9b19741")):
        require(digest((destination / name).read_bytes()) == expected, "critical_input_changed")
    require(all(not (destination / name).exists() for name in ADDED), "controller_leaked_into_build")


def verify_configuration(info, image):
    require(info["Id"] == image and re.fullmatch(r"sha256:[0-9a-f]{64}", image)
            and info["Os"] == "linux" and info["Architecture"] == "amd64", "wrong_image")
    config = info["Config"]
    require(config["WorkingDir"] == "/app" and config["Entrypoint"] == ["dotnet", API + ".dll"]
            and not config.get("Cmd") and not config.get("Volumes")
            and config.get("ExposedPorts") == {"8080/tcp": {}}, "invalid_image_config")
    values = config["Env"]
    require(values.count("ASPNETCORE_URLS=http://+:8080") == 1
            and sum(v.startswith("ASPNETCORE_URLS=") for v in values) == 1
            and config["User"] == "1654" and values.count("APP_UID=1654") == 1
            and sum(v.startswith("APP_UID=") for v in values) == 1, "wrong_runtime_defaults")


def create_stopped(owner, image):
    require(not owner.state["containers"] and list(owner.state["images"].values()) == [image],
            "unexpected_private_resources")
    name = "file-inspection-" + owner.owner
    owner.state["containers"][name] = None
    owner.save()
    cid = owner.require(["create", "--name", name, "--network", "none", "--read-only", "--cap-drop", "ALL",
                         "--security-opt", "no-new-privileges", "--entrypoint", "/not-executed", image])
    require(re.fullmatch(r"[0-9a-f]{64}", cid), "unidentified_container")
    owner.state["containers"][name] = cid
    owner.save()
    verify_stopped(owner, image, cid)
    return cid


def verify_stopped(owner, image, cid):
    info, = json.loads(owner.require(["container", "inspect", cid]))
    host = info["HostConfig"]
    require(info["Id"] == cid and info["Image"] == image and info["State"]["Status"] == "created"
            and info["State"]["Running"] is False and info["State"]["Pid"] == 0
            and info["Path"] == "/not-executed" and info["Config"]["Entrypoint"] == ["/not-executed"]
            and not info["Mounts"] and not host.get("Binds") and not host.get("PortBindings")
            and not host.get("Privileged") and host["NetworkMode"] == "none" and host["ReadonlyRootfs"] is True
            and not host.get("CapAdd") and host["CapDrop"] == ["ALL"]
            and host["SecurityOpt"] in (["no-new-privileges"], ["no-new-privileges=true"]),
            "container_not_isolated")


def resolved_inputs(output):
    result = {}
    for image in ("sdk", "aspnet"):
        pattern = r"\bFROM mcr\.microsoft\.com/dotnet/" + image + r":11\.0@(sha256:[0-9a-f]{64})(?=\s|$)"
        matches = set(re.findall(pattern, output, re.MULTILINE))
        require(len(matches) == 1, "base_digest_unconfirmed")
        result[image] = matches.pop()
    require(result["sdk"] != result["aspnet"], "base_digests_not_distinct")
    return result


def verify_payload(libraries, runtime):
    require(libraries["runtimeTarget"]["name"] == ".NETCoreApp,Version=v11.0"
            and set(libraries["targets"]) == {".NETCoreApp,Version=v11.0"}, "invalid_dependency_runtime")
    deps = libraries["libraries"]
    require(all(k in deps for k in PINNED) and all(deps[name + "/1.0.0"]["type"] == "project"
                                                    for name in ASSEMBLIES), "dependency_changed")
    require(fingerprint(deps) == LIBRARY_DIGEST, "dependency_inventory_changed")
    opts = runtime["runtimeOptions"]
    frameworks = [{"name": name, "version": "11.0.0"} for name in RUNTIMES]
    require(opts["tfm"] == "net11.0" and opts["frameworks"] == frameworks, "invalid_runtime_config")


def inspect_filesystem(stream):
    dependencies = API + ".deps.json"
    runtime = API + ".runtimeconfig.json"
    required = {"app/" + name + ".dll" for name in ASSEMBLIES}
    required.update({"app/" + dependencies, "app/" + runtime})
    system = dict(zip(RUNTIMES, ("System.Private.CoreLib.dll", "Microsoft.AspNetCore.dll")))
    present = {}
    metadata = {}
    runtimes = {}
    app_files = set()
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for index, entry in enumerate(archive):
            path = PurePosixPath(entry.name)
            require(index < 100000 and not path.is_absolute() and ".." not in path.parts
                    and "\\" not in entry.name, "invalid_filesystem_entry")
            if entry.isdir():
                continue
            key = path.as_posix()
            if key.startswith("usr/share/dotnet/shared/") and len(path.parts) == 7:
                framework, version, name = path.parts[4:]
                if framework in system and name == system[framework]:
                    require(framework not in runtimes and entry.isfile() and entry.size > 0
                            and re.fullmatch(r"11\.0\.[0-9]+", version), "invalid_runtime_content")
                    runtimes[framework] = version
            if not key.startswith("app/"):
                continue
            require(entry.isfile() and key not in app_files and len(app_files) < 4096
                    and not key.lower().endswith((".pem", ".pfx", ".key", ".env", ".csproj", ".nupkg"))
                    and key != "app/" + API and all(n not in path.parts for n in (".git", ".dependencies", "obj")),
                    "unreviewed_app_output")
            app_files.add(key)
            if key not in required:
                continue
            require(0 < entry.size <= 32 * 1024 * 1024 and (entry.uid, entry.gid) == (1654, 1654),
                    "invalid_app_file")
            data = archive.extractfile(entry).read()
            if key.endswith(".dll"):
                require(data.startswith(b"MZ"), "invalid_dotnet_binary")
            else:
                metadata[path.name] = json.loads(data)
            present[key] = digest(data)
    require(set(present) == required and set(runtimes) == set(system)
            and len(set(runtimes.values())) == 1, "incomplete_image")
    verify_payload(metadata[dependencies], metadata[runtime])
    return {"fileSha256": present, "librariesSha256": LIBRARY_DIGEST,
            "runtimeVersions": runtimes, "applicationFiles": len(app_files)}


def identity(env):
    for key, expected in {
        "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64", "GITHUB_JOB": "file-image-proof", "GITHUB_EVENT_NAME": "push",
        "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_REPOSITORY_ID": "1301165462",
        "GITHUB_REF": BRANCH, "GITHUB_WORKFLOW_REF": REPOSITORY + "/" + WORKFLOW + "@" + BRANCH
    }.items():
        require(env.get(key) == expected, "hosted_proof_only")
    revision = env["GITHUB_SHA"]
    require(re.fullmatch("[0-9a-f]{40}", revision) and revision == env.get("GITHUB_WORKFLOW_SHA")
            and all(re.fullmatch("[1-9][0-9]{0,19}", env[key])
                    for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")), "wrong_run")
    return {"run": env["GITHUB_RUN_ID"], "attempt": env["GITHUB_RUN_ATTEMPT"], "job": env["GITHUB_JOB"],
            "controller": revision, "sourceRevision": SOURCE, "helper": HELPER_COMMIT}


def verify_receipt(record, owner, run):
    require(record["identity"] == run and record["status"] == "image-inspected"
            and record["scope"] == "non-publishing-file-image-build-only"
            and record["lifecycleSha256"] == HELPER_DIGEST
            and all(record[k] is False for k in ("applicationStarted", "published", "deployed"))
            and record["cleaned"] is True and owner.verified(), "unconfirmed_image_result")
    require(list(owner.state["images"].values()) == [record["image"]]
            and list(owner.state["containers"].values()) == [record["container"]]
            and owner.state["cacheRecords"] and owner.state["identity"] == run
            and record["sources"]["controller"]["commit"] == SOURCE
            and record["inspection"]["librariesSha256"] == LIBRARY_DIGEST
            and record["unstartedBeforeAndAfterExport"] is True, "resource_receipt_mismatch")


def build_and_inspect(helper, owner, root, record):
    owner.start()
    record["phase"] = "context"
    directory = owner.private / "context"
    record["sources"] = context(root, directory)
    require(shutil.disk_usage(directory).free >= 8 * 1024**3, "insufficient_runner_space")
    record["phase"] = "build"
    code, output, image = owner.build(directory / DOCKERFILE, directory, timeout=720)
    record["buildOutputSha256"] = digest(output)
    record["buildExit"] = code
    # Keep only closed diagnostic codes. Raw build logs and exported files are never uploaded.
    text = output.decode("utf-8", "replace")
    record["buildCodes"] = sorted(set(re.findall(r"\b(?:NU|MSB|NETSDK|CS)[0-9]{3,5}\b", text)))[:24]
    require(code == 0, "build_failed")
    helper.verify_build_output(text)
    record["image"] = image
    record["phase"] = "inspection"
    record["resolvedImageBases"] = resolved_inputs(text)
    info, = json.loads(owner.require(["image", "inspect", image]))
    verify_configuration(info, image)
    record["container"] = cid = create_stopped(owner, image)
    archive = owner.private / "inspected.tar"
    owner.require(["export", "--output", str(archive), cid])
    require(archive.resolve() == archive and archive.is_file() and 0 < archive.stat().st_size <= 1024**3,
            "invalid_export")
    with archive.open("rb") as stream:
        record["inspection"] = inspect_filesystem(stream)
    verify_stopped(owner, image, cid)
    record["unstartedBeforeAndAfterExport"] = True
    record["phase"] = "cleanup"


def qualify(helper, owner, root, path, run):
    record = {"scope": "non-publishing-file-image-build-only", "identity": run, "status": "pending",
              "applicationStarted": False, "published": False, "deployed": False, "phase": "setup",
              "lifecycleSha256": HELPER_DIGEST, "cleaned": False}
    helper.write_receipt(path, record)
    owner.save()
    try:
        build_and_inspect(helper, owner, root, record)
    except BaseException as error:
        record["status"] = "cancelled" if isinstance(error, KeyboardInterrupt) else "failed"
        if isinstance(error, ValueError) and re.fullmatch("[a-z0-9_]{1,64}", str(error)):
            record["failure"] = str(error)
        raise
    finally:
        try:
            owner.cleanup()
            record["cleaned"] = owner.verified()
            if record["status"] == "pending":
                record["status"] = "image-inspected"
                verify_receipt(record, owner, run)
        except BaseException:
            record["status"] = "cleanup-unconfirmed"
            raise
        finally:
            helper.write_receipt(path, record)


def entrypoint():
    env = os.environ
    run = identity(env)
    require(sys.platform == "linux" and os.getuid() != 0 and sys.argv[1:] in ([], ["--recover"]),
            "hosted_proof_only")
    root = Path(env["GITHUB_WORKSPACE"])
    runner = Path(env["RUNNER_TEMP"])
    require(root.resolve() == root and root.is_dir() and Path(__file__).resolve().parents[2] == root
            and runner.is_dir() and runner.resolve() == runner and not runner.is_relative_to(root)
            and not root.is_relative_to(runner), "runner_workspace_required")
    evidence = runner / "file-image-proof"
    path = evidence / "receipt.json"
    require(not evidence.is_symlink(), "unowned_evidence")
    controller(root / "controller", run["controller"])
    helper = custody(root)
    owner = helper.DockerOwner(runner, evidence, run)
    signal.signal(signal.SIGTERM, helper.cancel)
    signal.signal(signal.SIGINT, helper.cancel)
    if sys.argv[1:]:
        require(not path.is_symlink() and not owner.journal.is_symlink(), "unowned_evidence")
        owner.recover()
        record = json.loads(path.read_bytes())
        verify_receipt(record, owner, run)
        record["secondProcessConfirmed"] = True
        helper.write_receipt(path, record)
        print("Verified the unpublished image, unstarted filesystem inspection and isolated cleanup")
        return
    evidence.mkdir(mode=0o700)
    qualify(helper, owner, root, path, run)


if __name__ == "__main__":
    try:
        entrypoint()
    except (KeyboardInterrupt, Exception):
        raise SystemExit("File image proof unconfirmed. Review bounded evidence.")
