"""단위 테스트용 synthetic MPEG Layer III 프레임 열. 음성 데이터가 없는 구조 검증용이며 decode할 수 없다."""


def _frame(bitrate_index, *, mpeg1=True, tag=None, mono=False):
    version = 3 if mpeg1 else 2
    sample_rate = 44_100 if mpeg1 else 22_050
    bitrates = ((0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320) if mpeg1
                else (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160))
    length = (144 if mpeg1 else 72) * bitrates[bitrate_index] * 1000 // sample_rate
    channel_mode = 3 if mono else 0
    header = (0x7FF << 21) | (version << 19) | (1 << 17) | (1 << 16) | (bitrate_index << 12) | (channel_mode << 6)
    body = bytearray(length - 4)
    if tag in ('Xing', 'Info'):
        side_info = (17 if mono else 32) if mpeg1 else (9 if mono else 17)
        body[side_info:side_info + 4] = tag.encode()
    elif tag == 'VBRI':
        body[32:36] = b'VBRI'
    return header.to_bytes(4, 'big') + bytes(body)


def mp3_stream(frames, *, vbr, tag=None, mpeg1=True, mono=False, id3_bytes=0):
    """첫 프레임에 tag(Xing/Info/VBRI)를 넣을 수 있다. vbr이면 bitrate를 번갈아 쓴다."""
    low, high = (9, 11) if mpeg1 else (8, 10)
    parts = []
    if id3_bytes:
        size = id3_bytes - 10
        syncsafe = bytes(((size >> shift) & 0x7F) for shift in (21, 14, 7, 0))
        parts.append(b'ID3\x04\x00\x00' + syncsafe + b'\0' * size)
    for index in range(frames):
        bitrate = high if vbr and index % 2 else low
        parts.append(_frame(bitrate, mpeg1=mpeg1, tag=tag if index == 0 else None, mono=mono))
    return b''.join(parts)
