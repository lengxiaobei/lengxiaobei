from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_reply_sanitizer_does_not_regrow_material_analysis_patch():
    source = _read("backend/core/response_formatting.py")

    forbidden = [
        "strip_analysis_material_pushback",
        "_analysis_material_boundary_reply",
        "完整 traceback",
        "相当省事",
        "三选一",
        "现在想从哪",
        "下一步你直接说",
        "手头没有具体场景",
    ]

    for marker in forbidden:
        assert marker not in source


def test_reply_sanitizer_tests_do_not_pin_phrase_patch_cases():
    source = _read("backend/tests/test_commander_fallback.py")

    forbidden = [
        "test_sparse_analysis_reply_stays_on_provided_material",
        "现在想从哪",
        "手头没有具体场景",
    ]

    for marker in forbidden:
        assert marker not in source
