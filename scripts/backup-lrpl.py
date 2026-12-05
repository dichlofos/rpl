#!/usr/bin/env python3
"""Back up the local LRPL SQLite database while LRPL is running."""

import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


def main():
    home = Path.home()
    state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state")
    source = state / "lrpl/lrpl.sqlite3"
    directory = home / "work/backups/rpl"
    timestamp = datetime.now().astimezone().strftime("%Y-%m-%d_%H-%M-%S_%f%z")
    destination = directory / f"lrpl-{timestamp}.sqlite3"

    with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as original:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(prefix=".lrpl-", dir=directory, delete=False) as temporary:
            partial = Path(temporary.name)
        try:
            with closing(sqlite3.connect(partial)) as snapshot:
                original.backup(snapshot)
                snapshot.execute("PRAGMA journal_mode=DELETE")
                if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise RuntimeError("Проверка резервной копии SQLite не прошла")
            os.link(partial, destination)
        finally:
            partial.unlink()
    print(destination)


if __name__ == "__main__":
    main()
