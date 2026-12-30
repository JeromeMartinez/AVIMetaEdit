#!/usr/bin/env python3
"""Non-regression tests of the AVI MetaEdit command line interface.

The tested binary is ../avimetaedit, or the one from the AVIMETAEDIT environment variable.
Only the Python standard library is needed.
"""

import csv
import hashlib
import io
import os
import random
import resource
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from avi import Avi, chunk, lst, make_avi, make_opendml, DEFAULT_FRAMES  # noqa: E402

BINARY = os.path.abspath(os.environ.get("AVIMETAEDIT") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "avimetaedit"))

XML = b"<?xml version=\"1.0\"?>\r\n<a b='c'>d &amp; \xc3\xa9</a>"


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="avimetaedit-test-")
        self.addCleanup(shutil.rmtree, self.dir)

    def path(self, name="a.avi"):
        return os.path.join(self.dir, name)

    def write(self, data, name="a.avi"):
        with open(self.path(name), "wb") as f:
            f.write(data)
        return self.path(name)

    def read(self, name="a.avi"):
        with open(self.path(name), "rb") as f:
            return f.read()

    def avi(self, name="a.avi"):
        return Avi(self.read(name))

    def run_cli(self, *args, code=None, env=None, preexec_fn=None):
        """Run the tool, check that it did not crash and that the exit code is coherent, return (stdout, stderr)."""
        full_env = dict(os.environ, HOME=self.dir, LC_ALL="C.UTF-8")
        full_env.update(env or {})
        full_env = {k: v for k, v in full_env.items() if v is not None}
        p = subprocess.run([BINARY] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=30, env=full_env, cwd=self.dir, preexec_fn=preexec_fn)
        err = p.stderr.decode("utf-8", "replace")
        self.assertIn(p.returncode, (0, 1), "exit code %s: %s" % (p.returncode, err[-3000:]))
        if err.strip():
            self.assertEqual(p.returncode, 1, err[-3000:])
        if code is not None:
            self.assertEqual(p.returncode, code, err[-3000:])
        self.assertNotIn("runtime error", err)
        return p.stdout.decode("utf-8", "replace"), err

    def ok(self, *args, code=0, **kwargs):
        """Same as run_cli, and check that no error is reported."""
        out, err = self.run_cli(*args, code=code, **kwargs)
        self.assertEqual(err.strip(), "")
        return out

    def core(self, *args):
        rows = list(csv.DictReader(io.StringIO(self.ok("--out-core", *args), newline="")))
        return rows[0] if len(rows) == 1 else rows

    def tech(self, *args):
        out, _ = self.run_cli("--out-tech", *args)
        rows = list(csv.DictReader(io.StringIO(out, newline="")))
        return rows[0]

    def assertFrames(self, avi, frames=None):
        self.assertEqual(avi.frames, DEFAULT_FRAMES if frames is None else frames)


class General(Base):
    def test_version(self):
        self.assertIn("AVI MetaEdit", self.ok("--version"))

    def test_help(self):
        self.assertIn("--in-core=", self.ok("--help"))

    def test_no_argument(self):
        self.assertIn("Usage", self.ok(code=1))

    def test_unknown_option(self):
        out = self.ok("--not-an-option", self.write(make_avi()), code=1)
        self.assertIn("unknown", out)

    def test_options_are_all_documented_or_refused(self):
        """There is no bext chunk in AVI: such fields must be refused, not silently ignored."""
        data = make_avi()
        for field in ("Description", "Originator", "OriginatorReference", "OriginationDate",
                      "OriginationTime", "TimeReference", "UMID", "History", "LoudnessValue",
                      "bext", "INFO", "Tdat"):
            with self.subTest(field):
                path = self.write(data)
                self.assertIn("unknown", self.ok("--%s=x" % field, path, code=1))
                self.assertEqual(self.read(), data)
                self.assertNotIn("--%s=" % field, self.ok("--help"))

    def test_option_with_additional_characters(self):
        """Only the start of the option was tested, e.g. --in-core-remove=ICMT removed everything."""
        data = make_full()
        for option in ("--in-core-remove=ICMT", "--in-core-removed", "--in-XMP-remove=x", "--simulated",
                       "--simulate=no", "-append", "-simulate", "-verbose", "--md5-embedded",
                       "--out-core-xml=" + self.path("c.xml"), "--out-XMP-xml=" + self.path("c.xml"),
                       "--continue-errors=1", "-xICMT=y", "-aICMT=y", "-s=1", "--", "-"):
            with self.subTest(option):
                path = self.write(data)
                self.assertIn("unknown", self.ok(option, "--ICMT=z", path, code=1))
                self.assertEqual(self.read(), data)
                self.assertEqual(os.listdir(self.dir), ["a.avi"])

    @unittest.skipUnless(os.path.exists("/dev/full"), "no /dev/full")
    def test_standard_output_full(self):
        """The output was incomplete without any error."""
        path = self.write(make_full())
        for option in ("--out-tech", "--out-core", "--trace", "--verbose"):
            with self.subTest(option), open("/dev/full", "w") as full:
                p = subprocess.run([BINARY, option, path], stdout=full, stderr=subprocess.PIPE, cwd=self.dir,
                                   env=dict(os.environ, HOME=self.dir), timeout=30)
                self.assertEqual(p.returncode, 1)
                self.assertIn(b"standard output", p.stderr)

    def test_exit_code(self):
        good, bad = self.write(make_avi(), "1.avi"), self.write(b"bad", "2.avi")
        self.run_cli("--version", code=0)
        self.run_cli("--out-tech", good, code=0)
        self.run_cli("--ICMT=x", good, code=0)
        self.run_cli("--ICMT=x", good, code=0)  # Nothing to do
        self.run_cli("--simulate", "--ICMT=y", good, code=0)
        self.run_cli("--out-tech", bad, code=1)
        self.run_cli("--verbose", "--out-tech", bad, code=1)  # Errors are on stdout
        self.run_cli("--continue-errors", "--ICMT=y", bad, good, code=1)
        self.assertEqual(self.avi("1.avi").info, {b"ICMT": b"y"})
        self.run_cli("--reject-overwrite", "--ICMT=z", good, code=1)
        self.run_cli("--ICMD=a\nb", good, code=1)
        self.run_cli("--out-core=" + self.path("none/c.csv"), good, code=1)
        self.run_cli("--in-core=" + self.path("none.csv"), code=1)
        _, err = self.run_cli("--continue-errors", "--in-core=" + self.path("none.csv"), code=1)
        self.assertIn("does not exist", err)
        self.run_cli("--md5-embed", good, code=0)
        self.run_cli("--md5-verify", good, code=0)

    def test_no_home(self):
        self.ok("--ICMT=x", self.write(make_avi()), env={"HOME": None})
        self.assertEqual(self.avi().info[b"ICMT"], b"x")

    def test_missing_file(self):
        _, err = self.run_cli("--out-tech", self.path("none.avi"))
        self.assertIn("does not exist", err)

    def test_directory(self):
        os.mkdir(self.path("d"))
        self.write(make_avi(info=[(b"ICMT", b"1")]), "d/1.avi")
        self.write(make_avi(info=[(b"ICMT", b"2")]), "d/2.avi")
        self.assertEqual([r["ICMT"] for r in self.core(self.path("d"))], ["1", "2"])

    def test_wildcards(self):
        for name in ("1.avi", "2.avi", "other.avi"):
            self.write(make_avi(info=[(b"ICMT", name.encode())]), name)
        self.assertEqual(sorted(r["ICMT"] for r in self.core(self.path("[0-9].av?"))), ["1.avi", "2.avi"])
        self.write(("FileName,ISFT\n%s,x\n" % self.path("[0-9]*")).encode(), "c.csv")
        self.ok("--in-core=" + self.path("c.csv"))
        self.assertEqual([self.avi(n).info.get(b"ISFT") for n in ("1.avi", "2.avi", "other.avi")],
                         [b"x", b"x", None])

    def test_trace(self):
        out = self.ok("--trace", self.write(make_avi()))
        for name in ("hdrl", "avih", "strh", "movi", "idx1"):
            self.assertIn(name, out)

    def test_simulate(self):
        data = make_avi()
        out = self.ok("--simulate", "-v", "--ICMT=x", self.write(data))
        self.assertIn("would be modified", out)
        self.assertEqual(self.read(), data)

    def test_nothing_to_do(self):
        data = make_avi(info=[(b"ICMT", b"same")])
        self.assertIn("Nothing to do", self.ok("-v", "--ICMT=same", self.write(data)))
        self.assertEqual(self.read(), data)

    def test_overwrite_reject(self):
        data = make_avi(info=[(b"ICMT", b"old")])
        _, err = self.run_cli("--reject-overwrite", "--ICMT=new", self.write(data))
        self.assertIn("overwriting is not authorized", err)
        self.assertEqual(self.read(), data)

    def test_continue_errors(self):
        self.write(b"not an AVI file at all", "1.avi")
        self.write(make_avi(), "2.avi")
        _, err = self.run_cli("--continue-errors", "--ICMT=x", self.path("1.avi"), self.path("2.avi"))
        self.assertIn("1.avi", err)
        self.assertEqual(self.avi("2.avi").info, {b"ICMT": b"x"})
        self.assertEqual(self.read("1.avi"), b"not an AVI file at all")


VALUES = [" x", "x ", " ", "\t", "  \t ", "\r\n", "\r\n\r\n", '"', '""', '""""', 'a"b', 'a""b', '"a', 'a"', "a,b", ",", '"a","b"', "a\r\n",
          "\r\na", "a\r\n\r\nb", 'a\r\n"b",c', "\u00e9\u20ac\U0001f600", "<b>&amp;</b>", "&", "a\tb",
          "file:/", "NOCHANGE ", "0", "'", "a;b", "\\n", "]]>", "%s%n", "x" * 70000]
NAMES = ["a b.avi", "a,b.avi", 'a"b.avi', "a'b.avi", "\u00e9\u20ac.avi", "a&<b>.avi", "a;b=c.avi",
         "UP.AVI", "-x.avi", "a\nb.avi", "a[1].avi", "a#%20.avi", ".avi", "noext", "a.b.c.avi"]
EDITS = ["--ICMT=n", "--ICMT=", "--rn_A=n", "--tc_O=01:02:03:04", "--xmp=<z/>", "--axml=<z/>", "--ixml=<z/>",
         "--in-core-remove", "--in-xmp-remove", "--in-axml-remove", "--in-ixml-remove", "--md5-embed",
         "--md5-embed-overwrite"]


def make_full():
    """A file with something in each kind of metadata."""
    return make_avi(info=[(b"ICMT", b"o")],
                    tdat=[(b"rn_A", b"1" * 40), (b"tc_O", b"00:00:00:01".ljust(18, b"\0"))],
                    after_movi=chunk(b"_PMX", b"<o/>") + chunk(b"aXML", b"<o/>") + chunk(b"iXML", b"<o/>"))


class Files(Base):
    """What is around the content: name, rights, links, several files, unchanged files."""

    def test_rights(self):
        """The rewritten file had the default rights, e.g. a private file became readable by everybody."""
        for mode in (0o600, 0o640, 0o755):
            path = self.write(make_avi())
            os.chmod(path, mode)
            self.ok("--ICMT=x", path)
            self.assertEqual(os.stat(path).st_mode & 0o7777, mode)

    def test_symbolic_link(self):
        """The link was replaced by a file and its target was not modified."""
        os.mkdir(self.path("d"))
        self.write(make_avi(), "d/real.avi")
        os.symlink("d/real.avi", self.path("link.avi"))
        self.ok("--ICMT=x", self.path("link.avi"))
        self.assertEqual(os.readlink(self.path("link.avi")), "d/real.avi")
        self.assertEqual(self.avi("d/real.avi").info, {b"ICMT": b"x"})
        self.assertEqual(os.listdir(self.path("d")), ["real.avi"])

    def test_temporary_file_name_already_used(self):
        """An existing x.avi.tmp file was deleted."""
        data = make_avi()
        path = self.write(data)
        self.write(b"mine", "a.avi.tmp")
        os.mkdir(self.path("a.avi.tmp1"))
        os.symlink("nowhere", self.path("a.avi.tmp2"))
        files = sorted(os.listdir(self.dir))
        for i in range(3):
            self.ok("--ICMT=" + "x" * 10000 * (i + 1), path)
            self.assertEqual(self.avi().info, {b"ICMT": b"x" * 10000 * (i + 1)})
            self.assertFrames(self.avi())
            self.assertEqual(self.read("a.avi.tmp"), b"mine")
            self.assertEqual(sorted(f for f in os.listdir(self.dir) if f != ".avimetaedit"), files)

    def test_temporary_file_not_removed_on_error(self):
        data = make_avi(frames=[(b"00dc", b"x" * 100000)] * 5)
        self.write(b"mine", "a.avi.tmp")

        def limit_size():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (200000, 200000))

        self.run_cli("--ICMT=x", self.write(data), code=1, preexec_fn=limit_size)
        self.assertEqual((self.read(), self.read("a.avi.tmp")), (data, b"mine"))
        self.assertEqual(sorted(os.listdir(self.dir)), ["a.avi", "a.avi.tmp"])

    def test_output_is_an_input(self):
        """The AVI file was replaced by the CSV file."""
        data = make_full()
        path = self.write(data)
        os.symlink("a.avi", self.path("link.avi"))
        os.link(path, self.path("hard.avi"))
        for option in ("--out-core=", "--out-tech="):
            for name in ("a.avi", "./a.avi", path, "link.avi", "hard.avi"):
                for more in ([], ["--continue-errors"], ["b.avi"]):
                    with self.subTest(option + name):
                        self.write(make_avi(), "b.avi")
                        _, err = self.run_cli(option + name, *more, path, code=1)
                        self.assertIn("input file", err)
                        self.assertEqual(self.read(), data)
        self.write(b"old", "c.csv")
        self.ok("--out-core=c.csv", path)
        self.assertNotIn(b"old", self.read("c.csv"))

    def test_output_file_not_complete(self):
        """The disk is full: the output files were incomplete without any error."""
        value = b"<x>" + b"y" * 5000 + b"</x>"
        data = make_avi(info=[(b"ICMT", b"a" * 5000), (b"IART", b"b" * 5000)],
                        after_movi=b"".join(chunk(name, value) for name in (b"_PMX", b"aXML", b"iXML")))
        path = self.write(data)

        def limit_size():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (300, 300))

        for option in ("--out-core=c.csv", "--out-tech=c.csv", "--out-core-xml",
                       "--out-XMP-xml", "--out-aXML-xml", "--out-iXML-xml"):
            with self.subTest(option):
                _, err = self.run_cli(option, path, code=1, preexec_fn=limit_size)
                self.assertIn("error during file writing", err)
                self.assertEqual(self.read(), data)

    def test_names(self):
        for name in NAMES:
            with self.subTest(name):
                path = self.write(make_avi(info=[(b"ICMT", b"v")]), name)
                self.assertEqual(self.core(path)["FileName"], path)
                self.ok("--out-core=" + self.path("c.csv"), "--out-core-xml", path)
                xml = [f for f in os.listdir(self.dir) if f.endswith(".xml")]
                self.assertEqual(len(xml), 1)
                for document in ["c.csv"] + xml:
                    self.ok("--ICMT=other", path)
                    self.assertEqual(self.avi(name).info, {b"ICMT": b"other"})
                    self.ok("--in-core=" + self.path(document))
                    self.assertEqual(self.avi(name).info, {b"ICMT": b"v"})
                os.remove(self.path(xml[0]))

    def test_several(self):
        paths = [self.write(make_avi(junk=i), "f%d.avi" % i) for i in range(12)]
        self.ok("--ICMT=x", "--md5-embed", *paths)
        for i in range(12):
            self.assertEqual(self.avi("f%d.avi" % i).info, {b"ICMT": b"x"})
            self.assertIn(b"MD5 ", self.avi("f%d.avi" % i).other)
        self.assertEqual([row["FileName"] for row in self.core(*paths)], sorted(paths))
        self.ok("--ICMT=y", "f1.avi", "./f2.avi")
        self.assertEqual((self.avi("f1.avi").info, self.avi("f2.avi").info), ({b"ICMT": b"y"},) * 2)

    def test_simulate_never_writes(self):
        for data in (make_full(), make_avi(), make_opendml()):
            for edit in EDITS:
                with self.subTest(edit):
                    self.run_cli("--simulate", edit, self.write(data))
                    self.assertEqual(self.read(), data)
                    self.assertEqual(os.listdir(self.dir).count("a.avi.tmp"), 0)

    def test_reject_overwrite_all(self):
        before = Avi(make_full())
        for edit in EDITS:
            with self.subTest(edit):
                self.run_cli("--reject-overwrite", edit, self.write(make_full()))
                after = self.avi()
                after.other.pop(b"MD5 ", None)
                self.assertEqual((after.info, after.tdat, after.other), (before.info, before.tdat, before.other))

    def test_second_time_does_nothing(self):
        for edit in EDITS:
            with self.subTest(edit):
                path = self.write(make_full())
                self.run_cli(edit, path)
                self.assertFrames(self.avi())
                data, before = self.read(), os.stat(path)
                self.run_cli(edit, path)
                after = os.stat(path)
                self.assertEqual(self.read(), data)
                self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))


class Technical(Base):
    def test_values(self):
        tech = self.tech(self.write(make_avi()))
        expected = {
            "FileSize": str(len(make_avi())), "Format": "AVI", "Duration": "00:00:01.000",
            "Vid CodecID": "MJPG", "Vid FrameRate": "25.000", "Vid Width": "320",
            "Vid Height": "240", "Vid BitDepth": "8", "Aud Channels": "2",
            "Aud SampleRate": "48000", "Aud BitDepth": "16", "Aud BitRate": "1536000",
            "UnprocessedChunks": "", "Tdat": "No", "INFO": "No", "XMP": "No", "aXML": "No",
            "iXML": "No", "Errors": ""}
        self.assertEqual({k: tech[k] for k in expected}, expected)

    def test_height_from_top_to_bottom(self):
        """The height is negative if lines are stored from top to bottom."""
        size = struct.pack("<II", 320, 240)
        data = make_avi()
        self.assertEqual(data.count(size), 1)
        tech = self.tech(self.write(data.replace(size, struct.pack("<Ii", 320, -240))))
        self.assertEqual((tech["Vid Width"], tech["Vid Height"]), ("320", "240"))

    def test_bit_depth(self):
        header = struct.pack("<HH4s", 1, 24, b"MJPG")
        data = make_avi()
        self.assertEqual(data.count(header), 1)
        for bits, codec, expected in ((8, bytes(4), "8"), (16, b"YUY2", "8"), (24, bytes(4), "8"),
                                      (32, bytes(4), "8"), (30, b"v210", "30")):
            with self.subTest(bits=bits, codec=codec):
                path = self.write(data.replace(header, struct.pack("<HH4s", 1, bits, codec)))
                self.assertEqual(self.tech(path)["Vid BitDepth"], expected)

    def test_huge_duration(self):
        data = make_avi().replace(struct.pack("<I", 40000), b"\xff\xff\xff\x7f", 1)
        data = data.replace(b"\x10\0\0\0\x19\0\0\0", b"\x10\0\0\0\0\0\x01\0", 1)
        ms = round(0x7fffffff * 0x10000 / 1000)
        self.assertEqual(self.tech(self.write(data))["Duration"], "%02d:%02d:%02d.%03d" % (
            ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000))

    def test_presence(self):
        data = make_avi(info=[(b"ICMT", b"x")], tdat=[(b"rn_A", b"1".ljust(40, b"\0"))],
                        after_movi=chunk(b"_PMX", XML) + chunk(b"aXML", XML) + chunk(b"iXML", XML))
        tech = self.tech(self.write(data))
        for name in ("Tdat", "INFO", "XMP", "aXML", "iXML"):
            self.assertEqual(tech[name], "Yes", name)

    def test_opendml(self):
        tech = self.tech(self.write(make_opendml()))
        self.assertEqual(tech["Format"], "AVI (OpenDML)")
        self.assertEqual(tech["Duration"], "00:00:00.240")

    def test_to_file(self):
        self.ok("--out-tech=" + self.path("t.csv"), self.write(make_avi()))
        with open(self.path("t.csv"), newline="") as f:
            self.assertEqual(list(csv.DictReader(f))[0]["Vid Width"], "320")

    def test_invalid_file_has_all_columns(self):
        out, _ = self.run_cli("--continue-errors", "--out-tech", self.write(b"RIFF\4\0\0\0WAVE"))
        rows = list(csv.reader(io.StringIO(out)))
        self.assertEqual(len(rows[0]), len(rows[1]))
        self.assertNotEqual(dict(zip(*rows[:2]))["Errors"], "")


INFO_VALUES = {
    "IARL": "US, NARA", "IART": "Artist", "ICMS": "Com", "ICMT": "Comment, \"quoted\"",
    "ICOP": "(c) \u00e9", "ICRD": "2011-02-03", "IENG": "a; b", "IGNR": "g", "IKEY": "k; l",
    "IMED": "medium", "INAM": "Title", "IPRD": "p", "ISBJ": "s", "ISFT": "soft", "ISRC": "src",
    "ISRF": "form", "ITCH": "tech", "ISMP": "01:02:03.04", "IDIT": "Wed Jan 02 02:03:55 1990",
    "IMIT": "more",
}
TDAT_VALUES = {"tc_A": "01:02:03:04", "tc_O": "01:02:03;04", "rn_A": "123", "rn_O": "45678"}


class CoreFields(Base):
    def test_all_info(self):
        path = self.write(make_avi())
        self.ok(*["--%s=%s" % i for i in INFO_VALUES.items()], path)
        core = self.core(path)
        self.assertEqual({k: core[k] for k in INFO_VALUES}, INFO_VALUES)
        avi = self.avi()
        self.assertFrames(avi)
        self.assertEqual(avi.info[b"IDIT"], b"Wed Jan 02 02:03:55 1990\n\0")
        self.assertEqual(avi.info[b"ICOP"], "(c) \u00e9".encode())

    def test_all_tdat(self):
        path = self.write(make_avi())
        self.ok(*["--%s=%s" % i for i in TDAT_VALUES.items()], path)
        core = self.core(path)
        self.assertEqual({k: core[k] for k in TDAT_VALUES}, TDAT_VALUES)
        avi = self.avi()
        self.assertFrames(avi)
        self.assertEqual({k: len(v) for k, v in avi.tdat.items()},
                         {b"tc_A": 18, b"tc_O": 18, b"rn_A": 40, b"rn_O": 40})

    def test_tdat_with_ixml(self):
        """Presence of iXML before Tdat was reported as duplicated Tdat items."""
        path = self.write(make_avi(before_movi=chunk(b"iXML", XML)))
        self.ok(*["--%s=%s" % i for i in TDAT_VALUES.items()], path)
        core = self.core(path)
        self.assertEqual({k: core[k] for k in TDAT_VALUES}, TDAT_VALUES)

    def test_reel_name(self):
        """A name which is not a number was displayed in hexadecimal, and imported as such."""
        for name in ("n", "REEL 1", "A" * 40, "B" * 41, "\u00e9"):
            with self.subTest(name):
                path = self.write(make_avi())
                self.ok("--rn_A=" + name, "--rn_O=" + name, path)
                core = self.core(path)
                self.assertEqual((core["rn_A"], core["rn_O"]), (name, name))
                self.ok("--out-core=" + self.path("c.csv"), path)
                self.write(make_avi())
                self.ok("--in-core=" + self.path("c.csv"))
                self.assertEqual(self.avi().tdat[b"rn_A"].rstrip(b"\0").decode(), name)
        path = self.write(make_avi(tdat=[(b"rn_A", b"\x01\x02"), (b"rn_O", b"a\0b")]))
        self.assertEqual(self.core(path)["rn_A"], "0102")
        self.assertEqual(self.core(path)["rn_O"], "610062")

    def test_values(self):
        for value in VALUES:
            with self.subTest(value[:20]):
                path = self.write(make_avi())
                self.ok("--ICMT=" + value, path)
                self.assertEqual(self.avi().info, {b"ICMT": value.encode()})
                self.assertEqual(self.core(path)["ICMT"], value)

    def test_untouched_items(self):
        """Items which are not modified are kept byte per byte."""
        for value in (b"x\0", b"x\0\0\0", b"x\0y", b"\0", b"", b"caf\xe9"):
            with self.subTest(value):
                self.ok("--IART=c", self.write(make_avi(info=[(b"ICMT", value), (b"IART", b"b")])))
                self.assertEqual(self.avi().info, {b"ICMT": value, b"IART": b"c"})

    def test_locales(self):
        for locale in ("C", "POSIX", "C.UTF-8"):
            path = self.write(make_avi())
            self.ok("--ICMT=\u00e9\u20ac", path, env={"LC_ALL": locale})
            self.assertEqual(self.avi().info, {b"ICMT": "\u00e9\u20ac".encode()})
            self.assertIn("\u00e9\u20ac", self.ok("--out-core", path, env={"LC_ALL": locale}))

    def test_remove_then_set(self):
        """--in-core-remove was silently ignored if there was also a value to set."""
        data = make_avi(info=[(b"ICMT", b"a"), (b"IART", b"b"), (b"IXYZ", b"c")],
                        tdat=[(b"rn_A", b"1".ljust(40, b"\0"))], after_movi=chunk(b"_PMX", XML))
        for args in (["--in-core-remove", "--ICMT=z"], ["--ICMT=z", "--in-core-remove"]):
            self.ok(*args, self.write(data))
            avi = self.avi()
            self.assertEqual((avi.info, avi.tdat, avi.other), ({b"ICMT": b"z"}, {}, {b"_PMX": XML}))
        with open(self.path("c.csv"), "w") as f:
            f.write("FileName,ICMT\r\n%s,z\r\n" % self.path())
        self.write(data)
        self.ok("--in-core-remove", "--in-core=" + self.path("c.csv"))
        self.assertEqual((self.avi().info, self.avi().tdat), ({b"ICMT": b"z"}, {}))
        self.ok("--in-XMP-remove", "--xmp=<new/>", self.write(data))
        self.assertEqual(self.avi().other, {b"_PMX": b"<new/>"})
        self.write(make_avi())
        self.ok("--reject-overwrite", "--in-core-remove", "--in-core=" + self.path("c.csv"))
        self.assertEqual(self.avi().info, {b"ICMT": b"z"})

    def test_case_of_options(self):
        self.ok("--icmt=x", "--RN_a=3", "--XmP=<a/>", self.write(make_avi()))
        avi = self.avi()
        self.assertEqual((avi.info, list(avi.tdat), avi.other), ({b"ICMT": b"x"}, [b"rn_A"], {b"_PMX": b"<a/>"}))

    def test_tdat_duplicated(self):
        rn = (b"rn_A", b"1".ljust(40, b"\0"))
        _, err = self.run_cli("--out-core", self.write(make_avi(tdat=[rn, rn])))
        self.assertIn("2 rn_A chunks", err)

    def test_info_not_in_the_list(self):
        """--xxxx= must work with any INFO item, not only with the ones having a column."""
        path = self.write(make_avi())
        self.assertIn("Is modified", self.ok("-v", "--IDPI=300", path))
        self.assertEqual(self.avi().info, {b"IDPI": b"300"})
        self.ok("--IDPI=", path)
        self.assertEqual(self.avi().info, {})

    def test_icmd(self):
        """Any ICMD value was rejected as containing a carriage return."""
        path = self.write(make_avi())
        self.ok("--ICMD=command", path)
        self.assertEqual(self.avi().info, {b"ICMD": b"command"})
        _, err = self.run_cli("--ICMD=a\nb", path)
        self.assertIn("carriage return", err)
        self.assertEqual(self.avi().info, {b"ICMD": b"command"})

    def test_info_with_unexpected_names(self):
        for name in (b"a\0bc", b"tc_A", b"iXML", b"bext", b"INFO", b"abcd"):
            with self.subTest(name):
                path = self.write(make_avi(info=[(name, b"abc"), (b"ICMT", b"x")]))
                self.ok("--in-core-remove", path)
                self.assertNotIn(b"ICMT", self.avi().info)
                self.assertFrames(self.avi())

    def test_multiline(self):
        path = self.write(make_avi())
        self.ok("--ICMT=a\nb\r\nc", path)
        self.assertEqual(self.avi().info[b"ICMT"], b"a\r\nb\r\nc")
        self.assertEqual(self.core(path)["ICMT"], "a\r\nb\r\nc")

    def test_from_file(self):
        self.write(b"from a file", "v.txt")
        self.ok("--ICMT=file://" + self.path("v.txt"), self.write(make_avi()))
        self.assertEqual(self.avi().info[b"ICMT"], b"from a file")

    def test_from_missing_file(self):
        data = make_avi()
        _, err = self.run_cli("--ICMT=file://" + self.path("none"), self.write(data))
        self.assertIn("does not exist", err)
        self.assertEqual(self.read(), data)

    def test_malformed(self):
        data = make_avi()
        for arg in ("--ISMP=1", "--ISMP=01:02:03:04", "--ISMP=01:02:03.25", "--tc_A=x",
                    "--tc_O=01:02:03:99", "--IDIT=", "--IDIT=Wed", "--IDIT=2011-01-01",
                    "--IDIT=Wed Jan 32 02:03:55 1990", "--IDIT=Wed Jan 02 02:03:55 1990x"):
            with self.subTest(arg):
                _, err = self.run_cli(arg, self.write(data))
                if arg != "--IDIT=":
                    self.assertIn("malformed input", err)
                self.assertEqual(self.read(), data)

    def test_remove_one(self):
        info = [(b"ICMT", b"comment"), (b"ISFT", b"software")]
        for junk in (None, 0, 100):
            for name, value in info:
                with self.subTest(junk=junk, name=name):
                    self.ok("--%s=" % name.decode(), self.write(make_avi(info=info, junk=junk)))
                    avi = self.avi()
                    self.assertEqual(avi.info, {n: v for n, v in info if n != name})
                    self.assertFrames(avi)

    def test_remove_all(self):
        path = self.write(make_avi(info=[(b"ICMT", b"comment")], tdat=[(b"rn_A", b"1" * 40)],
                                   after_movi=chunk(b"_PMX", XML)))
        self.ok("--in-core-remove", path)
        avi = self.avi()
        self.assertEqual((avi.info, avi.tdat, avi.other), ({}, {}, {b"_PMX": XML}))
        self.assertFrames(avi)


class CoreDocuments(Base):
    VALUES = dict(INFO_VALUES, **TDAT_VALUES)

    def filled(self, name="a.avi", **changes):
        values = dict(self.VALUES, **changes)
        path = self.write(make_avi(), name)
        self.ok(*["--%s=%s" % i for i in values.items()], path)
        return path, values

    def test_header(self):
        path = self.write(make_avi())
        header = next(csv.reader(io.StringIO(self.ok("--out-core", path))))
        self.assertEqual(header, ["FileName"] + list(TDAT_VALUES) + list(INFO_VALUES))

    def test_csv_round_trip(self):
        path, values = self.filled(ICMT="a, \"b\"\r\n<c> & 'd'")
        self.ok("--out-core=" + self.path("c.csv"), path)
        self.write(make_avi())
        self.ok("--in-core=" + self.path("c.csv"))
        core = self.core(path)
        self.assertEqual({k: core[k] for k in values}, values)
        self.assertFrames(self.avi())

    def test_values(self):
        """E.g. a value made of quotes was not the same after a CSV round trip."""
        for option, document in (("--out-core=" + self.path("c.csv"), "c.csv"), ("--out-core-xml", None)):
            for value in VALUES:
                with self.subTest(value[:20], option=option[:14]):
                    self.ok(option, self.write(make_avi(info=[(b"ICMT", value.encode()), (b"IART", b"z")])))
                    name = document or [f for f in os.listdir(self.dir) if f.endswith(".xml")][0]
                    self.write(make_avi())
                    self.ok("--in-core=" + self.path(name))
                    self.assertEqual(self.avi().info, {b"ICMT": value.encode(), b"IART": b"z"})

    def test_directory(self):
        """All files of a directory (of the whole disk with "/") were modified."""
        os.makedirs(self.path("d/e"))
        data = make_avi()
        self.write(data, "d/e/1.avi")
        path = self.write(data)
        for name in (self.path("d"), self.path("d") + "/", "d", ".", self.dir):
            csv_text = "FileName,ICMT\n%s,x\n%s,y\n" % (name, path)
            xml_text = ('<?xml version="1.0"?>\n<conformance_point_document>' + "".join(
                '<File name="%s"><Core><ICMT>%s</ICMT></Core></File>' % i for i in ((name, "x"), (path, "y"))) +
                '</conformance_point_document>\n')
            for text in (csv_text, xml_text):
                with self.subTest(text):
                    self.write(data)
                    self.write(text.encode(), "doc")
                    _, err = self.run_cli("--in-core=doc", code=1)
                    self.assertIn("is a directory", err)
                    self.assertEqual(self.read(), data)
                    _, err = self.run_cli("--continue-errors", "--in-core=doc", code=1)
                    self.assertIn("is a directory", err)
                    self.assertEqual(self.avi().info, {b"ICMT": b"y"})
                    self.assertEqual(self.read("d/e/1.avi"), data)
        # Wildcards and directories on the command line are explicit
        self.write(b"FileName,ICMT\nd/e/*.avi,x\n", "doc")
        self.ok("--in-core=doc")
        self.assertEqual(self.avi("d/e/1.avi").info, {b"ICMT": b"x"})
        self.ok("--ICMT=z", self.path("d"))
        self.assertEqual(self.avi("d/e/1.avi").info, {b"ICMT": b"z"})

    def test_xml_white_space(self):
        """A value with only white space was lost, white space around elements is not a value."""
        path = self.path()
        for text, value in (("<ICMT> </ICMT>", b" "), ("<ICMT>&#x20;</ICMT>", b" "), ("<ICMT>\t </ICMT>", b"\t "),
                            ("\n <ICMT>a</ICMT>\n \n", b"a"), ("<ICMT>a<!-- c --> </ICMT>", b"a "),
                            ("<ICMT>a<br/> <br/>b</ICMT>", b"a\r\n \r\nb"), ("<ICMT></ICMT>", None), ("<ICMT/>", None)):
            with self.subTest(text):
                self.write(make_avi(info=[(b"ICMT", b"old")]))
                self.write(('<?xml version="1.0"?>\n<conformance_point_document>\n <File name="%s">\n  <Core>%s</Core>'
                            '\n </File>\n</conformance_point_document>\n' % (path, text)).encode(), "doc.xml")
                self.ok("--in-core=" + self.path("doc.xml"))
                self.assertEqual(self.avi().info.get(b"ICMT"), value)

    def test_xml_truncated(self):
        """Must never crash nor read after the end of the document."""
        data = make_avi()
        path = self.write(data)
        text = ('<?xml version="1.0"?><!-- c --><conformance_point_document><File name="%s"><Core>'
                '<ICMT a="b">\u00e9&amp;\u20ac</ICMT><IART><![CDATA[x]]></IART></Core></File>'
                '</conformance_point_document>' % path).encode("utf-8")
        for size in list(range(0, text.index(b"<Core>"), 7)) + list(range(text.index(b"<Core>"), len(text) - 1)):
            with open(self.path("doc.xml"), "wb") as f:
                f.write(text[:size])
            with self.subTest(size=size):
                self.run_cli("--in-core=" + self.path("doc.xml"))
                self.assertFrames(self.avi(), DEFAULT_FRAMES)

    def test_csv_from_spreadsheet(self):
        """Byte order mark, all line separators, everything quoted or not."""
        for bom in (b"", b"\xef\xbb\xbf"):
            for eol in ("\n", "\r\n", "\r"):
                for quoting in (csv.QUOTE_ALL, csv.QUOTE_MINIMAL):
                    with self.subTest(bom=bom, eol=eol, quoting=quoting):
                        out = io.StringIO(newline="")
                        writer = csv.writer(out, quoting=quoting, lineterminator=eol)
                        writer.writerow(["FileName", "ICMT", "ISFT", "IART"])
                        writer.writerow([self.path(), 'a "b", c', "", "z"])
                        self.write(make_avi(info=[(b"ISFT", b"old")]))
                        self.write(bom + out.getvalue().encode(), "c.csv")
                        self.ok("--in-core=" + self.path("c.csv"))
                        self.assertEqual(self.avi().info, {b"ICMT": b'a "b", c', b"IART": b"z"})

    def test_csv_nochange(self):
        path = self.write(make_avi(info=[(b"ICMT", b"1"), (b"ISFT", b"2")]))
        for eol in ("\n", "\r\n", "\r"):
            with self.subTest(repr(eol)):
                self.write(make_avi(info=[(b"ICMT", b"1"), (b"ISFT", b"2")]))
                self.write(eol.join(["FileName,ICMT,ISFT", path + ",NOCHANGE,3", ""]).encode(), "c.csv")
                self.ok("--in-core=" + self.path("c.csv"))
                self.assertEqual(self.avi().info, {b"ICMT": b"1", b"ISFT": b"3"})

    def test_csv_separators_in_path(self):
        """Only the first separator was converted in a path from another system."""
        os.makedirs(self.path("d/e/f"))
        for name in ("d\\e\\f\\1.avi", "d/e/f/1.avi", "d\\e/f\\1.avi", "d\\e\\f\\*.avi"):
            with self.subTest(name):
                self.write(make_avi(), "d/e/f/1.avi")
                self.write(("FileName,ICMT\n%s,x\n" % name).encode(), "c.csv")
                self.ok("--in-core=c.csv")
                self.assertEqual(self.avi("d/e/f/1.avi").info, {b"ICMT": b"x"})
        self.write(make_avi(info=[(b"ICMT", b"x")]), "d/a\\b.avi")
        self.ok("--out-core=c.csv", "d/a\\b.avi")
        self.ok("--in-core-remove", "d/a\\b.avi")
        self.ok("--in-core=c.csv")
        self.assertEqual(self.avi("d/a\\b.avi").info, {b"ICMT": b"x"})

    def test_csv_unknown_column(self):
        path = self.write(make_avi())
        self.write(("FileName,Description,UMID,INFO,ICMT,\n%s,x,x,x,y,\n" % path).encode(), "c.csv")
        self.ok("--in-core=" + self.path("c.csv"))
        self.assertEqual(self.avi().info, {b"ICMT": b"y"})

    def test_csv_invalid(self):
        for content in (b"", b"x", b"abc\n", b"FileName", b"FileName\n", b"\n", b"<?xml v\n", b"<?xml\n<"):
            with self.subTest(content):
                self.write(content, "c.csv")
                self.run_cli("--in-core=" + self.path("c.csv"))
        self.assertIn("does not exist", self.run_cli("--in-core=" + self.path("none"))[1])

    def test_xml_round_trip(self):
        path, values = self.filled(name="a & 'b'.avi", ICMT="a, \"b\"\r\n<c> &amp; 'd'", ISFT="  x  y ")
        self.ok("--out-core-xml", path)
        root = ET.parse(path + ".Core.xml").getroot()
        self.assertEqual(root.find("File").get("name"), path)
        found = {e.tag: e.text for e in root.find("File/Core")}
        self.assertEqual(found, values)
        self.write(make_avi(), "a & 'b'.avi")
        self.ok("--in-core=" + path + ".Core.xml")
        core = self.core(path)
        self.assertEqual({k: core[k] for k in values}, values)

    def test_xml_empty_elements(self):
        path = self.write(make_avi(info=[(b"ICMT", b"1")]))
        self.write(("<?xml version=\"1.0\"?>\n<conformance_point_document><File/><File name=\"%s\"><Core>"
                    "<ICMT/><ISFT>x</ISFT></Core></File></conformance_point_document>\n" % path).encode(), "c.xml")
        self.ok("--in-core=" + self.path("c.xml"))
        self.assertEqual(self.avi().info, {b"ISFT": b"x"})


class XmlChunks(Base):
    KINDS = (("xmp", b"_PMX", "XMP"), ("axml", b"aXML", "aXML"), ("ixml", b"iXML", "iXML"))

    def test_from_file(self):
        self.write(XML, "x.xml")
        for option, name, _ in self.KINDS:
            with self.subTest(option):
                self.ok("--in-%s=%s" % (option, self.path("x.xml")), self.write(make_avi()))
                avi = self.avi()
                self.assertEqual(avi.other, {name: XML})
                self.assertFrames(avi)

    def test_from_value(self):
        for option, name, _ in self.KINDS:
            with self.subTest(option):
                self.ok("--%s=<a/>" % option, self.write(make_avi()))
                self.assertEqual(self.avi().other, {name: b"<a/>"})

    def test_sidecar_round_trip(self):
        for option, name, ext in self.KINDS:
            with self.subTest(option):
                path = self.write(make_avi(after_movi=chunk(name, XML)))
                self.ok("--out-%s-xml" % option, path)
                self.assertEqual(self.read("a.avi.%s.xml" % ext), XML)
                self.write(make_avi())
                self.ok("--in-%s-xml" % option, path)
                self.assertEqual(self.avi().other, {name: XML})

    def test_remove(self):
        everything = b"".join(chunk(name, XML) for _, name, _ in self.KINDS)
        for option, name, _ in self.KINDS:
            with self.subTest(option):
                self.ok("--in-%s-remove" % option, self.write(make_avi(after_movi=everything)))
                avi = self.avi()
                self.assertEqual(set(avi.other), {n for _, n, _ in self.KINDS} - {name})
                self.assertFrames(avi)

    def test_missing_file(self):
        data = make_avi()
        _, err = self.run_cli("--in-xmp=" + self.path("none"), self.write(data))
        self.assertIn("does not exist", err)
        self.assertEqual(self.read(), data)

    def test_duplicated(self):
        for _, name, label in self.KINDS:
            _, err = self.run_cli("--out-tech", self.write(make_avi(after_movi=chunk(name, XML) * 2)))
            self.assertIn("2 %s chunks" % label, err)


    def test_big(self):
        for size in (65535, 65536, 70001, 3000000):
            for option, name in (("xmp", b"_PMX"), ("axml", b"aXML"), ("ixml", b"iXML")):
                with self.subTest(size=size, option=option):
                    data = b"<a>" + b"z" * size + b"</a>"
                    self.ok("--in-%s=%s" % (option, self.write(data, "x")), self.write(make_avi()))
                    self.assertEqual(self.avi().other, {name: data})
                    self.assertFrames(self.avi())


class Md5(Base):
    def test_rec(self):
        """Frames in rec lists were ignored."""
        path = self.write(make_avi(rec=True))
        self.ok("--md5-embed", path)
        other = self.write(make_avi(), "b.avi")
        self.ok("--md5-embed", other)
        self.assertEqual(self.tech(path)["MD5Stored"], self.tech(other)["MD5Stored"])

    @staticmethod
    def expected(frames=DEFAULT_FRAMES, streams=2):
        out = []
        for stream in range(streams):
            payload = [d for n, d in frames if int(n[:2]) == stream]
            out.append(hashlib.md5(b"".join(payload)).hexdigest() if payload else "")
        return " / ".join(out)

    def test_generate(self):
        data = make_avi()
        self.assertEqual(self.tech("--md5-generate", self.write(data))["MD5Generated"], self.expected())
        self.assertEqual(self.read(), data)

    def test_generate_opendml(self):
        data = make_opendml()
        self.assertEqual(self.tech("--md5-generate", self.write(data))["MD5Generated"],
                         self.expected(Avi(data).frames, 1))

    def test_embed_and_verify(self):
        path = self.write(make_avi())
        self.ok("--md5-embed", path)
        avi = self.avi()
        self.assertFrames(avi)
        self.assertEqual(len(avi.other[b"MD5 "]), 32)
        self.assertEqual(self.tech(path)["MD5Stored"], self.expected())
        out = self.ok("-v", "--md5-verify", path)
        self.assertIn("MD5, verified", out)
        self.assertNotIn("no existing MD5 chunk", out)

    def test_verify_without_md5(self):
        out = self.ok("-v", "--md5-verify", self.write(make_avi()))
        self.assertEqual(out.count("no existing MD5 chunk"), 1)
        self.assertNotIn("MD5, verified", out)

    def test_verify_failure(self):
        path = self.write(make_avi())
        self.ok("--md5-embed", path)
        self.write(self.read().replace(b"video-frame-1", b"video-frame-X"))
        _, err = self.run_cli("--md5-verify", path)
        self.assertIn("MD5, failed verification", err)

    def test_verify_failure_and_modification(self):
        """A corrupted file must not be reported as verified after having been saved."""
        path = self.write(make_avi())
        self.ok("--md5-embed", path)
        self.write(self.read().replace(b"video-frame-1", b"video-frame-X"))
        self.assertIn("failed verification", self.tech("--continue-errors", "--md5-verify", path)["Errors"])
        out, _ = self.run_cli("--continue-errors", "-v", "--md5-verify", "--ICMT=x", path)
        self.assertIn("MD5, failed verification", out)
        self.assertNotIn("MD5, verified", out)

    def test_embed_does_not_overwrite(self):
        path = self.write(make_avi())
        self.ok("--md5-embed", path)
        modified = self.read().replace(b"video-frame-1", b"video-frame-X")
        self.write(modified)
        self.ok("--md5-embed", path)
        self.assertEqual(self.read(), modified)
        self.ok("--md5-embed-overwrite", path)
        self.assertIn("MD5, verified", self.ok("-v", "--md5-verify", path))

    def test_stream_without_data(self):
        """A stream without any frame must not make the verification fail."""
        for stream in (b"00dc", b"01wb"):
            with self.subTest(stream):
                frames = [f for f in DEFAULT_FRAMES if f[0] == stream]
                path = self.write(make_avi(frames=frames))
                self.assertEqual(self.tech("--md5-generate", path)["MD5Generated"], self.expected(frames))
                self.ok("--md5-embed", path)
                self.assertEqual(self.tech(path)["MD5Stored"], self.expected(frames))
                self.assertIn("MD5, verified", self.ok("-v", "--md5-verify", path))


def make_rec(**kwargs):
    return make_avi(rec=True, **kwargs)


class Structure(Base):
    """Audio/video data and indexes must survive any modification."""

    def layouts(self):
        for idx1 in ("relative", "absolute", None):
            for junk in (None, 0, 1, 8, 50, 200, 5000):
                yield "avi idx1=%s junk=%s" % (idx1, junk), make_avi(junk=junk, idx1=idx1)
                yield "odml idx1=%s junk=%s" % (idx1, junk), make_opendml(junk=junk, idx1=idx1)

    def test_layouts(self):
        for name, data in self.layouts():
            for size in (1, 42, 300):
                with self.subTest(name, size=size):
                    before = Avi(data)
                    self.ok("--ICMT=" + "x" * size, "--rn_A=1", self.write(data))
                    after = self.avi()
                    self.assertFrames(after, before.frames)
                    self.assertEqual(after.info, {b"ICMT": b"x" * size})

    def test_rec(self):
        """Files with interleaved frames in rec lists were refused."""
        for idx1 in ("relative", "absolute", None):
            for junk in (None, 200):
                with self.subTest(idx1=idx1, junk=junk):
                    self.ok("--ICMT=" + "x" * 50, "--md5-embed", self.write(make_avi(rec=True, idx1=idx1, junk=junk)))
                    self.assertFrames(self.avi())
                    self.assertEqual(self.avi().info, {b"ICMT": b"x" * 50})

    def test_append(self):
        for make in (make_avi, make_opendml):
            for junk in (None, 50, 500):
                for info in (None, [(b"ICMT", b"old")]):
                    data = make(info=info, junk=junk)
                    path = self.write(data)
                    for args in (["--ICMT=" + "x" * 999], ["--ICMT=y", "--rn_A=5"], ["--IART=z", "--xmp=<a/>"],
                                 ["--in-core-remove"]):
                        with self.subTest(make.__name__, junk=junk, info=info, args=args):
                            self.ok("--append", *args, path)
                            self.assertFrames(self.avi(), Avi(data).frames)
                    self.assertEqual((self.avi().info, self.avi().tdat), ({}, {}))

    def test_several_junk(self):
        for sizes in ((0, 0), (10, 200), (200, 10, 3)):
            for size in (0, 1, 2, 3, 7, 8, 9, 60, 190, 210, 230, 300):
                with self.subTest(sizes=sizes, size=size):
                    junk = b"".join(chunk(b"JUNK", b"\0" * s) for s in sizes)
                    self.ok("--ICMT=" + "x" * size, self.write(make_avi(info=[(b"ICMT", b"o")], before_movi=junk)))
                    self.assertFrames(self.avi())
                    self.assertEqual(self.avi().info, {b"ICMT": b"x" * size} if size else {})

    def test_opendml_with_fields(self):
        data = make_opendml(fields=True)
        self.ok("--ICMT=x", self.write(data))
        self.assertFrames(self.avi(), Avi(data).frames)

    def test_opendml_in_place_filler_before_movi(self):
        """The filler before movi was counted twice, AVIX was then written at the wrong position."""
        path = self.write(make_opendml(junk=60, idx1="absolute"))
        frames = self.avi().frames
        for args in (["--rn_A=vv"], ["--md5-embed"], ["--ICMT=vvvvvvv", "--axml=v"], ["--in-core-remove"]):
            self.ok(*args, path)
            self.assertFrames(self.avi(), frames)
        self.assertEqual((self.avi().info, self.avi().tdat), ({}, {}))

    def test_random_sequences(self):
        """Any sequence of modifications of all kinds of metadata, compared to a model."""
        rnd = random.Random(2)
        kinds = {"xmp": b"_PMX", "axml": b"aXML", "ixml": b"iXML"}
        for turn in range(40):
            extra = rnd.choice([b"", chunk(b"abcd", b"odd"), lst(b"efgh", chunk(b"ijkl", b"mno"))])
            make = rnd.choice([make_avi, make_opendml, make_rec])
            data = make(junk=rnd.choice([None, 0, 5, 60, 900]), idx1=rnd.choice(["relative", "absolute", None]),
                        **{"after_movi" if make == make_opendml or rnd.random() < .5 else "before_movi": extra})
            frames = Avi(data).frames
            path = self.write(data)
            model, history = {}, []
            for _ in range(8):
                kind = rnd.random()
                if kind < .7:
                    args = []
                    for name in ("ICMT", "ISFT", "rn_A", "rn_O", "xmp", "axml", "ixml"):
                        if rnd.random() < .4:
                            model[name] = "v" * rnd.choice([0, 0, 1, 2, 7, 30, 101, 1500])
                            args.append("--%s=%s" % (name, model[name]))
                elif kind < .8:
                    args = ["--in-core-remove"]
                    model.update(dict.fromkeys(("ICMT", "ISFT", "rn_A", "rn_O"), ""))
                elif kind < .9:
                    name = rnd.choice(sorted(kinds))
                    args = ["--in-%s-remove" % name]
                    model[name] = ""
                else:
                    args = ["--md5-embed"]
                    model["md5"] = True
                if rnd.random() < .3:
                    args.append("--append")
                history.append(args)
                with self.subTest(turn=turn, history=history):
                    self.ok(*args, path)
                    avi = self.avi()
                    self.assertFrames(avi, frames)
                    self.assertIn(extra, self.read())
                    self.assertEqual({k.decode(): v.decode() for k, v in avi.info.items()},
                                     {k: model[k] for k in ("ICMT", "ISFT") if model.get(k)})
                    self.assertEqual({k.decode(): v.rstrip(b"\0").decode() for k, v in avi.tdat.items()},
                                     {k: model[k] for k in ("rn_A", "rn_O") if model.get(k)})
                    self.assertEqual({k: avi.other[v].decode() for k, v in kinds.items() if v in avi.other},
                                     {k: model[k] for k in kinds if model.get(k)})
                    self.assertEqual(b"MD5 " in avi.other, "md5" in model)

    def test_opendml_many_parts_absolute_idx1(self):
        for parts in range(1, 9):
            data = make_opendml(parts=parts, idx1="absolute")
            self.ok("--ICMT=x", self.write(data))
            self.assertFrames(self.avi(), Avi(data).frames)

    def test_opendml_shrink(self):
        data = make_opendml(parts=3, after_movi=chunk(b"_PMX", b"<" + b"a" * 99))
        self.ok("--in-xmp-remove", self.write(data))
        self.assertFrames(self.avi(), Avi(data).frames)
        self.assertEqual(self.avi().other, {})

    def test_opendml_empty_ix(self):
        ix = chunk(b"ix00", struct.pack("<HBBI4sQI", 2, 0, 1, 0, b"00dc", 0, 0))
        data = make_avi(before_movi=ix, idx1=None)
        self.ok("--ICMT=x", self.write(data))
        self.assertFrames(self.avi())

    def test_in_place(self):
        """The file is not rewritten when there is enough room in the next JUNK chunk."""
        for old, new in ((5, 6), (6, 5), (6, 7), (7, 6), (5, 7), (10, 1), (1, 60)):
            with self.subTest(old=old, new=new):
                data = make_avi(info=[(b"ICMT", b"o" * old)], junk=1000)
                path = self.write(data)
                inode = os.stat(path).st_ino
                keep = open(path, "rb")
                self.addCleanup(keep.close)
                self.ok("--ICMT=" + "n" * new, path)
                self.assertEqual(self.avi().info, {b"ICMT": b"n" * new})
                self.assertFrames(self.avi())
                self.assertEqual(len(self.read()), len(data))
                self.assertEqual(os.stat(path).st_ino, inode)

    def test_filler_in_info(self):
        for size in (1, 3, 4, 20, 90, 200):
            for name in (b"JUNK", b"PAD "):
                with self.subTest(size=size, name=name):
                    raw = chunk(b"ICMT", b"old") + chunk(name, b"\0" * 100) + chunk(b"ISFT", b"s")
                    self.ok("--ICMT=" + "x" * size, self.write(make_avi(info_raw=raw)))
                    self.assertEqual(self.avi().info, {b"ICMT": b"x" * size, b"ISFT": b"s"})
                    self.assertFrames(self.avi())

    def test_missing_padding(self):
        raw = chunk(b"ISFT", b"odd", pad=False) + chunk(b"ICMT", b"even")
        data = make_avi(info_raw=raw)
        path = self.write(data)
        self.assertIn("padding", self.run_cli("--ICMT=x", path)[1])
        self.assertEqual(self.read(), data)
        self.ok("--accept-nopadding", "--ICMT=x", path)
        self.assertEqual(self.avi().info, {b"ISFT": b"odd", b"ICMT": b"x"})
        self.assertFrames(self.avi())

    def test_random_modifications(self):
        rnd = random.Random(1)
        names = ["ICMT", "ISFT", "IART", "IMIT"]
        for turn in range(40):
            info = [(n.encode(), b"i" * rnd.randint(1, 30)) for n in names if rnd.random() < .5]
            junk = rnd.choice([None, 0, 7, 30, 100, 1000])
            idx1 = rnd.choice(["relative", "absolute", None])
            make = rnd.choice([make_avi, make_opendml, make_rec])
            data = make(info=info or None, junk=junk, idx1=idx1,
                        after_movi=chunk(b"abcd", b"unknown"))
            frames = Avi(data).frames
            path = self.write(data)
            model = {n.decode(): v.decode() for n, v in info}
            history = []
            for _ in range(5):
                args = []
                for name in names:
                    if rnd.random() < .5:
                        model[name] = rnd.choice("abc") * rnd.choice([0, 1, 2, 5, 20, 200])
                        args.append("--%s=%s" % (name, model[name]))
                rn = str(rnd.randint(0, 9999)) if rnd.random() < .5 else ""
                args.append("--rn_O=" + rn)
                xmp = "<%s/>" % ("x" * rnd.randint(1, 99))
                args.append("--xmp=" + xmp)
                history.append(args)
                with self.subTest(turn=turn, junk=junk, idx1=idx1, make=make.__name__, info=info, history=history):
                    self.ok(*args, path)
                    avi = self.avi()
                    self.assertFrames(avi, frames)
                    self.assertEqual({k.decode(): v.decode() for k, v in avi.info.items()},
                                     {k: v for k, v in model.items() if v})
                    self.assertEqual(avi.tdat.get(b"rn_O", b"").rstrip(b"\0").decode(), rn)
                    self.assertEqual(avi.other, {b"abcd": b"unknown", b"_PMX": xmp.encode()})


class Robustness(Base):
    def test_write_error(self):
        """If the new file can not be written (e.g. disk full), the original must be kept."""
        frames = [(b"00dc", b"x" * 100000)] * 5
        data = make_avi(frames=frames)
        limit = 200000

        def limit_size():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

        _, err = self.run_cli("--ICMT=x", self.write(data), preexec_fn=limit_size)
        self.assertNotEqual(err.strip(), "")
        self.assertEqual(self.read(), data)
        self.assertEqual(os.listdir(self.dir), ["a.avi"])

    def test_data_after_the_end(self):
        """Either refused without modification, or kept."""
        for tail in (b"\0", b"\0" * 100, b"garbage", b"ID3" + b"x" * 200, b"\0" * 8, chunk(b"abcd", b"1234")):
            with self.subTest(tail[:10]):
                data = make_avi() + tail
                _, err = self.run_cli("--ICMT=x", self.write(data))
                if err.strip():
                    self.assertEqual(self.read(), data)
                else:
                    self.assertTrue(self.read().endswith(tail))
                    self.assertEqual(Avi(self.read()[:-len(tail)]).info, {b"ICMT": b"x"})

    def test_no_hdrl(self):
        self.run_cli("--out-tech", self.write(make_avi(with_hdrl=False, idx1=None, frames=[])))

    def test_short_headers(self):
        for name in (b"avih", b"strh", b"strf"):
            hdrl = b"".join(chunk(n, b"" if n == name else b"vids".ljust(56, b"\0"))
                            for n in (b"avih", b"strh", b"strf"))
            data = lst(b"AVI ", lst(b"hdrl", hdrl) + lst(b"movi", chunk(b"00dc", b"abcd")), b"RIFF")
            with self.subTest(name):
                self.run_cli("--out-tech", "--md5-generate", self.write(data))

    def test_frame_of_unknown_stream(self):
        for name in (b"02dc", b"03dc", b"99wb", b"ABdc", b"  dc"):
            with self.subTest(name):
                data = make_avi(frames=[(name, b"abcd")])
                _, err = self.run_cli("--md5-generate", self.write(data))
                self.assertIn("invalid AVI", err)

    def test_list_without_type(self):
        for size in range(4):
            with self.subTest(size):
                data = make_avi(before_movi=b"LIST" + struct.pack("<I", size) + b"\0" * 8)
                _, err = self.run_cli("--out-tech", self.write(data))
                self.assertIn("invalid AVI", err)

    def test_index_with_huge_count(self):
        indx = chunk(b"indx", struct.pack("<HBBI4s12x", 4, 0, 0, 0x10000000, b"00dc"))
        ix = chunk(b"ix00", struct.pack("<HBBI4sQI", 2, 0, 1, 0x20000000, b"00dc", 0, 0))
        strl = lst(b"strl", chunk(b"strh", b"vids".ljust(56, b"\0")) + chunk(b"strf", b"\0" * 40) + indx)
        for data in (lst(b"AVI ", lst(b"hdrl", chunk(b"avih", b"\0" * 56) + strl)
                         + lst(b"movi", chunk(b"00dc", b"abcd")), b"RIFF"),
                     make_avi(before_movi=ix)):
            _, err = self.run_cli("--ICMT=x", self.write(data))
            self.assertIn("form is not supported", err)
            self.assertEqual(self.read(), data)

    def test_truncated(self):
        for data in (make_avi(info=[(b"ICMT", b"x")], junk=20), make_opendml()):
            for size in range(0, len(data), 13):
                with self.subTest(size=size):
                    _, err = self.run_cli("--ICMT=y", self.write(data[:size]))
                    self.assertNotEqual(err.strip(), "")
                    self.assertEqual(self.read(), data[:size])

    def test_corrupted(self):
        rnd = random.Random(2)
        sources = [make_avi(info=[(b"ICMT", b"x")], tdat=[(b"tc_A", b"01:02:03:04".ljust(18, b"\0"))], junk=20),
                   make_opendml(info=[(b"ICMT", b"x")])]
        for turn in range(150):
            data = bytearray(rnd.choice(sources))
            for _ in range(rnd.randint(1, 4)):
                data[rnd.randrange(min(len(data), 700))] = rnd.choice([0, 1, 4, 0x7F, 0xFF, rnd.randrange(256)])
            with self.subTest(turn=turn):
                self.run_cli("--out-tech", "--out-core", "--md5-generate", "--ICMT=abc", self.write(bytes(data)))


if __name__ == "__main__":
    unittest.main()
