"""exprun.rules.classify：两级禁传判级（只看名字，不碰文件系统）。"""

import pytest

from exprun.errors import ExprunError
from exprun.rules import classify

PERMANENT_FORBIDDEN = [
    "x_answers.jsonl",
    "dir_answers_v2/a.txt",
    "bucket_B/x.jsonl",
    "data/bucket_B1.jsonl",
    "t240/x.txt",
    "run_t240.json",
    ".env",
    "id_rsa",
    "key.pem",
    ".kaggle/kaggle.json",
]

CONTROLLED_CASES = [
    "holdout/a.txt",
    "x/holdout2/a.txt",
    "bucket_A1.jsonl",
    "H800_eval.jsonl",
]

NEAR_MISS_OK = [
    "holdout_notes.txt",
    "bucket_A.txt",
    "answers.txt",
]


@pytest.mark.parametrize("path", PERMANENT_FORBIDDEN)
def test_permanent_forbidden_examples(path):
    assert classify(path) == "forbidden"


@pytest.mark.parametrize("path", CONTROLLED_CASES)
def test_controlled_examples(path):
    assert classify(path) == "controlled"


def test_backslash_separators_split_segments():
    assert classify("data\\holdout2\\a.txt") == "controlled"
    assert classify("x\\a_answers.jsonl") == "forbidden"


def test_backslash_does_not_bypass_forbidden_dir_segment():
    assert classify("x\\.kaggle\\kaggle.json") == "forbidden"
    assert classify("x\\t240\\y.txt") == "forbidden"


def test_case_insensitive_matching():
    assert classify("X_ANSWERS.JSONL") == "forbidden"
    assert classify("Data/HOLDOUT/A.txt") == "controlled"
    assert classify("Bucket_a1.JSONL") == "controlled"
    assert classify("h800_EVAL.jsonl") == "controlled"
    assert classify("RUN_T240.JSON") == "forbidden"
    assert classify("Bucket_b/x.txt") == "forbidden"


@pytest.mark.parametrize("path", NEAR_MISS_OK)
def test_near_miss_harmless_names_are_ok(path):
    assert classify(path) == "ok"


def test_empty_segments_are_ignored():
    assert classify("data//holdout///a.txt") == "controlled"
    assert classify("/x_answers.jsonl") == "forbidden"
    assert classify("") == "ok"


def test_both_levels_hit_returns_forbidden():
    # holdout/ 是受控项，x_answers.jsonl 是永久禁传：同时命中时判 forbidden
    assert classify("holdout/x_answers.jsonl") == "forbidden"
    # bucket_A1.jsonl 是受控项，同时在 .kaggle 下是永久禁传
    assert classify(".kaggle/bucket_A1.jsonl") == "forbidden"


def test_credential_name_patterns():
    for path in [
        ".env.local",
        ".netrc",
        "home/.netrc",
        "deploy.key",
        "id_ed25519.pub",
        "my_credentials.txt",
        "api-secret.txt",
        "token.txt",
        "kaggle.json",
    ]:
        assert classify(path) == "forbidden", path


def test_kaggle_directory_any_file_is_forbidden():
    assert classify(".kaggle/notes.txt") == "forbidden"
    assert classify("a/.kaggle/b/c.csv") == "forbidden"


def test_t240_segment_or_filename_substring():
    assert classify("t240/x.txt") == "forbidden"
    assert classify("exp_t240_run.log") == "forbidden"
    # 段只要求等于 t240；t240x 这种目录名不是 t240 段
    assert classify("t240x/a.txt") == "ok"


def test_bucket_b_prefix_only_applies_to_segment_start():
    assert classify("bucket_B1/a.txt") == "forbidden"
    assert classify("data/mybucket_B/a.txt") == "ok"


def test_controlled_name_patterns_need_jsonl_suffix():
    assert classify("bucket_A.txt") == "ok"
    assert classify("bucket_A2.jsonl.gz") == "ok"
    assert classify("h800.txt") == "ok"
    assert classify("x/H800_eval.jsonl") == "controlled"


def test_controlled_segment_must_equal_name_not_substring():
    assert classify("holdout_notes.txt") == "ok"
    assert classify("myholdout/a.txt") == "ok"


def test_unicode_name_without_surrogates_is_ok():
    assert classify("数据/答案.txt") == "ok"


def test_classify_does_not_touch_filesystem(monkeypatch):
    import builtins
    import os

    def _forbidden_fs(*args, **kwargs):
        raise AssertionError("classify 不得访问文件系统")

    monkeypatch.setattr(builtins, "open", _forbidden_fs)
    monkeypatch.setattr(os, "stat", _forbidden_fs)
    monkeypatch.setattr(os, "lstat", _forbidden_fs)
    monkeypatch.setattr(os.path, "exists", _forbidden_fs)
    monkeypatch.setattr(os.path, "realpath", _forbidden_fs)

    assert classify("nonexistent/x_answers.jsonl") == "forbidden"
    assert classify("nonexistent/holdout/a.txt") == "controlled"


def test_lone_surrogate_raises_input_invalid():
    with pytest.raises(ExprunError) as excinfo:
        classify("bad\ud800name.txt")
    assert excinfo.value.code == "INPUT_INVALID"
    assert excinfo.value.detail == {"field": "path"}


def test_lone_surrogate_in_directory_segment_raises_input_invalid():
    with pytest.raises(ExprunError) as excinfo:
        classify("dir\udfff/holdout/a.txt")
    assert excinfo.value.code == "INPUT_INVALID"
    assert excinfo.value.detail == {"field": "path"}
