"""
Wave G1 통합 검증 테스트:
1. gui/retouch_editor.py: 순백(#FFFFFF)·순흑(#000000) 단색 브러시, 원형/사각 드래그, 원본 비교, source 전달, 단축키
2. generator/asset_manager.py: dist/novelchat/ 탐색·경로보안·리터치 백업(.origin)·복원, _batch_manifest 시드, misc_assets
3. gui/api_routes.py: source=dist (/rosters, /gallery/assets, /image, /retouch/save, /restore_origin), reuse_seed 리롤
4. gui/gallery.py: sort_gallery_items (code_asc / mtime_desc), build_image_api_url(source="dist")
"""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from generator.asset_manager import AssetManager
from gui.api_routes import register_api_routes
from gui.gallery import build_image_api_url, sort_gallery_items
from gui.job_manager import GlobalJobManager, JobExecutionContext
from gui.retouch_editor import RETOUCH_EDITOR_HTML, build_retouch_editor_script


def _save_solid_webp(path: Path, rgb: tuple[int, int, int], size: tuple[int, int] = (24, 24)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, rgb).save(path, format="WEBP", quality=95)


def _encode_png_data_url(rgb: tuple[int, int, int], size: tuple[int, int] = (24, 24)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _build_wave_g1_root(tmp_path: Path) -> Path:
    pose_db = {
        "emotions": {
            "0": {"label": "평상", "prompt": "standing"},
            "1": {"label": "미소", "prompt": "smile"},
        },
        "h_scenes": {
            "80": {"label": "정상위", "prompt": "missionary", "required_outfit": "nude"},
        },
    }
    (tmp_path / "pose_database.json").write_text(json.dumps(pose_db), encoding="utf-8")

    # projects/demo 세팅 (+ _batch_manifest.json + references/)
    proj_roster = tmp_path / "projects" / "demo"
    (proj_roster / "characters").mkdir(parents=True)
    (proj_roster / "characters" / "rei.json").write_text(
        json.dumps({"prefix": "rei", "name": "레이", "char_prompt": "1girl", "gender": "female"}),
        encoding="utf-8",
    )
    char_dir = proj_roster / "assets" / "rei"
    origin_dir = proj_roster / "assets" / "rei_origin"
    _save_solid_webp(char_dir / "rei_000.webp", (10, 20, 30))
    _save_solid_webp(origin_dir / "rei_000.webp", (200, 210, 220))
    _save_solid_webp(char_dir / "rei_001.webp", (30, 40, 50))
    (char_dir / "_batch_manifest.json").write_text(
        json.dumps({
            "timestamp": "2026-12-02 05:00:00",
            "items": [
                {"code": "000", "output_filename": "rei_000.webp", "seed": 777123},
                {"code": "001", "output_filename": "rei_001.webp", "seed": 888456, "timestamp": "2026-12-02 05:01:00"},
            ],
        }),
        encoding="utf-8",
    )
    ref_dir = proj_roster / "references"
    ref_dir.mkdir(parents=True)
    Image.new("RGB", (16, 16), (90, 90, 90)).save(ref_dir / "rei_base.png", format="PNG")

    # dist/novelchat/demo 세팅
    dist_char_dir = tmp_path / "dist" / "novelchat" / "demo" / "rei"
    _save_solid_webp(dist_char_dir / "평상_000.webp", (120, 130, 140))
    _save_solid_webp(dist_char_dir / "정상위_080.webp", (0, 0, 0))
    return tmp_path


def test_retouch_editor_v2_solid_brushes_and_shape_tools() -> None:
    """리터치 에디터 v2 UI 및 스크립트에 순백/순흑/사각/비교/source 계약이 포함되어야 한다."""
    for required_id in (
        "kiroBtnSolidWhite",
        "kiroBtnShapeToggle",
        "kiroBtnCompare",
        "kiroBtnWhiteBrush",
        "kiroBtnBlackBrush",
        "kiroBtnEraser",
        "kiroBtnLoadOrigin",
    ):
        assert required_id in RETOUCH_EDITOR_HTML

    script = build_retouch_editor_script()
    for token in (
        "solid_white",
        "#FFFFFF",
        "#000000",
        "toggleKiroBrushShape",
        "toggleKiroCompareOrigin",
        "state.source",
        "source: state.source",
        "Escape",
        "ctrlKey",
    ):
        assert token in script


def test_asset_manager_dist_manifest_and_misc_assets(tmp_path: Path) -> None:
    """AssetManager 는 dist/ 탐색·백업(.origin)·복원과 manifest 시드, references 수집을 지원한다."""
    root = _build_wave_g1_root(tmp_path)
    am = AssetManager(root)

    # 1) projects/ manifest 시드 + misc_assets
    matrix = am.build_gallery_matrix("demo")
    assert matrix["source"] == "projects"
    rei_assets = {a["code_str"]: a for a in matrix["characters"][0]["assets"]}
    assert rei_assets["000"]["seed"] == 777123
    assert rei_assets["001"]["seed"] == 888456
    assert rei_assets["001"]["generated_at"] == "2026-12-02 05:01:00"
    assert len(matrix["misc_assets"]) == 1
    assert matrix["misc_assets"][0]["category"] == "reference"

    # 2) dist/ 탐색 및 traversal 차단
    assert am.list_dist_rosters() == ["demo"]
    with pytest.raises(PermissionError):
        am.resolve_dist_safe_path("../../projects/demo/assets/rei/rei_000.webp")

    dist_matrix = am.build_dist_gallery_matrix("demo")
    assert dist_matrix["source"] == "dist"
    assert dist_matrix["characters"][0]["name"] == "rei"
    assert dist_matrix["characters"][0]["total_assets"] == 2
    dist_by_code = {a["code_str"]: a for a in dist_matrix["characters"][0]["assets"]}
    # 평상_000.webp 는 projects/demo/assets/rei_origin/rei_000.webp 를 자동 폴백으로 찾는다.
    assert dist_by_code["000"]["has_origin"] is True
    assert dist_by_code["080"]["has_origin"] is False

    # 3) dist/ 리터치 저장 시 .origin 선제 백업 + 복원 검증
    save_res = am.save_dist_retouched_image(
        "demo/rei/정상위_080.webp",
        _encode_png_data_url((255, 255, 255)),
    )
    assert save_res["success"] is True
    assert save_res["source"] == "dist"
    assert save_res["origin_backed_up"] is True

    origin_file = root / "dist" / "novelchat" / ".origin" / "demo" / "rei" / "정상위_080.webp"
    assert origin_file.is_file()
    with Image.open(root / "dist" / "novelchat" / "demo" / "rei" / "정상위_080.webp") as img:
        assert img.getpixel((12, 12))[0] > 240

    restore_res = am.restore_dist_from_origin("demo/rei/정상위_080.webp")
    assert restore_res["success"] is True
    with Image.open(root / "dist" / "novelchat" / "demo" / "rei" / "정상위_080.webp") as restored:
        r, g, b = restored.getpixel((12, 12))
        assert r <= 10 and g <= 10 and b <= 10


def test_api_routes_dist_and_reuse_seed_reroll(tmp_path: Path) -> None:
    """FastAPI /api/* 는 source=dist 및 reuse_seed=True 골든 시드 주입을 지원해야 한다."""
    root = _build_wave_g1_root(tmp_path)
    am = AssetManager(root)
    jm = GlobalJobManager(interrupt_fn=lambda: None)
    captured: list[dict[str, Any]] = []

    def fake_reroll(opts: Any, roster: Any, hooks: Any) -> int:
        captured.append({"prefix": opts.prefix, "codes": opts.codes, "seed": getattr(opts, "seed", None)})
        return 0

    app = FastAPI()
    register_api_routes(app, root, asset_manager=am, job_manager=jm, reroll_executor=fake_reroll)
    client = TestClient(app)

    # dist 로스터 / 매트릭스 / 이미지 조회
    r_rosters = client.get("/api/rosters", params={"source": "dist"})
    assert r_rosters.status_code == 200
    assert r_rosters.json()["rosters"] == ["demo"]

    r_mat = client.get("/api/gallery/assets", params={"roster": "demo", "source": "dist"})
    assert r_mat.status_code == 200
    assert r_mat.json()["source"] == "dist"
    assert r_mat.json()["characters"][0]["total_assets"] == 2

    r_img = client.get("/api/image", params={"path": "demo/rei/평상_000.webp", "source": "dist"})
    assert r_img.status_code == 200
    assert r_img.headers["cache-control"].startswith("no-store")

    # dist 리터치 저장 + origin=1 조회 + 원본 복원
    r_save = client.post(
        "/api/retouch/save",
        json={"path": "demo/rei/정상위_080.webp", "source": "dist", "image_base64": _encode_png_data_url((255, 255, 255))},
    )
    assert r_save.status_code == 200
    assert r_save.json()["origin_backed_up"] is True

    r_orig = client.get("/api/image", params={"path": "demo/rei/정상위_080.webp", "origin": 1, "source": "dist"})
    assert r_orig.status_code == 200

    r_rest = client.post("/api/restore_origin", json={"path": "demo/rei/정상위_080.webp", "source": "dist"})
    assert r_rest.status_code == 200

    # reuse_seed=True 리롤 시 _batch_manifest.json 시드 자동 주입
    r_reroll = client.post(
        "/api/reroll",
        json={"roster": "demo", "char": "rei", "code": "000", "reuse_seed": True},
    )
    assert r_reroll.status_code == 200
    assert r_reroll.json()["seed_used"] == 777123
    assert jm.wait_idle(timeout=3.0) is True
    assert len(captured) == 1
    assert captured[0]["seed"] == 777123


def test_gallery_sort_and_url_helpers() -> None:
    """sort_gallery_items (code_asc / mtime_desc) 및 build_image_api_url(source=dist) 를 검증한다."""
    items = [
        {"prefix": "rei", "code_str": "010", "filename": "rei_010.webp", "mtime": 100.0},
        {"prefix": "rei", "code_str": "001", "filename": "rei_001.webp", "mtime": 300.0},
        {"prefix": "rei", "code_str": "005", "filename": "rei_005.webp", "mtime": 200.0},
    ]
    by_code = [it["code_str"] for it in sort_gallery_items(items, "code_asc")]
    assert by_code == ["001", "005", "010"]

    by_mtime = [it["code_str"] for it in sort_gallery_items(items, "mtime_desc")]
    assert by_mtime == ["001", "005", "010"]

    items[0]["mtime"] = 999.0
    by_mtime2 = [it["code_str"] for it in sort_gallery_items(items, "mtime_desc")]
    assert by_mtime2 == ["010", "001", "005"]

    assert build_image_api_url("demo/rei/rei_000.webp") == "/api/image?path=demo/rei/rei_000.webp"
    assert (
        build_image_api_url("demo/rei/평상_000.webp", origin=True, version=123, source="dist")
        == "/api/image?path=demo/rei/%ED%8F%89%EC%83%81_000.webp&origin=1&t=123&source=dist"
    )
