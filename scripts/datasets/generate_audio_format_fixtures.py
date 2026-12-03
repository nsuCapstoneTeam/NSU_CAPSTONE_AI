"""서버 협의 013 검증용 합성 음원 형식 fixture를 생성하고 manifest를 기록한다.

세 단계로 실행한다. 대용량 음원은 Git 제외 경로 `datasets/audio-format-validation/` 아래에만 쓴다.

1. ``synth``    (Docker image, numpy 필요): 결정적 합성 master와 길이별 PCM float32 WAV
2. ``encode``   (stdlib만 사용): ``--tool container`` 는 이미지 ffmpeg, ``--tool host`` 는 host ffmpeg(aac_mf)
3. ``manifest`` (ffprobe 필요): 실제 생성 결과를 ffprobe JSON·MP4 box·MP3 LAME tag로 식별해 기록

합성 신호는 실제 음악이 아니다. 이 fixture의 결과를 실제 음악 검증으로 표현하지 않는다.
"""

import argparse
import hashlib
import json
import os
import random
import struct
import subprocess
import sys
from pathlib import Path

SCHEMA_VERSION = 1
MASTER_SEED = 20261202
MASTER_SECONDS = 61
MASTERS = {
    # id: (sample_rate, channels, 설명)
    'M1': (44_100, 2, '44.1 kHz stereo synthetic master'),
    'M2': (48_000, 2, '48 kHz stereo synthetic master (same score and seed as M1)'),
    'M3': (44_100, 1, '44.1 kHz mono master = arithmetic mean of M1 channels'),
}
LENGTHS = ('55.9', '56.0', '56.1', '58.0', '59.9', '60.0', '60.1')
EXTRA_PCM_LENGTHS = ('56.0-1', '60.0+1')  # lossless baseline 전용 ±1 sample
SIZE_BOUNDARY_BYTES = (10_485_760, 10_485_761)
DEFAULT_ROOT = Path('datasets/audio-format-validation')

_COMMON = ['-hide_banner', '-nostdin', '-y', '-loglevel', 'error', '-fflags', '+bitexact', '-flags:a', '+bitexact']
ENCODINGS = {
    # key: (tool, extension, ffmpeg output args, 제안 형식 group)
    'mp3_cbr128': ('container', 'mp3', ['-c:a', 'libmp3lame', '-b:a', '128k', '-f', 'mp3'], 'mp3'),
    'mp3_cbr320': ('container', 'mp3', ['-c:a', 'libmp3lame', '-b:a', '320k', '-f', 'mp3'], 'mp3'),
    'mp3_vbr_v2': ('container', 'mp3', ['-c:a', 'libmp3lame', '-q:a', '2', '-f', 'mp3'], 'mp3'),
    'mp3_cbr128_noxing': ('container', 'mp3', ['-c:a', 'libmp3lame', '-b:a', '128k', '-write_xing', '0', '-f', 'mp3'], 'mp3'),
    'mp3_vbr_v2_noxing': ('container', 'mp3', ['-c:a', 'libmp3lame', '-q:a', '2', '-write_xing', '0', '-f', 'mp3'], 'mp3'),
    'aac_lc_128k': ('container', 'm4a', ['-c:a', 'aac', '-b:a', '128k', '-f', 'ipod'], 'm4a_aac_lc'),
    'aac_lc_256k': ('container', 'm4a', ['-c:a', 'aac', '-b:a', '256k', '-f', 'ipod'], 'm4a_aac_lc'),
    # Windows MediaFoundation AAC encoder는 profile 옵션 대신 bitrate로 HE-AAC를 선택한다. 결과는 ASC로 재검증한다.
    'he_aac_v1_mf64k': ('host', 'm4a', ['-c:a', 'aac_mf', '-b:a', '64k', '-f', 'ipod'], 'm4a_he_aac_v1'),
}
NEGATIVE_ENCODINGS = {
    'neg_alac': ('container', 'm4a', ['-c:a', 'alac', '-f', 'ipod']),
    'neg_fragmented_mp4': ('container', 'm4a', ['-c:a', 'aac', '-b:a', '128k', '-movflags', 'frag_keyframe+empty_moov', '-f', 'ipod']),
    'neg_adts_raw_aac': ('container', 'aac', ['-c:a', 'aac', '-b:a', '128k', '-f', 'adts']),
    'neg_wav_pcm16': ('container', 'wav', ['-c:a', 'pcm_s16le', '-f', 'wav']),
}
NOT_GENERATED = [
    {'id': 'he_aac_v2', 'planned_role': 'length_matrix+codec_breadth', 'status': 'BLOCKED',
     'reason': 'HE-AAC v2(PS) encoder 없음: 이미지 ffmpeg aac encoder는 HE profile 미지원("Profile not supported"), '
               'host aac_mf는 16k~64k stereo·24k mono 모두 AOT 5(SBR) 또는 LC만 출력하고 AOT 29/PS를 출력하지 않음, '
               'libfdk_aac 미설치(설치·다운로드는 범위 밖). 다른 codec으로 대체하지 않는다.'},
    {'id': 'neg_aac_ld', 'planned_role': 'excluded_format', 'status': 'NOT_VERIFIED',
     'reason': 'AAC-LD encoder 없음(이미지 aac/aac_mf 모두 LD profile 미지원, libfdk_aac 미설치).'},
]


def _length_samples(label, sample_rate):
    if label.endswith('-1') or label.endswith('+1'):
        base, delta = label[:-2], int(label[-2:])
        return int(base.split('.')[0]) * sample_rate + delta
    whole, fraction = label.split('.')
    # 0.1초 단위 길이는 44.1k/48k에서 정수 sample로 정확히 나누어진다.
    tenths = int(whole) * 10 + int(fraction)
    if (tenths * sample_rate) % 10:
        raise ValueError(f'length {label} is not an integer sample count at {sample_rate}')
    return tenths * sample_rate // 10


def pcm_name(master, label):
    return f'pcm/{master}-{label}s.wav'


def fixture_plan():
    """계획된 fixture 목록. 실제 생성 여부와 무관하게 결정적이다."""
    plan = []

    def add(fid, role, master, length, kind, tool, ext, args, *, source=None, group=None, inputs=None, extra=None):
        row = {'id': fid, 'role': role, 'master': master, 'intended_length': length,
               'kind': kind, 'tool': tool, 'filename': f'fixtures/{fid}.{ext}',
               'source_pcm': source, 'format_group': group, 'ffmpeg_output_args': args,
               'inputs': inputs}
        row.update(extra or {})
        plan.append(row)

    for master in ('M1', 'M2'):
        for label in LENGTHS + EXTRA_PCM_LENGTHS:
            add(f'{master}-{label}s-wav_f32', 'lossless_baseline', master, label, 'pcm', 'synth', 'wav', None,
                source=pcm_name(master, label), group='wav_lossless_baseline')
        for label in LENGTHS:
            for key in ('mp3_cbr128', 'mp3_vbr_v2', 'aac_lc_128k', 'he_aac_v1_mf64k'):
                tool, ext, args, group = ENCODINGS[key]
                add(f'{master}-{label}s-{key}', 'length_matrix', master, label, 'encode', tool, ext, args,
                    source=pcm_name(master, label), group=group)
    add('M3-58.0s-wav_f32', 'lossless_baseline', 'M3', '58.0', 'pcm', 'synth', 'wav', None,
        source=pcm_name('M3', '58.0'), group='wav_lossless_baseline')
    for master, key in (('M1', 'mp3_cbr320'), ('M1', 'mp3_cbr128_noxing'), ('M1', 'mp3_vbr_v2_noxing'),
                        ('M3', 'mp3_cbr128'), ('M1', 'aac_lc_256k'), ('M3', 'aac_lc_128k')):
        tool, ext, args, group = ENCODINGS[key]
        add(f'{master}-58.0s-{key}', 'codec_breadth', master, '58.0', 'encode', tool, ext, args,
            source=pcm_name(master, '58.0'), group=group)
    for key, (tool, ext, args) in NEGATIVE_ENCODINGS.items():
        add(f'M1-58.0s-{key}', 'excluded_format', 'M1', '58.0', 'encode', tool, ext, args,
            source=pcm_name('M1', '58.0'), group=key)
    # 두 개의 AAC audio track: 같은 PCM을 두 번 입력해 각각 track으로 mux한다.
    add('M1-58.0s-neg_two_aac_tracks', 'excluded_format', 'M1', '58.0', 'encode', 'container', 'm4a',
        ['-map', '0:a', '-map', '1:a', '-c:a', 'aac', '-b:a', '128k', '-f', 'ipod'],
        source=pcm_name('M1', '58.0'), group='neg_multi_audio_track', inputs=2)
    derived = [
        ('neg_zero_byte_mp3', 'mp3', 'zero_byte', None),
        ('neg_zero_byte_m4a', 'm4a', 'zero_byte', None),
        ('neg_truncated50_mp3', 'mp3', 'truncate_half', 'fixtures/M1-58.0s-mp3_cbr128.mp3'),
        ('neg_truncated50_m4a', 'm4a', 'truncate_half', 'fixtures/M1-58.0s-aac_lc_128k.m4a'),
        ('neg_random_bytes_mp3', 'mp3', 'random_bytes', None),
        ('neg_spoof_wav_as_mp3', 'mp3', 'copy', 'fixtures/M1-58.0s-neg_wav_pcm16.wav'),
        ('neg_spoof_m4a_as_mp3', 'mp3', 'copy', 'fixtures/M1-58.0s-aac_lc_128k.m4a'),
    ]
    for fid, ext, op, src in derived:
        add(fid, 'excluded_format', None, None, 'derived', 'container', ext, None, group=fid,
            extra={'derive_op': op, 'derive_source': src})
    # 10MiB 경계 decoder 입력. HTTP/multipart 제한 검증이 아니다.
    for size in SIZE_BOUNDARY_BYTES:
        add(f'size_{size}_mp3', 'size_boundary_decoder_input_only', 'M1', '60.0', 'derived', 'container', 'mp3', None,
            group='mp3', extra={'derive_op': 'id3v2_padding_prepend', 'target_bytes': size,
                                'derive_source': 'fixtures/size-base-M1-60.0s-mp3_cbr320.mp3'})
        add(f'size_{size}_m4a', 'size_boundary_decoder_input_only', 'M1', '60.0', 'derived', 'container', 'm4a', None,
            group='m4a_aac_lc', extra={'derive_op': 'trailing_free_box_append', 'target_bytes': size,
                                       'derive_source': 'fixtures/size-base-M1-60.0s-aac_lc_256k.m4a'})
    add('size-base-M1-60.0s-mp3_cbr320', 'size_boundary_base', 'M1', '60.0', 'encode', 'container', 'mp3',
        ['-c:a', 'libmp3lame', '-b:a', '320k', '-id3v2_version', '0', '-write_id3v1', '0', '-f', 'mp3'],
        source=pcm_name('M1', '60.0'), group='mp3')
    add('size-base-M1-60.0s-aac_lc_256k', 'size_boundary_base', 'M1', '60.0', 'encode', 'container', 'm4a',
        ENCODINGS['aac_lc_256k'][2], source=pcm_name('M1', '60.0'), group='m4a_aac_lc')
    # 작은 파일 크기로 큰 PCM을 만드는 decode bomb: 30분, 48 kHz stereo, 32 kbps CBR.
    add('decode_bomb_30min_mp3', 'decode_bomb', 'M2', '1800.0', 'encode', 'container', 'mp3',
        ['-t', '1800', '-c:a', 'libmp3lame', '-b:a', '32k', '-f', 'mp3'],
        source=pcm_name('M2', '60.0'), group='mp3', extra={'input_args': ['-stream_loop', '-1']})
    # 의존 순서: 파생 fixture는 원본 encode 이후에 실행한다.
    order = {'pcm': 0, 'encode': 1, 'derived': 2}
    plan.sort(key=lambda row: (order[row['kind']], row['derive_op'] == 'copy' if 'derive_op' in row else False))
    return plan


# ---------------------------------------------------------------- synth (numpy)

def synthesize_master(sample_rate, seed=MASTER_SEED, seconds=MASTER_SECONDS):
    """결정적 합성 음악: 화성 진행 + 타악 패턴. 반환 shape=(frames, 2) float32."""
    import numpy as np

    rng = np.random.default_rng(seed)
    frames = seconds * sample_rate
    t = np.arange(frames, dtype=np.float64) / sample_rate
    left = np.zeros(frames)
    right = np.zeros(frames)
    bpm = 120.0
    beat = 60.0 / bpm
    # C - G - Am - F, 각 2초. 근음/3음/5음 + 배음 감쇠.
    chords = [(261.63, 329.63, 392.00), (196.00, 246.94, 293.66), (220.00, 261.63, 329.63), (174.61, 220.00, 261.63)]
    chord_seconds = 2.0
    for index in range(int(np.ceil(seconds / chord_seconds))):
        start = int(index * chord_seconds * sample_rate)
        end = min(int((index + 1) * chord_seconds * sample_rate), frames)
        if start >= frames:
            break
        local = t[start:end] - t[start]
        envelope = np.minimum(1.0, local / 0.02) * np.exp(-local * 0.6)
        for voice, frequency in enumerate(chords[index % 4]):
            tone = sum(np.sin(2 * np.pi * frequency * h * local) / h for h in (1, 2, 3, 4))
            pan = (voice - 1) * 0.35
            left[start:end] += tone * envelope * 0.12 * (1 - pan)
            right[start:end] += tone * envelope * 0.12 * (1 + pan)
        bass = np.sin(2 * np.pi * chords[index % 4][0] / 2 * local) * envelope * 0.2
        left[start:end] += bass
        right[start:end] += bass
    # 타악: kick(매 박), snare(2·4박 noise), hi-hat(8분음표 high-pass noise). noise는 seed 고정.
    step = beat / 2
    for index in range(int(seconds / step)):
        start = int(index * step * sample_rate)
        length = min(int(0.25 * sample_rate), frames - start)
        if length <= 0:
            break
        local = np.arange(length) / sample_rate
        if index % 2 == 0:
            sweep = 2 * np.pi * (50 * local + 60 * (1 - np.exp(-local * 30)) / 30)
            kick = np.sin(sweep) * np.exp(-local * 18) * 0.5
            left[start:start + length] += kick
            right[start:start + length] += kick
        if index % 4 == 2:
            snare = rng.standard_normal(length) * np.exp(-local * 25) * 0.18
            left[start:start + length] += snare * 0.9
            right[start:start + length] += snare * 1.1
        noise = rng.standard_normal(length)
        hat = np.diff(noise, prepend=0.0) * np.exp(-local * 80) * 0.05
        left[start:start + length] += hat * 0.7
        right[start:start + length] += hat * 1.3
    stereo = np.stack([left, right], axis=1)
    stereo *= 0.5 / np.max(np.abs(stereo))  # 코덱 clipping 방지용 고정 peak
    return stereo.astype(np.float32)


def run_synth(root):
    import numpy as np
    import soundfile as sf

    (root / 'pcm').mkdir(parents=True, exist_ok=True)
    (root / 'fixtures').mkdir(parents=True, exist_ok=True)
    produced = {}
    masters = {'M1': synthesize_master(44_100), 'M2': synthesize_master(48_000)}
    masters['M3'] = masters['M1'].mean(axis=1, keepdims=True).astype(np.float32)
    for master, data in masters.items():
        rate = MASTERS[master][0]
        labels = LENGTHS + EXTRA_PCM_LENGTHS if master != 'M3' else ('58.0',)
        for label in labels:
            frames = _length_samples(label, rate)
            path = root / pcm_name(master, label)
            sf.write(str(path), data[:frames], rate, subtype='FLOAT', format='WAV')
            produced[str(path)] = frames
    for row in fixture_plan():
        if row['kind'] == 'pcm':
            target = root / row['filename']
            target.write_bytes((root / row['source_pcm']).read_bytes())
    print(f'synth: {len(produced)} PCM WAV written', flush=True)


# ---------------------------------------------------------------- encode (stdlib)

def ffmpeg_version(ffmpeg):
    out = subprocess.run([ffmpeg, '-hide_banner', '-version'], capture_output=True, text=True, check=True).stdout
    return out.splitlines()[0]


def build_ffmpeg_command(ffmpeg, row):
    command = [ffmpeg] + _COMMON
    for _ in range(row.get('inputs') or 1):
        command += list(row.get('input_args') or []) + ['-i', row['source_pcm']]
    return command + list(row['ffmpeg_output_args']) + [row['filename']]


def id3v2_padding_tag(total_tag_bytes):
    """ID3v2.4 header + zero padding만 가진 태그(spec상 유효한 padding)."""
    body = total_tag_bytes - 10
    if body < 0 or body >= 1 << 28:
        raise ValueError('ID3 padding size out of range')
    syncsafe = bytes(((body >> shift) & 0x7F) for shift in (21, 14, 7, 0))
    return b'ID3\x04\x00\x00' + syncsafe + bytes(body)


def free_box(total_bytes):
    if total_bytes < 8 or total_bytes >= 1 << 32:
        raise ValueError('free box size out of range')
    return struct.pack('>I4s', total_bytes, b'free') + bytes(total_bytes - 8)


def derive(root, row):
    target = root / row['filename']
    op = row['derive_op']
    if op == 'zero_byte':
        target.write_bytes(b'')
    elif op == 'random_bytes':
        target.write_bytes(random.Random(MASTER_SEED).randbytes(100_000))
    elif op == 'copy':
        target.write_bytes((root / row['derive_source']).read_bytes())
    elif op == 'truncate_half':
        data = (root / row['derive_source']).read_bytes()
        target.write_bytes(data[:len(data) // 2])
    elif op == 'id3v2_padding_prepend':
        data = (root / row['derive_source']).read_bytes()
        target.write_bytes(id3v2_padding_tag(row['target_bytes'] - len(data)) + data)
    elif op == 'trailing_free_box_append':
        data = (root / row['derive_source']).read_bytes()
        target.write_bytes(data + free_box(row['target_bytes'] - len(data)))
    else:
        raise ValueError(f'unknown derive op {op}')
    if 'target_bytes' in row and target.stat().st_size != row['target_bytes']:
        raise RuntimeError(f"{row['id']}: size {target.stat().st_size} != {row['target_bytes']}")


def run_encode(root, tool, ffmpeg):
    log = {'tool': tool, 'ffmpeg': ffmpeg, 'ffmpeg_version': ffmpeg_version(ffmpeg), 'results': {}}
    for row in fixture_plan():
        if row['tool'] != tool or row['kind'] == 'pcm':
            continue
        if row['kind'] == 'derived':
            derive(root, row)
            log['results'][row['id']] = {'returncode': 0, 'command': ['python', 'derive', row['derive_op']]}
            continue
        command = build_ffmpeg_command(ffmpeg, row)
        completed = subprocess.run(command, cwd=root, capture_output=True, text=True)
        log['results'][row['id']] = {'returncode': completed.returncode, 'stderr': completed.stderr[-2000:],
                                     'command': ['ffmpeg'] + command[1:]}
        print(f"encode {row['id']}: rc={completed.returncode}", flush=True)
    path = root / f'encode-log-{tool}.json'
    path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding='utf-8')


# ---------------------------------------------------------------- identification (stdlib)

_CONTAINER_BOXES = {b'moov', b'trak', b'mdia', b'minf', b'stbl', b'edts', b'udta', b'mvex', b'moof', b'traf', b'dinf'}


def walk_boxes(data, start=0, end=None, depth=0):
    """ISO BMFF box 트리를 (type, offset, size, children) 목록으로 반환한다. 손상 시 'truncated' 표시."""
    end = len(data) if end is None else end
    boxes = []
    offset = start
    while offset + 8 <= end:
        size, kind = struct.unpack('>I4s', data[offset:offset + 8])
        header = 8
        if size == 1:
            if offset + 16 > end:
                boxes.append({'type': kind.decode('latin-1'), 'offset': offset, 'size': None, 'truncated': True})
                break
            size = struct.unpack('>Q', data[offset + 8:offset + 16])[0]
            header = 16
        elif size == 0:
            size = end - offset
        if size < header:
            boxes.append({'type': kind.decode('latin-1'), 'offset': offset, 'size': size, 'invalid': True})
            break
        box = {'type': kind.decode('latin-1'), 'offset': offset, 'size': size}
        if offset + size > end:
            box['truncated'] = True
        body_end = min(offset + size, end)
        if kind in _CONTAINER_BOXES and depth < 8:
            box['children'] = walk_boxes(data, offset + header, body_end, depth + 1)
        elif kind == b'stsd' and depth < 8:
            box['children'] = walk_boxes(data, offset + header + 8, body_end, depth + 1)
        elif kind in (b'mp4a', b'alac', b'enca') and depth < 8:
            box['children'] = walk_boxes(data, offset + header + 28, body_end, depth + 1)
        box['_body'] = (offset + header, body_end)
        boxes.append(box)
        if box.get('truncated'):
            break
        offset += size
    return boxes


def _find(boxes, path):
    found = []
    for box in boxes:
        if box['type'] == path[0]:
            if len(path) == 1:
                found.append(box)
            else:
                found.extend(_find(box.get('children', []), path[1:]))
    return found


def _read_descriptor_length(data, position):
    length = 0
    for _ in range(4):
        byte = data[position]
        position += 1
        length = (length << 7) | (byte & 0x7F)
        if not byte & 0x80:
            break
    return length, position


def esds_audio_specific_config(data, esds_box):
    """esds → DecoderSpecificInfo(0x05) 바이트를 찾는다."""
    start, end = esds_box['_body']
    position = start + 4  # version/flags
    while position < end:
        tag = data[position]
        length, body = _read_descriptor_length(data, position + 1)
        if tag == 0x03:
            position = body + 3
            continue
        if tag == 0x04:
            position = body + 13
            continue
        if tag == 0x05:
            return data[body:body + length]
        position = body + length
    return None


_AAC_RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350]


class _Bits:
    def __init__(self, data):
        self.data, self.position = data, 0

    def read(self, count):
        value = 0
        for _ in range(count):
            byte = self.data[self.position // 8] if self.position // 8 < len(self.data) else 0
            value = (value << 1) | ((byte >> (7 - self.position % 8)) & 1)
            self.position += 1
        return value

    def remaining(self):
        return len(self.data) * 8 - self.position


def parse_audio_specific_config(asc):
    """ISO 14496-3 AudioSpecificConfig에서 AOT·core rate·SBR/PS 신호를 해석한다."""
    bits = _Bits(asc)

    def object_type():
        aot = bits.read(5)
        return 32 + bits.read(6) if aot == 31 else aot

    def rate():
        index = bits.read(4)
        return bits.read(24) if index == 15 else (_AAC_RATES[index] if index < len(_AAC_RATES) else None)

    aot = object_type()
    core_rate = rate()
    channel_config = bits.read(4)
    result = {'asc_hex': asc.hex(), 'audio_object_type': aot, 'core_sample_rate': core_rate,
              'channel_configuration': channel_config, 'sbr_signaled': False, 'ps_signaled': False,
              'signaling': None, 'extension_sample_rate': None, 'base_object_type': aot}
    if aot in (5, 29):
        result.update(sbr_signaled=True, ps_signaled=aot == 29, signaling='explicit_hierarchical')
        result['extension_sample_rate'] = rate()
        result['base_object_type'] = object_type()
    elif aot == 2 and bits.remaining() >= 16:
        # backward-compatible explicit signaling: GASpecificConfig 3bit 이후 sync 0x2b7
        bits.read(3)
        if bits.remaining() >= 16:
            sync = bits.read(11)
            if sync == 0x2B7:
                ext = object_type()
                if ext == 5 and bits.read(1):
                    result.update(sbr_signaled=True, signaling='explicit_backward_compatible')
                    result['extension_sample_rate'] = rate()
                    if bits.remaining() >= 12 and bits.read(11) == 0x548 and bits.read(1):
                        result['ps_signaled'] = True
    return result


def classify_aac_profile(asc_info):
    if asc_info is None:
        return None
    if asc_info['ps_signaled']:
        return 'HE-AAC v2'
    if asc_info['sbr_signaled']:
        return 'HE-AAC v1'
    return {2: 'AAC-LC', 1: 'AAC Main', 4: 'AAC LTP', 23: 'AAC-LD', 39: 'AAC-ELD'}.get(
        asc_info['audio_object_type'], f"AOT {asc_info['audio_object_type']}")


def inspect_mp4(data):
    boxes = walk_boxes(data)
    top = [box['type'] for box in boxes]
    moov = _find(boxes, ['moov'])
    tracks = []
    for trak in _find(boxes, ['moov', 'trak']):
        hdlr_boxes = _find([trak], ['trak', 'mdia', 'hdlr'])
        handler = None
        if hdlr_boxes:
            body = hdlr_boxes[0]['_body'][0]
            handler = data[body + 8:body + 12].decode('latin-1')
        stsd = _find([trak], ['trak', 'mdia', 'minf', 'stbl', 'stsd'])
        entries = [child['type'] for child in stsd[0].get('children', [])] if stsd else []
        asc_info = None
        esds = _find([trak], ['trak', 'mdia', 'minf', 'stbl', 'stsd', 'mp4a', 'esds'])
        if esds:
            asc = esds_audio_specific_config(data, esds[0])
            asc_info = parse_audio_specific_config(asc) if asc else None
        edit_list = []
        for elst in _find([trak], ['trak', 'edts', 'elst']):
            body = elst['_body'][0]
            version = data[body]
            count = struct.unpack('>I', data[body + 4:body + 8])[0]
            position = body + 8
            for _ in range(min(count, 16)):
                if version == 1:
                    duration, media_time = struct.unpack('>Qq', data[position:position + 16])
                    position += 20
                else:
                    duration, media_time = struct.unpack('>Ii', data[position:position + 8])
                    position += 12
                edit_list.append({'segment_duration': duration, 'media_time': media_time})
        mdhd = _find([trak], ['trak', 'mdia', 'mdhd'])
        timescale = media_duration = None
        if mdhd:
            body = mdhd[0]['_body'][0]
            if data[body] == 1:
                timescale, media_duration = struct.unpack('>IQ', data[body + 20:body + 32])
            else:
                timescale, media_duration = struct.unpack('>II', data[body + 12:body + 20])
        tracks.append({'handler': handler, 'sample_entries': entries, 'asc': asc_info,
                       'aac_profile': classify_aac_profile(asc_info), 'edit_list': edit_list,
                       'mdhd_timescale': timescale, 'mdhd_duration': media_duration})
    audio = [track for track in tracks if track['handler'] == 'soun']
    fragmented = 'moof' in top or bool(_find(boxes, ['moov', 'mvex']))
    ftyp = _find(boxes, ['ftyp'])
    brand = data[ftyp[0]['_body'][0]:ftyp[0]['_body'][0] + 4].decode('latin-1') if ftyp else None
    return {'top_level_boxes': top, 'major_brand': brand, 'has_moov': bool(moov), 'fragmented': fragmented,
            'has_moof': 'moof' in top, 'has_mvex': bool(_find(boxes, ['moov', 'mvex'])),
            'truncated': any(box.get('truncated') or box.get('invalid') for box in boxes),
            'track_count': len(tracks), 'audio_track_count': len(audio), 'tracks': tracks}


def _id3v2_size(data):
    if data[:3] == b'ID3' and len(data) >= 10:
        size = 0
        for byte in data[6:10]:
            size = (size << 7) | (byte & 0x7F)
        return 10 + size + (10 if data[5] & 0x10 else 0)
    return 0


def inspect_mp3_header(data):
    """첫 MPEG audio frame과 Xing/Info + LAME tag(encoder delay/padding)를 해석한다."""
    offset = _id3v2_size(data)
    result = {'id3v2_bytes': offset, 'first_frame_offset': None, 'xing_tag': None, 'lame_tag': None,
              'encoder_delay_samples': None, 'encoder_padding_samples': None}
    limit = min(len(data) - 4, offset + 65536)
    while offset < limit:
        if data[offset] == 0xFF and (data[offset + 1] & 0xE0) == 0xE0:
            break
        offset += 1
    else:
        return result
    header = struct.unpack('>I', data[offset:offset + 4])[0]
    version_bits = (header >> 19) & 3
    layer_bits = (header >> 17) & 3
    channel_mode = (header >> 6) & 3
    if layer_bits != 1:  # Layer III만 해석
        return result
    result['first_frame_offset'] = offset
    mpeg1 = version_bits == 3
    side_info = (32 if channel_mode != 3 else 17) if mpeg1 else (17 if channel_mode != 3 else 9)
    xing_at = offset + 4 + side_info
    tag = data[xing_at:xing_at + 4]
    if tag in (b'Xing', b'Info'):
        flags = struct.unpack('>I', data[xing_at + 4:xing_at + 8])[0]
        position = xing_at + 8
        frames = None
        if flags & 1:
            frames = struct.unpack('>I', data[position:position + 4])[0]
            position += 4
        if flags & 2:
            position += 4
        if flags & 4:
            position += 100
        if flags & 8:
            position += 4
        result['xing_tag'] = {'tag': tag.decode(), 'vbr': tag == b'Xing', 'frames': frames}
        encoder = data[position:position + 9]
        if len(data) >= position + 24 and encoder[:4] in (b'LAME', b'Lavc', b'Lavf', b'L3.9', b'GOGO'):
            delay_padding = data[position + 21:position + 24]
            result['lame_tag'] = {'encoder': encoder.decode('latin-1', 'replace').rstrip('\x00 ')}
            result['encoder_delay_samples'] = (delay_padding[0] << 4) | (delay_padding[1] >> 4)
            result['encoder_padding_samples'] = ((delay_padding[1] & 0x0F) << 8) | delay_padding[2]
    return result


def sniff_magic(data):
    if not data:
        return 'empty'
    if data[:4] == b'RIFF' and data[8:12] == b'WAVE':
        return 'wav'
    if data[4:8] == b'ftyp':
        return 'iso_bmff'
    if data[:3] == b'ID3':
        return 'id3_mp3'
    if len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xF6) == 0xF0:
        return 'adts_aac'
    if len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        return 'mpeg_audio'
    return 'unknown'


def run_ffprobe(ffprobe, path):
    completed = subprocess.run(
        [ffprobe, '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)],
        capture_output=True, text=True)
    parsed = None
    if completed.returncode == 0 and completed.stdout.strip():
        parsed = json.loads(completed.stdout)
    return {'returncode': completed.returncode, 'stderr': completed.stderr.strip()[-500:], 'json': parsed}


def summarize_ffprobe(probe):
    """ffprobe JSON에서 container/codec 식별 필드를 추출한다."""
    data = probe.get('json')
    if probe['returncode'] != 0 or not data:
        return {'ok': False, 'error': probe.get('stderr') or 'ffprobe_failed'}
    fmt = data.get('format', {})
    audio = [s for s in data.get('streams', []) if s.get('codec_type') == 'audio']
    first = audio[0] if audio else {}

    def number(value, kind=float):
        try:
            return kind(value)
        except (TypeError, ValueError):
            return None

    return {
        'ok': True, 'format_name': fmt.get('format_name'), 'format_duration': number(fmt.get('duration')),
        'format_bit_rate': number(fmt.get('bit_rate'), int), 'audio_stream_count': len(audio),
        'codec_name': first.get('codec_name'), 'profile': first.get('profile'),
        'sample_rate': number(first.get('sample_rate'), int), 'channels': first.get('channels'),
        'bit_rate': number(first.get('bit_rate'), int), 'stream_duration': number(first.get('duration')),
        'stream_duration_ts': number(first.get('duration_ts'), int), 'time_base': first.get('time_base'),
        'start_time': number(first.get('start_time')), 'start_pts': number(first.get('start_pts'), int),
        'nb_frames': number(first.get('nb_frames'), int), 'codec_tag_string': first.get('codec_tag_string'),
    }


def classify(magic, ffprobe_summary, mp4=None, extension=None):
    """서버 협의 013 관점의 형식 분류. 정책 결정이 아니라 식별 결과다."""
    if magic == 'empty':
        return 'empty_file'
    if not ffprobe_summary.get('ok') or not ffprobe_summary.get('sample_rate') or not ffprobe_summary.get('channels'):
        # ffprobe가 format만 추정하고 유효한 stream parameter를 얻지 못한 경우도 식별 실패로 본다.
        return 'unidentified_or_corrupt'
    names = (ffprobe_summary.get('format_name') or '').split(',')
    codec = ffprobe_summary.get('codec_name')
    label = None
    if 'mp3' in names and codec == 'mp3':
        label = 'mp3'
    elif 'wav' in names:
        label = 'wav'
    elif 'aac' in names:
        label = 'adts_aac_raw'
    elif 'mov' in names or 'mp4' in names or 'm4a' in names:
        if mp4 and mp4['fragmented']:
            label = 'fragmented_mp4'
        elif mp4 and mp4['audio_track_count'] > 1:
            label = 'mp4_multi_audio_track'
        elif codec == 'alac':
            label = 'm4a_alac'
        elif codec == 'aac':
            profile = mp4['tracks'][0]['aac_profile'] if mp4 and mp4['tracks'] else None
            label = {'AAC-LC': 'm4a_aac_lc', 'HE-AAC v1': 'm4a_he_aac_v1', 'HE-AAC v2': 'm4a_he_aac_v2',
                     'AAC-LD': 'm4a_aac_ld'}.get(profile, f'm4a_aac_other:{profile}')
        else:
            label = f'mp4_other:{codec}'
    else:
        label = f'other:{ffprobe_summary.get("format_name")}:{codec}'
    if extension and label:
        expected = {'mp3': ('mp3',), 'm4a': ('m4a_', 'fragmented_mp4', 'mp4_'), 'wav': ('wav',), 'aac': ('adts_aac_raw',)}
        prefixes = expected.get(extension.lower())
        if prefixes and not label.startswith(prefixes):
            return f'extension_mismatch:{extension}->{label}'
    return label


def identify(path, ffprobe):
    data = Path(path).read_bytes()
    magic = sniff_magic(data)
    probe = run_ffprobe(ffprobe, path)
    summary = summarize_ffprobe(probe)
    mp4 = inspect_mp4(data) if magic == 'iso_bmff' else None
    mp3 = inspect_mp3_header(data) if magic in ('id3_mp3', 'mpeg_audio') else None
    if mp4 is not None:
        for track in mp4['tracks']:
            track.pop('_body', None)
    return {'magic': magic, 'ffprobe': summary, 'mp4': mp4, 'mp3': mp3,
            'classification': classify(magic, summary, mp4, Path(path).suffix.lstrip('.'))}


def sha256_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def sbr_ps_evidence(identification):
    mp4 = identification.get('mp4') or {}
    tracks = mp4.get('tracks') or []
    asc = tracks[0]['asc'] if tracks else None
    if asc is None:
        return None
    probe = identification['ffprobe']
    return {
        'asc_hex': asc['asc_hex'], 'audio_object_type': asc['audio_object_type'],
        'base_object_type': asc['base_object_type'], 'signaling': asc['signaling'],
        'sbr_signaled': asc['sbr_signaled'], 'ps_signaled': asc['ps_signaled'],
        'asc_core_sample_rate': asc['core_sample_rate'], 'asc_extension_sample_rate': asc['extension_sample_rate'],
        'asc_channel_configuration': asc['channel_configuration'],
        'ffprobe_profile': probe.get('profile'), 'ffprobe_output_sample_rate': probe.get('sample_rate'),
        'ffprobe_output_channels': probe.get('channels'),
        'output_rate_doubles_core_rate': (probe.get('sample_rate') is not None and asc['core_sample_rate'] is not None
                                          and probe['sample_rate'] == 2 * asc['core_sample_rate']),
    }


def run_manifest(root, ffprobe, output):
    plan = fixture_plan()
    logs = {}
    for tool in ('container', 'host'):
        path = root / f'encode-log-{tool}.json'
        if path.is_file():
            logs[tool] = json.loads(path.read_text(encoding='utf-8'))
    ffprobe_version = subprocess.run([ffprobe, '-hide_banner', '-version'], capture_output=True, text=True).stdout.splitlines()[0]
    entries = []
    for row in plan:
        path = root / row['filename']
        tool_log = logs.get(row['tool']) if row['tool'] in logs else None
        result = (tool_log or {}).get('results', {}).get(row['id'])
        entry = {key: row[key] for key in ('id', 'role', 'master', 'intended_length', 'format_group', 'filename')}
        entry['master_seed'] = MASTER_SEED if row['master'] else None
        if row['kind'] == 'pcm':
            entry['generator'] = {'tool': 'numpy+soundfile (scripts/datasets/generate_audio_format_fixtures.py synth)',
                                  'args': 'float32 PCM WAV cut of master, no resampling'}
        elif row['kind'] == 'derived':
            entry['generator'] = {'tool': 'python stdlib derive', 'op': row['derive_op'],
                                  'source': row.get('derive_source'), 'target_bytes': row.get('target_bytes')}
        else:
            entry['generator'] = {'tool': 'ffmpeg', 'version': (tool_log or {}).get('ffmpeg_version'),
                                  'where': 'docker image nsu-capstone-ai:dev' if row['tool'] == 'container'
                                  else 'Windows host ffmpeg (gyan.dev full build, aac_mf=MediaFoundation)',
                                  'args': (result or {}).get('command')}
        if row['source_pcm']:
            rate = MASTERS[row['master']][0]
            if row['role'] == 'decode_bomb':
                entry['source_pcm_samples'] = 1800 * rate
            else:
                entry['source_pcm_samples'] = _length_samples(row['intended_length'], rate)
            entry['source_pcm_seconds'] = entry['source_pcm_samples'] / rate
            entry['source_sample_rate'] = rate
            entry['source_channels'] = MASTERS[row['master']][1]
            entry['source_pcm_file'] = row['source_pcm']
        elif row.get('derive_source'):
            entry['derived_from'] = row['derive_source']
        if not path.is_file() or (result is not None and result['returncode'] != 0):
            entry['generated'] = False
            entry['not_generated_reason'] = ((result or {}).get('stderr') or 'encode stage not run for this tool')
            entries.append(entry)
            continue
        identification = identify(path, ffprobe)
        probe = identification['ffprobe']
        mp3 = identification['mp3'] or {}
        mp4 = identification['mp4'] or {}
        first_track = (mp4.get('tracks') or [{}])[0]
        edit = first_track.get('edit_list') or []
        entry.update({
            'generated': True, 'file_size_bytes': path.stat().st_size, 'sha256': sha256_file(path),
            'magic': identification['magic'], 'classification': identification['classification'],
            'container_format_name': probe.get('format_name'), 'codec': probe.get('codec_name'),
            'profile': probe.get('profile'), 'sample_rate': probe.get('sample_rate'),
            'channels': probe.get('channels'), 'bit_rate': probe.get('bit_rate'),
            'format_bit_rate': probe.get('format_bit_rate'), 'audio_stream_count': probe.get('audio_stream_count'),
            'container_duration_seconds': probe.get('format_duration'),
            'stream_duration_seconds': probe.get('stream_duration'), 'stream_duration_ts': probe.get('stream_duration_ts'),
            'time_base': probe.get('time_base'), 'start_time': probe.get('start_time'),
            'nb_frames': probe.get('nb_frames'), 'sbr_ps_evidence': sbr_ps_evidence(identification),
            'encoder_delay_padding': {
                'mp3_lame_tag_delay_samples': mp3.get('encoder_delay_samples'),
                'mp3_lame_tag_padding_samples': mp3.get('encoder_padding_samples'),
                'mp3_xing_tag': mp3.get('xing_tag'), 'mp3_id3v2_bytes': mp3.get('id3v2_bytes'),
                'mp4_edit_list': edit, 'mp4_mdhd_timescale': first_track.get('mdhd_timescale'),
                'mp4_mdhd_duration': first_track.get('mdhd_duration'),
            },
            'mp4_structure': {k: mp4.get(k) for k in ('top_level_boxes', 'major_brand', 'fragmented', 'has_moof',
                                                      'has_mvex', 'truncated', 'audio_track_count')} if mp4 else None,
            'ffprobe_error': None if probe.get('ok') else probe.get('error'),
        })
        entries.append(entry)
    planned = len(plan) + len(NOT_GENERATED)
    generated = sum(1 for entry in entries if entry.get('generated'))
    manifest = {
        'schema_version': SCHEMA_VERSION,
        'dataset_id': 'audio-format-decoding-validation-synthetic-v1',
        'synthetic_only': True,
        'note': '합성 신호 fixture. 실제 음악 검증 결과가 아니다. 음원 파일은 Git에 포함하지 않는다.',
        'fixture_root': root.as_posix(), 'master_seed': MASTER_SEED,
        'masters': {k: {'sample_rate': v[0], 'channels': v[1], 'description': v[2]} for k, v in MASTERS.items()},
        'identification_tool': {'ffprobe_version': ffprobe_version},
        'counts': {'planned': planned, 'generated': generated, 'not_generated': planned - generated},
        'not_generated': NOT_GENERATED + [
            {'id': entry['id'], 'status': 'FAILED', 'reason': entry['not_generated_reason']}
            for entry in entries if not entry.get('generated')],
        'fixtures': entries,
    }
    validate_manifest(manifest)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + '\n', encoding='utf-8', newline='\n')
    print(f'manifest: planned={planned} generated={generated} → {output}', flush=True)
    return manifest


REQUIRED_FIXTURE_KEYS = ('id', 'role', 'filename', 'generated', 'generator')
REQUIRED_GENERATED_KEYS = ('file_size_bytes', 'sha256', 'classification', 'container_format_name', 'codec',
                           'sample_rate', 'channels', 'container_duration_seconds', 'encoder_delay_padding')


def validate_manifest(manifest):
    """manifest schema 최소 검사. 위반 시 ValueError."""
    for key in ('schema_version', 'dataset_id', 'synthetic_only', 'counts', 'not_generated', 'fixtures'):
        if key not in manifest:
            raise ValueError(f'manifest missing {key}')
    if manifest['synthetic_only'] is not True:
        raise ValueError('manifest must declare synthetic_only')
    ids = set()
    for entry in manifest['fixtures']:
        for key in REQUIRED_FIXTURE_KEYS:
            if key not in entry:
                raise ValueError(f"fixture missing {key}: {entry.get('id')}")
        if entry['id'] in ids:
            raise ValueError(f"duplicate fixture id {entry['id']}")
        ids.add(entry['id'])
        if entry['generated']:
            for key in REQUIRED_GENERATED_KEYS:
                if key not in entry:
                    raise ValueError(f"generated fixture missing {key}: {entry['id']}")
            if len(entry['sha256']) != 64:
                raise ValueError(f"bad sha256: {entry['id']}")
    counts = manifest['counts']
    if counts['generated'] != sum(1 for e in manifest['fixtures'] if e['generated']):
        raise ValueError('generated count mismatch')
    if counts['planned'] != counts['generated'] + counts['not_generated']:
        raise ValueError('planned count mismatch')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('synth', 'encode', 'manifest'))
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--tool', choices=('container', 'host'), default='container')
    parser.add_argument('--ffmpeg', default='ffmpeg')
    parser.add_argument('--ffprobe', default='ffprobe')
    parser.add_argument('--output', type=Path, default=Path('docs/experiments/audio-format-decoding-validation/manifest.json'))
    args = parser.parse_args(argv)
    if 'datasets' not in args.root.parts:
        parser.error('fixture root는 Git 제외 datasets/ 아래여야 합니다')
    args.root.mkdir(parents=True, exist_ok=True)
    (args.root / 'fixtures').mkdir(exist_ok=True)
    if args.stage == 'synth':
        run_synth(args.root)
    elif args.stage == 'encode':
        run_encode(args.root, args.tool, args.ffmpeg)
    else:
        run_manifest(args.root, args.ffprobe, args.output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
