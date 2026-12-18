"""
One-time bootstrap script. Run this ONCE to create the very first User B
account -- after that, User B can invite everyone else (including any
source-account owners) through the normal /auth/invite + /auth/signup flow.

Usage:
    python -m app.scripts.seed_user_b
"""

import getpass

from app.core.database import Base, engine, SessionLocal
from app.core.security import hash_password
from app.models.user import User, UserRole


def main():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()

    existing = db.query(User).filter(User.role == UserRole.USER_B).first()
    if existing:
        print(f"A User B account already exists: {existing.email}. Nothing to do.")
        return

    email = input("Enter your (User B) email: ").strip()
    password = getpass.getpass("Enter a password: ")

    user = User(email=email, hashed_password=hash_password(password), role=UserRole.USER_B)
    db.add(user)
    db.commit()

    print(f"Created User B account for {email}. You can now log in via /auth/login.")


if __name__ == "__main__":
    main()
