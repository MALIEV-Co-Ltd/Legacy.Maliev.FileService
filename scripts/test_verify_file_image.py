"""Offline proof tests. No engine, network, SDK process or application is used."""
import copy
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("proof", Path(__file__).with_name("verify-file-image.py"))
proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proof)


def archive(rows):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for key, data in rows:
            header = tarfile.TarInfo(key)
            header.uid = header.gid = 1654
            header.size = len(data)
            if data == b"link":
                header.type = tarfile.SYMTYPE
                header.linkname = "other"
            tar.addfile(header, io.BytesIO(data))
    stream.seek(0)
    return stream


class Inputs(unittest.TestCase):
    def test_current_trees_only(self):
        content = [("app/fixture", b"clean")]
        target = proof.fingerprint({"app/fixture": proof.digest(b"clean")})
        with tempfile.TemporaryDirectory() as tmp:
            result = proof.materialize(archive(content).read(), Path(tmp), 1, target)
            self.assertEqual({"app/fixture": proof.digest(b"clean")}, result)
            self.assertEqual(b"clean", (Path(tmp) / "app/fixture").read_bytes())
        for rows in [content + content, [], [("app/fixture", b"other")], [("app/fixture", b"link")],
                     [("../outside", b"clean")], [("/absolute", b"clean")],
                     [(".git/config", b"clean")], [(".dependencies/injected", b"clean")],
                     [(".env", b"clean")], [("sub/fixture.key", b"clean")]]:
            with self.subTest(key=rows[0][0] if rows else ""):
                with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                    proof.materialize(archive(rows).read(), Path(tmp), 1, target)

    def test_controller_identity(self):
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux",
               "RUNNER_ARCH": "X64", "GITHUB_JOB": "file-image-proof", "GITHUB_EVENT_NAME": "push",
               "GITHUB_REPOSITORY": proof.REPOSITORY, "GITHUB_REPOSITORY_ID": "1301165462",
               "GITHUB_REF": proof.BRANCH,
               "GITHUB_WORKFLOW_REF": proof.REPOSITORY + "/" + proof.WORKFLOW + "@" + proof.BRANCH,
               "GITHUB_SHA": "b" * 40, "GITHUB_WORKFLOW_SHA": "b" * 40,
               "GITHUB_RUN_ID": "15", "GITHUB_RUN_ATTEMPT": "2"}
        self.assertEqual(proof.SOURCE, proof.identity(env)["sourceRevision"])
        for field in env:
            with self.subTest(field=field), self.assertRaises(ValueError):
                proof.identity({**env, field: "wrong"})

    def test_both_immutable_base_digests(self):
        lines = ["#6 [stage 1/3] FROM mcr.microsoft.com/dotnet/" + name + ":11.0@sha256:" + c * 64
                 for name, c in [("sdk", "1"), ("aspnet", "2")]]
        self.assertEqual({"sdk", "aspnet"}, set(proof.resolved_inputs("\n".join(lines))))
        for invalid in [[], lines[:1], lines[1:], lines + [lines[0].replace("1" * 64, "3" * 64)]]:
            with self.subTest(lines=invalid), self.assertRaises(ValueError):
                proof.resolved_inputs("\n".join(invalid))


class Filesystem(unittest.TestCase):
    def setUp(self):
        self.image = "sha256:" + "2" * 64
        self.config = {"WorkingDir": "/app", "Entrypoint": ["dotnet", proof.API + ".dll"],
                       "User": "1654", "ExposedPorts": {"8080/tcp": {}},
                       "Env": ["APP_UID=1654", "ASPNETCORE_URLS=http://+:8080"]}
        self.files = {"app/" + name + ".dll": b"MZstub" for name in proof.ASSEMBLIES}
        self.libs = {key: {"type": "package"} for key in proof.PINNED}
        self.libs.update({name + "/1.0.0": {"type": "project"} for name in proof.ASSEMBLIES})
        target = ".NETCoreApp,Version=v11.0"
        self.deps = {"runtimeTarget": {"name": target}, "targets": {target: {}}, "libraries": self.libs}
        self.runtime = {"runtimeOptions": {"tfm": "net11.0",
                        "frameworks": [{"name": name, "version": "11.0.0"} for name in proof.RUNTIMES]}}
        self.deps_path = "app/" + proof.API + ".deps.json"
        self.runtime_path = "app/" + proof.API + ".runtimeconfig.json"
        self.files[self.deps_path] = json.dumps(self.deps).encode()
        self.files[self.runtime_path] = json.dumps(self.runtime).encode()
        for name, binary in zip(proof.RUNTIMES, ("System.Private.CoreLib.dll", "Microsoft.AspNetCore.dll")):
            self.files["usr/share/dotnet/shared/" + name + "/11.0.0/" + binary] = b"MZframework"

    def test_owned_image_configuration(self):
        info = {"Config": self.config, "Id": self.image, "Os": "linux", "Architecture": "amd64"}
        proof.verify_configuration(info, self.image)
        for field, unexpected in [("User", "0"), ("Volumes", {"/tmp": {}}), ("Entrypoint", ["sh"]),
                                  ("Env", self.config["Env"] + ["APP_UID=0"]),
                                  ("ExposedPorts", {"80/tcp": {}}), ("WorkingDir", "/")]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                proof.verify_configuration({**info, "Config": {**self.config, field: unexpected}}, self.image)

    def test_complete_image_payload(self):
        with patch.object(proof, "LIBRARY_DIGEST", proof.fingerprint(self.libs)):
            result = proof.inspect_filesystem(archive(self.files.items()))
            self.assertEqual(set(proof.RUNTIMES), set(result["runtimeVersions"]))
            for field in self.files:
                with self.subTest(missing=field), self.assertRaises(ValueError):
                    proof.inspect_filesystem(archive([(k, v) for k, v in self.files.items() if k != field]))
            for field, value in [(self.deps_path, b"duplicate"), ("app/secret.key", b"stub"),
                                 ("app/.git/config", b"stub"), ("../bad", b"stub"), ("app/entry", b"link")]:
                with self.subTest(extra=field), self.assertRaises(ValueError):
                    proof.inspect_filesystem(archive([*self.files.items(), (field, value)]))

    def test_package_and_framework_drift(self):
        with patch.object(proof, "LIBRARY_DIGEST", proof.fingerprint(self.libs)):
            for name in proof.PINNED:
                invalid = copy.deepcopy(self.deps)
                del invalid["libraries"][name]
                with self.subTest(dependency=name), self.assertRaises(ValueError):
                    proof.verify_payload(invalid, self.runtime)
            with self.assertRaises(ValueError):
                proof.verify_payload(self.deps, {"runtimeOptions": {"tfm": "net10.0"}})
            with self.assertRaises(ValueError):
                proof.verify_payload({**self.deps, "libraries": {**self.libs, "other/1": {}}}, self.runtime)

    def test_container_must_never_start_or_mount_data(self):
        owner = Mock()
        host = {"ReadonlyRootfs": True, "NetworkMode": "none", "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges"]}
        row = {"HostConfig": host, "Image": self.image, "Id": "e" * 64, "Path": "/not-executed",
               "Config": {"Entrypoint": ["/not-executed"]}, "Mounts": [],
               "State": {"Running": False, "Pid": 0, "Status": "created"}}
        owner.require.return_value = json.dumps([row])
        proof.verify_stopped(owner, self.image, row["Id"])
        for bad in [{"State": {"Running": True, "Pid": 50, "Status": "running"}},
                    {"State": {"Running": False, "Pid": 0, "Status": "exited"}}, {"Mounts": ["/tmp"]},
                    *[{"HostConfig": {**host, field: value}} for field, value in
                      [("NetworkMode", "bridge"), ("ReadonlyRootfs", False), ("Privileged", True),
                       ("Binds", ["/tmp"]), ("PortBindings", ["8080"]), ("CapAdd", ["ALL"]),
                       ("CapDrop", []), ("SecurityOpt", [])]]]:
            owner.require.return_value = json.dumps([{**row, **bad}])
            with self.subTest(difference=bad), self.assertRaises(ValueError):
                proof.verify_stopped(owner, self.image, row["Id"])


class Recovery(unittest.TestCase):
    def test_failure_and_interrupt_preserve_cleanup(self):
        for reason in (KeyboardInterrupt(), ValueError("invalid_source")):
            owner, helper = Mock(), Mock()
            owner.start.side_effect = reason
            owner.verified.return_value = False
            with self.assertRaises(type(reason)):
                proof.qualify(helper, owner, None, None, {})
            owner.cleanup.assert_called_once()
            record = helper.write_receipt.call_args.args[1]
            self.assertEqual("cancelled" if isinstance(reason, KeyboardInterrupt) else "failed", record["status"])
            self.assertFalse(record["cleaned"])

    def test_missing_cleanup_never_qualifies(self):
        owner, helper = Mock(), Mock()
        owner.verified.return_value = False
        with patch.object(proof, "build_and_inspect"), self.assertRaises(ValueError):
            proof.qualify(helper, owner, None, None, {})
        self.assertEqual("cleanup-unconfirmed", helper.write_receipt.call_args.args[1]["status"])


if __name__ == "__main__":
    unittest.main()
