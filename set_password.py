"""
Make the hash for DASHBOARD_PASSWORD_HASH. The password itself is never saved or shown.

Run: python set_password.py
"""

from getpass import getpass

from argon2 import PasswordHasher

MIN_LENGTH = 14

password = getpass("New admin password (nothing shows while you type): ")
if len(password) < MIN_LENGTH:
    raise SystemExit(f"Use at least {MIN_LENGTH} characters. A few random words work well.")
if getpass("Type it again: ") != password:
    raise SystemExit("The two passwords don't match.")

print("\nSet DASHBOARD_PASSWORD_HASH to this whole line, in .env and in Vercel:\n")
print(PasswordHasher().hash(password))
