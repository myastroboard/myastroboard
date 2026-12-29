"""How the web server takes requests in, before the application sees them.

Loaded by gunicorn (``worker_class`` in ``gunicorn.conf.py``) before the application, whose
modules are not importable yet: this package only imports itself, gunicorn and the standard
library.
"""
