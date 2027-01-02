# Copyright 2027 ABLECLOUD. Licensed under the Apache License, Version 2.0.
"""Bind Mold replacements to the original NIC and freeze across phases."""
import json
import os
import re
import sys


def bind(nics, selection, previous):
    frozen = {(n["network_id"], n["source_mac"]): n["mac"]
              for n in previous if "source_mac" in n}
    wanted = {}
    for item in selection.values():
        if "targetmac" not in item:
            continue
        key = (item["network"], item["sourcemac"].lower())
        target = item["targetmac"].lower()
        if (key in wanted or not re.fullmatch(r"[0-9a-f][02468ace](:[0-9a-f]{2}){5}", target)
                or target == "00:00:00:00:00:00" or target == key[1]):
            raise ValueError("Invalid Cloud MAC replacement")
        wanted[key] = target
    if frozen and wanted and frozen != wanted:
        raise ValueError("Cloud MAC replacement changed during migration")
    pending = wanted or frozen
    for nic in nics:
        key = (nic["network_id"], nic["mac"])
        if key in pending:
            nic["source_mac"] = nic["mac"]
            nic["mac"] = pending.pop(key)
    if pending or len({n["mac"] for n in nics}) != len(nics):
        raise ValueError("Ambiguous Cloud NIC replacement")
    return nics


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as stream:
        cloud = json.load(stream)["target"]["cloud"]
    print(json.dumps(bind(json.load(sys.stdin),
                          json.loads(os.environ.get("MIGRATION_CLOUD_NIC_SELECTION") or "{}"),
                          cloud.get("nic_mappings", []))))
