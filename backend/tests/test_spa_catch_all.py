"""Tests for the SPA catch-all route: it only serves files inside the frontend build folder."""

import os
import sys
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402

INDEX = "<div id=\"root\">index</div>"
OUTSIDE = "outside the build folder"


@pytest.fixture
def build(tmp_path, monkeypatch):
    """A temp build folder, with files next to it that must never be served."""
    build = tmp_path / "build"
    (build / "icons").mkdir(parents=True)
    (build / "index.html").write_text(INDEX)
    (build / "manifest.json").write_text('{"name": "test"}')
    (build / "icons" / "a b.txt").write_text("icon")
    (tmp_path / "outside.txt").write_text(OUTSIDE)
    (tmp_path / "build-old").mkdir()
    (tmp_path / "build-old" / "outside.txt").write_text(OUTSIDE)
    monkeypatch.setattr(main, "_FRONTEND_BUILD", build)
    monkeypatch.setattr("middleware.auth.HOMESENTINEL_API_KEY", "")
    return build


@pytest.fixture
def client(build):
    # Not entered as a context manager, so startup (real DB, LAN polling) never runs.
    return TestClient(main.app)


def _assert_index(response):
    assert OUTSIDE not in response.text
    assert response.status_code == 200
    assert response.text == INDEX


@pytest.mark.parametrize("url", [
    "/%2e%2e/outside.txt",
    "/%2e%2e%2foutside.txt",
    "/icons/%2e%2e/%2e%2e/outside.txt",
])
def test_encoded_parent_segments_get_index(client, url):
    _assert_index(client.get(url))


def test_encoded_absolute_path_gets_index(client, tmp_path):
    _assert_index(client.get("/" + quote(str(tmp_path / "outside.txt"), safe="")))


def test_sibling_folder_with_same_prefix_gets_index(client):
    _assert_index(client.get("/%2e%2e%2fbuild-old%2foutside.txt"))


def test_symlink_to_file_outside_gets_index(client, build, tmp_path):
    (build / "link.txt").symlink_to(tmp_path / "outside.txt")
    _assert_index(client.get("/link.txt"))


def test_symlink_to_folder_outside_gets_index(client, build, tmp_path):
    (build / "linked").symlink_to(tmp_path / "build-old", target_is_directory=True)
    _assert_index(client.get("/linked/outside.txt"))


def test_nul_byte_gets_index(client):
    _assert_index(client.get("/manifest.json%00.txt"))


@pytest.mark.parametrize("url, body", [
    ("/manifest.json", '{"name": "test"}'),
    ("/icons/a%20b.txt", "icon"),
])
def test_files_inside_build_are_served(client, url, body):
    response = client.get(url)
    assert response.status_code == 200
    assert response.text == body


@pytest.mark.parametrize("url", ["/speed-insights", "/devices/1", "/icons"])
def test_client_side_routes_get_index(client, url):
    _assert_index(client.get(url))


def test_file_is_served_when_build_folder_is_a_symlink(client, build, tmp_path, monkeypatch):
    (tmp_path / "current").symlink_to(build, target_is_directory=True)
    monkeypatch.setattr(main, "_FRONTEND_BUILD", tmp_path / "current")
    assert client.get("/manifest.json").text == '{"name": "test"}'


def test_unknown_api_path_is_still_404(client):
    assert client.get("/api/no-such-route").status_code == 404
