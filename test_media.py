import unittest

import pocket_media as media


class MediaTest(unittest.TestCase):
    def test_audio_only(self):
        addr = "02:00:00:00:00:01"
        dev = {
            "Address": addr,
            "UUIDs": [media.A2DP],
            "Alias": "Pods\nOne",
            "Paired": True,
        }
        self.assertEqual(media.headset(dev), (addr, "Pods?One", True, False))
        self.assertIsNone(media.headset(dict(dev, UUIDs=[])))
        self.assertIsNone(media.headset(dict(dev, Address="--help")))
        for s in ["--help", "", addr + "\n", "$(id)"]:
            with self.assertRaises(ValueError):
                media.select_sink(s, [])
        sink = "bluez_output.02_00_00_00_00_01.1"
        data = {"name": sink, "properties": {"api.bluez5.profile": "a2dp-sink"}}
        self.assertEqual(media.select_sink(addr, [data]), sink)
        self.assertIsNone(
            media.select_sink(
                addr,
                [dict(data, properties={"api.bluez5.profile": "headset-head-unit"})],
            )
        )
        self.assertIsNone(media.select_sink(addr, [dict(data, name=sink + ";x")]))
        self.assertIsNone(
            media.select_sink(addr, [dict(data, name=sink.replace("01.", "02."))])
        )

    def test_view_only(self):
        url = "rtsp://192.168.3.9:8554/live"
        self.assertEqual(media.local_stream(url), url)
        for s in [
            "rtsp://localhost:8554/",
            "rtsp://8.8.8.8:5000",
            url + " ! sink",
            url + "\n",
            url + "?x=1",
            "rtsp://127.0.0.1:8554/",
            "rtsp://192.168.3.9:22/",
            "rtsp://example@192.168.3.9:8554/",
            "http://192.168.1.9:8080",
        ]:
            with self.assertRaises(ValueError):
                media.local_stream(s)
        cmd = media.android_command(url, 7)
        self.assertIn("fd=7", cmd)
        self.assertIn("rtph264depay", cmd)
        self.assertIn("protocols=tcp", cmd)
        apple = media.iphone_command(7, 8)
        self.assertIn("/proc/self/fd/8", apple)
        self.assertIn("fdsink fd=7", apple)
        self.assertNotIn("-pw", apple)
        self.assertNotIn("-pin", apple)
        self.assertNotIn("-key", apple)
        self.assertNotIn("-reg", apple)

    def test_framing(self):
        import io

        data = b"abc" * media.SIDE**2
        self.assertEqual(media.read_frame(io.BytesIO(data)), data)
        with self.assertRaises(EOFError):
            media.read_frame(io.BytesIO(data[:-1]))

    def test_pair_before_service_discovery(self):
        device = {"Class": 0x240418, "Address": "02:00:00:00:00:11"}
        self.assertIsNotNone(media.headset(device))
        self.assertIsNone(media.headset(dict(device, Class=0x240204)))
        self.assertIsNone(media.headset(dict(device, Paired=True)))
        self.assertIsNone(media.headset(dict(device, Class=0x240410)))
        sink = "bluez_output.02_00_00_00_00_11.1"
        row = {"name": sink, "properties": {"api.bluez5.profile": "a2dp-sink"}}
        self.assertEqual(media.select_sink(device["Address"], [row]), sink)
