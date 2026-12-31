import hmac
import os
import secrets
from pathlib import Path

from flask import Flask, abort, request, session
from .extensions import db


def default_data_dir() -> Path:
    override = os.environ.get("YGGDRASIL_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return base / "Yggdrasil"


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    data_dir = Path((test_config or {}).get("DATA_DIR", default_data_dir())).expanduser().resolve()
    app.config.from_mapping(
        SECRET_KEY=secrets.token_hex(32),
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{(data_dir / 'yggdrasil.sqlite3').as_posix()}",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        DATA_DIR=data_dir,
        MAX_CONTENT_LENGTH=1024 * 1024 * 1024,
        TESTING=False,
    )
    if test_config:
        app.config.update(test_config)
    app.config["DATA_DIR"] = Path(app.config["DATA_DIR"]).expanduser().resolve()
    if "SQLALCHEMY_DATABASE_URI" not in (test_config or {}):
        app.config["SQLALCHEMY_DATABASE_URI"] = (
            f"sqlite:///{(app.config['DATA_DIR'] / 'yggdrasil.sqlite3').as_posix()}"
        )
    app.config["MEDIA_DIR"] = app.config["DATA_DIR"] / "media"
    app.config["TEMP_DIR"] = app.config["DATA_DIR"] / "tmp"
    app.config["DATA_DIR"].mkdir(parents=True, exist_ok=True)
    app.config["MEDIA_DIR"].mkdir(parents=True, exist_ok=True)
    app.config["TEMP_DIR"].mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    from . import models  # noqa: F401
    from .migrations import upgrade_schema
    from .routes import bp

    app.register_blueprint(bp)

    with app.app_context():
        upgrade_schema()

    @app.before_request
    def enforce_local_access_and_csrf():
        hostname = request.host.split(":", 1)[0].strip("[]").lower()
        if hostname not in {"127.0.0.1", "localhost", "::1"}:
            abort(403)
        if "_csrf_token" not in session:
            session["_csrf_token"] = secrets.token_urlsafe(32)
        if request.method == "POST" and not app.testing:
            supplied = request.form.get("_csrf_token", "")
            expected = session.get("_csrf_token", "")
            if not supplied or not hmac.compare_digest(supplied, expected):
                abort(400, "The form expired. Reload the page and try again.")

    @app.context_processor
    def inject_csrf_token():
        return {"csrf_token": lambda: session.get("_csrf_token", "")}

    @app.after_request
    def set_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            "script-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        return response

    return app
