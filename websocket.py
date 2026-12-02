"""Websocket-server die periodiek de status van deze computer uitzendt."""
import asyncio
import json
import os
import platform
import shutil
import socket
import subprocess

import psutil
from dotenv import load_dotenv
from websockets.legacy.server import serve

load_dotenv()


def systeemstatus() -> dict[str, object]:
    """Maak een compact, JSON-serialiseerbaar statusbericht."""
    disk_path = os.path.abspath(os.sep)
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(disk_path)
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
