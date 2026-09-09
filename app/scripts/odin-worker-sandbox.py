#!/usr/bin/env python3
"""Start the ODIN simulation worker inside a minimal Bubblewrap filesystem."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path


def main() -> int:
    secret=os.environ.get("ODIN_WORKER_SECRET","")
    if len(secret)<32:
        raise SystemExit("ODIN_WORKER_SECRET must contain at least 32 characters")
    host=os.environ.get("ODIN_WORKER_HOST","127.0.0.1")
    ipaddress.ip_address(host)
    port=int(os.environ.get("ODIN_WORKER_PORT","8765"))
    if not 1024<=port<=65535:
        raise SystemExit("ODIN_WORKER_PORT must be between 1024 and 65535")

    app=Path(os.environ.get("ODIN_WORKER_APP_DIR","/home/the_founder/.local/share/odin-lineforge-nfl/app")).resolve()
    venv=Path(os.environ.get("ODIN_WORKER_VENV","/home/the_founder/.local/share/odin-lineforge-nfl/venv")).resolve()
    if not (app/"src"/"odin_nfl").is_dir() or not (venv/"bin"/"python").exists():
        raise SystemExit("ODIN worker runtime is incomplete")

    secret_fd=os.memfd_create("odin-worker-secret",os.MFD_CLOEXEC)
    os.write(secret_fd,secret.encode("utf-8"))
    os.lseek(secret_fd,0,os.SEEK_SET)
    os.set_inheritable(secret_fd,True)
    command=[
        "/usr/bin/bwrap",
        "--unshare-all","--share-net","--die-with-parent","--new-session","--cap-drop","ALL",
        "--ro-bind","/usr","/usr",
        "--ro-bind","/lib","/lib",
        "--ro-bind","/lib64","/lib64",
        "--proc","/proc",
        "--dev","/dev",
        "--tmpfs","/tmp",
        "--dir","/run",
        "--dir","/home",
        "--ro-bind",str(app),"/app",
        "--ro-bind",str(venv),"/venv",
        "--file",str(secret_fd),"/run/odin-worker-secret",
        "--chdir","/app",
        "--clearenv",
        "--setenv","HOME","/nonexistent",
        "--setenv","PATH","/venv/bin:/usr/bin:/bin",
        "--setenv","PYTHONPATH","/app/src",
        "--setenv","ODIN_WORKER_HOST",host,
        "--setenv","ODIN_WORKER_PORT",str(port),
        "--setenv","ODIN_WORKER_SECRET_FILE","/run/odin-worker-secret",
        "/venv/bin/python","-m","odin_nfl","worker",
    ]
    os.execve(command[0],command,{"PATH":"/usr/bin:/bin"})
    return 1


if __name__=="__main__":
    raise SystemExit(main())
