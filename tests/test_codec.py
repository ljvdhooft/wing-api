"""Unit tests for framing, tokens and node definitions, using bytes captured from a WING Compact."""
import struct
import unittest

from wingapi.native import tokens as T
from wingapi.native.framing import Decoder, Encoder
from wingapi.native.meters import build_request, decode_packet


class Framing(unittest.TestCase):
    def test_spec_tx_examples(self):
        # from "WING Remote Protocols", sample transmit routine
        e = Encoder()
        e.channel = 3
        self.assertEqual(e.encode(0, bytes.fromhex("d702dfaf0e02")), bytes.fromhex("dfd0d702dfaf0e02"))
        self.assertEqual(e.encode(1, bytes.fromhex("d702dfdf0e02")), bytes.fromhex("dfd1d702dfdf0e02"))
        self.assertEqual(e.encode(0, bytes.fromhex("d702dfd10e02")), bytes.fromhex("dfd0d702dfded10e02"))

    def test_spec_rx_example(self):
        d = Decoder()
        d.channel = 1
        self.assertEqual(d.feed(bytes.fromhex("d702dfdeaf0e02")), [(1, bytes.fromhex("d702dfaf0e02"))])

    def test_roundtrip(self):
        samples = [bytes(range(256)), b"\xdf\xdf\xdf", b"\xdf", b"\xdf\x00\x1f", b"\xdf\xd0\xdf\xde\xdf\xdd"]
        for s in samples:
            e, d = Encoder(), Decoder()
            out = b"".join(r for _, r in d.feed(e.encode(1, s)))
            self.assertEqual(out, s, s.hex())

    def test_split_across_reads(self):
        e, d = Encoder(), Decoder()
        wire = e.encode(1, b"\xdf\xd1\x05") + e.encode(3, b"\x01")
        got = []
        for b in wire:
            got += d.feed(bytes([b]))
        self.assertEqual(b"".join(r for c, r in got if c == 1), b"\xdf\xd1\x05")
        self.assertEqual(b"".join(r for c, r in got if c == 3), b"\x01")


class Tokens(unittest.TestCase):
    def test_captured_get_replies(self):
        self.assertEqual(T.decode(bytes.fromhex("d738ae75c2d5c14b3334de")),
                         [("hash", 0x38AE75C2), ("float", struct.unpack(">f", bytes.fromhex("c14b3334"))[0]), ("end", None)])
        self.assertEqual(T.decode(bytes.fromhex("d7f50f69f800de")), [("hash", 0xF50F69F8), ("int", 0), ("end", None)])
        self.assertEqual(T.decode(bytes.fromhex("d7c6ad548dd0de")), [("hash", 0xC6AD548D), ("str", ""), ("end", None)])
        self.assertEqual(T.decode(bytes.fromhex("d7c9cb20e08e") + b"vdH-AMVL-WING-C" + b"\xde")[1], ("str", "vdH-AMVL-WING-C"))

    def test_encode_values(self):
        self.assertEqual(T.enc_int(1), b"\x01")
        self.assertEqual(T.enc_int(100), b"\xd3\x00\x64")
        self.assertEqual(T.enc_int(100000), b"\xd4" + struct.pack(">i", 100000))
        self.assertEqual(T.enc_float(-20.0), bytes.fromhex("d5c1a00000"))
        self.assertEqual(T.enc_str(""), b"\xd0")
        self.assertEqual(T.enc_str("ABC"), b"\x82ABC")
        self.assertEqual(T.enc_str("x" * 100)[:2], b"\xd1\x63")
        for v in (0, 63, 64, -1, 70000, "", "abc", "y" * 200, 1.5):
            kind, val = T.decode(T.enc_value(v))[0]
            self.assertEqual(val, v)

    def test_incremental(self):
        sd = T.StreamDecoder()
        data = bytes.fromhex("d738ae75c2d5c14b3334de")
        out = []
        for b in data:
            out += sd.feed(bytes([b]))
        self.assertEqual(out, T.decode(data))

    def test_node_definition(self):
        body = (struct.pack(">IIH", 0x878392CF, 0x377BD1D2, 0) + b"\x03pan" + b"\x03PAN"
                + struct.pack(">H", 0x0010) + struct.pack(">ffI", -100.0, 100.0, 201))
        (kind, d), = T.decode(b"\xdf" + struct.pack(">H", len(body)) + body)
        self.assertEqual((kind, d.name, d.type, d.min, d.max, d.steps), ("def", "pan", "linf", -100.0, 100.0, 201))
        body = (struct.pack(">IIH", 1, 2, 0) + b"\x03mon\x07MON BUS" + struct.pack(">H", 0x0250)
                + struct.pack(">H", 2) + b"\x01A\x00" + b"\x01B\x00")
        (_, d), = T.decode(b"\xdf" + struct.pack(">H", len(body)) + body)
        self.assertEqual((d.type, d.read_only, d.items), ("enum", True, [["A", ""], ["B", ""]]))


class Meters(unittest.TestCase):
    def test_request_matches_spec(self):
        req, layout = build_request({"ch": [1, 2, 9], "fx": [5]})
        self.assertEqual(req, bytes.fromhex("dca0000108a604de"))
        self.assertEqual(len(layout), 4)

    def test_decode(self):
        _, layout = build_request({"ch": [1]})
        pkt = struct.pack(">I8h", 7, -128 * 256, 0, 256, 0, 0, 0, 0, 0)
        f = decode_packet(pkt, layout)
        self.assertEqual(f.report_id, 7)
        self.assertEqual(f.values[("ch", 1)][:3], (-128.0, 0.0, 1.0))


if __name__ == "__main__":
    unittest.main()
