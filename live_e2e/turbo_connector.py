"""Explicit-connect Turbo WebSocket driver."""
from __future__ import annotations

import asyncio
import logging
import math
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, parse_qs

import httpx
from .elevenlabs_route import socks_proxy
from .language import valid_tts_code
from websockets.asyncio.client import connect as _connect
from websockets.exceptions import ConnectionClosed, ConnectionClosedOK

from .prosody import TURBO_MODEL
from .turbo_ws import TurboError, ReleasedCloseTimeout, provider_status_error, safe_exception_class


FAST_OPEN_S = 1.5
FAST_SKIP_REASONS = frozenset({'fast_skip_open_timeout', 'fast_skip_cleanup_capacity'})
_OPEN_SLOTS = threading.BoundedSemaphore(4)
_CLEANUP_LOCK = threading.Lock()
_PENDING_CLEANUPS = 0


class FastOpen:
    """Bound opening attempts plus their detached cleanup across all sessions."""

    def __init__(self, diagnostics, emit_cleanup):
        self.diag = diagnostics
        self.emit_cleanup = emit_cleanup
        self.transferred = False

    def __enter__(self):
        if not _OPEN_SLOTS.acquire(blocking=False):
            with _CLEANUP_LOCK:
                self.diag.update(fast_skip_reason='fast_skip_cleanup_capacity',
                                 open_elapsed_s=0., pending_cleanup_count=_PENDING_CLEANUPS)
            raise TurboError('fast_skip_cleanup_capacity')
        return self

    def __exit__(self, *exc):
        if not self.transferred:
            _OPEN_SLOTS.release()

    def defer_close(self, runner, executor):
        global _PENDING_CLEANUPS
        started = time.perf_counter()
        with _CLEANUP_LOCK:
            _PENDING_CLEANUPS += 1
            self.diag['pending_cleanup_count'] = _PENDING_CLEANUPS

        def cleanup():
            global _PENDING_CLEANUPS
            try:
                try:
                    runner.close()
                finally:
                    # Runner can stop waiting for its default executor. The
                    # physical permit must still cover a live DNS thread.
                    executor.shutdown(wait=True)
            except Exception:
                # Release capacity only after the runner is confirmed closed.
                with _CLEANUP_LOCK:
                    pending = _PENDING_CLEANUPS
                self.emit_cleanup(physical_cleanup_s=time.perf_counter()-started,
                                  pending_cleanup_count=pending, status='cleanup_error')
                return
            with _CLEANUP_LOCK:
                _PENDING_CLEANUPS -= 1
                pending = _PENDING_CLEANUPS
            _OPEN_SLOTS.release()
            self.emit_cleanup(physical_cleanup_s=time.perf_counter()-started,
                              pending_cleanup_count=pending, status='CLEANUP_COMPLETE')

        try:
            threading.Thread(target=cleanup, name='turbo-open-cleanup', daemon=True).start()
        except RuntimeError:
            with _CLEANUP_LOCK:
                _PENDING_CLEANUPS -= 1
                self.diag['pending_cleanup_count'] = _PENDING_CLEANUPS
            return False  # Caller still owns the runner and closes it in place.
        self.transferred = True
        return True


class _NoRedirectConnect(_connect):
    # No redirect/reconnect may forward the custom xi-api-key header.
    def process_redirect(self, exc):
        return exc


def _quiet_logger():
    # Library frame/handshake debug can include credentials. Errors surface as codes.
    logger = logging.Logger('sub2voice.turbo.transport')
    logger.disabled = True
    logger.propagate = False
    return logger


def _timeout(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise TurboError('invalid_timeout')
    return value


class _Socket:
    def __init__(self, runner, connection):
        self.runner, self.connection = runner, connection
        self.closed = False

    def _run(self, operation, timeout):
        _timeout(timeout)
        if self.closed:
            raise EOFError('closed')
        async def bounded():
            return await asyncio.wait_for(operation(), timeout)
        try:
            return self.runner.run(bounded())
        except TimeoutError:
            raise TimeoutError('socket_timeout') from None
        except ConnectionClosed:
            raise EOFError('socket_closed') from None
        except Exception as exc:
            error = TurboError('socket_failure')
            error.safe_exception_class = safe_exception_class(exc)
            raise error from None

    def send(self, message, *, timeout):
        self._run(lambda: self.connection.send(message), timeout)

    def send_input(self, message, *, timeout, before_send):
        async def send():
            try:
                before_send()
            except Exception as exc:
                return exc
            await self.connection.send(message)
            return None

        refusal = self._run(send, timeout)
        if refusal is not None:
            raise refusal

    def recv(self, *, timeout):
        return self._run(self.connection.recv, timeout)

    def close(self, *, timeout):
        if self.closed:
            return
        _timeout(timeout)
        failure = None
        async def release():
            nonlocal failure
            try:
                await asyncio.wait_for(self.connection.close(), timeout)
            except ConnectionClosedOK:
                pass  # Only normal server closure; never forgive receive EOF.
            except Exception as exc:
                failure = ('close_handshake', 'timeout' if isinstance(exc, TimeoutError) else 'close_failure')
            try:
                # asyncio transports must be released while their loop runs.
                self.connection.transport.abort()
                await asyncio.sleep(0)
            except Exception:
                failure = ('transport_abort', 'abort_failure')
        try:
            self.runner.run(release())
        except Exception:
            failure = ('close_runner_run', 'runner_failure')
        finally:
            self.closed = True
            try:
                self.runner.close()
            except Exception:
                failure = ('runner_teardown', 'runner_failure')
        if failure:
            error = (ReleasedCloseTimeout('cleanup_error')
                     if failure == ('close_handshake', 'timeout')
                     else TurboError('cleanup_error'))
            error.cleanup_stage, error.cleanup_category = failure
            raise error from None


class RealTurboConnector:
    """No resources/network on creation. Each explicit connect owns one Runner.

    Use from a synchronous worker, not an already running asyncio loop.
    SSL uses the SAME httpx context builder as accepted production preflight.
    """
    def __init__(self,diagnostics=None,fast_open=None,proxy=None):
        self.diagnostics=diagnostics if diagnostics is not None else {}
        self.fast_open = fast_open
        self.proxy = socks_proxy(proxy) if proxy is not None else None

    def connect(self, url, *, headers, timeout):
        _timeout(timeout)
        parts = urlsplit(url)
        try:
            query = parse_qs(parts.query, keep_blank_values=True, strict_parsing=True)
        except ValueError:
            raise TurboError('invalid_endpoint') from None
        languages = query.pop('language_code', None)
        if (languages is not None and (len(languages) != 1 or not valid_tts_code(languages[0]))
                or parts.scheme != 'wss' or parts.netloc != 'api.elevenlabs.io'
                or parts.path != '/v1/text-to-dialogue/stream-input' or parts.fragment
                or query != {'model_id': [TURBO_MODEL], 'output_format': ['pcm_24000']}):
            raise TurboError('invalid_endpoint')
        if (set(headers) != {'xi-api-key'} or not isinstance(headers['xi-api-key'], str)
                or not headers['xi-api-key'].strip()
                or any(c in headers['xi-api-key'] for c in '\r\n')):
            raise TurboError('invalid_credentials')
        runner = None
        executor = None
        diag=self.diagnostics;started=time.perf_counter();opened=None
        if self.fast_open is not None:
            timeout = min(timeout, FAST_OPEN_S)
            diag['connection_timeout_s'] = timeout
        try:
            # Includes certifi and this runtime's existing frozen SSL PEM hook.
            diag['connection_phase']='tls_context'
            context = httpx.create_ssl_context(verify=True)
            diag['tls_context_s']=time.perf_counter()-started
            if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
                raise TurboError('unsafe_tls')
            runner = asyncio.Runner()
            if self.fast_open is not None:
                executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='turbo-dns')
                runner.get_loop().set_default_executor(executor)
            expired = False
            async def open_once():
                # Direct await: never use the library's reconnecting async iterator.
                try:
                    connection = await _NoRedirectConnect(url, ssl=context,
                        additional_headers=headers, open_timeout=timeout, close_timeout=.5,
                        proxy=self.proxy, ping_interval=None, compression=None,
                        max_size=2**20, logger=_quiet_logger())
                except Exception:
                    if expired:
                        raise asyncio.CancelledError from None
                    raise
                if expired:
                    connection.transport.abort()
                    raise asyncio.CancelledError
                return connection
            async def bounded_open():
                nonlocal expired
                if self.fast_open is None:
                    return await asyncio.wait_for(open_once(), timeout)
                task = asyncio.create_task(open_once())
                done, _ = await asyncio.wait({task}, timeout=timeout)
                if done:
                    connection = task.result()
                    if time.perf_counter()-opened < timeout:
                        return connection
                    connection.transport.abort()
                else:
                    expired = True
                    task.cancel()
                raise TimeoutError('open_deadline')
            diag['connection_phase']='websocket_open';opened=time.perf_counter()
            connection = runner.run(bounded_open())
            diag['websocket_open_s']=time.perf_counter()-opened
            diag['connection_phase']='connected'
            return _Socket(runner, connection)
        except Exception as exc:
            if opened is not None:diag['websocket_open_s']=time.perf_counter()-opened
            fast_skip = self.fast_open is not None and opened is not None and isinstance(exc, TimeoutError)
            if fast_skip:
                diag.update(fast_skip_reason='fast_skip_open_timeout', open_elapsed_s=diag['websocket_open_s'])
                if runner is not None and self.fast_open.defer_close(runner, executor):
                    runner = None
            if runner is not None:
                teardown=time.perf_counter()
                try:runner.close()
                finally:
                    if executor is not None:
                        executor.shutdown(wait=True)
                    diag['connection_teardown_s']=time.perf_counter()-teardown
            if fast_skip:
                raise TurboError('fast_skip_open_timeout') from None
            if isinstance(exc, TurboError):
                raise
            if isinstance(exc, TimeoutError):
                raise TimeoutError('connect_timeout') from None
            status=getattr(getattr(exc,'response',None),'status_code',None)
            if type(status) is int:raise provider_status_error(status) from None
            error=TurboError('connect_failure')
            # Fixed classes only: never persist exception text, headers or URLs.
            error.safe_exception_class=safe_exception_class(exc)
            raise error from None
