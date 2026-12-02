import os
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
