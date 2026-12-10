"""formats/exp_spend_v4.json 与 formats/exp_next_v4.json 的格式校验与底稿差异测试。"""

import copy
import json
import pathlib

import jsonschema
import pytest

from exprun import config
from exprun.config import HARD_CAP_CNY
from exprun.jobspec import SCHEMA_PATH as JOB_SPEC_SCHEMA_PATH
from tests.repo_paths import BASE_EXP_NEXT, BASE_EXP_SPEND, FORMATS_DIR

# 合入后 v4 格式在 <仓库根>/workflow_demo/formats/；底稿是同目录的 exp_spend.json、exp_next.json
# （原项目里的 formats/_base/ 只读副本不随合并带入）
EXP_SPEND_V4_PATH = FORMATS_DIR / "exp_spend_v4.json"
EXP_NEXT_V4_PATH = FORMATS_DIR / "exp_next_v4.json"
BASE_EXP_SPEND_PATH = BASE_EXP_SPEND
BASE_EXP_NEXT_PATH = BASE_EXP_NEXT


def _load_json(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _validate(schema: dict, instance: object) -> bool:
    validator = jsonschema.Draft202012Validator(schema)
    return validator.is_valid(instance)


def _base_step() -> dict:
    return {
        "name": "run-baseline",
        "type": "提交运行",
        "detail": "提交基线实验",
        "inputs": ["data/dev.jsonl"],
        "outputs": ["results/baseline.json"],
        "acceptance": "完成训练并取回指标",
        "estimate": {"platform": "stub", "gpu_hours": 1.0, "cost": "10元"},
        "spend": "是",
        "holdout": "否",
        "test": "tests/test_smoke.py",
    }


def _base_next_payload(step_override: dict | None = None) -> dict:
    step = _base_step()
    if step_override is not None:
        step = step_override
    return {
        "action": "派活",
        "why": "基线配置已通过预检",
        "progress": "已完成 preflight",
        "step": step,
    }


def _valid_job_spec() -> dict:
    return {
        "job": "exp-001",
        "platform": "stub",
        "entry": "train.py",
        "runs": [{"arm": "baseline", "seed": 1, "eval_sets": ["dev"]}],
        "max_hours": 2,
    }


# ---------- 1. 合法 JSON 与 schema 本身 ----------


def test_v4_formats_are_valid_json_and_schemas():
    spend_schema = _load_json(EXP_SPEND_V4_PATH)
    next_schema = _load_json(EXP_NEXT_V4_PATH)
    jsonschema.Draft202012Validator.check_schema(spend_schema)
    jsonschema.Draft202012Validator.check_schema(next_schema)
    assert spend_schema.get("title") == "exp_spend_v4"
    assert next_schema.get("title") == "exp_next_v4"


# ---------- 2. 与底稿逐键相等（去掉新增部分与格式名） ----------


@pytest.mark.needs_agent_mcp
def test_exp_spend_v4_matches_base_except_additions():
    if not BASE_EXP_SPEND_PATH.is_file():
        pytest.skip(f"底稿副本不存在，跳过比对: {BASE_EXP_SPEND_PATH}")
    base = _load_json(BASE_EXP_SPEND_PATH)
    v4 = _load_json(EXP_SPEND_V4_PATH)

    stripped = copy.deepcopy(v4)
    stripped.pop("title", None)
    stripped["properties"].pop("cost_cap_cny", None)
    stripped.pop("allOf", None)

    assert stripped == base


@pytest.mark.needs_agent_mcp
def test_exp_next_v4_matches_base_except_additions():
    if not BASE_EXP_NEXT_PATH.is_file():
        pytest.skip(f"底稿副本不存在，跳过比对: {BASE_EXP_NEXT_PATH}")
    base = _load_json(BASE_EXP_NEXT_PATH)
    v4 = _load_json(EXP_NEXT_V4_PATH)

    stripped = copy.deepcopy(v4)
    stripped.pop("title", None)
    stripped["properties"]["step"]["properties"].pop("job_spec", None)
    # v4 的 action 说明补了「花钱提交只由总调度派」（提交 e0a3da5），只比结构不比这句说明
    base = copy.deepcopy(base)
    stripped["properties"]["action"].pop("description", None)
    base["properties"]["action"].pop("description", None)

    assert stripped == base


# ---------- 3. 硬上限与 exprun.config.HARD_CAP_CNY 一致 ----------


def test_exp_spend_v4_hard_cap_matches_config():
    spend_schema = _load_json(EXP_SPEND_V4_PATH)
    then_cap = spend_schema["allOf"][0]["then"]["properties"]["cost_cap_cny"]["maximum"]
    assert then_cap == HARD_CAP_CNY


# ---------- 4. exp_spend_v4 正反例 ----------


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"decide": "同意", "note": "批准小规模运行", "cost_cap_cny": 50}, True),
        ({"decide": "同意", "note": "按硬上限批准", "cost_cap_cny": HARD_CAP_CNY}, True),
        ({"decide": "同意", "note": "不写上限按默认 10 元"}, True),
        ({"decide": "同意", "note": "显式 25", "cost_cap_cny": 25}, True),
        ({"decide": "同意", "note": "上限为零", "cost_cap_cny": 0}, False),
        ({"decide": "同意", "note": "上限为负", "cost_cap_cny": -1}, False),
        ({"decide": "同意", "note": "超出硬上限", "cost_cap_cny": HARD_CAP_CNY + 0.01}, False),
        ({"decide": "同意", "note": "字符串上限", "cost_cap_cny": "50"}, False),
        ({"decide": "同意", "note": "布尔值上限", "cost_cap_cny": True}, False),
        ({"decide": "不同意", "note": "先补齐消融设计"}, True),
        ({"decide": "不同意", "note": "预算为0拒绝", "cost_cap_cny": 0}, True),
        ({"decide": "不同意", "note": "带非负上限拒绝", "cost_cap_cny": 50}, True),
        ({"decide": "不同意", "note": "负上限非法", "cost_cap_cny": -1}, False),
        ({"decide": "不同意", "note": "字符串上限非法", "cost_cap_cny": "50"}, False),
        ({"decide": "不同意", "note": "布尔上限非法", "cost_cap_cny": True}, False),
        ({"decide": "同意", "note": "多余字段", "cost_cap_cny": 50, "extra": 1}, False),
    ],
)
def test_exp_spend_v4_samples(payload, expected):
    spend_schema = _load_json(EXP_SPEND_V4_PATH)
    assert _validate(spend_schema, payload) is expected


# ---------- 5. exp_next_v4 step.job_spec 正反例 ----------


def test_exp_next_v4_step_with_and_without_job_spec():
    next_schema = _load_json(EXP_NEXT_V4_PATH)

    # 不带 job_spec 合法
    assert _validate(next_schema, _base_next_payload()) is True

    # 带合法 job_spec 合法
    step_with_spec = _base_step()
    step_with_spec["job_spec"] = _valid_job_spec()
    assert _validate(next_schema, _base_next_payload(step_with_spec)) is True

    # job_spec 缺 runs 不合法
    step_missing_runs = _base_step()
    bad_missing_runs = _valid_job_spec()
    del bad_missing_runs["runs"]
    step_missing_runs["job_spec"] = bad_missing_runs
    assert _validate(next_schema, _base_next_payload(step_missing_runs)) is False

    # job_spec 带多余字段不合法
    step_extra = _base_step()
    bad_extra = _valid_job_spec()
    bad_extra["unknown_field"] = 123
    step_extra["job_spec"] = bad_extra
    assert _validate(next_schema, _base_next_payload(step_extra)) is False


# ---------- 6. step.job_spec 与 exprun/schemas/job_spec.schema.json 逐条等价 ----------


def _job_spec_cases() -> list[tuple[str, dict, bool]]:
    base = _valid_job_spec()

    def with_update(**kwargs) -> dict:
        obj = copy.deepcopy(base)
        obj.update(kwargs)
        return obj

    return [
        ("minimal_valid", copy.deepcopy(base), True),
        (
            "full_optional_valid",
            with_update(
                args=["--lr", "1e-4"],
                self_stop=True,
                resources={"gpu": "A100", "count": 1},
            ),
            True,
        ),
        ("boundary_valid", with_update(job="abc", entry="pkg/sub/train.py", max_hours=72), True),
        ("empty_eval_sets_valid", with_update(runs=[{"arm": "a", "seed": 0, "eval_sets": []}]), True),
        ("missing_runs", {k: v for k, v in base.items() if k != "runs"}, False),
        ("extra_property", with_update(extra="nope"), False),
        ("job_too_short", with_update(job="ab"), False),
        ("job_uppercase", with_update(job="Exp-001"), False),
        ("job_trailing_newline", with_update(job="exp-001\n"), False),
        ("platform_invalid", with_update(platform="aws"), False),
        ("entry_absolute", with_update(entry="/train.py"), False),
        ("entry_parent_dir", with_update(entry="../train.py"), False),
        ("entry_double_slash", with_update(entry="pkg//train.py"), False),
        ("entry_backslash", with_update(entry="pkg\\train.py"), False),
        ("entry_control_char", with_update(entry="pkg\ntrain.py"), False),
        ("entry_not_py", with_update(entry="train.sh"), False),
        ("entry_trailing_newline", with_update(entry="train.py\n"), False),
        ("runs_empty", with_update(runs=[]), False),
        ("runs_empty_arm", with_update(runs=[{"arm": "", "seed": 0, "eval_sets": []}]), False),
        ("runs_negative_seed", with_update(runs=[{"arm": "a", "seed": -1, "eval_sets": []}]), False),
        ("runs_bool_seed", with_update(runs=[{"arm": "a", "seed": True, "eval_sets": []}]), False),
        ("max_hours_zero", with_update(max_hours=0), False),
        ("max_hours_over", with_update(max_hours=72.01), False),
        ("max_hours_bool", with_update(max_hours=True), False),
        ("args_non_str", with_update(args=[1]), False),
        ("self_stop_non_bool", with_update(self_stop="true"), False),
        ("resources_non_object", with_update(resources=["gpu"]), False),
    ]


@pytest.mark.parametrize(("case_name", "spec", "expected"), _job_spec_cases())
def test_job_spec_equivalence_with_standalone_schema(case_name, spec, expected):
    standalone_schema = _load_json(JOB_SPEC_SCHEMA_PATH)
    next_schema = _load_json(EXP_NEXT_V4_PATH)

    standalone_valid = _validate(standalone_schema, spec)

    step = _base_step()
    step["job_spec"] = spec
    next_valid = _validate(next_schema, _base_next_payload(step))

    assert standalone_valid is expected, f"{case_name}: standalone schema 结论不符"
    assert next_valid is expected, f"{case_name}: exp_next_v4 step.job_spec 结论不符"
    assert standalone_valid is next_valid, f"{case_name}: 两处 schema 结论不一致"


# ---------- 7. 第2项补充：边界与等价性扩展 ----------


def _spend_decides() -> list:
    return list(_load_json(EXP_SPEND_V4_PATH)["properties"]["decide"]["enum"])


def test_exp_spend_v4_non_approve_decides_exist():
    decides = _spend_decides()
    assert "同意" in decides
    assert [d for d in decides if d != "同意"], "底稿应至少有一个非同意取值"


@pytest.mark.parametrize("cap", [None, 0, 0.5, 50, 1e6])
def test_exp_spend_v4_every_non_approve_decide_accepts_nonneg_cap(cap):
    schema = _load_json(EXP_SPEND_V4_PATH)
    for d in [x for x in _spend_decides() if x != "同意"]:
        payload = {"decide": d, "note": "n"}
        if cap is not None:
            payload["cost_cap_cny"] = cap
        assert _validate(schema, payload) is True, (d, cap)


@pytest.mark.parametrize("cap", [-1, -0.01, "0", True, False, None, [1], {"a": 1}])
def test_exp_spend_v4_non_approve_rejects_bad_cap(cap):
    schema = _load_json(EXP_SPEND_V4_PATH)
    for d in [x for x in _spend_decides() if x != "同意"]:
        assert _validate(schema, {"decide": d, "note": "n", "cost_cap_cny": cap}) is False, (d, cap)


@pytest.mark.parametrize("cap", [0.01, 1, 999.99, HARD_CAP_CNY])
def test_exp_spend_v4_approve_accepts_in_range(cap):
    schema = _load_json(EXP_SPEND_V4_PATH)
    assert _validate(schema, {"decide": "同意", "note": "n", "cost_cap_cny": cap}) is True


@pytest.mark.parametrize("cap", [0, -1, HARD_CAP_CNY + 0.01, HARD_CAP_CNY + 1, "50", True, False, None, [50]])
def test_exp_spend_v4_approve_rejects_out_of_range(cap):
    schema = _load_json(EXP_SPEND_V4_PATH)
    assert _validate(schema, {"decide": "同意", "note": "n", "cost_cap_cny": cap}) is False


def test_exp_spend_v4_approve_cap_is_optional_default_10():
    schema = _load_json(EXP_SPEND_V4_PATH)
    then = schema["allOf"][0]["then"]
    assert "required" not in then
    assert "cost_cap_cny" not in schema.get("required", [])
    assert "默认 10 元" in schema["properties"]["cost_cap_cny"]["description"]
    assert config.DEFAULT_COST_CAP_CNY == 10
    assert _validate(schema, {"decide": "同意", "note": "n"}) is True


def test_exp_spend_v4_hard_cap_value_is_1000_and_only_one_maximum():
    text = EXP_SPEND_V4_PATH.read_text(encoding="utf-8")
    assert HARD_CAP_CNY == 1000
    assert text.count('"maximum"') == 1
    schema = _load_json(EXP_SPEND_V4_PATH)
    assert schema["allOf"][0]["then"]["properties"]["cost_cap_cny"]["maximum"] == HARD_CAP_CNY


def _next_with_spec(spec) -> dict:
    step = _base_step()
    step["job_spec"] = spec
    return _base_next_payload(step)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s.pop("runs"),
        lambda s: s.update(runs=[]),
        lambda s: s.update(extra=1),
        lambda s: s.update(job="exp-001\n"),
        lambda s: s.update(entry="train.py\n"),
        lambda s: s.update(entry="a/../train.py"),
        lambda s: s.update(entry="..\\train.py"),
        lambda s: s.update(entry="a//train.py"),
        lambda s: s.update(entry="/a/train.py"),
        lambda s: s.update(entry="a\\b.py"),
    ],
)
def test_exp_next_v4_rejects_bad_job_spec(mutate):
    spec = _valid_job_spec()
    mutate(spec)
    assert _validate(_load_json(EXP_NEXT_V4_PATH), _next_with_spec(spec)) is False


def test_exp_next_v4_rejects_non_object_job_spec():
    schema = _load_json(EXP_NEXT_V4_PATH)
    for bad in [None, [], "x", 1]:
        assert _validate(schema, _next_with_spec(bad)) is False


def _extra_cases() -> list[tuple[str, dict, bool]]:
    def w(**kw):
        o = _valid_job_spec()
        o.update(kw)
        return o

    def without(k):
        return {a: b for a, b in _valid_job_spec().items() if a != k}

    one = [{"arm": "a", "seed": 0, "eval_sets": []}]
    return [
        ("job_64_valid", w(job="a" + "b" * 63), True),
        ("job_65_invalid", w(job="a" + "b" * 64), False),
        ("job_leading_dash", w(job="-abc"), False),
        ("job_underscore_dash_valid", w(job="a_b-c"), True),
        ("job_empty", w(job=""), False),
        ("job_crlf", w(job="exp-001\r\n"), False),
        ("job_not_str", w(job=123), False),
        ("platform_autodl", w(platform="autodl"), True),
        ("platform_colab", w(platform="colab"), True),
        ("platform_kaggle", w(platform="kaggle"), True),
        ("platform_upper", w(platform="STUB"), False),
        ("entry_dots_in_name_valid", w(entry="a..b.py"), True),
        ("entry_dot_segment", w(entry="./train.py"), False),
        ("entry_mid_dotdot", w(entry="a/../b.py"), False),
        ("entry_double_dotdot", w(entry="a/../../b.py"), False),
        ("entry_tab", w(entry="a\tb.py"), False),
        ("entry_cr", w(entry="train.py\r"), False),
        ("entry_nul", w(entry="a\x00b.py"), False),
        ("entry_empty", w(entry=""), False),
        ("entry_only_ext", w(entry=".py"), False),
        ("entry_py_upper", w(entry="train.PY"), False),
        ("entry_trailing_slash", w(entry="a.py/"), False),
        ("entry_not_str", w(entry=None), False),
        ("runs_seed_float", w(runs=[{"arm": "a", "seed": 1.5, "eval_sets": []}]), False),
        ("runs_seed_str", w(runs=[{"arm": "a", "seed": "1", "eval_sets": []}]), False),
        ("runs_missing_eval_sets", w(runs=[{"arm": "a", "seed": 0}]), False),
        ("runs_extra_field", w(runs=[{"arm": "a", "seed": 0, "eval_sets": [], "x": 1}]), False),
        ("runs_eval_non_str", w(runs=[{"arm": "a", "seed": 0, "eval_sets": [1]}]), False),
        ("runs_not_array", w(runs=one[0]), False),
        ("runs_two_valid", w(runs=one + [{"arm": "b", "seed": 3, "eval_sets": ["x"]}]), True),
        ("max_hours_tiny_valid", w(max_hours=0.001), True),
        ("max_hours_negative", w(max_hours=-1), False),
        ("max_hours_str", w(max_hours="2"), False),
        ("max_hours_72_valid", w(max_hours=72), True),
        ("self_stop_false_valid", w(self_stop=False), True),
        ("args_empty_valid", w(args=[]), True),
        ("args_not_array", w(args="x"), False),
        ("resources_empty_valid", w(resources={}), True),
        ("missing_job", without("job"), False),
        ("missing_platform", without("platform"), False),
        ("missing_entry", without("entry"), False),
        ("missing_max_hours", without("max_hours"), False),
        ("empty_object", {}, False),
    ]


@pytest.mark.parametrize(("case_name", "spec", "expected"), _extra_cases())
def test_job_spec_equivalence_extra_matrix(case_name, spec, expected):
    standalone = _validate(_load_json(JOB_SPEC_SCHEMA_PATH), spec)
    embedded = _validate(_load_json(EXP_NEXT_V4_PATH), _next_with_spec(spec))
    assert standalone is expected, f"{case_name}: standalone"
    assert embedded is expected, f"{case_name}: embedded"
