"""Local-only startup diagnostics: no locals, headers, or request payloads."""
import json
import logging
import re
import threading
import traceback

_state = threading.local()


class StartupDiagnostics:
    def __init__(self):
        self.stage = "startup/config"
        self.secrets = []
        self.sink = None
        self.recorded = False
        _state.current = self

    def protect(self, values):
        self.secrets.extend(str(v) for v in values if v)

    def clean(self, text):
        text = str(text)
        for secret in sorted(set(self.secrets), key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
        # Never retain an Authorization header, including a separate Bearer token.
        text = re.sub(r"(?im)(authorization\s*[:=]\s*)[^\r\n]+", r"\1[REDACTED]", text)
        # Defense for errors that quote a header or URL parameter before env is read.
        return re.sub(r"(?i)((?:authorization|xi-api-key|api[_-]?key|token|password)\s*[:=]\s*)([^\s,;]+)",
                      r"\1[REDACTED]", text)

    def mark(self, stage):
        self.stage = stage
        record = {"startup_stage": stage, "thread_name": threading.current_thread().name}
        if self.sink:
            self.sink("startup", **record)
        else:
            logging.info("Startup %s", json.dumps(record))

    def failure(self, exc):
        record = {"startup_stage": self.stage, "exception_type": type(exc).__name__,
                  "message": self.clean(str(exc)), "exception_repr": self.clean(repr(exc)),
                  "traceback": self.clean("".join(traceback.TracebackException.from_exception(
                      exc, capture_locals=False).format())),
                  "thread_name": threading.current_thread().name}
        if isinstance(exc, OSError):
            record.update(errno=exc.errno, strerror=self.clean(exc.strerror) if exc.strerror else None,
                          filename=self.clean(exc.filename) if exc.filename is not None else None,
                          filename2=self.clean(exc.filename2) if exc.filename2 is not None else None)
        if self.sink:
            self.sink("startup_exception", **record)
        else:
            logging.error("Startup exception %s", json.dumps(record, ensure_ascii=False))
        self.recorded = True
        return record


def thread_failure(exc):
    diagnostic = getattr(_state, "current", None) or StartupDiagnostics()
    if not diagnostic.recorded:
        diagnostic.failure(exc)
    logging.error("Session stopped: type=%s stage=%s; see local startup diagnostics",
                  type(exc).__name__, diagnostic.stage)
    return diagnostic.stage
