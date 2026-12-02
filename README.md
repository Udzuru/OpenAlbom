# 📸 Парный Альбом (мультипользовательский)

Совместные фото-альбомы с друзьями. Регистрация, создание альбомов,
приглашение друзей по нику или ID.

## Запуск

```bash
pip install -r requirements.txt
export SECRET_KEY=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
uvicorn app:app --host 0.0.0.0 --port 8000