"""Flask 应用：磁带库盘点与移架登记（本地演示）。"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from flask import Flask, jsonify, render_template, request, url_for

from .core import MergeWriteError, TapeError, TapeLibrary
from .seed import seed_demo_data

DATA_DIR = Path(os.environ.get("TAPE_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DEMO_MODE = os.environ.get("TAPE_DEMO_MODE", "1") == "1"


def create_app(data_dir: str | os.PathLike[str] | None = None) -> Flask:
    app = Flask(__name__)
    app.config["DATA_DIR"] = str(data_dir or DATA_DIR)
    app.config["DEMO_MODE"] = DEMO_MODE
    app.config["SEED_DEMO"] = os.environ.get("TAPE_SEED_DEMO", "1") == "1"

    state = {"library": None}
    state_lock = threading.Lock()

    def get_library() -> TapeLibrary:
        with state_lock:
            if state["library"] is None:
                data_path = Path(app.config["DATA_DIR"])
                data_path.mkdir(parents=True, exist_ok=True)
                if app.config["SEED_DEMO"] and not (data_path / "state.json").exists():
                    seed_demo_data(data_path)
                state["library"] = TapeLibrary(data_path)
            return state["library"]

    def reset_library() -> TapeLibrary:
        import shutil

        with state_lock:
            data_path = Path(app.config["DATA_DIR"])
            if data_path.exists():
                shutil.rmtree(data_path)
            data_path.mkdir(parents=True, exist_ok=True)
            seed_demo_data(data_path)
            state["library"] = TapeLibrary(data_path)
            return state["library"]

    app.get_library = get_library  # 测试注入用
    app.reset_library = reset_library

    @app.context_processor
    def inject_globals():
        return {"demo_mode": app.config["DEMO_MODE"]}

    # ------------------------------------------------------------------ 页面
    def render_index_page(barcode: str = "", lookup: dict | None = None):
        library = get_library()
        tape = lookup["tape"] if lookup else None
        return render_template(
            "index.html",
            summary=library.summary(),
            segments=library.list_segments(),
            pairs=library.adjacent_pairs(),
            inventories=library.list_inventories(),
            barcode=barcode,
            tape=tape,
            tape_not_found=lookup is not None and tape is None,
            lookup=lookup,
        )

    @app.get("/")
    def index():
        barcode = request.args.get("barcode", "").strip()
        lookup = None
        if barcode:
            try:
                lookup = get_library().lookup_tape(barcode)
            except TapeError:
                lookup = None  # 非法条码：照常渲染页面，由表单提示重新输入
        return render_index_page(barcode, lookup)

    @app.get("/tapes/<barcode>")
    def tape_page(barcode: str):
        lookup = get_library().lookup_tape(barcode)
        return render_index_page(barcode, lookup)

    @app.get("/inventories/<inv_id>")
    def inventory_page(inv_id: str):
        library = get_library()
        try:
            progress = library.inventory_progress(inv_id)
        except TapeError as exc:
            return render_template("error.html", message=str(exc)), 404
        return render_template("inventory.html", **progress)

    @app.get("/demo")
    def demo_page():
        return render_template("demo.html", seeded=Path(app.config["DATA_DIR"]).exists())

    # ------------------------------------------------------------------ 查询 API
    @app.get("/api/health")
    def health():
        return jsonify({"ok": True})

    @app.get("/api/summary")
    def api_summary():
        library = get_library()
        return jsonify({"ok": True, "summary": library.summary()})

    @app.get("/api/tapes/<barcode>")
    def api_tape(barcode: str):
        library = get_library()
        lookup = library.lookup_tape(barcode)
        meta = {"lines_read": lookup["lines_read"], "rebuilt": lookup["rebuilt"]}
        if lookup["tape"] is None:
            return jsonify({"ok": False, "error": "目录中没有该条码。", "lookup": meta}), 404
        return jsonify({"ok": True, "tape": lookup["tape"], "lookup": meta})

    @app.post("/api/index/rebuild")
    def api_index_rebuild():
        library = get_library()
        return jsonify({"ok": True, "result": library.rebuild_index()})

    # ------------------------------------------------------------------ 登记 API
    @app.post("/api/tapes/place")
    def api_place():
        library = get_library()
        payload = _payload()
        try:
            entry = library.place(payload.get("barcode", ""), payload.get("shelf", ""), payload.get("operator", ""))
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "entry": entry})

    @app.post("/api/tapes/retire")
    def api_retire():
        library = get_library()
        payload = _payload()
        try:
            entry = library.retire(
                payload.get("barcode", ""), payload.get("operator", ""), payload.get("note", "")
            )
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "entry": entry})

    # ------------------------------------------------------------------ 段 API
    @app.get("/api/segments")
    def api_segments():
        library = get_library()
        return jsonify(
            {
                "ok": True,
                "segments": library.list_segments(),
                "pairs": library.adjacent_pairs(),
            }
        )

    @app.post("/api/segments/seal")
    def api_seal():
        library = get_library()
        try:
            seg = library.seal_active()
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "segment": seg})

    @app.post("/api/segments/merge")
    def api_merge():
        library = get_library()
        payload = _payload()
        left = payload.get("left", "")
        right = payload.get("right", "")
        simulate = bool(payload.get("simulate_failure"))
        delay = float(payload.get("delay_seconds") or 0)
        try:
            result = library.merge_adjacent(left, right, simulate_failure=simulate, delay_seconds=delay)
        except MergeWriteError as exc:
            return jsonify({"ok": False, "error": str(exc), "merge_failed": True}), 409
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "result": result})

    # ------------------------------------------------------------------ 盘点 API
    @app.post("/api/inventories")
    def api_start_inventory():
        library = get_library()
        payload = _payload()
        try:
            inv = library.start_inventory(payload.get("operator", ""))
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "inventory": inv, "url": url_for("inventory_page", inv_id=inv["id"])})

    @app.get("/api/inventories/<inv_id>")
    def api_inventory(inv_id: str):
        library = get_library()
        try:
            return jsonify({"ok": True, **library.inventory_progress(inv_id)})
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404

    @app.get("/api/inventories/<inv_id>/lookup/<barcode>")
    def api_inventory_lookup(inv_id: str, barcode: str):
        library = get_library()
        try:
            result = library.snapshot_lookup(inv_id, barcode)
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404
        return jsonify({"ok": True, **result})

    @app.post("/api/inventories/<inv_id>/check")
    def api_inventory_check(inv_id: str):
        library = get_library()
        payload = _payload()
        try:
            record = library.check_inventory(
                inv_id,
                payload.get("barcode", ""),
                bool(payload.get("found")),
                payload.get("operator", ""),
                payload.get("note", ""),
            )
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "record": record})

    @app.post("/api/inventories/<inv_id>/close")
    def api_close_inventory(inv_id: str):
        library = get_library()
        try:
            result = library.close_inventory(inv_id)
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, **result})

    @app.post("/api/inventories/<inv_id>/gc")
    def api_inventory_gc(inv_id: str):
        library = get_library()
        try:
            library.get_inventory(inv_id)
            reclaimed = library.collect_garbage()
        except TapeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "reclaimed": reclaimed})

    # ------------------------------------------------------------------ 演示
    @app.post("/api/demo/reset")
    def api_demo_reset():
        if not app.config["DEMO_MODE"]:
            return jsonify({"ok": False, "error": "演示重置未启用。"}), 403
        reset_library()
        return jsonify({"ok": True, "redirect": url_for("index")})

    @app.errorhandler(TapeError)
    def handle_tape_error(exc: TapeError):
        return jsonify({"ok": False, "error": str(exc)}), 400

    return app


def _payload() -> dict:
    if request.is_json:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}
    return request.form.to_dict()


app = create_app()


def main() -> None:
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)


if __name__ == "__main__":
    main()
