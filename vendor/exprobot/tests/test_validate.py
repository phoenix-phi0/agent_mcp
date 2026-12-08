from __future__ import annotations

import pytest

from exprobot.errors import ExprobotError
from exprobot.validate import format_run_id, parse_run_id, validate_name


@pytest.mark.parametrize('name', ['a', 'a' * 40])
def test_valid_names(name):
    assert validate_name(name) == name


@pytest.mark.parametrize('name', ['a' * 41, '', 'A', 'a/b', '..', 'a.b', 'a\n', None, 123, '-a', '_a', '\ud800'])
def test_invalid_names(name):
    with pytest.raises(ExprobotError) as exc:
        validate_name(name)
    assert exc.value.code == 'INVALID_NAME'


@pytest.mark.parametrize(('run_id', 'expected'), [
    ('baseline-0001', ('baseline', 1)),
    ('a-0001-0002', ('a-0001', 2)),
    ('x-12345', ('x', 12345)),
])
def test_parse_valid_run_id(run_id, expected):
    assert parse_run_id(run_id) == expected


@pytest.mark.parametrize('run_id', ['a-001', 'a-0001\n', '', None, '-0001', '\ud800'])
def test_parse_invalid_run_id(run_id):
    with pytest.raises(ExprobotError) as exc:
        parse_run_id(run_id)
    assert exc.value.code == 'INVALID_RUN_ID'


@pytest.mark.parametrize(('seq', 'expected'), [(1, 'a-0001'), (12345, 'a-12345')])
def test_format_run_id(seq, expected):
    assert format_run_id('a', seq) == expected


@pytest.mark.parametrize('seq', [0, -1, 1.0, None])
def test_format_invalid_sequence(seq):
    with pytest.raises(ExprobotError) as exc:
        format_run_id('a', seq)
    assert exc.value.code == 'INVALID_ARGUMENT'


def test_format_run_id_bool_is_int():
    assert format_run_id('a', True) == 'a-0001'


@pytest.mark.parametrize(('name', 'seq'), [('A', 1), ('A', 0), ('\ud800', 1)])
def test_format_invalid_name_first(name, seq):
    with pytest.raises(ExprobotError) as exc:
        format_run_id(name, seq)
    assert exc.value.code == 'INVALID_NAME'


def test_very_large_sequence_round_trip():
    digits = '1' + '0' * 5000
    name, seq = parse_run_id('a-' + digits)
    assert name == 'a'
    assert format_run_id(name, seq) == 'a-' + digits


def test_validate_command_keeps_lone_surrogate():
    from exprobot.validate import validate_command
    command = ['echo', '\ud800']
    result = validate_command(command)
    assert result == ['echo', '\ud800']
    assert result is not command


def test_validate_command_keeps_lone_surrogate_as_first_item():
    from exprobot.validate import validate_command
    command = ['\ud800']
    result = validate_command(command)
    assert result == ['\ud800']
    assert result is not command


def test_validate_command_returns_copy():
    from exprobot.validate import validate_command
    command = ['echo', 'x']
    result = validate_command(command)
    assert result == command
    assert result is not command


@pytest.mark.parametrize('command', ['echo x', ('echo',), [], ['a', 1], ['a\x00b'], ['', 'x'], None])
def test_invalid_command(command):
    from exprobot.validate import validate_command
    with pytest.raises(ExprobotError) as exc:
        validate_command(command)
    assert exc.value.code == 'INVALID_COMMAND'


@pytest.mark.parametrize(('value', 'expected'), [(None, None), (1, 1.0), (0.5, 0.5), (31536000, 31536000.0)])
def test_valid_timeout(value, expected):
    from exprobot.validate import validate_timeout
    assert validate_timeout(value) == expected


@pytest.mark.parametrize('value', [0, -1, True, False, float('nan'), float('inf'), '5', 31536001, pytest.param(10 ** 5000, id='huge-int')])
def test_invalid_timeout(value):
    from exprobot.validate import validate_timeout
    with pytest.raises(ExprobotError) as exc:
        validate_timeout(value)
    assert exc.value.code == 'INVALID_TIMEOUT'


def test_cwd_pathlike_returning_bytes(tmp_path):
    import os
    from exprobot.validate import validate_cwd

    class BytesPath:
        def __fspath__(self):
            return os.fsencode(str(tmp_path))

    assert validate_cwd(BytesPath()) == os.path.realpath(tmp_path)


def test_valid_cwd(tmp_path):
    import os
    from exprobot.validate import validate_cwd
    assert validate_cwd(tmp_path) == os.path.realpath(tmp_path)
    assert validate_cwd(str(tmp_path)) == os.path.realpath(tmp_path)


def test_invalid_cwd(tmp_path):
    from exprobot.validate import validate_cwd
    file_path = tmp_path / 'file'
    file_path.write_text('')
    for cwd in [tmp_path / 'missing', file_path, None, 123, '', 'a\x00b', b'/tmp', '\ud800']:
        with pytest.raises(ExprobotError) as exc:
            validate_cwd(cwd)
        assert exc.value.code == 'INVALID_CWD'


@pytest.mark.parametrize(('result_file', 'expected'), [
    ('a//b/./c.json', 'a/b/c.json'),
    ('result.json', 'result.json'),
    ('a\\b', 'a\\b'),
    ('a/../b', 'b'),
    ('\ud800', '\ud800'),
])
def test_valid_result_file(result_file, expected):
    from exprobot.validate import validate_result_file
    assert validate_result_file(result_file) == expected


@pytest.mark.parametrize('result_file', [
    '/abs', '//x', '../x', 'a/../../x', '.', '', 'a\x00b', None,
    'a/..', '..', '..results/file.json',
])
def test_invalid_result_file(result_file):
    from exprobot.validate import validate_result_file
    with pytest.raises(ExprobotError) as exc:
        validate_result_file(result_file)
    assert exc.value.code == 'INVALID_RESULT_PATH'


@pytest.mark.parametrize('use_string_base', [False, True])
def test_resolve_within_missing_path(tmp_path, use_string_base):
    from exprobot.validate import resolve_within
    base = str(tmp_path) if use_string_base else tmp_path
    assert resolve_within(base, 'a/b.json') == tmp_path.resolve() / 'a' / 'b.json'
    assert list(tmp_path.iterdir()) == []


def test_resolve_within_base_itself(tmp_path):
    from exprobot.validate import resolve_within
    assert resolve_within(tmp_path, '.') == tmp_path.resolve()


@pytest.mark.parametrize('rel', ['../x', '/etc/passwd', 'a\x00b', None, '\ud800'])
def test_resolve_within_invalid_path(tmp_path, rel):
    from exprobot.validate import resolve_within
    with pytest.raises(ExprobotError) as exc:
        resolve_within(tmp_path, rel)
    assert exc.value.code == 'INVALID_RESULT_PATH'


def test_resolve_within_accepts_absolute_path_inside_base(tmp_path):
    import pathlib
    from exprobot.validate import resolve_within
    result = resolve_within(tmp_path, str(tmp_path / 'file.json'))
    assert isinstance(result, pathlib.Path)
    assert result == tmp_path.resolve() / 'file.json'
    outside = tmp_path.parent / 'elsewhere.json'
    with pytest.raises(ExprobotError) as exc:
        resolve_within(tmp_path, str(outside))
    assert exc.value.code == 'INVALID_RESULT_PATH'


@pytest.mark.parametrize('rel', ['../x', 'a\x00b'])
def test_resolve_within_custom_error_code(tmp_path, rel):
    from exprobot.validate import resolve_within
    with pytest.raises(ExprobotError) as exc:
        resolve_within(tmp_path, rel, code='INVALID_ARGUMENT')
    assert exc.value.code == 'INVALID_ARGUMENT'


def test_resolve_within_rejects_external_symlink(tmp_path):
    import os
    from exprobot.validate import resolve_within
    base = tmp_path / 'base'
    base.mkdir()
    outside = tmp_path / 'base-outside'
    outside.mkdir()
    os.symlink(outside, base / 'link')
    with pytest.raises(ExprobotError) as exc:
        resolve_within(base, 'link/f.json')
    assert exc.value.code == 'INVALID_RESULT_PATH'


def test_resolve_within_accepts_internal_symlink(tmp_path):
    import os
    from exprobot.validate import resolve_within
    target = tmp_path / 'target'
    target.mkdir()
    os.symlink(target, tmp_path / 'link')
    assert resolve_within(tmp_path, 'link/f.json') == target.resolve() / 'f.json'


@pytest.mark.parametrize('value', [1, 5, 10])
def test_int_range_valid(value):
    from exprobot.validate import validate_int_range
    assert validate_int_range(value, 'n', 1, 10) == value


@pytest.mark.parametrize('value', [0, 11, True, False, 1.0, '5', None, '\ud800'])
def test_int_range_invalid(value):
    from exprobot.validate import validate_int_range
    with pytest.raises(ExprobotError) as exc:
        validate_int_range(value, 'n', 1, 10)
    assert exc.value.code == 'INVALID_ARGUMENT'
    assert 'n' in str(exc.value)


@pytest.mark.parametrize(('value', 'expected'), [(1, 1.0), (0.5, 0.5), (0, 0.0), (2, 2.0)])
def test_number_range_valid(value, expected):
    from exprobot.validate import validate_number_range
    result = validate_number_range(value, 'x', 0, 2)
    assert result == expected
    assert type(result) is float


@pytest.mark.parametrize('value', [-1, 3, True, False, float('nan'), float('inf'), float('-inf'), '1', None, '\ud800', pytest.param(10 ** 5000, id='huge-int')])
def test_number_range_invalid(value):
    from exprobot.validate import validate_number_range
    with pytest.raises(ExprobotError) as exc:
        validate_number_range(value, 'x', 0, 2)
    assert exc.value.code == 'INVALID_ARGUMENT'
    assert 'x' in str(exc.value)


def test_number_range_huge_int_overflows_even_within_bounds():
    from exprobot.validate import validate_number_range
    huge = 10 ** 5000
    with pytest.raises(ExprobotError) as exc:
        validate_number_range(huge, 'x', 0, huge)
    assert exc.value.code == 'INVALID_ARGUMENT'
    assert 'x' in str(exc.value)


# ---- 第5项补充边界用例 ----
import os as _os
import pathlib as _pathlib

from exprobot import validate as _v


def _code(fn, *a, **k):
    with pytest.raises(ExprobotError) as exc:
        fn(*a, **k)
    return exc.value


@pytest.mark.parametrize('name', ['a', 'a' * 40])
def test_b5_name_valid_bounds(name):
    assert _v.validate_name(name) == name


@pytest.mark.parametrize('name', ['a' * 41, 'A', 'a/b', '..', 'a\n'])
def test_b5_name_invalid(name):
    assert _code(_v.validate_name, name).code == 'INVALID_NAME'


def test_b5_run_id_parse_and_roundtrip():
    assert _v.parse_run_id('a-0001-0002') == ('a-0001', 2)
    for rid in ('a-001', 'a-0001\n'):
        assert _code(_v.parse_run_id, rid).code == 'INVALID_RUN_ID'
    assert _v.parse_run_id(_v.format_run_id('exp_1', 7)) == ('exp_1', 7)


@pytest.mark.parametrize('cmd', ['ls -l', ('a',), [], ['a', 1], ['a\x00'], ['']])
def test_b5_command_invalid(cmd):
    assert _code(_v.validate_command, cmd).code == 'INVALID_COMMAND'


def test_b5_command_returns_new_list():
    src = ['a', 'b']
    out = _v.validate_command(src)
    assert out == src and out is not src
    out.append('c')
    assert src == ['a', 'b']


@pytest.mark.parametrize('t', [0, -1, True, float('nan'), '1'])
def test_b5_timeout_invalid(t):
    assert _code(_v.validate_timeout, t).code == 'INVALID_TIMEOUT'


def test_b5_timeout_valid():
    assert _v.validate_timeout(None) is None
    r = _v.validate_timeout(1)
    assert r == 1.0 and isinstance(r, float)


def test_b5_cwd_missing_and_file(tmp_path):
    f = tmp_path / 'f.txt'
    f.write_text('x')
    for p in (tmp_path / 'nope', f):
        assert _code(_v.validate_cwd, str(p)).code == 'INVALID_CWD'


def test_b5_cwd_symlink_to_dir(tmp_path):
    d = tmp_path / 'real'
    d.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(d)
    assert _v.validate_cwd(str(link)) == _os.path.realpath(d)


@pytest.mark.parametrize('p', ['/abs/x', '../x', 'a/../../x', '.'])
def test_b5_result_file_invalid(p):
    assert _code(_v.validate_result_file, p).code == 'INVALID_RESULT_PATH'


def test_b5_result_file_normalized():
    assert _v.validate_result_file('a//b/./c.json') == 'a/b/c.json'


def test_b5_resolve_within_cases(tmp_path):
    base = tmp_path / 'base'
    base.mkdir()
    out = tmp_path / 'out'
    out.mkdir()
    (base / 'ln').symlink_to(out)
    assert _code(_v.resolve_within, base, 'ln/x').code == 'INVALID_RESULT_PATH'
    assert _code(_v.resolve_within, base, 'ln/x', code='INVALID_CWD').code == 'INVALID_CWD'
    assert _code(_v.resolve_within, base, '../out/x').code == 'INVALID_RESULT_PATH'
    r = _v.resolve_within(base, 'sub/none.json')
    assert isinstance(r, _pathlib.Path)


def test_b5_ranges():
    for val in (True, 11):
        e = _code(_v.validate_int_range, val, 'count', 0, 10)
        assert e.code == 'INVALID_ARGUMENT' and 'count' in e.message
    for val in (True, float('nan'), 11.0, -0.5):
        e = _code(_v.validate_number_range, val, 'ratio', 0, 10)
        assert e.code == 'INVALID_ARGUMENT' and 'ratio' in e.message
    r = _v.validate_number_range(3, 'ratio', 0, 10)
    assert r == 3.0 and isinstance(r, float)


def test_b5_pure_functions_create_nothing(tmp_path):
    (tmp_path / 'keep').write_text('x')
    before = sorted(_os.listdir(tmp_path))
    _v.validate_name('a')
    _v.parse_run_id('a-0001')
    _v.format_run_id('a', 1)
    _v.validate_command(['a'])
    _v.validate_timeout(1)
    _v.validate_cwd(str(tmp_path))
    _v.validate_result_file('a/b.json')
    _v.resolve_within(tmp_path, 'missing/x.json')
    _v.validate_int_range(1, 'f', 0, 2)
    _v.validate_number_range(1, 'f', 0, 2)
    with pytest.raises(ExprobotError):
        _v.validate_cwd(str(tmp_path / 'missing'))
    assert sorted(_os.listdir(tmp_path)) == before
