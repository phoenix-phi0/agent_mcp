"""job_spec schema 与 load_job_spec 的测试（离线，只用 tmp_path）。"""

import copy
import json
import pathlib

import jsonschema
import pytest

from exprun.errors import ExprunError
from exprun.jobspec import SCHEMA_PATH, load_job_spec


def _valid_spec() -> dict:
    return {
        "job": "exp-001",
        "platform": "stub",
        "entry": "train.py",
        "runs": [{"arm": "baseline", "seed": 1, "eval_sets": ["dev"]}],
        "max_hours": 2,
    }


def _write(tmp_path: pathlib.Path, obj, name: str = "job_spec.json") -> pathlib.Path:
    p = tmp_path / name
    # ensure_ascii=True：孤立代理字符以 \\ud800 转义形式落盘，才能被 JSON 解析出来。
    p.write_text(json.dumps(obj, ensure_ascii=True), encoding="utf-8")
    return p


def _expect_invalid(path: pathlib.Path) -> ExprunError:
    with pytest.raises(ExprunError) as info:
        load_job_spec(path)
    assert info.value.code == "SPEC_INVALID"
    assert isinstance(info.value.detail["errors"], list)
    assert info.value.detail["errors"], "SPEC_INVALID 必须给出至少一条错误"
    return info.value


# ---------- schema 本身 ----------


def test_schema_is_valid_draft_2020_12():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["additionalProperties"] is False


def test_schema_required_and_enum_match_convention():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert set(schema["required"]) == {"job", "platform", "entry", "runs", "max_hours"}
    assert schema["properties"]["platform"]["enum"] == ["autodl", "colab", "kaggle", "stub"]
    assert schema["properties"]["runs"]["minItems"] == 1
    run_schema = schema["properties"]["runs"]["items"]
    assert run_schema["additionalProperties"] is False
    assert set(run_schema["required"]) == {"arm", "seed", "eval_sets"}
    assert schema["properties"]["max_hours"]["exclusiveMinimum"] == 0
    assert schema["properties"]["max_hours"]["maximum"] == 72


# ---------- 验收用例 1：合法通过并补齐默认值 ----------


def test_valid_spec_passes_and_fills_defaults(tmp_path):
    spec = load_job_spec(_write(tmp_path, _valid_spec()))
    assert spec["args"] == []
    assert spec["self_stop"] is False
    assert spec["resources"] == {}
    assert spec["job"] == "exp-001"
    assert spec["runs"] == [{"arm": "baseline", "seed": 1, "eval_sets": ["dev"]}]


def test_explicit_optional_fields_are_kept(tmp_path):
    obj = _valid_spec()
    obj.update({"args": ["--lr", "0.1"], "self_stop": True, "resources": {"gpu": "T4"}})
    spec = load_job_spec(_write(tmp_path, obj))
    assert spec["args"] == ["--lr", "0.1"]
    assert spec["self_stop"] is True
    assert spec["resources"] == {"gpu": "T4"}


def test_empty_eval_sets_and_boundary_values_pass(tmp_path):
    obj = _valid_spec()
    obj["runs"] = [{"arm": "a", "seed": 0, "eval_sets": []}]
    obj["max_hours"] = 72
    obj["job"] = "abc"
    obj["entry"] = "pkg/sub/train.py"
    spec = load_job_spec(_write(tmp_path, obj))
    assert spec["runs"][0]["eval_sets"] == []
    assert spec["max_hours"] == 72


def test_load_does_not_modify_file(tmp_path):
    p = _write(tmp_path, _valid_spec())
    before = p.read_bytes()
    load_job_spec(p)
    assert p.read_bytes() == before


# ---------- 验收用例 2：各类失败返回 SPEC_INVALID ----------


def test_missing_runs_is_invalid(tmp_path):
    obj = _valid_spec()
    del obj["runs"]
    err = _expect_invalid(_write(tmp_path, obj))
    assert any("runs" in m for m in err.detail["errors"])


def test_platform_outside_enum_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["platform"] = "aws"
    _expect_invalid(_write(tmp_path, obj))


@pytest.mark.parametrize("hours", [0, -1, 72.5, 100])
def test_max_hours_out_of_range_is_invalid(tmp_path, hours):
    obj = _valid_spec()
    obj["max_hours"] = hours
    _expect_invalid(_write(tmp_path, obj))


def test_extra_top_level_field_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["surprise"] = 1
    _expect_invalid(_write(tmp_path, obj))


def test_extra_field_in_run_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["runs"][0]["note"] = "x"
    _expect_invalid(_write(tmp_path, obj))


def test_entry_not_ending_with_py_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["entry"] = "train.sh"
    _expect_invalid(_write(tmp_path, obj))


def test_arm_with_lone_surrogate_is_invalid_not_encode_error(tmp_path):
    obj = _valid_spec()
    obj["runs"][0]["arm"] = "bad\ud800arm"
    p = _write(tmp_path, obj)
    try:
        load_job_spec(p)
    except UnicodeEncodeError:  # pragma: no cover - 失败即是缺陷
        pytest.fail("不得漏出 UnicodeEncodeError")
    except ExprunError as exc:
        assert exc.code == "SPEC_INVALID"
        # detail 必须可按 UTF-8 编码（结果行要输出）
        json.dumps(exc.detail, ensure_ascii=True).encode("utf-8")
    else:
        pytest.fail("含孤立代理字符的 arm 必须被拒绝")


# ---------- 其它输入边界 ----------


def test_missing_file_is_spec_invalid(tmp_path):
    _expect_invalid(tmp_path / "nope.json")


def test_non_json_is_spec_invalid(tmp_path):
    p = tmp_path / "job_spec.json"
    p.write_text("{not json", encoding="utf-8")
    _expect_invalid(p)


def test_non_utf8_bytes_is_spec_invalid(tmp_path):
    p = tmp_path / "job_spec.json"
    p.write_bytes(b'{"job": "\xff\xfe"}')
    _expect_invalid(p)


def test_nan_constant_is_spec_invalid(tmp_path):
    p = tmp_path / "job_spec.json"
    p.write_text(
        '{"job":"exp-001","platform":"stub","entry":"train.py",'
        '"runs":[{"arm":"a","seed":0,"eval_sets":[]}],"max_hours":NaN}',
        encoding="utf-8",
    )
    _expect_invalid(p)


def test_top_level_array_is_spec_invalid(tmp_path):
    _expect_invalid(_write(tmp_path, [1, 2, 3]))


@pytest.mark.parametrize("job", ["ab", "Exp-001", "-exp", "a" * 65, "exp 1", "exp-001\n"])
def test_job_pattern_violations_are_invalid(tmp_path, job):
    obj = _valid_spec()
    obj["job"] = job
    _expect_invalid(_write(tmp_path, obj))


@pytest.mark.parametrize(
    "entry",
    ["/abs/train.py", "../train.py", "pkg/../train.py", "a\\b.py", "pkg//x.py", ".py", "train.py\n"],
)
def test_entry_path_violations_are_invalid(tmp_path, entry):
    obj = _valid_spec()
    obj["entry"] = entry
    _expect_invalid(_write(tmp_path, obj))


def test_negative_seed_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["runs"][0]["seed"] = -1
    _expect_invalid(_write(tmp_path, obj))


def test_bool_seed_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["runs"][0]["seed"] = True
    _expect_invalid(_write(tmp_path, obj))


def test_empty_runs_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["runs"] = []
    _expect_invalid(_write(tmp_path, obj))


def test_empty_arm_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["runs"][0]["arm"] = ""
    _expect_invalid(_write(tmp_path, obj))


def test_lone_surrogate_in_key_is_invalid_not_encode_error(tmp_path):
    obj = _valid_spec()
    obj["bad\ud800key"] = 1
    _expect_invalid(_write(tmp_path, obj))


def test_lone_surrogate_in_args_is_invalid(tmp_path):
    obj = _valid_spec()
    obj["args"] = ["x\ud800"]
    _expect_invalid(_write(tmp_path, obj))


def test_errors_list_is_capped_at_50(tmp_path):
    obj = _valid_spec()
    obj["runs"] = [{"arm": "a", "seed": -1, "eval_sets": []} for _ in range(80)]
    err = _expect_invalid(_write(tmp_path, obj))
    assert len(err.detail["errors"]) <= 50


def test_input_dict_not_mutated_by_defaults(tmp_path):
    obj = _valid_spec()
    original = copy.deepcopy(obj)
    load_job_spec(_write(tmp_path, obj))
    assert obj == original
