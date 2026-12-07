import os

import pytest

from app.embedding.mp3_frame_probe import probe_mp3_frames
from tests.helpers.mp3_frames import mp3_stream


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
