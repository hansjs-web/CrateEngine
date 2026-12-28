import sqlite3


def connect(db_path: str) -> sqlite3.Connection:
    """
    Open the taste database. Rule for callers: gather everything slow (internet lookups, audio analysis,
    file parsing) first and only then write, because one unfinished write blocks every other save.
    """
    return sqlite3.connect(db_path, timeout=30)
