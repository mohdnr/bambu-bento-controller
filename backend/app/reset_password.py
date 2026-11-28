"""Forgotten admin password: `docker compose exec filtration python -m app.reset_password`.

Removes the admin password and all sessions. The next visit to the UI asks for a new password.
Device settings and history are kept.
"""

from .config import load_config
from .db import DB


def main() -> None:
    db = DB(load_config().data_dir / "filtration.db")
    db.x("DELETE FROM admin")
    db.delete_all_sessions()
    db.close()
    print("Admin password removed. Open the web UI now to set a new one.")


if __name__ == "__main__":
    main()
