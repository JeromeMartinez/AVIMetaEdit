#!/usr/bin/env python3
"""Non-regression tests for the avimetaedit command line.

Usage: test_avimetaedit.py [unittest options]
The tested binary is $AVIMETAEDIT, by default ../avimetaedit relative to this script.

AVI files are generated on the fly, and results are checked with a RIFF parser
which is independent from the one of avimetaedit. Only the Python standard
library is needed.
"""

import csv
import hashlib
import io
import os
import re
import resource
import shutil
import signal
import struct
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

BINARY = os.path.abspath(os.environ.get("AVIMETAEDIT") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "avimetaedit"))
FILLERS = (b"JUNK",)


# ---------------------------------------------------------------------------
# AVI generation

def chunk(name, data, pad=True):
    return name + struct.pack("<I", len(data)) + data + (b"\0" if pad and len(data) % 2 else b"")


def riff_list(name, data, kind=b"LIST"):
    return kind + struct.pack("<I", 4 + len(data)) + name + data


def info(**tags):
    return riff_list(b"INFO", b"".join(chunk(k.encode(), v) for k, v in tags.items()))


def avih(frames=3):
    return chunk(b"avih", struct.pack("<14I", 40000, 0, 0, 0x10, frames, 0, 2, 0, 320, 240, 0, 0, 0, 0))


def strl_video(extra=b"", height=240):
    strh = struct.pack("<4s4sIIIIIIIIII4H", b"vids", b"MJPG", 0, 0, 0, 1, 25, 0, 3, 0, 0, 0, 0, 0, 320, 240)
    strf = struct.pack("<IiiHH4sIIIII", 40, 320, height, 1, 24, b"MJPG", 1000, 0, 0, 0, 0)
    return riff_list(b"strl", chunk(b"strh", strh) + chunk(b"strf", strf) + extra)


def strl_audio(extra=b""):
    strh = struct.pack("<4s4sIIIIIIIIII4H", b"auds", b"\0" * 4, 0, 0, 0, 1, 48000, 0, 3, 0, 0, 0, 0, 0, 0, 0)
    strf = struct.pack("<HHIIHH", 1, 2, 48000, 192000, 4, 16)
    return riff_list(b"strl", chunk(b"strh", strh) + chunk(b"strf", strf) + extra)


FRAMES = [(b"00dc", b"video-0-odd"), (b"01wb", b"audio-00"),
          (b"00dc", b"video-1-even"), (b"01wb", b"audio-01"),
          (b"00dc", b"video-2-another"), (b"01wb", b"audio-0002")]


def make_avi(before=b"", after=b"", frames=FRAMES, idx1="relative", hdrl=None, between=b"", trailer=b""):
    """before: chunks between hdrl and movi, between: between movi and idx1, after: after idx1"""
    if hdrl is None:
        hdrl = avih() + strl_video() + strl_audio()
    head = riff_list(b"hdrl", hdrl) + before
    movi_pos = 12 + len(head)
    data, index, pos = b"", b"", movi_pos + 12
    for name, payload in frames:
        offset = pos + len(data)
        if idx1 == "relative":
            offset -= movi_pos + 8
        index += name + struct.pack("<III", 0x10, offset, len(payload))
        data += chunk(name, payload)
    body = head + riff_list(b"movi", data) + between
    if idx1:
        body += chunk(b"idx1", index)
    return riff_list(b"AVI ", body + after, b"RIFF") + trailer


def make_opendml(before=b"", after=b"", fields=False, ix_outside=False):
    """2 RIFF chunks, 1 video stream, super index in hdrl and 1 standard index per RIFF chunk"""
    longs = 3 if fields else 2

    def segment(movi_pos, payloads):
        frames, entries, positions = b"", b"", []
        base = movi_pos + 8
        for payload in payloads:
            pos = movi_pos + 12 + len(frames)
            positions.append((pos, len(payload)))
            entries += struct.pack("<II", pos + 8 - base, len(payload))
            if fields:
                entries += struct.pack("<I", 4)
            frames += chunk(b"00dc", payload)
        ix = chunk(b"ix00", struct.pack("<HBBI4sQI", longs, 1 if fields else 0, 1, len(payloads), b"00dc", base, 0) + entries)
        if ix_outside:
            return riff_list(b"movi", frames), ix, positions, movi_pos + 12 + len(frames)
        return riff_list(b"movi", frames + ix), b"", positions, movi_pos + 12 + len(frames)

    def build(offsets):
        indx = struct.pack("<HBBI4sIII", 4, 1 if fields else 0, 0, 2, b"00dc", 0, 0, 0)
        for offset in offsets:
            indx += struct.pack("<QII", offset, 0, 2)
        hdrl = riff_list(b"hdrl", avih(2) + strl_video(chunk(b"indx", indx))
                         + riff_list(b"odml", chunk(b"dmlh", struct.pack("<I", 4) + b"\0" * 244)))
        head = hdrl + before
        movi, ix, positions, ix0 = segment(12 + len(head), [b"frame-0", b"frame--1"])
        index = b"".join(b"00dc" + struct.pack("<III", 0x10, pos, size) for pos, size in positions)
        first = riff_list(b"AVI ", head + movi + ix + chunk(b"idx1", index) + after, b"RIFF")
        movi, ix, positions, ix1 = segment(len(first) + 12, [b"frame---2", b"frame----3"])
        return first + riff_list(b"AVIX", movi + ix, b"RIFF"), (ix0, ix1)

    return build(build((0, 0))[1])[0]


# ---------------------------------------------------------------------------
# AVI verification

class Node(object):
    def __init__(self, name, pos, header, data, subs):
        self.name, self.pos, self.header, self.data, self.subs = name, pos, header, data, subs

    def all(self, name):
        found = []
        for sub in self.subs:
            if sub.name == name:
                found.append(sub)
            found += sub.all(name)
        return found


def parse(data, begin=0, end=None):
    """Strict parser, raises ValueError if something is not coherent"""
    end = len(data) if end is None else end
    nodes, pos = [], begin
    while pos < end:
        if pos + 8 > end:
            raise ValueError("garbage at %d" % pos)
        name, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        if pos + 8 + size > end:
            raise ValueError("%r at %d is truncated" % (name, pos))
        if name in (b"RIFF", b"LIST"):
            nodes.append(Node(data[pos + 8:pos + 12], pos, 12, data[pos + 12:pos + 8 + size],
                              parse(data, pos + 12, pos + 8 + size).subs))
        else:
            if not re.match(br"^[\x20-\x7E]{4}$", name):
                raise ValueError("bad name %r at %d" % (name, pos))
            nodes.append(Node(name, pos, 8, data[pos + 8:pos + 8 + size], []))
        pos += 8 + size
        if size % 2:
            if pos >= end or data[pos:pos + 1] != b"\0":
                raise ValueError("%r is not padded" % name)
            pos += 1
    return Node(b"", begin, 0, data[begin:end], nodes)


def check_indexes(data):
    """Each index entry must reference an existing chunk"""
    root = parse(data)
    movi = root.all(b"movi")[0]
    for idx1 in root.all(b"idx1"):
        entries = [struct.unpack("<4sIII", idx1.data[i:i + 16]) for i in range(0, len(idx1.data), 16)]
        base = 0 if entries[0][2] == movi.pos + 12 else movi.pos + 8
        for name, _, offset, size in entries:
            if data[base + offset:base + offset + 8] != name + struct.pack("<I", size):
                raise ValueError("idx1 is not coherent")
    for indx in root.all(b"indx"):
        fields = indx.data[2] & 1
        for i in range(struct.unpack("<I", indx.data[4:8])[0]):
            pos = struct.unpack("<Q", indx.data[24 + i * 16:32 + i * 16])[0]
            if data[pos:pos + 4] != b"ix00":
                raise ValueError("indx is not coherent")
            ix = data[pos + 8:]
            base = struct.unpack("<Q", ix[12:20])[0]
            step = 12 if fields else 8
            for j in range(struct.unpack("<I", ix[4:8])[0]):
                offset, size = struct.unpack("<II", ix[24 + j * step:32 + j * step])
                if data[base + offset - 8:base + offset] != b"00dc" + struct.pack("<I", size):
                    raise ValueError("ix is not coherent")
    return root


def payloads(root):
    return [(n.name, n.data) for m in root.all(b"movi") for n in m.subs if n.name[2:] in (b"dc", b"wb")]


# ---------------------------------------------------------------------------
# Tests

class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="avimetaedit")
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

    def run_cli(self, *args, **kwargs):
        env = dict(os.environ, HOME=self.dir)
        env.update(kwargs.pop("env", {}))
        env = dict((k, v) for k, v in env.items() if v is not None)
        p = subprocess.Popen([BINARY] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, **kwargs)
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, "exit code %d\n%s" % (p.returncode, err.decode("utf-8", "replace")))
        return out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    def edit(self, *args, **kwargs):
        """Edit a.avi, expecting no error and a coherent output with untouched audio/video"""
        before = payloads(parse(self.read()))
        _, err = self.run_cli(*(list(args) + [self.path()]), **kwargs)
        self.assertEqual(err.strip(), "")
        root = check_indexes(self.read())
        self.assertEqual(payloads(root), before)
        self.assertEqual(os.path.exists(self.path("a.avi.tmp")), False)
        return root

    def table(self, option, *args):
        out, err = self.run_cli(option, *(list(args) or [self.path()]))
        self.assertEqual(err.strip(), "")
        return list(csv.DictReader(io.StringIO(out, newline="")))

    def core(self, *args):
        return self.table("--out-core", *args)[0]

    def tech(self, *args):
        return self.table("--out-tech", *args)[0]

    def tags(self, root):
        return dict((n.name, n.data) for i in root.all(b"INFO") for n in i.subs if n.name not in FILLERS)


class Reading(Base):
    def test_help_and_version(self):
        self.assertIn("--out-core", self.run_cli("--help")[0])
        self.assertIn("AVI MetaEdit", self.run_cli("--version")[0])
        self.assertIn("Usage", self.run_cli()[0])

    def test_no_home(self):
        self.assertIn("AVI MetaEdit", self.run_cli("--version", env={"HOME": None})[0])

    def test_technical(self):
        self.write(make_avi())
        tech = self.tech()
        for key, value in (("Format", "AVI"), ("Duration", "00:00:00.120"), ("Vid CodecID", "MJPG"), ("Vid FrameRate", "25.000"),
                           ("Vid Width", "320"), ("Vid Height", "240"), ("Vid BitDepth", "8"), ("Aud Channels", "2"),
                           ("Aud SampleRate", "48000"), ("Aud BitDepth", "16"), ("Aud BitRate", "1536000"), ("Errors", "")):
            self.assertEqual(tech[key], value, key)

    def test_technical_top_down_video(self):
        self.write(make_avi(hdrl=avih() + strl_video(height=-240) + strl_audio()))
        self.assertEqual(self.tech()["Vid Height"], "240")

    def test_technical_opendml(self):
        self.write(make_opendml())
        tech = self.tech()
        self.assertEqual((tech["Format"], tech["Duration"]), ("AVI (OpenDML)", "00:00:00.160"))

    def test_technical_long_duration(self):
        self.write(make_avi(hdrl=avih(25 * 3600 * 1000) + strl_video() + strl_audio()))
        self.assertEqual(self.tech()["Duration"], "1000:00:00.000")

    def test_core(self):
        self.write(make_avi(before=info(ISFT=b"Lavf", INAM=b'A "title", really')))
        core = self.core()
        self.assertEqual((core["ISFT"], core["INAM"], core["IARL"]), ("Lavf", 'A "title", really', ""))

    def test_core_header_has_no_trailing_comma(self):
        self.write(make_avi())
        self.run_cli("--out-core=" + self.path("core.csv"), self.path())
        self.assertEqual(self.read("core.csv").splitlines()[0][-5:], b",IMIT")

    def test_out_files(self):
        self.write(make_avi(before=info(ISFT=b"Lavf")))
        self.run_cli("--out-core=" + self.path("core.csv"), "--out-tech=" + self.path("tech.csv"), self.path())
        self.assertIn(b"Lavf", self.read("core.csv"))
        self.assertIn(b"MJPG", self.read("tech.csv"))

    def test_trace(self):
        self.write(make_avi())
        self.assertIn("idx1", self.run_cli("--trace", self.path())[0])

    def test_reading_does_not_modify(self):
        data = make_avi(before=info(ISFT=b"Lavf"))
        self.write(data)
        self.run_cli("--out-core", "--out-tech", "--md5-generate", self.path())
        self.assertEqual(self.read(), data)

    def test_trailing_null_bytes(self):
        for size in (16, 17):
            self.write(make_avi(trailer=b"\0" * size))
            self.assertEqual(self.tech()["Errors"], "", size)
            for value in ("new", "longer", "a"):
                self.run_cli("--ISFT=" + value, self.path())
                data = self.read()
                self.assertEqual(data[-size:], b"\0" * size)
                self.assertEqual(self.tags(check_indexes(data[:-size])), {b"ISFT": value.encode()})


class Malformed(Base):
    """Must be rejected with a message, without any crash and without touching the file"""

    def check(self, data, message=""):
        self.write(data)
        _, err = self.run_cli("--ISFT=new", "--md5-generate", self.path())
        self.assertIn(message, err)
        self.assertNotEqual(err.strip(), "")
        self.assertEqual(self.read(), data)

    def test_missing(self):
        self.assertIn("does not exist", self.run_cli(self.path("none.avi"))[1])

    def test_empty(self):
        self.check(b"")

    def test_not_avi(self):
        self.check(riff_list(b"WAVE", chunk(b"fmt ", b"\0" * 16), b"RIFF"), "no AVI header")

    def test_truncated(self):
        data = make_avi()
        for size in range(0, len(data), 7):
            self.check(data[:size])

    def test_no_avih(self):
        self.check(make_avi(hdrl=strl_video() + strl_audio()))

    def test_no_hdrl(self):
        self.check(riff_list(b"AVI ", riff_list(b"movi", b""), b"RIFF"))

    def test_list_smaller_than_its_name(self):
        self.check(make_avi(before=b"LIST\x02\0\0\0INFO"))

    def test_stream_not_in_header(self):
        self.check(make_avi(frames=FRAMES + [(b"02wb", b"audio")]))

    def test_indx_entry_count_overflow(self):
        indx = struct.pack("<HBBI4sIII", 4, 0, 0, 0x10000001, b"00dc", 0, 0, 0) + b"\0" * 16
        self.check(make_avi(hdrl=avih() + strl_video(chunk(b"indx", indx)) + strl_audio()), "not supported")

    def test_ix_entry_count_overflow(self):
        ix = struct.pack("<HBBI4sQI", 2, 0, 1, 0x20000001, b"00dc", 0, 0) + b"\0" * 8
        self.check(make_avi(after=chunk(b"ix00", ix)), "not supported")

    def test_no_padding(self):
        data = make_avi(before=riff_list(b"INFO", chunk(b"INAM", b"odd", False) + chunk(b"IART", b"me")))
        self.check(data, "padding")

    def test_no_padding_accepted(self):
        self.write(make_avi(before=riff_list(b"INFO", chunk(b"INAM", b"odd", False) + chunk(b"IART", b"me") + chunk(b"ICMT", b"abc", False) + chunk(b"ISBJ", b"x"))))
        self.run_cli("--accept-nopadding", "--ISFT=new", self.path())
        self.assertEqual(self.tags(check_indexes(self.read())),
                         {b"INAM": b"odd", b"IART": b"me", b"ICMT": b"abc", b"ISBJ": b"x", b"ISFT": b"new"})

    def test_continue_errors(self):
        self.write(make_avi()[:-10], "a.avi")
        self.write(make_avi(), "b.avi")
        _, err = self.run_cli("--continue-errors", "--ISFT=new", self.path("a.avi"), self.path("b.avi"))
        self.assertIn("a.avi: invalid AVI (truncated)", err)
        self.assertEqual(self.tags(check_indexes(self.read("b.avi"))), {b"ISFT": b"new"})


LAYOUTS = {
    "no_info": lambda idx: make_avi(idx1=idx),
    "no_index": lambda idx: make_avi(idx1=None),
    "junk": lambda idx: make_avi(before=chunk(b"JUNK", b"\0" * 1000), idx1=idx),
    "small_junk": lambda idx: make_avi(before=chunk(b"JUNK", b"\0" * 20), idx1=idx),
    "info_junk": lambda idx: make_avi(before=info(ISFT=b"Lavf") + chunk(b"JUNK", b"\0" * 1000), idx1=idx),
    "info": lambda idx: make_avi(before=info(ISFT=b"Lavf57"), idx1=idx),
    "info_odd": lambda idx: make_avi(before=info(ISFT=b"Lavf5") + chunk(b"JUNK", b"\0" * 100), idx1=idx),
    "info_long": lambda idx: make_avi(before=info(ISFT=b"L" * 101, INAM=b"name"), idx1=idx),
    "info_after": lambda idx: make_avi(after=info(ISFT=b"Lavf"), idx1=idx),
    "info_between": lambda idx: make_avi(between=info(ISFT=b"Lavf"), idx1=idx),
    "opendml": lambda idx: make_opendml(),
    "opendml_info": lambda idx: make_opendml(before=info(ISFT=b"L" * 101)),
    "opendml_info_after": lambda idx: make_opendml(after=info(ISFT=b"L" * 101)),
    "opendml_ix_outside": lambda idx: make_opendml(before=info(ISFT=b"L" * 101), ix_outside=True),
    "opendml_junk": lambda idx: make_opendml(before=info(ISFT=b"L") + chunk(b"JUNK", b"\0" * 100)),
    "opendml_empty_ix": lambda idx: make_opendml(before=info(ISFT=b"L" * 101), after=chunk(b"ix00", struct.pack("<HBBI4sQI", 2, 0, 1, 0, b"00dc", 0, 0))),
    "opendml_fields": lambda idx: make_opendml(fields=True),
}


class Info(Base):
    def test_all_layouts_and_sizes(self):
        for name in sorted(LAYOUTS):
            for idx in ("relative", "absolute"):
                for size in (0, 1, 4, 5, 6, 7, 19, 20, 60, 93, 100, 987, 70001):
                    data = LAYOUTS[name](idx)
                    self.write(data)
                    root = self.edit("--ISFT=" + "x" * size)
                    expected = self.tags(parse(data))
                    expected.pop(b"ISFT", None)
                    if size:
                        expected[b"ISFT"] = b"x" * size
                    self.assertEqual(self.tags(root), expected, (name, idx, size))

    def test_successive_edits(self):
        self.write(make_opendml())
        for size in (3, 300, 0, 65000, 70000, 5, 0, 1):
            root = self.edit("--INAM=" + "n" * size, "--ISFT=" + "s" * (size // 2))
            self.assertEqual(self.tags(root).get(b"INAM", b""), b"n" * size)
            self.assertEqual(self.tags(root).get(b"ISFT", b""), b"s" * (size // 2))

    def test_edit_in_place_uses_padded_sizes(self):
        """There is enough filler, file size must not change whatever is the parity"""
        for old in range(1, 9):
            for new in range(1, 9):
                data = make_avi(before=info(ISFT=b"o" * old) + chunk(b"JUNK", b"\0" * 1000))
                self.write(data)
                self.edit("--ISFT=" + "n" * new)
                self.assertEqual(len(self.read()), len(data), (old, new))

    def test_replace_only_tag(self):
        self.write(make_avi(before=info(IARL=b"somewhere")))
        self.assertEqual(self.tags(self.edit("--IARL=", "--ISFT=new")), {b"ISFT": b"new"})

    def test_remove(self):
        self.write(make_avi(before=info(ISFT=b"Lavf", INAM=b"n") + riff_list(b"Tdat", chunk(b"rn_A", b"1".ljust(40, b"\0")))))
        root = self.edit("--in-core-remove")
        self.assertEqual((root.all(b"INFO"), root.all(b"Tdat")), ([], []))

    def test_junk_inside_info(self):
        """Such chunk moves when the previous one is resized"""
        for size in (0, 2, 5, 100, 900):
            junk = riff_list(b"INFO", chunk(b"ISFT", b"s" * 50) + chunk(b"INAM", b"name") + chunk(b"JUNK", b"\0" * 30) + chunk(b"IART", b"me"))
            self.write(make_avi(before=junk + chunk(b"JUNK", b"\0" * 1000)))
            expected = {b"INAM": b"name", b"IART": b"me"}
            if size:
                expected[b"ISFT"] = b"x" * size
            self.assertEqual(self.tags(self.edit("--ISFT=" + "x" * size)), expected)

    def test_unlisted_tag(self):
        self.write(make_avi())
        self.assertEqual(self.tags(self.edit("--IDPI=300")), {b"IDPI": b"300"})
        self.assertEqual(self.tags(self.edit("--IDPI=600", "--ISFT=a")), {b"IDPI": b"600", b"ISFT": b"a"})
        self.assertEqual(self.tags(self.edit("--IDPI=")), {b"ISFT": b"a"})

    def test_unsupported_fields(self):
        data = make_avi()
        for field in ("Description", "Originator", "TimeReference", "UMID", "History"):
            self.write(data)
            _, err = self.run_cli("--%s=value" % field, self.path())
            self.assertIn("not supported", err, field)
            self.assertEqual(self.read(), data)

    def test_validity(self):
        self.write(make_avi())
        for field, bad, good in (("IDIT", "2010-01-01", "Fri Jan 01 12:34:56 2010"), ("ISMP", "01:02:03:04", "01:02:03.04"),
                                 ("tc_A", "01:02:03:25", "01:02:03;24"), ("tc_O", "1:2:3", "01:02:03:04"), ("ISMP", "01:02:03.25", "junk 01:02:03.24")):
            data = self.read()
            self.assertIn("malformed input", self.run_cli("--%s=%s" % (field, bad), self.path())[1])
            self.assertEqual(self.read(), data)
            self.edit("--%s=%s" % (field, good))
            self.assertEqual(self.core()[field], good)
        self.assertEqual(self.tags(parse(self.read()))[b"IDIT"], b"Fri Jan 01 12:34:56 2010\n\0")

    def test_simulate(self):
        data = make_avi()
        self.write(data)
        self.assertIn("would be modified", self.run_cli("--simulate", "-v", "--ISFT=new", self.path())[0])
        self.assertEqual(self.read(), data)

    def test_reject_overwrite(self):
        data = make_avi(before=info(ISFT=b"Lavf"))
        self.write(data)
        self.assertIn("not authorized", self.run_cli("--reject-overwrite", "--ISFT=new", self.path())[1])
        self.assertEqual(self.read(), data)
        self.assertEqual(self.tags(self.edit("--reject-overwrite", "--INAM=new")), {b"ISFT": b"Lavf", b"INAM": b"new"})


class Tdat(Base):
    def test_set(self):
        self.write(make_avi())
        root = self.edit("--tc_A=01:02:03:04", "--tc_O=01:02:03;05", "--rn_A=123", "--rn_O=456")
        self.assertEqual(root.all(b"tc_A")[0].data, b"01:02:03:04".ljust(18, b"\0"))
        self.assertEqual(root.all(b"rn_O")[0].data, b"456".ljust(40, b"\0"))
        core = self.core()
        self.assertEqual([core[k] for k in ("tc_A", "tc_O", "rn_A", "rn_O")], ["01:02:03:04", "01:02:03;05", "123", "456"])

    def test_with_ixml(self):
        self.write(make_avi())
        self.edit("--ixml=<ixml/>", "--tc_A=01:02:03:04", "--tc_O=01:02:03:04", "--rn_A=1", "--rn_O=2")
        self.assertEqual(self.core()["rn_O"], "2")

    def test_duplicate(self):
        for name in (b"tc_A", b"tc_O", b"rn_A", b"rn_O"):
            self.write(make_avi(after=riff_list(b"Tdat", chunk(name, b"1\0") * 2)))
            self.assertIn("2 %s chunks" % name.decode(), self.run_cli(self.path())[1])


class Xml(Base):
    def test_chunks(self):
        for option, name in (("XMP", b"_PMX"), ("aXML", b"aXML"), ("iXML", b"iXML")):
            for layout in ("junk", "info_after", "opendml_info"):
                self.write(LAYOUTS[layout]("absolute"))
                self.write(b"<x>1</x>", "in.xml")
                root = self.edit("--in-%s=%s" % (option, self.path("in.xml")))
                self.assertEqual(root.all(name)[0].data, b"<x>1</x>")
                self.edit("--out-%s-xml" % option)
                exported = "a.avi.%s.xml" % option
                self.assertEqual(self.read(exported), b"<x>1</x>")
                self.write(b"<x>longer</x>", exported)
                self.assertEqual(self.edit("--in-%s-xml" % option).all(name)[0].data, b"<x>longer</x>")
                self.assertEqual(self.edit("--in-%s-remove" % option).all(name), [])

    def test_missing_input(self):
        self.write(make_avi())
        self.assertIn("File does not exist", self.run_cli("--in-xmp=" + self.path("none.xml"), self.path())[1])


VALUES = {"INAM": 'a, "b" & <c> \'d\'; e', "ICMT": "line 1\r\nline 2\r\n\r\nline  4", "ISFT": "&amp; &#x41;", "IART": "J\u00e9r\u00f4me", "tc_A": "01:02:03;04"}


class CoreDocuments(Base):
    def setUp(self):
        Base.setUp(self)
        self.write(make_avi())
        self.edit(*["--%s=%s" % item for item in VALUES.items()])

    def check(self):
        core = self.core()
        for field, value in VALUES.items():
            self.assertEqual(core[field], value, field)

    def test_direct(self):
        self.check()

    def test_csv(self):
        self.run_cli("--out-core=" + self.path("core.csv"), self.path())
        self.write(make_avi(before=info(IARL=b"to be removed")))
        self.run_cli("--in-core=" + self.path("core.csv"))
        self.check()
        self.assertEqual(self.core()["IARL"], "")

    def test_csv_with_trailing_comma(self):
        """Header from previous versions"""
        self.write(("FileName,ISFT,\n%s,new\n" % self.path()).encode(), "core.csv")
        self.assertEqual(self.run_cli("--in-core=" + self.path("core.csv"))[1].strip(), "")
        self.assertEqual(self.core()["ISFT"], "new")

    def test_csv_nochange(self):
        self.write(("FileName,ISFT,IARL\n%s,NOCHANGE,new\n" % self.path()).encode(), "core.csv")
        self.run_cli("--in-core=" + self.path("core.csv"))
        self.assertEqual((self.core()["ISFT"], self.core()["IARL"]), (VALUES["ISFT"], "new"))

    def test_xml(self):
        self.run_cli("--out-core-xml", self.path())
        core = ET.fromstring(self.read("a.avi.Core.xml")).find("File").find("Core")
        self.assertEqual(dict((e.tag, e.text) for e in core), VALUES)
        self.write(make_avi())
        self.assertEqual(self.run_cli("--in-core=" + self.path("a.avi.Core.xml"))[1].strip(), "")
        self.check()

    def test_xml_file_name(self):
        name = "a & 'b'.avi"
        self.write(self.read(), name)
        self.run_cli("--out-core-xml", self.path(name))
        self.assertEqual(ET.fromstring(self.read(name + ".Core.xml")).find("File").get("name"), self.path(name))

    def import_xml(self, content):
        self.write(("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<conformance_point_document>\n %s\n</conformance_point_document>\n" % content).encode(), "in.xml")
        return self.run_cli("--in-core=" + self.path("in.xml"), self.path())[1]

    def test_xml_br(self):
        """Line separator from previous versions"""
        self.import_xml("<File name=\"%s\">\n<Core>\n<ICMT>one\r<br />two</ICMT>\n</Core></File>" % self.path())
        self.assertEqual(self.core()["ICMT"], "one\r\ntwo")

    def test_xml_empty_element(self):
        self.import_xml("<File name=\"%s\"><Core><ISFT></ISFT><IARL>new</IARL></Core></File>" % self.path())
        self.assertEqual((self.core()["ISFT"], self.core()["IARL"]), ("", "new"))

    def test_xml_without_file_name(self):
        self.import_xml("<File><Core><ISFT>a</ISFT></Core></File><File name=\"%s\"><Core><IARL>new</IARL></Core></File>" % self.path())
        self.assertEqual(self.core()["IARL"], "new")

    def test_bad_document(self):
        self.write(b"something\n", "bad.csv")
        self.assertIn("not a valid file", self.run_cli("--in-core=" + self.path("bad.csv"))[1])


class Md5(Base):
    def expected(self, frames=FRAMES):
        """Value is 0 if there is no data for a stream"""
        streams = [[d for n, d in frames if n == name] for name in (b"00dc", b"01wb")]
        return " / ".join(hashlib.md5(b"".join(s)).hexdigest() if s else "0" * 32 for s in streams)

    def test_generate(self):
        self.write(make_avi())
        self.assertEqual(self.tech("--md5-generate", self.path())["MD5Generated"], self.expected())

    def test_embed_and_verify(self):
        for layout in ("junk", "info", "no_info"):
            self.write(LAYOUTS[layout]("absolute"))
            self.edit("--md5-embed")
            self.assertEqual(self.tech()["MD5Stored"], self.expected())
            out, err = self.run_cli("--md5-verify", "-v", self.path())
            self.assertIn("MD5, verified", out)
            self.assertNotIn("no existing MD5 chunk", out)

    def test_embedded_values_are_in_the_same_run_report(self):
        self.write(make_avi())
        tech = self.tech("--md5-embed", self.path())
        self.assertEqual((tech["MD5Stored"], tech["MD5Generated"]), (self.expected(), self.expected()))

    def test_stream_without_data(self):
        for name in (b"00dc", b"01wb"):
            frames = [f for f in FRAMES if f[0] == name]
            self.write(make_avi(frames=frames))
            self.edit("--md5-embed")
            tech = self.tech("--md5-verify", self.path())
            self.assertEqual(tech["Errors"], "")
            self.assertEqual(tech["MD5Generated"], self.expected(frames))

    def test_verify_without_stored(self):
        self.write(make_avi())
        self.assertIn("no existing MD5 chunk", self.run_cli("--md5-verify", "-v", self.path())[0])

    def corrupt(self):
        self.write(make_avi())
        self.edit("--md5-embed")
        self.write(self.read().replace(b"video-1", b"video-X"))

    def test_verify_failure(self):
        self.corrupt()
        self.assertIn("MD5, failed verification", self.run_cli("--md5-verify", self.path())[1])

    def test_verify_failure_is_not_hidden_by_an_edit(self):
        self.corrupt()
        out, _ = self.run_cli("--md5-verify", "--continue-errors", "-v", "--ISFT=new", self.path())
        self.assertIn("MD5, failed verification", out)
        self.assertNotIn("MD5, verified", out)

    def test_embed_does_not_overwrite(self):
        self.corrupt()
        data = self.read()
        self.run_cli("--md5-embed", self.path())
        self.assertEqual(self.read(), data)
        self.edit("--md5-embed-overwrite")
        self.assertIn("MD5, verified", self.run_cli("--md5-verify", "-v", self.path())[0])


class WriteErrors(Base):
    def test_disk_full(self):
        """Original file must be kept if the temporary file can not be fully written"""
        frames = [(b"00dc", b"v" * 10000)] * 30
        data = make_avi(frames=frames)
        self.write(data)

        def limit():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (100000, 100000))
        _, err = self.run_cli("--ISFT=new", self.path(), preexec_fn=limit)
        self.assertEqual(self.read() == data, True, "file is modified")
        self.assertNotEqual(err.strip(), "")
        self.assertEqual(os.path.exists(self.path("a.avi.tmp")), False)


if __name__ == "__main__":
    unittest.main()
