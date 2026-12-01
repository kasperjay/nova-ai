"""Validate homelab plans and prove changes require an on-screen confirmation."""
import unittest
from unittest.mock import patch
from plugins import homelab_admin as h
from core import confirm

class HomelabTests(unittest.TestCase):
    def tearDown(self):
        confirm.resolve(False)
        confirm.bind(None, None)

    def test_names_and_vm_ids_are_validated(self):
        for name in ("../media", "-x", "jellyfin; shutdown now", ""):
            with self.assertRaises(ValueError):
                h._plan({"action": "container_restart", "name": name})
        for vmid in (True, -1, "600; reboot", 1):
            with self.assertRaises(ValueError):
                h._plan({"action": "vm_start", "vmid": vmid})

    def test_structured_commands(self):
        target, args, title = h._plan({"action": "stack_up", "name": "media"})
        self.assertEqual(target, "core")
        self.assertEqual(args, ["docker", "compose", "--project-directory", "/opt/stacks/media", "up", "-d"])
        target, args, title = h._plan({"action": "vm_shutdown", "vmid": 600})
        self.assertEqual((target, args), ("proxmox", ["qm", "shutdown", "600"]))

    def test_headless_and_model_claims_cannot_confirm(self):
        with patch.object(h, "_ssh") as ssh:
            reply = h.run({"action": "container_restart", "name": "jellyfin", "confirmed": True})
            self.assertIn("No change made", reply)
            ssh.assert_not_called()

    def test_every_mutation_is_gated_and_cancel_is_safe(self):
        confirm.bind(lambda title, detail: None, lambda: None)
        with patch.object(h, "_ssh") as ssh:
            for action in h.MUTATIONS:
                reply = h.run({"action": action, "name": "jellyfin", "vmid": 600},
                              player=object())
                self.assertIn("CONFIRMATION_PENDING", reply, action)
                ssh.assert_not_called()
                confirm.resolve(False)
                ssh.assert_not_called()

    def test_unbound_ui_refuses_changes(self):
        confirm.bind(None, None)
        with patch.object(h, "_ssh") as ssh:
            reply = h.run({"action": "vm_start", "vmid": 600}, player=object())
            self.assertIn("have not done it", reply)
            ssh.assert_not_called()

    def test_read_operation_works_without_a_confirmation(self):
        with patch.object(h, "_ssh", return_value="core: healthy") as ssh:
            self.assertIn("healthy", h.run({"action": "status"}))
            ssh.assert_called_once()

if __name__ == "__main__":
    unittest.main()
