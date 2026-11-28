from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_import():
    import task_prompt

    assert hasattr(task_prompt, "__version__")


def test_config_values():
    import task_prompt.config as c

    assert c.DEFAULT_MAX_ASSERTS == 3
    assert c.DEFAULT_MAX_CHARS == 6000
    assert c.MAX_LAST_LINE_CHARS == 20000
    assert c.CONTRACT_FILENAME == "CONTRACT.json"
    assert c.CATEGORY_ORDER == ("算法细节/行为", "输入输出", "例子", "后置条件")
    assert c.HINT_CATEGORIES == ("约定与代码不一致", "未说明提示")
    assert c.DATA_BEGIN == "<<<资料"
    assert c.DATA_END == "资料>>>"
    assert c.NEED_BEGIN == "<<<改动需求"
    assert c.NEED_END == "改动需求>>>"
    assert c.LESSONS_HEADING == "## 通用经验"
    assert c.VAGUE_WORDS == ("应该", "尽量")
    assert c.OTHERWISE_WORD == "否则"
    assert c.IDENTIFIER_ALIASES == {}
    assert c.QUOTE_FENCE_INFO == "quote"
    assert c.SUPERSEDE_PHRASES == ("取代裁决", "推翻裁决", "覆盖裁决")
    assert c.FORBID_WINDOW == 20
    assert c.MAX_SIGNATURE_LINES == 8
    assert c.SUPPORTED_MODES == ("first", "rework")
    assert c.NA_EXAMPLE_PHRASES == ("无例子", "无需例子")
    assert c.CALLABLE_CONTRACT_KINDS == ("函数", "类", "function", "class")
    assert c.FORBID_MARKERS == ("禁用", "禁止使用", "不得使用", "不要使用", "不再使用", "不使用", "废弃", "弃用", "不允许使用")
    assert c.RETURN_MARKERS == ("返回", "输出", "Returns", "return", "yield")
    assert c.SIGNATURE_MARKERS == ("签名", "改为", "改成", "变为", "改写为", "增加", "新增", "删除", "移除", "参数", "signature")
    assert c.CALL_EXAMPLE_MARKERS == ("例如", "比如", "调用", "用法", "e.g.")
    assert c.EXAMPLE_MARKERS == ("例如", "示例", "Example")
    assert c.EXAMPLE_CLAUSE_MARKERS == ("例如", "比如", "示例", "e.g.")
    assert c.NA_CLAUSE_PREFIXES == ("该函数", "本函数", "此函数", "函数")
    assert c.NA_INPUT_PHRASES == ("无输入", "无参数", "不接收参数")
    assert c.NA_OUTPUT_PHRASES == ("无返回值", "不返回", "Returns: None")
    assert c.NA_EXCEPTION_PHRASES == ("不抛异常", "不会抛出异常", "无异常", "不抛出")
    assert c.ERROR_CODE_PATTERN == r'[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+'
    assert c.TOKEN_PATTERN == r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*'
    assert c.RETURN_RULE_PATTERN == r'(?:返回字段|返回|Returns?)\s*[:：]\s*([^。！？!?；;\n]+)'
    assert c.SUPERSEDE_NEGATION_PATTERN == r'(?:不|别|勿|无需|无须|禁止|没有|并非|[Nn]ot\s).{0,4}$'


NAMES = [
    "CONDITION_PATTERNS", "SUPERSEDE_NEGATION_PATTERN", "RULING_REF_PATTERN",
    "ERROR_CODE_PATTERN", "FORBID_MARKERS", "EXAMPLE_CLAUSE_MARKERS",
    "SENTENCE_SPLIT_PATTERN", "CLAUSE_SPLIT_PATTERN", "TOKEN_PATTERN",
    "PATH_REF_PATTERN", "RETURN_RULE_PATTERN", "RETURN_ADD_PATTERN",
    "RETURN_DELETE_PATTERN", "RETURN_REPLACE_PATTERN", "RETURN_MARKERS",
    "PARAM_KEEP_PATTERN", "PARAM_DELETE_PATTERN", "SIGNATURE_MARKERS",
    "CALL_EXAMPLE_MARKERS", "NA_CLAUSE_PREFIXES", "NA_INPUT_PHRASES",
    "NA_OUTPUT_PHRASES", "NA_EXCEPTION_PHRASES", "NEGATED_RETURN_PATTERN",
    "EXAMPLE_MARKERS", "EXAMPLE_TEXT_PATTERN",
]


def test_config_names():
    import task_prompt.config as c

    for n in NAMES:
        assert hasattr(c, n), n
    for n in dir(c):
        if n.endswith("_PATTERN"):
            re.compile(getattr(c, n))
    for p in c.CONDITION_PATTERNS:
        re.compile(p, re.IGNORECASE)
    assert len(c.CONDITION_PATTERNS) == 11
    assert re.search(c.ERROR_CODE_PATTERN, "x NOT_FOUND y").group(0) == "NOT_FOUND"
    assert re.search(c.EXAMPLE_TEXT_PATTERN, "示例：") is None
    assert re.search(c.EXAMPLE_TEXT_PATTERN, "示例: f(1)") is not None


def test_make_repo(make_repo):
    repo = make_repo({"a/b/c.py": "x\r\ny\r\n", "d.txt": "中文"})
    assert repo.is_dir()
    assert (repo / "a/b/c.py").read_bytes() == b"x\r\ny\r\n"
    assert (repo / "d.txt").read_bytes().decode("utf-8") == "中文"


def test_cli_main_direct(capfd):
    from task_prompt import cli

    assert cli.main([]) == 1
    out = capfd.readouterr().out
    lines = out.splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["error"]["code"] == "ARGS_INVALID"


def test_python_m_task_prompt():
    r = subprocess.run(
        [sys.executable, "-m", "task_prompt"], cwd=str(ROOT), capture_output=True
    )
    last = r.stdout.decode("utf-8").strip().splitlines()[-1]
    json.loads(last)
    assert r.returncode == 1

def test_setup_env_script(tmp_path):
    """scripts/setup_env.sh 在临时目录里建 .venv、装好 pytest，可重复执行。"""
    proj = tmp_path / "proj"
    (proj / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "setup_env.sh", proj / "scripts" / "setup_env.sh")
    shutil.copy(ROOT / "requirements.txt", proj / "requirements.txt")

    def run_setup(python):
        env = dict(os.environ)
        env["PYTHON"] = python
        return subprocess.run(
            ["sh", "scripts/setup_env.sh"],
            cwd=str(proj), env=env, capture_output=True, text=True,
        )

    # 失败路径：不存在的解释器必须退出码非 0（不依赖网络，先断言）。
    bad = run_setup("definitely-not-a-python-interpreter")
    assert bad.returncode != 0

    # 正常路径：建环境。venv 步骤必须成功，哪怕随后 pip 因网络失败。
    ok = run_setup(sys.executable)
    assert (proj / ".venv" / "bin" / "python").exists()
    if ok.returncode != 0:
        last = ok.stderr.strip().splitlines()[-1] if ok.stderr.strip() else "无 stderr"
        pytest.skip("setup_env.sh 的 pip 安装失败（疑似无网络）: " + last)
    assert ok.returncode == 0
    venv_python = str(proj / ".venv" / "bin" / "python")
    check = subprocess.run(
        [venv_python, "-m", "pytest", "--version"],
        capture_output=True, text=True,
    )
    assert check.returncode == 0
    # 可重复执行：再跑一次仍退出码 0。
    again = run_setup(sys.executable)
    assert again.returncode == 0
    assert (proj / ".venv" / "bin" / "python").exists()
