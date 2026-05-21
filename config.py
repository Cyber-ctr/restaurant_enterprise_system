import os


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "change-me-in-production")
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL", "sqlite:///restaurant.db")
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Working-hours access control
    WORK_START_HOUR = int(os.getenv("WORK_START_HOUR", "6"))
    WORK_END_HOUR = int(os.getenv("WORK_END_HOUR", "22"))  # exclusive
