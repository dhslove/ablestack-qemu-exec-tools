# Copyright 2027 ABLECLOUD. Licensed under the Apache License, Version 2.0.
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib" / d) for d in ("v2k", "n2k")]
import guest_configuration_stage as stages
import guest_configuration_macs as macs
import guest_configuration_prepare as prepare
import nutanix_guest_configuration as nutanix


class Cutover(unittest.TestCase):
    def test_mac_policy(self):
        old, new = "00:50:56:11:22:33", "02:00:00:11:22:33"
        nic = {"network_id": "net", "mac": old}
        self.assertEqual(macs.bind([nic.copy()], {}, []), [nic])
        rule = {"network": "net", "sourcemac": old, "targetmac": new}
        bound = macs.bind([nic.copy()], {"4000": rule}, [])
        self.assertEqual(bound, [dict(nic, source_mac=old, mac=new)])
        self.assertEqual(macs.bind([nic.copy()], {}, bound), bound)
        for bad in [dict(rule, network="wrong"), dict(rule, targetmac=old),
                    dict(rule, targetmac="01:00:00:00:00:01")]:
            with self.assertRaises(ValueError):
                macs.bind([nic.copy()], {"4000": bad}, [])

    def test_govc_shutdown_flag(self):
        script = """
source lib/v2k/vmware_govc.sh
v2k_require_govc_env() { :; }
jq() { echo test; }
v2k_govc() { if [[ $2 == -h ]]; then echo "  -s=false"; else echo "$@"; fi; }
v2k_vmware_vm_shutdown_guest_best_effort manifest
"""
        self.assertEqual(subprocess.check_output(["bash", "-c", script], cwd=ROOT, text=True).strip(),
                         "vm.power -s test")

    def test_archive_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "assets.json").write_text("{}")
            cache = root / "cache"
            cache.mkdir()
            for name in ("kernel", "initrd", "root"):
                (cache / name).write_text(name)
            info = {"version": "1.58.1", "archive_sha256":
                    "6779ce3fc820a28c1607729892e53a1ba418be4480f52e0457bb381eab408a72",
                    "files": {file.name: prepare.file_sha(file) for file in cache.iterdir()}}
            (cache / "assets.json").write_text(json.dumps(info))
            with patch.object(prepare, "resolve_appliance", return_value=cache):
                self.assertEqual(prepare.windows_appliance(root), cache)

    def test_winrm_error(self):
        self.assertIn("SOURCE_WINRM_RUNTIME_INCOMPATIBLE",
                      nutanix.source_error(ValueError("unsupported hash type md4")))

    def test_cutover_stage(self):
        events = [json.dumps({"event": "shutdown_source_start"})]
        self.assertEqual(stages.display({}, events), "shutdown_source")
        events.append(json.dumps({"phase": "sync.final", "event": "disk_start"}))
        self.assertEqual(stages.display({}, events), "final_sync")
        events.append(json.dumps({"event": "cloud_winpe_bootstrap_requested"}))
        self.assertEqual(stages.display({}, events), "winpe")
        cloud = {"checkpoint": {"stage": "data-attached"}}
        self.assertEqual(stages.display(cloud, events), "data-attached")
        events.extend([json.dumps({"event": "target_start_requested"}), "{"])
        self.assertEqual(stages.display(cloud, events), "start_vm")
        cloud["checkpoint"]["stage"] = "guest-config-pending"
        self.assertEqual(stages.display(cloud, events), "guest-config-pending")
        self.assertEqual(stages.display({"complete": True}, events), "")

    def test_base_converter_uses_current_attempt_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "logs").mkdir()
            manifest = {"disks": [{"disk_id": "a", "size_bytes": 6400}, {"disk_id": "b", "size_bytes": 800}]}
            for event, prefix, progress in [("transfer_attempt_start", "nbdkit_", "25%"),
                                             ("file_copy_start", "", "(25.00/100%)")]:
                events = [json.dumps(dict(phase="sync.base", event=event, disk="a", payload={"attempt": 2}))]
                path = root / "logs" / (prefix + "base_0_attempt_2.log")
                self.assertIsNone(stages.logical_base(manifest, events, root))
                path.write_text("ignored 89%"+chr(13)+progress)
                sample = stages.logical_base(manifest, events, root)
                self.assertEqual((sample["done_bytes"], sample["total_bytes"], sample["percent"]), (1600, 7200, 22))
