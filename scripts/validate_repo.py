#!/usr/bin/env python3
"""Validate HACS / Hassfest repository layout and version consistency for Hina Companion."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
SEMVER_DEV_RE = re.compile(r"^\d+\.\d+\.\d+-dev$")
CONST_VERSION_RE = re.compile(r'^VERSION\s*=\s*"([^"]+)"', re.MULTILINE)
EXPECTED_MANIFEST_REQUIRED_KEYS = {
    "domain",
    "name",
    "codeowners",
    "documentation",
    "iot_class",
    "issue_tracker",
    "version",
}


def _check_hassfest_key_order(keys: list[str], label: str, errors: list[str]) -> None:
    if len(keys) < 2 or keys[0] != "domain" or keys[1] != "name":
        errors.append(f"{label}: manifest keys must start with ['domain', 'name'], got {keys[:2]}")
        return
    rest = keys[2:]
    if rest != sorted(rest):
        errors.append(f"{label}: manifest keys after 'domain'/'name' must be alphabetical: {rest} != {sorted(rest)}")


def _extract_const_version(const_path: Path, label: str, errors: list[str]) -> str | None:
    if not const_path.is_file():
        errors.append(f"{label}: missing {const_path}")
        return None
    match = CONST_VERSION_RE.search(const_path.read_text(encoding="utf-8"))
    if not match:
        errors.append(f"{label}: VERSION constant not found in {const_path}")
        return None
    return match.group(1)


def _validate_variant(
    component_dir: Path,
    expected_domain: str,
    expect_dev_suffix: bool,
    errors: list[str],
) -> None:
    label = str(component_dir.relative_to(REPO_ROOT))
    manifest_path = component_dir / "manifest.json"
    if not manifest_path.is_file():
        errors.append(f"{label}: missing manifest.json")
        return

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        errors.append(f"{label}/manifest.json: invalid JSON ({exc})")
        return

    if not isinstance(manifest, dict):
        errors.append(f"{label}/manifest.json: root must be a JSON object")
        return

    missing = EXPECTED_MANIFEST_REQUIRED_KEYS - set(manifest.keys())
    if missing:
        errors.append(f"{label}/manifest.json: missing required keys {sorted(missing)}")

    _check_hassfest_key_order(list(manifest.keys()), label, errors)

    if manifest.get("domain") != expected_domain:
        errors.append(f"{label}/manifest.json: expected domain '{expected_domain}', got {manifest.get('domain')!r}")

    if not manifest.get("codeowners"):
        errors.append(f"{label}/manifest.json: 'codeowners' must be a non-empty list")

    for url_key in ("documentation", "issue_tracker"):
        val = str(manifest.get(url_key) or "").strip()
        if not val.startswith("https://"):
            errors.append(f"{label}/manifest.json: '{url_key}' must be an https:// URL, got {val!r}")

    version = str(manifest.get("version") or "")
    pattern = SEMVER_DEV_RE if expect_dev_suffix else SEMVER_RE
    if not pattern.match(version):
        errors.append(f"{label}/manifest.json: invalid version {version!r} for pattern {pattern.pattern}")

    const_ver = _extract_const_version(component_dir / "const.py", label, errors)
    if const_ver is not None and const_ver != version:
        errors.append(f"{label}: const.py VERSION ({const_ver!r}) != manifest.json ({version!r})")

    strings_path = component_dir / "strings.json"
    if not strings_path.is_file():
        errors.append(f"{label}: missing strings.json")
    else:
        try:
            json.loads(strings_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{label}/strings.json: invalid JSON ({exc})")

    translations_dir = component_dir / "translations"
    if not translations_dir.is_dir():
        errors.append(f"{label}: missing translations directory")
    else:
        for tr_file in sorted(translations_dir.glob("*.json")):
            try:
                json.loads(tr_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                errors.append(f"{label}/translations/{tr_file.name}: invalid JSON ({exc})")


def main() -> int:
    errors: list[str] = []

    hacs_path = REPO_ROOT / "hacs.json"
    if not hacs_path.is_file():
        errors.append("Missing hacs.json at repo root")
    else:
        try:
            hacs_cfg = json.loads(hacs_path.read_text(encoding="utf-8"))
            if not isinstance(hacs_cfg, dict) or not str(hacs_cfg.get("name") or "").strip():
                errors.append("hacs.json must contain a non-empty 'name'")
        except json.JSONDecodeError as exc:
            errors.append(f"hacs.json invalid JSON: {exc}")

    readme_path = REPO_ROOT / "README.md"
    if not readme_path.is_file() or not readme_path.read_text(encoding="utf-8").strip():
        errors.append("Missing or empty README.md at repo root")

    root_cc = REPO_ROOT / "custom_components"
    if not root_cc.is_dir():
        errors.append("Missing root custom_components/ directory")
    else:
        subdirs = [p.name for p in root_cc.iterdir() if p.is_dir() and p.name != "__pycache__"]
        if subdirs != ["hina_companion"]:
            errors.append(
                f"HACS root custom_components/ must contain exactly ['hina_companion'], found {subdirs}"
            )

    _validate_variant(REPO_ROOT / "custom_components" / "hina_companion", "hina_companion", False, errors)
    dev_component_dir = REPO_ROOT / "dev" / "custom_components" / "hina_companion_dev"
    if dev_component_dir.is_dir():
        _validate_variant(dev_component_dir, "hina_companion_dev", True, errors)

    converter_py = REPO_ROOT / "tools" / "ir_db_converter" / "ir_db_converter.py"
    if not converter_py.is_file():
        errors.append("Missing tools/ir_db_converter/ir_db_converter.py")

    if errors:
        print("Repository validation FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("Repository validation PASSED: HACS, Hassfest key order, strings/translations, DEV/LIVE versions, and tools OK.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
