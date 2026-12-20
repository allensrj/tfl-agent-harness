"""Run a local CLI host under OS file restrictions, with a single-study stdio broker."""
from __future__ import annotations

import json
import os
from pathlib import Path
import select
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading

from .project import HARNESS_ROOT, Project


def relay(path):
    """Only forward the MCP byte stream. No commands or paths are supplied to the broker."""
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(path)
        readers = [sys.stdin.buffer, conn]
        while True:
            ready, _, _ = select.select(readers, [], [])
            if conn in ready:
                block = conn.recv(65536)
                if not block:
                    return 0
                sys.stdout.buffer.write(block)
                sys.stdout.buffer.flush()
            if sys.stdin.buffer in ready:
                block = os.read(sys.stdin.fileno(), 65536)
                if block:
                    conn.sendall(block)
                else:
                    conn.shutdown(socket.SHUT_WR)
                    readers.remove(sys.stdin.buffer)


def restricted_command(project, command):
    private = {project.paths["data"], project.root / "data", project.state}
    readonly = {project.config_path, *project.paths.values(), HARNESS_ROOT / "harness",
                HARNESS_ROOT / "scripts", HARNESS_ROOT / ".venv"}
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        policy = ["(version 1)", "(allow default)"]
        for operation, folders in [("file-read*", private), ("file-write*", private | readonly)]:
            for path in sorted(folders):
                policy.append(f"(deny {operation} (subpath {json.dumps(str(path), ensure_ascii=False)}))")
        return ["/usr/bin/sandbox-exec", "-p", "\n".join(policy), *command]
    if sys.platform == "linux" and (bwrap := shutil.which("bwrap")):
        args = [bwrap, "--die-with-parent", "--unshare-pid", "--bind", "/", "/", "--proc", "/proc"]
        for path in sorted(readonly - private):
            if path.exists():
                args.extend(["--ro-bind", str(path), str(path)])
        for path in sorted(private):
            args.extend(["--tmpfs", str(path), "--remount-ro", str(path)])
        return [*args, "--", *command]
    raise ValueError("当前平台没有可用的进程隔离工具，已停止启动。")


def run_isolated(study, host, command, *, open_browser):
    project = Project(study)
    if not command or Path(command[0]).name == "open":
        raise ValueError("隔离模式需要直接启动前台 CLI，请在 -- 后指定宿主命令。")
    restricted = restricted_command(project, command)
    backend = [sys.executable, "-B", "-m", "harness.mcp_server", "--study", str(project.root), "--host", host]
    if open_browser:
        backend.append("--open-browser")

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            env = {**os.environ, "PYTHONPATH": str(HARNESS_ROOT), "TFL_LOCK_INPUTS": "1"}
            env.pop("TFL_STDIO_SOCKET", None)
            subprocess.run(backend, cwd=HARNESS_ROOT, env=env, stdin=self.request, stdout=self.request,
                           stderr=subprocess.DEVNULL, check=False)

    with tempfile.TemporaryDirectory(prefix="tfl-", dir="/tmp") as tmp:
        path = str(Path(tmp) / "mcp.sock")
        with socketserver.ThreadingUnixStreamServer(path, Handler) as server:
            server.daemon_threads = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = {**os.environ, "TFL_STDIO_SOCKET": path, "TFL_SOCKET_STUDY": str(project.root)}
                return subprocess.call(restricted, cwd=project.root, env=env)
            finally:
                server.shutdown()
                thread.join()
