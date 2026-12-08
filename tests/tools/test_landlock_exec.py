"""tools/landlock_exec.py：Landlock 写沙箱包装器。

真起子进程验证边界（内核不支持 Landlock 时整组跳过，但 fail-closed 那几条仍跑）。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from tools import landlock_exec as ll  # noqa: E402

LL = os.path.join(ROOT, "tools", "landlock_exec.py")
HAVE = ll.abi_version() >= ll.MIN_ABI


def run(rw=(), cmd=("true",), files=(), extra=()):
    argv = ll.wrap(list(cmd), rw, files)
    if extra:
        argv = argv[:3] + list(extra) + argv[3:]
    p = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stderr


class FailClosed(unittest.TestCase):
    def test_missing_path_refused(self):
        rc, err = run(["/nonexistent/dir/xyz"], ["sh", "-c", "echo started"])
        self.assertEqual(rc, ll.INIT_EXIT)
        self.assertTrue(ll.is_init_failure(rc, err))
        self.assertNotIn("started", err)

    def test_blacklist_root_home_gemini(self):
        home = ll.real_home()
        for p in ["/", home, os.path.join(home, ".gemini")]:
            if not os.path.isdir(p):
                continue
            rc, err = run([p])
            self.assertEqual(rc, ll.INIT_EXIT, p)
            self.assertIn("黑名单", err)

    def test_ancestor_of_home_refused(self):
        home = ll.real_home()
        parent = os.path.dirname(home)
        if parent != home:
            rc, err = run([parent])
            self.assertEqual(rc, ll.INIT_EXIT)

    def test_relative_path_refused(self):
        rc, err = run(["relative/dir"])
        self.assertEqual(rc, ll.INIT_EXIT)

    def test_rw_needs_dir_rw_file_needs_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "f")
            open(f, "w").close()
            self.assertEqual(run([f])[0], ll.INIT_EXIT)
            self.assertEqual(run(files=[d])[0], ll.INIT_EXIT)

    def test_no_command(self):
        p = subprocess.run([sys.executable, "-I", LL, "--rw", "/tmp"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, ll.INIT_EXIT)
        self.assertTrue(p.stderr.startswith(ll.INIT_FAILED + ":"))

    def test_unknown_option(self):
        p = subprocess.run([sys.executable, "-I", LL, "--bogus", "--", "true"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, ll.INIT_EXIT)

    def test_is_init_failure_distinguishes(self):
        self.assertTrue(ll.is_init_failure(126, "LANDLOCK_INIT_FAILED:x\nmore"))
        self.assertFalse(ll.is_init_failure(126, "permission denied"))
        self.assertFalse(ll.is_init_failure(1, "LANDLOCK_INIT_FAILED:x"))
        self.assertFalse(ll.is_init_failure(127, "LANDLOCK_EXEC_FAILED:x"))

    def test_wrap_shape(self):
        argv = ll.wrap(["agy", "-p", "hi"], ["/a"], ["/b"], python="/py")
        self.assertEqual(argv[:3], ["/py", "-I", LL])
        self.assertEqual(argv[3:7], ["--rw", "/a", "--rw-file", "/b"])
        self.assertEqual(argv[7:], ["--", "agy", "-p", "hi"])

    def test_struct_sizes(self):
        import ctypes
        self.assertEqual(ctypes.sizeof(ll.PathBeneathAttr), 12)
        self.assertEqual(ctypes.sizeof(ll.RulesetAttr), 8)


@unittest.skipUnless(HAVE, "内核没有 Landlock ABI>=3")
class Boundary(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="lltest-")
        self.cwd = os.path.join(self.base, "proj")
        os.makedirs(self.cwd)
        self.outside = os.path.join(self.base, "existing.txt")
        with open(self.outside, "w") as f:
            f.write("orig")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def sh(self, script, rw=None, files=()):
        return run([self.cwd] if rw is None else rw, ["sh", "-c", script], files)

    def test_cwd_writable(self):
        rc, _ = self.sh(f"echo hi > {self.cwd}/a.txt && mkdir {self.cwd}/s && "
                        f"mv {self.cwd}/a.txt {self.cwd}/s/b.txt && rm {self.cwd}/s/b.txt")
        self.assertEqual(rc, 0)

    def test_parent_new_file_blocked(self):
        rc, _ = self.sh(f"echo x > {self.base}/escape.txt")
        self.assertNotEqual(rc, 0)
        self.assertFalse(os.path.exists(os.path.join(self.base, "escape.txt")))

    def test_outside_truncate_and_overwrite_blocked(self):
        self.sh(f": > {self.outside}")
        self.sh(f"echo new >> {self.outside}")
        with open(self.outside) as f:
            self.assertEqual(f.read(), "orig")

    def test_outside_delete_and_rename_blocked(self):
        self.sh(f"rm -f {self.outside}")
        self.sh(f"mv {self.outside} {self.cwd}/stolen.txt")
        self.assertTrue(os.path.exists(self.outside))

    def test_child_python_inherits(self):
        target = os.path.join(self.base, "py_escape.txt")
        rc, _ = run([self.cwd], [sys.executable, "-c",
                                 f"open({target!r}, 'w').write('x')"])
        self.assertNotEqual(rc, 0)
        self.assertFalse(os.path.exists(target))

    def test_symlink_in_cwd_to_outside_blocked(self):
        os.symlink(self.outside, os.path.join(self.cwd, "link"))
        self.sh(f"echo pwn > {self.cwd}/link")
        with open(self.outside) as f:
            self.assertEqual(f.read(), "orig")

    def test_rw_file_inplace_only(self):
        f = os.path.join(self.base, "token")
        with open(f, "w") as fh:
            fh.write("t")
        rc, _ = self.sh(f"echo t2 > {f}", files=[f])
        self.assertEqual(rc, 0)
        self.sh(f"rm -f {f}", files=[f])
        self.assertTrue(os.path.exists(f))

    def test_devnull_default(self):
        rc, _ = self.sh("echo x > /dev/null")
        self.assertEqual(rc, 0)

    def test_no_rw_at_all_readonly(self):
        rc, _ = self.sh(f"echo x > {self.cwd}/a.txt", rw=[])
        self.assertNotEqual(rc, 0)
        rc, _ = self.sh(f"cat {self.outside} > /dev/null", rw=[])
        self.assertEqual(rc, 0)

    def test_exec_failure_not_init_failure(self):
        rc, err = run([self.cwd], ["definitely-not-a-cmd-xyz"])
        self.assertEqual(rc, ll.EXEC_EXIT)
        self.assertFalse(ll.is_init_failure(rc, err))


if __name__ == "__main__":
    unittest.main(verbosity=2)
