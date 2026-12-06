"""A temporary, localhost-only SOCKS proxy for the music source commands."""

from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time


def add_proxy_args(parser):
    parser.add_argument("--ssh-proxy", metavar="[USER@]HOST",
                        help="Route music source requests through this SSH host or config alias")
    parser.add_argument("--ssh-known-hosts", type=Path,
                        help="Use this trusted known_hosts file for the SSH proxy")


def proxy_options(proxy):
    if not proxy:
        return [], None
    # Explicit SOCKS, with no inherited environment bypass for the selected source route.
    env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
    return ["--proxy", proxy, "--downloader", "native"], env


@contextmanager
def ssh_proxy(destination=None, known_hosts=None):
    if not destination:
        yield None
        return
    if destination.startswith("-") or any(char.isspace() for char in destination):
        raise ValueError("SSH proxy must be a host or [user@]host, without command-line options")

    with tempfile.TemporaryDirectory(prefix="music-ssh-") as temporary:
        control = Path(temporary) / "control"
        options = [
            "ssh", "-MNT", "-S", str(control),
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
            "-o", "ControlPersist=no", "-o", "ClearAllForwardings=yes",
            "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "PermitLocalCommand=no",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
        ]
        if known_hosts is not None:
            options.extend(["-o", f"UserKnownHostsFile={known_hosts.resolve(strict=True)}"])
        with tempfile.TemporaryFile() as log:
            process = subprocess.Popen([*options, "--", destination], stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=log)
            try:
                deadline = time.monotonic() + 12
                while not control.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not control.exists() or process.poll() is not None:
                    log.seek(0)
                    detail = log.read(3000).decode(errors="replace").strip()
                    raise OSError(f"SSH proxy setup failed for {destination}: {detail or 'connection timed out'}")
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1", 0))
                    port = listener.getsockname()[1]
                configured = subprocess.run(
                    ["ssh", "-F", "/dev/null", "-S", str(control), "-O", "forward",
                     "-D", f"127.0.0.1:{port}", "--", destination],
                    capture_output=True, text=True, timeout=8,
                )
                if configured.returncode:
                    raise OSError(f"SSH proxy could not start its local listener: {configured.stderr.strip()}")
                yield f"socks5h://127.0.0.1:{port}"
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
