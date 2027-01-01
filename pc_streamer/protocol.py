"""PSPS wire protocol: 16-byte little-endian header followed by the payload.

magic "PSPS" | type u8 | flags u8 | hdr_extra u16 | seq u32 | payload_len u32
"""
import struct

MAGIC = b"PSPS"
BEACON_MAGIC = b"PSPS_HELLO"
BEACON = struct.Struct("<10sHH")         # magic "PSPS_HELLO", version u16, tcp_port u16
HEADER = struct.Struct("<4sBBHII")
INPUT = struct.Struct("<IBBI")          # buttons, lx, ly, client_ts_ms (10 bytes, packed)
TS = struct.Struct("<I")
RECT = struct.Struct("<HHHH")           # x, y, w, h (16-pixel aligned sub-frame update)

VIDEO_JPEG, AUDIO_PCM, INPUT_STATE, PING, PONG = 1, 2, 3, 4, 5
CONTROL = 6                              # PSP -> PC, payload: command u8, value u8
INFO = 7                                 # PC -> PSP, payload: audio_on u8, profile name (ASCII)
VIDEO_RECT = 8                           # PC -> PSP, payload: RECT (8 bytes) + baseline 4:2:0 JPEG

CTRL_AUDIO, CTRL_BYE, CTRL_CAPS = 1, 2, 3
CAP_VIDEO_RECT = 1
FLAG_ACK = 1                             # INPUT_STATE: hdr_extra = low 16 bits of last decoded video seq

MAX_TO_PSP = 128 * 1024                  # receive buffer size in the PSP client
MAX_TO_PC = 256                          # the PSP only ever sends tiny messages


class ProtocolError(Exception):
    pass


def pack(kind, payload=b"", seq=0, flags=0, extra=0):
    if len(payload) > MAX_TO_PSP:
        raise ProtocolError(f"payload too large: {len(payload)}")
    return HEADER.pack(MAGIC, kind, flags, extra & 0xFFFF, seq & 0xFFFFFFFF, len(payload)) + payload


class Parser:
    """Incremental parser: feed() any split of the byte stream, get whole messages."""

    def __init__(self, max_payload=MAX_TO_PC):
        self.buf = bytearray()
        self.max_payload = max_payload

    def feed(self, data):
        self.buf += data
        out = []
        while len(self.buf) >= HEADER.size:
            magic, kind, flags, extra, seq, size = HEADER.unpack_from(self.buf)
            if magic != MAGIC:
                raise ProtocolError("bad magic: the peer is not a PSPStream client")
            if size > self.max_payload:
                raise ProtocolError(f"payload of {size} bytes exceeds the limit")
            if len(self.buf) < HEADER.size + size:
                break
            payload = bytes(self.buf[HEADER.size:HEADER.size + size])
            del self.buf[:HEADER.size + size]
            out.append((kind, flags, extra, seq, payload))
        return out
