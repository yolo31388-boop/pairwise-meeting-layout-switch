"""六个修复点与管线函数的行为测试（原契约测试保持不变）。"""

from copy import deepcopy

import pytest

import web.meetinglayout as mod


# --- 1. 布局按共享优先 -----------------------------------------------------

def test_share_puts_stage_first_and_keeps_tiles_full_size():
    res = mod.mtl_share_priority(
        {"width": 1280, "height": 720, "sharing": True}
    )
    stage = res["stage"]
    assert res["sharing"] is True
    assert stage["width"] > res["sidebar"]["width"] * 2
    assert res["stage_ratio"] >= 0.6
    # 摄像头格子仍是完整 4:3 画面，而不是一条细缝
    for tile in res["tiles"]:
        assert tile["width"] >= 96
    assert all(
        abs(tile["width"] / tile["height"] - 4 / 3) < 1e-3
        for tile in res["tiles"]
    )


def test_share_stage_never_collapses_under_sidebar_pressure():
    res = mod.mtl_share_priority(
        {
            "width": 320,
            "height": 240,
            "sharing": True,
            "sidebar_ratio": 0.9,
            "sidebar_max_ratio": 0.9,
        }
    )
    assert res["stage_ratio"] >= 0.3
    assert res["sidebar"]["width"] <= 320 * 0.4 + 1e-6


def test_speaker_view_gives_whole_main_area_to_share():
    res = mod.mtl_share_priority(
        {"width": 1280, "height": 720, "sharing": True, "view": "speaker"}
    )
    # 主区域扣掉底部浮条后全部给共享内容
    assert res["stage"]["height"] < 720
    assert res["sidebar"]["y"] >= res["stage"]["y"] + res["stage"]["height"]
    assert len(res["tiles"]) == 4
    assert all(t["role"] == "filmstrip" for t in res["tiles"])


def test_gallery_without_share_uses_grid_and_no_stage():
    res = mod.mtl_share_priority({"width": 1280, "height": 720})
    assert res["sharing"] is False
    assert res["stage"] is None
    assert res["grid"]["columns"] >= 1
    assert len(res["tiles"]) == 4


# --- 2. 视图按内容比例 -----------------------------------------------------

def test_content_ratio_contain_adds_letterbox_without_stretching():
    res = mod.mtl_content_ratio(
        {
            "container_width": 800,
            "container_height": 600,
            "content_width": 1920,
            "content_height": 1080,
        }
    )
    assert res["width"] == pytest.approx(800.0)
    assert res["height"] == pytest.approx(450.0)
    assert res["y"] == pytest.approx(75.0)
    assert res["letterbox"]["top"] == pytest.approx(75.0)
    assert res["stretched"] is False
    assert abs(res["aspect_ratio"] - 16 / 9) < 1e-3
    assert res["x"] + res["width"] <= 800 + 1e-6
    assert res["y"] + res["height"] <= 600 + 1e-6


def test_content_ratio_cover_fills_main_area():
    res = mod.mtl_content_ratio(
        {
            "container_width": 800,
            "container_height": 600,
            "content_width": 1920,
            "content_height": 1080,
            "fit": "cover",
        }
    )
    assert res["coverage"] == pytest.approx(1.0)
    assert res["fills_main"] is True
    assert res["width"] > 800


def test_content_ratio_positional_form():
    res = mod.mtl_content_ratio(800, 600, 1920, 1080)
    assert res["letterbox"]["top"] == pytest.approx(75.0)


# --- 3. 关闭按占位头像 -----------------------------------------------------

def test_camera_off_renders_avatar_not_black_screen():
    res = mod.mtl_placeholder_avatar({"id": "u3", "name": "Bob", "camera_on": False})
    assert res["placeholder"] is True
    assert res["variant"] == "avatar"
    assert res["black_screen"] is False
    assert res["initials"] == "B"
    assert res["avatar"]["color"].startswith("#")
    assert "ml-initials" in res["html"]


def test_avatar_color_follows_stable_id_not_display_name():
    a = mod.mtl_placeholder_avatar({"id": "u3", "name": "Bob", "camera_on": False})
    b = mod.mtl_placeholder_avatar({"id": "u3", "name": "Robert", "camera_on": False})
    assert a["color"] == b["color"]
    assert b["initials"] == "R"


def test_camera_on_still_carries_fallback_avatar():
    res = mod.mtl_placeholder_avatar({"id": "u1", "name": "Alice", "camera_on": True})
    assert res["variant"] == "video"
    assert res["placeholder"] is False
    assert res["fallback"]["initials"] == "A"
    assert res["black_screen"] is False


def test_join_layout_marks_muted_members_as_avatars():
    layout = mod.build_meetinglayout(
        {
            "sharing": True,
            "participants": [
                {"id": "u1", "name": "我", "camera_on": True},
                {"id": "u2", "name": "Bob", "camera_on": False},
            ],
        }
    )
    bob = [t for t in layout["tiles"] if t["user_id"] == "u2"][0]
    assert bob["variant"] == "avatar"
    assert bob["avatar"]["initials"] == "B"


# --- 4. 入会按增量重排 -----------------------------------------------------

def _tiles_by_id(layout):
    return {t["id"]: t for t in layout["tiles"]}


def test_late_joiner_does_not_move_existing_tiles():
    base = mod.mtl_share_priority(
        {
            "width": 1280,
            "height": 720,
            "sharing": True,
            "participants": [
                {"id": "u1", "name": "我"},
                {"id": "u2", "name": "Alice"},
            ],
        }
    )
    res = mod.mtl_join_relayout(
        {
            "width": 1280,
            "height": 720,
            "sharing": True,
            "previous": {
                "participants": [{"id": "u1", "name": "我"},
                                 {"id": "u2", "name": "Alice"}],
                "tiles": base["tiles"],
            },
            "joined": [
                {"id": "u1", "name": "我"},
                {"id": "u2", "name": "Alice"},
                {"id": "u6", "name": "Fay"},
            ],
        }
    )
    assert res["added"] == ["u6"]
    assert res["moved"] == []
    assert set(res["unchanged"]) == {"u1", "u2"}
    before = _tiles_by_id(base)
    after = _tiles_by_id(res)
    for tid in before:
        assert {k: after[tid][k] for k in ("x", "y", "width", "height")} == \
            {k: before[tid][k] for k in ("x", "y", "width", "height")}


def test_leave_is_reported_and_does_not_disturb_others():
    res = mod.mtl_join_relayout(
        {
            "previous": {"participants": [{"id": "u1"}, {"id": "u2"}]},
            "joined": [{"id": "u3", "name": "C"}],
            "left": ["u2"],
        }
    )
    assert res["added"] == ["u3"]
    assert res["removed"] == ["u2"]
    assert [t["id"] for t in res["tiles"]] == ["tile:u1", "tile:u3"]


def test_overflow_pages_instead_of_squeezing():
    res = mod.mtl_join_relayout(
        {
            "width": 800,
            "height": 600,
            "sharing": True,
            "participants": [{"id": "u%d" % i, "name": str(i)} for i in range(9)],
        },
        [{"id": "u9", "name": "9"}],
    )
    assert res["paging"]["pages"] >= 2
    assert res["paging"]["overflow"] >= 0
    assert all(t["width"] >= 96 for t in res["tiles"])


# --- 5. 横屏按安全区适配 ---------------------------------------------------

def test_landscape_notch_shrinks_usable_area_not_content():
    res = mod.mtl_landscape_safe(
        {"width": 844, "height": 390, "notch": "left", "content_aspect": 16 / 9}
    )
    assert res["safe"]["left"] > 0
    assert res["viewport"]["width"] == 844
    assert res["usable"]["x"] == res["safe"]["left"]
    assert res["clipped"] is False
    assert res["content"]["x"] >= res["usable"]["x"] - 1e-6
    assert res["content"]["x"] + res["content"]["width"] <= \
        res["usable"]["x"] + res["usable"]["width"] + 1e-6


def test_portrait_source_is_rotated_and_safe_edges_remapped():
    res = mod.mtl_landscape_safe(
        {
            "width": 390,
            "height": 844,
            "orientation": "portrait",
            "notch": "top",
            "home_indicator": 24,
        }
    )
    assert res["viewport"]["width"] == 844
    assert res["viewport"]["height"] == 390
    assert res["rotated"] is True
    assert res["safe"]["top"] >= 44
    assert res["safe"]["bottom"] >= 24
    assert res["clipped"] is False


def test_landscape_positional_form():
    res = mod.mtl_landscape_safe(844, 390, "landscape")
    assert res["clipped"] is False


# --- 6. 切换按动画过渡 -----------------------------------------------------

def test_transition_interpolates_and_settles():
    res = mod.mtl_transition(
        {
            "before": [{"id": "a", "x": 0, "y": 0, "width": 100, "height": 100},
                       {"id": "b", "x": 200, "y": 0, "width": 100, "height": 100}],
            "after": [{"id": "a", "x": 0, "y": 0, "width": 300, "height": 300},
                      {"id": "c", "x": 400, "y": 0, "width": 100, "height": 100}],
            "steps": 10,
        }
    )
    mid = res["frames"][5]["tiles"]
    a = [t for t in mid if t["id"] == "a"][0]
    assert 100 < a["width"] < 300, "切换中应是插值尺寸，而不是直接跳到终态"
    assert res["added"] == ["c"] and res["removed"] == ["b"]
    assert res["jump"] is False
    assert res["settled"] is True


def test_transition_reduced_motion_is_instant_but_not_a_jump():
    res = mod.mtl_transition(
        {
            "reduced_motion": True,
            "before": [{"id": "a", "x": 0, "y": 0, "width": 10, "height": 10}],
            "after": [{"id": "a", "x": 0, "y": 0, "width": 50, "height": 50}],
        }
    )
    assert res["frame_count"] == 2
    assert res["frames"][-1]["tiles"][0]["width"] == 50
    assert res["settled"] is True
    assert res["jump"] is False


def test_transition_positional_before_after():
    res = mod.mtl_transition(
        [{"id": "a", "x": 0, "y": 0, "width": 10, "height": 10}],
        [{"id": "a", "x": 5, "y": 5, "width": 20, "height": 20}],
    )
    assert res["settled"] is True


# --- 管线函数 --------------------------------------------------------------

def test_build_and_render_include_stage_avatars_and_labels():
    layout = mod.build_meetinglayout(
        {
            "sharing": True,
            "participants": [
                {"id": "u1", "name": "我", "camera_on": True},
                {"id": "u2", "name": "<Bob>", "camera_on": False},
            ],
        }
    )
    html = mod.render_meetinglayout(layout)
    assert html["has_stage"] is True
    assert html["has_avatar"] is True
    assert "ml-share" in html["html"]
    assert "ml-avatar" in html["html"]
    assert "&lt;Bob&gt;" in html["html"]


def test_validate_flags_overlap_and_black_screen():
    broken = {
        "width": 640,
        "height": 360,
        "view": "gallery",
        "sharing": False,
        "stage": None,
        "tiles": [
            {"id": "tile:a", "x": 0, "y": 0, "width": 300, "height": 200,
             "camera_on": False, "variant": "video"},
            {"id": "tile:b", "x": 10, "y": 10, "width": 300, "height": 200,
             "camera_on": True, "variant": "video"},
        ],
    }
    res = mod.validate_meetinglayout(broken)
    assert res["ok"] is False
    assert any("avatar" in err for err in res["errors"])
    assert any("overlap" in err for err in res["errors"])


def test_valid_layout_passes_all_checks():
    layout = mod.build_meetinglayout(1)
    assert mod.validate_meetinglayout(layout)["ok"] is True
    audit = mod.audit_meetinglayout(layout)
    assert audit["ok"] is True
    assert {c["name"] for c in audit["checks"]} >= {
        "share-priority", "content-ratio", "placeholder-avatar",
        "incremental-relayout", "landscape-safe", "animated-transition",
    }


def test_metrics_report_stage_and_avatar_counts():
    layout = mod.build_meetinglayout(1)
    res = mod.metrics_meetinglayout(layout)
    assert res["sharing"] is True
    assert res["stage_ratio"] >= 0.6
    assert res["tile_count"] == len(layout["tiles"])
    assert res["avatar_count"] == sum(
        1 for t in layout["tiles"] if t["variant"] == "avatar"
    )


def test_fallback_is_safe_and_never_black():
    res = mod.fallback_meetinglayout({"width": 320, "height": 240, "reason": "boom"})
    assert res["fallback"] is True
    assert res["reason"] == "boom"
    assert res["black_screen"] is False
    assert len(res["tiles"]) == 1
    assert mod.validate_meetinglayout(res)["ok"] is True


def test_determinism_is_stable():
    res = mod.determinism_meetinglayout(1)
    assert res["stable"] is True
    assert len(set(res["digests"])) == 1


def test_replay_applies_join_share_view_and_camera_events():
    res = mod.replay_meetinglayout(
        [
            {"type": "join", "id": "u9", "name": "Eve"},
            {"type": "share"},
            {"type": "view", "view": "speaker"},
            {"type": "camera", "id": "u9", "on": False},
        ]
    )
    assert res["count"] == 4
    final = res["final"]
    assert final["sharing"] is True
    assert final["view"] == "speaker"
    assert any(p["id"] == "u9" and p["camera_on"] is False
               for p in final["participants"])
    eve = [t for t in res["final_layout"]["tiles"] if t["user_id"] == "u9"][0]
    assert eve["variant"] == "avatar"


def test_load_reads_json_file(tmp_path):
    path = tmp_path / "scene.json"
    path.write_text(
        '{"width": 800, "height": 600, "sharing": true, '
        '"participants": [{"id": "u1", "name": "A", "camera_on": false}]}',
        encoding="utf-8",
    )
    loaded = mod.load_meetinglayout(str(path))
    assert loaded["source"] == "file"
    assert loaded["width"] == 800
    assert mod.build_meetinglayout(loaded)["sharing"] is True


def test_inputs_are_not_mutated():
    spec = {
        "width": 1280,
        "height": 720,
        "sharing": True,
        "participants": [{"id": "u1", "name": "A", "camera_on": False}],
    }
    before = deepcopy(spec)
    mod.build_meetinglayout(spec)
    mod.mtl_share_priority(spec)
    mod.mtl_join_relayout(spec)
    assert spec == before
