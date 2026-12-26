"""Add browser recovery bindings to the pinned image's default Openbox config."""

import sys
import xml.etree.ElementTree as ET

NS = "http://openbox.org/3.4/rc"
COMMAND = "sh /opt/personal-browser/show-brave"


def tag(name):
    return f"{{{NS}}}{name}"


def bind(parent, kind, attributes):
    for binding in parent.findall(tag(kind)):
        if all(binding.get(key) == value for key, value in attributes.items()):
            raise ValueError(f"Openbox already has a {kind} for {attributes}")
    binding = ET.SubElement(parent, tag(kind), attributes)
    action = ET.SubElement(binding, tag("action"), {"name": "Execute"})
    ET.SubElement(action, tag("command")).text = COMMAND


ET.register_namespace("", NS)
config = ET.parse(sys.stdin)
keyboard = config.find(tag("keyboard"))
desktop = config.find(f"{tag('mouse')}/{tag('context')}[@name='Root']")
if keyboard is None or desktop is None:
    raise ValueError("Openbox keyboard or root mouse configuration is missing")
bind(keyboard, "keybind", {"key": "C-A-b"})
bind(desktop, "mousebind", {"button": "Left", "action": "Press"})
config.write(sys.stdout.buffer, encoding="utf-8", xml_declaration=True)
