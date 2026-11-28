from __future__ import annotations

import argparse
import getpass
import sys

import db


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Promote an existing user to admin or interactively create a new admin."
    )
    parser.add_argument("--promote-email", help="Existing registered user email to promote to admin.")
    args = parser.parse_args()

    db.init_db()

    if args.promote_email:
        user = db.get_user_by_email(args.promote_email)
        if user is None:
            print(f"No user found with email: {args.promote_email}")
            return 1
        updated = db.set_user_role(user["id"], "admin")
        print(f"Promoted {updated['full_name']} ({updated['email']}) to role=admin.")
        return 0

    print("Create a new Admin account (no hardcoded credentials):")
    full_name = input("Full Name: ").strip()
    email = input("Email Address: ").strip()
    phone = input("Mobile Number (10+ digits): ").strip()
    password = getpass.getpass("Password (min 8 chars, letters + numbers): ")
    confirm = getpass.getpass("Confirm Password: ")

    if password != confirm:
        print("Error: Passwords do not match.")
        return 1
    if len(password) < 8 or not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        print("Error: Password must be at least 8 characters and include letters and numbers.")
        return 1

    try:
        user = db.create_user(
            full_name=full_name,
            email=email,
            password=password,
            phone=phone,
            role="admin",
        )
    except db.DatabaseError as exc:
        print(f"Error: {exc}")
        return 1

    print(f"Created admin user ID {user['id']}: {user['full_name']} ({user['email']}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
