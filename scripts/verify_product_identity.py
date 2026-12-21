#!/usr/bin/env python3
"""Check the declared public name and compatibility metadata; not release certification."""
import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import sys


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def checked_source(root, relative):
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not relative or "\\" in relative:
        raise ValueError("Unsafe metadata path")
    target = root / path
    for parent in (target, *target.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError("Symlink metadata rejected")
    if not target.resolve().is_relative_to(root) or not target.is_file():
        raise ValueError(f"Missing metadata: {relative}")
    return target


def read_json(root, relative):
    return json.loads(checked_source(root, relative).read_text(encoding="utf-8"),
                      object_pairs_hook=unique_object)


class IdentityMarkup(HTMLParser):
    """Require real, unique plain-text title, splash and header elements."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values = {"title": [], "header": [], "splash": []}
        self.capture = None

    def handle_starttag(self, tag, attrs):
        if self.capture is not None:
            raise ValueError("Desktop UI title mismatch: nested identity markup")
        field = ("title" if tag == "title" else "header" if tag == "h1"
                 else "splash" if dict(attrs).get("id") == "product-splash-title" else None)
        if field is not None:
            self.capture = (field, tag, [])

    def handle_data(self, data):
        if self.capture is not None:
            self.capture[2].append(data)

    def handle_endtag(self, tag):
        if self.capture is None:
            return
        field, expected_tag, chunks = self.capture
        if tag != expected_tag:
            raise ValueError("Desktop UI title mismatch: unbalanced identity markup")
        self.values[field].append("".join(chunks).strip())
        self.capture = None

    def verify(self):
        if self.capture is not None or any(values != ["Boot It Back"]
                                           for values in self.values.values()):
            raise ValueError(f"Desktop UI title mismatch: {self.values!r}")
        return len(self.values)


def verify(root):
    root = root.resolve()
    contract = read_json(root, "product-identity.json")
    if (type(contract["schema_version"]) is not int or contract["schema_version"] != 1
            or contract["repository"] != "Bboy9090/Bootforge-usb"):
        raise ValueError("Wrong repository contract")
    if contract["status"] != "recorded" or contract["public_name"] != "Boot It Back":
        raise ValueError("Unresolved or changed public identity; owner review required")
    if contract["release_verification"] != "not_performed":
        raise ValueError("Source identity gate cannot attest release verification")
    required = {"title": ("Boot It Back", "public_name"),
                "slug": ("boot-it-back", "internal_identifier"),
                "exe_name": ("BootItBack", "internal_identifier")}
    seen = set()
    for check in contract["checks"]:
        if check["path"] != "desktop_suite/app_meta.json" or check["format"] != "json":
            raise ValueError("Unexpected metadata source")
        key, = check["key"]
        if key not in required or key in seen:
            raise ValueError("Unexpected or duplicate check")
        expected, role = required[key]
        if (check["expected"], check["role"]) != (expected, role):
            raise ValueError("Contract changed; independent owner review required")
        actual = read_json(root, check["path"])[key]
        if type(actual) is not str or actual != expected:
            raise ValueError(f"Identity mismatch: {key}: {actual!r} != {expected!r}")
        seen.add(key)
    if seen != required.keys():
        raise ValueError("Required identity checks missing")
    try:
        ui = checked_source(root, "desktop_suite/ui/index.html")
    except ValueError as exc:
        raise ValueError(f"Missing or unsafe desktop UI: {exc}") from exc
    html = ui.read_text(encoding="utf-8")
    if "Boot It Back — BootForge USB" in html:
        raise ValueError("Desktop UI title mismatch")
    markup = IdentityMarkup()
    markup.feed(html)
    markup.close()
    return len(seen) + markup.verify()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        count = verify(args.root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"IDENTITY CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"SOURCE METADATA MATCH: {count} fields; installed UI, binary and store NOT VERIFIED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
