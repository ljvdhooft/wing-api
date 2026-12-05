"""Read-only pure-Python prototype of the WING native protocol (TCP 2222)."""
import socket, struct, sys, time

ESC, CH_BASE = 0xDF, 0xD0

class Wire:
    def __init__(self, ip, port=2222):
        self.s = socket.create_connection((ip, port), timeout=3)
        self.tx_ch = None; self.rx_ch = None; self.esc = False
        self.buf = {}  # channel -> bytearray
    def send(self, ch, data: bytes):
        out = bytearray()
        if ch != self.tx_ch:
            out += bytes([ESC, CH_BASE + ch]); self.tx_ch = ch
        esc = False
        for b in data:
            if b == ESC: esc = True
            else:
                if esc and CH_BASE <= b <= CH_BASE + 14:
                    out.append(ESC - 1)  # 0xDF 0xDE escapes a literal DF before a channel-looking byte
                esc = False
            out.append(b)
        if esc: out.append(ESC - 1)
        self.s.sendall(bytes(out))
    def _feed(self, chunk):
        for b in chunk:
            if b == ESC and not self.esc: self.esc = True; continue
            if self.esc:
                self.esc = False
                if b == ESC - 1: b = ESC
                elif CH_BASE <= b < CH_BASE + 14: self.rx_ch = b - CH_BASE; continue
                elif b != ESC: self.buf.setdefault(self.rx_ch, bytearray()).append(ESC)
            self.buf.setdefault(self.rx_ch, bytearray()).append(b)
    def recv(self, ch, until=lambda b: False, timeout=1.0):
        end = time.time() + timeout
        while not until(self.buf.get(ch, b"")) and time.time() < end:
            self.s.settimeout(max(0.01, end - time.time()))
            try: self._feed(self.s.recv(65536))
            except socket.timeout: break
        data = bytes(self.buf.get(ch, b"")); self.buf[ch] = bytearray(); return data

def decode(b):
    """Decode a channel-1 token stream into a list of (token, value)."""
    i, out = 0, []
    def take(n):
        nonlocal i; v = b[i:i+n]; i += n; return v
    while i < len(b):
        t = b[i]; i += 1
        if t <= 0x3F: out.append(("int", t))
        elif t <= 0x7F: out.append(("idx", t - 0x3F))
        elif t <= 0xBF: out.append(("str", take(t - 0x7F).decode(errors="replace")))
        elif t <= 0xCF: out.append(("name", take(t - 0xBF).decode(errors="replace")))
        elif t == 0xD0: out.append(("str", ""))
        elif t == 0xD1: n = take(1)[0] + 1; out.append(("str", take(n).decode(errors="replace")))
        elif t == 0xD2: out.append(("idx", struct.unpack(">H", take(2))[0] + 1))
        elif t == 0xD3: out.append(("int", struct.unpack(">h", take(2))[0]))
        elif t == 0xD4: out.append(("int", struct.unpack(">i", take(4))[0]))
        elif t == 0xD5: out.append(("float", struct.unpack(">f", take(4))[0]))
        elif t == 0xD6: out.append(("raw", struct.unpack(">f", take(4))[0]))
        elif t == 0xD7: out.append(("hash", struct.unpack(">I", take(4))[0]))
        elif t == 0xDA: out.append(("root", None))
        elif t == 0xDB: out.append(("up", None))
        elif t == 0xDE: out.append(("end", None))
        elif t == 0xDF:
            n = struct.unpack(">H", take(2))[0]
            if n == 0: n = struct.unpack(">I", take(4))[0]
            out.append(("def", parse_def(take(n))))
        else: out.append(("?", t))
    return out

TYPES = ["node", "linf", "logf", "fader", "int", "enum", "fenum", "string"]
UNITS = ["", "dB", "%", "ms", "Hz", "m", "s", "oct"]
def parse_def(d):
    parent, h, idx = struct.unpack(">IIH", d[:10]); p = 10
    n = d[p]; name = d[p+1:p+1+n].decode(); p += 1 + n
    n = d[p]; lname = d[p+1:p+1+n].decode(); p += 1 + n
    flags = struct.unpack(">H", d[p:p+2])[0]; p += 2
    ty = TYPES[(flags >> 4) & 0xF] if ((flags >> 4) & 0xF) < 8 else "?"
    r = dict(parent=f"{parent:08x}", hash=f"{h:08x}", index=idx, name=name, longname=lname,
             type=ty, unit=UNITS[flags & 0xF] if (flags & 0xF) < 8 else "?", ro=bool(flags & 0x200))
    if ty in ("linf", "logf"): r["min"], r["max"], r["steps"] = struct.unpack(">ffI", d[p:p+12])
    elif ty == "int": r["min"], r["max"] = struct.unpack(">ii", d[p:p+8])
    elif ty == "string": r["maxlen"] = struct.unpack(">H", d[p:p+2])[0]
    elif ty == "enum":
        cnt = struct.unpack(">H", d[p:p+2])[0]; p += 2; items = []
        for _ in range(cnt):
            n = d[p]; it = d[p+1:p+1+n].decode(); p += 1 + n
            n = d[p]; p += 1 + n; items.append(it)
        r["items"] = items
    elif ty == "fenum":
        cnt = struct.unpack(">H", d[p:p+2])[0]; p += 2; items = []
        for _ in range(cnt):
            items.append(struct.unpack(">f", d[p:p+4])[0]); p += 4; n = d[p]; p += 1 + n
        r["items"] = items
    return r

ends_de = lambda b: len(b) > 0 and b[-1] == 0xDE

if __name__ == "__main__":
    ip = sys.argv[1] if len(sys.argv) > 1 else "10.0.0.129"
    w = Wire(ip)
    # 1. get values by hash: console name, ch1 fader, ch1 mute
    for label, h in [("console name", 0xc9cb20e0), ("ch.1.fdr", 0x38ae75c2), ("ch.1.mute", 0xf50f69f8)]:
        w.send(1, b"\xd7" + struct.pack(">I", h) + b"\xdc")
        print(f"GET {label:13s}", decode(w.recv(1, ends_de)))
    # 2. walk: definitions of the children of /ch/1 (navigate root -> ch.1 by hash, then dd)
    w.send(1, b"\xda\xd7" + struct.pack(">I", int(sys.argv[2], 16) if len(sys.argv) > 2 else 0) + b"\xdd")
    toks = decode(w.recv(1, ends_de, timeout=2))
    defs = [v for t, v in toks if t == "def"]
    print(f"\nDEF children: {len(defs)}")
    for d in defs[:40]: print("  ", d)
