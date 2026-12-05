import struct
import unittest

from adxl345_datalogger.protocol import (
    COMMAND_INFO,
    COMMAND_STATUS,
    CommandError,
    DeviceClient,
    FRAME_RESPONSE,
    FrameParser,
    ProtocolError,
    decode_event,
    decode_info,
    decode_sample_block,
    decode_status,
    encode_config,
    encode_frame,
    FRAME_EVENT,
)


class FrameParserTests(unittest.TestCase):
    def test_extracts_frames_across_chunks_and_resynchronizes(self):
        first = encode_frame(FRAME_RESPONSE, 7, b"\x01\x00")
        second = encode_frame(FRAME_RESPONSE, 8, b"\x02\x00")
        parser = FrameParser()

        self.assertEqual(parser.feed(b"noise" + first[:6]), [])
        frames = parser.feed(first[6:] + b"\x00bad" + second)

        self.assertEqual([(frame.sequence, frame.payload) for frame in frames], [
            (7, b"\x01\x00"),
            (8, b"\x02\x00"),
        ])

    def test_discards_invalid_header_and_recovers(self):
        invalid = b"ADXL" + struct.pack("<BBHI", 2, FRAME_RESPONSE, 0, 1)
        valid = encode_frame(FRAME_RESPONSE, 3, b"ok")
        frames = FrameParser().feed(invalid + valid)
        self.assertEqual([(frame.sequence, frame.payload) for frame in frames], [
            (3, b"ok")
        ])


class DecoderTests(unittest.TestCase):
    def test_decodes_info_and_status_fields(self):
        info = decode_info(struct.pack("<BBBBHI", 1, 0, 0xE5, 4, 8192, 3200000))
        self.assertEqual(info.device_id, 0xE5)
        self.assertEqual(info.ring_capacity, 8192)
        self.assertEqual(info.maximum_rate_millihz, 3200000)

        payload = bytearray(29)
        payload[:9] = bytes((0xE5, 1, 1, 0, 15, 3, 16, 0, 4))
        struct.pack_into("<IIIHHI", payload, 9, 123, 2, 1, 500, 320, 3200)
        status = decode_status(bytes(payload))
        self.assertEqual(status.state_name, "Continuous")
        self.assertEqual(status.sample_index, 123)
        self.assertEqual(status.trigger_threshold_counts, 500)
        self.assertEqual(status.post_trigger_samples, 3200)

    def test_decodes_signed_samples_and_event(self):
        payload = struct.pack("<IQIBBBB", 100, 123456789, 3200000, 3, 11, 2, 1)
        payload += struct.pack("<hhhhhh", -1, 2, -3, 4, -5, 6)
        block = decode_sample_block(payload)
        self.assertEqual(block.samples, ((-1, 2, -3), (4, -5, 6)))
        self.assertEqual(block.flags, 1)

        event = decode_event(bytes((2, 1)) + struct.pack("<II", 100, 500))
        self.assertEqual((event.event_code, event.reason, event.sample_index, event.detail),
                         (2, 1, 100, 500))

    def test_rejects_malformed_sample_block(self):
        with self.assertRaises(ProtocolError):
            decode_sample_block(b"\x00" * 19)

    def test_config_encodes_all_fields_and_enforces_ring_capacity(self):
        body = encode_config(
            odr_code=15,
            range_code=3,
            watermark=16,
            event_mask=0x54,
            trigger_threshold_counts=120,
            pre_trigger_samples=320,
            post_trigger_samples=3200,
        )
        self.assertEqual(len(body), 12)
        self.assertEqual(struct.unpack("<BBBBHHI", body),
                         (15, 3, 16, 0x54, 120, 320, 3200))
        with self.assertRaises(ValueError):
            encode_config(
                odr_code=15,
                range_code=3,
                watermark=16,
                event_mask=0,
                trigger_threshold_counts=0,
                pre_trigger_samples=4096,
                post_trigger_samples=4096,
            )

    def test_info_payload_length_is_checked(self):
        with self.assertRaises(ProtocolError):
            decode_info(bytes((COMMAND_INFO,)))


class DeviceClientTests(unittest.TestCase):
    class FakePort:
        def __init__(self):
            self.received = bytearray()

        @property
        def in_waiting(self):
            return len(self.received)

        def write(self, request):
            parser = FrameParser()
            command_frame = parser.feed(request)[0]
            command = command_frame.payload[0]
            status = 4 if command == COMMAND_STATUS else 0
            # An unrelated event preceding the matching reply must be delivered,
            # not mistaken for the command response.
            self.received.extend(
                encode_frame(FRAME_EVENT, 90, bytes((3, 0)) + struct.pack("<II", 20, 0))
            )
            self.received.extend(
                encode_frame(
                    FRAME_RESPONSE,
                    command_frame.sequence,
                    bytes((command, status)),
                )
            )
            return len(request)

        def read(self, size):
            result = bytes(self.received[:size])
            del self.received[:size]
            return result

    def test_command_matches_sequence_and_dispatches_interleaved_frames(self):
        client = DeviceClient(self.FakePort())
        events = []
        result = client.command(COMMAND_INFO, on_frame=events.append)
        self.assertEqual(result, b"")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].frame_type, FRAME_EVENT)

    def test_device_command_error_is_reported(self):
        client = DeviceClient(self.FakePort())
        with self.assertRaises(CommandError):
            client.command(COMMAND_STATUS)


if __name__ == "__main__":
    unittest.main()
