"""Check the SARIF emitted for the packaged is-number fixture on a CI runner."""
import json
from pathlib import PurePosixPath
import sys
from urllib.parse import unquote


def verify(raw):
    report = json.loads(raw)
    assert report["version"] == "2.1.0"
    run, = report["runs"]
    assert run["tool"]["driver"]["name"] == "OpenGuard"
    invocation, = run["invocations"]
    assert invocation["executionSuccessful"] and invocation["exitCode"] == 0
    assert any(p["name"] == "is-number" for p in invocation["properties"]["root_packages"])
    assert isinstance(run["results"], list)
    paths = set()
    for artifact in run["artifacts"]:
        location = artifact["location"]
        assert location["uriBaseId"] == "%SRCROOT%"
        name = unquote(location["uri"])
        assert not PurePosixPath(name).is_absolute() and ".." not in name.split("/")
        assert "\\" not in name and ":" not in name
        paths.add(name)
    assert "package.json" in paths
    for marker in ("file://", "/Users/", "/private/", "/tmp/", "/home/runner/", "startTimeUtc", "endTimeUtc"):
        assert marker not in raw


if __name__ == "__main__":
    verify(sys.stdin.read())
    print("SARIF 2.1.0: is-number root and relative artifacts verified")
