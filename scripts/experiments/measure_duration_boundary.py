"""56·60초 경계 근처 MP3의 decoder 반환 길이를 측정한다(모델 로드 없음).

generate: 원본 WAV를 정확한 샘플 수로 자르거나 이어 붙인 뒤 ffmpeg(libmp3lame)로 MP3 변형을 만든다.
measure: 각 MP3의 프레임 기준 길이, LAME 태그의 encoder delay·padding, 실제 decoder(torchaudio) 반환 길이,
기존 56~60초 검증(_validate_duration_frames) 결과를 JSON으로 남긴다.

허용 오차나 무음 padding은 적용하지 않는다. 측정만 한다.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

LENGTHS = ('55.95', '56.00', '56.05', '59.95', '60.00', '60.05')
SOURCE_RATE = 44_100
# (이름, MPEG 버전, 샘플레이트, CBR bitrate)
LAYOUTS = (('mpeg1', 'MPEG-1', 44_100, '128k'), ('mpeg2', 'MPEG-2', 24_000, '64k'), ('mpeg25', 'MPEG-2.5', 12_000, '32k'))
ENCODINGS = (('cbr', False), ('cbr', True), ('vbr', False), ('vbr', True))  # (방식, Xing/Info 생략)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def exact_samples(seconds, rate):
    value = Fraction(seconds) * rate
    if value.denominator != 1:
        raise ValueError(f'{seconds}s is not an integer sample count at {rate} Hz')
    return int(value)


def variant_name(seconds, layout, encoding, no_header):
    return f'{seconds}s-{layout}-{encoding}{"-noxing" if no_header else ""}'


def generate(source, out):
    import numpy
    import soundfile

    out.mkdir(parents=True, exist_ok=True)
    data, rate = soundfile.read(source, dtype='float32', always_2d=True)
    if rate != SOURCE_RATE:
        raise ValueError('source sample rate must be 44100')
    manifest = {'source': {'file': Path(source).name, 'sha256': sha256(source), 'frames': len(data),
                           'sample_rate': rate, 'channels': data.shape[1]},
                'method': ('원본 앞에서부터 정확한 샘플 수만큼 자른다. 원본보다 길면 원본 처음부터 이어 붙인다'
                           '(이음매가 생긴다). 그 뒤 ffmpeg libmp3lame로 인코딩한다.'),
                'ffmpeg': subprocess.run(['ffmpeg', '-version'], capture_output=True, text=True,
                                         check=True).stdout.splitlines()[0],
                'files': []}
    for seconds in LENGTHS:
        frames = exact_samples(seconds, SOURCE_RATE)
        repeats = -(-frames // len(data))
        trimmed = numpy.concatenate([data] * repeats)[:frames]
        wav = out / f'src-{seconds}s.wav'
        soundfile.write(wav, trimmed, SOURCE_RATE, subtype='FLOAT')
        for layout, _, rate_out, bitrate in LAYOUTS:
            # 리샘플된 원본 길이를 MP3와 같은 ffmpeg 리샘플러로 따로 기록한다.
            resampled = out / f'src-{seconds}s-{rate_out}.wav'
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', str(wav), '-ar', str(rate_out),
                            '-c:a', 'pcm_f32le', str(resampled)], check=True)
            for encoding, no_header in ENCODINGS:
                name = variant_name(seconds, layout, encoding, no_header)
                target = out / f'{name}.mp3'
                quality = ['-b:a', bitrate] if encoding == 'cbr' else ['-q:a', '2']
                subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', str(wav), '-ar', str(rate_out),
                                '-c:a', 'libmp3lame', *quality, *(['-write_xing', '0'] if no_header else []),
                                str(target)], check=True)
                manifest['files'].append({
                    'file': target.name, 'sha256': sha256(target), 'seconds': seconds, 'layout': layout,
                    'encoding': encoding, 'xing_or_info_written': not no_header,
                    'source_frames_44100': frames, 'source_wav_sha256': sha256(wav),
                    'resampled_source_frames': soundfile.info(resampled).frames, 'sample_rate': rate_out})
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def lame_delay_padding(data):
    """첫 프레임의 Xing/Info 뒤 LAME 호환 태그에서 encoder delay·padding을 읽는다."""
    for tag in (b'Xing', b'Info'):
        at = data.find(tag, 0, 4096)
        if at < 0:
            continue
        flags = int.from_bytes(data[at + 4:at + 8], 'big')
        offset = at + 8 + 4 * bool(flags & 1) + 4 * bool(flags & 2) + 100 * bool(flags & 4) + 4 * bool(flags & 8)
        encoder = data[offset:offset + 9].decode('latin-1')
        raw = data[offset + 21:offset + 24]
        return {'tag': tag.decode(), 'encoder': encoder, 'delay': (raw[0] << 4) | (raw[1] >> 4),
                'padding': ((raw[1] & 0x0F) << 8) | raw[2]}
    return None


def classify(row):
    """decoder 반환 길이와 원본 길이의 차이를 원인별로 나눈다."""
    original, decoded = row['original_samples'], row['decoded_samples']
    if decoded == original:
        return 'exact'
    lame = row['lame']
    audio_frames_samples = row['frame_samples'] - (row['samples_per_frame'] if lame else 0)
    if lame is None and decoded == audio_frames_samples:
        return 'untrimmed_encoder_delay_and_padding'
    if lame is None and row['variable_bitrate'] and decoded < original:
        return 'vbr_without_header_decoder_limitation'
    if lame is not None and decoded == audio_frames_samples - lame['delay'] - lame['padding']:
        return 'trimmed_but_resampler_length_differs'
    return 'other'


def measure(directory, output):
    import torchaudio

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.embedding.audio_embedding import _validate_duration_frames
    from app.embedding.mp3_frame_probe import probe_mp3_frames

    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    rows = []
    for item in manifest['files']:
        path = directory / item['file']
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != item['sha256']:
            raise ValueError(f'fixture changed: {item["file"]}')
        info = probe_mp3_frames(data)
        waveform, rate = torchaudio.load(str(path))
        decoded = int(waveform.shape[1])
        try:
            _validate_duration_frames(decoded, rate)
            validation = 'accepted'
        except ValueError as error:
            validation = str(error)
        original = item['resampled_source_frames']
        row = {**item, 'original_samples': original, 'decoded_samples': decoded, 'decoded_sample_rate': rate,
               'difference_samples': decoded - original, 'frame_count': info.frame_count,
               'samples_per_frame': info.samples_per_frame, 'frame_samples': info.total_samples,
               'has_vbr_header': info.has_vbr_header, 'variable_bitrate': info.variable_bitrate,
               'lame': lame_delay_padding(data), 'validation': validation,
               'validation_by_original_length': ('accepted' if 56 * rate <= original <= 60 * rate else
                                                 'out_of_range')}
        row['cause'] = classify(row)
        rows.append(row)
    result = {'source': manifest['source'], 'method': manifest['method'], 'ffmpeg': manifest['ffmpeg'],
              'torchaudio': torchaudio.__version__, 'rows': rows}
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    gen = sub.add_parser('generate')
    gen.add_argument('--source', type=Path, required=True)
    gen.add_argument('--out', type=Path, required=True)
    mea = sub.add_parser('measure')
    mea.add_argument('--dir', type=Path, required=True)
    mea.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == 'generate':
        generate(args.source, args.out)
    else:
        measure(args.dir, args.output)


if __name__ == '__main__':
    main()
