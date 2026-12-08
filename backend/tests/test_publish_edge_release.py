"""Скрипт выкладки OTA подписывает манифест тем же Ed25519, что и станция."""

import importlib.util
from pathlib import Path

from app.domain.edge_release import generate_ed25519_keypair, verify_release_ed25519


def _load():
    path = Path(__file__).resolve().parents[2] / "deploy" / "publish_edge_release.py"
    spec = importlib.util.spec_from_file_location("publish_edge_release", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_publish_script_signs_and_copies_wheel(tmp_path: Path):
    mod = _load()
    wheel = tmp_path / "agzs_edge-1.4.0-py3-none-any.whl"
    wheel.write_bytes(b"not-a-real-wheel")
    private_key, public_key = generate_ed25519_keypair()
    manifest = mod.build_manifest(
        wheel,
        version="1.4.0",
        channel="stable",
        private_key=private_key,
        min_version=None,
        notes="rollout",
    )
    assert manifest["channel"] == "ring2"
    assert manifest["artifact_url"] == "/releases/agzs_edge-1.4.0-py3-none-any.whl"
    assert verify_release_ed25519(
        "1.4.0",
        manifest["sha256"],
        None,
        manifest["signature"],
        public_key,
        channel="ring2",
        artifact_url=manifest["artifact_url"],
    )
    copied = mod.copy_wheel(wheel, tmp_path / "releases")
    assert copied.read_bytes() == b"not-a-real-wheel"
    assert mod.version_from_wheel(wheel) == "1.4.0"
