"""Hermes hook: start cloudflared tunnel + bitbucket adapter on gateway:startup.

Bitbucket webhook ingress (same host):
  Bitbucket → cloudflared (jira-bot.raxium.cc) → :8787 adapter → Hermes :8644

Requires cloudflared on PATH and a named tunnel configured.
Environment variables (optional; also read from $HERMES_HOME/.env):
  CLOUDFLARED_TUNNEL        — tunnel name (default: hermes-jira)
  CLOUDFLARED_CONFIG        — path to config.yml (default: ~/.cloudflared/config.yml)
  CLOUDFLARED_PID_FILE      — tunnel pid file (default: $HERMES_HOME/cloudflared-tunnel.pid)
  ADAPTER_PID_FILE          — adapter pid file (default: $HERMES_HOME/bitbucket-adapter.pid)
  CLOUDFLARED_STARTUP_GRACE — seconds to wait before declaring success (default: 2)
  JIRA_BOT_DIR              — hermes-jira-bot repo (default: C:/my-workspace/hermes-jira-bot)
  BITBUCKET_WEBHOOK_SECRET / HERMES_WEBHOOK_URL / HERMES_WEBHOOK_SECRET — adapter
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_TUNNEL = "hermes-jira"
TUNNEL = os.environ.get("CLOUDFLARED_TUNNEL", DEFAULT_TUNNEL)
CONFIG = os.environ.get(
    "CLOUDFLARED_CONFIG",
    str(Path.home() / ".cloudflared" / "config.yml"),
)
_HERMES_HOME = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
if not _HERMES_HOME.is_dir():
    # Windows install default
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "hermes"
    if local.is_dir():
        _HERMES_HOME = local

PID_FILE = Path(
    os.environ.get(
        "CLOUDFLARED_PID_FILE",
        str(_HERMES_HOME / "cloudflared-tunnel.pid"),
    )
)
ADAPTER_PID_FILE = Path(
    os.environ.get(
        "ADAPTER_PID_FILE",
        str(_HERMES_HOME / "bitbucket-adapter.pid"),
    )
)
LOG_FILE = PID_FILE.with_suffix(".log")
ADAPTER_LOG_FILE = ADAPTER_PID_FILE.with_suffix(".log")
STARTUP_GRACE_SEC = float(os.environ.get("CLOUDFLARED_STARTUP_GRACE", "2"))
JIRA_BOT_DIR = Path(
    os.environ.get("JIRA_BOT_DIR", "C:/my-workspace/hermes-jira-bot")
)


def _load_dotenv() -> None:
    """Ensure webhook secrets exist even if hook env is sparse."""
    candidates = [
        _HERMES_HOME / ".env",
        Path.home() / ".hermes" / ".env",
        Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / ".env",
    ]
    for p in candidates:
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except OSError:
            pass
        return


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )
            if not handle:
                return False
            kernel32.CloseHandle(handle)
            return True
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_pid(path: Path) -> int | None:
    try:
        if path.is_file():
            return int(path.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        pass
    return None


def _write_pid(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(pid), encoding="utf-8")


def _clear_pid(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _log_tail(path: Path, max_bytes: int = 800) -> str:
    try:
        data = path.read_bytes()
        if len(data) > max_bytes:
            data = data[-max_bytes:]
        return data.decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


def _popen_kwargs() -> dict:
    """Detach so a brief gateway recycle does not instantly kill children."""
    if sys.platform == "win32":
        # CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
        return {"creationflags": 0x00000200 | 0x00000008}
    return {"start_new_session": True}


def _already_running(pid_file: Path, label: str) -> bool:
    existing = _read_pid(pid_file)
    if existing is not None and _pid_alive(existing):
        print(
            f"[cloudflared-tunnel] {label} already running "
            f"(pid={existing}), skip start",
            flush=True,
        )
        return True
    if existing is not None:
        _clear_pid(pid_file)
    return False


def _start_tunnel() -> None:
    cloudflared = shutil.which("cloudflared")
    if not cloudflared:
        print(
            "[cloudflared-tunnel] cloudflared not found on PATH, tunnel not started",
            file=sys.stderr,
            flush=True,
        )
        return

    if not os.path.isfile(CONFIG):
        print(
            f"[cloudflared-tunnel] config not found at {CONFIG}, tunnel not started",
            file=sys.stderr,
            flush=True,
        )
        return

    if _already_running(PID_FILE, f"tunnel '{TUNNEL}'"):
        return

    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(LOG_FILE, "ab") as logf:
            proc = subprocess.Popen(
                [cloudflared, "tunnel", "--config", CONFIG, "run", TUNNEL],
                stdout=logf,
                stderr=subprocess.STDOUT,
                **_popen_kwargs(),
            )
    except Exception as e:
        print(
            f"[cloudflared-tunnel] FAILED to start '{TUNNEL}': {e}",
            file=sys.stderr,
            flush=True,
        )
        return

    time.sleep(max(0.0, STARTUP_GRACE_SEC))
    code = proc.poll()
    if code is not None:
        tail = _log_tail(LOG_FILE)
        extra = f": {tail}" if tail else ""
        print(
            f"[cloudflared-tunnel] FAILED — process exited {code} within "
            f"{STARTUP_GRACE_SEC}s (tunnel='{TUNNEL}'){extra}",
            file=sys.stderr,
            flush=True,
        )
        _clear_pid(PID_FILE)
        return

    _write_pid(PID_FILE, proc.pid)
    print(
        f"[cloudflared-tunnel] Started tunnel '{TUNNEL}' "
        f"(pid={proc.pid}, log={LOG_FILE})",
        flush=True,
    )


def _start_adapter() -> None:
    adapter = JIRA_BOT_DIR / "webhook" / "bitbucket_adapter.py"
    if not adapter.is_file():
        print(
            f"[cloudflared-tunnel] adapter not found at {adapter}, not started",
            file=sys.stderr,
            flush=True,
        )
        return

    missing = [
        k
        for k in (
            "BITBUCKET_WEBHOOK_SECRET",
            "HERMES_WEBHOOK_URL",
            "HERMES_WEBHOOK_SECRET",
        )
        if not os.environ.get(k)
    ]
    if missing:
        print(
            f"[cloudflared-tunnel] adapter secrets missing "
            f"({', '.join(missing)}), not started",
            file=sys.stderr,
            flush=True,
        )
        return

    if _already_running(ADAPTER_PID_FILE, "bitbucket adapter"):
        return

    # Prefer the same interpreter Hermes is using
    py = sys.executable or shutil.which("python") or "python"
    ADAPTER_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    try:
        with open(ADAPTER_LOG_FILE, "ab") as logf:
            proc = subprocess.Popen(
                [py, "-u", str(adapter), "--host", "127.0.0.1", "--port", "8787"],
                stdout=logf,
                stderr=subprocess.STDOUT,
                cwd=str(JIRA_BOT_DIR),
                env=env,
                **_popen_kwargs(),
            )
    except Exception as e:
        print(
            f"[cloudflared-tunnel] FAILED to start adapter: {e}",
            file=sys.stderr,
            flush=True,
        )
        return

    time.sleep(max(0.0, STARTUP_GRACE_SEC))
    code = proc.poll()
    if code is not None:
        tail = _log_tail(ADAPTER_LOG_FILE)
        extra = f": {tail}" if tail else ""
        print(
            f"[cloudflared-tunnel] FAILED — adapter exited {code} within "
            f"{STARTUP_GRACE_SEC}s{extra}",
            file=sys.stderr,
            flush=True,
        )
        _clear_pid(ADAPTER_PID_FILE)
        return

    _write_pid(ADAPTER_PID_FILE, proc.pid)
    print(
        f"[cloudflared-tunnel] Started bitbucket adapter "
        f"(pid={proc.pid}, log={ADAPTER_LOG_FILE}) on :8787",
        flush=True,
    )


async def handle(event_type, context):
    """Start tunnel + adapter when gateway starts (idempotent)."""
    _load_dotenv()
    _start_tunnel()
    _start_adapter()
