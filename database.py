import os
import random
import re
import string
import shutil
from datetime import datetime

import aiosqlite
from auth import hash_password

DB_PATH = os.environ.get("DATABASE_PATH", "album.db")
USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")


def _rand(n=8):
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=n))


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        # Migrate: old schema has no owner_id
        cursor = await db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='albums'")
        if await cursor.fetchone():
            cursor = await db.execute("PRAGMA table_info(albums)")
            cols = [r[1] for r in await cursor.fetchall()]
            if "owner_id" not in cols:
                if os.path.exists(DB_PATH):
                    shutil.copy(DB_PATH, DB_PATH + ".old")
                    print("[MIGRATION] Old DB backed up to " + DB_PATH + ".old")
                await db.execute("DROP TABLE albums")
                await db.commit()
                print("[MIGRATION] Old albums table dropped. Old albums are gone.")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS albums (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                pages_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS album_members (
                album_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                joined_at TEXT NOT NULL,
                PRIMARY KEY (album_id, user_id)
            )
        """)
        await db.commit()


async def register_user(username: str, password: str):
    username = username.strip().lower()
    if not USERNAME_RE.match(username):
        return None
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT 1 FROM users WHERE username = ?", (username,))
        if await cursor.fetchone():
            return None
        user_id = "U" + _rand(8)
        now = datetime.utcnow().isoformat()
        await db.execute(
            "INSERT INTO users (id, username, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (user_id, username, hash_password(password), now),
        )
        await db.commit()
        return {"id": user_id, "username": username}


async def get_user_by_username(username: str):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM users WHERE username = ?", (username.strip().lower(),))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_user_by_id(user_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def find_user(query: str):
    q = query.strip()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT id, username FROM users WHERE id = ? OR username = ?",
            (q.upper(), q.lower()),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def create_album(title: str, owner_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        while True:
            album_id = _rand(8)
            cursor = await db.execute("SELECT 1 FROM albums WHERE id = ?", (album_id,))
            if not await cursor.fetchone():
                break
        now = datetime.utcnow().isoformat()
        initial = '[{"objects":[]}]'
        await db.execute(
            "INSERT INTO albums (id, title, owner_id, pages_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (album_id, title, owner_id, initial, now, now),
        )
        await db.execute(
            "INSERT INTO album_members (album_id, user_id, joined_at) VALUES (?, ?, ?)",
            (album_id, owner_id, now),
        )
        await db.commit()
        return {"id": album_id, "title": title, "owner_id": owner_id,
                "pages_json": initial, "created_at": now, "updated_at": now}


async def list_albums_for_user(user_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT a.id, a.title, a.owner_id, a.created_at, a.updated_at,
                   u.username AS owner_username,
                   (SELECT COUNT(*) FROM album_members WHERE album_id = a.id) AS member_count
            FROM albums a
            JOIN album_members m ON m.album_id = a.id AND m.user_id = ?
            JOIN users u ON u.id = a.owner_id
            ORDER BY a.updated_at DESC
        """, (user_id,))
        return [dict(r) for r in await cursor.fetchall()]


async def get_album_for_user(album_id: str, user_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT a.*, u.username AS owner_username
            FROM albums a
            JOIN album_members m ON m.album_id = a.id AND m.user_id = ?
            JOIN users u ON u.id = a.owner_id
            WHERE a.id = ?
        """, (user_id, album_id.upper()))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def is_member(album_id: str, user_id: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT 1 FROM album_members WHERE album_id = ? AND user_id = ?",
            (album_id.upper(), user_id),
        )
        return bool(await cursor.fetchone())


async def save_album_pages(album_id: str, user_id: str, pages_json: str) -> bool:
    if not await is_member(album_id, user_id):
        return False
    async with aiosqlite.connect(DB_PATH) as db:
        now = datetime.utcnow().isoformat()
        await db.execute(
            "UPDATE albums SET pages_json = ?, updated_at = ? WHERE id = ?",
            (pages_json, now, album_id.upper()),
        )
        await db.commit()
        return True


async def add_member(album_id: str, user_id: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute(
                "INSERT INTO album_members (album_id, user_id, joined_at) VALUES (?, ?, ?)",
                (album_id.upper(), user_id, datetime.utcnow().isoformat()),
            )
            await db.commit()
            return True
        except Exception:
            return False


async def get_album_members(album_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT m.user_id, m.joined_at, u.username
            FROM album_members m JOIN users u ON u.id = m.user_id
            WHERE m.album_id = ? ORDER BY m.joined_at
        """, (album_id.upper(),))
        return [dict(r) for r in await cursor.fetchall()]


async def remove_member(album_id: str, target_id: str, requester_id: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT owner_id FROM albums WHERE id = ?", (album_id.upper(),))
        row = await cursor.fetchone()
        if not row:
            return False
        owner_id = row[0]
        if requester_id != owner_id and requester_id != target_id:
            return False
        if target_id == owner_id:
            return False
        cursor = await db.execute(
            "DELETE FROM album_members WHERE album_id = ? AND user_id = ?",
            (album_id.upper(), target_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def delete_album(album_id: str, owner_id: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM albums WHERE id = ? AND owner_id = ?",
            (album_id.upper(), owner_id),
        )
        if cursor.rowcount > 0:
            await db.execute("DELETE FROM album_members WHERE album_id = ?", (album_id.upper(),))
            await db.commit()
            return True
        return False
