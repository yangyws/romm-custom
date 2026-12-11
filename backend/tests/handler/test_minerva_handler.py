"""Unit tests for Minerva Archive bencode indexing and Aria2 single-file workflow."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from handler import minerva_handler


def _bencode(val: object) -> bytes:
    if isinstance(val, int):
        return f"i{val}e".encode()
    if isinstance(val, bytes):
        return f"{len(val)}:".encode() + val
    if isinstance(val, str):
        raw = val.encode()
        return f"{len(raw)}:".encode() + raw
    if isinstance(val, list):
        return b"l" + b"".join(_bencode(v) for v in val) + b"e"
    if isinstance(val, dict):
        items = sorted(val.items(), key=lambda kv: kv[0] if isinstance(kv[0], bytes) else kv[0].encode())
        return b"d" + b"".join(_bencode(k) + _bencode(v) for k, v in items) + b"e"
    raise TypeError(type(val))


def _make_multifile_torrent() -> bytes:
    return _bencode(
        {
            b"announce": b"http://tracker.example/announce",
            b"info": {
                b"name": b"GBA_Set",
                b"piece length": 16384,
                b"pieces": b"\x00" * 20,
                b"files": [
                    {b"length": 1024, b"path": [b"Legend of Zelda - Minish Cap (USA).zip"]},
                    {b"length": 2048, b"path": [b"Metroid Fusion (USA).zip"]},
                ],
            },
        }
    )


def test_import_search_and_delete_torrent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(minerva_handler, "RESOURCES_BASE_PATH", str(tmp_path / "resources"))
    monkeypatch.setattr(minerva_handler, "LIBRARY_BASE_PATH", str(tmp_path / "library"))

    raw = _make_multifile_torrent()
    info = minerva_handler.import_torrent_bytes(raw, filename_hint="GBA_Set.torrent")

    assert info["name"] == "GBA_Set"
    assert info["file_count"] == 2
    assert info["total_size"] == 3072

    torrents = minerva_handler.list_torrents()
    assert len(torrents) == 1
    assert torrents[0]["id"] == info["id"]

    res = minerva_handler.search_files("zelda minish", torrent_id=info["id"])
    assert res["total"] == 1
    assert res["items"][0]["file_index"] == 1
    assert res["items"][0]["file_name"] == "Legend of Zelda - Minish Cap (USA).zip"

    assert minerva_handler.delete_torrent(info["id"]) is True
    assert minerva_handler.list_torrents() == []


@pytest.mark.asyncio
async def test_download_and_auto_import_to_library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lib_dir = tmp_path / "library"
    (lib_dir / "roms" / "GBA").mkdir(parents=True)
    monkeypatch.setattr(minerva_handler, "RESOURCES_BASE_PATH", str(tmp_path / "resources"))
    monkeypatch.setattr(minerva_handler, "LIBRARY_BASE_PATH", str(lib_dir))

    info = minerva_handler.import_torrent_bytes(_make_multifile_torrent())

    ensure_mock = AsyncMock()
    add_mock = AsyncMock(return_value="gid-1234")
    monkeypatch.setattr(minerva_handler.aria2_client, "ensure_running", ensure_mock)
    monkeypatch.setattr(minerva_handler.aria2_client, "add_torrent", add_mock)

    started = await minerva_handler.start_download(
        torrent_id=info["id"], file_index=2, platform_folder="GBA"
    )
    assert started["gid"] == "gid-1234"
    ensure_mock.assert_awaited_once()
    call_opts = add_mock.call_args.kwargs["options"]
    assert call_opts["select-file"] == "2"
    assert call_opts["seed-time"] == "0"

    # Simulate Aria2 writing the selected file into tmp_dir and completing
    tmp_dir = Path(call_opts["dir"])
    dl_file = tmp_dir / "GBA_Set" / "Metroid Fusion (USA).zip"
    dl_file.parent.mkdir(parents=True, exist_ok=True)
    dl_file.write_bytes(b"ROMDATA")

    monkeypatch.setattr(
        minerva_handler.aria2_client,
        "tell_active",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        minerva_handler.aria2_client,
        "tell_waiting",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        minerva_handler.aria2_client,
        "tell_stopped",
        AsyncMock(
            return_value=[
                {
                    "gid": "gid-1234",
                    "status": "complete",
                    "totalLength": "2048",
                    "completedLength": "2048",
                    "downloadSpeed": "0",
                    "connections": "0",
                    "numSeeders": "0",
                }
            ]
        ),
    )
    rm_mock = AsyncMock(return_value="OK")
    monkeypatch.setattr(minerva_handler.aria2_client, "remove_download_result", rm_mock)

    tasks_resp = await minerva_handler.sync_and_list_tasks()
    assert tasks_resp["aria2_connected"] is True
    assert tasks_resp["tasks"][0]["status"] == "completed"
    assert tasks_resp["tasks"][0]["progress_pct"] == 100.0

    final_rom = lib_dir / "roms" / "GBA" / "Metroid Fusion (USA).zip"
    assert final_rom.exists()
    assert final_rom.read_bytes() == b"ROMDATA"
    assert not tmp_dir.exists()
    rm_mock.assert_awaited_once_with("gid-1234")
