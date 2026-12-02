"""演示数据：构造多段目录、已退役磁带与相邻段，便于在网页中逐步演示。"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path


def _now(offset_seconds: int = 0) -> str:
    base = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc).timestamp() + offset_seconds
    return datetime.fromtimestamp(base, tz=timezone.utc).isoformat(timespec="seconds")


def _seg(i: int, status: str, created: int, sealed: int, count: int) -> dict:
    seg_id = f"seg-demo{i}-{uuid.uuid5(uuid.NAMESPACE_DNS, f'tape-demo-{i}').hex[:10]}"
    return {
        "id": seg_id,
        "file": f"{seg_id}.jsonl",
        "status": status,
        "created_at": _now(created),
        "sealed_at": None if status == "active" else _now(sealed),
        "entry_count": count,
    }


def build_demo() -> dict:
    segments = [
        _seg(1, "sealed", 0, 120, 14),
        _seg(2, "sealed", 180, 300, 12),
        _seg(3, "sealed", 360, 480, 8),
        _seg(4, "active", 600, 600, 6),
    ]
    seg_ids = [s["id"] for s in segments]

    events: list[dict] = []
    seq = 0

    def add(seg_index: int, etype: str, barcode: str, shelf: str | None = None, ts_offset: int = 0, operator: str = "值班员", note: str = ""):
        nonlocal seq
        seq += 1
        entry = {"seq": seq, "ts": _now(ts_offset), "type": etype, "barcode": barcode, "operator": operator}
        if shelf is not None:
            entry["shelf"] = shelf
        if note:
            entry["note"] = note
        events.append((seg_index, entry))

    # 段1：初始上架
    for i in range(1, 13):
        add(0, "location", f"TAPE-{i:04d}", f"A-{i:02d}-01", 60 + i, "早班")
    add(0, "location", "TAPE-0013", "B-07-02", 80, "早班")  # 退役前的旧库位
    add(0, "retire", "TAPE-0013", ts_offset=100, operator="库管", note="介质老化")

    # 段2：移架 + 新带 + 后来退役
    add(1, "location", "TAPE-0003", "C-02-03", 200, "中班")
    add(1, "location", "TAPE-0007", "C-05-01", 210, "中班")
    for i in range(14, 19):
        add(1, "location", f"TAPE-{i:04d}", f"B-{(i - 10):02d}-01", 220 + i, "中班")
    add(1, "location", "TAPE-0018", "B-09-02", 260, "中班")
    add(1, "location", "TAPE-0012", "D-01-01", 265, "库管")
    add(1, "retire", "TAPE-0012", ts_offset=270, operator="库管", note="借出未还，按规程退役")

    # 段3：更多移架，含一个退役磁带的历史库位
    add(2, "location", "TAPE-0005", "A-12-02", 400, "夜班")
    add(2, "location", "TAPE-0016", "B-06-02", 410, "夜班")
    add(2, "location", "TAPE-0019", "C-08-01", 405, "夜班")
    add(2, "retire", "TAPE-0019", ts_offset=420, operator="库管", note="超期保留")
    add(2, "location", "TAPE-0020", "B-10-02", 430, "夜班")
    add(2, "location", "TAPE-0014", "B-04-01", 425, "夜班")
    add(2, "retire", "TAPE-0014", ts_offset=440, operator="库管", note="重复介质")
    add(2, "location", "TAPE-0014", "B-12-01", 445, "夜班")

    # 段4（写入段）：最新变动
    add(3, "location", "TAPE-0002", "A-04-02", 610, "早班")
    add(3, "location", "TAPE-0021", "B-11-01", 620, "早班")
    add(3, "location", "TAPE-0006", "E-01-01", 630, "早班")
    add(3, "location", "TAPE-0002", "A-04-03", 640, "早班")
    add(3, "retire", "TAPE-0008", ts_offset=650, operator="库管", note="磁带断裂")
    add(3, "location", "TAPE-0008", "D-02-01", 645, "早班")

    # 按段/序号排列
    events.sort(key=lambda item: (item[1]["seq"]))
    seg_entries: list[list[dict]] = [[] for _ in segments]
    for seg_index, entry in events:
        seg_entries[seg_index].append(entry)
    for idx, seg in enumerate(segments):
        seg["entry_count"] = len(seg_entries[idx])

    return {"segments": segments, "seg_entries": seg_entries, "last_seq": seq, "seg_ids": seg_ids}


def seed_demo_data(data_dir: Path) -> None:
    """直接写出演示用的段文件与清单（不经过应用逻辑，便于自测起点）。"""
    demo = build_demo()
    data_dir = Path(data_dir)
    segments_dir = data_dir / "segments"
    inventories_dir = data_dir / "inventories"
    segments_dir.mkdir(parents=True, exist_ok=True)
    inventories_dir.mkdir(parents=True, exist_ok=True)
    for seg, entries in zip(demo["segments"], demo["seg_entries"]):
        path = segments_dir / seg["file"]
        with open(path, "w", encoding="utf-8") as fh:
            for entry in entries:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    state = {
        "version": 1,
        "created_at": _now(0),
        "last_seq": demo["last_seq"],
        "segments": demo["segments"],
        "inventories": [],
        "note": "演示数据：4 个段，含已退役磁带。",
    }
    with open(data_dir / "state.json", "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
