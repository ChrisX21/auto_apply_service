from app.crypto import decrypt, encrypt
from app.db import Account, session_scope, utcnow


def save_account(source: str, username: str, password: str) -> None:
    with session_scope() as s:
        acc = s.get(Account, source)
        if acc is None:
            acc = Account(source=source, username=username, password_enc=encrypt(password))
            s.add(acc)
        else:
            acc.username = username
            if password:  # empty password field on the form = keep the existing one
                acc.password_enc = encrypt(password)
        acc.status = "saved, not yet tested"


def delete_account(source: str) -> None:
    with session_scope() as s:
        acc = s.get(Account, source)
        if acc:
            s.delete(acc)


def get_credentials(source: str) -> tuple[str, str] | None:
    with session_scope() as s:
        acc = s.get(Account, source)
        if acc is None:
            return None
        return acc.username, decrypt(acc.password_enc)


def mark_status(source: str, status: str, logged_in: bool = False) -> None:
    with session_scope() as s:
        acc = s.get(Account, source)
        if acc:
            acc.status = status[:200]
            if logged_in:
                acc.last_login = utcnow()
