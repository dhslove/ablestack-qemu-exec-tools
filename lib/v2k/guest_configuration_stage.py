# Copyright 2027 ABLECLOUD. Licensed under the Apache License, Version 2.0.
"""Read-only cutover display hints. Never advance workflow or resume state."""
import json
import os
import re
from pathlib import Path
import sys

EVENTS = {
    "shutdown_guest_start": "shutdown_source",
    "shutdown_source_start": "shutdown_source",
    "shutdown_guest_unsupported_fallback_poweroff": "poweroff_fallback",
    "shutdown_guest_timeout_fallback_poweroff": "poweroff_fallback",
    "shutdown_source_done": "source_off",
    "shutdown_guest_done": "source_off",
    "final_snapshot_start": "final_snap",
    "final_sync_start": "final_sync",
    "final_sync_done": "final_copied",
    "cloud_winpe_bootstrap_requested": "winpe",
    "cloud_winpe_bootstrap_done": "winpe_done",
    "integrity_verified": "integrity_verified",
    "target_start_requested": "start_vm",
}


def display(cloud, events):
    if cloud.get("complete"):
        return ""
    checkpoint = (cloud.get("checkpoint") or {}).get("stage")
    if checkpoint in ("vm-started", "guest-config-pending", "vm-start-failed"):
        return checkpoint
    for line in reversed(events):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        event = item.get("event")
        if event == "target_start_requested":
            return "start_vm"
        if checkpoint in ("root-import-submitted", "root-imported", "vm-deploy-submitted",
                          "vm-deployed", "nic-verified", "root-ready", "data-imported",
                          "data-attached", "data-import-submitted"):
            return checkpoint
        if item.get("phase") == "sync.final":
            return "final_copied" if event == "patch_round_committed" else "final_sync"
        if event in EVENTS:
            return EVENTS[event]
    return ""


def logical_base(manifest, events, workdir):
    """Use only the latest converter attempt. Never count preallocation."""
    disks = manifest.get("disks") or []
    if not disks or any(not isinstance(d.get("size_bytes"), int) or d["size_bytes"] <= 0 for d in disks):
        return None
    total = sum(d["size_bytes"] for d in disks)
    done = sum(d["size_bytes"] for d in disks if d.get("transfer", {}).get("base_done"))
    for line in reversed(events):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("phase") != "sync.base":
            continue
        event = item.get("event")
        if event not in ("transfer_attempt_start", "rbd_staging_copy_start", "file_copy_start"):
            break
        attempt = (item.get("detail") or item.get("payload") or {}).get("attempt")
        if not isinstance(attempt, int) or attempt < 1:
            break
        for index, disk in enumerate(disks):
            if disk.get("disk_id") != (item.get("disk_id") or item.get("disk")):
                continue
            if disk.get("transfer", {}).get("base_done"):
                break
            prefix = "nbdkit_" if event == "transfer_attempt_start" else ""
            path = workdir / "logs" / f"{prefix}base_{index}_attempt_{attempt}.log"
            if not path.is_file() or path.is_symlink():
                break
            with path.open("rb") as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 16384))
                samples = re.findall(rb"(?:^|[\r\n])\s*(?:\(([0-9]{1,3}(?:\.[0-9]+)?)/100%\)|(?:[^\x00-\x7f]+\s*)?([0-9]{1,3})%)", stream.read())
            if samples:
                value = float(samples[-1][0] or samples[-1][1])
                if 0 < value < 100:
                    done += int(disk["size_bytes"] * value / 100)
            break
        break
    if 0 < done < total:
        return dict(mode="base-logical", kind="logical", done_bytes=done,
                    total_bytes=total, percent=100 * done // total)
    return None


if __name__ == "__main__":
    try:
        with open(sys.argv[1], encoding="utf8") as f:
            manifest = json.load(f)
            runtime = manifest.get("runtime") or {}
            cloud = runtime.get("cloud") or {}
            guest = runtime.get("guest_configuration") or {}
        if (not cloud.get("complete") and guest.get("status") == "PENDING"
                and guest.get("reason") == "WINDOWS_NETWORK_ADDRESS_PENDING"):
            print("guest_address_pending")
            sys.exit(0)
        with open(sys.argv[2], "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 65536))
            lines = f.readlines()
        if not manifest.get("phases", {}).get("base_sync", {}).get("done"):
            progress = logical_base(manifest, lines, Path(sys.argv[1]).parent)
            if progress:
                print(json.dumps(progress))
                sys.exit(0)
        print(display(cloud, lines))
    except (OSError, ValueError, TypeError, AttributeError):
        # Polls may race a manifest update or cleanup. Keep the old label.
        pass
