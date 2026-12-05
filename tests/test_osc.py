import asyncio
import struct
import unittest

from wingapi.osc import Arg, Bundle, Message, decode, encode, match, open_client, open_server


class Codec(unittest.TestCase):
    def test_wing_reply_from_spec(self):
        # /ch/1/fdr reply from "WING Remote Protocols": ",sff" text, raw 0..1, dB
        data = bytes.fromhex("2f63682f312f6664720000002c736666000000002d6f6f0000000000c3100000")
        m = decode(data)
        self.assertEqual((m.address, m.tags, m.args), ("/ch/1/fdr", "sff", ["-oo", 0.0, -144.0]))

    def test_captured_info(self):
        data = b"/*\x00\x00,s\x00\x00WING,10.0.0.129,x,wing-compact,1,3.1-0\x00\x00\x00"
        self.assertEqual(decode(data).args[0].split(",")[0], "WING")

    def test_encode_known_bytes(self):
        self.assertEqual(encode("/?"), b"/?\x00\x00,\x00\x00\x00")
        self.assertEqual(encode("/ch/1/fdr", -20.0), b"/ch/1/fdr\x00\x00\x00,f\x00\x00" + struct.pack(">f", -20.0))

    def test_roundtrip_all_types(self):
        args = [1, -5, 2**40, 1.5, "abc", "", b"\x01\x02\x03", True, False, None,
                Arg("d", 0.25), Arg("t", 1), Arg("c", "x"), Arg("I")]
        m = decode(encode(Message("/a/b", args)))
        self.assertEqual(m.tags, "iihfssbTFNdtcI")
        self.assertEqual(m.args[:10], [1, -5, 2**40, 1.5, "abc", "", b"\x01\x02\x03", True, False, None])
        self.assertEqual(m.args[10:], [0.25, 1, "x", None])

    def test_bundle(self):
        b = Bundle([Message("/a", [1]), Bundle([Message("/b", ["x"])])])
        d = decode(encode(b))
        self.assertEqual([(m.address, m.args) for m in d.messages()], [("/a", [1]), ("/b", ["x"])])

    def test_no_type_tags(self):
        self.assertEqual(decode(b"/old\x00\x00\x00\x00").address, "/old")

    def test_patterns(self):
        self.assertTrue(match("/ch/*/fdr", "/ch/12/fdr"))
        self.assertFalse(match("/ch/*/fdr", "/ch/1/eq/fdr"))
        self.assertTrue(match("/ch/?/mute", "/ch/3/mute"))
        self.assertTrue(match("/ch/[1-3]/mute", "/ch/2/mute"))
        self.assertFalse(match("/ch/[!1-3]/mute", "/ch/2/mute"))
        self.assertTrue(match("/{bus,mtx}/1/fdr", "/mtx/1/fdr"))
        self.assertFalse(match("/{bus,mtx}/1/fdr", "/ch/1/fdr"))


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_client_server(self):
        server = await open_server(0, "127.0.0.1")
        port = server.local_address[1]
        server.add_handler("/echo/*", lambda m, addr: server.send(m.address, *m.args, to=addr))
        seen = []
        client = await open_client("127.0.0.1", port)
        client.add_handler("/push", lambda m, addr: seen.append(m.args))
        try:
            reply = await client.query("/echo/x", 42, "hi")
            self.assertEqual(reply.args, [42, "hi"])
            server.send("/push", 1.0, to=client.local_address[:2] if client.local_address[0] != "0.0.0.0" else ("127.0.0.1", client.local_address[1]))
            await asyncio.sleep(0.05)
            self.assertEqual(seen, [[1.0]])
            with self.assertRaises(TimeoutError):
                await client.query("/nothing", timeout=0.1)
        finally:
            client.close()
            server.close()


if __name__ == "__main__":
    unittest.main()
