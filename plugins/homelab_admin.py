"""Structured homelab controls over SSH, with a human gate for every change."""
from __future__ import annotations
import json
import re
import shlex
import subprocess
import threading
from datetime import datetime
from memory.config_manager import get_plugin_config
from core import confirm

ACTIONS = (
    "status", "containers", "container_status", "container_logs",
    "container_start", "container_stop", "container_restart",
    "stacks", "stack_status", "stack_up", "stack_restart", "stack_pull",
    "vms", "vm_status", "vm_start", "vm_shutdown", "vm_reboot", "vm_snapshot",
)
MUTATIONS = frozenset((
    "container_start", "container_stop", "container_restart",
    "stack_up", "stack_restart", "stack_pull",
    "vm_start", "vm_shutdown", "vm_reboot", "vm_snapshot",
))
PLUGIN = {
    "name": "homelab_admin",
    "description": (
        "Check Kas's homelab: Docker containers and Compose stacks on core, "
        "and Proxmox VMs on krashMox. Start, stop, restart or update named "
        "services and manage VMs. Every change requires the user to press "
        "CONFIRM on the HUD; never claim a pending change has happened. "
        "Use this instead of general desktop automation for homelab requests."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": list(ACTIONS)},
            "target": {"type": "STRING", "enum": ["core", "proxmox"]},
            "name": {"type": "STRING", "description": "Exact container or stack name."},
            "vmid": {"type": "INTEGER", "description": "Proxmox VM ID."},
        },
        "required": ["action"],
    },
}
PLUGIN_SETTINGS = {
    "namespace": "homelab",
    "title": "Homelab - core and Proxmox",
    "fields": [
        {"key": "core_ssh", "label": "Core SSH host or alias", "type": "text", "default": "core"},
        {"key": "proxmox_ssh", "label": "Proxmox SSH user@host", "type": "text",
         "default": "root@192.168.137.69"},
        {"key": "ssh_key", "label": "Optional SSH private-key path (never the key itself)",
         "type": "text", "default": ""},
    ],
}
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_SAFE_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,253}\Z")


def _name(value):
    if not isinstance(value, str) or not _SAFE_NAME.fullmatch(value) or ".." in value:
        raise ValueError("Provide an exact container or stack name using letters, digits, hyphens or underscores.")
    return value


def _plan(parameters):
    action = parameters.get("action", "status")
    if action not in ACTIONS:
        raise ValueError("Unsupported homelab action.")
    target = "proxmox" if action.startswith("vm") else parameters.get("target", "core")
    if target not in ("core", "proxmox"):
        raise ValueError("Target must be core or proxmox.")
    if action.startswith(("container", "stack")) and target != "core":
        raise ValueError("Docker actions belong to core.")
    if target == "proxmox":
        if action in ("status", "vms"):
            return target, ["pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json"], "Proxmox VM inventory"
        vmid = parameters.get("vmid")
        if isinstance(vmid, bool) or not str(vmid).isdigit() or not 100 <= int(vmid) <= 999999999:
            raise ValueError("Provide a valid Proxmox VM ID (100 or higher).")
        vmid = str(int(vmid))
        if action == "vm_status":
            return target, ["qm", "status", vmid, "--verbose"], f"VM {vmid} status"
        if action == "vm_snapshot":
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            return target, ["qm", "snapshot", vmid, "nova-" + stamp], f"Create snapshot of VM {vmid}"
        if action in ("vm_start", "vm_shutdown", "vm_reboot"):
            verb = action[3:]
            return target, ["qm", verb, vmid], f"{verb.capitalize()} VM {vmid}"
        raise ValueError("That action does not apply to Proxmox.")
    if action == "status":
        return target, ["docker", "info", "--format",
            "Host={{.Name}}; containers={{.Containers}}; running={{.ContainersRunning}}; CPUs={{.NCPU}}; memory={{.MemTotal}} bytes"], "Core Docker health"
    if action == "containers":
        return target, ["docker", "ps", "-a", "--format",
            "{{.Names}} | {{.Status}} | {{.Image}}"], "Core containers"
    if action == "stacks":
        return target, ["docker", "compose", "ls", "--all"], "Core Compose stacks"
    name = _name(parameters.get("name"))
    if action == "container_status":
        return target, ["docker", "inspect", "--format", "{{json .State}}", name], f"{name} status"
    if action == "container_logs":
        return target, ["docker", "logs", "--tail", "80", name], f"{name} recent logs"
    if action.startswith("container_"):
        return target, ["docker", action.removeprefix("container_"), name], f"{action.removeprefix('container_').capitalize()} container {name}"
    if action.startswith("stack_"):
        verbs = {"stack_status": ["ps", "-a"], "stack_up": ["up", "-d"],
                 "stack_restart": ["restart"], "stack_pull": ["pull"]}
        return target, ["docker", "compose", "--project-directory",
            "/opt/stacks/" + name] + verbs[action], f"{action.replace('_', ' ').capitalize()}: {name}"
    raise ValueError("Choose a supported operation for this target.")


def _ssh(target, args):
    config = get_plugin_config("homelab")
    endpoint = config.get(target + "_ssh") or (
        "core" if target == "core" else "root@192.168.137.69"
    )
    if not isinstance(endpoint, str) or not _SAFE_HOST.fullmatch(endpoint):
        raise ValueError("Invalid SSH endpoint in Homelab plugin settings.")
    command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=10",
               "-o", "ServerAliveCountMax=2"]
    key = config.get("ssh_key", "")
    if key:
        command += ["-i", str(key)]
    command += ["--", endpoint, shlex.join(args)]
    result = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
    if result.returncode:
        raise RuntimeError(f"SSH command failed ({result.returncode}): {output[-1500:]}")
    return output[:10000] or "Command completed without output."


def _perform(target, args, title, player=None, mutation=False):
    try:
        output = _ssh(target, args)
        if mutation and args[:2] in (["docker", "start"], ["docker", "stop"], ["docker", "restart"]):
            state = _ssh(target, ["docker", "inspect", "--format", "{{json .State}}", args[-1]])
            observed = json.loads(state)
            desired_running = args[1] != "stop"
            if bool(observed.get("Running")) != desired_running:
                return f"{title}: command returned, but the expected container state was not verified. Observed: {state}"
            output += "\nObserved state: " + state
        elif mutation and args[0] == "qm":
            if args[1] == "snapshot":
                snapshots = _ssh(target, ["qm", "listsnapshot", args[2]])
                if args[3] not in snapshots:
                    return f"{title}: snapshot creation could not be verified. {snapshots}"
                output += "\nVerified snapshot: " + args[3]
            else:
                state = _ssh(target, ["qm", "status", args[2]])
                output += "\nObserved state: " + state
        elif mutation and args[:2] == ["docker", "compose"]:
            output += "\nObserved stack: " + _ssh(target, args[:4] + ["ps", "-a"])
        if player:
            player.show_content(title, output)
            player.write_log(f"Nova: {title}: result shown in the content panel.")
        return f"{title}: {output[:1800]}"
    except Exception as exc:
        message = f"{title} failed: {exc}"
        if player:
            try:
                player.show_content(title, message)
                player.write_log("ERR: " + message)
            except Exception:
                pass
        return message


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        target, args, title = _plan(parameters)
        mutation = parameters.get("action") in MUTATIONS
        if mutation:
            if player is None:
                return "No change made: open Nova's desktop HUD to confirm homelab changes."
            detail = (
                f"Target: {target}\nOperation: {shlex.join(args)}\n"
                "This may interrupt a service or VM. Confirm only if this is the change you requested."
            )
            return confirm.request(
                key="homelab_" + parameters["action"], title=title, detail=detail,
                run=lambda: _perform(target, args, title, player, mutation=True),
            )
        if player is None:
            return _perform(target, args, title)
        threading.Thread(target=_perform, args=(target, args, title, player),
                         daemon=True, name="NovaHomelabRead").start()
        return f"Checking {title}. The result will appear in the content panel."
    except Exception as exc:
        return f"No homelab action was performed: {exc}"
