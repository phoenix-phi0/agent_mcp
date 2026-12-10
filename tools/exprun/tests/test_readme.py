"""README 结构与内容核对测试。"""

import pathlib
import re

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
README_PATH = PROJECT_ROOT / "README.md"


def _read_readme() -> str:
    assert README_PATH.is_file(), "缺少 README.md"
    return README_PATH.read_text(encoding="utf-8")


def _extract_section(text: str, heading: str) -> str:
    pattern = re.compile(
        rf"^##\s+{re.escape(heading)}\s*\n(.*?)(?=^##\s+|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    assert match is not None, f"README.md 缺少二级标题「{heading}」"
    return match.group(1).strip()


def test_readme_has_required_sections():
    text = _read_readme()
    for heading in ("实现前核对", "与决议的差异", "决议第五节对照表"):
        body = _extract_section(text, heading)
        assert body, f"README.md「{heading}」一节不能为空"


def test_readme_pre_impl_checks_complete():
    text = _read_readme()
    section = _extract_section(text, "实现前核对")
    required_items = (
        "verbs/workflow/_workflow.py:573-580",
        "tools/workflow_ctl.py:196-206",
        "tools/cmd.py:276-308",
        "_stamp",
    )
    for item in required_items:
        assert item in section, f"「实现前核对」缺少条目：{item}"

    assert section.count("看到的事实") >= 4
    assert section.count("对本项目的影响") >= 4


def test_readme_resolution_diff_non_empty():
    text = _read_readme()
    section = _extract_section(text, "与决议的差异")
    lines = [ln.strip() for ln in section.splitlines() if ln.strip() and not ln.strip().startswith("---")]
    assert lines, "「与决议的差异」一节不能为空"
    assert "以上差异已由架构师裁决按原约定执行" in section


def test_readme_section5_table_present():
    text = _read_readme()
    section = _extract_section(text, "决议第五节对照表")
    table_rows = [ln for ln in section.splitlines() if ln.strip().startswith("|")]
    assert len(table_rows) >= 4, "「决议第五节对照表」应包含 Markdown 对照表"
