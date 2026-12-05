import socket, struct, sys, time
sys.path.insert(0, ".")
from proto import Wire, decode
ip = "10.0.0.129"
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind(("0.0.0.0", 0)); u.settimeout(0.5)
port = u.getsockname()[1]
w = Wire(ip)
rid = 0x1234
w.send(3, b"\xd3" + struct.pack(">H", port))
w.send(3, b"\xd4" + struct.pack(">I", rid) + b"\xdc\xa0" + bytes(range(8)) + b"\xde")
got = 0; t0 = time.time()
while time.time() - t0 < 2:
    try: pkt, src = u.recvfrom(65536)
    except socket.timeout: continue
    got += 1
    if got <= 2:
        r = struct.unpack(">I", pkt[:4])[0]; vals = struct.unpack(f">{(len(pkt)-4)//2}h", pkt[4:])
        print(f"meter pkt from {src} id={r:x} len={len(pkt)} words={len(vals)}")
        for ch in range(8):
            m = vals[ch*8:(ch+1)*8]
            print(f"  ch{ch+1}: inL {m[0]/256:7.1f}  inR {m[1]/256:7.1f}  outL {m[2]/256:7.1f}  postL {m[10-2]/256 if False else m[6]/256:7.1f} dB")
print(f"{got} meter packets in 2 s")
# passive listen for unsolicited change events on channel 1 (keepalive with df d1 only)
print("listening 8s for console-pushed events (move something on the desk to see them)...")
t0 = time.time(); ev = []
while time.time() - t0 < 8:
    w.send(1, b"")  # no-op
    w.s.sendall(b"\xdf\xd1"); w.tx_ch = 1
    d = w.recv(1, lambda b: False, timeout=2)
    if d: ev += decode(d)
print("events:", ev[:30])
