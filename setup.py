import os

files = {

"requirements.txt": """fastapi
uvicorn[standard]
python-multipart
aiosqlite
""",

"auth.py": '''import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict

SECRET_KEY = os.environ.get("SECRET_KEY")
if not SECRET_KEY:
    SECRET_KEY = secrets.token_urlsafe(32)
    print("[WARN] SECRET_KEY not set - sessions will reset on restart!")

TOKEN_TTL_HOURS = int(os.environ.get("TOKEN_TTL_HOURS", "168"))  # 7 days
PBKDF2_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS, dklen=32)
    return salt.hex() + "$" + digest.hex()


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$")
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def make_token(subject: str) -> str:
    payload = json.dumps({"sub": subject, "exp": int(time.time()) + TOKEN_TTL_HOURS * 3600})
    b64 = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    sig = hmac.new(SECRET_KEY.encode(), b64.encode(), hashlib.sha256).hexdigest()
    return b64 + "." + sig


def verify_token(token: str):
    try:
        b64, sig = token.rsplit(".", 1)
        expected = hmac.new(SECRET_KEY.encode(), b64.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        if payload["exp"] < time.time():
            return None
        return payload["sub"]
    except Exception:
        return None


_buckets = defaultdict(list)

def check_rate_limit(key: str, limit: int = 5, window_sec: int = 60) -> bool:
    now = time.time()
    _buckets[key] = [t for t in _buckets[key] if now - t < window_sec]
    if len(_buckets[key]) >= limit:
        return False
    _buckets[key].append(now)
    return True
''',

"database.py": '''import os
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
''',

"app.py": '''import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, UploadFile, File, Header, Request, Depends
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import auth
import database

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs("static/uploads", exist_ok=True)
    await database.init_db()
    yield


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def current_user(authorization: str = Header(None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Требуется авторизация")
    user_id = auth.verify_token(authorization[7:])
    if not user_id:
        raise HTTPException(401, "Сессия истекла, войдите заново")
    user = await database.get_user_by_id(user_id)
    if not user:
        raise HTTPException(401, "Пользователь не найден")
    return {"id": user["id"], "username": user["username"]}


class RegisterPayload(BaseModel):
    username: str
    password: str = Field(min_length=6, max_length=128)


class LoginPayload(BaseModel):
    username: str
    password: str


class AlbumCreate(BaseModel):
    title: str = Field(default="Новый альбом", max_length=100)


class AlbumUpdate(BaseModel):
    pages_json: str


class InvitePayload(BaseModel):
    query: str


@app.post("/api/auth/register")
async def api_register(data: RegisterPayload, request: Request):
    ip = client_ip(request)
    if not auth.check_rate_limit("reg:" + ip, limit=5, window_sec=300):
        raise HTTPException(429, "Слишком много попыток регистрации")
    user = await database.register_user(data.username, data.password)
    if not user:
        raise HTTPException(409, "Имя занято или недопустимо (3-20: a-z, 0-9, _)")
    return {**user, "token": auth.make_token(user["id"])}


@app.post("/api/auth/login")
async def api_login(data: LoginPayload, request: Request):
    ip = client_ip(request)
    if not auth.check_rate_limit("login:" + ip, limit=10, window_sec=60):
        raise HTTPException(429, "Слишком много попыток, подождите минуту")
    user = await database.get_user_by_username(data.username)
    if not user or not auth.verify_password(data.password, user["password_hash"]):
        raise HTTPException(401, "Неверное имя или пароль")
    return {"id": user["id"], "username": user["username"], "token": auth.make_token(user["id"])}


@app.get("/api/auth/me")
async def api_me(user: dict = Depends(current_user)):
    return user


@app.get("/")
async def index():
    return FileResponse("static/index.html")


@app.get("/api/albums")
async def api_list_albums(user: dict = Depends(current_user)):
    return await database.list_albums_for_user(user["id"])


@app.post("/api/albums")
async def api_create_album(data: AlbumCreate, user: dict = Depends(current_user)):
    title = data.title.strip() or "Новый альбом"
    return await database.create_album(title, user["id"])


@app.get("/api/albums/{album_id}")
async def api_get_album(album_id: str, user: dict = Depends(current_user)):
    album = await database.get_album_for_user(album_id, user["id"])
    if not album:
        raise HTTPException(404, "Альбом не найден или нет доступа")
    return album


@app.put("/api/albums/{album_id}")
async def api_save_album(album_id: str, data: AlbumUpdate, user: dict = Depends(current_user)):
    ok = await database.save_album_pages(album_id, user["id"], data.pages_json)
    if not ok:
        raise HTTPException(404, "Нет доступа")
    return {"status": "saved"}


@app.delete("/api/albums/{album_id}")
async def api_delete_album(album_id: str, user: dict = Depends(current_user)):
    ok = await database.delete_album(album_id, user["id"])
    if not ok:
        raise HTTPException(404, "Нет прав или альбом не найден")
    return {"status": "deleted"}


@app.get("/api/albums/{album_id}/members")
async def api_members(album_id: str, user: dict = Depends(current_user)):
    album = await database.get_album_for_user(album_id, user["id"])
    if not album:
        raise HTTPException(404, "Нет доступа")
    members = await database.get_album_members(album_id)
    return {"members": members, "owner_id": album["owner_id"]}


@app.post("/api/albums/{album_id}/members")
async def api_invite(album_id: str, data: InvitePayload, user: dict = Depends(current_user)):
    album = await database.get_album_for_user(album_id, user["id"])
    if not album:
        raise HTTPException(404, "Нет доступа")
    target = await database.find_user(data.query)
    if not target:
        raise HTTPException(404, "Пользователь не найден (пусть зарегистрируется)")
    if target["id"] == user["id"]:
        raise HTTPException(400, "Вы уже участник")
    added = await database.add_member(album_id, target["id"])
    if not added:
        raise HTTPException(409, "Пользователь уже в альбоме")
    return {"status": "invited", "user": target}


@app.delete("/api/albums/{album_id}/members/{target_id}")
async def api_remove_member(album_id: str, target_id: str, user: dict = Depends(current_user)):
    if not await database.is_member(album_id, user["id"]):
        raise HTTPException(404, "Нет доступа")
    ok = await database.remove_member(album_id, target_id, user["id"])
    if not ok:
        raise HTTPException(403, "Нельзя удалить этого участника")
    return {"status": "removed"}


@app.post("/api/upload")
async def api_upload_image(
    file: UploadFile = File(...),
    user: dict = Depends(current_user),
):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        ext = ".jpg"
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Файл больше 10 МБ")
    filename = uuid.uuid4().hex + ext
    filepath = os.path.join("static", "uploads", filename)
    with open(filepath, "wb") as f:
        f.write(content)
    return {"url": "/static/uploads/" + filename}
''',

"static/index.html": """<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>Парные Альбомы</title>
  <link rel="stylesheet" href="/static/style.css" />
  <script src="https://cdnjs.cloudflare.com/ajax/libs/fabric.js/5.3.0/fabric.min.js"></script>
  <script src="https://cdnjs.cloudflare.com/ajax/libs/jspdf/2.5.1/jspdf.umd.min.js"></script>
</head>
<body>

  <div id="auth-screen" class="screen">
    <div class="card">
      <h1>📸 Парный Альбом</h1>
      <p class="subtitle">Совместные фото-альбомы с друзьями</p>
      <div class="tabs">
        <button class="tab active" data-tab="login">Вход</button>
        <button class="tab" data-tab="register">Регистрация</button>
      </div>
      <div id="login-form" class="form-block">
        <input type="text" id="login-username" placeholder="Никнейм" autocomplete="username" />
        <input type="password" id="login-password" placeholder="Пароль" autocomplete="current-password" />
        <button id="login-btn" class="btn primary">Войти</button>
      </div>
      <div id="register-form" class="form-block hidden">
        <input type="text" id="register-username" placeholder="Никнейм (3-20, a-z 0-9 _)" autocomplete="username" />
        <input type="password" id="register-password" placeholder="Пароль (мин. 6)" autocomplete="new-password" />
        <input type="password" id="register-password2" placeholder="Повторите пароль" autocomplete="new-password" />
        <button id="register-btn" class="btn primary">Создать аккаунт</button>
      </div>
    </div>
  </div>

  <div id="dashboard-screen" class="screen hidden">
    <header class="topbar">
      <strong>📸 Мои альбомы</strong>
      <div class="top-actions">
        <span class="user-tag" id="user-display" title="Нажмите, чтобы скопировать свой ID"></span>
        <button id="logout-btn" class="icon-btn" title="Выйти">🚪</button>
      </div>
    </header>
    <div class="dashboard-body">
      <div class="create-block">
        <input type="text" id="new-album-title" placeholder="Название нового альбома" maxlength="100" />
        <button id="create-album-btn" class="btn primary">+ Создать</button>
      </div>
      <div id="albums-grid" class="albums-grid"></div>
      <div id="albums-empty" class="empty-state hidden">Пока нет альбомов. Создайте первый!</div>
    </div>
  </div>

  <div id="editor-screen" class="screen hidden">
    <header class="topbar">
      <div class="album-info">
        <button id="back-btn" class="icon-btn" title="К альбомам">←</button>
        <strong id="display-title">Альбом</strong>
      </div>
      <div class="top-actions">
        <button id="members-btn" class="icon-btn" title="Участники">👥</button>
        <button id="sync-btn" class="icon-btn" title="Обновить">🔄</button>
        <button id="save-btn" class="btn small primary" title="Сохранить">💾</button>
      </div>
    </header>
    <div class="page-bar">
      <button id="prev-page" class="btn tiny">◀</button>
      <span id="page-indicator">Страница 1 / 1</span>
      <button id="next-page" class="btn tiny">▶</button>
      <button id="add-page" class="btn tiny secondary">+ Лист</button>
    </div>
    <main class="canvas-wrapper">
      <canvas id="album-canvas"></canvas>
    </main>
    <div id="sticker-drawer" class="sticker-drawer hidden">
      <span>❤️</span><span>✨</span><span>🌸</span><span>🦋</span><span>🧸</span>
      <span>🎀</span><span>🍓</span><span>🌙</span><span>🔥</span><span>😂</span>
      <span>🥂</span><span>📸</span><span>💌</span><span>🌈</span><span>⭐</span>
    </div>
    <footer class="toolbar">
      <label class="tool-btn">🖼️<span>Фото</span>
        <input type="file" id="photo-upload" accept="image/*" hidden />
      </label>
      <button id="add-text-btn" class="tool-btn">🔤<span>Текст</span></button>
      <button id="toggle-stickers-btn" class="tool-btn">😍<span>Стикер</span></button>
      <button id="delete-obj-btn" class="tool-btn danger">🗑️<span>Удалить</span></button>
      <button id="export-pdf-btn" class="tool-btn accent">📄<span>В PDF</span></button>
    </footer>
  </div>

  <div id="invite-modal" class="modal hidden">
    <div class="modal-card">
      <h2>👥 Участники</h2>
      <div id="members-list"></div>
      <div class="invite-row">
        <input type="text" id="invite-input" placeholder="Никнейм или ID друга" />
        <button id="invite-btn" class="btn primary">Пригласить</button>
      </div>
      <p class="hint">Друг должен быть зарегистрирован. Он увидит альбом в своём списке.</p>
      <button id="close-invite" class="btn secondary">Закрыть</button>
    </div>
  </div>

  <div id="toast" class="toast hidden"></div>
  <script src="/static/editor.js"></script>
</body>
</html>
""",

"static/style.css": """* { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
body { background: #f3f4f8; color: #1f2937; height: 100dvh; overflow: hidden; }
.hidden { display: none !important; }
.screen { height: 100dvh; display: flex; flex-direction: column; }

#auth-screen { justify-content: center; align-items: center; padding: 20px; background: linear-gradient(135deg, #fdf2f8 0%, #eef2ff 100%); overflow-y: auto; }
.card { background: #fff; padding: 28px 22px; border-radius: 20px; width: 100%; max-width: 380px; box-shadow: 0 10px 25px rgba(0,0,0,0.07); text-align: center; }
.card h1 { font-size: 24px; margin-bottom: 8px; }
.subtitle { font-size: 14px; color: #6b7280; margin-bottom: 22px; line-height: 1.4; }

.tabs { display: flex; background: #f3f4f6; border-radius: 12px; padding: 4px; margin-bottom: 16px; }
.tab { flex: 1; border: none; background: none; padding: 10px; font-size: 14px; font-weight: 600; border-radius: 8px; cursor: pointer; color: #6b7280; transition: 0.15s; }
.tab.active { background: #fff; color: #ec4899; box-shadow: 0 2px 8px rgba(0,0,0,0.05); }

.form-block { display: flex; flex-direction: column; gap: 10px; }
input { padding: 12px 14px; border: 1.5px solid #e5e7eb; border-radius: 12px; font-size: 16px; outline: none; width: 100%; }
input:focus { border-color: #ec4899; }

.btn { border: none; border-radius: 12px; padding: 12px 16px; font-size: 15px; font-weight: 600; cursor: pointer; transition: 0.15s; }
.btn:active { transform: scale(0.97); }
.btn.primary { background: #ec4899; color: #fff; }
.btn.secondary { background: #eef2ff; color: #4f46e5; }
.btn.small { padding: 8px 14px; font-size: 13px; }
.btn.tiny { padding: 5px 10px; font-size: 13px; background: #fff; border: 1px solid #e5e7eb; }
.btn.tiny.danger { background: #fee2e2; color: #dc2626; border: none; }

.dashboard-body { flex: 1; overflow-y: auto; padding: 16px; max-width: 900px; margin: 0 auto; width: 100%; }
.create-block { display: flex; gap: 10px; margin-bottom: 20px; }
.create-block input { flex: 1; }
.albums-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 12px; }
.album-card { background: #fff; border-radius: 16px; padding: 16px; cursor: pointer; transition: 0.15s; box-shadow: 0 2px 8px rgba(0,0,0,0.05); position: relative; }
.album-card:hover { transform: translateY(-2px); box-shadow: 0 6px 16px rgba(0,0,0,0.08); }
.album-card .album-title { font-size: 16px; font-weight: 700; margin-bottom: 6px; word-break: break-word; padding-right: 60px; }
.album-card .album-meta { font-size: 12px; color: #6b7280; margin-top: 4px; }
.card-delete { position: absolute; top: 10px; right: 10px; background: #fee2e2; border: none; color: #dc2626; border-radius: 8px; padding: 4px 8px; font-size: 11px; cursor: pointer; opacity: 0; transition: 0.15s; }
.album-card:hover .card-delete { opacity: 1; }
.empty-state { text-align: center; padding: 40px 20px; color: #9ca3af; font-size: 14px; }

.topbar { background: #fff; padding: 10px 14px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #e5e7eb; gap: 8px; }
.album-info { display: flex; align-items: center; gap: 8px; overflow: hidden; flex: 1; min-width: 0; }
.album-info strong { font-size: 15px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.top-actions { display: flex; gap: 8px; align-items: center; flex-shrink: 0; }
.icon-btn { background: #f3f4f6; border: none; border-radius: 10px; padding: 7px 10px; font-size: 15px; cursor: pointer; }
.user-tag { background: #fce7f3; color: #db2777; padding: 6px 10px; border-radius: 8px; font-size: 12px; font-weight: 600; cursor: pointer; max-width: 160px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.page-bar { display: flex; justify-content: center; align-items: center; gap: 10px; padding: 6px; background: #f9fafb; font-size: 13px; border-bottom: 1px solid #e5e7eb; }
.canvas-wrapper { flex: 1; display: flex; justify-content: center; align-items: center; padding: 10px; overflow: hidden; touch-action: none; }
.canvas-container { box-shadow: 0 8px 24px rgba(0,0,0,0.12); background: #fff; border-radius: 4px; }
.sticker-drawer { background: #fff; padding: 10px; display: flex; flex-wrap: wrap; justify-content: center; gap: 10px; border-top: 1px solid #e5e7eb; font-size: 26px; }
.sticker-drawer span { cursor: pointer; user-select: none; transition: transform 0.1s; }
.sticker-drawer span:active { transform: scale(1.25); }
.toolbar { background: #fff; display: grid; grid-template-columns: repeat(5, 1fr); padding: 8px 4px; border-top: 1px solid #e5e7eb; }
.tool-btn { background: none; border: none; display: flex; flex-direction: column; align-items: center; gap: 3px; font-size: 20px; color: #374151; cursor: pointer; }
.tool-btn span { font-size: 11px; font-weight: 500; }
.tool-btn.danger { color: #ef4444; }
.tool-btn.accent { color: #4f46e5; }

.modal { position: fixed; inset: 0; background: rgba(0,0,0,0.5); display: flex; justify-content: center; align-items: center; padding: 20px; z-index: 50; }
.modal-card { background: #fff; border-radius: 20px; padding: 24px; width: 100%; max-width: 420px; max-height: 80vh; overflow-y: auto; }
.modal-card h2 { font-size: 20px; margin-bottom: 16px; }
.member-row { display: flex; justify-content: space-between; align-items: center; padding: 10px 12px; background: #f9fafb; border-radius: 10px; margin-bottom: 8px; gap: 8px; }
.member-info { font-size: 14px; word-break: break-all; }
.member-info small { color: #9ca3af; font-size: 11px; }
.invite-row { display: flex; gap: 8px; margin: 16px 0 8px; }
.invite-row input { flex: 1; }
.hint { font-size: 12px; color: #9ca3af; margin-bottom: 16px; }

.toast { position: fixed; top: 64px; left: 50%; transform: translateX(-50%); background: rgba(17,24,39,0.9); color: #fff; padding: 8px 16px; border-radius: 20px; font-size: 13px; z-index: 100; white-space: nowrap; max-width: 90vw; overflow: hidden; text-overflow: ellipsis; }
""",

"static/editor.js": """let authToken = localStorage.getItem("token") || null;
let currentUser = null;
let canvas;
let currentAlbum = null;
let pages = [{ objects: [] }];
let currentPage = 0;
let autosaveTimer = null;
const BASE_W = 420;
const BASE_H = 594;

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 2500);
}

function escapeHtml(s) {
  return String(s).replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
}

async function apiFetch(url, opts) {
  opts = opts || {};
  const headers = Object.assign({}, opts.headers || {});
  if (authToken) headers["Authorization"] = "Bearer " + authToken;
  const res = await fetch(url, Object.assign({}, opts, { headers }));
  if (res.status === 401) {
    doLogout();
    throw new Error("unauthorized");
  }
  return res;
}

function showScreen(name) {
  ["auth", "dashboard", "editor"].forEach(function(s) {
    const el = document.getElementById(s + "-screen");
    if (el) el.classList.toggle("hidden", s !== name);
  });
}

function doLogout() {
  authToken = null;
  currentUser = null;
  localStorage.removeItem("token");
  showScreen("auth");
}

document.querySelectorAll(".tab").forEach(function(t) {
  t.onclick = function() {
    document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
    t.classList.add("active");
    const which = t.dataset.tab;
    document.getElementById("login-form").classList.toggle("hidden", which !== "login");
    document.getElementById("register-form").classList.toggle("hidden", which !== "register");
  };
});

document.getElementById("login-btn").onclick = async function() {
  const username = document.getElementById("login-username").value.trim();
  const password = document.getElementById("login-password").value;
  if (!username || !password) return showToast("Заполните оба поля");
  const res = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: username, password: password }),
  });
  if (res.status === 429) return showToast("Слишком много попыток, подождите");
  if (!res.ok) return showToast("Неверный логин или пароль");
  const data = await res.json();
  authToken = data.token;
  localStorage.setItem("token", authToken);
  currentUser = { id: data.id, username: data.username };
  await openDashboard();
};

document.getElementById("register-btn").onclick = async function() {
  const username = document.getElementById("register-username").value.trim();
  const p1 = document.getElementById("register-password").value;
  const p2 = document.getElementById("register-password2").value;
  if (p1.length < 6) return showToast("Пароль минимум 6 символов");
  if (p1 !== p2) return showToast("Пароли не совпадают");
  const res = await fetch("/api/auth/register", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: username, password: p1 }),
  });
  if (res.status === 429) return showToast("Слишком много попыток");
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return showToast(err.detail || "Не удалось зарегистрироваться");
  }
  const data = await res.json();
  authToken = data.token;
  localStorage.setItem("token", authToken);
  currentUser = { id: data.id, username: data.username };
  await openDashboard();
  showToast("Добро пожаловать, " + data.username + "!");
};

document.getElementById("logout-btn").onclick = function() {
  if (confirm("Выйти из аккаунта?")) doLogout();
};

async function openDashboard() {
  showScreen("dashboard");
  const userEl = document.getElementById("user-display");
  userEl.textContent = currentUser.username + " · " + currentUser.id;
  userEl.onclick = function() {
    navigator.clipboard.writeText(currentUser.id).then(
      () => showToast("ID скопирован: " + currentUser.id),
      () => showToast("Ваш ID: " + currentUser.id)
    );
  };
  await loadDashboard();
}

async function loadDashboard() {
  const res = await apiFetch("/api/albums");
  const albums = await res.json();
  const grid = document.getElementById("albums-grid");
  grid.innerHTML = "";
  const empty = document.getElementById("albums-empty");
  if (!albums.length) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  for (const a of albums) {
    const card = document.createElement("div");
    card.className = "album-card";
    const isOwner = a.owner_id === currentUser.id;
    card.innerHTML =
      '<div class="album-title">' + escapeHtml(a.title) + '</div>' +
      '<div class="album-meta">' + (isOwner ? "👑 Ваш альбом" : "👥 От " + escapeHtml(a.owner_username)) + '</div>' +
      '<div class="album-meta">👥 ' + a.member_count + ' · ' + new Date(a.updated_at).toLocaleDateString("ru") + '</div>' +
      (isOwner ? '<button class="card-delete">Удалить</button>' : "");
    card.onclick = function(e) {
      if (e.target.classList.contains("card-delete")) return;
      openEditor(a.id);
    };
    const delBtn = card.querySelector(".card-delete");
    if (delBtn) {
      delBtn.onclick = async function(e) {
        e.stopPropagation();
        if (!confirm("Удалить альбом «" + a.title + "»? Это навсегда.")) return;
        const r = await apiFetch("/api/albums/" + a.id, { method: "DELETE" });
        if (r.ok) { showToast("Альбом удалён"); loadDashboard(); }
        else showToast("Не удалось удалить");
      };
    }
    grid.appendChild(card);
  }
}

document.getElementById("create-album-btn").onclick = async function() {
  const titleInput = document.getElementById("new-album-title");
  const title = titleInput.value.trim() || "Новый альбом";
  const res = await apiFetch("/api/albums", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: title }),
  });
  if (!res.ok) return showToast("Не удалось создать");
  const album = await res.json();
  titleInput.value = "";
  await openEditor(album.id);
};

async function openEditor(albumId) {
  const res = await apiFetch("/api/albums/" + albumId);
  if (!res.ok) return showToast("Альбом не найден");
  currentAlbum = await res.json();
  pages = JSON.parse(currentAlbum.pages_json || '[{"objects":[]}]');
  if (!pages.length) pages = [{ objects: [] }];
  currentPage = 0;
  document.getElementById("display-title").textContent = currentAlbum.title;
  showScreen("editor");
  if (!canvas) initCanvas();
  else handleResize();
  loadPage(0);
}

document.getElementById("back-btn").onclick = async function() {
  clearTimeout(autosaveTimer);
  await persist();
  showScreen("dashboard");
  await loadDashboard();
};

document.getElementById("save-btn").onclick = async function() {
  const ok = await persist();
  if (ok) showToast("Сохранено ✓");
};

document.getElementById("sync-btn").onclick = async function() {
  const res = await apiFetch("/api/albums/" + currentAlbum.id);
  if (!res.ok) { showToast("Нет доступа к альбому"); return; }
  const data = await res.json();
  pages = JSON.parse(data.pages_json);
  if (currentPage >= pages.length) currentPage = pages.length - 1;
  loadPage(currentPage);
  showToast("Обновлено ✓");
};

function fitScale() {
  const wrapper = document.querySelector(".canvas-wrapper");
  const maxW = wrapper.clientWidth - 20;
  const maxH = wrapper.clientHeight - 20;
  return Math.min(maxW / BASE_W, maxH / BASE_H, 1.3);
}

function initCanvas() {
  const scale = fitScale();
  canvas = new fabric.Canvas("album-canvas", {
    width: Math.round(BASE_W * scale),
    height: Math.round(BASE_H * scale),
    backgroundColor: "#ffffff",
    preserveObjectStacking: true,
  });
  canvas.setZoom(scale);
  ["object:modified", "object:added", "object:removed"].forEach(function(ev) {
    canvas.on(ev, scheduleAutosave);
  });
  window.addEventListener("resize", handleResize);
}

function handleResize() {
  if (!canvas) return;
  const scale = fitScale();
  canvas.setDimensions({
    width: Math.round(BASE_W * scale),
    height: Math.round(BASE_H * scale),
  });
  canvas.setZoom(scale);
  canvas.calcOffset();
  canvas.renderAll();
}

function snapshotCurrentPage() {
  if (!canvas) return;
  pages[currentPage] = canvas.toJSON();
}

function loadPage(index) {
  currentPage = index;
  document.getElementById("page-indicator").textContent =
    "Страница " + (currentPage + 1) + " / " + pages.length;
  canvas.clear();
  canvas.backgroundColor = "#ffffff";
  canvas.loadFromJSON(pages[currentPage], function() { canvas.renderAll(); });
}

async function persist() {
  if (!currentAlbum || !authToken) return false;
  snapshotCurrentPage();
  try {
    const res = await apiFetch("/api/albums/" + currentAlbum.id, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pages_json: JSON.stringify(pages) }),
    });
    return res.ok;
  } catch (e) { return false; }
}

function scheduleAutosave() {
  clearTimeout(autosaveTimer);
  autosaveTimer = setTimeout(async function() {
    const ok = await persist();
    if (ok) showToast("Автосохранение ✓");
  }, 1200);
}

document.getElementById("prev-page").onclick = function() {
  if (currentPage > 0) { snapshotCurrentPage(); loadPage(currentPage - 1); }
};
document.getElementById("next-page").onclick = function() {
  if (currentPage < pages.length - 1) { snapshotCurrentPage(); loadPage(currentPage + 1); }
};
document.getElementById("add-page").onclick = function() {
  snapshotCurrentPage();
  pages.push({ objects: [] });
  loadPage(pages.length - 1);
  showToast("Добавлен лист");
  scheduleAutosave();
};

document.getElementById("photo-upload").onchange = async function(e) {
  const file = e.target.files[0];
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) {
    showToast("Файл больше 10 МБ");
    e.target.value = "";
    return;
  }
  showToast("Загрузка...");
  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await apiFetch("/api/upload", { method: "POST", body: fd });
    if (!res.ok) { showToast("Ошибка загрузки"); return; }
    const data = await res.json();
    fabric.Image.fromURL(data.url, function(img) {
      img.scaleToWidth(220);
      img.set({ left: 90, top: 120, cornerColor: "#ec4899", cornerSize: 12, transparentCorners: false });
      canvas.add(img);
      canvas.setActiveObject(img);
    });
  } catch (err) {}
  e.target.value = "";
};

document.getElementById("add-text-btn").onclick = function() {
  const text = new fabric.IText("Наша подпись ✨", {
    left: 100, top: 250, fontSize: 24, fill: "#1f2937", fontFamily: "sans-serif",
    cornerColor: "#ec4899", cornerSize: 12,
  });
  canvas.add(text);
  canvas.setActiveObject(text);
};

const drawer = document.getElementById("sticker-drawer");
document.getElementById("toggle-stickers-btn").onclick = function() { drawer.classList.toggle("hidden"); };
drawer.querySelectorAll("span").forEach(function(el) {
  el.onclick = function() {
    const sticker = new fabric.Text(el.textContent, {
      left: 160, top: 200, fontSize: 64,
      cornerColor: "#ec4899", cornerSize: 12,
    });
    canvas.add(sticker);
    canvas.setActiveObject(sticker);
    drawer.classList.add("hidden");
  };
});

document.getElementById("delete-obj-btn").onclick = function() {
  const active = canvas.getActiveObject();
  if (active) canvas.remove(active);
  else showToast("Выберите объект");
};

document.getElementById("export-pdf-btn").onclick = async function() {
  showToast("Собираем PDF...");
  snapshotCurrentPage();
  const savedPage = currentPage;
  const jsPDF = window.jspdf.jsPDF;
  const pdf = new jsPDF({ orientation: "portrait", unit: "mm", format: "a4" });
  for (let i = 0; i < pages.length; i++) {
    await new Promise(function(resolve) {
      canvas.clear();
      canvas.backgroundColor = "#ffffff";
      canvas.loadFromJSON(pages[i], function() {
        canvas.renderAll();
        const multiplier = Math.max(1, 2000 / canvas.getWidth());
        const imgData = canvas.toDataURL({ format: "jpeg", quality: 0.95, multiplier: multiplier });
        if (i > 0) pdf.addPage();
        pdf.addImage(imgData, "JPEG", 0, 0, 210, 297);
        resolve();
      });
    });
  }
  loadPage(savedPage);
  pdf.save("album_" + currentAlbum.id + ".pdf");
  showToast("PDF готов!");
};

const inviteModal = document.getElementById("invite-modal");

document.getElementById("members-btn").onclick = async function() {
  inviteModal.classList.remove("hidden");
  await renderMembers();
};

document.getElementById("close-invite").onclick = function() { inviteModal.classList.add("hidden"); };

async function renderMembers() {
  const res = await apiFetch("/api/albums/" + currentAlbum.id + "/members");
  if (!res.ok) return;
  const data = await res.json();
  const list = document.getElementById("members-list");
  list.innerHTML = "";
  for (const m of data.members) {
    const isOwner = m.user_id === data.owner_id;
    const isMe = m.user_id === currentUser.id;
    const row = document.createElement("div");
    row.className = "member-row";
    row.innerHTML = '<div class="member-info">' + (isOwner ? "👑" : "👤") + " " +
      escapeHtml(m.username) + ' <small>(' + m.user_id + ')' + (isMe ? " — вы" : "") + '</small></div>';
    if (!isOwner && (data.owner_id === currentUser.id || isMe)) {
      const btn = document.createElement("button");
      btn.className = "btn tiny danger";
      btn.textContent = isMe ? "Выйти" : "Удалить";
      btn.onclick = async function() {
        if (!confirm(isMe ? "Выйти из альбома?" : "Удалить участника?")) return;
        const r = await apiFetch("/api/albums/" + currentAlbum.id + "/members/" + m.user_id, { method: "DELETE" });
        if (r.ok) {
          if (isMe) {
            inviteModal.classList.add("hidden");
            showScreen("dashboard");
            await loadDashboard();
            showToast("Вы вышли из альбома");
          } else {
            await renderMembers();
            showToast("Участник удалён");
          }
        } else showToast("Не удалось");
      };
      row.appendChild(btn);
    }
    list.appendChild(row);
  }
}

document.getElementById("invite-btn").onclick = async function() {
  const input = document.getElementById("invite-input");
  const q = input.value.trim();
  if (!q) return;
  const res = await apiFetch("/api/albums/" + currentAlbum.id + "/members", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: q }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return showToast(err.detail || "Не удалось пригласить");
  }
  const data = await res.json();
  input.value = "";
  showToast("Приглашён " + data.user.username + "!");
  await renderMembers();
};

window.addEventListener("DOMContentLoaded", async function() {
  document.getElementById("login-username").focus();
  if (authToken) {
    try {
      const res = await apiFetch("/api/auth/me");
      if (res.ok) {
        currentUser = await res.json();
        await openDashboard();
        return;
      }
    } catch (e) {}
  }
  showScreen("auth");
});
""",

".env.example": """SECRET_KEY=change-me-to-a-long-random-string
TOKEN_TTL_HOURS=168
DATABASE_PATH=album.db
""",

".gitignore": """__pycache__/
*.pyc
.env
album.db
album.db.old
static/uploads/*
!static/uploads/.gitkeep
""",

"README.md": """# 📸 Парный Альбом (мультипользовательский)

Совместные фото-альбомы с друзьями. Регистрация, создание альбомов,
приглашение друзей по нику или ID.

## Запуск

```bash
pip install -r requirements.txt
export SECRET_KEY=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
uvicorn app:app --host 0.0.0.0 --port 8000"""}

os.makedirs(os.path.join("static", "uploads"), exist_ok=True)
open(os.path.join("static", "uploads", ".gitkeep"), "w").close()

for path, content in files.items():
	parent = os.path.dirname(path) or "."
	os.makedirs(parent, exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(content)

	print("=" * 60)
	print("Готово! Создано файлов: " + 	str(len(files)))
	print("=" * 60)
	print("Дальше:")
print(" 1) pip install -r requirements.txt")
print(" 2) set SECRET_KEY=... (или export на Linux/Mac)")
print(" 3) uvicorn app:app --host 0.0.0.0 --port 8000")
print(" 4) Откройте http://localhost:8000")