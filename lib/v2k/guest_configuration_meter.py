# Copyright 2027 ABLECLOUD. Licensed under the Apache License, Version 2.0.
"""Meter a single private base copy. No source credentials or paths in samples."""
import collections
import contextlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time


class Writes:
    """Match completed writes, including out-of-order replies, by connection and id."""
    request = re.compile(rb"connection=(\d+) Write id=(\d+) offset=\S+ count=(\S+) ")
    reply = re.compile(rb"connection=(\d+) \.\.\.Write id=(\d+) return=(-?\d+)")

    def __init__(self):
        self.pending = {}
        self.total = 0
        self.partial = b""

    def feed(self, data):
        lines = (self.partial + data).split(b"\n")
        self.partial = lines.pop()
        for line in lines:
            match = self.request.search(line)
            if match:
                self.pending[match[1], match[2]] = int(match[3], 0)
                continue
            match = self.reply.search(line)
            if match:
                size = self.pending.pop((match[1], match[2]), 0)
                if match[3] == b"0":
                    self.total += size
        return self.total


class Samples:
    def __init__(self, directory, index, attempt):
        self.path = directory / f"transfer-{index}.json"
        self.identity = dict(disk=index, attempt=attempt)
        self.window = collections.deque([(time.monotonic_ns(), 0)])

    def publish(self, count, active):
        now = time.monotonic_ns()
        while len(self.window) > 1 and now - self.window[1][0] >= 5000000000:
            self.window.popleft()
        start, prev = self.window[0]
        self.window.append((now, count))
        elapsed = now - start
        rate = (count - prev) * 1000000000 // elapsed if active and elapsed >= 500000000 else None
        sample = dict(self.identity, bytes=count, bytespersecond=rate, active=active,
                      sampledms=time.time_ns() // 1000000, windowms=elapsed // 1000000)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as tmp:
            json.dump(sample, tmp)
        os.replace(tmp.name, self.path)


@contextlib.contextmanager
def child(args):
    proc = subprocess.Popen(args)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def ready(proc, sock):
    for _ in range(200):
        if proc.poll() is not None:
            raise RuntimeError("transfer endpoint exited")
        if sock.is_socket():
            return
        time.sleep(.05)
    raise TimeoutError("transfer endpoint not ready")


@contextlib.contextmanager
def destination(target, fmt):
    # KRBD may return a udev alias (/dev/rbd/<pool>/<image>). Only use
    # the canonical device name for sysfs. Keep the copier on its original path.
    path = Path(target).resolve(strict=True)
    if path.is_block_device() and re.fullmatch(r"rbd\d+", path.name):
        # This device maps only the private staging image for this attempt.
        stat = Path("/sys/class/block") / path.name / "stat"

        def written():
            return int(stat.read_text().split()[6]) * 512

        initial = written()
        yield target, lambda: written() - initial
        return
    if not path.is_file() or fmt not in ("qcow2", "raw"):
        raise ValueError("expected a prepared image")
    with tempfile.TemporaryDirectory(prefix="mold-meter-", dir="/tmp") as temp:
        root = Path(temp)
        backend, front, log = root / "dst", root / "io", root / "writes"
        log.touch(mode=0o600)
        with child(["qemu-nbd", "--persistent", "--format", fmt, "--socket", str(backend), target]) as disk:
            ready(disk, backend)
            with child(["nbdkit", "-f", "-U", str(front), "--filter=log", "nbd",
                        "socket=" + str(backend), "logfile=" + str(log)]) as relay:
                ready(relay, front)
                writes = Writes()
                with log.open("rb") as stream:
                    yield "nbd+unix:///?socket=" + str(front), lambda: writes.feed(stream.read())


def main(workdir, index, attempt, target, fmt, *command):
    with destination(target, fmt) as (output, read):
        samples = Samples(Path(workdir), int(index), int(attempt))
        samples.publish(0, True)
        with child([*command, output]) as copier:
            try:
                while True:
                    try:
                        return copier.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        samples.publish(read(), True)
            finally:
                samples.publish(read(), False)


def summary(directory):
    rows = []
    for path in directory.glob("transfer-*.json"):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
            continue
        row = json.loads(path.read_text())
        if path.name != f"transfer-{row['disk']}.json":
            continue
        rows.append(row)
    if not rows:
        return None
    active = [r for r in rows if r["active"]]
    latest = max(rows, key=lambda r: r["sampledms"])
    age = time.time_ns() // 1000000 - min(r["sampledms"] for r in active or [latest])
    rate = None
    if active and 0 <= age <= 3000 and all(r["bytespersecond"] is not None for r in active):
        rate = sum(r["bytespersecond"] for r in active)
    return dict(bytes=sum(r["bytes"] for r in rows), bytespersecond=rate,
                sampledms=latest["sampledms"], active=len(active), disks=len(rows))


if __name__ == "__main__":
    if sys.argv[1] == "--summary":
        try:
            print(json.dumps(summary(Path(sys.argv[2]))))
        except (OSError, ValueError, TypeError, KeyError):
            print("null")
        sys.exit(0)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    sys.exit(main(*sys.argv[1:]))
