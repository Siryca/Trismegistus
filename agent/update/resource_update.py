"""资源与数据热更客户端。

设计原则（见 docs/03、docs/09-F09）：

1. **清单驱动**：服务端只发布 ``manifest.json``，客户端按文件 sha256 比对；
2. **全批成功才切换**：先下载到 staging，全部校验通过后才 ``os.replace``；
3. **失败不动旧版本**：任何下载/校验失败都清理 staging，旧文件原样保留；
4. **多源 fallback**：GitHub raw 在国内经常不可达，按顺序换源；
5. **资源与数据分开落盘**：
   - ``resource/...`` → ``userdata/hot/resource/...``（MaaFW 与 Python 模板的 overlay）
   - ``data/...`` → ``userdata/data/...``（从者索引等游戏知识）

清单示例::

    {
      "schema_version": 1,
      "channel": "stable",
      "resource_version": 2026121301,
      "min_app_version": "0.5.0",
      "rollout": 10,
      "rollout_salt": "maa-fgo",
      "files": {
        "resource/base/templates.json": {"sha256": "…64位…", "size": 1234},
        "data/index/servant_index.json": {"sha256": "…64位…", "size": 4567}
      }
    }

文件 URL 默认与清单同目录、按 key 相对定位；也可以在条目里写 ``url``。
``rollout < 100`` 时按 ``install_id`` 哈希分桶，未命中的客户端保持旧资源。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable
from urllib.parse import urljoin

from agent.version import APP_VERSION, version_at_least
from agent.infra.fileio import atomic_write_json

#: 更新通道。灰度版优先拿新数据；稳定版由 manifest 的 rollout 比例控制。
CHANNEL_STABLE = "stable"
CHANNEL_CANARY = "canary"
CHANNELS: tuple[str, ...] = (CHANNEL_STABLE, CHANNEL_CANARY)
DEFAULT_CHANNEL = CHANNEL_STABLE

_RAW_BASE = "https://raw.githubusercontent.com/Siryca/Trismegistus/update"
_CDN_BASE = "https://cdn.jsdelivr.net/gh/Siryca/Trismegistus@update"
#: 兼容旧版单通道路径；新发布使用 stable/、canary/ 子目录。
_LEGACY_MANIFEST_URLS: tuple[str, ...] = (
    "https://raw.githubusercontent.com/Siryca/Trismegistus/main/update/manifest.json",
    "https://cdn.jsdelivr.net/gh/Siryca/Trismegistus@main/update/manifest.json",
)


def channel_manifest_urls(channel: str = DEFAULT_CHANNEL) -> tuple[str, ...]:
    """返回某个通道的清单源，raw 优先、jsDelivr 兜底。"""
    channel = channel if channel in CHANNELS else DEFAULT_CHANNEL
    return (
        f"{_RAW_BASE}/{channel}/manifest.json",
        f"{_CDN_BASE}/{channel}/manifest.json",
    )


#: 默认清单源（稳定通道）。
DEFAULT_MANIFEST_URLS: tuple[str, ...] = channel_manifest_urls(CHANNEL_STABLE)
CANARY_MANIFEST_URLS: tuple[str, ...] = channel_manifest_urls(CHANNEL_CANARY)


def manifest_sources(channel: str = DEFAULT_CHANNEL) -> list[str]:
    """远端优先，最后才用本地清单兜底。

    旧实现把安装目录里的 ``update/manifest.json`` 排在远端前面，打包后永远
    只看到与安装包同版本的本地清单，检查更新实际失效。现在远端失败时才回退
    本地，既保证自动更新可用，也保留离线/开发态能力。
    """
    channel = channel if channel in CHANNELS else DEFAULT_CHANNEL
    sources = list(channel_manifest_urls(channel))
    if channel == CHANNEL_STABLE:
        sources.extend(_LEGACY_MANIFEST_URLS)
        from agent.infra.paths import paths as _get_paths  # noqa: PLC0415

        app = _get_paths()
        for local in (app.hot / "manifest.json", app.root / "update" / "manifest.json"):
            if local.is_file():
                sources.append(local.as_uri())
    return sources

MANIFEST_SCHEMA_VERSION = 1
_HTTP_TIMEOUT = 12
_SHA256_HEX = set("0123456789abcdef")


class ManifestError(RuntimeError):
    """清单/下载/校验失败。"""


@dataclass(frozen=True)
class RemoteFile:
    key: str
    url: str
    sha256: str
    size: int


@dataclass(frozen=True)
class UpdateManifest:
    schema_version: int
    channel: str
    resource_version: int | str
    min_app_version: str
    released_at: str
    notes: str
    files: dict[str, RemoteFile]
    rollout: int = 100
    rollout_salt: str = "maa-fgo"
    source_url: str = ""

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.files.values())


@dataclass
class UpdatePlan:
    manifest: UpdateManifest
    changed: list[RemoteFile] = field(default_factory=list)
    eligible: bool = True
    rollout_bucket: int | None = None

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.changed)

    @property
    def has_update(self) -> bool:
        return self.eligible and bool(self.changed)


@dataclass(frozen=True)
class UpdateResult:
    updated_files: int
    downloaded_bytes: int
    resource_version: int | str
    applied_at: str


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_key(key: str) -> str:
    text = str(key or "").replace("\\", "/").strip()
    if not text:
        raise ManifestError("清单文件 key 为空")
    path = PurePosixPath(text)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ManifestError(f"非法清单文件路径: {key!r}")
    if not (text.startswith("resource/") or text.startswith("data/")):
        raise ManifestError(
            f"清单文件必须以 resource/ 或 data/ 开头: {key!r}"
        )
    return text


def _looks_sha256(value: str) -> bool:
    return len(value) == 64 and all(ch in _SHA256_HEX for ch in value.lower())


def parse_manifest(
    payload: Any,
    *,
    source_url: str = "",
    app_version: str = APP_VERSION,
) -> UpdateManifest:
    """解析并校验清单；不联网，便于单测。"""
    if not isinstance(payload, dict):
        raise ManifestError("manifest 根节点必须是对象")
    schema = int(payload.get("schema_version") or 0)
    if schema != MANIFEST_SCHEMA_VERSION:
        raise ManifestError(f"不支持的 manifest schema_version={schema}")
    min_version = str(payload.get("min_app_version") or "")
    if min_version and not version_at_least(app_version, min_version):
        raise ManifestError(
            f"清单要求程序 >= {min_version}，当前 {app_version}，请更新程序"
        )
    raw_files = payload.get("files")
    if not isinstance(raw_files, dict) or not raw_files:
        raise ManifestError("manifest.files 必须是非空对象")

    try:
        rollout = int(payload.get("rollout", 100))
    except (TypeError, ValueError) as exc:
        raise ManifestError("manifest.rollout 必须是 0~100 的整数") from exc
    if not 0 <= rollout <= 100:
        raise ManifestError(f"manifest.rollout 越界: {rollout}")

    files: dict[str, RemoteFile] = {}
    for raw_key, raw_meta in raw_files.items():
        if not isinstance(raw_meta, dict):
            raise ManifestError(f"文件元信息必须是对象: {raw_key!r}")
        key = _normalize_key(str(raw_key))
        digest = str(raw_meta.get("sha256") or "").lower()
        if not _looks_sha256(digest):
            raise ManifestError(f"文件 sha256 非法: {key}")
        try:
            size = int(raw_meta.get("size"))
        except (TypeError, ValueError) as exc:
            raise ManifestError(f"文件 size 非法: {key}") from exc
        if size < 0:
            raise ManifestError(f"文件 size 不能为负: {key}")
        url = str(raw_meta.get("url") or key)
        files[key] = RemoteFile(
            key=key,
            url=urljoin(source_url, url) if source_url else url,
            sha256=digest,
            size=size,
        )
    return UpdateManifest(
        schema_version=schema,
        channel=str(payload.get("channel") or "stable"),
        resource_version=payload.get("resource_version", 0),
        min_app_version=min_version,
        released_at=str(payload.get("released_at") or ""),
        notes=str(payload.get("notes") or ""),
        files=files,
        rollout=rollout,
        rollout_salt=str(payload.get("rollout_salt") or "maa-fgo"),
        source_url=source_url,
    )


def _read_resource_version(path: Path) -> int | None:
    """读取 update_state.json / manifest.json 里的 resource_version；失败返回 None。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        value = payload.get("resource_version") if isinstance(payload, dict) else None
        return int(value) if value is not None else None
    except (OSError, ValueError, TypeError):
        return None


def hot_overlay_stale(hot_root: Path | str, bundled_manifest: Path | str) -> bool:
    """热更 overlay 版本低于内置基线时视为过期，不能再覆盖新内置资源。

    典型场景：旧版本客户端曾装过热更包（如 pipeline 旧节点），升级到自带更新
    pipeline 的新 exe 后，旧 hot/ 仍被加载会把新流程整体覆盖回旧流程。
    """
    hot = Path(hot_root)
    hot_version = _read_resource_version(hot / "update_state.json")
    bundled_version = _read_resource_version(Path(bundled_manifest))
    if hot_version is None or bundled_version is None:
        return False
    return hot_version < bundled_version


def cleanup_stale_hot_overlay(
    hot_root: Path | str,
    bundled_manifest: Path | str,
    data_root: Path | str | None = None,
) -> bool:
    """清理低于内置基线版本的过期热更文件；返回是否执行了清理。

    只删除 update_state 里登记且 sha256 仍然一致的派生缓存文件，
    不碰用户配置/日志；数据文件只清理 data_root 下的热更副本。
    """
    hot = Path(hot_root)
    if not hot_overlay_stale(hot, bundled_manifest):
        return False
    state_path = hot / "update_state.json"
    state = ResourceUpdater._read_state_file(state_path)
    files = state.get("files") if isinstance(state, dict) else {}
    if isinstance(files, dict):
        for raw_key, meta in files.items():
            try:
                key = _normalize_key(str(raw_key))
            except (ManifestError, ValueError):
                continue
            rel = PurePosixPath(key)
            if rel.parts and rel.parts[0] == "resource":
                target = hot.joinpath("resource", *rel.parts[1:])
            elif rel.parts and rel.parts[0] == "data" and data_root is not None:
                target = Path(data_root).joinpath(*rel.parts[1:])
            else:
                continue
            expected = str(meta.get("sha256") or "").lower() if isinstance(meta, dict) else ""
            if not target.is_file() or not expected:
                continue
            digest = hashlib.sha256()
            try:
                with target.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest().lower() == expected:
                    target.unlink()
            except OSError:
                continue
    try:
        state_path.unlink()
    except OSError:
        pass
    # 清理可能留下的空目录（resource/ 下面）但不删除 hot 根目录本身。
    resource_root = hot / "resource"
    if resource_root.is_dir():
        for directory in sorted(
            (p for p in resource_root.rglob("*") if p.is_dir()),
            key=lambda p: len(p.parts),
            reverse=True,
        ):
            try:
                directory.rmdir()
            except OSError:
                pass
        try:
            resource_root.rmdir()
        except OSError:
            pass
    return True


class ResourceUpdater:
    """资源/数据热更客户端。"""

    @staticmethod
    def _read_state_file(path: Path) -> dict[str, Any]:
        """静态读取 state 文件，供清理过期热更缓存复用。"""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def __init__(
        self,
        hot_root: Path | str | None = None,
        data_root: Path | str | None = None,
        *,
        state_path: Path | str | None = None,
        app_version: str = APP_VERSION,
        channel: str = DEFAULT_CHANNEL,
        device_id: str | None = None,
        opener: Callable[..., Any] | None = None,
        timeout: float = _HTTP_TIMEOUT,
        bundled_manifest: Path | str | None = None,
    ) -> None:
        default_paths = hot_root is None or data_root is None
        if default_paths:
            from agent.infra.paths import paths as _get_paths  # noqa: PLC0415

            app = _get_paths()
            hot_root = hot_root or app.hot
            data_root = data_root or app.data
            if bundled_manifest is None:
                # 安装包自带的资源基线（打包进 update/manifest.json）。
                # 显式传入 hot_root/data_root 的测试与离线工具不自动读真实安装目录。
                candidate = app.root / "update" / "manifest.json"
                if candidate.is_file():
                    bundled_manifest = candidate
        self.hot_root = Path(hot_root)
        self.data_root = Path(data_root)
        self.bundled_manifest = Path(bundled_manifest) if bundled_manifest else None
        self.resource_root = self.hot_root / "resource"
        self.state_path = Path(state_path) if state_path else self.hot_root / "update_state.json"
        self.app_version = app_version
        self.channel = channel if channel in CHANNELS else DEFAULT_CHANNEL
        self._device_id = device_id
        self._opener = opener
        self._timeout = timeout

    # ---------------------------------------------------------------- 灰度
    @property
    def install_id(self) -> str:
        """稳定的本机安装标识，用于计算灰度桶；不包含任何账号信息。"""
        if self._device_id:
            return self._device_id
        path = self.hot_root / "install_id"
        try:
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
        except OSError:
            pass
        value = uuid.uuid4().hex
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value + "\n", encoding="utf-8")
        except OSError:
            pass
        return value

    def rollout_bucket(self, salt: str) -> int:
        raw = f"{salt}:{self.install_id}".encode()
        return int(hashlib.sha256(raw).hexdigest()[:8], 16) % 100

    # ---------------------------------------------------------------- 路径
    def destination_for(self, key: str) -> Path:
        key = _normalize_key(key)
        path = PurePosixPath(key)
        if path.parts[0] == "resource":
            return self.resource_root.joinpath(*path.parts[1:])
        return self.data_root.joinpath(*path.parts[1:])

    def read_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    # ---------------------------------------------------------------- 网络
    def _urlopen(self, url: str):
        if self._opener is not None:
            try:
                return self._opener(url, timeout=self._timeout)
            except TypeError:
                return self._opener(url)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": f"Trismegistus/{self.app_version}"},
        )
        return urllib.request.urlopen(request, timeout=self._timeout)  # noqa: S310

    def fetch_manifest(
        self,
        urls: Iterable[str] | str | None = None,
    ) -> tuple[UpdateManifest, str]:
        """依次尝试多个源，返回 (manifest, 成功的 URL)。"""
        if urls is None:
            candidates = manifest_sources(self.channel)
        elif isinstance(urls, str):
            candidates = [urls]
        else:
            candidates = list(urls)
        errors: list[str] = []
        for url in candidates:
            try:
                with self._urlopen(url) as response:
                    raw = response.read()
                    final_url = getattr(response, "geturl", lambda: url)() or url
                payload = json.loads(raw.decode("utf-8"))
                manifest = parse_manifest(
                    payload,
                    source_url=final_url,
                    app_version=self.app_version,
                )
                return manifest, final_url
            except Exception as exc:  # noqa: BLE001 - 换源继续
                errors.append(f"{url}: {exc}")
        raise ManifestError("所有清单源都失败：" + " | ".join(errors))

    # ---------------------------------------------------------------- 比对
    def check(self, manifest: UpdateManifest) -> UpdatePlan:
        bucket = self.rollout_bucket(manifest.rollout_salt)
        eligible = manifest.rollout >= 100 or bucket < manifest.rollout
        state = self.read_state()
        state_files = state.get("files") if isinstance(state.get("files"), dict) else {}
        # 版本防线：远端清单的 resource_version 不高于「本机已安装热更版本」或
        # 「安装包内置资源基线」时一律不应用。否则一份旧清单（例如发布分支
        # 没跟上最新 main 的旧 pipeline）会把内置的新流程整体覆盖回旧流程：
        # 2026-12-26 连续作战卡在助战选择页就是旧 canary 清单把内置 0.19.1 的
        # 40_return_home.json 覆盖成没有「收尾-连续待续」节点的旧版本。
        installed_versions: list[int] = []
        for value in (
            state.get("resource_version"),
            _read_resource_version(self.bundled_manifest) if self.bundled_manifest else None,
        ):
            try:
                if value is not None:
                    installed_versions.append(int(value))
            except (TypeError, ValueError):
                continue
        floor = max(installed_versions, default=0)
        try:
            remote_version = int(manifest.resource_version)
        except (TypeError, ValueError):
            remote_version = 0
        if floor and remote_version <= floor:
            return UpdatePlan(
                manifest=manifest,
                changed=[],
                eligible=eligible,
                rollout_bucket=bucket,
            )
        changed: list[RemoteFile] = []
        if not eligible:
            return UpdatePlan(
                manifest=manifest,
                changed=[],
                eligible=False,
                rollout_bucket=bucket,
            )
        for key, item in manifest.files.items():
            target = self.destination_for(key)
            if not target.is_file() or target.stat().st_size != item.size:
                changed.append(item)
                continue
            cached = state_files.get(key)
            if isinstance(cached, dict) and cached.get("sha256") == item.sha256:
                continue
            if _sha256_file(target) == item.sha256:
                continue
            changed.append(item)
        return UpdatePlan(
            manifest=manifest,
            changed=changed,
            eligible=True,
            rollout_bucket=bucket,
        )

    # ---------------------------------------------------------------- 应用
    def apply(self, plan: UpdatePlan) -> UpdateResult:
        manifest = plan.manifest
        if not plan.changed:
            return UpdateResult(0, 0, manifest.resource_version, _now_iso())

        self.hot_root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=str(self.hot_root)))
        replaced: list[tuple[Path, Path | None]] = []
        try:
            downloads: list[tuple[RemoteFile, Path, Path]] = []
            downloaded_bytes = 0
            for item in plan.changed:
                target = self.destination_for(item.key)
                tmp = staging / "download" / PurePosixPath(item.key)
                tmp.parent.mkdir(parents=True, exist_ok=True)
                self._download(item, tmp)
                downloads.append((item, tmp, target))
                downloaded_bytes += item.size

            # 先备份旧文件，再统一替换；任何一步失败都能回滚。
            backup_root = staging / "backup"
            for _item, tmp, target in downloads:
                backup: Path | None = None
                if target.exists():
                    backup = backup_root / PurePosixPath(_item.key)
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, backup)
                replaced.append((target, backup))
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp, target)

            state = {
                "schema_version": 1,
                "channel": manifest.channel,
                "resource_version": manifest.resource_version,
                "applied_at": _now_iso(),
                "manifest_url": manifest.source_url,
                "files": {
                    key: {"sha256": item.sha256, "size": item.size}
                    for key, item in manifest.files.items()
                },
            }
            atomic_write_json(self.state_path, state)
            return UpdateResult(
                updated_files=len(downloads),
                downloaded_bytes=downloaded_bytes,
                resource_version=manifest.resource_version,
                applied_at=state["applied_at"],
            )
        except BaseException:
            # 回滚已经替换过的文件；没有旧文件的目标删除。
            for target, backup in reversed(replaced):
                try:
                    if backup is not None and backup.is_file():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(backup, target)
                    elif target.exists():
                        target.unlink()
                except OSError:
                    pass
            raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _download(self, item: RemoteFile, target: Path) -> None:
        digest = hashlib.sha256()
        size = 0
        try:
            with self._urlopen(item.url) as response, target.open("wb") as fh:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
        except Exception as exc:  # noqa: BLE001
            raise ManifestError(f"下载失败 {item.key}: {exc}") from exc
        if size != item.size:
            raise ManifestError(f"文件大小不符 {item.key}: {size} != {item.size}")
        if digest.hexdigest() != item.sha256:
            raise ManifestError(f"文件 sha256 不符 {item.key}")

    # ---------------------------------------------------------------- 便捷
    def check_and_apply(
        self,
        urls: Iterable[str] | str | None = None,
    ) -> tuple[UpdateManifest, UpdatePlan, UpdateResult]:
        manifest, _url = self.fetch_manifest(urls)
        plan = self.check(manifest)
        result = self.apply(plan)
        return manifest, plan, result


__all__ = [
    "CANARY_MANIFEST_URLS",
    "CHANNEL_CANARY",
    "CHANNEL_STABLE",
    "CHANNELS",
    "DEFAULT_CHANNEL",
    "DEFAULT_MANIFEST_URLS",
    "ManifestError",
    "RemoteFile",
    "ResourceUpdater",
    "UpdateManifest",
    "UpdatePlan",
    "UpdateResult",
    "channel_manifest_urls",
    "cleanup_stale_hot_overlay",
    "hot_overlay_stale",
    "manifest_sources",
    "parse_manifest",
]
