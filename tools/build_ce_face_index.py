"""构建概念礼装卡面索引（EquipFaces → 64x29 灰度向量）。

编队卡片里的礼装缩略图和图鉴 ``EquipFaces`` 是同一张 150x68 素材，
但游戏内会缩放、加边框，因此用低分辨率灰度归一化向量做粗匹配：
正确礼装实测相似度 0.86~0.99，错误礼装通常 <0.70，阈值空间足够（2026-12-19 对齐卡面 ROI 后实测）。

输出 ``data/index/ce_face_index.npz``：

    ids    int64[N]       礼装 id
    faces  float16[N,29,64] 已零均值、单位化的灰度向量

只依赖标准库 urllib，不引入 requests；并发下载，失败重试。
构建一次即可，运行时不联网。
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def _vector(image_bytes: bytes) -> np.ndarray | None:
    import cv2  # noqa: PLC0415

    raw = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(raw, cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, (64, 29), interpolation=cv2.INTER_AREA).astype(np.float32)
    gray -= gray.mean()
    norm = float(np.linalg.norm(gray))
    if norm < 1e-6:
        return None
    return (gray / norm).astype(np.float16)


def _fetch(url: str, timeout: float = 20.0, retries: int = 3) -> bytes | None:
    for attempt in range(retries):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "Trismegistus/ce-index"}
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = response.read()
            if data:
                return data
        except Exception:  # noqa: BLE001 - 重试后由调用方统计失败
            if attempt + 1 < retries:
                time.sleep(0.8 * (attempt + 1))
    return None


def _atlas_items(atlas_path: Path) -> list[tuple[int, str]]:
    payload = json.loads(atlas_path.read_text(encoding="utf-8"))
    entries = payload["entries"]["craft_essence"]
    return [
        (int(entry["id"]), str(entry["image"]))
        for entry in entries
        if entry.get("id") and entry.get("image")
    ]


def _unchanged(atlas_path: Path, output: Path) -> bool:
    """礼装 id 集合没变时跳过 2700+ 张图下载，自动管线每天可跑。"""
    if not output.is_file():
        return False
    try:
        with np.load(output) as payload:
            existing = {int(value) for value in payload["ids"]}
    except Exception:  # noqa: BLE001 - 索引损坏则重建
        return False
    return existing == {item[0] for item in _atlas_items(atlas_path)}


def build(
    atlas_path: Path,
    output: Path,
    *,
    workers: int = 16,
    limit: int = 0,
) -> dict[str, Any]:
    items = _atlas_items(atlas_path)
    if limit:
        items = items[:limit]

    ids: list[int] = []
    vectors: list[np.ndarray] = []
    failures: list[tuple[int, str]] = []
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(_fetch, url): (ce_id, url) for ce_id, url in items
        }
        for n, future in enumerate(as_completed(futures), 1):
            ce_id, url = futures[future]
            data = future.result()
            vector = _vector(data) if data else None
            if vector is None:
                failures.append((ce_id, url))
            else:
                ids.append(ce_id)
                vectors.append(vector)
            if n % 100 == 0 or n == len(items):
                elapsed = time.perf_counter() - started
                print(
                    f"[{n}/{len(items)}] ok={len(ids)} fail={len(failures)} "
                    f"{elapsed:.0f}s",
                    flush=True,
                )

    if not ids:
        raise RuntimeError("没有成功构建任何礼装向量")

    order = np.argsort(np.asarray(ids, dtype=np.int64))
    ids_array = np.asarray(ids, dtype=np.int64)[order]
    faces = np.stack([vectors[i] for i in order]).astype(np.float16)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.stem + ".tmp.npz")
    np.savez_compressed(tmp, ids=ids_array, faces=faces)
    tmp.replace(output)

    report = {
        "total": len(items),
        "ok": len(ids),
        "failed": len(failures),
        "output": str(output),
        "size_bytes": output.stat().st_size,
        "seconds": round(time.perf_counter() - started, 1),
        "failures": failures[:20],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--atlas",
        type=Path,
        default=ROOT / "data" / "index" / "atlas_index.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "index" / "ce_face_index.npz",
    )
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="仅构建前 N 条，用于调试；0=全部",
    )
    parser.add_argument(
        "--skip-if-unchanged",
        action="store_true",
        help="礼装 id 集合与现有 npz 相同则跳过下载",
    )
    args = parser.parse_args(argv)
    if args.skip_if_unchanged and _unchanged(args.atlas, args.output):
        print(f"礼装卡面未变化，跳过：{args.output}")
        return 0
    report = build(
        args.atlas,
        args.output,
        workers=args.workers,
        limit=args.limit,
    )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
