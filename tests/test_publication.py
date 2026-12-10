from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_publication.py"


def scan(repo):
    return subprocess.run([sys.executable, SCRIPT], cwd=repo, capture_output=True, text=True)


def test_scans_staged_content_and_redacts_values(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)

    git("init", "-q")
    token = "gh" + "p_" + "A" * 38
    staged = tmp_path / "service.txt"
    staged.write_text("first line\n" + token)
    (tmp_path / ".gitignore").write_text(".env\n")
    (tmp_path / ".env").write_text(token)
    git("add", ".")
    staged.write_text("clean")
    detected = scan(tmp_path)
    assert detected.returncode == 1
    assert "service.txt':2: provider token" in detected.stdout
    assert token not in detected.stdout + detected.stderr
    assert ".env" not in detected.stdout
    git("add", "service.txt")
    staged.write_text(token)
    assert scan(tmp_path).returncode == 0
    git("add", "-f", ".env")
    assert "private artifact" in scan(tmp_path).stdout


def test_scans_binary_blobs(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    blob = tmp_path / "asset.bin"
    blob.write_bytes(b"\x00\xff" + b"sk-" + b"a" * 42)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    result = scan(tmp_path)
    assert result.returncode == 1
    assert "asset.bin':1: provider token" in result.stdout


def test_run_id_finding_is_redacted_and_synthetic_examples_pass(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    # Construct the sample in memory so the test source can itself be scanned.
    prefix = "20000101_" + "000000_"
    path = tmp_path / "examples.txt"
    path.write_text(prefix + "00000000\n" + prefix + "example-long-path_00000000\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    assert scan(tmp_path).returncode == 0
    with path.open("a") as examples:
        examples.write(prefix + "abcdef12\n" + prefix + "model-example_abcdef12\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    result = scan(tmp_path)
    assert result.returncode == 1
    assert result.stdout.count("possible captured run ID") == 2
    assert "abcdef12" not in result.stdout + result.stderr
