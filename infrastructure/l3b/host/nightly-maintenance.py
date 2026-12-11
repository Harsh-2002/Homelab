#!/usr/bin/python3
"""Report host upgrade status and compare running images with registry metadata."""

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path


def output(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=15)


def registry(*args):
    return json.loads(output("/usr/bin/skopeo", *args))


def matches_running(reference, image_id, descriptor_digest, platform):
    raw = subprocess.check_output(
        ("/usr/bin/skopeo", "inspect", "--raw", f"docker://{reference}"),
        stderr=subprocess.DEVNULL, timeout=15,
    )
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    if digest in (image_id, descriptor_digest):
        return True
    manifest = json.loads(raw)
    if "manifests" not in manifest:
        return manifest["config"]["digest"] == image_id
    repository = reference.rsplit(":", 1)[0]
    candidates = []
    for descriptor in manifest["manifests"]:
        target = descriptor.get("platform", {})
        if (target.get("os"), target.get("architecture")) == platform:
            candidates.append(descriptor["digest"])
    if not candidates:
        raise ValueError("platform missing")
    if descriptor_digest:
        return descriptor_digest in candidates
    for candidate in candidates:
        image = registry("inspect", "--raw", f"docker://{repository}@{candidate}")
        if image["config"]["digest"] == image_id:
            return True
    return False


def version_candidates(repository, tag, same_minor):
    pattern = r"(v?)(\d+)\.(\d+)\.(\d+)(-[a-z][a-z0-9-]*)?"
    current = re.fullmatch(pattern, tag)
    if not current:
        return []
    version = tuple(map(int, current.group(2, 3, 4)))
    candidates = []
    for value in registry("list-tags", f"docker://{repository}")["Tags"]:
        match = re.fullmatch(pattern, value)
        if not match or match.group(1, 5) != current.group(1, 5):
            continue
        candidate = tuple(map(int, match.group(2, 3, 4)))
        width = 2 if same_minor else 1
        if candidate > version and candidate[:width] == version[:width]:
            candidates.append((candidate, value))
    return [value for _, value in sorted(candidates, reverse=True)[:3]]


def inspect_image(task):
    names, reference, image_id, descriptor_digest, platform = task
    label = ", ".join(names)
    if reference is None:
        return [f"Manual: {label} (local build, managed deploy, or no unique registry tag)"]
    repository, tag = reference.rsplit(":", 1)
    findings = []
    try:
        if not matches_running(reference, image_id, descriptor_digest, platform):
            findings.append(f"Changed tag: {label} — {reference}")
    except (subprocess.SubprocessError, ValueError, KeyError):
        findings.append(f"Unverified tag: {label} — {reference}")
    if "openviking" in names:
        return findings
    try:
        for candidate in version_candidates(repository, tag, "opencloud" in names):
            if not matches_running(f"{repository}:{candidate}", image_id, descriptor_digest, platform):
                findings.append(f"Newer tag: {label} — {tag} → {candidate}")
                break
    except (subprocess.SubprocessError, ValueError, KeyError):
        findings.append(f"Unverified newer releases: {label}")
    return findings


def image_findings():
    template = "{{.Names}} {{.ID}}"
    tasks = {}
    count = 0
    for line in output("/usr/bin/docker", "ps", "--no-trunc", "--format", template).splitlines():
        name, container_id = line.split()
        details = "{{.Image}} {{if .ImageManifestDescriptor}}{{.ImageManifestDescriptor.Digest}}{{else}}-{{end}} {{json .Config.Image}}"
        image_id, descriptor, configured = output(
            "/usr/bin/docker", "inspect", "--format", details, container_id
        ).split(maxsplit=2)
        tags, os_name, arch = output(
            "/usr/bin/docker", "image", "inspect", "--format",
            "{{json .RepoTags}} {{.Os}} {{.Architecture}}", image_id,
        ).rsplit(maxsplit=2)
        reference = json.loads(configured).split("@")[0]
        local_tags = [tag for tag in (json.loads(tags) or []) if "@" not in tag]
        if ":" not in reference.rsplit("/", 1)[-1]:
            reference = local_tags[0] if len(local_tags) == 1 else None
        if name in {"music", "radio", "browser", "asr-ui"}:
            reference = None
        tasks.setdefault((reference, image_id, None if descriptor == "-" else descriptor, (os_name, arch)), []).append(name)
        count += 1
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as workers:
        results = workers.map(
            inspect_image,
            [(names, *key) for key, names in tasks.items()],
        )
    return count, sorted(line for result in results for line in result)


def package_report():
    properties = dict(line.split("=", 1) for line in output(
        "/usr/bin/systemctl", "show", "apt-daily-upgrade.service",
        "-p", "ActiveState", "-p", "Result", "-p", "ExecMainExitTimestamp",
    ).splitlines())
    state = properties["ActiveState"]
    result = properties["Result"]
    timestamp = properties["ExecMainExitTimestamp"]
    now = datetime.datetime.now().astimezone()
    today = now.strftime("%Y-%m-%d")
    if state == "inactive" and result == "success" and today not in timestamp:
        result = "no completed run recorded today"
    lines = ["Homelab Debian upgrades", f"APT: {state}, {result} ({timestamp or 'no timestamp'})."]
    lines.append("REBOOT REQUIRED — schedule it when convenient." if Path("/run/reboot-required").exists()
                 else "No Debian reboot flag.")
    return "\n".join(lines)


def docker_report():
    lines = ["Homelab Docker update candidates"]
    try:
        count, findings = image_findings()
        lines.append(f"{count} running containers checked; report only.")
        lines.extend(findings or ["No update detected within the checked tags."])
    except (subprocess.SubprocessError, ValueError, KeyError):
        lines.append("Docker inventory could not be checked.")
    return "\n".join(lines)


def notify(mode, message):
    config = {}
    for line in (Path.home() / ".config/homelab/homeassistant.env").read_text().splitlines():
        key, _, value = line.partition("=")
        if key in {"HASS_URL", "HASS_TOKEN"}:
            config[key] = value.strip().strip("\"'")
    base = config["HASS_URL"].rstrip("/")
    headers = {"Authorization": "Bearer " + config["HASS_TOKEN"], "Content-Type": "application/json"}
    data = {"title": "Homelab maintenance", "message": message}
    request = urllib.request.Request(
        f"{base}/api/services/notify/mobile_app_anurags_iphone", json.dumps(data).encode(), headers
    )
    try:
        with urllib.request.urlopen(request, timeout=15):
            return
    except (OSError, ValueError):
        data["notification_id"] = f"homelab_nightly_{mode}"
        fallback = urllib.request.Request(
            f"{base}/api/services/persistent_notification/create", json.dumps(data).encode(), headers
        )
        with urllib.request.urlopen(fallback, timeout=15):
            print("iPhone notification failed; saved in Home Assistant.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("packages", "docker"))
    parser.add_argument("--notify", action="store_true", help="Deliver a report from stdin")
    args = parser.parse_args()
    if args.notify:
        try:
            notify(args.mode, sys.stdin.read(4096))
        except (OSError, ValueError, KeyError):
            sys.exit("Home Assistant notification delivery failed")
    elif args.mode == "packages":
        print(package_report())
    else:
        print(docker_report())
