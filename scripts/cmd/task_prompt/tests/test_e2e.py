from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from task_prompt import cli, models, reconcile, render
from tests import helpers

ROOT = Path(__file__).resolve().parents[1]
CODE = 'def login(user, pw):\n    """Login.\n    >>> login(1, 2)\n    3\n    """\n    return 1\n'
OTHER = "def other(a):\n    return a\n"


def snapshot(repo):
    return sorted(
        (str(p.relative_to(repo)), p.read_bytes() if p.is_file() else None)
        for p in repo.rglob("*")
    )


def check_line(out, err, code):
    assert err == ""
    assert out.endswith("\n") and out.count("\n") == 1
    res = json.loads(out[:-1])
    assert code == (0 if res["ok"] else 1)
    return res


def run_both(repo, change, files='["tools/*.py"]', extra=()):
    argv = ["--root", str(repo), "--files", files, "--change-text", change, *extra]
    p = subprocess.run([sys.executable, "-m", "task_prompt", *argv], cwd=str(ROOT),
                       capture_output=True)
    out = p.stdout.decode("utf-8")
    sub = check_line(out, p.stderr.decode("utf-8"), p.returncode)
    return sub, out, argv


def both(repo, change, capsys, **kw):
    sub, out, argv = run_both(repo, change, **kw)
    code = cli.main(argv)
    cap = capsys.readouterr()
    res = check_line(cap.out, cap.err, code)
    assert res == sub
    assert cap.out == out
    return res


def contract(notes=(), errors=("AUTH_FAILED",), sig='login(user, pw="x")'):
    return json.dumps({
        "architecture": {"modules": [{
            "name": "auth", "files": ["tools/*.py"],
            "provides": [{"name": "login", "kind": "function", "signature": sig,
                          "behavior": "Return a token.", "errors": list(errors)}],
        }]},
        "contract_notes": list(notes),
    }, indent=2, ensure_ascii=False) + "\n"


def blocking(res):
    return [m for m in res["missing"] if m["blocking"]]


def test_a_ast_path(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE})
    need = "改 login，签名: login(user, pw, timeout=5)，返回字段: token"
    res = both(repo, need, capsys)
    assert res["ok"] is True
    p = res["prompt"]
    assert "## 目标" in p and p.endswith("## 通用经验\n")
    assert helpers.parse_need_block(p) == need
    blocks = helpers.parse_fact_blocks(p)
    assert blocks
    for b in blocks:
        assert helpers.fact_traceable(repo, b)
    assert not [m for m in res["missing"] if m["key"].startswith("module:")]


def test_b_contract(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE, "CONTRACT.json": contract(["login 的错误码裁决"])})
    res = both(repo, "改 login，签名: login(user, pw, timeout=5)", capsys)
    assert res["ok"] is True
    cb = [b for b in helpers.parse_fact_blocks(res["prompt"]) if b.origin == "contract"]
    assert cb
    for b in cb:
        assert helpers.fact_traceable(repo, b)
    assert any('"' in b.text for b in cb)
    assert res["ready"] == (not blocking(res))


def test_c_empty_need(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE})
    res = both(repo, "  ", capsys)
    assert res["ok"] is True and res["ready"] is False and res["prompt"] == ""
    assert any(m["key"] == "change_text" and m["blocking"] for m in res["missing"])


def test_d_drift(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE + "\n" + OTHER,
                      "CONTRACT.json": contract(sig="login(user)")})
    res = both(repo, "改 other，签名: other(a, b)", capsys)
    assert res["ok"] is True
    assert "signature_mismatch" in [d["kind"] for d in res["drift"]]


NOTE = "login 只许使用 AUTH_FAILED，禁止使用 TOKEN_EXPIRED"


def test_e_conflict_and_supersede(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE, "CONTRACT.json": contract([NOTE])})
    res = both(repo, "login 失败时抛 TOKEN_EXPIRED", capsys)
    assert any(m["key"].startswith("conflict:") and m["blocking"] for m in res["missing"])
    assert res["ready"] is False
    res2 = both(repo, "login 失败时抛 TOKEN_EXPIRED。取代裁决[0]", capsys)
    assert not [m for m in res2["missing"] if m["key"].startswith("conflict:")]


def test_f_bad_contract(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE, "CONTRACT.json": "{not json"})
    res = both(repo, "x", capsys)
    assert res["ok"] is False and res["error"]["code"] == "CONTRACT_INVALID"


def test_g_too_large(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE})
    res = both(repo, "汉" * 25000, capsys, extra=("--max-chars", "100000"))
    assert res["ok"] is False and res["error"]["code"] == "OUTPUT_TOO_LARGE"


def test_h_big_need(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE})
    need = ("汉" * 100 + ' {x} "q" \'s\'\n') * 80
    assert len(need) > 8000
    res = both(repo, need, capsys, extra=("--max-chars", "100000"))
    assert res["ok"] is True
    assert helpers.parse_need_block(res["prompt"]) == need
    assert len(json.dumps(res, ensure_ascii=False)) <= 20000


def test_i_surrogate(make_repo, capfd):
    repo = make_repo({"tools/a.py": CODE})
    need = "\ud800 改 login"
    code = cli.main(["--root", str(repo), "--files", '["tools/*.py"]', "--change-text", need])
    cap = capfd.readouterr()
    res = check_line(cap.out, cap.err, code)
    assert helpers.parse_need_block(res["prompt"]) == need
    assert any(i["rule"] == "lone_surrogate" for i in res["lint"])


def test_j_deterministic(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE, "CONTRACT.json": contract()})
    before = snapshot(repo)
    _, out1, _ = run_both(repo, "改 login，签名: login(user)")
    _, out2, _ = run_both(repo, "改 login，签名: login(user)")
    assert out1 == out2 and str(repo) not in out1
    both(repo, "改 login，签名: login(user)", capsys)
    assert snapshot(repo) == before


def test_k_required_overflow(make_repo, capsys):
    repo = make_repo({"tools/a.py": CODE})
    res = both(repo, "改 login", capsys, extra=("--max-chars", "50"))
    assert res["ok"] is True and res["ready"] is False
    assert any(m["key"] == "required_overflow" and m["blocking"] for m in res["missing"])


# ---------------------------------------------------------------- reconcile 直接调用
def sym(name):
    ent = "a.py::" + name
    return models.CodeSymbol("a.py", name, "function", ent,
                             models.TaskFacts("signature", ent, "def %s(user, pw):" % name,
                                              "a.py:1", "ast"))


def pair_of(rec, ent="a.py::login"):
    return [p for p in rec.pairs if p.entity == ent][0]


def run_rec(text, rulings=(), declared=()):
    s = sym("login")
    ev = models.Evidence([], list(declared), list(rulings), [], [], [])
    return reconcile.reconcile(text, ["a.py"], [s], [s.signature], ev)


def test_after_kind_requirement():
    rec = run_rec("改 login，签名: login(user, pw, timeout=5)")
    assert pair_of(rec).after_kind == "requirement"


def test_after_kind_returns_only():
    assert pair_of(run_rec("改 login，返回里增加字段 token")).after_kind == "returns_only"


def test_after_kind_unknown():
    rec = run_rec("改 login")
    assert pair_of(rec).after_kind == "unknown"
    assert "after:a.py::login" in [m.key for m in rec.missing]


def ruling():
    f = models.TaskFacts("note", "CONTRACT.json::note0", "login 许可 AUTH_FAILED",
                         "CONTRACT.json:9", "contract")
    return models.RulingItem(0, "login", f)


def test_ruling_effective_and_superseded():
    rec = run_rec("改 login，签名: login(user)", [ruling()])
    assert len(rec.rulings) == 1 and not rec.superseded
    rec2 = run_rec("改 login，签名: login(user)。取代裁决[0]，login", [ruling()])
    assert len(rec2.superseded) == 1 and not rec2.rulings


def test_declared_accepted_by_reconcile():
    sf = models.TaskFacts("contract_signature", "a.py::login", "login(user)",
                          "CONTRACT.json:5", "contract", "x")
    d = models.Declared("a.py::login", "a.py", "login", "login", "auth", "resolved", sf, [])
    rec = run_rec("改 other", declared=[d])
    assert [x.kind for x in rec.drift] == ["signature_mismatch"]


# ---------------------------------------------------------------- render 直接调用
def test_render_minimal_and_lessons():
    need = '改 {x}\n"q"'
    inp = render.RenderInput(change_text=need, files=["a.py"], modules=[], pairs=[],
                             drift=[], missing=[], rulings=[], superseded=[], facts=[],
                             mentioned_entities=set(), max_asserts=3, max_chars=6000)
    p = render.render_prompt(inp).prompt
    assert p.endswith("## 通用经验\n")
    assert helpers.parse_need_block(p) == need
    assert render.append_lessons(p, ["a", "b"]) == p + "- a\n- b\n"
    assert render.append_lessons(p, []) == p
    assert render.append_lessons(p, ["a"]).startswith(p)


# ---------------------------------------------------------------- helpers 反例
def test_fact_traceable_wrong_line_ast(make_repo):
    repo = make_repo({"a.py": "x = 1\ndef f(a):\n    return a\ndef f(a):\n    return a\n"})
    b = helpers.FactBlock("ast", "signature", "a.py::f", "a.py:4", 0, "def f(a):")
    assert helpers.fact_traceable(repo, b)
    b.src = "a.py:3"
    assert not helpers.fact_traceable(repo, b)


def test_fact_traceable_wrong_line_contract(make_repo):
    repo = make_repo({"tools/a.py": CODE, "CONTRACT.json": contract()})
    res = run_both(repo, "改 login")[0]
    b = [x for x in helpers.parse_fact_blocks(res["prompt"]) if x.origin == "contract"][0]
    assert helpers.fact_traceable(repo, b)
    line = int(b.src.rsplit(":", 1)[1])
    b.src = "CONTRACT.json:%d" % (line + 1 if line < 3 else 1)
    assert not helpers.fact_traceable(repo, b)
