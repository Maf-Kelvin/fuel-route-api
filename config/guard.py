"""Refuse to run tests or trial migrations against any database but db_test."""

TEST_DATABASE_HOST = "db_test"


def ensure_test_database(database: dict) -> None:
    """Raise unless the database settings point at the scratch test service."""
    host = database.get("HOST")
    if host != TEST_DATABASE_HOST:
        raise RuntimeError(
            f"Test settings require database host '{TEST_DATABASE_HOST}', got '{host}'."
        )
