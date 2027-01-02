"""Preview-bound transfer onto a fresh private movie. One local mdat and one AVC video.
Copy source tracks and metadata. Replace video access units, sample description and indexes.
Unknown semantics remain holds even after a byte match. Never authorize retirement.
"""
from bisect import bisect_right
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import shutil
from struct import pack, unpack_from
from tempfile import TemporaryDirectory
from time import monotonic

import mcp_fs_policy as fs
from . import movies
from .boundary import local_path

MAX_SAMPLES = 450000
MAX_BYTES = 8 << 30
CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}


def check(ok, why):
    if not ok:
        raise movies.MovieError(why)


def num(data, pos=0):
    return unpack_from(">I", data, pos)[0]


def box(name, body):
    return pack(">I4s", len(body) + 8, name) + body


def parse(data, *, quicktime=False):
    pos = 0
    result = []
    while pos < len(data):
        if quicktime and len(data)-pos == 4 and data[pos:] == bytes(4):
            break
        length = num(data, pos)
        check(8 <= length <= len(data)-pos and len(result) < 4096, "invalid_child")
        result.append((data[pos+4:pos+8], data[pos+8:pos+length]))
        pos += length
    return result


def only(entries, key):
    values = [b for k, b in entries if k == key]
    check(len(values) == 1, "missing_or_repeated_box")
    return values[0]


def child(entries, key):
    return parse(only(entries, key))


def table(entries, name, fmt):
    data = only(entries, name)
    width = 4 * len(fmt) + 4 * fmt.count("Q")
    check(len(data) >= 8 and num(data, 4) <= MAX_SAMPLES
          and len(data) == 8 + width * num(data, 4), "table_length")
    return [unpack_from(">" + fmt, data, p) for p in range(8, len(data), width)]


def make_table(name, fmt, rows, flags=0):
    return box(name, pack(">II", flags, len(rows)) + b"".join(pack(">" + fmt, *r) for r in rows))


def offsets(entries):
    names = [k for k, _ in entries if k in (b"stco", b"co64")]
    check(len(names) == 1, "chunk_offsets")
    return [v for v, in table(entries, names[0], "I" if names[0] == b"stco" else "Q")]


def expand(entries, name, fmt, count):
    values = []
    for n, value in table(entries, name, fmt):
        check(0 < n <= count - len(values), "invalid_run")
        values.extend([value]*n)
    check(len(values) == count, "short_run")
    return values


def chunks(entries, start, stop):
    sizes = only(entries, b"stsz")
    default, count = unpack_from(">II", sizes, 4)
    check(0 < count <= MAX_SAMPLES and len(sizes) == (12 if default else 12+4*count), "sample_count")
    lengths = [default]*count if default else list(unpack_from(">"+"I"*count, sizes, 12))
    check(0 < min(lengths) and max(lengths) <= 64 << 20, "sample_size")
    off = offsets(entries)
    info = table(entries, b"stsc", "III")
    check(info and info[0][0] == 1, "first_chunk")
    result = []
    pos = 0
    for (first, n, index), (end, _, _) in zip(info, info[1:]+[(len(off)+1, 0, 0)]):
        check(index == 1 and n and first < end <= len(off)+1, "chunk_description")
        for i in range(first-1, end-1):
            check(pos+n <= count, "chunk_length")
            length = sum(lengths[pos:pos+n])
            check(start <= off[i] and off[i]+length <= stop, "chunk_bounds")
            result.append((off[i], length, pos, n))
            pos += n
    check(pos == count, "sample_total")
    return result, lengths


def sample_description(entries):
    stsd = only(entries, b"stsd")
    check(num(stsd, 4) == 1, "sample_descriptions")
    desc = parse(stsd[8:])
    check(len(desc) == 1 and len(desc[0][1]) >= 78, "sample_description")
    return desc[0]


def video_table(moov):
    videos = []
    for key, track in moov:
        if key != b"trak":
            continue
        media = child(parse(track), b"mdia")
        if only(media, b"hdlr")[8:12] == b"vide":
            videos.append(child(child(media, b"minf"), b"stbl"))
    check(len(videos) == 1, "video_tracks")
    return videos[0]


class Movie:
    def __init__(self, file, deadline):
        self.file = file
        self.length = file.seek(0, 2)
        check(0 < self.length <= MAX_BYTES, "size")
        self.blocks, self.coverage = movies.headers(file, self.length, deadline)
        self.top = []
        pos = 0
        spans = []
        while pos < self.length:
            key, head, end = movies.header(file, pos, self.length)
            if key == b"mdat":
                spans.append((pos+len(head), end))
                self.top.append((key, b""))
            else:
                check(len(head) == 8 and num(head) == end-pos, "top_header")
                self.top.append((key, file.read(end-pos-len(head))))
            pos = end
        check(len(spans) == 1 and self.top[0][0] == b"ftyp", "movie_layout")
        self.start, self.stop = spans[0]
        self.moov = child(self.top, b"moov")
        self.video = video_table(self.moov)
        self.chunks, self.sizes = chunks(self.video, self.start, self.stop)
        self.codec, self.desc = sample_description(self.video)
        self.qt = only(self.top,b"ftyp")[:4] == b"qt  "
        self.signed_legacy = False
        self.digest = movies.hash_source(file, self.length, deadline)
        self.headers = sha256(b"".join(raw for _, _, raw in self.blocks)).hexdigest()

    def metadata(self):
        # Opaque metadata, track header times, edit lists and nonvideo sample tables.
        evidence = []
        def walk(nodes, parent=b"", video=False):
            for key, body in nodes:
                if key in CONTAINERS:
                    children = parse(body)
                    flag = video
                    if key == b"trak":
                        flag = only(child(children, b"mdia"), b"hdlr")[8:12] == b"vide"
                    walk(children, key, flag)
                elif key in (b"mdat", b"ftyp", b"stco", b"co64"):
                    continue
                elif parent == b"stbl" and video and key in (
                        b"stsd", b"stsz", b"ctts", b"stss", b"sdtp", b"stps", b"cslg"):
                    continue
                elif parent == b"mdia" and key == b"hdlr":
                    evidence.append(("handler", sha256(handler(body, self.qt)).hexdigest()))
                else:
                    evidence.append((key.hex(), sha256(body).hexdigest()))
        walk(self.top)
        return evidence

    def context(self):
        """Fingerprint ordered descriptive blocks, track clocks and raw language fields."""
        groups = {"descriptive": [], "track": [], "language": [], "private": [], "display": [],
                  "vendor": [], "handler": [], "other_tracks": []}
        def record(group, key, data):
            groups[group].append((key.hex(),sha256(data).hexdigest()))
        def visit(nodes):
            for key, data in nodes:
                if key in CONTAINERS:
                    visit(parse(data))
                elif key in (b"udta", b"meta"):
                    record("descriptive",key,data)
                elif key in (b"tkhd", b"mvhd", b"mdhd", b"edts", b"tref"):
                    record("track",key,data)
                    if key == b"mdhd":
                        pos = 32 if data[0] == 1 else 20
                        check(len(data) >= pos+2, "short_language")
                        record("language",key,data[pos:pos+2])
                elif key == b"elng":
                    record("language",key,data)
                elif key == b"uuid":
                    record("private",key,data)
        visit(self.top)
        for key, data in self.moov:
            if key != b"trak":
                continue
            media = child(parse(data),b"mdia")
            name = only(media,b"hdlr")
            kind = name[8:12]
            record("handler",kind,handler(name,self.qt))
            samples = child(child(media,b"minf"),b"stbl")
            table_data = only(samples,b"stsd")
            if kind != b"vide":
                record("other_tracks",kind,table_data)
            if kind in (b"vide", b"soun"):
                entries = parse(table_data[8:])
                check(len(entries)==num(table_data,4)>0,"vendor_entries")
                for _,entry in entries:
                    check(len(entry)>=16,"vendor_entry")
                    record("vendor",kind,entry[12:16])
        for k, data in parse(self.desc[78:],quicktime=True):
            if k not in (b"avcC", b"hvcC", b"btrt", b"esds"):
                record("display",k,data)
        return {k:dict(count=len(v),digest=sha256(json.dumps(v).encode()).hexdigest()) for k,v in groups.items()}


def handler(data, qt):
    # QuickTime handler names use a one-byte length. ISO MP4 reads a C string.
    name = data[24:]
    if qt and name and name[0]+1 == len(name):
        check(b"\0" not in name[1:], "handler_name")
        name[1:].decode("utf-8", errors="strict")
        return data[:24]+name[1:]+b"\0"
    return data


def description(a, b):
    check(a.codec == b"avc1" and b.codec == b"hvc1", "codec")
    check(a.desc[24:28] == b.desc[24:28], "dimensions")
    # Keep source color, pixel aspect, aperture and display information.
    src = parse(a.desc[78:], quicktime=True)
    enc = parse(b.desc[78:])
    only(src, b"avcC")
    hvcc = only(enc, b"hvcC")
    result = b.desc[:12] + a.desc[12:16] + b.desc[16:78] + box(b"hvcC", hvcc)
    for key, data in src:
        if key not in (b"avcC", b"btrt", b"esds"):
            result += box(key, data)
    return box(b"stsd", pack(">II", 0, 1)+box(b"hvc1", result))


def presentation(a):
    count = len(a.sizes)
    delta = expand(a.video, b"stts", "II", count)
    ctts = [v for k,v in a.video if k == b"ctts"]
    shifts = [0]*count
    if ctts:
        check(ctts[0][0] in (0, 1), "composition_version")
        shifts = expand(a.video, b"ctts", "Ii" if ctts[0][0] else "II", count)
    dts = []
    stamp = 0
    for d in delta:
        dts.append(stamp)
        stamp += d
    if ctts and ctts[0][0] == 0 and max(shifts) >= (1 << 31):
        # Some QuickTime writers pair signed v0 offsets with a composition shift box.
        # Accept only a perfect permutation of the complete decode-time grid.
        check(a.qt and any(k == b"cslg" for k, _ in a.video), "ambiguous_ctts")
        shifts = expand(a.video, b"ctts", "Ii", count)
        check(sorted(t+s for t,s in zip(dts, shifts)) == dts, "ambiguous_ctts")
        a.signed_legacy = True
    pts = [t+s for t,s in zip(dts, shifts)]
    check(len(set(pts)) == count, "duplicate_pts")
    return dts, pts


def survey(source):
    check(not fs.selection_options()["allow_hydration"], "hydration_disabled")
    path = local_path(source, max_bytes=MAX_BYTES)[1]
    check(path.suffix.lower() in (".mov", ".mp4"), "suffix")
    with path.open("rb") as f:
        a = Movie(f, monotonic()+900)
        dts, pts = presentation(a)
        tracks = []
        for k, t in a.moov:
            if k != b"trak":
                continue
            track = parse(t)
            media = child(track,b"mdia")
            handler = only(media,b"hdlr")
            name = handler[24:]
            edits = []
            if any(tag == b"edts" for tag,_ in track):
                rows = child(track,b"edts")
                if any(tag == b"elst" for tag,_ in rows):
                    data = only(rows,b"elst")
                    if data[0] == 0:
                        edits = table(rows,b"elst","IiI")[:8]
            tracks.append(dict(kind=handler[8:12].hex(), pascal=bool(name and name[0]+1==len(name)),
                               length=len(name), edit=edits))
        return dict(status="ok", source_sha256=a.digest, qt=only(a.top,b"ftyp")[:4]==b"qt  ",
                    tracks=tracks, count=len(dts), codec=a.codec.hex(), chunks=len(a.chunks),
                    tables=[key.hex() for key,_ in a.video][:64],
                    extensions=[key.hex() for key,_ in parse(a.desc[78:],quicktime=True)][:32],
                    stts=table(a.video,b"stts","II")[:6],
                    sync=table(a.video,b"stss","I")[:10] if any(k==b"stss" for k,_ in a.video) else [],
                    start=pts[:8], tail=pts[-8:], offsets=sorted(set(p-d for p,d in zip(sorted(pts),dts)))[:6])


def timing(a, b):
    dts, old = presentation(a)
    _, new = presentation(b)
    check(len(old) == len(new) and new == sorted(new), "encoder_reordered_or_lost_samples")
    offsets = [t-d for t,d in zip(sorted(old), dts)]
    if not any(offsets):
        return b""
    signed = min(offsets) < 0
    runs = []
    for v in offsets:
        if runs and runs[-1][1] == v:
            runs[-1][0] += 1
        else:
            runs.append([1,v])
    return make_table(b"ctts", "Ii" if signed else "II", runs, (1 << 24) if signed else 0)


def unregistered(body):
    """Only AVC SEI units containing whole, size-checked type 5 messages."""
    data = body.replace(b"\0\0\3", b"\0\0")
    pos = messages = 0
    while pos < len(data) and data[pos] == 5:
        pos += 1
        n = 0
        while pos < len(data):
            v = data[pos]
            n += v
            pos += 1
            if v != 255:
                break
        if n < 16 or n > len(data)-pos:
            return False
        pos += n
        messages += 1
    return messages > 0 and data[pos:] == b"\x80"


def prefixes(a, b, deadline):
    """Carry user data to the corresponding displayed picture. Refuse ambiguous streams."""
    src = only(parse(a.desc[78:], quicktime=True), b"avcC")
    enc = only(parse(b.desc[78:]), b"hvcC")
    check(len(src) >= 5 and len(enc) >= 23 and enc[21] & 3 == 3, "nal_config")
    width = (src[4] & 3)+1
    pts = presentation(a)[1]
    ranks = {stamp:i for i,stamp in enumerate(sorted(pts))}
    extra = {}
    budget = 16 << 20
    for start, _, first, count in a.chunks:
        movies.check_time(deadline)
        for index in range(first, first+count):
            end = start+a.sizes[index]
            cursor = start
            leading = bytearray()
            units = 0
            while cursor < end:
                units += 1
                check(units <= 4096, "nal_limit")
                a.file.seek(cursor)
                head = a.file.read(width+1)
                check(len(head) == width+1, "short_nal")
                size = int.from_bytes(head[:width], "big")
                cursor += width+size
                check(size and cursor <= end, "nal_length")
                kind = head[-1] & 31
                if kind in (1,5):
                    break
                if kind == 6:
                    check(size <= (1 << 20) and size+5 <= budget, "sei_budget")
                    body = a.file.read(size-1)
                    if unregistered(body):
                        leading.extend(pack(">I", size+1)+b"\x4e\x01"+body)
                        budget -= size+5
            if leading:
                extra[ranks[pts[index]]] = bytes(leading)
            start = end
    return extra


def layout(a, b, extra):
    check(len(b.sizes) == len(a.sizes), "frame_count")
    check(all(b.chunks[i][0]+b.chunks[i][1] == b.chunks[i+1][0] for i in range(len(b.chunks)-1)),
          "interleaved_staging")
    check(len([k for k,_ in b.moov if k == b"trak"]) == 1, "staged_tracks")
    lengths = [n + len(extra.get(i,b"")) for i,n in enumerate(b.sizes)]
    sizes = pack(">III", 0, 0, len(lengths)) + pack(">"+"I"*len(lengths), *lengths)
    replace = {b"stsz":box(b"stsz",sizes), b"stsd":description(a,b),
               b"stss":b"", b"ctts":b"", b"sdtp":b"", b"stps":b"", b"cslg":b""}
    replace[b"stsz"] += timing(a,b)
    if any(k == b"stss" for k,_ in b.video):
        replace[b"stsz"] += box(b"stss",only(b.video,b"stss"))
    changes = []
    shifts = [0]
    ends = []
    cursor = b.chunks[0][0]
    for offset, old, first, count in a.chunks:
        check(not ends or offset >= ends[-1], "chunk_order")
        size = sum(lengths[first:first+count])
        changes.append((offset, old, cursor, first, count, size))
        cursor += sum(b.sizes[first:first+count])
        ends.append(offset+old)
        shifts.append(shifts[-1]+size-old)
    def rebuild(nodes, shift, video=False, parent=None):
        result = bytearray()
        for key, body in nodes:
            if key in CONTAINERS:
                children = parse(body)
                flag = video
                if key == b"trak":
                    flag = only(child(children,b"mdia"), b"hdlr")[8:12] == b"vide"
                result.extend(box(key, rebuild(children,shift,flag,key)))
            elif parent == b"mdia" and key == b"hdlr":
                result.extend(box(key, handler(body,a.qt)))
            elif key in (b"stco", b"co64"):
                values = []
                for offset in offsets(nodes):
                    check(a.start <= offset < a.stop, "external_reference")
                    i = bisect_right(ends,offset)
                    check(i == len(changes) or offset <= changes[i][0], "overlapping_chunks")
                    values.append((offset+shifts[i]+shift,))
                result.extend(make_table(key,"I" if key == b"stco" else "Q",values))
            elif video and key in replace:
                result.extend(replace[key])
            else:
                result.extend(box(key,body))
        return bytes(result)
    def frame(shift):
        before = bytearray()
        after = bytearray()
        current = before
        for key, body in a.top:
            if key == b"mdat":
                size = a.stop-a.start+shifts[-1]+8
                current.extend(pack(">I4s",size,b"mdat") if size < 2**32 else pack(">I4sQ",1,b"mdat",size+8))
                current = after
            elif key == b"moov":
                current.extend(box(key,rebuild(a.moov,shift)))
            elif key == b"ftyp":
                current.extend(box(key,b"isom\0\0\2\0isomiso2hvc1mp41"))
            else:
                current.extend(box(key,body))
        return before,after
    pre,post = frame(0)
    shift = len(pre)-a.start
    if shift:
        pre,post = frame(shift)
    return pre,post,changes,lengths


def copy_range(src, out, offset, size, deadline):
    src.seek(offset)
    while size:
        movies.check_time(deadline)
        block = src.read(min(size, 1 << 20))
        check(block, "short_payload")
        out.write(block)
        size -= len(block)


def transfer(source, staged, destination, preview, token):
    check(not fs.selection_options()["allow_hydration"], "hydration_disabled")
    deadline = monotonic()+1200
    paths = [local_path(v, max_bytes=MAX_BYTES)[1] for v in (source,staged)]
    dest = local_path(destination,output=True)[1]
    check(paths[0].suffix.lower() in (".mov",".mp4") and paths[1].suffix.lower() == dest.suffix.lower() == ".mp4",
          "suffix")
    with ExitStack() as stack:
        stamps = [movies.stamp(p.stat()) for p in paths]
        a,b = [Movie(stack.enter_context(p.open("rb")),deadline) for p in paths]
        extra = prefixes(a, b, deadline)
        pre,post,changes,lengths = layout(a,b,extra)
        length = len(pre)+len(post)+a.stop-a.start+sum(n-old for _,old,_,_,_,n in changes)
        check(0 < length <= MAX_BYTES, "output_limit")
        evidence = dict(version=3, source_sha256=a.digest, staged_sha256=b.digest, header_sha256=a.headers,
                        signed_legacy_ctts=a.signed_legacy,
                        context=a.context(),
                        supplemental_samples=len(extra), supplemental_bytes=sum(map(len,extra.values())),
                        retained_header_digest=sha256(json.dumps(a.metadata()).encode()).hexdigest(),
                        source_bytes=a.length, output_bytes=length, samples=len(a.sizes),
                        issues=a.coverage["issues"], timed=a.coverage["timed_metadata"],
                        private_boxes=[dict(level=level, identifier=body[:16].hex(),sha256=sha256(body).hexdigest())
                                       for level,entries in [("root",a.top)]+[("trak",parse(v)) for k,v in a.moov if k==b"trak"]
                                       for key,body in entries if key==b"uuid"][:32])
        key = sha256(json.dumps([evidence,list(map(str,paths)),str(dest)],sort_keys=True).encode()).hexdigest()
        check(stamps == [movies.stamp(p.stat()) for p in paths], "source_changed")
        if preview:
            return dict(status="preview",preview_token=key,**evidence)
        check(key == token, "preview_mismatch")
        check(shutil.disk_usage(dest.parent).free > length+(512 << 20), "space")
        with TemporaryDirectory(dir=dest.parent) as temp:
            stage = Path(temp)/"movie.mp4"
            with stage.open("xb") as out:
                out.write(pre)
                pos = a.start
                for offset,old,location,first,count,n in changes:
                    copy_range(a.file,out,pos,offset-pos,deadline)
                    if extra:
                        for i in range(first,first+count):
                            out.write(extra.get(i,b""))
                            copy_range(b.file,out,location,b.sizes[i],deadline)
                            location += b.sizes[i]
                    else:
                        copy_range(b.file,out,location,n,deadline)
                    pos = offset+old
                copy_range(a.file,out,pos,a.stop-pos,deadline)
                out.write(post)
            with stage.open("rb") as f:
                final = Movie(f,deadline)
                check(final.codec == b"hvc1" and final.length == length and final.sizes == lengths
                      and a.metadata() == final.metadata() and a.context() == final.context()
                      and sorted(presentation(a)[1]) == presentation(final)[1],
                      "readback")
            check(stamps == [movies.stamp(p.stat()) for p in paths], "source_changed")
            check(a.digest == movies.hash_source(a.file,a.length,deadline)
                  and b.digest == movies.hash_source(b.file,b.length,deadline), "source_changed")
            fs.publish(stage,dest)
        return dict(status="ok",preview_token=key,**evidence,sha256=final.digest,
                    verified_context=final.context(),
                    header_payloads_equal=True,retire_allowed=False)
