import base64
import sys

import pytest
import responses

from gimmie.main import (
    download_file,
    download_files_from_list,
    handle_resume_response,
    main,
    make_request,
    resolve_auth,
)


def _expected_basic_header(username, password):
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def test_resolve_auth_none(monkeypatch):
    monkeypatch.delenv("GIMMIE_USERNAME", raising=False)
    monkeypatch.delenv("GIMMIE_PASSWORD", raising=False)
    assert resolve_auth() is None


def test_resolve_auth_cli_and_env(monkeypatch):
    monkeypatch.setenv("GIMMIE_USERNAME", "envuser")
    monkeypatch.setenv("GIMMIE_PASSWORD", "envpass")
    assert resolve_auth() == ("envuser", "envpass")
    assert resolve_auth("cliuser", "clipass") == ("cliuser", "clipass")


def test_resolve_auth_prompts_when_password_omitted(monkeypatch):
    monkeypatch.delenv("GIMMIE_USERNAME", raising=False)
    monkeypatch.delenv("GIMMIE_PASSWORD", raising=False)
    monkeypatch.setattr("gimmie.main.getpass.getpass", lambda _prompt: "prompted-pass")
    assert resolve_auth("alice", None) == ("alice", "prompted-pass")


def test_resolve_auth_rejects_password_without_username(monkeypatch):
    monkeypatch.delenv("GIMMIE_USERNAME", raising=False)
    monkeypatch.delenv("GIMMIE_PASSWORD", raising=False)
    with pytest.raises(ValueError, match="username"):
        resolve_auth(None, "orphan-pass")


@responses.activate
def test_make_request_sends_basic_auth():
    url = "https://example.com/private/report.txt"
    expected_auth = _expected_basic_header("alice", "s3cr3t")
    responses.add(
        responses.GET,
        url,
        body="secret data",
        status=200,
        match=[responses.matchers.header_matcher({"Authorization": expected_auth})],
    )

    response = make_request(url, {}, (5, 10), auth=("alice", "s3cr3t"))
    assert response.status_code == 200
    assert response.text == "secret data"


@responses.activate
def test_download_file_with_basic_auth_success_and_401_failure(tmp_path):
    ok_url = "https://example.com/secure.txt"
    expected_auth = _expected_basic_header("alice", "s3cr3t")
    responses.add(
        responses.GET,
        ok_url,
        body=b"authenticated content",
        status=200,
        headers={"content-length": "21"},
        match=[responses.matchers.header_matcher({"Authorization": expected_auth})],
    )

    assert download_file(
        ok_url, str(tmp_path), attempt_resume=False, auth=("alice", "s3cr3t")
    )
    assert (tmp_path / "secure.txt").read_bytes() == b"authenticated content"

    bad_url = "https://example.com/forbidden.txt"
    responses.add(responses.GET, bad_url, status=401)
    assert (
        download_file(
            bad_url, str(tmp_path), retry_count=2, attempt_resume=False, auth=("a", "b")
        )
        is False
    )
    # 401 is a non-retryable 4xx error, so only one attempt should be made for bad_url
    bad_calls = [c for c in responses.calls if c.request.url == bad_url]
    assert len(bad_calls) == 1


@responses.activate
def test_handle_resume_response_preserves_basic_auth_on_200_fallback(tmp_path):
    url = "https://example.com/resume.bin"
    temp_path = tmp_path / ".resume.bin.part"
    temp_path.write_bytes(b"partial")

    expected_auth = _expected_basic_header("bob", "pw")
    # Initial ranged response returns 200 (server does not support Range)
    responses.add(
        responses.GET,
        url,
        body=b"full body",
        status=200,
        match=[responses.matchers.header_matcher({"Authorization": expected_auth})],
    )
    initial_resp = make_request(url, {"Range": "bytes=7-"}, (5, 10), auth=("bob", "pw"))
    # Follow-up non-ranged retry must still carry Basic Auth
    responses.add(
        responses.GET,
        url,
        body=b"full body",
        status=200,
        match=[responses.matchers.header_matcher({"Authorization": expected_auth})],
    )
    new_resp, downloaded, mode, supports_resume = handle_resume_response(
        initial_resp, url, 7, str(temp_path), (5, 10), "ab", auth=("bob", "pw")
    )
    assert new_resp.status_code == 200
    assert downloaded == 0
    assert mode == "wb"
    assert supports_resume is False
    assert len(responses.calls) == 2


@responses.activate
def test_download_files_from_list_and_cli_main_with_basic_auth(tmp_path, monkeypatch):
    url = "https://example.com/item.txt"
    expected_auth = _expected_basic_header("carol", "pass123")
    responses.add(
        responses.GET,
        url,
        body=b"ok",
        status=200,
        headers={"content-length": "2"},
        match=[responses.matchers.header_matcher({"Authorization": expected_auth})],
    )

    out_dir = tmp_path / "out"
    download_files_from_list(
        [url], str(out_dir), attempt_resume=False, auth=("carol", "pass123")
    )
    assert (out_dir / "item.txt").read_bytes() == b"ok"

    url_list_file = tmp_path / "urls.txt"
    url_list_file.write_text(f"{url}\n", encoding="utf-8")
    cli_dir = tmp_path / "cli_out"

    responses.add(
        responses.GET,
        url,
        body=b"from-cli",
        status=200,
        headers={"content-length": "8"},
        match=[responses.matchers.header_matcher({"Authorization": expected_auth})],
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gimmie",
            str(url_list_file),
            "-d",
            str(cli_dir),
            "--no-resume",
            "--username",
            "carol",
            "--password",
            "pass123",
        ],
    )
    assert main() == 0
    assert (cli_dir / "item.txt").read_bytes() == b"from-cli"

    # Password without username should exit non-zero cleanly
    monkeypatch.delenv("GIMMIE_USERNAME", raising=False)
    monkeypatch.delenv("GIMMIE_PASSWORD", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        ["gimmie", str(url_list_file), "-d", str(cli_dir), "--password", "onlypass"],
    )
    assert main() == 1
