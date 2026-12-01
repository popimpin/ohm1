"""Windows-native self-signed TLS certificates for the Ohm1 phone link."""
from __future__ import annotations

import getpass
import hashlib
import os
import shutil
import ssl
import subprocess
from pathlib import Path


def restrict_to_user(path: Path) -> None:
    """Restrict a secret file to the current user (0600 on POSIX, ACLs on Windows)."""
    if os.name != "nt":
        os.chmod(path, 0o600)
        return
    username = os.environ.get("USERNAME") or getpass.getuser()
    subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{username}:F"],
        check=True,
        capture_output=True,
        text=True,
    )


def private_dir(path) -> None:
    """Create Ohm1's settings folder private (0700 on POSIX), and tighten it if it already exists looser.

    Everything Ohm1 keeps lives under this one folder; on a fresh Ubuntu user it came out 0775 (2026-11-28).
    Windows: the folder sits in the user's profile, which is already private - unchanged."""
    p = os.fspath(path)
    os.makedirs(p, exist_ok=True)
    if os.name != "nt":
        os.chmod(p, 0o700)


def ensure_cert(state_dir: Path) -> dict:
    # Use os.path/os.makedirs so mocking os.name='posix' on Windows doesn't trip pathlib.PosixPath.
    tls_dir = os.path.join(os.fspath(state_dir), "tls")
    cert_path = os.path.join(tls_dir, "cert.pem")
    key_path = os.path.join(tls_dir, "key.pem")
    if not os.path.exists(cert_path) or not os.path.exists(key_path):
        os.makedirs(tls_dir, exist_ok=True)
        if os.name == "nt":
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "make_cert.ps1")
            subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    script,
                    "-OutDir",
                    tls_dir,
                ],
                check=True,
                capture_output=True,
                text=True,
            )
        else:
            openssl = shutil.which("openssl")
            if not openssl:
                raise RuntimeError(
                    "Ohm1 needs openssl to make its phone-link certificate. Install it: sudo apt install openssl"
                )
            subprocess.run(
                [
                    openssl,
                    "req",
                    "-x509",
                    "-newkey",
                    "ec",
                    "-pkeyopt",
                    "ec_paramgen_curve:prime256v1",
                    "-nodes",
                    "-keyout",
                    key_path,
                    "-out",
                    cert_path,
                    "-days",
                    "3650",
                    "-subj",
                    "/CN=Ohm1 PC",
                    "-addext",
                    "subjectAltName=DNS:localhost,IP:127.0.0.1",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
    try:
        cert_obj: Path | str = Path(cert_path)
        key_obj: Path | str = Path(key_path)
    except NotImplementedError:
        cert_obj = cert_path
        key_obj = key_path
    restrict_to_user(key_obj)
    with open(cert_path, "r", encoding="ascii") as fh:
        der = ssl.PEM_cert_to_DER_cert(fh.read())
    return {"cert": cert_obj, "key": key_obj, "pin": hashlib.sha256(der).hexdigest()}
