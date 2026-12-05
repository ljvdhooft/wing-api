import socket
def pad(b): return b + b"\0" * (4 - len(b) % 4)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(2)
for addr in ["/?", "/ch/1/fdr", "/ch/1/mute", "/ch/1"]:
    s.sendto(pad(addr.encode()) + pad(b","), ("10.0.0.129", 2223))
    try: d, _ = s.recvfrom(32768); print(addr, "->", len(d), "B:", d[:160])
    except socket.timeout: print(addr, "-> timeout")
