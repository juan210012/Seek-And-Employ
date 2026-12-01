"""Optional VPN lifecycle hook (Proton VPN via WireGuard, CLI, or custom command).

Wraps the scraping phase in `run_daily.py` when `vpn.enabled: true` in
settings.yaml or when `--vpn` is passed on the command line.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger(__name__)

WINDOWS_WIREGUARD_CANDIDATES = (
    Path(r"C:\Program Files\WireGuard\wireguard.exe"),
    Path(r"C:\Program Files (x86)\WireGuard\wireguard.exe"),
)


class VPNError(RuntimeError):
    """Raised when VPN connection fails and `vpn.require_connected` is true."""


def _find_wireguard_exe(configured: str | None = None) -> str:
    if configured:
        return configured
    found = shutil.which("wireguard") or shutil.which("wireguard.exe")
    if found:
        return found
    for cand in WINDOWS_WIREGUARD_CANDIDATES:
        if cand.exists():
            return str(cand)
    proton_root = Path(r"C:\Program Files\Proton\VPN")
    if proton_root.exists():
        for wg in sorted(proton_root.glob("**/wireguard.exe"), reverse=True):
            return str(wg)
    raise VPNError(
        "WireGuard executable not found. Install WireGuard for Windows in one command:\n"
        "  winget install WireGuard.WireGuard\n"
        "(or download from https://www.wireguard.com/install/), then open an Administrator "
        "PowerShell to run `run_daily.py --vpn`. Alternatively, connect Proton VPN manually "
        "in the desktop app and run `run_daily.py` without `--vpn` (with `vpn.enabled: false`)."
    )


def _build_commands(cfg: dict) -> tuple[list[str] | str, list[str] | str | None, bool]:
    """Returns (connect_cmd, disconnect_cmd, use_shell)."""
    provider = str(cfg.get("provider") or "proton_wireguard").strip().lower()

    if provider == "proton_wireguard":
        raw_conf = (cfg.get("wireguard_config") or os.environ.get("PROTON_WIREGUARD_CONFIG") or "").strip()
        if not raw_conf:
            raise VPNError(
                "vpn.wireguard_config is not set. Download a WireGuard .conf file from "
                "https://account.protonvpn.com/downloads (WireGuard configuration), save it "
                "locally (e.g. proton-ca.conf), and set vpn.wireguard_config in settings.yaml."
            )
        conf_path = Path(raw_conf).expanduser().resolve()
        if not conf_path.exists():
            raise VPNError(f"Proton WireGuard config file not found: {conf_path}")
        tunnel_name = conf_path.stem
        wg = _find_wireguard_exe(cfg.get("wireguard_exe"))
        return (
            [wg, "/installtunnelservice", str(conf_path)],
            [wg, "/uninstalltunnelservice", tunnel_name],
            False,
        )

    if provider == "proton_cli":
        cli = cfg.get("cli_path") or shutil.which("protonvpn-cli") or "protonvpn-cli"
        country = (cfg.get("country") or "CA").strip()
        return ([cli, "connect", "--cc", country], [cli, "disconnect"], False)

    if provider == "command":
        connect = (cfg.get("connect_cmd") or "").strip()
        disconnect = (cfg.get("disconnect_cmd") or "").strip() or None
        if not connect:
            raise VPNError("vpn.provider is 'command' but vpn.connect_cmd is empty in settings.yaml.")
        return (connect, disconnect, True)

    raise VPNError(f"Unknown vpn.provider {provider!r}; use proton_wireguard, proton_cli, or command.")


@contextmanager
def vpn_session(
    settings: dict,
    force_enable: bool = False,
    runner=subprocess.run,
    sleep_fn=time.sleep,
):
    """Connects VPN before scraping (if enabled) and disconnects cleanly after."""
    cfg = dict(settings.get("vpn") or {})
    if not (force_enable or cfg.get("enabled", False)):
        yield False
        return

    require = bool(cfg.get("require_connected", True))
    disconnect_after = bool(cfg.get("disconnect_after", True))
    wait_seconds = float(cfg.get("wait_seconds", 6))

    connect_cmd = None
    disconnect_cmd = None
    use_shell = False
    connected = False

    try:
        connect_cmd, disconnect_cmd, use_shell = _build_commands(cfg)
        log.info("Connecting VPN (%s)...", cfg.get("provider", "proton_wireguard"))
        res = runner(connect_cmd, shell=use_shell, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
            # If a previous interrupted run left the WireGuard service installed, reset & retry once.
            if disconnect_cmd and "already exists" in err.lower():
                runner(disconnect_cmd, shell=use_shell, capture_output=True, text=True, timeout=30)
                res = runner(connect_cmd, shell=use_shell, capture_output=True, text=True, timeout=60)
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
                    raise VPNError(f"VPN connect command failed: {err}")
            elif "access is denied" in err.lower():
                raise VPNError(
                    "WireGuard tunnel service requires Administrator privileges. "
                    "Right-click PowerShell -> 'Run as administrator' and try again."
                )
            else:
                raise VPNError(f"VPN connect command failed: {err}")
        connected = True
        if wait_seconds > 0:
            sleep_fn(wait_seconds)
        log.info("VPN connected.")
    except Exception as e:
        if require:
            raise VPNError(str(e)) from e
        log.warning("VPN connect failed (continuing without VPN because require_connected=false): %s", e)

    try:
        yield connected
    finally:
        if connected and disconnect_after and disconnect_cmd:
            log.info("Disconnecting VPN...")
            try:
                res = runner(disconnect_cmd, shell=use_shell, capture_output=True, text=True, timeout=60)
                if res.returncode != 0:
                    log.warning("VPN disconnect returned %s: %s", res.returncode, (res.stderr or res.stdout or "").strip())
                else:
                    log.info("VPN disconnected.")
            except Exception as e:
                log.warning("VPN disconnect error: %s", e)
