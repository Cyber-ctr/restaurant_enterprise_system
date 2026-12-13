import os


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "change-me-in-production")
    _db_url = os.getenv("DATABASE_URL", "sqlite:///restaurant.db")
    # Force the psycopg2 driver (SQLAlchemy 2.1 would default to psycopg3)
    for _prefix in ("postgres://", "postgresql://"):
        if _db_url.startswith(_prefix):
            _db_url = "postgresql+psycopg2://" + _db_url[len(_prefix):]
            break
    SQLALCHEMY_DATABASE_URI = _db_url
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Working-hours access control
    WORK_START_HOUR = int(os.getenv("WORK_START_HOUR", "6"))
    WORK_END_HOUR = int(os.getenv("WORK_END_HOUR", "22"))  # exclusive
