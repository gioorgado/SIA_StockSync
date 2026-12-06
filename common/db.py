"""One SQLite database per app. Each app lists the tables it owns."""
import os

from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine


class Database:
    def __init__(self, path: str, tables: list):
        self.path = path
        self.tables = [t.__table__ for t in tables]
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self.engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})

    def create_tables(self):
        SQLModel.metadata.create_all(self.engine, tables=self.tables)

    def reset(self):
        """Drop and recreate this app's tables (used by tests)."""
        SQLModel.metadata.drop_all(self.engine, tables=self.tables)
        self.create_tables()

    def session(self) -> Session:
        return Session(self.engine)

    def ok(self) -> bool:
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False
