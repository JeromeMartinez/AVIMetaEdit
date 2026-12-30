"""Minimal AVI writer and strict AVI reader, independent from the AVI MetaEdit code."""

import struct


class AviError(Exception):
    pass


def chunk(name, data, pad=True):
    out = name + struct.pack("<I", len(data)) + data
    if len(data) % 2 and pad:
        out += b"\0"
    return out


def lst(name, data, kind=b"LIST"):
    return kind + struct.pack("<I", len(data) + 4) + name + data


DEFAULT_FRAMES = [
    (b"00dc", b"video-frame-0"),
    (b"01wb", b"audio-block-0!"),
    (b"00dc", b"video-frame-1..."),
    (b"01wb", b"audio-block-1"),
    (b"00dc", b"v2"),
]


def strh(kind, scale, rate):
    return chunk(b"strh", kind + b"\0" * 16 + struct.pack("<II", scale, rate) + b"\0" * 28)


def strf_video(width=320, height=240, bits=24, codec=b"MJPG"):
    return chunk(b"strf", struct.pack("<IIIHH4sI", 40, width, height, 1, bits, codec,
                                      width * height * 3) + b"\0" * 16)


def strf_audio():
    return chunk(b"strf", struct.pack("<HHIIHHH", 1, 2, 48000, 192000, 4, 16, 0))


def movi_data(frames):
    data = b""
    offsets = []
    for name, payload in frames:
        offsets.append(len(data))
        data += chunk(name, payload)
    return data, offsets


def movi_data_rec(frames, per_rec=2):
    """Frames interleaved in "rec " lists. Return (data, index entries)."""
    data = b""
    entries = []
    for i in range(0, len(frames), per_rec):
        inner, offsets = movi_data(frames[i:i + per_rec])
        entries.append((b"rec ", 0x01, len(data), len(inner) + 4))
        entries += [(name, 0x10, len(data) + 12 + off, len(payload))
                    for (name, payload), off in zip(frames[i:i + per_rec], offsets)]
        data += lst(b"rec ", inner)
    return data, entries


def make_avi(info=None, info_raw=None, tdat=None, before_movi=b"", after_movi=b"",
             junk=None, idx1="relative", frames=None, with_hdrl=True, streams=2, rec=False):
    """Standard AVI. info/tdat: list of (name, bytes); junk: size of the JUNK before movi."""
    frames = DEFAULT_FRAMES if frames is None else frames
    hdrl = chunk(b"avih", struct.pack("<IIIII", 40000, 0, 0, 0x10, 25) + b"\0" * 36)
    hdrl += lst(b"strl", strh(b"vids", 1, 25) + strf_video())
    for _ in range(streams - 1):
        hdrl += lst(b"strl", strh(b"auds", 1, 48000) + strf_audio())
    body = lst(b"hdrl", hdrl) if with_hdrl else b""
    if info is not None:
        body += lst(b"INFO", b"".join(chunk(n, v) for n, v in info))
    if info_raw is not None:
        body += lst(b"INFO", info_raw)
    if tdat is not None:
        body += lst(b"Tdat", b"".join(chunk(n, v) for n, v in tdat))
    body += before_movi
    if junk is not None:
        body += chunk(b"JUNK", b"\0" * junk)
    if rec:
        data, entries = movi_data_rec(frames)
    else:
        data, offsets = movi_data(frames)
        entries = [(name, 0x10, off, len(payload)) for (name, payload), off in zip(frames, offsets)]
    movi_pos = 12 + len(body)
    body += lst(b"movi", data)
    if idx1:
        base = 4 if idx1 == "relative" else movi_pos + 12
        body += chunk(b"idx1", b"".join(
            struct.pack("<4sIII", name, flags, base + off, size) for name, flags, off, size in entries))
    body += after_movi
    return lst(b"AVI ", body, b"RIFF")


def make_opendml(parts=2, frames_per_part=3, junk=None, idx1="relative", fields=False,
                 info=None, after_movi=b""):
    """OpenDML AVI, video only, with one ix00 per RIFF block and an indx super index."""
    parts_frames = [[(b"00db", (b"p%d-frame-%d" % (p, f)) * (f + 1))
                     for f in range(frames_per_part)] for p in range(parts)]
    if fields: # Second field offsets are stored in the index
        parts_frames = [[(n, d + d) for n, d in part] for part in parts_frames]

    def build(ix_positions, movi_positions):
        indx = struct.pack("<HBBI4s12x", 4, 1 if fields else 0, 0, parts, b"00db")
        for pos in ix_positions:
            indx += struct.pack("<QII", pos, 0, frames_per_part)
        hdrl = chunk(b"avih", struct.pack("<IIIII", 40000, 0, 0, 0x10, frames_per_part) + b"\0" * 36)
        hdrl += lst(b"strl", strh(b"vids", 1, 25) + strf_video() + chunk(b"indx", indx))
        hdrl += lst(b"odml", chunk(b"dmlh", struct.pack("<I", parts * frames_per_part) + b"\0" * 244))
        out = b""
        new_ix, new_movi = [], []
        for p, frames in enumerate(parts_frames):
            body = b""
            if p == 0:
                body += lst(b"hdrl", hdrl)
                if info is not None:
                    body += lst(b"INFO", b"".join(chunk(n, v) for n, v in info))
                if junk is not None:
                    body += chunk(b"JUNK", b"\0" * junk)
            data, offsets = movi_data(frames)
            movi_pos = len(out) + 12 + len(body)
            new_movi.append(movi_pos)
            new_ix.append(movi_pos + 12 + len(data))
            ix = struct.pack("<HBBI4sQI", 3 if fields else 2, 1 if fields else 0, 1,
                             len(frames), b"00db", movi_positions[p], 0)
            for (name, payload), off in zip(frames, offsets):
                ix += struct.pack("<II", 12 + off + 8, len(payload))
                if fields:
                    ix += struct.pack("<I", 12 + off + 8 + len(payload) // 2)
            body += lst(b"movi", data + chunk(b"ix00", ix))
            if p == 0:
                if idx1:
                    base = 4 if idx1 == "relative" else movi_pos + 12
                    body += chunk(b"idx1", b"".join(
                        struct.pack("<4sIII", n, 0x10, base + off, len(d))
                        for (n, d), off in zip(frames, offsets)))
                body += after_movi
            out += lst(b"AVI " if p == 0 else b"AVIX", body, b"RIFF")
        return out, new_ix, new_movi

    _, ix, movi = build([0] * parts, [0] * parts)
    return build(ix, movi)[0]


FILLERS = (b"JUNK", b"junk", b"PAD ")


class Avi:
    """Strict reader: raises AviError if sizes, padding or indexes are not coherent."""

    def __init__(self, data):
        self.data = data
        self.info = {}
        self.tdat = {}
        self.other = {}
        self.order = []
        self.frames = []
        self.frames_pos = []
        self.movi_pos = []
        self.ix_pos = {}
        self.indx = []
        self.idx1 = None
        self._parse(0, len(data), ())
        self._check_indexes()

    def _parse(self, pos, end, path):
        while pos < end:
            if pos + 8 > end:
                raise AviError("%d stray bytes at %d in %r" % (end - pos, pos, path))
            name, size = struct.unpack_from("<4sI", self.data, pos)
            start, stop = pos + 8, pos + 8 + size
            if stop > end:
                raise AviError("%r at %d is truncated (%r)" % (name, pos, path))
            if name in (b"RIFF", b"LIST"):
                name = self.data[start:start + 4]
                self._add(name, path, pos, None)
                if name == b"movi":
                    self.movi_pos.append(pos)
                self._parse(start + 4, stop, path + (name,))
            else:
                self._add(name, path, pos, self.data[start:stop])
            if size % 2:
                if stop >= len(self.data) or self.data[stop] != 0:
                    raise AviError("%r at %d is not padded" % (name, pos))
                stop += 1
            pos = stop
        if pos != end:
            raise AviError("content of %r does not end at its limit" % (path,))

    def _add(self, name, path, pos, payload):
        if len(path) == 1 and path[0] == b"AVI ":
            self.order.append(name)
        if payload is None or name in FILLERS:
            return
        if path[-1:] == (b"movi",) or path[-2:] == (b"movi", b"rec "):
            if name[:2] == b"ix" or name[2:] == b"ix":
                self.ix_pos[pos] = payload
            else:
                self.frames.append((name, payload))
                self.frames_pos.append(pos)
        elif path[-1:] == (b"INFO",):
            self._once(self.info, name, payload)
        elif path[-1:] == (b"Tdat",):
            self._once(self.tdat, name, payload)
        elif name == b"indx":
            self.indx.append(payload)
        elif name == b"idx1":
            self.idx1 = payload
        elif len(path) == 1:
            self._once(self.other, name, payload)

    @staticmethod
    def _once(where, name, payload):
        if name in where:
            raise AviError("%r is duplicated" % name)
        where[name] = payload

    def _check_indexes(self):
        by_pos = dict(zip(self.frames_pos, self.frames))
        if self.idx1:
            entries = [e for e in struct.iter_unpack("<4sIII", self.idx1) if e[0] != b"rec "]
            first = entries[0][2]
            base = 0 if first == self.frames_pos[0] else self.movi_pos[0] + 8
            for name, _, off, size in struct.iter_unpack("<4sIII", self.idx1):
                if name == b"rec " and (self.data[base + off:base + off + 4] != b"LIST"
                                        or self.data[base + off + 8:base + off + 12] != b"rec "):
                    raise AviError("idx1 does not match the rec lists")
            for name, _, off, size in entries:
                frame = by_pos.get(base + off)
                if frame is None or frame[0] != name or len(frame[1]) != size:
                    raise AviError("idx1 does not match the frames")
        for indx in self.indx:
            count = struct.unpack_from("<I", indx, 4)[0]
            for i in range(count):
                off = struct.unpack_from("<Q", indx, 24 + 16 * i)[0]
                if off not in self.ix_pos:
                    raise AviError("indx does not match the ix chunks")
        for ix in self.ix_pos.values():
            longs, _, _, count, name, base = struct.unpack_from("<HBBI4sQ", ix)
            for i in range(count):
                off, size = struct.unpack_from("<II", ix, 24 + longs * 4 * i)
                frame = by_pos.get(base + off - 8)
                if frame is None or frame[0] != name or len(frame[1]) != size:
                    raise AviError("ix does not match the frames")
