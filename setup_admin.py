"""Membuat atau memperbarui kredensial admin lokal.

Kata sandi tidak ditampilkan di terminal dan disimpan sebagai hash Argon2
pada berkas .env.local di direktori yang sama dengan skrip ini.
"""
from getpass import getpass
from pathlib import Path
import re
import sys

from argon2 import PasswordHasher
from dotenv import set_key


def main() -> None:
    if not sys.stdin.isatty():
        raise SystemExit("Skrip ini harus dijalankan dari terminal interaktif.")

    username = input("Username admin [admin]: ").strip() or "admin"
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", username):
        raise SystemExit(
            "Username tidak valid. Gunakan 1–64 karakter: huruf, angka, "
            "titik, garis bawah, atau tanda hubung."
        )

    password = getpass("Kata sandi baru (min. 15 karakter): ")
    if not 15 <= len(password) <= 256 or not password.strip():
        raise SystemExit(
            "Kata sandi harus 15–256 karakter dan tidak boleh hanya berisi spasi."
        )
    if password != getpass("Konfirmasi kata sandi: "):
        raise SystemExit("Konfirmasi kata sandi tidak cocok.")

    target = Path(__file__).with_name(".env.local")
    target.touch(mode=0o600, exist_ok=True)
    set_key(target, "ADMIN_PASSWORD_HASH", PasswordHasher().hash(password))
    set_key(target, "ADMIN_USERNAME", username)

    print("Kredensial admin diperbarui di .env.local.")
    print("Restart layanan backend agar perubahan berlaku.")


if __name__ == "__main__":
    main()