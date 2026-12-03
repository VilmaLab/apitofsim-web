import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from vms.ray_auth import local_ray_auth

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "credentials", ["generated", "file", "environment", "disabled"]
)
def test_container_auth_startup(tmp_path, credentials):
    """Exercise the entrypoint without downloading data or starting the app."""
    database_dir = tmp_path / "database"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python").symlink_to(sys.executable)
    fixture = tmp_path / "fixture" / "database.apitofsim"
    fixture.mkdir(parents=True)
    for name in ("database.duckdb", "ase.sqlite.db", "histograms_1000.mmap"):
        (fixture / name).write_text(name)
    archive = tmp_path / "fixture.tar.zst"
    with tarfile.open(archive, "w:zst") as bundle:
        bundle.add(fixture, arcname=fixture.name)
    rclone = bin_dir / "rclone"
    rclone.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "    'lsjson --stat --hash-type MD5 :s3,env_auth:apitofsim-data/database.apitofsim.tar.zst')\n"
        '        echo \'{"IsDir": false, "Size": 100, "ModTime": "2026-12-03T10:00:00Z"}\';;\n'
        "    'cat :s3,env_auth:apitofsim-data/database.apitofsim.tar.zst')\n"
        '        exec cat -- "$TEST_DATABASE_ARCHIVE";;\n'
        "    *) exit 1;;\n"
        "esac\n"
    )
    rclone.chmod(0o755)
    ray = bin_dir / "ray"
    ray.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = status ]; then\n'
        '    if [ -f "$TMPDIR/probe-incomplete" ]; then\n'
        '        echo "Ray status ready"; exit 0\n'
        "    fi\n"
        '    if [ -f "$TMPDIR/probe-attempted" ]; then\n'
        '        touch "$TMPDIR/probe-incomplete"\n'
        '        echo "No cluster status. It may take a few seconds"; exit 0\n'
        "    fi\n"
        '    touch "$TMPDIR/probe-attempted"\n'
        '    echo "Ray status output"\n'
        '    echo "Ray status error" >&2\n'
        "    exit 1\n"
        "fi\n"
        "exec sleep 60\n"
    )
    ray.chmod(0o755)
    dirroof = bin_dir / "dirroof"
    dirroof.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "pathlib.Path(os.environ['TMPDIR'], 'dirroof-args').write_text(\n"
        "    json.dumps(sys.argv[1:]))\n"
        "os.execlp('sleep', 'sleep', '60')\n"
    )
    dirroof.chmod(0o755)
    uvicorn = bin_dir / "uvicorn"
    uvicorn.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, stat\n"
        "path = os.environ.get('RAY_AUTH_TOKEN_PATH')\n"
        "print(json.dumps(dict(mode=os.environ['RAY_AUTH_MODE'], path=path,\n"
        "    token=os.environ.get('RAY_AUTH_TOKEN'),\n"
        "    length=len(pathlib.Path(path).read_text().strip()) if path else None,\n"
        "    directory_mode=stat.S_IMODE(pathlib.Path(path).parent.stat().st_mode) if path else None,\n"
        "    permissions=stat.S_IMODE(pathlib.Path(path).stat().st_mode) if path else None)))\n"
    )
    uvicorn.chmod(0o755)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("RAY_AUTH_") and key != "RAY_ADDRESS"
    }
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        DATABASE_DIR=str(database_dir),
        TEST_DATABASE_ARCHIVE=str(archive),
        RESULTS_DIR=str(tmp_path / "results"),
        RESULTS_MAX_SIZE="4G",
        TMPDIR=str(tmp_path),
        HOME=str(tmp_path / "nonexistent-home"),
    )
    supplied = tmp_path / "supplied-token"
    if credentials == "file":
        supplied.write_text("test-token")
        env["RAY_AUTH_TOKEN_PATH"] = str(supplied)
    elif credentials == "environment":
        env["RAY_AUTH_TOKEN"] = "test-token"
    elif credentials == "disabled":
        env["RAY_AUTH_MODE"] = "disabled"

    result = subprocess.run(
        ["bash", str(REPO_ROOT / "fetch-and-run.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert "Ray status error" not in result.stderr
    assert "Ray status output" not in result.stdout
    assert "No cluster status" not in result.stdout
    assert "Web exited unexpectedly (status 0)." in result.stderr
    assert json.loads((tmp_path / "dirroof-args").read_text()) == [
        "--size",
        "4G",
        "--recursive",
        "--evict-depth",
        "1",
        str(tmp_path / "results"),
    ]
    for name in ("database.duckdb", "ase.sqlite.db", "histograms_1000.mmap"):
        assert (database_dir / fixture.name / name).read_text() == name
    assert not (database_dir / ".database-download-in-progress").exists()
    status_output, settings_json = result.stdout.splitlines()[-2:]
    assert status_output == "Ray status ready"
    settings = json.loads(settings_json)
    assert settings["mode"] == ("disabled" if credentials == "disabled" else "token")
    if credentials == "generated":
        token_path = Path(settings["path"])
        assert settings["length"] == 64
        assert settings["permissions"] == 0o600
        assert settings["directory_mode"] == 0o700
        assert not token_path.exists()
    elif credentials == "file":
        assert settings["path"] == str(supplied)
        assert supplied.read_text() == "test-token"
    else:
        assert settings["path"] is None
        assert settings["token"] == (
            "test-token" if credentials == "environment" else None
        )


def test_container_ray_startup_failure(tmp_path):
    database = tmp_path / "database" / "database.apitofsim"
    database.mkdir(parents=True)
    for name in ("database.duckdb", "ase.sqlite.db"):
        (database / name).touch()
    rclone = tmp_path / "rclone"
    rclone.write_text(
        "#!/bin/sh\n"
        'echo \'{"IsDir": false, "Size": 100, "ModTime": "2026-12-03T10:00:00Z"}\'\n'
    )
    rclone.chmod(0o755)
    (tmp_path / "python").symlink_to(sys.executable)
    (database.parent / ".database-archive-fingerprint").write_text(
        json.dumps([100, "2026-12-03T10:00:00Z", {}])
    )
    ray = tmp_path / "ray"
    ray.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = start ]; then exit 42; fi\n'
        'echo "Ray startup diagnostic" >&2\n'
        "exit 1\n"
    )
    ray.chmod(0o755)
    result = subprocess.run(
        ["bash", str(REPO_ROOT / "fetch-and-run.sh")],
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "DATABASE_DIR": str(database.parent),
            "RESULTS_DIR": str(tmp_path / "results"),
            "RAY_ADDRESS": "local",
            "RAY_AUTH_MODE": "disabled",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 42
    assert "Ray startup diagnostic" in result.stderr
    assert "Ray exited before becoming ready (status 42)." in result.stderr


def test_container_database_refresh(tmp_path):
    database_dir = tmp_path / "database"
    database = database_dir / "database.apitofsim"
    database.mkdir(parents=True)
    for name in ("database.duckdb", "ase.sqlite.db"):
        (database / name).write_text("stale")
    fixture = tmp_path / "fixture" / database.name
    fixture.mkdir(parents=True)
    archive = tmp_path / "archive.tar.zst"
    metadata = tmp_path / "metadata.json"

    def publish(version):
        for name in ("database.duckdb", "ase.sqlite.db"):
            (fixture / name).write_text(version)
        with tarfile.open(archive, "w:zst") as bundle:
            bundle.add(fixture, arcname=fixture.name)
        metadata.write_text(
            json.dumps(
                {
                    "IsDir": False,
                    "Size": 100,
                    "ModTime": "2026-12-03T10:00:00Z",
                    "Hashes": {"MD5": version},
                }
            )
        )

    publish("first")
    (tmp_path / "python").symlink_to(sys.executable)
    for name, script in {
        "rclone": (
            'if [ "$1" = lsjson ]; then exec cat "$TEST_METADATA"; fi\n'
            'echo download >> "$DATABASE_DIR/downloads"\n'
            'cat "$TEST_DATABASE_ARCHIVE" || exit 1\n'
            'if [ -f "$TEST_METADATA.next" ]; then mv "$TEST_METADATA.next" "$TEST_METADATA"; fi\n'
        ),
        "dirroof": "exec sleep 60\n",
        "uvicorn": "exit 0\n",
    }.items():
        path = tmp_path / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)

    def startup():
        return subprocess.run(
            ["bash", str(REPO_ROOT / "fetch-and-run.sh")],
            env={
                **os.environ,
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                "DATABASE_DIR": str(database_dir),
                "RESULTS_DIR": str(tmp_path / "results"),
                "RAY_ADDRESS": "external:6379",
                "TEST_METADATA": str(metadata),
                "TEST_DATABASE_ARCHIVE": str(archive),
            },
            capture_output=True,
            text=True,
            timeout=10,
        )

    # Existing installations without provenance get refreshed once.
    assert "Web exited unexpectedly" in startup().stderr
    assert (database / "database.duckdb").read_text() == "first"
    assert (database_dir / "downloads").read_text().splitlines() == ["download"]
    # An unchanged archive does not need to be downloaded again.
    assert "Local database matches" in startup().stdout
    assert (database_dir / "downloads").read_text().splitlines() == ["download"]
    # A changed hash, even with the same size and timestamp, forces a refresh.
    publish("second")
    assert "Web exited unexpectedly" in startup().stderr
    assert (database / "database.duckdb").read_text() == "second"
    assert (database_dir / "downloads").read_text().splitlines() == ["download"] * 2
    # Failure to check the remote must not delete the local copy or start the app.
    metadata.unlink()
    result = startup()
    assert result.returncode != 0
    assert "Cannot check the database archive" in result.stderr
    assert "Web exited" not in result.stderr
    assert (database / "database.duckdb").read_text() == "second"
    # If a new upload appears during extraction, do not certify the download.
    publish("third")
    next_metadata = metadata.with_suffix(".json.next")
    next_metadata.write_text(metadata.read_text().replace("third", "fourth"))
    result = startup()
    assert result.returncode != 0
    assert "Database archive changed during download" in result.stderr
    assert "Web exited" not in result.stderr
    assert not database.exists()
    assert (database_dir / ".database-download-in-progress").exists()


@pytest.mark.parametrize(
    ("is_dir", "size", "error"),
    [
        (True, -1, "Database archive missing or empty in Allas"),
        (False, 0, "Database archive missing or empty in Allas"),
        (False, 100, "Database archive download or extraction failed"),
    ],
)
def test_container_database_download_failure(tmp_path, is_dir, size, error):
    database_dir = tmp_path / "database"
    partial = database_dir / "database.apitofsim"
    partial.mkdir(parents=True)
    (partial / "database.duckdb").touch()
    legacy = database_dir / "database.duckdb.zst"
    legacy.touch()
    unrelated = database_dir / "keep"
    unrelated.touch()
    marker = database_dir / ".database-download-in-progress"
    marker.touch()
    rclone = tmp_path / "rclone"
    archive_info = json.dumps(
        {"IsDir": is_dir, "Size": size, "ModTime": "2026-12-03T10:00:00Z"}
    )
    rclone.write_text(
        "#!/bin/sh\n"
        f"if [ \"$1\" = lsjson ]; then echo '{archive_info}'; exit 0; fi\n"
        'if [ "$1" = cat ]; then touch "$DATABASE_DIR/cat-called"; exit 0; fi\n'
        "exit 1\n"
    )
    rclone.chmod(0o755)
    (tmp_path / "python").symlink_to(sys.executable)

    result = subprocess.run(
        ["bash", str(REPO_ROOT / "fetch-and-run.sh")],
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "DATABASE_DIR": str(database_dir),
            "RESULTS_DIR": str(tmp_path / "results"),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode != 0
    assert error in result.stderr
    assert "apitofsim-data/database.apitofsim.tar.zst" in result.stderr
    assert marker.exists()
    assert unrelated.exists()
    assert partial.exists() == (size <= 0)
    assert legacy.exists() == (size <= 0)
    assert (database_dir / "cat-called").exists() == (size > 0)


@pytest.fixture
def unwritable_ray_home(monkeypatch, tmp_path):
    for key in ("RAY_AUTH_TOKEN", "RAY_AUTH_TOKEN_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("RAY_AUTH_MODE", "token")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("vms.ray_auth.os.access", lambda *args: False)
    return tmp_path


def test_embedded_ray_token_without_writable_home(unwritable_ray_home):
    with pytest.raises(RuntimeError, match="startup failed"):
        with local_ray_auth("local"):
            token = Path(os.environ["RAY_AUTH_TOKEN_PATH"])
            assert len(token.read_text()) == 64
            assert token.stat().st_mode & 0o777 == 0o600
            assert token.parent.stat().st_mode & 0o777 == 0o700
            raise RuntimeError("startup failed")
    assert not token.exists()
    assert "RAY_AUTH_TOKEN_PATH" not in os.environ
    assert not (unwritable_ray_home / ".ray").exists()


@pytest.mark.parametrize(
    "configuration",
    ["file", "environment", "default", "disabled", "remote", "writable"],
)
def test_embedded_ray_preserves_auth_configuration(
    unwritable_ray_home, monkeypatch, configuration
):
    address = "local"
    if configuration == "file":
        # A missing explicitly configured file must fail rather than silently
        # switching to newly generated credentials.
        monkeypatch.setenv("RAY_AUTH_TOKEN_PATH", "/missing/token")
    elif configuration == "environment":
        monkeypatch.setenv("RAY_AUTH_TOKEN", "test-token")
    elif configuration == "default":
        token = unwritable_ray_home / ".ray" / "auth_token"
        token.parent.mkdir()
        token.write_text("test-token")
    elif configuration == "disabled":
        monkeypatch.setenv("RAY_AUTH_MODE", "disabled")
    elif configuration == "remote":
        address = "127.0.0.1:6379"
    else:
        monkeypatch.setattr("vms.ray_auth.os.access", lambda *args: True)
    original = {
        key: value for key, value in os.environ.items() if key.startswith("RAY_AUTH_")
    }
    with local_ray_auth(address):
        assert {
            key: value
            for key, value in os.environ.items()
            if key.startswith("RAY_AUTH_")
        } == original
