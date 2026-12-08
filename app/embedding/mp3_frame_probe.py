"""MPEG-1/2/2.5 Layer III 프레임 머리만 읽어 VBR 정보 header 유무와 프레임 기준 길이를 구한다.

decode·전처리에는 쓰지 않는다. 등록 서비스가 decoder 결과를 해석할 때 참고하는 정보다.
"""

from __future__ import annotations

from dataclasses import dataclass


_BITRATES_KBPS = {
    'mpeg1': (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    'mpeg2': (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_SAMPLE_RATES = {3: (44_100, 48_000, 32_000), 2: (22_050, 24_000, 16_000), 0: (11_025, 12_000, 8_000)}


@dataclass(frozen=True)
class Mp3FrameInfo:
    sample_rate: int
    frame_count: int
    samples_per_frame: int
    has_vbr_header: bool  # 첫 프레임의 Xing/Info 또는 VBRI
    variable_bitrate: bool  # 프레임 bitrate가 둘 이상

    @property
    def total_samples(self) -> int:
        return self.frame_count * self.samples_per_frame


def _id3v2_size(data):
    if len(data) >= 10 and data[:3] == b'ID3':
        size = 0
        for byte in data[6:10]:
            size = (size << 7) | (byte & 0x7F)
        return 10 + size + (10 if data[5] & 0x10 else 0)
    return 0


def _parse_header(data, offset):
    """유효한 Layer III 프레임 머리면 (version_bits, sample_rate, bitrate, length, channel_mode)."""
    if offset + 4 > len(data) or data[offset] != 0xFF or (data[offset + 1] & 0xE0) != 0xE0:
        return None
    header = int.from_bytes(data[offset:offset + 4], 'big')
    version_bits = (header >> 19) & 3
    layer_bits = (header >> 17) & 3
    bitrate_index = (header >> 12) & 0xF
    rate_index = (header >> 10) & 3
    if version_bits == 1 or layer_bits != 1 or bitrate_index in (0, 15) or rate_index == 3:
        return None
    mpeg1 = version_bits == 3
    bitrate = _BITRATES_KBPS['mpeg1' if mpeg1 else 'mpeg2'][bitrate_index] * 1000
    sample_rate = _SAMPLE_RATES[version_bits][rate_index]
    padding = (header >> 9) & 1
    length = (144 if mpeg1 else 72) * bitrate // sample_rate + padding
    return version_bits, sample_rate, bitrate, length, (header >> 6) & 3


def _has_vbr_header(data, offset, version_bits, channel_mode):
    mono = channel_mode == 3
    side_info = (17 if mono else 32) if version_bits == 3 else (9 if mono else 17)
    xing_at = offset + 4 + side_info
    return (data[xing_at:xing_at + 4] in (b'Xing', b'Info')
            or data[offset + 36:offset + 40] == b'VBRI')


def probe_mp3_frames(data: bytes) -> Mp3FrameInfo | None:
    """연속된 Layer III 프레임을 세어 반환한다. MP3로 볼 수 없으면 None이다.

    첫 프레임은 ID3v2 tag 바로 뒤(tag가 없으면 파일 처음)에 있어야 한다. 다른 컨테이너 안에
    섞인 프레임을 MP3로 인정하지 않도록 그 밖의 위치는 찾지 않는다.
    """
    offset = _id3v2_size(data)
    first = _parse_header(data, offset)
    if first is None:
        return None
    following = _parse_header(data, offset + first[3])
    # 우연한 sync 패턴을 피하려고 다음 프레임도 같은 version·sample rate인지 확인한다.
    if following is None or following[:2] != first[:2]:
        return None
    version_bits, sample_rate, _, _, channel_mode = first
    has_vbr_header = _has_vbr_header(data, offset, version_bits, channel_mode)
    frame_count = 0
    bitrates = set()
    while True:
        parsed = _parse_header(data, offset)
        if parsed is None or parsed[:2] != first[:2] or offset + parsed[3] > len(data):
            break
        frame_count += 1
        bitrates.add(parsed[2])
        offset += parsed[3]
    return Mp3FrameInfo(sample_rate, frame_count, 1152 if version_bits == 3 else 576,
                        has_vbr_header, len(bitrates) > 1)
