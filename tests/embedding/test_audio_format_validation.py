"""음원 형식 decode 검증 도구의 식별·분류·경계 계산 단위 테스트(모델 불필요)."""

import json
import shutil
import struct
import subprocess

import pytest

from scripts.datasets import generate_audio_format_fixtures as fixtures
from scripts.embedding import validate_audio_format_decoding as harness


def box(kind, payload=b''):
    return struct.pack('>I4s', 8 + len(payload), kind) + payload


def full_box(kind, payload=b'', version=0):
    return box(kind, bytes([version, 0, 0, 0]) + payload)


def esds_with_asc(asc):
    dsi = bytes([0x05, len(asc)]) + asc
    dcd = bytes([0x04, 13 + len(dsi), 0x40, 0x15]) + bytes(11) + dsi
    es = bytes([0x03, 3 + len(dcd), 0, 1, 0]) + dcd
    return full_box(b'esds', es)


def audio_trak(asc=None, entry=b'mp4a', elst_media_time=1024):
    sample_entry_children = esds_with_asc(asc) if asc is not None else b''
    sample_entry = box(entry, bytes(28) + sample_entry_children)
    stsd = full_box(b'stsd', struct.pack('>I', 1) + sample_entry)
    hdlr = full_box(b'hdlr', bytes(4) + b'soun' + bytes(12))
    mdhd = full_box(b'mdhd', bytes(8) + struct.pack('>II', 44100, 44100 * 58) + bytes(4))
    elst = full_box(b'elst', struct.pack('>I', 1) + struct.pack('>Ii', 58000, elst_media_time) + bytes(4))
    minf = box(b'minf', box(b'stbl', stsd))
    return box(b'trak', box(b'edts', elst) + box(b'mdia', mdhd + hdlr + minf))


def mp4_file(*traks, fragmented=False):
    ftyp = box(b'ftyp', b'M4A ' + bytes(4) + b'M4A isom')
    moov_children = b''.join(traks) + (box(b'mvex', b'') if fragmented else b'')
    tail = box(b'moof', b'') + box(b'mdat', b'x' * 16) if fragmented else box(b'mdat', b'x' * 16)
    return ftyp + box(b'moov', moov_children) + tail


AAC_LC_44K_STEREO = bytes.fromhex('1210')
HE_AAC_V1_EXPLICIT = bytes.fromhex('2b920800')  # 실제 aac_mf 출력의 ASC
HE_AAC_V2_EXPLICIT = bytes.fromhex('eb8a0800')  # AOT 29, core 22.05k mono, ext 44.1k, base AOT 2


def ok_probe(**stream):
    base = {'codec_type': 'audio', 'codec_name': 'aac', 'sample_rate': '44100', 'channels': 2,
            'duration': '58.0', 'start_time': '0.000000'}
    base.update(stream)
    return {'returncode': 0, 'stderr': '', 'json': {'format': {'format_name': 'mov,mp4,m4a,3gp,3g2,mj2',
                                                               'duration': '58.0', 'bit_rate': '128000'},
                                                    'streams': [base]}}


class TestAudioSpecificConfig:
    def test_aac_lc(self):
        info = fixtures.parse_audio_specific_config(AAC_LC_44K_STEREO)
        assert info['audio_object_type'] == 2 and info['core_sample_rate'] == 44100
        assert info['channel_configuration'] == 2 and not info['sbr_signaled']
        assert fixtures.classify_aac_profile(info) == 'AAC-LC'

    def test_he_aac_v1_explicit_hierarchical(self):
        info = fixtures.parse_audio_specific_config(HE_AAC_V1_EXPLICIT)
        assert info['audio_object_type'] == 5 and info['sbr_signaled'] and not info['ps_signaled']
        assert info['core_sample_rate'] == 22050 and info['extension_sample_rate'] == 44100
        assert info['base_object_type'] == 2
        assert fixtures.classify_aac_profile(info) == 'HE-AAC v1'

    def test_he_aac_v2(self):
        info = fixtures.parse_audio_specific_config(HE_AAC_V2_EXPLICIT)
        assert info['audio_object_type'] == 29 and info['ps_signaled']
        assert fixtures.classify_aac_profile(info) == 'HE-AAC v2'

    def test_backward_compatible_sbr_signaling(self):
        # AOT2 44.1k(idx4)... 여기서는 core 22.05k(idx7) stereo + sync 0x2b7 + AOT5 + sbr=1 + ext idx4
        bits = '00010' + '0111' + '0010' + '000' + format(0x2B7, '011b') + '00101' + '1' + '0100'
        bits += '0' * (-len(bits) % 8)
        info = fixtures.parse_audio_specific_config(int(bits, 2).to_bytes(len(bits) // 8, 'big'))
        assert info['sbr_signaled'] and info['signaling'] == 'explicit_backward_compatible'
        assert info['extension_sample_rate'] == 44100


class TestMp4BoxWalk:
    def test_plain_m4a(self):
        info = fixtures.inspect_mp4(mp4_file(audio_trak(AAC_LC_44K_STEREO)))
        assert info['top_level_boxes'] == ['ftyp', 'moov', 'mdat']
        assert not info['fragmented'] and info['audio_track_count'] == 1 and not info['truncated']
        track = info['tracks'][0]
        assert track['aac_profile'] == 'AAC-LC'
        assert track['edit_list'] == [{'segment_duration': 58000, 'media_time': 1024}]
        assert track['mdhd_timescale'] == 44100 and track['mdhd_duration'] == 44100 * 58

    def test_fragmented_detection(self):
        info = fixtures.inspect_mp4(mp4_file(audio_trak(AAC_LC_44K_STEREO), fragmented=True))
        assert info['fragmented'] and info['has_moof'] and info['has_mvex']

    def test_multi_track(self):
        info = fixtures.inspect_mp4(mp4_file(audio_trak(AAC_LC_44K_STEREO), audio_trak(AAC_LC_44K_STEREO)))
        assert info['audio_track_count'] == 2

    def test_he_aac_track(self):
        info = fixtures.inspect_mp4(mp4_file(audio_trak(HE_AAC_V1_EXPLICIT, elst_media_time=0)))
        assert info['tracks'][0]['aac_profile'] == 'HE-AAC v1'

    def test_alac_sample_entry(self):
        info = fixtures.inspect_mp4(mp4_file(audio_trak(None, entry=b'alac')))
        assert info['tracks'][0]['sample_entries'] == ['alac'] and info['tracks'][0]['asc'] is None

    def test_truncated(self):
        data = mp4_file(audio_trak(AAC_LC_44K_STEREO))
        info = fixtures.inspect_mp4(data[:len(data) - 10])
        assert info['truncated']


class TestClassification:
    def test_classify_formats(self):
        mp4 = fixtures.inspect_mp4(mp4_file(audio_trak(HE_AAC_V1_EXPLICIT)))
        summary = fixtures.summarize_ffprobe(ok_probe(profile='HE-AAC'))
        assert fixtures.classify('iso_bmff', summary, mp4, 'm4a') == 'm4a_he_aac_v1'
        frag = fixtures.inspect_mp4(mp4_file(audio_trak(AAC_LC_44K_STEREO), fragmented=True))
        assert fixtures.classify('iso_bmff', summary, frag, 'm4a') == 'fragmented_mp4'
        multi = fixtures.inspect_mp4(mp4_file(audio_trak(AAC_LC_44K_STEREO), audio_trak(AAC_LC_44K_STEREO)))
        assert fixtures.classify('iso_bmff', summary, multi, 'm4a') == 'mp4_multi_audio_track'

    def test_extension_spoof_and_empty(self):
        wav = fixtures.summarize_ffprobe({'returncode': 0, 'stderr': '', 'json': {
            'format': {'format_name': 'wav', 'duration': '58.0'},
            'streams': [{'codec_type': 'audio', 'codec_name': 'pcm_s16le', 'sample_rate': '44100', 'channels': 2}]}})
        assert fixtures.classify('wav', wav, None, 'mp3') == 'extension_mismatch:mp3->wav'
        assert fixtures.classify('empty', {'ok': False}, None, 'mp3') == 'empty_file'

    def test_ffprobe_without_stream_parameters_is_corrupt(self):
        summary = fixtures.summarize_ffprobe({'returncode': 0, 'stderr': '', 'json': {
            'format': {'format_name': 'mp3'},
            'streams': [{'codec_type': 'audio', 'codec_name': 'mp3', 'sample_rate': '0', 'channels': 0}]}})
        assert fixtures.classify('unknown', summary, None, 'mp3') == 'unidentified_or_corrupt'
        failed = fixtures.summarize_ffprobe({'returncode': 1, 'stderr': 'Invalid data', 'json': None})
        assert failed == {'ok': False, 'error': 'Invalid data'}

    def test_magic(self):
        assert fixtures.sniff_magic(b'') == 'empty'
        assert fixtures.sniff_magic(b'RIFF\0\0\0\0WAVE') == 'wav'
        assert fixtures.sniff_magic(b'\0\0\0\x20ftypM4A ') == 'iso_bmff'
        assert fixtures.sniff_magic(b'ID3\x04') == 'id3_mp3'
        assert fixtures.sniff_magic(b'\xff\xf1\x50') == 'adts_aac'
        assert fixtures.sniff_magic(b'\xff\xfb\x90') == 'mpeg_audio'


class TestMp3Header:
    def lame_frame(self, delay, padding, tag=b'Info'):
        header = struct.pack('>I', 0xFFFB9000)  # MPEG1 Layer III 128k 44.1k stereo
        xing = tag + struct.pack('>I', 1) + struct.pack('>I', 2226)
        lame = b'LAME3.100' + bytes(12) + bytes([delay >> 4, ((delay & 0xF) << 4) | (padding >> 8), padding & 0xFF])
        return header + bytes(32) + xing + lame + bytes(300)

    def test_lame_delay_padding(self):
        data = fixtures.id3v2_padding_tag(64) + self.lame_frame(576, 1368)
        info = fixtures.inspect_mp3_header(data)
        assert info['id3v2_bytes'] == 64
        assert info['xing_tag'] == {'tag': 'Info', 'vbr': False, 'frames': 2226}
        assert info['encoder_delay_samples'] == 576 and info['encoder_padding_samples'] == 1368

    def test_no_xing(self):
        data = struct.pack('>I', 0xFFFB9000) + bytes(400)
        info = fixtures.inspect_mp3_header(data)
        assert info['xing_tag'] is None and info['encoder_delay_samples'] is None


class TestDerivedSizes:
    def test_id3_padding_and_free_box_exact(self):
        assert len(fixtures.id3v2_padding_tag(1000)) == 1000
        assert len(fixtures.free_box(1000)) == 1000
        with pytest.raises(ValueError):
            fixtures.id3v2_padding_tag(5)
        with pytest.raises(ValueError):
            fixtures.free_box(4)

    def test_length_samples(self):
        assert fixtures._length_samples('55.9', 44100) == 2_465_190
        assert fixtures._length_samples('60.1', 48000) == 2_884_800
        assert fixtures._length_samples('56.0-1', 44100) == 56 * 44100 - 1
        assert fixtures._length_samples('60.0+1', 48000) == 60 * 48000 + 1


class TestPlan:
    def test_plan_ids_unique_and_inside_fixtures(self):
        plan = fixtures.fixture_plan()
        ids = [row['id'] for row in plan]
        assert len(ids) == len(set(ids))
        assert all(row['filename'].startswith('fixtures/') for row in plan)
        # 파생 fixture는 원본 encode 이후에 실행된다.
        kinds = [row['kind'] for row in plan]
        assert kinds.index('derived') > max(i for i, k in enumerate(kinds) if k == 'encode')
        assert {row['id'] for row in fixtures.NOT_GENERATED} == {'he_aac_v2', 'neg_aac_ld'}


def minimal_manifest():
    entry = {'id': 'a', 'role': 'length_matrix', 'filename': 'fixtures/a.mp3', 'generated': True,
             'generator': {'tool': 'ffmpeg'}, 'file_size_bytes': 1, 'sha256': '0' * 64,
             'classification': 'mp3', 'container_format_name': 'mp3', 'codec': 'mp3', 'sample_rate': 44100,
             'channels': 2, 'container_duration_seconds': 58.0, 'encoder_delay_padding': {}}
    return {'schema_version': 1, 'dataset_id': 'x', 'synthetic_only': True,
            'counts': {'planned': 2, 'generated': 1, 'not_generated': 1},
            'not_generated': [{'id': 'b'}], 'fixtures': [entry]}


class TestManifestSchema:
    def test_valid(self):
        fixtures.validate_manifest(minimal_manifest())

    @pytest.mark.parametrize('mutate', [
        lambda m: m.pop('synthetic_only'),
        lambda m: m.update(synthetic_only=False),
        lambda m: m['fixtures'][0].pop('sha256'),
        lambda m: m['fixtures'][0].update(sha256='abc'),
        lambda m: m['fixtures'].append(dict(m['fixtures'][0])),
        lambda m: m['counts'].update(planned=5),
    ])
    def test_invalid(self, mutate):
        manifest = minimal_manifest()
        mutate(manifest)
        with pytest.raises(ValueError):
            fixtures.validate_manifest(manifest)

    def test_committed_manifest_is_valid_when_present(self):
        if not harness.MANIFEST.is_file():
            pytest.skip('manifest not generated')
        manifest = json.loads(harness.MANIFEST.read_text(encoding='utf-8'))
        fixtures.validate_manifest(manifest)
        assert manifest['synthetic_only'] is True


def success():
    return {'status': 'success', 'reason': None}


def failure(reason):
    return {'status': 'failure', 'reason': reason}


def summary_row(fid, group, p1, p2):
    return {'id': fid, 'role': 'length_matrix', 'format_group': group,
            'expected_verdict_from_source_pcm': 'accept', 'P1': p1, 'P2': p2}


class TestRepeatSelection:
    def test_only_filter_skips_missing_repeat_fixtures(self):
        cases = [('in-run', 'P1'), ('not-run', 'P2'), ('failed-first', 'P2')]
        entries = {'in-run': {}, 'failed-first': {}}
        vectors = {'in-run|P1|vector': 1, 'in-run|P1|raw': 1}
        selected, skipped = harness.select_repeat_cases(entries, vectors, cases)
        assert selected == [('in-run', 'P1')]
        assert skipped == [
            {'fixture': 'not-run', 'path': 'P2', 'reason': 'fixture_not_in_this_run'},
            {'fixture': 'failed-first', 'path': 'P2', 'reason': 'first_generation_has_no_vector'},
        ]

    def test_run_main_with_only_does_not_touch_missing_repeat(self, monkeypatch, tmp_path):
        """모델 없이 stub으로 `run --only` 경로가 KeyError 없이 건너뛴 표본을 기록하는지 확인한다."""
        import argparse
        import numpy as np

        entry = {'id': 'M1-58.0s-wav_f32', 'role': 'lossless_baseline', 'generated': True,
                 'master': 'M1', 'intended_length': '58.0'}
        monkeypatch.setattr(harness, 'load_manifest', lambda: {'fixtures': [entry]})
        monkeypatch.setattr(harness, 'configure_offline_cache', lambda cache: None)
        monkeypatch.setattr(harness, 'make_generator', lambda: (None, {}))

        def fake_process(entry, generator, holder, vectors, keep_wav=False):
            vectors[f"{entry['id']}|P1|vector"] = np.ones((1, 4), dtype=np.float32)
            vectors[f"{entry['id']}|P1|raw"] = np.ones((8, 4), dtype=np.float32)
            return {'id': entry['id'], 'role': entry['role'], 'master': 'M1', 'intended_length': '58.0',
                    'P1': {'status': 'success'}, 'P2': {'status': 'not_applicable'}}

        repeated = []

        def fake_repeat(entry, kind, generator, holder):
            repeated.append((entry['id'], kind))
            return {'vector': np.ones((1, 4), dtype=np.float32), 'raw': np.ones((8, 4), dtype=np.float32)}, None, {}

        written = {}
        monkeypatch.setattr(harness, 'process_fixture', fake_process)
        monkeypatch.setattr(harness, 'repeat_vector', fake_repeat)
        monkeypatch.setattr(harness, 'DATA_ROOT', tmp_path)
        monkeypatch.setattr(harness, 'ROOT', tmp_path)
        monkeypatch.setattr(harness, 'environment_info', lambda cache: {})
        monkeypatch.setattr(harness, 'sha256_file', lambda path: '0' * 64)
        monkeypatch.setattr(harness, 'write_json', lambda path, value: written.setdefault('value', value))
        args = argparse.Namespace(cache=tmp_path, only='M1-58.0s-wav_f32')
        assert harness.run_main(args) == 0
        assert repeated == [('M1-58.0s-wav_f32', 'P1')]
        evidence = written['value']
        assert [c['fixture'] for c in evidence['same_process_repeat']] == ['M1-58.0s-wav_f32']
        assert {s['reason'] for s in evidence['same_process_repeat_skipped']} == {'fixture_not_in_this_run'}
        assert len(evidence['same_process_repeat_skipped']) == len(harness.REPEAT_CASES) - 1


class TestBoundaryAndVerdict:
    def test_duration_verdict_uses_exact_frames(self):
        assert harness.duration_verdict(56 * 44100, 44100) == 'accept'
        assert harness.duration_verdict(56 * 44100 - 1, 44100) == 'below'
        assert harness.duration_verdict(60 * 48000, 48000) == 'accept'
        assert harness.duration_verdict(60 * 48000 + 1, 48000) == 'above'
        assert harness.duration_verdict(None, 44100) is None

    def test_expected_verdict(self):
        assert harness.expected_verdict({'source_pcm_samples': 56 * 44100, 'source_sample_rate': 44100}) == 'accept'
        assert harness.expected_verdict({'source_pcm_samples': 2_465_190, 'source_sample_rate': 44100}) == 'below'
        assert harness.expected_verdict({}) is None

    def test_sample_delta(self):
        entry = {'source_pcm_samples': 58 * 44100, 'source_sample_rate': 44100}
        delta = harness.sample_delta(58 * 44100 + 1105, 44100, entry)
        assert delta['samples'] == 1105 and delta['same_sample_rate']
        assert delta['milliseconds'] == pytest.approx(1105 / 44.1, abs=1e-6)
        other = harness.sample_delta(58 * 48000, 48000, entry)
        assert other['samples'] is None and other['milliseconds'] == 0
        assert harness.sample_delta(None, 44100, entry) is None

    def test_path_category_never_promotes_p2_to_production(self):
        row = {'role': 'length_matrix', 'P1': {'status': 'failure'}, 'P2': {'status': 'success'}}
        assert harness.path_category(row) == '후보 Decoder 경로 지원 확인'
        row['P1']['status'] = 'success'
        assert harness.path_category(row) == '현재 운영 경로 지원 확인'
        row['role'] = 'excluded_format'
        assert harness.path_category(row) == '지원 제외 제안 형식 식별 확인'
        assert harness.path_category({'role': 'length_matrix', 'P1': {'status': 'failure'},
                                      'P2': {'status': 'failure'}}) == '실패'

    def test_format_summary_partial_p1_is_not_unsupported(self):
        # MP3: P1 23/24 (1건 길이 거절), P2 24/24
        rows = [summary_row(f'mp3-{i}', 'mp3', success(), success()) for i in range(23)]
        rows.append(summary_row('mp3-noxing-vbr', 'mp3', failure('audio_duration_below_minimum'), success()))
        group = harness.format_summary(rows)['mp3']
        assert group['P1']['outcome'] == 'partial_success'
        assert group['P1']['success'] == 23 and group['P1']['total'] == 24
        assert group['P1']['duration_rejections'] == {'audio_duration_below_minimum': 1}
        assert group['P1']['decode_failures'] == {}
        assert '일부 성공 23/24' in group['report']
        assert 'decode 성공·길이 검사 거절 audio_duration_below_minimum 1건' in group['report']
        assert '미지원' not in group['report']
        assert group['P2']['outcome'] == 'all_success' and '처리 확인 24/24' in group['report']
        assert group['failed_fixtures'] == {'P1': {'audio_duration_below_minimum': ['mp3-noxing-vbr']}}
        assert group['operational_support_contract'] == '미확정'
        assert group['report'].endswith('운영 지원 계약: 미확정')

    def test_format_summary_decode_failure_vs_duration_rejection(self):
        # M4A AAC-LC: P1 0/12 (전부 decode 실패), P2 10/12 (above 2건)
        decode_fail = failure('audio_decode_or_preprocessing_failed')
        rows = [summary_row(f'aac-{i}', 'm4a_aac_lc', decode_fail, success()) for i in range(10)]
        rows += [summary_row(f'aac-60-{i}', 'm4a_aac_lc', decode_fail, failure('audio_duration_above_maximum'))
                 for i in range(2)]
        group = harness.format_summary(rows)['m4a_aac_lc']
        assert group['P1']['outcome'] == 'unsupported_decode_failure'
        assert group['report'].startswith('현재 운영 경로: 미지원(decode 단계 실패 12/12)')
        assert group['P2']['outcome'] == 'partial_success'
        assert group['P2']['duration_rejections'] == {'audio_duration_above_maximum': 2}
        assert '후보 Decoder 경로: 일부 성공 10/12(실패: decode 성공·길이 검사 거절 audio_duration_above_maximum 2건)' \
            in group['report']
        assert group['report'].endswith('운영 지원 계약: 미확정')

    def test_format_summary_mixed_zero_success_and_baseline(self):
        rows = [summary_row('a', 'x', failure('audio_decode_or_preprocessing_failed'),
                            failure('ffmpeg_decode_failed')),
                summary_row('b', 'x', failure('audio_duration_above_maximum'), failure('audio_duration_above_maximum'))]
        rows.append(summary_row('w', 'wav_lossless_baseline', success(), {'status': 'not_applicable'}))
        rows.append(dict(summary_row('out', 'x', success(), success()), expected_verdict_from_source_pcm='below'))
        summary = harness.format_summary(rows)
        group = summary['x']
        assert group['fixtures'] == 2  # 범위 밖 입력은 요약에서 제외
        assert group['P1']['outcome'] == 'partial_success' and '일부 성공 0/2' in group['P1']['text']
        assert 'decode 단계 실패 ffmpeg_decode_failed 1건' in group['P2']['text']
        baseline = summary['wav_lossless_baseline']
        assert baseline['P2']['outcome'] == 'not_applicable'
        assert baseline['report'].startswith('P3 기준(WAV) — 현재 운영 경로: 처리 확인 1/1')

    def test_compare_vectors_separates_bitwise_from_tolerance(self):
        import numpy as np

        a = np.ones((1, 4), dtype=np.float32)
        b = a.copy()
        b[0, 0] = np.nextafter(np.float32(1), np.float32(2))
        same = harness.compare_vectors(a, a.copy())
        diff = harness.compare_vectors(a, b)
        assert same['bitwise_equal'] and not diff['bitwise_equal']
        assert diff['within_existing_tolerance'] is None and diff['max_abs_difference'] > 0


class TestShaRecording:
    def test_sha256_file(self, tmp_path):
        path = tmp_path / 'x.bin'
        path.write_bytes(b'abc')
        assert harness.sha256_file(path) == 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
        assert fixtures.sha256_file(path) == harness.sha256_file(path)


ffmpeg_missing = shutil.which('ffmpeg') is None or shutil.which('ffprobe') is None


@pytest.mark.skipif(ffmpeg_missing, reason='ffmpeg/ffprobe not installed')
class TestWithFfmpeg:
    def encode(self, tmp_path, name, args, inputs=1):
        source = tmp_path / 'tone.wav'
        if not source.exists():
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=f=440:d=1:sample_rate=44100',
                            '-ac', '2', str(source)], check=True)
        output = tmp_path / name
        command = ['ffmpeg', '-v', 'error', '-y']
        for _ in range(inputs):
            command += ['-i', str(source)]
        subprocess.run(command + args + [str(output)], check=True)
        return output

    def test_identify_real_files(self, tmp_path):
        mp3 = self.encode(tmp_path, 'a.mp3', ['-c:a', 'libmp3lame', '-b:a', '128k'])
        m4a = self.encode(tmp_path, 'a.m4a', ['-c:a', 'aac', '-b:a', '128k'])
        frag = self.encode(tmp_path, 'f.m4a', ['-c:a', 'aac', '-movflags', 'frag_keyframe+empty_moov'])
        two = self.encode(tmp_path, 't.m4a', ['-map', '0:a', '-map', '1:a', '-c:a', 'aac'], inputs=2)
        assert fixtures.identify(mp3, 'ffprobe')['classification'] == 'mp3'
        info = fixtures.identify(m4a, 'ffprobe')
        assert info['classification'] == 'm4a_aac_lc'
        assert fixtures.sbr_ps_evidence(info)['sbr_signaled'] is False
        assert fixtures.identify(frag, 'ffprobe')['classification'] == 'fragmented_mp4'
        assert fixtures.identify(two, 'ffprobe')['classification'] == 'mp4_multi_audio_track'
        spoof = tmp_path / 'spoof.mp3'
        spoof.write_bytes(m4a.read_bytes())
        assert fixtures.identify(spoof, 'ffprobe')['classification'].startswith('extension_mismatch:mp3->m4a')

    def test_p2_conversion_records_wav_separately(self, tmp_path):
        m4a = self.encode(tmp_path, 'a.m4a', ['-c:a', 'aac', '-b:a', '128k'])
        wav = tmp_path / 'out.wav'
        result = harness.ffmpeg_decode_to_wav(m4a, wav)
        assert result['returncode'] == 0
        assert result['converted_wav_sample_rate'] == 44100 and result['converted_wav_channels'] == 2
        assert result['converted_wav_subtype'] == 'FLOAT'
        assert result['converted_wav_sha256'] == harness.sha256_file(wav) != harness.sha256_file(m4a)
        assert '<converted.wav>' in result['command']
