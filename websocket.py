"""Websocket-server die periodiek de status van deze computer uitzendt."""
import asyncio
import json
import os
import platform
import shutil
import socket
import subprocess
import threading
import time

import psutil
from dotenv import load_dotenv
from websockets.legacy.server import serve

load_dotenv()

WINDOWS_UPDATE_CACHE_SECONDS = 15 * 60
_windows_update_lock = threading.Lock()
_windows_update_cache: dict[str, object] = {
    "available": None,
    "reboot_required": None,
    "count": None,
    "error": None,
    "checking": False,
    "checked_at": 0.0,
}


def _query_windows_updates() -> dict[str, object]:
    powershell = shutil.which("powershell.exe")
    if not powershell:
        raise RuntimeError("PowerShell is niet gevonden.")

    script = (
        "$ErrorActionPreference = 'Stop'; "
        "$session = New-Object -ComObject Microsoft.Update.Session; "
        "$searcher = $session.CreateUpdateSearcher(); "
        "$result = $searcher.Search('IsInstalled=0 and IsHidden=0'); "
        "$count = $result.Updates.Count; "
        "$systemInfo = New-Object -ComObject Microsoft.Update.SystemInfo; "
        "$rebootRequired = $systemInfo.RebootRequired; "
        "@{available=($count -gt 0); reboot_required=$rebootRequired; count=$count} "
        "| ConvertTo-Json -Compress"
    )
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise RuntimeError(message or f"PowerShell eindigde met foutcode {result.returncode}.")

    update_status = json.loads(result.stdout)
    if (
        not isinstance(update_status, dict)
        or not isinstance(update_status.get("available"), bool)
        or not isinstance(update_status.get("reboot_required"), bool)
        or not isinstance(update_status.get("count"), int)
        or isinstance(update_status.get("count"), bool)
    ):
        raise ValueError("PowerShell gaf een ongeldige Windows Update-status terug.")
    return update_status


def _refresh_windows_update_cache() -> None:
    try:
        update_status = _query_windows_updates()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        update_status = {
            "available": None,
            "reboot_required": None,
            "count": None,
            "error": str(exc),
        }
    with _windows_update_lock:
        _windows_update_cache.update(update_status)
        _windows_update_cache["checking"] = False
        _windows_update_cache["checked_at"] = time.monotonic()


def windows_update_status() -> dict[str, object]:
    """Geef de gecachte Windows Update-status terug en ververs die zo nodig."""
    if platform.system() != "Windows":
        return {
            "available": False,
            "reboot_required": False,
            "count": 0,
            "error": None,
            "checking": False,
        }

    with _windows_update_lock:
        if (
            not _windows_update_cache["checking"]
            and (
                not _windows_update_cache["checked_at"]
                or time.monotonic() - float(_windows_update_cache["checked_at"])
                >= WINDOWS_UPDATE_CACHE_SECONDS
            )
        ):
            _windows_update_cache["checking"] = True
            try:
                threading.Thread(
                    target=_refresh_windows_update_cache,
                    daemon=True,
                ).start()
            except RuntimeError as exc:
                _windows_update_cache.update(
                    available=None,
                    count=None,
                    error=str(exc),
                    checking=False,
                    checked_at=time.monotonic(),
                )
        return {
            key: _windows_update_cache[key]
            for key in (
                "available",
                "reboot_required",
                "count",
                "error",
                "checking",
            )
        }


def systeemstatus() -> dict[str, object]:
    """Maak een compact, JSON-serialiseerbaar statusbericht."""
    disk_path = os.path.abspath(os.sep)
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(disk_path)
    update_status = windows_update_status()
    return {
        "name": socket.gethostname(),
        "mac": lokaal_mac_adres(),
        "platform": platform.platform(),
        "cpu_percent": psutil.cpu_percent(),
        "memory_percent": memory.percent,
        "memory_used_bytes": memory.used,
        "memory_total_bytes": memory.total,
        "disk_percent": disk.percent,
        "disk_used_bytes": disk.used,
        "disk_total_bytes": disk.total,
        "cpu_count": psutil.cpu_count(),
        "boot_time": psutil.boot_time(),
        "windows_update": (
            update_status["available"] is True
            or update_status["reboot_required"] is True
        ),
        "windows_update_count": update_status["count"],
        "windows_update_reboot_required": (
            update_status["reboot_required"] is True
        ),
        "windows_update_error": update_status["error"],
        "windows_update_checking": update_status["checking"],
    }


def lokaal_mac_adres() -> str | None:
    for address in psutil.net_if_addrs().values():
        for item in address:
            if getattr(item, "family", None) == psutil.AF_LINK:
                mac = item.address
                if mac and mac != "00:00:00:00:00:00":
                    return mac
    return None


def voer_actie_uit(action: str) -> None:
    if action not in {"reboot", "shutdown"}:
        raise ValueError("Ongeldige actie.")
    if platform.system() == "Windows":
        command = ["shutdown", "/r" if action == "reboot" else "/s", "/t", "0"]
    else:
        shutdown = shutil.which("shutdown")
        if not shutdown:
            raise RuntimeError("Het shutdown-programma is niet gevonden.")
        command = (
            ["sudo", "-n", shutdown, "-r", "0"]
            if action == "reboot"
            else ["sudo", "-n", shutdown, "-P", "0"]
        )
    print(f"Actie: voer commando uit: {command!r}", flush=True)
    result = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    print(f"Actie: proces beëindigd met exitcode {result.returncode}.", flush=True)
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            message or f"{command[0]} eindigde met foutcode {result.returncode}."
        )


async def stuur_status(websocket) -> None:
    async for message in websocket:
        try:
            request = json.loads(message)
            action = request.get("action") if isinstance(request, dict) else None
            if action == "status":
                await websocket.send(json.dumps(systeemstatus()))
            elif action in {"reboot", "shutdown"}:
                voer_actie_uit(action)
                await websocket.send(json.dumps({"ok": True, "action": action}))
            else:
                await websocket.send(json.dumps({"ok": False, "error": "Ongeldige actie."}))
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            print(f"Websocket: uitzondering tijdens actie: {exc!r}", flush=True)
            await websocket.send(json.dumps({"ok": False, "error": str(exc)}))


async def main() -> None:
    host = os.getenv("WEBSOCKET_HOST", "0.0.0.0")
    port = int(os.getenv("WEBSOCKET_PORT", "5040"))
    async with serve(stuur_status, host, port):
        print(f"Status-websocket luistert op ws://{host}:{port}", flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
