"""WSGI entry points for production servers.

    gunicorn easyshare.wsgi:app           # trusted application origin
    gunicorn easyshare.wsgi:content_app   # isolated content origin

Each is created lazily so one process never loads both.
"""


def __getattr__(name: str):
    if name == "app":
        from . import create_app

        return create_app()
    if name == "content_app":
        from .content import create_content_app

        return create_content_app()
    raise AttributeError(name)
