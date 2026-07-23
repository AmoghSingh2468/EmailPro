#!/usr/bin/env python3
"""
Operational entry points.

    python manage.py serve      run the web app with an in-process worker
    python manage.py worker     run only the background worker
    python manage.py drain      process every pending job once and exit
    python manage.py migrate    apply database migrations
    python manage.py demo       seed a demo account with sample contacts

`serve` is convenient for development and for a single-container deploy.
Run `worker` as its own process when the web tier is scaled beyond one
replica, so jobs are not tied to a web worker's lifetime.
"""

import sys
import time


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "serve"

    import db

    db.migrate()

    if command == "migrate":
        print("Migrations applied.")
        return

    if command == "serve":
        import app as application
        import worker

        worker.start()
        application.app.run(host="0.0.0.0", port=5000, threaded=True)
        return

    if command == "worker":
        import worker

        worker.start()
        print("Worker running. Ctrl-C to stop.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            worker.stop()
        return

    if command == "drain":
        import worker

        print(f"Processed {worker.drain()} job(s).")
        return

    if command == "demo":
        import csv

        import store
        import worker

        username = "demo"
        if store.username_taken(username):
            print("The demo account already exists.")
            return
        user_id = store.create_user(username, "demo-password")
        with open("sample_contacts.csv", newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                if "@" in (row.get("email") or ""):
                    store.upsert_contact(
                        user_id, row["email"],
                        first_name=row.get("first_name", ""),
                        last_name=row.get("last_name", ""),
                        company=row.get("company", ""),
                    )
        store.create_job(user_id, None, "verify")
        store.create_job(user_id, None, "enrich")
        worker.drain()
        print("Demo account ready — sign in as demo / demo-password.")
        return

    print(__doc__)
    sys.exit(1)


if __name__ == "__main__":
    main()
