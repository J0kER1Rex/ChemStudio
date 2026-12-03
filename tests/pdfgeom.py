"""Minimal PDF content-stream reader (stdlib only) for physical-size checks:
stroked line segments in page points, their line widths, and image detection."""
import math
import re
import zlib

_OBJ = re.compile(rb"(\d+) 0 obj(.*?)endobj", re.S)
_TOKEN = re.compile(rb"/[^\s/\[\]()<>]+|\[|\]|<<|>>|[-+]?(?:\d+\.?\d*|\.\d+)|[A-Za-z'\"*]+")


def objects(pdf: bytes):
    out = {}
    for m in _OBJ.finditer(pdf):
        body = m.group(2)
        head, stream = body, None
        if b"stream" in body:
            head, rest = body.split(b"stream", 1)
            length = int(re.search(rb"/Length (\d+)", head).group(1))
            data = rest.lstrip(b"\r\n")[:length]
            stream = zlib.decompress(data) if b"/FlateDecode" in head else data
        out[int(m.group(1))] = (head, stream)
    return out


def _mul(a, b):
    # PDF matrices [a b c d e f]; returns a x b
    return [a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5]]


def _apply(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def measure(pdf: bytes):
    """Returns dict(segments=[(length_pt, width_pt)], images=int, fills=int,
    media_box=[x0, y0, x1, y1], extent=[(x, y, half_stroke_width)] for every painted path point)."""
    objs = objects(pdf)
    xobjects = {}
    for head, _ in objs.values():
        for block in re.findall(rb"/XObject\s*<<(.*?)>>", head, re.S):
            for name, num in re.findall(rb"/([^\s/]+)\s+(\d+) 0 R", block):
                xobjects[name] = int(num)
    images = sum(1 for head, _ in objs.values() if b"/Subtype /Image" in head)
    page = next(head for head, _ in objs.values() if re.search(rb"/Type /Page\b", head))
    contents = [int(n) for n in re.findall(rb"/Contents (\d+) 0 R", page)]
    media = [float(v) for v in re.search(rb"/MediaBox\s*\[([^\]]*)\]", page).group(1).split()]
    result = {"segments": [], "images": images, "fills": 0, "media_box": media, "extent": []}

    def run(stream, ctm):
        stack, width, path, cur, ops, pts = [], 1.0, [], None, [], []
        for tok in _TOKEN.findall(stream):
            if re.fullmatch(rb"[-+]?(?:\d+\.?\d*|\.\d+)", tok) or tok.startswith(b"/") or tok in (b"[", b"]", b"<<", b">>"):
                ops.append(tok)
                continue
            nums = [float(t) for t in ops if re.fullmatch(rb"[-+]?(?:\d+\.?\d*|\.\d+)", t)]
            if tok == b"q":
                stack.append((ctm, width))
            elif tok == b"Q":
                ctm, width = stack.pop()
            elif tok == b"cm":
                ctm = _mul(nums[-6:], ctm)
            elif tok == b"w":
                width = nums[-1]
            elif tok == b"m":
                cur = _apply(ctm, *nums[-2:])
                pts.append(cur)
            elif tok == b"l":
                nxt = _apply(ctm, *nums[-2:])
                path.append((cur, nxt))
                pts.append(nxt)
                cur = nxt
            elif tok in (b"c", b"v", b"y"):
                k = 6 if tok == b"c" else 4
                pts += [_apply(ctm, *nums[i:i + 2]) for i in range(len(nums) - k, len(nums), 2)]
                cur = pts[-1]
                path.append(None)  # curve: not a straight bond
            elif tok == b"re":
                x, y, w, h = nums[-4:]
                pts += [_apply(ctm, x, y), _apply(ctm, x + w, y + h), _apply(ctm, x + w, y), _apply(ctm, x, y + h)]
            elif tok in (b"S", b"s", b"B", b"b", b"B*", b"b*"):
                scale = math.sqrt(abs(ctm[0] * ctm[3] - ctm[1] * ctm[2]))
                for seg in path:
                    if seg:
                        result["segments"].append((math.dist(*seg), width * scale))
                result["extent"] += [(x, y, width * scale / 2) for x, y in pts]
                path, pts = [], []
            elif tok in (b"f", b"F", b"f*"):
                result["fills"] += 1
                result["extent"] += [(x, y, 0.0) for x, y in pts]
                path, pts = [], []
            elif tok == b"n":
                path, pts = [], []
            elif tok == b"BI":  # inline raster image
                result["images"] += 1
            elif tok == b"Do":
                name = [t for t in ops if t.startswith(b"/")][-1][1:]
                head, sub = objs[xobjects[name]]
                mat = re.search(rb"/Matrix\s*\[([^\]]*)\]", head)
                m = [float(v) for v in mat.group(1).split()] if mat else [1, 0, 0, 1, 0, 0]
                if sub is not None and b"/Subtype /Form" in head:
                    run(sub, _mul(m, ctm))
            ops = []

    for n in contents:
        run(objs[n][1], [1, 0, 0, 1, 0, 0])
    return result
