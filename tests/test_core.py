"""核心逻辑测试：追加段、退役终态、盘点快照、相邻段归并、失败回退、段回收。"""

import json
import os
import threading
import time

import pytest

from tape_library.core import MergeWriteError, TapeError, TapeLibrary
from tape_library.seed import seed_demo_data


def seg(lib):
    return lib._segments()


def entries(lib, s):
    return lib._read_segment_entries(s)


def all_entries(lib):
    out = []
    for s in seg(lib):
        out.extend(entries(lib, s))
    return sorted(out, key=lambda e: e["seq"])


def test_lookup_and_history(seeded):
    tape = seeded.get_tape("TAPE-0002")
    assert tape["status"] == "placed"
    assert tape["shelf"] == "A-04-03"
    assert [h["shelf"] for h in tape["history"]] == ["A-02-01", "A-04-02", "A-04-03"]
    assert seeded.get_tape("NOPE") is None


def test_merge_keeps_current_location_and_drops_overwritten_history(seeded):
    before = seeded.get_tape("TAPE-0002")
    s = seg(seeded)
    seeded.merge_adjacent(s[0]["id"], s[1]["id"])
    after = seeded.get_tape("TAPE-0002")
    # 当前库位不变；段 1 中已被段 4 覆盖的旧库位 A-02-01 被删除
    assert after["shelf"] == before["shelf"] == "A-04-03"
    assert [h["seq"] for h in after["history"]] == [33, 36]
    # 未被覆盖的历史位置仍保留
    assert seeded.get_tape("TAPE-0007")["history"][0]["shelf"] == "C-05-01"




def test_append_only_and_retirement_terminal(seeded):
    before = all_entries(seeded)
    seeded.place("TAPE-0006", "E-02-01", "值班员")
    after = all_entries(seeded)
    assert len(after) == len(before) + 1
    # 旧文件内容原样保留，新条目追加在当前写入段末尾
    for old in before:
        assert old in after
    active = [s for s in seg(seeded) if s["status"] == "active"][-1]
    assert entries(seeded, active)[-1]["shelf"] == "E-02-01"

    assert seeded.get_tape("TAPE-0008")["status"] == "retired"
    assert seeded.get_tape("TAPE-0008")["shelf"] is None
    with pytest.raises(TapeError):
        seeded.place("TAPE-0008", "A-01-01")
    with pytest.raises(TapeError):
        seeded.retire("TAPE-0008")


def test_retire_requires_existing(seeded):
    with pytest.raises(TapeError):
        seeded.retire("UNKNOWN-TAPE")


def test_inventory_snapshot_does_not_copy(seeded):
    before_segments = {s["id"]: entries(seeded, s) for s in seg(seeded)}
    inv = seeded.start_inventory("值班员")
    # 开始盘点只封存写入段并记录段引用，不产生目录副本
    snap = json.loads((seeded.inventories_dir / inv["id"] / "snapshot.json").read_text())
    assert set(snap) == {"inventory_id", "created_at", "operator", "segment_ids", "max_seq", "expected_count", "note"}
    assert "entries" not in snap
    assert set(snap["segment_ids"]) == {s["id"] for s in seg(seeded) if s["status"] == "sealed"}
    # 原有段文件内容逐字节未变
    after_segments = {s["id"]: entries(seeded, s) for s in seg(seeded)}
    for seg_id, old_entries in before_segments.items():
        assert after_segments[seg_id] == old_entries
    assert seeded.get_inventory(inv["id"])["status"] == "open"


def test_inventory_lookup_uses_start_state(seeded):
    inv = seeded.start_inventory("值班员")
    lookup = seeded.snapshot_lookup(inv["id"], "TAPE-0003")
    assert lookup["snapshot_shelf"] == "C-02-03"
    # 盘点期间的移架不会改变开始目录
    seeded.place("TAPE-0003", "Z-99-01", "值班员")
    lookup = seeded.snapshot_lookup(inv["id"], "TAPE-0003")
    assert lookup["snapshot_shelf"] == "C-02-03"
    assert lookup["current"]["shelf"] == "Z-99-01"
    # 退役磁带在开始目录中即为退役
    lookup = seeded.snapshot_lookup(inv["id"], "TAPE-0013")
    assert lookup["retired_at_start"] is True
    assert lookup["snapshot_shelf"] is None


def test_inventory_found_reports_relocated_and_missing(seeded):
    inv = seeded.start_inventory("值班员")
    # 盘点期间把 TAPE-0003 从 C-02-03 移走
    seeded.place("TAPE-0003", "C-09-09", "值班员")
    rec = seeded.check_inventory(inv["id"], "TAPE-0003", True, "值班员")
    assert rec["result"] == "relocated"
    assert rec["expected_shelf"] == "C-02-03"
    assert rec["current_shelf"] == "C-09-09"

    rec = seeded.check_inventory(inv["id"], "TAPE-0001", True, "值班员")
    assert rec["result"] == "found"

    rec = seeded.check_inventory(inv["id"], "TAPE-0002", False, "值班员")
    assert rec["result"] == "missing"

    with pytest.raises(TapeError):
        seeded.check_inventory(inv["id"], "TAPE-9999", False, "值班员")


def test_inventory_continues_while_open_then_close_blocks(seeded):
    inv = seeded.start_inventory("值班员")
    progress = seeded.inventory_progress(inv["id"])
    assert progress["closed"] is False
    assert progress["stats"]["total"] > 0
    seeded.place("TAPE-0021X", "B-12-01", "值班员")
    # 目录外扫描仍可登记
    seeded.check_inventory(inv["id"], "TAPE-0021X", True, "值班员")
    seeded.close_inventory(inv["id"])
    with pytest.raises(TapeError):
        seeded.check_inventory(inv["id"], "TAPE-0001", True, "值班员")
    with pytest.raises(TapeError):
        seeded.snapshot_lookup(inv["id"], "TAPE-0001")


def test_merge_removes_overwritten_entries(seeded):
    s = seg(seeded)
    left, right = s[0]["id"], s[1]["id"]
    old_live = seeded._effective(seeded._live_entries_locked())
    eligible_before = len(entries(seeded, s[0])) + len(entries(seeded, s[1]))
    result = seeded.merge_adjacent(left, right)
    merged_seg = next(x for x in seg(seeded) if x["id"] == result["merged_id"])
    merged_entries = entries(seeded, merged_seg)
    assert len(merged_entries) == result["kept_count"]
    assert result["kept_count"] < eligible_before
    assert result["dropped_count"] == eligible_before - result["kept_count"]

    new_live = seeded._effective(seeded._live_entries_locked())
    old_view = {b: (v["status"], v["shelf"]) for b, v in old_live.items()}
    new_view = {b: (v["status"], v["shelf"]) for b, v in new_live.items()}
    assert new_view == old_view  # 解析结果完全等价
    # 旧段被回收（无盘点保护）
    assert result["reclaimed"] == [left, right]
    for old_id in (left, right):
        assert not (seeded.segments_dir / f"{old_id}.jsonl").exists()
    assert seeded.get_tape("TAPE-0003")["shelf"] == "C-02-03"


def test_merge_never_revives_retired_tape(seeded):
    # TAPE-0013 在段 1 中有库位，退役记录也在段 1，位于被归并的段内
    s = seg(seeded)
    retired_before = {
        b for b, v in seeded._effective(seeded._live_entries_locked()).items() if v["status"] == "retired"
    }
    seeded.merge_adjacent(s[0]["id"], s[1]["id"])
    after = seeded._effective(seeded._live_entries_locked())
    for barcode in retired_before:
        assert after[barcode]["status"] == "retired", barcode
        assert after[barcode]["shelf"] is None
    # TAPE-0013 的旧库位记录不应留在归并结果里
    merged = next(x for x in seg(seeded) if x["status"] == "sealed")
    text = " ".join(e.get("shelf") or "" for e in entries(seeded, merged))
    assert "B-07-02" not in text


def test_merge_requires_adjacent(seeded):
    s = seg(seeded)
    with pytest.raises(TapeError):
        seeded.merge_adjacent(s[0]["id"], s[2]["id"])


def test_merge_active_seals_it(seeded):
    s = seg(seeded)
    active = [x for x in s if x["status"] == "active"][0]
    prev = s[s.index(active) - 1]
    result = seeded.merge_adjacent(prev["id"], active["id"])
    # 归并写入段前会先封存它，并留下一个空的新写入段
    actives = [x for x in seg(seeded) if x["status"] == "active"]
    assert len(actives) == 1
    assert actives[0]["entry_count"] == 0
    assert result["merged_id"] not in {x["id"] for x in actives}


def test_merge_failure_keeps_original_segments_and_new_records(seeded):
    s = seg(seeded)
    snapshot_before = {x["id"]: entries(seeded, x) for x in s}
    seeded.place("TAPE-0006", "E-02-01", "值班员")
    snapshot_with_new = {x["id"]: entries(seeded, x) for x in s}
    with pytest.raises(MergeWriteError):
        seeded.merge_adjacent(s[0]["id"], s[1]["id"], simulate_failure=True)
    s_after = seg(seeded)
    assert [x["id"] for x in s_after] == [x["id"] for x in s]
    for seg_id, exp in snapshot_with_new.items():
        assert entries(seeded, s_after[[x["id"] for x in s_after].index(seg_id)]) == exp
    assert seeded.get_tape("TAPE-0006")["shelf"] == "E-02-01"
    # 没有留下半成品文件
    assert not list(seeded.segments_dir.glob("*.tmp"))


def test_merge_failure_during_active_merge_keeps_active(seeded):
    s = seg(seeded)
    active = s[-1]
    with pytest.raises(MergeWriteError):
        seeded.merge_adjacent(s[-2]["id"], active["id"], simulate_failure=True)
    # 封存动作已发生，但写入段和记录都还在
    active_now = [x for x in seg(seeded) if x["status"] == "active"]
    assert len(active_now) == 1
    assert seeded.get_tape("TAPE-0002")["shelf"] == "A-04-03"


def test_merge_keeps_snapshot_segments_until_inventory_closes(seeded):
    inv = seeded.start_inventory("值班员")
    s = seg(seeded)
    # 盘点开始后封存了写入段，再新建空写入段
    left, right = s[0]["id"], s[1]["id"]
    protected = seeded._protected_dir(inv["id"])
    # 开始盘点时用硬链接保护段文件：不复制内容（同 inode）
    for seg_id in (left, right):
        assert os.path.samefile(seeded.segments_dir / f"{seg_id}.jsonl", protected / f"{seg_id}.jsonl")
    result = seeded.merge_adjacent(left, right)
    # 旧段文件可回收；盘点通过 inventories/<id>/protected 下的硬链接仍能读开始目录
    assert set(result["reclaimed"]) == {left, right}
    for old_id in (left, right):
        assert not (seeded.segments_dir / f"{old_id}.jsonl").exists()
        assert (seeded._protected_dir(inv["id"]) / f"{old_id}.jsonl").exists()
    lookup = seeded.snapshot_lookup(inv["id"], "TAPE-0001")
    assert lookup["snapshot_shelf"] == "A-01-01"
    seeded.close_inventory(inv["id"])
    assert not (seeded._protected_dir(inv["id"])).exists()
    rebuilt = TapeLibrary(seeded.root)  # 模拟重启
    gced = rebuilt.collect_garbage()
    assert gced == []
    lookup_after = rebuilt.get_tape("TAPE-0001")
    assert lookup_after["shelf"] == "A-01-01"
    # 重新打开后目录解析仍一致
    assert rebuilt.get_tape("TAPE-0001")["shelf"] == "A-01-01"


def test_symlink_fallback_keeps_segments_until_close(seeded):
    """跨文件系统无法硬链接时退化为软链接，原段保留到盘点结束，快照仍可读。"""
    inv = seeded.start_inventory("值班员")
    s = seg(seeded)
    pdir = seeded._protected_dir(inv["id"])
    for seg_id in inv["snapshot"]["segment_ids"]:
        dst = pdir / f"{seg_id}.jsonl"
        dst.unlink()
        os.symlink(seeded.segments_dir / dst.name, dst)
    result = seeded.merge_adjacent(s[0]["id"], s[1]["id"])
    assert result["reclaimed"] == []
    assert seeded.snapshot_lookup(inv["id"], "TAPE-0001")["snapshot_shelf"] == "A-01-01"
    closed = seeded.close_inventory(inv["id"])
    assert set(closed["reclaimed"]) == {s[0]["id"], s[1]["id"]}
    for seg_id in (s[0]["id"], s[1]["id"]):
        assert not (seeded.segments_dir / f"{seg_id}.jsonl").exists()


def test_inventory_snapshot_survives_restart_and_gc(seeded):
    inv = seeded.start_inventory("值班员")
    s = seg(seeded)
    seeded.merge_adjacent(s[0]["id"], s[1]["id"])
    seeded.collect_garbage()
    reopened = TapeLibrary(seeded.root)
    lookup = reopened.snapshot_lookup(inv["id"], "TAPE-0002")
    assert lookup["snapshot_shelf"] == "A-04-03"
    progress = reopened.inventory_progress(inv["id"])
    assert len(progress["expected"]) == inv["expected_count"]


def test_inventory_expected_uses_fence_not_new_records(seeded):
    inv = seeded.start_inventory("值班员")
    seeded.place("TAPE-0022", "F-01-01", "值班员")  # 开始盘点后新增条码
    seeded.retire("TAPE-0003", "值班员", "")
    progress = seeded.inventory_progress(inv["id"])
    expected_barcodes = {r["barcode"] for r in progress["expected"]}
    assert "TAPE-0022" not in expected_barcodes
    # TAPE-0003 开始盘点时在架，仍应列入预期，扫描时记为盘点期间退役
    row = next(r for r in progress["expected"] if r["barcode"] == "TAPE-0003")
    rec = seeded.check_inventory(inv["id"], "TAPE-0003", True, "值班员")
    assert rec["result"] == "retired_since"


def test_restart_recovers_state(seeded):
    seeded.place("TAPE-0006", "E-02-01", "值班员")
    reopened = TapeLibrary(seeded.root)
    assert reopened.get_tape("TAPE-0006")["shelf"] == "E-02-01"
    # 重启后继续追加序号，不重复
    entry = reopened.place("TAPE-0005", "A-12-03", "值班员")
    assert entry["seq"] == seeded._state["last_seq"] + 1
    ids = [e["seq"] for e in all_entries(reopened)]
    assert len(ids) == len(set(ids))


def test_concurrent_place_during_merge_slow(seeded):
    s = seg(seeded)
    results = {}

    def do_merge():
        try:
            results["merge"] = seeded.merge_adjacent(s[0]["id"], s[1]["id"], delay_seconds=0.35)
        except Exception as exc:  # noqa: BLE001
            results["merge_error"] = exc

    t = threading.Thread(target=do_merge)
    t.start()
    time.sleep(0.1)
    # 归并写盘期间的值班登记应立即完成（锁只在提交时短暂持有）
    start = time.monotonic()
    seeded.place("TAPE-0006", "E-02-01", "值班员")
    elapsed = time.monotonic() - start
    t.join()
    assert elapsed < 0.3, elapsed
    assert "merge" in results
    assert seeded.get_tape("TAPE-0006")["shelf"] == "E-02-01"


def test_compaction_drops_old_retire_record(seeded):
    """同一磁带出现更晚的退役记录时，段内旧退役记录应被删除。"""
    s = seg(seeded)
    # 段 3 中 TAPE-0014 的库位 seq 31 早于退役 seq 32 → 保留；拼接后不会复活退役带。
    selected_old = seeded._read_segment_entries(s[2])
    all_live = seeded._live_entries_locked()
    kept = seeded.compact_entries(selected_old, all_live)
    kept_keys = {(e["barcode"], e["seq"]) for e in kept}
    for e in selected_old:
        if e["type"] != "retire":
            continue
        newer_retires = [
            x for x in all_live
            if x["barcode"] == e["barcode"] and x["type"] == "retire" and x["seq"] > e["seq"]
        ]
        if newer_retires:
            assert (e["barcode"], e["seq"]) not in kept_keys


def test_seal_empty_rejected_and_new_write_segment(seeded):
    seeded.seal_active()
    segs = seg(seeded)
    assert segs[-1]["status"] == "active"
    assert segs[-1]["entry_count"] == 0
    with pytest.raises(TapeError):
        seeded.seal_active()
    assert seeded.place("TAPE-0023", "G-01-01", "值班员")["seq"] > 0


def test_legacy_retire_before_location_in_history(seeded):
    # 即使历史里旧库位记录排在退役记录之前，解析仍为退役
    tape = seeded.get_tape("TAPE-0013")
    assert [h["type"] for h in tape["history"]] == ["location", "retire"]
    assert tape["status"] == "retired"


# ------------------------------------------------------------------ 条码索引


def test_lookup_reads_only_barcode_lines(seeded):
    lookup = seeded.lookup_tape("TAPE-0002")
    assert lookup["tape"]["shelf"] == "A-04-03"
    assert lookup["lines_read"] == 3  # 只读该条码的 3 条记录
    assert lookup["rebuilt"] is False
    total = sum(s["entry_count"] for s in seg(seeded))
    assert total == 38
    assert lookup["lines_read"] < total
    # 未知条码一行正文都不用读
    missing = seeded.lookup_tape("NOPE")
    assert missing["tape"] is None
    assert missing["lines_read"] == 0


def test_index_file_stores_only_locations(seeded):
    payload = json.loads((seeded.root / "index.json").read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert payload["barcodes"]
    for refs in payload["barcodes"].values():
        for ref in refs:
            assert set(ref) == {"seg", "off"}  # 只有段与字节偏移
    text = json.dumps(payload["barcodes"], ensure_ascii=False)
    assert "A-04-03" not in text  # 索引不含库位内容
    assert "shelf" not in text and "operator" not in text


def test_lookup_reflects_registration_immediately(seeded):
    seeded.place("TAPE-0006", "E-02-01", "值班员")
    lookup = seeded.lookup_tape("TAPE-0006")
    assert lookup["tape"]["shelf"] == "E-02-01"
    assert lookup["lines_read"] == 3  # 2 条旧记录 + 1 条新登记
    seeded.retire("TAPE-0006", "值班员")
    lookup = seeded.lookup_tape("TAPE-0006")
    assert lookup["tape"]["status"] == "retired"
    assert lookup["lines_read"] == 4


def test_lookup_and_place_during_merge_write(seeded):
    s = seg(seeded)
    results = {}

    def do_merge():
        results["merge"] = seeded.merge_adjacent(s[0]["id"], s[1]["id"], delay_seconds=0.4)

    t = threading.Thread(target=do_merge)
    t.start()
    time.sleep(0.1)
    # 归并写新段期间：查带与登记都能完成
    lookup = seeded.lookup_tape("TAPE-0002")
    assert lookup["tape"]["shelf"] == "A-04-03"
    assert lookup["lines_read"] == 3
    seeded.place("TAPE-0003", "C-09-09", "值班员")
    t.join()
    assert "merge" in results
    # 归并提交后历史以新清单为准：被覆盖的旧记录不再出现
    assert [h["seq"] for h in seeded.get_tape("TAPE-0002")["history"]] == [33, 36]
    # 期间登记的记录仍然可查；段 2 中未被覆盖的记录随归并保留
    tape3 = seeded.get_tape("TAPE-0003")
    assert tape3["shelf"] == "C-09-09"
    assert [h["seq"] for h in tape3["history"]] == [15, 39]


def test_merge_failure_keeps_index_and_new_records(seeded):
    s = seg(seeded)
    seeded.place("TAPE-0006", "E-02-01", "值班员")
    with pytest.raises(MergeWriteError):
        seeded.merge_adjacent(s[0]["id"], s[1]["id"], simulate_failure=True)
    lookup = seeded.lookup_tape("TAPE-0006")
    assert lookup["tape"]["shelf"] == "E-02-01"
    assert lookup["lines_read"] == 3
    assert lookup["rebuilt"] is False
    # 失败后再归并成功，历史仍以新清单为准
    seeded.merge_adjacent(s[0]["id"], s[1]["id"])
    assert seeded.get_tape("TAPE-0006")["shelf"] == "E-02-01"


def test_old_catalog_without_index_works_directly(tmpdir):
    lib_dir = tmpdir / "data"
    seed_demo_data(lib_dir)  # 旧目录：没有 index.json
    assert not (lib_dir / "index.json").exists()
    lib = TapeLibrary(lib_dir)
    assert (lib_dir / "index.json").exists()  # 首次启动自动重建
    lookup = lib.lookup_tape("TAPE-0002")
    assert lookup["tape"]["shelf"] == "A-04-03"
    assert lookup["lines_read"] == 3


def test_restart_with_fresh_index_skips_full_scan(tmpdir, monkeypatch):
    lib_dir = tmpdir / "data"
    seed_demo_data(lib_dir)
    TapeLibrary(lib_dir).place("TAPE-0006", "E-02-01", "值班员")

    def boom(self, seg, path=None):
        raise AssertionError("索引新鲜时启动不应再扫描段文件")

    monkeypatch.setattr(TapeLibrary, "_scan_segment", boom)
    reopened = TapeLibrary(lib_dir)
    assert reopened.get_tape("TAPE-0006")["shelf"] == "E-02-01"
    assert reopened.summary()["record_count"] == 39


def test_restart_with_stale_index_rebuilds(tmpdir):
    lib_dir = tmpdir / "data"
    seed_demo_data(lib_dir)
    lib = TapeLibrary(lib_dir)
    lib.place("TAPE-0006", "E-02-01", "值班员")
    # 索引文件损坏 → 启动时全量重建
    (lib_dir / "index.json").write_text("{not json", encoding="utf-8")
    reopened = TapeLibrary(lib_dir)
    assert reopened.get_tape("TAPE-0006")["shelf"] == "E-02-01"
    # 段文件被外部追加（指纹字节数变化）→ 启动时重建并读到新记录
    active = [s for s in seg(reopened) if s["status"] == "active"][-1]
    with open(lib_dir / "segments" / active["file"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"seq": 999, "ts": "2026-12-02T00:00:00+00:00", "type": "location",
                             "barcode": "TAPE-0001", "shelf": "Z-99-99", "operator": "外部"}) + "\n")
    reopened2 = TapeLibrary(lib_dir)
    assert reopened2.get_tape("TAPE-0001")["shelf"] == "Z-99-99"


def test_lookup_self_heals_inconsistent_index(seeded):
    # 偏移越界 → 自动重建后回答正确
    refs = seeded._index["TAPE-0002"]
    seeded._index["TAPE-0002"] = [(refs[0][0], 10 ** 9)]
    lookup = seeded.lookup_tape("TAPE-0002")
    assert lookup["rebuilt"] is True
    assert lookup["tape"]["shelf"] == "A-04-03"
    # 偏移指向别的条码的记录 → 条码校验不一致 → 自动重建
    seeded._index["TAPE-0001"] = [seeded._index["TAPE-0002"][0]]
    lookup = seeded.lookup_tape("TAPE-0001")
    assert lookup["rebuilt"] is True
    assert lookup["tape"]["shelf"] == "A-01-01"


def test_summary_counts_match_full_scan(seeded):
    def full_scan_counts(lib):
        eff = lib._effective(lib._live_entries_locked())
        return (
            sum(1 for v in eff.values() if v["status"] == "placed"),
            sum(1 for v in eff.values() if v["status"] == "retired"),
        )

    assert (seeded.summary()["placed_count"], seeded.summary()["retired_count"]) == full_scan_counts(seeded)
    seeded.place("TAPE-0100", "N-01-01", "值班员")
    seeded.retire("TAPE-0005", "值班员")
    s = seg(seeded)
    seeded.merge_adjacent(s[0]["id"], s[1]["id"])
    summary = seeded.summary()
    assert (summary["placed_count"], summary["retired_count"]) == full_scan_counts(seeded)
    assert summary["record_count"] == len(seeded._live_entries_locked())
    assert summary["barcode_count"] == summary["placed_count"] + summary["retired_count"]
    assert summary["index"]["barcode_count"] == summary["barcode_count"]


def test_lookup_read_volume_independent_of_catalog_size(tmpdir):
    """目录变大后：查带读量只跟该条码的记录数有关，与目录总量无关。"""
    lib = TapeLibrary(tmpdir / "data")
    for i in range(600):
        lib.place(f"BULK-{i:05d}", f"S-{i % 40:02d}-01", "值班员")
    lib.seal_active()
    for i in range(0, 600, 2):
        lib.place(f"BULK-{i:05d}", f"S-{i % 40:02d}-02", "值班员")
    assert lib.summary()["record_count"] == 900
    lookup = lib.lookup_tape("BULK-00100")
    assert lookup["lines_read"] == 2
    assert [h["shelf"] for h in lookup["tape"]["history"]] == ["S-20-01", "S-20-02"]
    # 重启（索引新鲜，直接装载）后读量不变
    reopened = TapeLibrary(tmpdir / "data")
    assert reopened.lookup_tape("BULK-00100")["lines_read"] == 2
    assert reopened.lookup_tape("BULK-00001")["lines_read"] == 1
