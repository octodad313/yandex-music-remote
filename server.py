#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Пульт Яндекс Музыки — управление плеером на ПК с телефона по Wi-Fi или через Tailscale."""

from __future__ import annotations

import argparse
import asyncio
import base64
import concurrent.futures
import hashlib
import hmac
import io
import ipaddress
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
DEFAULT_PORT = 8765
VERSION = "1.0.0"
YANDEX_AUMID = "ru.yandex.desktop.music"

PLAYBACK_STATUS = {
    0: "closed",
    1: "opened",
    2: "changing",
    3: "stopped",
    4: "playing",
    5: "paused",
}

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
}

try:
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
    from winrt.windows.storage.streams import DataReader
except Exception as exc:  # pragma: no cover - depends on the local environment
    print("Не установлены компоненты winrt. Запусти start.bat — он поставит зависимости.")
    print(f"Подробности: {exc}")
    raise SystemExit(1) from exc

try:
    import qrcode
    import qrcode.image.svg
except Exception:  # QR-код — необязательная часть
    qrcode = None

AUTH_FILE = ROOT / "auth.json"
AUTH_USERNAME = "music"
AUTH_PASSWORD = ""


def ensure_auth() -> tuple[str, str]:
    """Читает логин/пароль для внешнего доступа или создаёт новый PIN."""
    try:
        data = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
        username = str(data.get("username") or "music").strip()
        password = str(data.get("password") or "").strip()
        if username and len(password) >= 4:
            return username, password
    except (OSError, ValueError):
        pass

    username = "music"
    password = str(secrets.randbelow(900000) + 100000)
    try:
        AUTH_FILE.write_text(
            json.dumps({"username": username, "password": password}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass
    return username, password


AUTH_USERNAME, AUTH_PASSWORD = ensure_auth()

_EXE_CACHE: Path | None = None
_EXE_CHECKED = False


def find_yandex_exe(refresh: bool = False) -> Path | None:
    """Ищет исполняемый файл приложения Яндекс Музыки."""
    global _EXE_CACHE, _EXE_CHECKED
    if _EXE_CHECKED and not refresh:
        return _EXE_CACHE

    bases: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        bases.extend([Path(local) / "Programs" / "YandexMusic", Path(local) / "Programs" / "Yandex Music"])
    for env_name in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.environ.get(env_name)
        if base:
            bases.append(Path(base) / "Yandex Music")

    found: Path | None = None
    for base in bases:
        try:
            if not base.is_dir():
                continue
            candidates = [
                path
                for path in base.glob("*.exe")
                if path.is_file()
                and path.stat().st_size > 50_000_000
                and "uninstall" not in path.name.lower()
            ]
            if candidates:
                found = max(candidates, key=lambda path: path.stat().st_size)
                break
        except OSError:
            continue

    _EXE_CACHE = found
    _EXE_CHECKED = True
    return found


def is_lan_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return (
        address.version == 4
        and address.is_private
        and not address.is_loopback
        and not address.is_link_local
    )


def get_lan_ips() -> list[str]:
    """Возвращает локальные IPv4-адреса, начиная с адреса основного маршрута."""
    ips: list[str] = []

    def add(value: str) -> None:
        if is_lan_ip(value) and value not in ips:
            ips.append(value)

    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            add(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM):
            add(info[4][0])
    except OSError:
        pass

    return ips


class VolumeService:
    """Громкость только аудиосессии Яндекс Музыки через Windows Audio Session API."""

    REFRESH_SECONDS = 0.4

    def __init__(self) -> None:
        self._commands: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._state = {"volume": None, "muted": False, "available": False}
        self._ready = threading.Event()
        self._audio_utilities = None
        self._thread = threading.Thread(target=self._run, name="volume", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            import comtypes
            comtypes.CoInitialize()
            from pycaw.pycaw import AudioUtilities

            self._audio_utilities = AudioUtilities
        except Exception as exc:
            print(f"[громкость] недоступна: {exc}")
            self._ready.set()
            return
        self._ready.set()

        while True:
            sessions = self._find_app_sessions()
            self._publish(sessions)
            try:
                action, value, future = self._commands.get(timeout=self.REFRESH_SECONDS)
            except queue.Empty:
                continue
            try:
                if not sessions:
                    sessions = self._find_app_sessions()
                if not sessions:
                    future.set_result(False)
                    continue

                if action == "set":
                    level = max(0.0, min(1.0, float(value) / 100.0))
                    for simple_volume in sessions:
                        simple_volume.SetMasterVolume(level, None)
                elif action == "mute":
                    target = not bool(sessions[0].GetMute())
                    for simple_volume in sessions:
                        simple_volume.SetMute(target, None)
                else:
                    future.set_result(False)
                    continue

                self._publish(self._find_app_sessions() or sessions)
                future.set_result(True)
            except Exception as exc:
                try:
                    future.set_exception(exc)
                except Exception:
                    pass

    def _find_app_sessions(self) -> list:
        """Возвращает аудиосессии процессов из папки приложения Яндекс Музыки."""
        utilities = self._audio_utilities
        if utilities is None:
            return []
        app_exe = find_yandex_exe()
        if app_exe is None:
            return []

        try:
            app_path = os.path.normcase(os.path.abspath(str(app_exe)))
            install_dir = os.path.dirname(app_path)
        except OSError:
            return []

        sessions = []
        try:
            all_sessions = utilities.GetAllSessions()
        except Exception:
            return []

        for session in all_sessions:
            process = session.Process
            if process is None:
                continue
            try:
                process_path = os.path.normcase(os.path.abspath(process.exe()))
            except Exception:
                continue
            if process_path != app_path and not process_path.startswith(install_dir + os.sep):
                continue
            simple_volume = session.SimpleAudioVolume
            if simple_volume is not None:
                sessions.append(simple_volume)
        return sessions

    def _publish(self, sessions: list) -> None:
        if not sessions:
            with self._lock:
                self._state = {"volume": None, "muted": False, "available": False}
            return
        try:
            level = sessions[0].GetMasterVolume()
            muted = bool(sessions[0].GetMute())
        except Exception:
            with self._lock:
                self._state = {"volume": None, "muted": False, "available": False}
            return
        with self._lock:
            self._state = {
                "volume": int(round(level * 100)),
                "muted": muted,
                "available": True,
            }

    def get_state(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _run_command(self, action: str, value=None) -> bool:
        if not self._ready.wait(2.0):
            return False
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._commands.put((action, value, future))
        try:
            return bool(future.result(timeout=2.5))
        except Exception:
            return False

    def set_volume(self, value: float) -> bool:
        return self._run_command("set", value)

    def toggle_mute(self) -> bool:
        return self._run_command("mute")


class MediaService:
    """Читает состояние медиасессии Яндекс Музыки и управляет ею через SMTC."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready = threading.Event()
        self._manager = None
        self._session = None
        self._state = {
            "has_session": False,
            "status": "none",
            "title": "",
            "artist": "",
            "album": "",
            "position": 0.0,
            "duration": 0.0,
            "can_seek": False,
            "can_next": False,
            "can_prev": False,
            "error": None,
        }
        self._state_lock = threading.Lock()
        self._art_lock = threading.Lock()
        self._art_bytes: bytes | None = None
        self._art_type = "image/png"
        self._art_key: str | None = None
        self._art_version = 0
        self._art_tasks: set[asyncio.Task] = set()
        self._track_key: str | None = None
        self._refresh_lock: asyncio.Lock | None = None
        self._failures = 0
        self._thread = threading.Thread(target=self._run, name="media", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._loop_ready.wait(timeout=10)

    def _run(self) -> None:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.loop = loop
            self._refresh_lock = asyncio.Lock()
            self._loop_ready.set()
            loop.create_task(self._poll_forever())
            loop.run_forever()
        except Exception as exc:
            print(f"[медиа] поток остановлен: {exc}")
        finally:
            self._loop_ready.set()

    async def _poll_forever(self) -> None:
        while True:
            try:
                await self._refresh()
                self._failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._failures += 1
                self._set_error(str(exc) or exc.__class__.__name__)
                if self._failures >= 3:
                    self._manager = None
                    self._session = None
                    self._failures = 0
            await asyncio.sleep(0.7 if self._session is not None else 1.2)

    def _set_error(self, error: str) -> None:
        with self._state_lock:
            state = dict(self._state)
        state["error"] = error
        with self._state_lock:
            self._state = state

    @staticmethod
    def _no_session_state() -> dict:
        return {
            "has_session": False,
            "status": "none",
            "title": "",
            "artist": "",
            "album": "",
            "position": 0.0,
            "duration": 0.0,
            "can_seek": False,
            "can_next": False,
            "can_prev": False,
            "error": None,
        }

    def _set_state(self, state: dict) -> None:
        with self._state_lock:
            self._state = dict(state)

    def _find_session(self):
        if self._manager is None:
            return None
        try:
            sessions = list(self._manager.get_sessions())
        except Exception:
            self._manager = None
            return None
        for session in sessions:
            try:
                if session.source_app_user_model_id.lower() == YANDEX_AUMID:
                    return session
            except Exception:
                continue
        for session in sessions:
            try:
                if "yandex" in session.source_app_user_model_id.lower():
                    return session
            except Exception:
                continue
        return None

    async def _refresh(self) -> None:
        assert self._refresh_lock is not None
        async with self._refresh_lock:
            if self._manager is None:
                self._manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()

            session = self._find_session()
            if session is None:
                self._session = None
                with self._art_lock:
                    self._track_key = None
                self._set_state(self._no_session_state())
                return

            self._session = session
            try:
                props = await session.try_get_media_properties_async()
                info = session.get_playback_info()
                timeline = session.get_timeline_properties()
            except Exception:
                self._session = None
                self._set_state(self._no_session_state())
                return

            title = (props.title or "").strip() if props else ""
            artist = (props.artist or "").strip() if props else ""
            album = (props.album_title or "").strip() if props else ""
            status = PLAYBACK_STATUS.get(int(info.playback_status), "unknown")
            controls = info.controls

            start = max(0.0, timeline.start_time.total_seconds())
            end = max(0.0, timeline.end_time.total_seconds())
            position = max(0.0, timeline.position.total_seconds() - start)
            duration = max(0.0, end - start)

            # Яндекс обновляет timeline не каждую секунду: position — это
            # положение на момент last_updated_time. Добавляем прошедшее время.
            if status == "playing":
                try:
                    updated = timeline.last_updated_time
                    if updated.tzinfo is None:
                        updated = updated.replace(tzinfo=timezone.utc)
                    elapsed = (datetime.now(timezone.utc) - updated).total_seconds()
                    if 0.0 <= elapsed < 6 * 3600:
                        position += elapsed
                except Exception:
                    pass
            if duration > 0:
                position = min(position, duration)

            can_seek = bool(controls.is_playback_position_enabled) and duration > 0.5

            thumbnail = None
            try:
                thumbnail = props.thumbnail if props else None
            except Exception:
                pass

            key = f"{title}\x1f{artist}"
            with self._art_lock:
                changed = key != self._track_key
                if changed:
                    self._track_key = key
                    self._art_bytes = None
                    self._art_key = None
                    self._art_version += 1

            if changed and thumbnail is not None:
                task = asyncio.create_task(self._load_art(thumbnail, key))
                self._art_tasks.add(task)
                task.add_done_callback(self._art_tasks.discard)

            self._set_state(
                {
                    "has_session": True,
                    "status": status,
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "position": position,
                    "duration": duration,
                    "can_seek": can_seek,
                    "can_next": bool(controls.is_next_enabled),
                    "can_prev": bool(controls.is_previous_enabled),
                    "error": None,
                }
            )

    async def _load_art(self, thumbnail, key: str) -> None:
        stream = None
        try:
            stream = await thumbnail.open_read_async()
            size = int(stream.size)
            if size <= 0 or size > 10 * 1024 * 1024:
                return
            reader = DataReader(stream)
            await reader.load_async(size)
            buffer = reader.read_buffer(size)
            data = bytes(buffer)
            if not data:
                return
            try:
                content_type = stream.content_type or "image/png"
            except Exception:
                content_type = "image/png"
            with self._art_lock:
                if self._track_key != key:
                    return
                self._art_bytes = data
                self._art_type = content_type
                self._art_key = key
                self._art_version += 1
        except Exception:
            pass
        finally:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    def get_state(self) -> dict:
        with self._state_lock:
            state = dict(self._state)
        with self._art_lock:
            state["has_art"] = bool(self._art_bytes) and self._art_key == self._track_key
            state["art_version"] = self._art_version
        state["server_time"] = time.time()
        return state

    def get_art(self) -> tuple[bytes | None, str | None]:
        with self._art_lock:
            if self._art_bytes and self._art_key == self._track_key:
                return self._art_bytes, self._art_type
            return None, None

    def run_command(self, action: str, value=None) -> dict:
        if action == "launch":
            return self._launch_app()
        if self.loop is None:
            return {"ok": False, "error": "server_starting"}
        future = asyncio.run_coroutine_threadsafe(self._execute(action, value), self.loop)
        try:
            return future.result(timeout=6.0)
        except concurrent.futures.TimeoutError:
            return {"ok": False, "error": "timeout"}
        except Exception as exc:
            return {"ok": False, "error": str(exc) or exc.__class__.__name__}

    @staticmethod
    def _status(session) -> str:
        try:
            return PLAYBACK_STATUS.get(int(session.get_playback_info().playback_status), "unknown")
        except Exception:
            return "unknown"

    async def _wait_status(self, session, expected: set[str], timeout: float = 1.5) -> None:
        """Ждёт, пока приложение обновит статус после команды."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._status(session) in expected:
                return
            await asyncio.sleep(0.1)

    async def _execute(self, action: str, value) -> dict:
        session = self._find_session()
        if session is None:
            return {"ok": False, "error": "no_session"}

        expected: str | None = None
        ok = False
        try:
            if action == "playpause":
                expected = "paused" if self._status(session) == "playing" else "playing"
                ok = bool(await session.try_toggle_play_pause_async())
            elif action == "play":
                ok = True
                expected = "playing"
                if self._status(session) != "playing":
                    ok = bool(await session.try_toggle_play_pause_async())
            elif action == "pause":
                ok = True
                expected = "paused"
                if self._status(session) == "playing":
                    ok = bool(await session.try_toggle_play_pause_async())
            elif action == "next":
                ok = bool(await session.try_skip_next_async())
            elif action == "prev":
                ok = bool(await session.try_skip_previous_async())
            elif action == "seek":
                try:
                    seconds = float(value)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "bad_value"}
                timeline = session.get_timeline_properties()
                start = max(0.0, timeline.start_time.total_seconds())
                end = max(0.0, timeline.end_time.total_seconds())
                seconds = max(0.0, min(seconds, max(0.0, end - start)))
                # WinRT принимает позицию в тиках .NET (100 нс), а не timedelta.
                ticks = int(round(seconds * 10_000_000))
                ok = bool(await session.try_change_playback_position_async(ticks))
                if ok:
                    state = self.get_state()
                    state["position"] = seconds
                    state["server_time"] = time.time()
                    return {"ok": True, "state": state}
            else:
                return {"ok": False, "error": "unknown_action"}
        except Exception as exc:
            return {"ok": False, "error": str(exc) or exc.__class__.__name__}

        if not ok:
            await self._refresh()
            return {"ok": False, "state": self.get_state()}

        if expected is not None:
            await self._wait_status(session, {expected})
        else:
            await asyncio.sleep(0.2)

        await self._refresh()
        return {"ok": True, "state": self.get_state()}

    def _launch_app(self) -> dict:
        exe = find_yandex_exe(refresh=True)
        if exe is None:
            return {"ok": False, "error": "app_not_found"}
        try:
            subprocess.Popen([str(exe)], cwd=str(exe.parent))
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": f"launch_failed: {exc}"}


class RemoteServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address,
        handler,
        media: MediaService,
        volume: VolumeService,
        lan_ips: list[str],
        port: int,
    ) -> None:
        self.media = media
        self.volume = volume
        self.lan_ips = lan_ips
        self.port = port
        self.started_at = time.time()
        super().__init__(address, handler)
        # При запуске с портом 0 фактический порт выбирает система.
        self.port = self.server_address[1]

    def enrich_state(self, state: dict) -> dict:
        state.update(self.volume.get_state())
        state["app_installed"] = find_yandex_exe() is not None
        state["version"] = VERSION
        state["server_time"] = time.time()
        state["port"] = self.port
        return state

    def full_state(self) -> dict:
        return self.enrich_state(self.media.get_state())


class RemoteHandler(BaseHTTPRequestHandler):
    server_version = f"YandexMusicRemote/{VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args) -> None:
        path = getattr(self, "path", "")
        if path.startswith("/api/state") or path.startswith("/api/art"):
            return
        sys.stderr.write(f"[{self.log_date_time_string()}] {self.client_address[0]} {fmt % args}\n")

    def _send_bytes(self, status: int, body: bytes, content_type: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if headers:
            for name, value in headers.items():
                self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, obj, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length <= 0 or length > 64 * 1024:
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    @staticmethod
    def _is_local_host(host_header: str) -> bool:
        host = (host_header or "").strip()
        if host.startswith("["):
            end = host.find("]")
            host = host[1:end] if end != -1 else host
        else:
            host = host.split(":", 1)[0]
        host = host.lower().rstrip(".")
        if host in {"localhost", "127.0.0.1", "::1"}:
            return True
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return False
        return not address.is_global

    def _auth_required(self) -> bool:
        if self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For"):
            return True
        return not self._is_local_host(self.headers.get("Host", ""))

    def _authorized(self) -> bool:
        if not self._auth_required():
            return True
        header = self.headers.get("Authorization", "")
        if not header.lower().startswith("basic "):
            return False
        try:
            raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        username, separator, password = raw.partition(":")
        if not separator:
            return False
        return hmac.compare_digest(username, AUTH_USERNAME) and hmac.compare_digest(password, AUTH_PASSWORD)

    def _unauthorized(self) -> None:
        if self.path.startswith("/api/"):
            body = b'{"error":"unauthorized"}'
            content_type = "application/json; charset=utf-8"
        else:
            body = "Требуется пароль для доступа к пульту.".encode("utf-8")
            content_type = "text/plain; charset=utf-8"
        self._send_bytes(
            401,
            body,
            content_type,
            headers={"WWW-Authenticate": 'Basic realm="Yandex Music Remote", charset="UTF-8"'},
        )

    def do_GET(self) -> None:
        if not self._authorized():
            self._unauthorized()
            return

        parsed = urlparse(self.path)
        path = parsed.path

        if path in STATIC_FILES:
            filename, content_type = STATIC_FILES[path]
            try:
                body = (WEB_DIR / filename).read_bytes()
            except OSError:
                self._json({"error": "not_found"}, 404)
                return
            self._send_bytes(200, body, content_type)
            return

        if path == "/api/state":
            self._json(self.server.full_state())
            return

        if path == "/api/info":
            self._json(
                {
                    "version": VERSION,
                    "port": self.server.port,
                    "hostname": socket.gethostname(),
                    "lan_urls": [f"http://{ip}:{self.server.port}/" for ip in self.server.lan_ips],
                    "local_url": f"http://localhost:{self.server.port}/",
                    "app_installed": find_yandex_exe() is not None,
                }
            )
            return

        if path == "/api/art":
            data, content_type = self.server.media.get_art()
            if data is None:
                self._json({"error": "no_art"}, 404)
                return
            etag = '"' + hashlib.md5(data).hexdigest() + '"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type or "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("ETag", etag)
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        if path == "/qr.svg":
            self._send_qr(parse_qs(parsed.query))
            return

        if path == "/favicon.ico":
            try:
                body = (WEB_DIR / "icon.svg").read_bytes()
            except OSError:
                self._json({"error": "not_found"}, 404)
                return
            self._send_bytes(200, body, "image/svg+xml")
            return

        self._json({"error": "not_found"}, 404)

    def _send_qr(self, params: dict) -> None:
        if qrcode is None:
            self._json({"error": "qrcode_not_installed"}, 500)
            return
        ips = self.server.lan_ips
        if not ips:
            self._json({"error": "no_lan_ip"}, 404)
            return
        requested = (params.get("ip") or [""])[0]
        ip = requested if requested in ips else ips[0]
        url = f"http://{ip}:{self.server.port}/"
        image = qrcode.make(
            url,
            image_factory=qrcode.image.svg.SvgPathImage,
            box_size=12,
            border=2,
        )
        buffer = io.BytesIO()
        image.save(buffer)
        self._send_bytes(200, buffer.getvalue(), "image/svg+xml; charset=utf-8")

    def do_POST(self) -> None:
        if not self._authorized():
            self._unauthorized()
            return

        parsed = urlparse(self.path)
        if parsed.path != "/api/command":
            self._json({"error": "not_found"}, 404)
            return

        payload = self._read_json()
        if not isinstance(payload, dict):
            self._json({"ok": False, "error": "bad_json"}, 400)
            return

        action = payload.get("action")
        if not isinstance(action, str):
            self._json({"ok": False, "error": "bad_action"}, 400)
            return

        if action in {"volume", "mute"}:
            if action == "volume":
                try:
                    value = float(payload.get("value"))
                except (TypeError, ValueError):
                    self._json({"ok": False, "error": "bad_value"}, 400)
                    return
                ok = self.server.volume.set_volume(value)
            else:
                ok = self.server.volume.toggle_mute()
            self._json({"ok": bool(ok), "state": self.server.full_state()})
            return

        result = self.server.media.run_command(action, payload.get("value"))
        if isinstance(result, dict) and isinstance(result.get("state"), dict):
            result["state"] = self.server.enrich_state(result["state"])
        self._json(result)


def main() -> int:
    parser = argparse.ArgumentParser(description="Пульт Яндекс Музыки для управления с телефона")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"порт (по умолчанию {DEFAULT_PORT})")
    parser.add_argument("--no-browser", action="store_true", help="не открывать браузер на компьютере")
    args = parser.parse_args()

    if not (WEB_DIR / "index.html").is_file():
        print("Не найдена папка web с интерфейсом пульта.")
        return 1

    lan_ips = get_lan_ips()
    volume = VolumeService()
    media = MediaService()
    media.start()

    try:
        server = RemoteServer(("0.0.0.0", args.port), RemoteHandler, media, volume, lan_ips, args.port)
    except OSError as exc:
        print(f"Не удалось открыть порт {args.port}: {exc}")
        print("Возможно, пульт уже запущен. Закрой старое окно или укажи другой порт: --port 8766")
        return 1

    print()
    print("  Пульт Яндекс Музыки")
    print("  " + "-" * 48)
    print(f"  На компьютере:  http://localhost:{args.port}/")
    if lan_ips:
        for index, ip in enumerate(lan_ips):
            prefix = "  На телефоне:   " if index == 0 else "                  "
            print(f"{prefix}http://{ip}:{args.port}/")
        print()
        print("  Открой страницу на компьютере и отсканируй QR-код телефоном.")
    else:
        print("  Не удалось определить адрес в локальной сети.")
        print("  Проверь, что компьютер подключён к Wi-Fi или кабелю.")
    print()
    print("  Телефон и компьютер должны быть в одной сети.")
    print("  Если телефон не подключается — запусти setup-firewall.bat")
    print("  от имени администратора.")
    print(f"  Внешний доступ (auth.json): {AUTH_USERNAME} / {AUTH_PASSWORD}")
    print("  Локальная сеть и Tailscale работают без пароля.")
    print("  Остановить: Ctrl+C или закрыть это окно.")
    print()

    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{args.port}/")).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Пульт остановлен.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
