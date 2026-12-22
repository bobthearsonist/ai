"""Stand-in agent client: runs commands as its own children, on request.

One JSON object per stdin line. ``{"id", "argv", "env"?, "stdin"?, "timeout"?}``
starts a command and is answered with ``{"id", "rc", "out", "err"}`` once it ends;
``{"id", "kill": <id>}`` kills that command's process. Commands run concurrently.
Closing stdin kills every remaining child and exits.
Its children join the ledger as this process's, whatever real agent client runs the tests.
"""
import json
import os
import subprocess
import sys
import threading

FLAGS = 0x08000000 if os.name == "nt" else 0


def main():
    source = sys.stdin.buffer
    sink = sys.stdout.buffer
    lock = threading.Lock()
    children = {}
    os.environ["RESOURCE_LEDGER_CLIENT_PID"] = str(os.getpid())

    def reply(body):
        with lock:
            sink.write((json.dumps(body) + "\n").encode("utf-8"))
            sink.flush()

    def finish(ident, child, text, timeout):
        try:
            out, err = child.communicate(text, timeout=timeout)
        except subprocess.TimeoutExpired:
            child.kill()
            out, err = child.communicate()
            err += b"\nstand-in: command timed out"
        children.pop(ident, None)
        reply({"id": ident, "rc": child.returncode, "out": out.decode("utf-8", "replace"),
               "err": err.decode("utf-8", "replace")})

    for line in iter(source.readline, b""):
        request = json.loads(line)
        ident = request["id"]
        if "kill" in request:
            target = children.get(request["kill"])
            if target is not None:
                target.kill()
                target.wait()
            reply({"id": ident, "killed": target is not None})
            continue
        try:
            child = subprocess.Popen(
                request["argv"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={**os.environ, **request.get("env", {})}, creationflags=FLAGS)
        except OSError as error:
            reply({"id": ident, "rc": None, "out": "", "err": str(error)})
            continue
        children[ident] = child
        threading.Thread(target=finish, daemon=True, args=(
            ident, child, request.get("stdin", "").encode("utf-8"), request.get("timeout", 30))).start()

    for child in list(children.values()):
        child.kill()


if __name__ == "__main__":
    main()
