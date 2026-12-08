import os
import struct

import pytest

from app.embedding.mp3_frame_probe import probe_mp3_frames
from tests.helpers.mp3_frames import mp3_stream


def wav_with_mp3_frames(frames=5):
    """PCM WAV header 뒤 sample 영역 안에 유효한 Layer III 프레임 열을 넣은 입력."""
    samples = bytes(2000) + mp3_stream(frames, vbr=False) + bytes(2000)
    fmt = struct.pack('<4sIHHIIHH', b'fmt ', 16, 1, 2, 44_100, 44_100 * 4, 4, 16)
    data = b'data' + struct.pack('<I', len(samples)) + samples
    return b'RIFF' + struct.pack('<I', 4 + len(fmt) + len(data)) + b'WAVE' + fmt + data


def test_cbr_without_header():
    info = probe_mp3_frames(mp3_stream(100, vbr=False))
    assert (info.frame_count, info.sample_rate, info.samples_per_frame) == (100, 44_100, 1152)
    assert not info.has_vbr_header and not info.variable_bitrate
    assert info.total_samples == 115_200


def test_vbr_without_header():
    info = probe_mp3_frames(mp3_stream(100, vbr=True))
    assert info.variable_bitrate and not info.has_vbr_header and info.frame_count == 100


@pytest.mark.parametrize('tag', ['Xing', 'Info', 'VBRI'])
@pytest.mark.parametrize('mono', [False, True])
def test_vbr_header_detected(tag, mono):
    assert probe_mp3_frames(mp3_stream(10, vbr=True, tag=tag, mono=mono)).has_vbr_header


def test_mpeg2_frames_and_id3_prefix():
    info = probe_mp3_frames(mp3_stream(50, vbr=True, mpeg1=False, id3_bytes=4096))
    assert (info.frame_count, info.sample_rate, info.samples_per_frame) == (50, 22_050, 576)


def test_partial_last_frame_and_trailing_tag_not_counted():
    data = mp3_stream(20, vbr=False)
    assert probe_mp3_frames(data[:-10]).frame_count == 19
    assert probe_mp3_frames(data + b'TAG' + b'\0' * 125).frame_count == 20


@pytest.mark.parametrize('data', [b'', b'\0' * 5000, b'RIFF' + b'\0' * 100, os.urandom(4096),
                                  mp3_stream(1, vbr=False)])
def test_non_mp3_returns_none(data):
    assert probe_mp3_frames(data) is None


@pytest.mark.parametrize('frames', [2, 50])
def test_frames_inside_wav_samples_are_not_mp3(frames):
    assert probe_mp3_frames(wav_with_mp3_frames(frames)) is None


@pytest.mark.parametrize('gap', [b'\0', b'junk', bytes(1000)], ids=['nul', 'junk', 'zeros1000'])
def test_bytes_between_id3v2_and_first_frame_are_not_mp3(gap):
    tagged = mp3_stream(20, vbr=False, id3_bytes=512)
    assert probe_mp3_frames(tagged[:512] + gap + tagged[512:]) is None


def test_leading_bytes_before_first_frame_are_not_mp3():
    assert probe_mp3_frames(b'\0' + mp3_stream(20, vbr=False)) is None
