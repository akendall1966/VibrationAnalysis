import struct
import sys
import time
import serial

class Frames:
    def __init__(self, port):
        self.port = port
        self.buf = bytearray()

    def read(self, deadline):
        while time.monotonic() < deadline:
            while True:
                pos = self.buf.find(b"ADXL")
                if pos < 0:
                    del self.buf[:-3]
                    break
                if pos:
                    del self.buf[:pos]
                if len(self.buf) < 12:
                    break

                version, kind, length, seq = struct.unpack_from("<BBHI", self.buf, 4)
                if version != 1 or length > 128:
                    del self.buf[0]
                    continue
                if len(self.buf) < 12 + length:
                    break

                payload = bytes(self.buf[12:12 + length])
                del self.buf[:12 + length]
                return kind, seq, payload
            self.buf.extend(self.port.read(256))
        return None

    def command(self, command):
        self.seq = getattr(self, "seq", 0) + 1
        seq = self.seq
        payload = bytes([command])
        header = struct.pack("<4sBBHI", b"ADXL", 1, 1, len(payload), seq)
        self.port.write(header + payload)

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            frame = self.read(deadline)
            if frame is None:
                break
            kind, rx_seq, data = frame
            if kind == 2 and rx_seq == seq:
                if len(data) < 2 or data[0] != command or data[1] != 0:
                    raise RuntimeError(f"Command 0x{command:02x} failed: {data.hex()}")
                return data[2:]
        raise TimeoutError(f"No response to command 0x{command:02x}")

port_name = sys.argv[1] if len(sys.argv) > 1 else "COM7"
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 10.0
if duration <= 0:
    raise ValueError("Duration must be greater than zero")

with serial.Serial(port_name, 115200, timeout=0.1) as port:
    frames = Frames(port)

    info = frames.command(0x01)      # INFO
    status = frames.command(0x02)    # STATUS
    print(f"ADXL345 ID: 0x{info[2]:02X}; sensor present: {status[2]}; fault: {status[3]}")
    if info[2] != 0xE5 or status[2] != 1 or status[3] != 0:
        raise RuntimeError("Sensor ID/presence check failed")

    frames.command(0x04)             # START (default: 3200 samples/s)
    start = time.monotonic()
    end = start + duration
    next_report = start + 1.0
    samples = blocks = gaps = loss_flags = 0
    previous_end = None
    first_xyz = last_xyz = None

    while time.monotonic() < end:
        frame = frames.read(min(end, time.monotonic() + 0.25))
        if not frame:
            continue
        kind, _, data = frame
        if kind != 3 or len(data) < 20:
            continue

        first_index = struct.unpack_from("<I", data, 0)[0]
        count = data[18]
        flags = data[19]
        if len(data) != 20 + count * 6:
            raise RuntimeError("Malformed sample frame")
        if previous_end is not None and first_index != previous_end:
            gaps += 1
        previous_end = first_index + count
        loss_flags += bool(flags & 1)
        samples += count
        blocks += 1

        xyz = struct.unpack_from("<hhh", data, 20)
        first_xyz = xyz if first_xyz is None else first_xyz
        last_xyz = xyz
        now = time.monotonic()
        if now >= next_report:
            elapsed = now - start
            print(
                f"\rStreaming: {samples} samples, "
                f"{samples / elapsed:.0f}/s, XYZ={last_xyz}",
                end="",
                flush=True,
            )
            next_report = now + 1.0

    frames.command(0x06)             # STOP
    elapsed = time.monotonic() - start
    print()
    print(f"Received {samples} samples in {blocks} blocks (~{samples / elapsed:.0f}/s)")
    print(f"Sample-index gaps: {gaps}; data-loss flags: {loss_flags}")
    print(f"First XYZ: {first_xyz}; last XYZ: {last_xyz}")