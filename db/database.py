import utils.config.config as config
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base
from sqlalchemy.orm import sessionmaker


Base = declarative_base()

def create_postgres_engine(connection_string: str | None = None):
    if connection_string is None:
        connection_string = config.settings.pg_database_url

    if not connection_string:
        raise ValueError("PG_DATABASE_URL environment variable is not set.")

    return create_engine(connection_string)

Base = declarative_base()

engine = create_postgres_engine()

Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    if Session is None:
        raise ValueError("Database not configured.")
    db = Session()
    try:
        yield db
    finally:
        db.close()
