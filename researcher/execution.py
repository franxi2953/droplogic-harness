"""Tools run only inside the researcher container, never in Dashboard."""
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
import uuid


def schema(name, description, properties, required):
    return {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required, "additionalProperties": False}}


S = {"type": "string"}
TOOLS = [
    schema("list_files", "List a directory in the container. /sources contains read-only experiment data; /runs contains all analysis sessions.", {"path": S}, ["path"]),
    schema("read_file", "Read UTF-8 text, with offset and limit in characters; use Python via exec for binary/scientific files.", {"path": S, "offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": 30000}}, ["path"]),
    schema("write_file", "Write a text file inside the container. Save reports and figures in the current session artifacts directory.", {"path": S, "content": S}, ["path", "content"]),
    schema("exec", "Run bash in the container. Long commands return a process_id; poll with process. Python/scipy/pandas and shell tools are available. No host execution.", {"command": S, "cwd": S, "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 3600}}, ["command"]),
    schema("process", "Poll a command, send stdin, or stop its process group. Output is incremental.", {"process_id": S, "stdin": S, "stop": {"type": "boolean"}}, ["process_id"]),
]


class Execution:
    def __init__(self, workspace, permission, cancel, timeout=600):
        self.workspace, self.permission, self.cancel = Path(workspace), permission, cancel
        self.timeout = timeout
        self.processes = {}

    def path(self, value):
        path = Path(value)
        return path if path.is_absolute() else self.workspace / path

    def call(self, name, arguments):
        if name not in {t["name"] for t in TOOLS}:
            raise ValueError("Unknown tool")
        if self.permission == "read" and name not in {"list_files", "read_file"}:
            raise PermissionError("Read-only session: execution and writing are disabled")
        if self.cancel.is_set():
            raise InterruptedError("Cancelled")
        if name == "list_files":
            path = self.path(arguments["path"])
            return [{"name": p.name, "directory": p.is_dir()} for p in sorted(path.iterdir())[:1000]]
        if name == "read_file":
            with self.path(arguments["path"]).open(encoding="utf-8", errors="replace") as f:
                # Read in bounded chunks so a model cannot allocate a huge buffer.
                offset = max(0, min(int(arguments.get("offset", 0)), 10000000))
                while offset:
                    chunk = f.read(min(offset, 30000))
                    offset -= len(chunk)
                    if not chunk:
                        break
                return f.read(max(1, min(int(arguments.get("limit", 12000)), 30000)))
        if name == "write_file":
            path = self.path(arguments["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(arguments["content"], encoding="utf-8")
            return {"written": str(path)}
        if name == "exec":
            if os.environ.get("RESEARCHER_CONTAINER") != "1" or not Path("/.dockerenv").exists():
                raise RuntimeError("Shell execution requires the researcher Docker container")
            ident = uuid.uuid4().hex
            p = subprocess.Popen(["/bin/bash", "-lc", arguments["command"]], cwd=self.path(arguments.get("cwd", ".")),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
            item = {"process": p, "buffer": bytearray(), "lock": threading.Lock(), "expired": False, "done": threading.Event(), "dropped": 0}
            self.processes[ident] = item
            os.set_blocking(p.stdin.fileno(), False)
            def read():
                while chunk := p.stdout.read1(4096):
                    with item["lock"]:
                        item["buffer"].extend(chunk)
                        # Bound output even when the model never polls.
                        if len(item["buffer"]) > 100000:
                            item["dropped"] += len(item["buffer"]) - 100000
                            del item["buffer"][:-100000]
                item["done"].set()
            threading.Thread(target=read, daemon=True).start()
            duration = max(1, min(int(arguments.get("timeout_seconds", self.timeout)), 3600))
            def watchdog():
                deadline = time.monotonic() + duration
                while p.poll() is None:
                    if self.cancel.wait(.2) or time.monotonic() > deadline:
                        item["expired"] = True
                        self.kill(p)
                        break
            threading.Thread(target=watchdog, daemon=True).start()
            item["done"].wait(1)
            return self.call("process", {"process_id": ident})
        item = self.processes[arguments["process_id"]]
        p = item["process"]
        if arguments.get("stop"):
            self.kill(p)
        if arguments.get("stdin") and p.poll() is None:
            try:
                written = os.write(p.stdin.fileno(), arguments["stdin"].encode()[:4096])
            except BlockingIOError:
                written = 0
        else:
            written = 0
        item["done"].wait(.5)
        with item["lock"]:
            output = bytes(item["buffer"][:30000]).decode("utf-8", errors="replace")
            del item["buffer"][:30000]
            more = bool(item["buffer"])
            dropped = item["dropped"]
            item["dropped"] = 0
        return {"process_id": arguments["process_id"], "exit_code": p.poll(), "output": output, "stdin_bytes_written": written, "more_output": more, "dropped_output_bytes": dropped, "timed_out_or_cancelled": item["expired"]}

    @staticmethod
    def kill(p):
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()

    def close(self):
        for item in self.processes.values():
            self.kill(item["process"])
            item["done"].wait(2)
            for stream in (item["process"].stdin, item["process"].stdout):
                stream.close()
