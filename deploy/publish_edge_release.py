"""Кладёт .whl station-edge в том lpg_releases и публикует подписанный манифест.

Подпись — Ed25519, та же каноническая строка, что проверяет станция.
Ключ берётся из EDGE_RELEASE_PRIVATE_KEY (окружение или deploy/.env) и не печатается.

Пример на VPS из корня репозитория:

    python deploy/publish_edge_release.py dist/agzs_edge-0.9.0-py3-none-any.whl --channel ring2
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEPLOY_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEPLOY_DIR.parent
BACKEND_ROOT = REPO_ROOT / "backend"
COMPOSE_FILE = DEPLOY_DIR / "docker-compose.yml"
_WHEEL_VERSION = re.compile(r"^(?P<name>.+)-(?P<version>\d+(?:\.\d+)*)-py\d")

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.domain.edge_release import normalize_channel, sign_release_ed25519  # noqa: E402


class PublishError(RuntimeError):
    """Ошибка выкладки, которую main печатает без трассировки."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def version_from_wheel(path: Path) -> str:
    match = _WHEEL_VERSION.match(path.name)
    if match is None:
        raise PublishError(f"не удалось прочитать версию из имени {path.name}; укажите --version")
    return match.group("version")


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def env_value(name: str, file_values: dict[str, str]) -> str:
    return os.environ.get(name, file_values.get(name, "")).strip()


def build_manifest(
    wheel: Path,
    *,
    version: str,
    channel: str,
    private_key: str,
    min_version: str | None,
    notes: str,
) -> dict[str, object]:
    ring = normalize_channel(channel)
    digest = sha256_file(wheel)
    artifact_url = f"/releases/{wheel.name}"
    signature = sign_release_ed25519(
        version,
        digest,
        min_version,
        private_key,
        channel=ring,
        artifact_url=artifact_url,
    )
    return {
        "version": version,
        "artifact_url": artifact_url,
        "sha256": digest,
        "channel": ring,
        "min_version": min_version,
        "notes": notes,
        "signature": signature,
    }


def copy_wheel(src: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    shutil.copyfile(src, dest)
    return dest


def copy_wheel_into_volume(wheel: Path) -> None:
    """Кладёт файл в том lpg_releases через сервис release-drop (профиль publish)."""
    completed = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(COMPOSE_FILE),
            "--project-directory",
            str(DEPLOY_DIR),
            "--profile",
            "publish",
            "run",
            "--rm",
            "--no-deps",
            "-v",
            f"{wheel.resolve()}:/package.whl:ro",
            "--entrypoint",
            "install",
            "release-drop",
            "-m",
            "0644",
            "/package.whl",
            f"/releases/{wheel.name}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise PublishError(f"не удалось скопировать wheel в том lpg_releases: {detail}")


def _request_json(method: str, url: str, payload: dict[str, object], token: str | None = None) -> dict:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise PublishError(f"{method} {url} -> HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise PublishError(f"{method} {url} -> {exc.reason}") from exc
    if not raw.strip():
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise PublishError(f"{method} {url} вернул не объект JSON")
    return parsed


def publish_manifest(api_base: str, username: str, password: str, manifest: dict[str, object]) -> dict:
    login = _request_json(
        "POST",
        f"{api_base.rstrip('/')}/api/v1/auth/login",
        {"username": username, "password": password},
    )
    token = str(login.get("token") or "").strip()
    if not token:
        raise PublishError("вход не вернул token")
    return _request_json(
        "PUT",
        f"{api_base.rstrip('/')}/api/v1/ingest/edge/release",
        manifest,
        token=token,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Подписать и опубликовать wheel station-edge")
    parser.add_argument("wheel", type=Path, help="файл .whl")
    parser.add_argument("--channel", default="ring2", help="ring0/canary, ring1 или ring2/stable")
    parser.add_argument("--version", default="", help="версия манифеста; по умолчанию из имени файла")
    parser.add_argument("--min-version", default="", help="минимальная версия станции для обновления")
    parser.add_argument("--notes", default="")
    parser.add_argument(
        "--api-base",
        default="",
        help="база API; по умолчанию http://127.0.0.1:8080",
    )
    parser.add_argument(
        "--releases-dir",
        type=Path,
        default=None,
        help="скопировать wheel в каталог вместо тома Docker",
    )
    parser.add_argument("--skip-publish", action="store_true", help="только файл и подпись, без PUT")
    parser.add_argument("--env-file", type=Path, default=DEPLOY_DIR / ".env")
    args = parser.parse_args(argv)

    wheel = args.wheel.resolve()
    if not wheel.is_file() or wheel.suffix != ".whl":
        print(f"ожидался существующий файл .whl, получено: {wheel}", file=sys.stderr)
        return 2

    file_env = read_env_file(args.env_file)
    private_key = env_value("EDGE_RELEASE_PRIVATE_KEY", file_env)
    if not private_key:
        print("задайте EDGE_RELEASE_PRIVATE_KEY в окружении или deploy/.env", file=sys.stderr)
        return 2

    try:
        version = args.version.strip() or version_from_wheel(wheel)
        manifest = build_manifest(
            wheel,
            version=version,
            channel=args.channel,
            private_key=private_key,
            min_version=args.min_version.strip() or None,
            notes=args.notes.strip(),
        )
        if args.releases_dir is not None:
            copy_wheel(wheel, args.releases_dir)
        else:
            copy_wheel_into_volume(wheel)
        if args.skip_publish:
            print(f"wheel скопирован, манифест {manifest['version']} канал {manifest['channel']}")
            return 0
        username = env_value("ADMIN_USERNAME", file_env) or "admin"
        password = env_value("ADMIN_PASSWORD", file_env)
        if not password:
            raise PublishError("задайте ADMIN_PASSWORD в окружении или deploy/.env")
        api_base = args.api_base.strip() or "http://127.0.0.1:8080"
        published = publish_manifest(api_base, username, password, manifest)
    except PublishError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(
        f"опубликован {published.get('version', version)} "
        f"канал {published.get('channel', manifest['channel'])} "
        f"{manifest['artifact_url']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
