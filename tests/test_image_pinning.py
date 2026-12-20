"""Layer A: every Compose service image must be pinned to an immutable digest (#28).

Moving tags such as ``latest``, ``stable``, ``release`` or the bare ``alpine``
tag can silently change the deployed software (and have already caused live
incidents). A mutable tag is acceptable only together with an immutable
``@sha256:<64 hex>`` digest; unpinned references must be explicitly allowlisted
with a reason (e.g. a locally built image without a registry).
"""

from __future__ import annotations

from dataclasses import dataclass
import re

import yaml

from conftest import REPO_ROOT

DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
VAR_DEFAULT_RE = re.compile(r"\$\{[A-Za-z_]\w*:-([^}]*)\}")
MOVING_TAGS = {
    "latest",
    "stable",
    "release",
    "edge",
    "nightly",
    "main",
    "master",
    "alpine",
}


@dataclass(frozen=True)
class AllowedImage:
    needle: str
    reason: str


# Intentionally unpinned images only.
# socket-proxy: the live container runs an older untagged digest (image ID
# sha256:6917e51b…, built 2026-12-13, revision 8dbf607) that no Docker Hub
# tag points to any more. Pinning the current :latest digest would silently
# upgrade this security-sensitive container (which Watchtower deliberately
# never updates); captured from live `docker image inspect` in a follow-up.
ALLOWLIST: tuple[AllowedImage, ...] = (
    AllowedImage(
        needle="tecnativa/docker-socket-proxy:latest",
        reason=(
            "live socket-proxy runs an older untagged digest (revision 8dbf607) "
            "not addressable by any current registry tag; do not upgrade "
            "implicitly — RepoDigest to be captured on the host"
        ),
    ),
)


def effective_image_reference(image: str) -> str:
    """Expand ``${VAR:-default}`` fallbacks so the tag can be inspected."""
    return VAR_DEFAULT_RE.sub(r"\1", image)


def image_tag(image: str) -> str | None:
    """Return the tag of an image reference (None means implicit latest)."""
    ref = effective_image_reference(image)
    if "@" in ref:
        ref = ref.split("@", 1)[0]
    last_segment = ref.rsplit("/", 1)[-1]
    if ":" in last_segment:
        return last_segment.rsplit(":", 1)[1]
    return None


def image_problem(image: str) -> str | None:
    if DIGEST_RE.search(image):
        return None
    tag = image_tag(image)
    if tag is None:
        return "has no explicit tag and no @sha256 digest (implicit latest)"
    if tag in MOVING_TAGS:
        return f"uses moving tag {tag!r} without an immutable @sha256 digest"
    return f"is not pinned by an immutable @sha256 digest (tag {tag!r})"


def test_all_compose_images_are_pinned_to_immutable_digests(compose_files):
    problems: list[str] = []
    checked = 0
    for compose_file in compose_files:
        doc = yaml.safe_load(compose_file.read_text(encoding="utf-8")) or {}
        for service_name, service in (doc.get("services") or {}).items():
            image = (service or {}).get("image")
            if not image:
                continue  # locally built service without an image reference
            checked += 1
            problem = image_problem(str(image))
            if problem is None:
                continue
            allowed = [entry for entry in ALLOWLIST if entry.needle in str(image)]
            if len(allowed) == 1 and allowed[0].reason.strip():
                continue
            problems.append(
                f"{compose_file}: service {service_name!r}: {image!r} {problem}"
            )
    assert checked > 0, "expected at least one Compose image"
    assert not problems, (
        "Compose images must be pinned as tag@sha256:<digest>; add a reasoned "
        "ALLOWLIST entry only for deliberately unpinned local builds:\n"
        + "\n".join(problems)
    )


def test_image_pinning_allowlist_entries_are_justified_and_needed(compose_files):
    images: list[str] = []
    for compose_file in compose_files:
        doc = yaml.safe_load(compose_file.read_text(encoding="utf-8")) or {}
        for service in (doc.get("services") or {}).values():
            image = (service or {}).get("image")
            if image:
                images.append(str(image))
    problems: list[str] = []
    for entry in ALLOWLIST:
        if not entry.needle.strip():
            problems.append("ALLOWLIST entry has an empty needle")
            continue
        if not entry.reason.strip():
            problems.append(f"ALLOWLIST entry for {entry.needle!r} has no reason")
            continue
        matches = [
            image
            for image in images
            if entry.needle in image and image_problem(image) is not None
        ]
        if len(matches) != 1:
            problems.append(
                f"ALLOWLIST entry for {entry.needle!r} must match exactly one "
                f"unpinned image, found {len(matches)}"
            )
    assert not problems, "\n".join(problems)


def test_watchtower_active_image_uses_documented_version_variable():
    """#28: WATCHTOWER_VERSION was documented but ignored by the active image."""
    compose = (REPO_ROOT / "watchtower" / "docker-compose.watchtower.yml").read_text()
    active_images = [
        line.strip()
        for line in compose.splitlines()
        if line.strip().startswith("image:")
    ]
    assert len(active_images) >= 1
    watchtower = [line for line in active_images if "watchtower" in line]
    assert len(watchtower) == 1
    assert "${WATCHTOWER_VERSION" in watchtower[0], (
        "active Watchtower image must honor the documented WATCHTOWER_VERSION"
    )
    assert DIGEST_RE.search(watchtower[0]), "Watchtower image must be digest-pinned"
