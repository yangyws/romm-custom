"""Minerva Archive torrent indexing and on-demand Aria2 single-file download handler."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html as html_lib
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx2

from adapters.services.aria2 import Aria2Error, aria2_client
from config import LIBRARY_BASE_PATH, RESOURCES_BASE_PATH
from logger.logger import log

ARIA2_STATUS_KEYS = [
    "gid",
    "status",
    "infoHash",
    "totalLength",
    "completedLength",
    "downloadSpeed",
    "connections",
    "numSeeders",
    "errorCode",
    "errorMessage",
]


async def _cleanup_aria2_infohash(info_hash: str, force_gid: str = "") -> None:
    """Clear stale/finished Aria2 tasks sharing the same infoHash before registering a new one."""
    ih = info_hash.strip().lower()
    if not ih:
        return
    try:
        active = await aria2_client.tell_active(["gid", "status", "infoHash"])
        waiting = await aria2_client.tell_waiting(0, 100, ["gid", "status", "infoHash"])
        stopped = await aria2_client.tell_stopped(0, 100, ["gid", "status", "infoHash"])
    except Aria2Error:
        return

    with _get_conn() as conn:
        live_gids = {
            r["gid"]
            for r in conn.execute(
                "SELECT gid FROM download_tasks WHERE status IN ('downloading', 'paused')"
            ).fetchall()
        }

    for item in [*active, *waiting, *stopped]:
        if (item.get("infoHash") or "").strip().lower() != ih:
            continue
        igid = item["gid"]
        istatus = item.get("status", "")
        if istatus in {"active", "waiting", "paused"}:
            if igid != force_gid and igid in live_gids:
                raise ValueError(
                    "同一個平台種子包目前已有另一款遊戲正在下載中，請等它完成或取消後再下載下一款"
                )
            try:
                await aria2_client.force_remove(igid)
            except Aria2Error:
                pass
        try:
            await aria2_client.remove_download_result(igid)
        except Aria2Error:
            pass


def _minerva_base() -> Path:
    base = Path(RESOURCES_BASE_PATH) / "minerva"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _torrents_dir() -> Path:
    d = _minerva_base() / "torrents"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _tmp_base_dir() -> Path:
    custom = os.getenv("MINERVA_TMP_DIR", "").strip()
    d = Path(custom) if custom else (_minerva_base() / "tmp")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _covers_dir() -> Path:
    d = _minerva_base() / "covers"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _db_path() -> Path:
    return _minerva_base() / "index.db"


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS torrents (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            info_hash TEXT NOT NULL,
            file_count INTEGER NOT NULL,
            total_size INTEGER NOT NULL,
            torrent_path TEXT NOT NULL,
            source_type TEXT NOT NULL DEFAULT 'torrent',
            created_at INTEGER NOT NULL
        )
        """
    )
    try:
        conn.execute(
            "ALTER TABLE torrents ADD COLUMN source_type TEXT NOT NULL DEFAULT 'torrent'"
        )
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS online_platforms (
            path TEXT PRIMARY KEY,
            group_name TEXT NOT NULL,
            name TEXT NOT NULL,
            size_text TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS torrent_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            torrent_id TEXT NOT NULL,
            file_index INTEGER NOT NULL,
            file_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            size INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tf_torrent ON torrent_files(torrent_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tf_name ON torrent_files(file_name)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS download_tasks (
            gid TEXT PRIMARY KEY,
            torrent_id TEXT NOT NULL,
            file_index INTEGER NOT NULL,
            file_name TEXT NOT NULL,
            platform_folder TEXT NOT NULL,
            tmp_dir TEXT NOT NULL,
            status TEXT NOT NULL,
            total_length INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            rom_id INTEGER DEFAULT NULL,
            stage TEXT NOT NULL DEFAULT 'downloading',
            full_path TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        )
        """
    )
    for alter_sql in (
        "ALTER TABLE download_tasks ADD COLUMN rom_id INTEGER DEFAULT NULL",
        "ALTER TABLE download_tasks ADD COLUMN stage TEXT NOT NULL DEFAULT 'downloading'",
        "ALTER TABLE download_tasks ADD COLUMN full_path TEXT NOT NULL DEFAULT ''",
    ):
        try:
            conn.execute(alter_sql)
        except sqlite3.OperationalError:
            pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS synced_platform_paths (
            platform_id INTEGER NOT NULL,
            path TEXT NOT NULL,
            PRIMARY KEY (platform_id, path)
        )
        """
    )
    return conn


# ── Minimal bencode parser ───────────────────────────────────────────────────


def _bdecode_at(data: bytes, idx: int) -> tuple[Any, int]:
    ch = data[idx : idx + 1]
    if ch == b"i":
        end = data.index(b"e", idx + 1)
        return int(data[idx + 1 : end]), end + 1
    if ch == b"l":
        items: list[Any] = []
        idx += 1
        while data[idx : idx + 1] != b"e":
            val, idx = _bdecode_at(data, idx)
            items.append(val)
        return items, idx + 1
    if ch == b"d":
        out: dict[bytes, Any] = {}
        idx += 1
        while data[idx : idx + 1] != b"e":
            key, idx = _bdecode_at(data, idx)
            val, idx = _bdecode_at(data, idx)
            out[key] = val
        return out, idx + 1
    if ch.isdigit():
        colon = data.index(b":", idx)
        length = int(data[idx:colon])
        start = colon + 1
        return data[start : start + length], start + length
    raise ValueError(f"Invalid bencode token at byte {idx}: {ch!r}")


def _extract_info_raw(data: bytes) -> bytes:
    """Return raw bencoded bytes of the top-level 'info' dictionary for info_hash."""
    if data[:1] != b"d":
        raise ValueError("Torrent root must be a bencode dict")
    idx = 1
    while data[idx : idx + 1] != b"e":
        key, idx = _bdecode_at(data, idx)
        val_start = idx
        _, idx = _bdecode_at(data, idx)
        if key == b"info":
            return data[val_start:idx]
    raise ValueError("Missing 'info' dictionary in torrent")


def parse_torrent_bytes(raw: bytes, filename_hint: str = "") -> dict[str, Any]:
    """Parse a .torrent file into metadata and 1-based file entries."""
    root, _ = _bdecode_at(raw, 0)
    if not isinstance(root, dict) or b"info" not in root:
        raise ValueError("Invalid .torrent file")

    info_raw = _extract_info_raw(raw)
    info_hash = hashlib.sha1(info_raw).hexdigest()
    info = root[b"info"]

    raw_name = info.get(b"name.utf-8") or info.get(b"name") or b""
    name = raw_name.decode("utf-8", errors="replace") if raw_name else filename_hint
    if not name:
        name = info_hash

    files: list[tuple[int, str, int]] = []
    if b"files" in info:
        for i, entry in enumerate(info[b"files"], start=1):
            parts_raw = entry.get(b"path.utf-8") or entry.get(b"path") or []
            parts = [p.decode("utf-8", errors="replace") for p in parts_raw]
            rel_path = "/".join(parts)
            size = int(entry.get(b"length", 0))
            files.append((i, rel_path, size))
    else:
        size = int(info.get(b"length", 0))
        files.append((1, name, size))

    total_size = sum(f[2] for f in files)
    return {
        "id": info_hash,
        "name": name,
        "info_hash": info_hash,
        "files": files,
        "file_count": len(files),
        "total_size": total_size,
    }


# ── Torrent index management ─────────────────────────────────────────────────


def import_torrent_bytes(raw: bytes, filename_hint: str = "") -> dict[str, Any]:
    """Save .torrent file and index its file list into SQLite."""
    parsed = parse_torrent_bytes(raw, filename_hint=filename_hint)
    torrent_id = parsed["id"]
    torrent_path = _torrents_dir() / f"{torrent_id}.torrent"
    torrent_path.write_bytes(raw)

    now = int(time.time())
    with _get_conn() as conn:
        conn.execute("DELETE FROM torrent_files WHERE torrent_id = ?", (torrent_id,))
        conn.execute(
            """
            INSERT OR REPLACE INTO torrents
                (id, name, info_hash, file_count, total_size, torrent_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                torrent_id,
                parsed["name"],
                parsed["info_hash"],
                parsed["file_count"],
                parsed["total_size"],
                str(torrent_path),
                now,
            ),
        )
        conn.executemany(
            """
            INSERT INTO torrent_files (torrent_id, file_index, file_path, file_name, size)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    torrent_id,
                    idx,
                    rel_path,
                    Path(rel_path).name,
                    size,
                )
                for idx, rel_path, size in parsed["files"]
            ],
        )
        conn.commit()

    return {
        "id": torrent_id,
        "name": parsed["name"],
        "info_hash": parsed["info_hash"],
        "file_count": parsed["file_count"],
        "total_size": parsed["total_size"],
        "created_at": now,
    }


async def fetch_torrent_url(url: str) -> dict[str, Any]:
    """Download a .torrent file from a URL and index it."""
    async with httpx2.AsyncClient(follow_redirects=True, timeout=60.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        raw = resp.content
    hint = Path(url.split("?")[0]).name
    return import_torrent_bytes(raw, filename_hint=hint)


MINERVA_BASE_URL = "https://minerva-archive.org"
MINERVA_CATALOG_GROUPS = ("No-Intro", "Redump")


def _parse_human_size(text: str) -> int:
    m = re.match(r"^\s*([0-9.]+)\s*([KMGT]?B)\s*$", text, re.IGNORECASE)
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2).upper()
    mult = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}.get(
        unit, 1
    )
    return int(num * mult)


async def fetch_online_catalog(force_refresh: bool = False) -> list[dict[str, Any]]:
    """Fetch No-Intro and Redump platform list from minerva-archive.org."""
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT path, group_name, name, size_text, updated_at FROM online_platforms ORDER BY group_name, name"
        ).fetchall()
    if rows and not force_refresh:
        age = time.time() - int(rows[0]["updated_at"])
        if age < 86400 * 7:
            return [dict(r) for r in rows]

    entries: list[tuple[str, str, str, str, int]] = []
    now = int(time.time())
    pattern = re.compile(
        r'<a\s+href="(/browse/(?:No-Intro|Redump)/[^"]+)"[^>]*>\s*<strong>([^<]+)/</strong>\s*</a>\s*<span>([^<]+)</span>',
        re.IGNORECASE,
    )
    async with httpx2.AsyncClient(follow_redirects=True, timeout=30.0) as client:
        for grp in MINERVA_CATALOG_GROUPS:
            resp = await client.get(f"{MINERVA_BASE_URL}/browse/{grp}/")
            resp.raise_for_status()
            for href, raw_name, size_text in pattern.findall(resp.text):
                entries.append(
                    (
                        href,
                        grp,
                        html_lib.unescape(raw_name).strip(),
                        size_text.strip(),
                        now,
                    )
                )

    if entries:
        with _get_conn() as conn:
            conn.execute("DELETE FROM online_platforms")
            conn.executemany(
                "INSERT INTO online_platforms (path, group_name, name, size_text, updated_at) VALUES (?, ?, ?, ?, ?)",
                entries,
            )
            conn.commit()

    return [
        {
            "path": e[0],
            "group_name": e[1],
            "name": e[2],
            "size_text": e[3],
            "updated_at": e[4],
        }
        for e in entries
    ]


async def sync_online_platform(path: str, name: str = "") -> dict[str, Any]:
    """Fetch all ROM entries for a Minerva platform page and index into SQLite."""
    clean_path = path.strip()
    if not clean_path.startswith("/browse/"):
        raise ValueError("Invalid Minerva catalog path")

    url = f"{MINERVA_BASE_URL}{clean_path}"
    async with httpx2.AsyncClient(follow_redirects=True, timeout=60.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        page_html = resp.text

    pattern = re.compile(
        r'<a\s+href="/rom\?id=(\d+)"[^>]*>([^<]+)</a>\s*<span>([^<]+)</span>',
        re.IGNORECASE,
    )
    matches = pattern.findall(page_html)
    if not matches:
        raise ValueError("No ROM entries found on Minerva platform page")

    torrent_id = f"online:{hashlib.sha1(clean_path.encode('utf-8')).hexdigest()[:16]}"
    display_name = name.strip() or clean_path.rstrip("/").split("/")[-1]
    now = int(time.time())

    rows_to_insert: list[tuple[str, int, str, str, int]] = []
    total_size = 0
    for rom_id_str, raw_fname, size_text in matches:
        fname = html_lib.unescape(raw_fname).strip()
        fsize = _parse_human_size(size_text)
        total_size += fsize
        rows_to_insert.append((torrent_id, int(rom_id_str), fname, fname, fsize))

    with _get_conn() as conn:
        conn.execute("DELETE FROM torrent_files WHERE torrent_id = ?", (torrent_id,))
        conn.execute(
            """
            INSERT OR REPLACE INTO torrents
                (id, name, info_hash, file_count, total_size, torrent_path, source_type, created_at)
            VALUES (?, ?, ?, ?, ?, '', 'online', ?)
            """,
            (
                torrent_id,
                display_name,
                torrent_id,
                len(rows_to_insert),
                total_size,
                now,
            ),
        )
        conn.executemany(
            """
            INSERT INTO torrent_files (torrent_id, file_index, file_path, file_name, size)
            VALUES (?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )
        conn.commit()

    return {
        "id": torrent_id,
        "name": display_name,
        "info_hash": torrent_id,
        "file_count": len(rows_to_insert),
        "total_size": total_size,
        "source_type": "online",
        "created_at": now,
    }


def list_torrents() -> list[dict[str, Any]]:
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, name, info_hash, file_count, total_size, source_type, created_at
            FROM torrents
            ORDER BY created_at DESC, name ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def delete_torrent(torrent_id: str) -> bool:
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT torrent_path FROM torrents WHERE id = ?", (torrent_id,)
        ).fetchone()
        if not row:
            return False
        tpath = Path(row["torrent_path"])
        if tpath.exists():
            tpath.unlink(missing_ok=True)
        conn.execute("DELETE FROM torrent_files WHERE torrent_id = ?", (torrent_id,))
        conn.execute("DELETE FROM torrents WHERE id = ?", (torrent_id,))
        conn.commit()
    return True


def search_files(
    query: str,
    torrent_id: str | None = None,
    region: str | None = None,
    limit: int = 48,
    offset: int = 0,
) -> dict[str, Any]:
    tokens = [t.strip() for t in query.split() if t.strip()]
    where_clauses: list[str] = []
    params: list[Any] = []

    if torrent_id:
        where_clauses.append("f.torrent_id = ?")
        params.append(torrent_id)
    for tok in tokens:
        where_clauses.append("f.file_path LIKE ?")
        params.append(f"%{tok}%")

    region_map: dict[str, list[str]] = {
        "USA": ["(USA)", "(U)", "(USA,"],
        "Japan": ["(Japan)", "(J)", "(Japan,"],
        "Asia": ["(Taiwan)", "(China)", "(Hong Kong)", "(Asia)", "(Zh", "(Ch)"],
        "Europe": ["(Europe)", "(E)", "(Europe,"],
    }
    if region and region in region_map:
        sub = " OR ".join("f.file_name LIKE ?" for _ in region_map[region])
        where_clauses.append(f"({sub})")
        params.extend(f"%{pat}%" for pat in region_map[region])

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    with _get_conn() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM torrent_files f {where_sql}",
            params,
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT f.torrent_id, t.name AS torrent_name, f.file_index,
                   f.file_path, f.file_name, f.size
            FROM torrent_files f
            JOIN torrents t ON t.id = f.torrent_id
            {where_sql}
            ORDER BY f.file_name ASC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()

    return {"total": total, "items": [dict(r) for r in rows]}


_LIBRETRO_RULES: list[tuple[tuple[str, ...], str]] = [
    (("game boy advance", "gba"), "Nintendo - Game Boy Advance"),
    (("game boy color", "gbc"), "Nintendo - Game Boy Color"),
    (("game boy", "gb"), "Nintendo - Game Boy"),
    (("super nintendo", "super famicom", "snes", "sfc"), "Nintendo - Super Nintendo Entertainment System"),
    (("nintendo entertainment system", "famicom", "nes", "fc"), "Nintendo - Nintendo Entertainment System"),
    (("nintendo 64", "n64"), "Nintendo - Nintendo 64"),
    (("nintendo 3ds", "3ds"), "Nintendo - Nintendo 3DS"),
    (("nintendo ds", "nds"), "Nintendo - Nintendo DS"),
    (("gamecube", "ngc"), "Nintendo - GameCube"),
    (("wii u", "wiiu"), "Nintendo - Wii U"),
    (("wii",), "Nintendo - Wii"),
    (("playstation portable", "psp"), "Sony - PlayStation Portable"),
    (("playstation 2", "ps2"), "Sony - PlayStation 2"),
    (("playstation", "ps1", "psx"), "Sony - PlayStation"),
    (("mega drive", "genesis", "md"), "Sega - Mega Drive - Genesis"),
    (("game gear", "gg"), "Sega - Game Gear"),
    (("dreamcast", "dc"), "Sega - Dreamcast"),
    (("saturn",), "Sega - Saturn"),
    (("pc engine", "turbografx", "pce"), "NEC - PC Engine - TurboGrafx 16"),
    (("finalburn", "fbneo", "mame"), "FBNeo - Arcade Games"),
]


def guess_libretro_system(hint: str) -> str:
    low = f" {hint.lower()} "
    for keywords, system in _LIBRETRO_RULES:
        for kw in keywords:
            if len(kw) <= 3:
                if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low):
                    return system
            elif kw in low:
                return system
    return ""


def _libretro_sanitize_stem(file_name: str) -> str:
    stem = Path(file_name).stem
    return re.sub(r'[&*/:`<>?\\|"]', "_", stem)


async def get_or_fetch_cover(system_name: str, file_name: str) -> Path | None:
    """Return cached Libretro boxart/snap PNG path, fetching on cache miss."""
    if not system_name or not file_name:
        return None
    stem = _libretro_sanitize_stem(file_name)
    key = hashlib.sha1(f"v2:{system_name}/{stem}".encode("utf-8")).hexdigest()
    covers = _covers_dir()
    img_path = covers / f"{key}.png"
    miss_path = covers / f"{key}.miss"

    if img_path.is_file():
        return img_path
    if miss_path.is_file() and (time.time() - miss_path.stat().st_mtime) < 86400:
        return None

    gh_repo = system_name.replace(" ", "_")
    encoded_file = quote(f"{stem}.png", safe="()!,'")
    async with httpx2.AsyncClient(follow_redirects=True, timeout=10.0) as client:
        for art_type in ("Named_Boxarts", "Named_Snaps"):
            urls = [
                f"https://raw.githubusercontent.com/libretro-thumbnails/{gh_repo}/master/{art_type}/{encoded_file}",
                f"https://thumbnails.libretro.com/{quote(system_name, safe='')}/{art_type}/{quote(stem + '.png', safe='')}",
            ]
            for url in urls:
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200 and resp.content.startswith(b"\x89PNG"):
                        img_path.write_bytes(resp.content)
                        miss_path.unlink(missing_ok=True)
                        return img_path
                except Exception:
                    continue

    miss_path.touch()
    return None


_COVER_PREFETCH_TASKS: dict[int, asyncio.Task[None]] = {}


def _parse_minerva_cover_url(url_cover: str) -> tuple[str, str] | None:
    if not url_cover or not url_cover.startswith("/api/minerva/cover"):
        return None
    from urllib.parse import parse_qs, urlparse

    qs = parse_qs(urlparse(url_cover).query)
    name = (qs.get("name") or [""])[0]
    system = (qs.get("system") or [""])[0]
    if not name or not system:
        return None
    return system, name


def _list_platform_cover_targets(platform_id: int) -> list[tuple[str, str]]:
    from sqlalchemy import select
    from handler.database.base_handler import sync_session
    from models.rom import Rom

    with sync_session.begin() as session:
        urls = session.scalars(
            select(Rom.url_cover).where(
                Rom.platform_id == platform_id,
                Rom.url_cover.like("/api/minerva/cover%"),
            )
        ).all()
    targets: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for u in urls:
        parsed = _parse_minerva_cover_url(u or "")
        if parsed and parsed not in seen:
            seen.add(parsed)
            targets.append(parsed)
    return targets


def get_cover_prefetch_status(platform_id: int) -> dict[str, Any]:
    targets = _list_platform_cover_targets(platform_id)
    covers = _covers_dir()
    ready = 0
    miss = 0
    now = time.time()
    for system_name, file_name in targets:
        stem = _libretro_sanitize_stem(file_name)
        key = hashlib.sha1(f"v2:{system_name}/{stem}".encode("utf-8")).hexdigest()
        img_path = covers / f"{key}.png"
        miss_path = covers / f"{key}.miss"
        if img_path.is_file():
            ready += 1
        elif miss_path.is_file() and (now - miss_path.stat().st_mtime) < 86400:
            miss += 1
    task = _COVER_PREFETCH_TASKS.get(platform_id)
    running = bool(task and not task.done())
    return {
        "platform_id": platform_id,
        "total": len(targets),
        "ready": ready,
        "miss": miss,
        "done": ready + miss,
        "running": running,
    }


async def _run_cover_prefetch(platform_id: int) -> None:
    targets = _list_platform_cover_targets(platform_id)
    if not targets:
        return
    covers = _covers_dir()
    now = time.time()
    pending: list[tuple[str, str, Path, Path]] = []
    for system_name, file_name in targets:
        stem = _libretro_sanitize_stem(file_name)
        key = hashlib.sha1(f"v2:{system_name}/{stem}".encode("utf-8")).hexdigest()
        img_path = covers / f"{key}.png"
        miss_path = covers / f"{key}.miss"
        if img_path.is_file():
            continue
        if miss_path.is_file() and (now - miss_path.stat().st_mtime) < 86400:
            continue
        pending.append((system_name, file_name, img_path, miss_path))

    if not pending:
        return

    sem = asyncio.Semaphore(10)
    async with httpx2.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        async def _fetch_one(system_name: str, file_name: str, img_path: Path, miss_path: Path) -> None:
            stem = _libretro_sanitize_stem(file_name)
            gh_repo = system_name.replace(" ", "_")
            encoded_file = quote(f"{stem}.png", safe="()!,'")
            async with sem:
                for art_type in ("Named_Boxarts", "Named_Snaps"):
                    urls = [
                        f"https://raw.githubusercontent.com/libretro-thumbnails/{gh_repo}/master/{art_type}/{encoded_file}",
                        f"https://thumbnails.libretro.com/{quote(system_name, safe='')}/{art_type}/{quote(stem + '.png', safe='')}",
                    ]
                    for url in urls:
                        try:
                            resp = await client.get(url)
                            if resp.status_code == 200 and resp.content.startswith(b"\x89PNG"):
                                img_path.write_bytes(resp.content)
                                miss_path.unlink(missing_ok=True)
                                return
                        except Exception:
                            continue
                miss_path.touch()

        await asyncio.gather(
            *(_fetch_one(s, f, ip, mp) for s, f, ip, mp in pending),
            return_exceptions=True,
        )


def start_cover_prefetch(platform_id: int) -> dict[str, Any]:
    existing = _COVER_PREFETCH_TASKS.get(platform_id)
    if not existing or existing.done():
        _COVER_PREFETCH_TASKS[platform_id] = asyncio.create_task(
            _run_cover_prefetch(platform_id)
        )
    return get_cover_prefetch_status(platform_id)


# ── Library platform folders & Aria2 download lifecycle ──────────────────────


def _roms_root() -> Path:
    base = Path(LIBRARY_BASE_PATH)
    roms_sub = base / "roms"
    return roms_sub if roms_sub.is_dir() else base


def list_library_platforms() -> list[str]:
    root = _roms_root()
    if not root.is_dir():
        return []
    return sorted(
        entry.name
        for entry in root.iterdir()
        if entry.is_dir() and not entry.name.startswith(".") and entry.name != "@eaDir"
    )


async def init_empty_platforms() -> dict[str, Any]:
    """Ensure every folder under /romm/library/roms has a Platform record in DB."""
    from handler.database import db_platform_handler
    from handler.scan_handler import scan_platform

    folders = list_library_platforms()
    existing_slugs = {
        p.fs_slug for p in db_platform_handler.get_platforms()
    }
    created: list[str] = []
    for fs_slug in folders:
        if fs_slug in existing_slugs:
            continue
        scanned = await scan_platform(fs_slug, [fs_slug])
        db_platform_handler.add_platform(scanned)
        created.append(fs_slug)
    return {"created": created, "total_folders": len(folders)}


def list_downloaded_files(platform_folder: str) -> list[str]:
    cleaned = platform_folder.strip().strip("/\\")
    if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        return []
    target = (_roms_root() / cleaned).resolve()
    root = _roms_root().resolve()
    if target.parent != root or not target.is_dir():
        return []
    return sorted(
        entry.name
        for entry in target.iterdir()
        if entry.is_file() and not entry.name.startswith(".")
    )


def _safe_platform_dir(platform_folder: str) -> Path:
    cleaned = platform_folder.strip().strip("/\\")
    if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        raise ValueError("Invalid platform folder name")
    target = (_roms_root() / cleaned).resolve()
    root = _roms_root().resolve()
    if target.parent != root:
        raise ValueError("Invalid platform folder path")
    target.mkdir(parents=True, exist_ok=True)
    return target


async def start_download(
    torrent_id: str,
    file_index: int,
    platform_folder: str,
    rom_id: int | None = None,
) -> dict[str, Any]:
    _safe_platform_dir(platform_folder)

    with _get_conn() as conn:
        trow = conn.execute(
            "SELECT torrent_path, source_type FROM torrents WHERE id = ?", (torrent_id,)
        ).fetchone()
        frow = conn.execute(
            """
            SELECT file_name, file_path, size FROM torrent_files
            WHERE torrent_id = ? AND file_index = ?
            """,
            (torrent_id, file_index),
        ).fetchone()

    if not trow or not frow:
        raise ValueError("Torrent or file index not found")

    await aria2_client.ensure_running()

    tmp_dir = _tmp_base_dir() / uuid4().hex[:12]
    tmp_dir.mkdir(parents=True, exist_ok=True)

    source_type = trow["source_type"] or "torrent"
    stage = "downloading"
    full_path = (frow["file_path"] or frow["file_name"] or "").lstrip("./")
    if source_type == "online":
        async with httpx2.AsyncClient(follow_redirects=True, timeout=20.0) as client:
            resp = await client.get(
                f"{MINERVA_BASE_URL}/rom",
                params={"id": str(file_index), "format": "json"},
            )
            resp.raise_for_status()
            rom_meta = resp.json()
        magnet = (rom_meta.get("magnet") or "").strip()
        if not magnet.startswith("magnet:?"):
            raise ValueError("Minerva Archive did not return a valid magnet link")
        if rom_meta.get("fullPath"):
            full_path = str(rom_meta["fullPath"]).lstrip("./")

        m_ih = re.search(r"btih:([0-9a-fA-F]{40})", magnet)
        if m_ih:
            await _cleanup_aria2_infohash(m_ih.group(1))

        # Stage 1: fetch ONLY the .torrent metadata so Aria2 never downloads the full pack.
        stage = "metadata"
        gid = await aria2_client.add_uri(
            [magnet],
            options={
                "dir": str(tmp_dir),
                "seed-time": "0",
                "bt-metadata-only": "true",
                "bt-save-metadata": "true",
            },
        )
    else:
        tpath = Path(trow["torrent_path"])
        if not tpath.exists():
            raise ValueError("Torrent file missing from disk")

        raw_bytes = tpath.read_bytes()
        parsed_t = parse_torrent_bytes(raw_bytes)
        await _cleanup_aria2_infohash(parsed_t["info_hash"])
        torrent_b64 = base64.b64encode(raw_bytes).decode("ascii")
        gid = await aria2_client.add_torrent(
            torrent_b64,
            options={
                "dir": str(tmp_dir),
                "select-file": str(file_index),
                "seed-time": "0",
                "allow-overwrite": "true",
                "follow-torrent": "false",
            },
        )

    now = int(time.time())
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO download_tasks
                (gid, torrent_id, file_index, file_name, platform_folder, tmp_dir, status, total_length, error, rom_id, stage, full_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'downloading', ?, '', ?, ?, ?, ?)
            """,
            (
                gid,
                torrent_id,
                file_index,
                frow["file_name"],
                platform_folder.strip(),
                str(tmp_dir),
                int(frow["size"]),
                rom_id,
                stage,
                full_path,
                now,
            ),
        )
        conn.commit()

    return {
        "gid": gid,
        "file_name": frow["file_name"],
        "platform_folder": platform_folder.strip(),
        "rom_id": rom_id,
        "status": "downloading",
    }


def _relative_fs_path(platform_fs_slug: str) -> str:
    base = Path(LIBRARY_BASE_PATH)
    if (base / "roms").is_dir():
        return f"roms/{platform_fs_slug}"
    return platform_fs_slug


def _extract_region_tags(file_name: str) -> list[str]:
    regions: list[str] = []
    for tag in ("USA", "Japan", "Europe", "Taiwan", "China", "Hong Kong", "Asia", "World"):
        if f"({tag}" in file_name:
            regions.append(tag)
    return regions


async def sync_catalog_to_library(
    platform_id: int,
    path: str,
    name: str = "",
    region: str = "",
) -> dict[str, Any]:
    """Import Minerva platform games into RomM `roms` table with missing_from_fs=True."""
    from sqlalchemy import select

    from handler.database import db_platform_handler
    from handler.database.base_handler import sync_session
    from handler.database.roms_handler import FILTER_VALUES_BUMP_KEY
    from models.rom import Rom

    platform = db_platform_handler.get_platform(platform_id)
    if not platform:
        raise ValueError("Platform not found")

    synced = await sync_online_platform(path, name)
    torrent_id = synced["id"]
    libretro_sys = guess_libretro_system(synced["name"]) or guess_libretro_system(
        platform.fs_slug
    )

    search_res = search_files(
        query="",
        torrent_id=torrent_id,
        region=region or None,
        limit=20000,
        offset=0,
    )
    items = search_res["items"]

    rel_fs_path = _relative_fs_path(platform.fs_slug)
    added = 0
    skipped = 0

    with sync_session.begin() as session:
        existing_rows = session.scalars(
            select(Rom.fs_name).where(Rom.platform_id == platform.id)
        ).all()
        existing_names = set(existing_rows)

        batch: list[Rom] = []
        for item in items:
            fname = item["file_name"]
            if fname.lower().startswith("[bios]") or fname in existing_names:
                skipped += 1
                continue
            existing_names.add(fname)

            cover_url = ""
            if libretro_sys:
                cover_url = (
                    "/api/minerva/cover"
                    f"?name={quote(fname, safe='')}&system={quote(libretro_sys, safe='')}"
                )

            rom = Rom(
                platform_id=platform.id,
                fs_name=fname,
                fs_path=rel_fs_path,
                fs_size_bytes=int(item["size"]),
                missing_from_fs=True,
                url_cover=cover_url,
                regions=_extract_region_tags(fname),
            )
            if not rom.name:
                rom.name = rom.fs_name_no_tags or rom.fs_name_no_ext or fname
            batch.append(rom)
            added += 1

            if len(batch) >= 500:
                session.add_all(batch)
                session.flush()
                batch.clear()

        if batch:
            session.add_all(batch)
            session.flush()
        session.info[FILTER_VALUES_BUMP_KEY] = True

    with _get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO synced_platform_paths (platform_id, path) VALUES (?, ?)",
            (int(platform_id), path),
        )
        conn.commit()

    start_cover_prefetch(platform.id)

    return {
        "platform_id": platform.id,
        "platform_name": platform.custom_name or platform.name,
        "added": added,
        "skipped": skipped,
        "total_catalog": len(items),
    }


def get_synced_paths(platform_id: int) -> list[str]:
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT path FROM synced_platform_paths WHERE platform_id = ? ORDER BY path",
            (int(platform_id),),
        ).fetchall()
    return [r["path"] for r in rows]


def batch_rename_roms_zh(
    names: dict[str, str],
    platform_id: int | None = None,
) -> dict[str, Any]:
    """Batch-update Rom.name (display title) from a {fs_name/stem: zh_name} map."""
    from sqlalchemy import select
    from handler.database.base_handler import sync_session
    from handler.database.roms_handler import FILTER_VALUES_BUMP_KEY
    from models.rom import Rom

    if not names:
        return {"updated": 0, "skipped": 0}

    normalized = {k.strip(): v.strip() for k, v in names.items() if k.strip() and v.strip()}
    lower_map = {k.lower(): v for k, v in normalized.items()}
    updated = 0
    skipped = 0

    with sync_session.begin() as session:
        stmt = select(Rom)
        if platform_id is not None:
            stmt = stmt.where(Rom.platform_id == platform_id)
        roms = session.scalars(stmt).all()
        for rom in roms:
            stem = Path(rom.fs_name).stem if rom.fs_name else ""
            no_tags = (rom.fs_name_no_tags or "").strip()
            new_name = (
                normalized.get(rom.fs_name or "")
                or normalized.get(stem)
                or normalized.get(no_tags)
                or lower_map.get((rom.fs_name or "").lower())
                or lower_map.get(stem.lower())
                or lower_map.get(no_tags.lower())
            )
            if new_name and rom.name != new_name:
                rom.name = new_name
                updated += 1
            else:
                skipped += 1
        if updated > 0:
            session.info[FILTER_VALUES_BUMP_KEY] = True

    return {"updated": updated, "skipped": skipped}


def clear_missing_library_roms(platform_id: int, path: str = "") -> int:
    """Delete un-downloaded (missing_from_fs=True) ROM stubs for a platform."""
    from sqlalchemy import delete

    from handler.database.base_handler import sync_session
    from handler.database.roms_handler import FILTER_VALUES_BUMP_KEY
    from models.rom import Rom

    with _get_conn() as conn:
        if path:
            conn.execute(
                "DELETE FROM synced_platform_paths WHERE platform_id = ? AND path = ?",
                (int(platform_id), path),
            )
            remaining = conn.execute(
                "SELECT path FROM synced_platform_paths WHERE platform_id = ?",
                (int(platform_id),),
            ).fetchall()
        else:
            conn.execute(
                "DELETE FROM synced_platform_paths WHERE platform_id = ?",
                (int(platform_id),),
            )
            remaining = []
        conn.commit()

    if remaining:
        return 0

    with sync_session.begin() as session:
        res = session.execute(
            delete(Rom).where(
                Rom.platform_id == platform_id,
                Rom.missing_from_fs.is_(True),
            )
        )
        session.info[FILTER_VALUES_BUMP_KEY] = True
        return int(res.rowcount or 0)


def check_rom_availability(rom_id: int) -> bool:
    """Return True if Minerva's local index has a matching file for this ROM."""
    from handler.database import db_rom_handler

    rom = db_rom_handler.get_rom(rom_id)
    if not rom:
        return False
    candidates = [c for c in (rom.fs_name, rom.fs_name_no_ext) if c]
    if not candidates:
        return False
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM torrent_files WHERE file_name = ? LIMIT 1",
            (rom.fs_name,),
        ).fetchone()
        if row:
            return True
        if rom.fs_name_no_ext:
            row2 = conn.execute(
                "SELECT 1 FROM torrent_files WHERE file_name LIKE ? LIMIT 1",
                (f"{rom.fs_name_no_ext}.%",),
            ).fetchone()
            return bool(row2)
    return False


async def start_download_for_rom(rom_id: int) -> dict[str, Any]:
    """Find matching Minerva entry for a missing_from_fs Rom and start Aria2 BT download."""
    from handler.database import db_platform_handler, db_rom_handler

    rom = db_rom_handler.get_rom(rom_id)
    if not rom:
        raise ValueError("ROM not found")
    platform = db_platform_handler.get_platform(rom.platform_id)
    if not platform:
        raise ValueError("Platform not found")

    with _get_conn() as conn:
        row = conn.execute(
            """
            SELECT f.torrent_id, f.file_index
            FROM torrent_files f
            WHERE f.file_name = ?
            ORDER BY f.id DESC
            LIMIT 1
            """,
            (rom.fs_name,),
        ).fetchone()

    if not row:
        raise ValueError(
            f"找不到「{rom.fs_name}」的 Minerva 索引，請先到「管理遊戲庫 → Minerva 雲端清單」同步此平台清單"
        )

    return await start_download(
        torrent_id=row["torrent_id"],
        file_index=int(row["file_index"]),
        platform_folder=platform.fs_slug,
        rom_id=rom.id,
    )


def _find_downloaded_file(tmp_dir: Path, expected_name: str) -> Path | None:
    if not tmp_dir.exists():
        return None
    for path in tmp_dir.rglob("*"):
        if path.is_file() and path.name == expected_name:
            return path
    files = [
        p
        for p in tmp_dir.rglob("*")
        if p.is_file() and not p.name.endswith((".aria2", ".torrent"))
    ]
    return files[0] if files else None


def _match_torrent_file_index(
    files: list[tuple[int, str, int]],
    file_name: str,
    full_path: str = "",
) -> tuple[int, int] | None:
    target_path = full_path.lstrip("./").strip().lower()
    if target_path:
        for idx, rel_path, size in files:
            norm = rel_path.lstrip("./").strip().lower()
            if norm == target_path or norm.endswith("/" + target_path):
                return idx, size
    for idx, rel_path, size in files:
        if Path(rel_path).name == file_name:
            return idx, size
    lower_name = file_name.lower()
    for idx, rel_path, size in files:
        if Path(rel_path).name.lower() == lower_name:
            return idx, size
    return None


async def _promote_metadata_task(row: sqlite3.Row) -> tuple[str, str, int, str]:
    """Convert completed Stage-1 magnet metadata into a single-file Aria2 torrent task."""
    gid = row["gid"]
    tmp_dir = Path(row["tmp_dir"])
    file_name = row["file_name"]
    full_path = row["full_path"] if "full_path" in row.keys() else ""
    total_len = int(row["total_length"] or 0)

    torrent_files = sorted(tmp_dir.glob("*.torrent")) if tmp_dir.exists() else []
    if not torrent_files:
        return gid, "error", total_len, "Metadata .torrent file not found"

    try:
        torrent_bytes = torrent_files[0].read_bytes()
        parsed = parse_torrent_bytes(torrent_bytes, filename_hint=file_name)
        matched = _match_torrent_file_index(parsed["files"], file_name, full_path)
        if not matched:
            return gid, "error", total_len, f"File {file_name} not found in torrent metadata"
        select_idx, matched_size = matched

        try:
            await aria2_client.force_remove(gid)
        except Aria2Error:
            pass
        try:
            await aria2_client.remove_download_result(gid)
        except Aria2Error:
            pass
        await _cleanup_aria2_infohash(parsed["info_hash"], force_gid=gid)

        torrent_b64 = base64.b64encode(torrent_bytes).decode("ascii")
        new_gid = await aria2_client.add_torrent(
            torrent_b64,
            options={
                "dir": str(tmp_dir),
                "select-file": str(select_idx),
                "seed-time": "0",
                "allow-overwrite": "true",
                "follow-torrent": "false",
            },
        )
        new_total = matched_size if matched_size > 0 else total_len
        with _get_conn() as conn:
            conn.execute(
                """
                UPDATE download_tasks
                SET gid = ?, stage = 'downloading', status = 'downloading', total_length = ?, error = ''
                WHERE gid = ?
                """,
                (new_gid, new_total, gid),
            )
            conn.commit()
        log.info(
            f"Minerva: promoted metadata {gid} -> {new_gid} (select-file={select_idx}, file={file_name})"
        )
        return new_gid, "downloading", new_total, ""
    except Exception as exc:
        log.error(f"Minerva metadata promote error for {gid}: {exc}")
        return gid, "error", total_len, str(exc)


def _ensure_rom_file_record(
    target_rom_id: int,
    platform_folder: str,
    dest_path: Path,
    file_size: int,
) -> None:
    from sqlalchemy import select
    from handler.database.base_handler import sync_session
    from models.rom import RomFile

    rel_fs_path = _relative_fs_path(platform_folder)
    mtime = dest_path.stat().st_mtime
    with sync_session.begin() as session:
        existing = session.scalars(
            select(RomFile).where(
                RomFile.rom_id == target_rom_id,
                RomFile.file_name == dest_path.name,
            )
        ).first()
        if existing:
            existing.file_path = rel_fs_path
            existing.file_size_bytes = file_size
            existing.last_modified = mtime
            existing.missing_from_fs = False
        else:
            session.add(
                RomFile(
                    rom_id=target_rom_id,
                    file_name=dest_path.name,
                    file_path=rel_fs_path,
                    file_size_bytes=file_size,
                    last_modified=mtime,
                    missing_from_fs=False,
                )
            )


def _mark_or_scan_imported_rom(
    rom_id: int | None,
    platform_folder: str,
    dest_path: Path,
) -> None:
    """Mark matching Rom present in DB, or trigger quick platform scan for new ROMs."""
    file_size = dest_path.stat().st_size
    try:
        from handler.database import db_rom_handler

        if rom_id:
            db_rom_handler.update_rom(
                int(rom_id),
                {"missing_from_fs": False, "fs_size_bytes": file_size},
            )
            _ensure_rom_file_record(int(rom_id), platform_folder, dest_path, file_size)
            return

        from sqlalchemy import select
        from handler.database.base_handler import sync_session
        from models import Platform, Rom

        platform_id: int | None = None
        matched_rom_id: int | None = None
        with sync_session.begin() as session:
            platform = session.scalars(
                select(Platform).where(Platform.fs_slug == platform_folder)
            ).first()
            if platform:
                platform_id = platform.id
                rom = session.scalars(
                    select(Rom).where(
                        Rom.platform_id == platform.id,
                        Rom.fs_name == dest_path.name,
                    )
                ).first()
                if rom:
                    matched_rom_id = rom.id

        if matched_rom_id:
            db_rom_handler.update_rom(
                matched_rom_id,
                {"missing_from_fs": False, "fs_size_bytes": file_size},
            )
            _ensure_rom_file_record(
                matched_rom_id, platform_folder, dest_path, file_size
            )
            return

        if platform_id:
            from endpoints.sockets.scan import scan_platforms
            from handler.scan.sources import ScanType, get_enabled_metadata_sources

            sources = get_enabled_metadata_sources()
            if sources:
                asyncio.create_task(
                    scan_platforms(
                        platform_ids=[platform_id],
                        metadata_sources=sources,
                        scan_type=ScanType.QUICK,
                    )
                )
    except Exception as exc:
        log.warning(f"Minerva: could not sync imported rom {dest_path.name}: {exc}")


async def _finalize_completed_task(row: sqlite3.Row) -> tuple[str, str]:
    tmp_dir = Path(row["tmp_dir"])
    file_name = row["file_name"]
    platform_folder = row["platform_folder"]
    gid = row["gid"]

    try:
        src = _find_downloaded_file(tmp_dir, file_name)
        if not src or src.stat().st_size <= 0:
            return "error", "Downloaded file missing or empty (0 bytes)"
        dest_dir = _safe_platform_dir(platform_folder)
        dest_path = dest_dir / src.name
        shutil.move(str(src), str(dest_path))
        shutil.rmtree(tmp_dir, ignore_errors=True)
        try:
            await aria2_client.remove_download_result(gid)
        except Aria2Error:
            pass

        rom_id = row["rom_id"] if "rom_id" in row.keys() else None
        _mark_or_scan_imported_rom(
            int(rom_id) if rom_id else None,
            platform_folder,
            dest_path,
        )

        log.info(f"Minerva: imported {dest_path}")
        return "completed", ""
    except Exception as exc:
        log.error(f"Minerva finalize error for {gid}: {exc}")
        return "error", str(exc)


async def sync_and_list_tasks(platform_folder: str = "") -> dict[str, Any]:
    aria2_ok = True
    aria2_map: dict[str, dict[str, Any]] = {}
    try:
        active = await aria2_client.tell_active(ARIA2_STATUS_KEYS)
        waiting = await aria2_client.tell_waiting(0, 100, ARIA2_STATUS_KEYS)
        stopped = await aria2_client.tell_stopped(0, 100, ARIA2_STATUS_KEYS)
        for item in [*active, *waiting, *stopped]:
            aria2_map[item["gid"]] = item
    except Aria2Error as exc:
        aria2_ok = False
        log.warning(f"Minerva Aria2 poll warning: {exc}")

    target_platform = platform_folder.strip().lower()
    with _get_conn() as conn:
        if target_platform:
            rows = conn.execute(
                "SELECT * FROM download_tasks WHERE lower(platform_folder) = ? ORDER BY created_at DESC LIMIT 50",
                (target_platform,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM download_tasks ORDER BY created_at DESC LIMIT 50"
            ).fetchall()

    tasks_out: list[dict[str, Any]] = []
    for row in rows:
        gid = row["gid"]
        db_status = row["status"]
        err_msg = row["error"]
        total_len = int(row["total_length"])
        completed_len = total_len if db_status == "completed" else 0
        speed = 0
        connections = 0
        seeders = 0

        a = aria2_map.get(gid)
        stage = row["stage"] if "stage" in row.keys() else "downloading"
        if a and db_status in {"downloading", "paused"}:
            a_status = a.get("status", "active")
            if stage != "metadata":
                total_len = int(a.get("totalLength") or total_len or 0)
                completed_len = int(a.get("completedLength") or 0)
            else:
                completed_len = 0
            speed = int(a.get("downloadSpeed") or 0)
            connections = int(a.get("connections") or 0)
            seeders = int(a.get("numSeeders") or 0)

            if a_status == "complete":
                if stage == "metadata":
                    gid, db_status, total_len, err_msg = await _promote_metadata_task(row)
                    completed_len = 0
                    speed = 0
                    if db_status == "error":
                        with _get_conn() as conn:
                            conn.execute(
                                "UPDATE download_tasks SET status = 'error', error = ? WHERE gid = ?",
                                (err_msg, gid),
                            )
                            conn.commit()
                else:
                    db_status, err_msg = await _finalize_completed_task(row)
                    with _get_conn() as conn:
                        conn.execute(
                            "UPDATE download_tasks SET status = ?, error = ?, total_length = ? WHERE gid = ?",
                            (db_status, err_msg, total_len, gid),
                        )
                        conn.commit()
                    if db_status == "completed":
                        completed_len = total_len
                        speed = 0
            elif a_status == "paused":
                db_status = "paused"
                speed = 0
                with _get_conn() as conn:
                    conn.execute(
                        "UPDATE download_tasks SET status = 'paused' WHERE gid = ?",
                        (gid,),
                    )
                    conn.commit()
            elif a_status == "active" and db_status == "paused":
                db_status = "downloading"
                with _get_conn() as conn:
                    conn.execute(
                        "UPDATE download_tasks SET status = 'downloading' WHERE gid = ?",
                        (gid,),
                    )
                    conn.commit()
            elif a_status == "error":
                db_status = "error"
                err_msg = a.get("errorMessage") or f"Aria2 error {a.get('errorCode', '')}"
                with _get_conn() as conn:
                    conn.execute(
                        "UPDATE download_tasks SET status = 'error', error = ? WHERE gid = ?",
                        (err_msg, gid),
                    )
                    conn.commit()
            elif a_status == "removed":
                db_status = "removed"

        pct = (
            100.0
            if db_status == "completed"
            else (round((completed_len / total_len) * 100, 1) if total_len > 0 else 0.0)
        )
        eta = (
            int((total_len - completed_len) / speed)
            if (db_status == "downloading" and speed > 0 and total_len > completed_len)
            else None
        )

        tasks_out.append(
            {
                "gid": gid,
                "torrent_id": row["torrent_id"],
                "file_index": row["file_index"],
                "file_name": row["file_name"],
                "platform_folder": row["platform_folder"],
                "rom_id": row["rom_id"] if "rom_id" in row.keys() else None,
                "status": db_status,
                "total_length": total_len,
                "completed_length": completed_len,
                "progress_pct": pct,
                "download_speed": speed,
                "connections": connections,
                "num_seeders": seeders,
                "eta_seconds": eta,
                "error": err_msg,
                "created_at": row["created_at"],
            }
        )

    return {"aria2_connected": aria2_ok, "tasks": tasks_out}


async def pause_task(gid: str) -> dict[str, Any]:
    await aria2_client.ensure_running()
    await aria2_client.force_pause(gid)
    with _get_conn() as conn:
        conn.execute("UPDATE download_tasks SET status = 'paused' WHERE gid = ?", (gid,))
        conn.commit()
    return {"gid": gid, "status": "paused"}


async def resume_task(gid: str) -> dict[str, Any]:
    await aria2_client.ensure_running()
    await aria2_client.unpause(gid)
    with _get_conn() as conn:
        conn.execute(
            "UPDATE download_tasks SET status = 'downloading' WHERE gid = ?", (gid,)
        )
        conn.commit()
    return {"gid": gid, "status": "downloading"}


async def cancel_task(gid: str) -> bool:
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM download_tasks WHERE gid = ?", (gid,)
        ).fetchone()
        if not row:
            return False

    try:
        await aria2_client.force_remove(gid)
    except Aria2Error:
        pass
    try:
        await aria2_client.remove_download_result(gid)
    except Aria2Error:
        pass

    shutil.rmtree(Path(row["tmp_dir"]), ignore_errors=True)
    with _get_conn() as conn:
        conn.execute("DELETE FROM download_tasks WHERE gid = ?", (gid,))
        conn.commit()
    return True
