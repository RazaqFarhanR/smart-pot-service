"""Konfigurasi logging aplikasi yang seragam dan aman untuk produksi."""
import logging
import sys

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


def configure_logging(level: str = "INFO") -> None:
    resolved = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(resolved)
    if not any(getattr(h, "_smart_pot_handler", False) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT))
        handler._smart_pot_handler = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    for noisy in ("paho", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(max(resolved, logging.WARNING))
