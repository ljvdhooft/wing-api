import socket, struct, sys, time, threading
sys.path.insert(0, ".")
from proto import Wire, decode
IP = "10.0.0.129"
def pad(b): return b + b"\0" * (4 - len(b) % 4)
def osc(addr, tag="", arg=None):
    m = pad(addr.encode()) + pad(("," + tag).encode())
    if tag == "s": m += pad(arg.encode())
    elif tag == "f": m += struct.pack(">f", arg)
    elif tag == "i": m += struct.pack(">i", arg)
    return m
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.settimeout(1)
def oget(addr):
    u.sendto(osc(addr), (IP, 2223)); d, _ = u.recvfrom(4096); return d
w = Wire(IP)
def tget(h):
    w.send(1, b"\xd7" + struct.pack(">I", h) + b"\xdc"); return decode(w.recv(1, lambda b: b[-1:] == b"\xde"))
def listen(sec):
    return decode(w.recv(1, lambda b: False, timeout=sec))
FDR, NAME, MUTE = 0x38ae75c2, 0xc6ad548d, 0xf50f69f8
orig_fdr = tget(FDR); orig_name = tget(NAME); print("before (TCP):", orig_fdr, orig_name)
print("OSC get before:", oget("/ch/1/fdr"))
# 1. OSC set fader, watch TCP for pushed event
u.sendto(osc("/ch/1/fdr", "f", -10.0), (IP, 2223))
print("TCP events after OSC fader set:", listen(1.5))
# 2. OSC set name
u.sendto(osc("/ch/1/name", "s", "CLAUDE"), (IP, 2223))
print("TCP events after OSC name set:", listen(1.5))
print("TCP get name:", tget(NAME))
# 3. TCP set fader -> OSC readback
w.send(1, b"\xd7" + struct.pack(">I", FDR) + b"\xd5" + struct.pack(">f", -20.0))
print("TCP events after own TCP set:", listen(1.0))
print("OSC get after TCP set:", oget("/ch/1/fdr"))
# 4. TCP set via raw float (D6), toggle via D8
w.send(1, b"\xd7" + struct.pack(">I", MUTE) + b"\xd8"); print("after D8 click on mute:", tget(MUTE))
w.send(1, b"\xd7" + struct.pack(">I", MUTE) + b"\x00"); print("after mute=0:", tget(MUTE))
# restore
fv = [v for t, v in orig_fdr if t == "float"][0]; nv = [v for t, v in orig_name if t == "str"][0]
w.send(1, b"\xd7" + struct.pack(">I", FDR) + b"\xd5" + struct.pack(">f", fv))
w.send(1, b"\xd7" + struct.pack(">I", NAME) + (b"\xd0" if nv == "" else bytes([0x7f + len(nv)]) + nv.encode()))
time.sleep(0.3); listen(0.5)
print("restored:", tget(FDR), tget(NAME))
