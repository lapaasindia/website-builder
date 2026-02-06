import os


APP_NAME = "Solopages"


def _default_db_path() -> str:
    here = os.path.abspath(os.path.dirname(__file__))
    repo_root = os.path.abspath(os.path.join(here, os.pardir))
    return os.path.join(repo_root, "data", "app.db")


DB_PATH = os.environ.get("DB_PATH", _default_db_path())
SECRET_KEY = os.environ.get("APP_SECRET", "dev-insecure-secret-change-me")
SESSION_TTL_SECONDS = int(os.environ.get("SESSION_TTL_SECONDS", "1209600"))  # 14 days
OTP_TTL_SECONDS = int(os.environ.get("OTP_TTL_SECONDS", "600"))  # 10 minutes

