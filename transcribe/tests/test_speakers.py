#!/usr/bin/env python3
"""Offline tests of npu-transcribe's speaker helpers: labelling and splitting by speaker,
echo removal, the meeting Markdown and the live transcript. No models, no NPU: only numpy
is needed.

Run: python3 -I transcribe/tests/test_speakers.py -v
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import shutil
import sys
import unittest
from pathlib import Path

import numpy as np

_loader = importlib.machinery.SourceFileLoader("npu_transcribe", str(Path(__file__).resolve().parent.parent
                                                                      / "npu-transcribe"))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
nt = importlib.util.module_from_spec(_spec)
sys.modules[_loader.name] = nt  # dataclasses look the module up
_loader.exec_module(nt)
Seg, Turn, Word = nt.Segment, nt.Turn, nt.Word
RATE = nt.SAMPLE_RATE


def words(spec: str) -> list:
    """"text@start-end text@start-end ..." -> [Word, ...]"""
    out = []
    for item in spec.split():
        text, span = item.split("@")
        start, end = map(float, span.split("-"))
        out.append(Word(start, end, " " + text))
    return out


def noise(seconds: float, level: float, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).normal(0, level, int(seconds * RATE)).astype(np.float32)


class Labelling(unittest.TestCase):
    TURNS = [Turn(0, 4.0, 0), Turn(4.2, 9, 1), Turn(9.5, 12, 0)]

    def test_sentence_split_at_speaker_change(self):
        seg = Seg(0.5, 6.0, "Okay that is all. Thank you Viktor, go on.",
                  words("Okay@0.5-0.8 that@0.8-1.0 is@1.0-1.2 all.@1.2-1.6 Thank@4.3-4.6 you@4.6-4.8 "
                        "Viktor,@4.8-5.3 go@5.4-5.6 on.@5.6-6.0"))
        parts, labels = nt.number_speakers([seg], self.TURNS, "Person", "Remote")
        self.assertEqual(labels, {0: "Person 1", 1: "Person 2"})
        self.assertEqual([(p.speaker, p.text) for p in parts],
                         [("Person 1", "Okay that is all."), ("Person 2", "Thank you Viktor, go on.")])
        self.assertEqual((parts[1].start, parts[1].end), (4.3, 6.0))

    def test_short_blip_is_smoothed(self):
        turns = [Turn(0, 2.0, 0), Turn(2.0, 2.3, 1), Turn(2.3, 6, 0)]
        seg = Seg(0, 5, "one two three four five",
                  words("one@0-0.9 two@1-1.9 three@2.0-2.3 four@2.4-3.5 five@3.6-4.5"))
        parts, labels = nt.number_speakers([seg], turns, "Person", "Remote")
        self.assertEqual([(p.speaker, p.text) for p in parts], [("Person 1", "one two three four five")])
        self.assertEqual(len(labels), 1)

    def test_no_voices_found(self):
        seg = Seg(0, 2, "hello", words("hello@0.2-0.8"))
        parts, labels = nt.number_speakers([seg], [], "Person", "Remote")
        self.assertEqual((parts[0].speaker, labels), ("Remote", {}))

    def test_numbered_by_first_words(self):
        # diarization's voice 1 says the first words here: it becomes Speaker 1
        parts, _ = nt.number_speakers([Seg(4.5, 8, "hello there")], self.TURNS, "Speaker", "?")
        self.assertEqual(parts[0].speaker, "Speaker 1")

    def test_recognised_voices_keep_their_name(self):
        segs = [Seg(0.5, 2, "hi"), Seg(4.5, 6, "hello"), Seg(9.6, 11, "bye")]
        turns = self.TURNS + [Turn(12, 14, 2)]
        segs.append(Seg(12.2, 13.5, "late"))
        parts, labels = nt.number_speakers(segs, turns, "Person", "Remote", {1: "Viktor"})
        self.assertEqual([p.speaker for p in parts], ["Person 1", "Viktor", "Person 1", "Person 2"])
        self.assertEqual(labels, {0: "Person 1", 1: "Viktor", 2: "Person 2"})

    def test_short_replies_without_a_turn_go_to_the_nearest_speaker(self):
        # "Угу" at 20 s: the segmentation gave it no turn; voice 1 spoke last, 11 s before
        parts, _ = nt.number_speakers([Seg(4.5, 8, "hello"), Seg(20, 20.4, "Угу.")],
                                      [Turn(0, 3, 0), Turn(4.2, 9, 1)], "Person", "Remote")
        self.assertEqual([p.speaker for p in parts], ["Person 1", "Person 1"])
        far, _ = nt.number_speakers([Seg(60, 61, "late")], [Turn(0, 3, 0)], "Person", "Remote")
        self.assertEqual(far[0].speaker, "Remote")  # more than NEAREST_SECONDS away

    def test_words_between_turns_take_a_neighbour(self):
        seg = Seg(3, 6, "a b c", words("a@3.0-3.5 b@4.05-4.15 c@4.4-5.0"))
        parts, _ = nt.number_speakers([seg], [Turn(0, 3.6, 0), Turn(5.5, 9, 1)], "P", "?")
        self.assertEqual(len(parts), 1)  # b and c are near voice 0's end (within 1 s)


class Voices(unittest.TestCase):
    @staticmethod
    def vec(*xs):
        v = np.zeros(192)
        v[:len(xs)] = xs
        return list(v)

    def turns_and_vecs(self, *spec):
        """spec: (start, end, voice, embedding or None) per turn"""
        turns = [Turn(a, b, v) for a, b, v, _ in spec]
        vecs = {i: (nt.unit(e), b - a) for i, (a, b, _, e) in enumerate(spec) if e is not None}
        return turns, vecs

    def test_identify_names_voices_and_splits_merged_people(self):
        anna, boris, other = self.vec(1, 0, 0), self.vec(0, 1, 0), self.vec(0, 0, 1)
        # the clustering put Anna and Boris into voice 0; voice 1 is someone not remembered
        turns, vecs = self.turns_and_vecs((0, 3, 0, anna), (3.5, 6, 0, boris), (6.2, 6.6, 0, None),
                                          (7, 9, 1, other), (9.5, 12, 0, anna))
        moved, names = nt.identify(turns, vecs, {"Anna": [anna], "Boris": [self.vec(0.1, 1, 0)]})
        self.assertEqual([t.speaker for t in moved], [0, 3, 0, 1, 0])   # Boris's turn split off
        self.assertEqual(names, {0: "Anna", 3: "Boris"})

    def test_identify_needs_similarity_and_margin(self):
        both = self.vec(1, 0.9, 0)       # 0.74 like Anna, 0.67 like Boris: too close to call
        weak = self.vec(0.5, 0, 1)       # 0.45 like Anna: not enough
        turns, vecs = self.turns_and_vecs((0, 3, 0, both), (4, 6, 1, weak))
        moved, names = nt.identify(turns, vecs, {"Anna": [self.vec(1, 0, 0)], "Boris": [self.vec(0, 1, 0)]})
        self.assertEqual((moved, names), (turns, {}))

    def test_identify_several_fingerprints(self):
        # Boris remembered from two meetings: their mean is compared (0.60 and 0.51 here)
        voices = {"Boris": [self.vec(0, 1, 0.3), self.vec(0, 1, -0.3)]}
        turns, vecs = self.turns_and_vecs((0, 2, 0, self.vec(0.8, 0.6, 0)))
        self.assertEqual(nt.identify(turns, vecs, voices)[1], {0: "Boris"})
        turns, vecs = self.turns_and_vecs((0, 2, 0, self.vec(0.85, 0.5, 0)))
        self.assertEqual(nt.identify(turns, vecs, voices)[1], {})

    def test_split_turn_where_remembered_people_change(self):
        boris, viktor = nt.unit(self.vec(0, 1, 0)), nt.unit(self.vec(1, 0, 0))

        def embed(spans):  # Viktor speaks 11.5-14.5 s inside a turn the segmentation gave Boris
            return [viktor if 11.5 <= (a + b) / 2 < 14.5 else boris for a, b in spans]
        out = nt.split_by_known_voices([Turn(0, 3, 0), Turn(8, 18, 0)], embed,
                                       {"Boris": boris, "Viktor": viktor})
        self.assertEqual([(t.start, t.speaker) for t in out[:2]], [(0, 0), (8, 0)])
        self.assertEqual(len(out), 4)
        self.assertAlmostEqual(out[2].start, 11.5, delta=0.26)
        self.assertAlmostEqual(out[3].start, 14.5, delta=0.26)
        self.assertEqual(out[3].end, 18)

    def test_short_or_unclear_changes_do_not_split(self):
        boris, viktor = nt.unit(self.vec(0, 1, 0)), nt.unit(self.vec(1, 0, 0))
        blip = nt.split_by_known_voices(
            [Turn(0, 10, 0)], lambda spans: [viktor if 5 <= (a + b) / 2 < 5.6 else boris for a, b in spans],
            {"Boris": boris, "Viktor": viktor})   # Viktor for < VOICE_MIN_RUN: not a change
        self.assertEqual(blip, [Turn(0, 10, 0)])
        unknown = nt.split_by_known_voices(
            [Turn(0, 10, 0)], lambda spans: [nt.unit(self.vec(0, 0, 1)) if a > 4 else boris for a, b in spans],
            {"Boris": boris})                      # someone not remembered: left to the clustering
        self.assertEqual(unknown, [Turn(0, 10, 0)])

    def test_merge_fragments_and_split_people(self):
        a, b = self.vec(1, 0, 0), self.vec(0, 1, 0)
        turns, vecs = self.turns_and_vecs(
            (0, 30, 0, a), (31, 60, 1, b), (61, 90, 0, a),
            (91, 95, 2, self.vec(0, 0, 1)),     # 4 s of something else: a fragment
            (96, 96.5, 3, None),                # too short to compare: nearest in time
            (100, 130, 4, self.vec(0.9, 0.2, 0)))  # 30 s, 0.98 like voice 0: the same person
        merged, _ = nt.merge_voices(turns, vecs)
        self.assertEqual([t.speaker for t in merged], [0, 1, 0, 0, 0, 0])
        # two people who just sound different stay apart, however much each says
        turns, vecs = self.turns_and_vecs((0, 20, 0, a), (21, 40, 1, self.vec(0.4, 0.9, 0)))
        self.assertEqual([t.speaker for t in nt.merge_voices(turns, vecs)[0]], [0, 1])  # 0.41

    def test_voice_prints_weight_the_longest_turns(self):
        turns, vecs = self.turns_and_vecs((0, 4, 0, self.vec(1, 0)), (5, 6, 0, self.vec(0, 1)),
                                          (7, 9, 1, self.vec(0, 0, 1)), (9, 9.5, 1, None))
        prints = nt.voice_prints(turns, vecs)
        self.assertAlmostEqual(prints[0][0], 4 / 17 ** 0.5, places=4)   # 4 s of (1,0) + 1 s of (0,1)
        self.assertAlmostEqual(prints[0][1], 1 / 17 ** 0.5, places=4)
        self.assertEqual(prints[1][:3], [0.0, 0.0, 1.0])

    def test_voices_file(self, tmp=Path(__file__).resolve().parent / ".work-speakers"):
        import json
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        try:
            self.assertEqual(nt.load_voices(tmp), {})  # none yet
            fp = self.vec(1, 2)
            (tmp / "voices.json").write_text(json.dumps({"version": 1, "model": nt.EMBEDDING_MODEL.name,
                                                         "voices": {"Anna": {"fingerprints": [fp]}}}))
            self.assertEqual(nt.load_voices(tmp), {"Anna": [fp]})
            (tmp / "voices.json").write_text(json.dumps({"version": 1, "model": "other.onnx",
                                                         "voices": {"Anna": {"fingerprints": [fp]}}}))
            self.assertEqual(nt.load_voices(tmp), {})  # another model's fingerprints don't compare
            nt.save_meeting_voices(tmp / "v", Path("/x/2026-10-12_1041-meeting.md"), {"Person 1": fp})
            saved = tmp / "v/meetings/2026-10-12_1041-meeting.json"
            self.assertEqual(json.loads(saved.read_text())["people"], {"Person 1": fp})
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
            self.assertEqual((tmp / "v").stat().st_mode & 0o777, 0o700)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class NpuDiarizer(unittest.TestCase):
    """The parts of the NPU diarizer that are plain arithmetic."""

    def test_cluster(self):
        a, b = np.array([1.0, 0, 0]), np.array([0, 1.0, 0])
        near = lambda v, e: (v + e) / np.linalg.norm(v + e)
        embs = np.array([near(a, [0, .1, 0]), near(b, [.1, 0, 0]), near(a, [0, 0, .1]), near(b, [0, 0, .1])])
        self.assertEqual(nt.cluster(embs, threshold=0.4).tolist(), [0, 1, 0, 1])
        self.assertEqual(nt.cluster(embs, threshold=1.5).tolist(), [0, 0, 0, 0])   # merges all
        self.assertEqual(nt.cluster(embs, num_speakers=1).tolist(), [0, 0, 0, 0])
        self.assertEqual(nt.cluster(np.zeros((0, 3))).tolist(), [])

    def test_reconstruct_two_voices_over_overlapping_windows(self):
        step = nt.SpeakerModels.SEG_STEP
        def window(start_frame_of_change):
            act = np.zeros((589, 3), bool)
            act[:start_frame_of_change, 0] = True        # local voice 0 first ...
            act[start_frame_of_change:, 1] = True        # ... then local voice 1
            return act
        # the change is at ~5 s: frame 296 in the first window, frame 0 in the second one
        windows = [(0, window(296)), (step, window(0))]
        voice = {(0, 0): 0, (0, 1): 1, (1, 1): 1}
        turns = nt.reconstruct(windows, voice, 15 * RATE)
        self.assertEqual([t.speaker for t in turns], [0, 1])
        self.assertAlmostEqual(turns[0].start, 0.0, delta=0.05)
        self.assertAlmostEqual(turns[0].end, 5.0, delta=0.1)
        self.assertAlmostEqual(turns[1].start, 5.0, delta=0.1)
        self.assertAlmostEqual(turns[1].end, 15.0, delta=0.2)

    def test_reconstruct_drops_blips_and_closes_gaps(self):
        act = np.zeros((589, 3), bool)
        act[0:200, 0] = act[210:400, 0] = True           # 0.17 s gap: closed
        act[500:510, 1] = True                           # 0.17 s blip: dropped
        turns = nt.reconstruct([(0, act)], {(0, 0): 0, (0, 1): 1}, 10 * RATE)
        self.assertEqual(len(turns), 1)
        self.assertAlmostEqual(turns[0].end - turns[0].start, 400 * 270 / RATE, delta=0.05)


class NemotronParts(unittest.TestCase):
    """Nemotron 3 Diarization's numpy side: features, speaker cache, turns."""

    def test_features_in_blocks_are_those_of_one_pass(self):
        n = nt.Nemotron.__new__(nt.Nemotron)
        n.setup_features()
        x = noise(3.0, 0.1, 1) * np.sin(np.linspace(0, 40, 3 * RATE)).astype(np.float32)
        y = np.pad(np.concatenate([x[:1], x[1:] - 0.97 * x[:-1]]), 256)    # pre-emphasis, centred
        valid = x.size // 160
        idx = np.arange(512)[None, :] + 160 * np.arange(valid + 1)[:, None]
        whole = np.log((np.abs(np.fft.rfft(y[idx] * n.window)) ** 2) @ n.mel + 2 ** -24)
        whole[valid:] = 0.0                                                # the last frame is padding
        for first, count in ((0, 40), (123, 50), (valid - 20, 40)):
            got = n.features(x, first, count)
            want = np.zeros((count, 128))
            have = whole[first:first + count]
            want[:len(have)] = have
            np.testing.assert_allclose(got, want, atol=2e-4)
        self.assertTrue(np.allclose(n.window[56:456], np.hanning(400)) and not n.window[:56].any())

    def test_speaker_cache_fifo_and_compression(self):
        class Small(nt.SpeakerCache):
            LENGTH, FIFO, UPDATE = 24, 4, 6   # budget 2 frames a voice, one of them silence
        cache, rng = Small(), np.random.default_rng(0)
        silence = np.full(nt.Nemotron.HIDDEN, 7.0, np.float32)
        voices = [0, 1, 0, 1, 2]
        for step_no, voice in enumerate(voices):
            kept = cache.frames()
            chunk = rng.normal(size=(10, nt.Nemotron.HIDDEN)).astype(np.float32)
            chunk[:, 0] = step_no * 10 + np.arange(10)          # frame number, to follow them
            step = np.concatenate([kept, chunk, chunk[:2]])     # + 2 look-ahead frames
            probs = np.zeros((len(step), nt.Nemotron.VOICES), np.float32)
            probs[len(kept):, voice] = 0.9
            if kept.size:
                probs[:len(kept)] = cache.probs.max() if cache.compressed else 0.0
            cache.update(step, probs, silence, 10)
            self.assertLessEqual(len(cache.embeds), Small.LENGTH)
            self.assertLessEqual(len(cache.fifo), Small.FIFO)
            np.testing.assert_array_equal(cache.fifo[:, 0], chunk[-len(cache.fifo):, 0])
        self.assertTrue(cache.compressed)
        self.assertEqual(len(cache.embeds), Small.LENGTH)
        # one silence slot per voice, and the best frames of voices 0, 1, 2 grouped by voice
        self.assertEqual(int((cache.embeds[:, 1] == 7.0).sum()), nt.Nemotron.VOICES)
        kept = [int(f) for f, s in zip(cache.embeds[:, 0], cache.embeds[:, 1]) if s != 7.0]
        owner = [voices[f // 10] for f in kept]
        self.assertEqual(owner, sorted(owner))
        self.assertEqual(set(owner), {0, 1, 2})

    def test_voice_turns_numbered_by_first_words(self):
        p = np.zeros((500, 8), np.float32)
        p[100:200, 3] = 0.9       # voice 3 first: 1.0-2.0 s
        p[250:300, 3] = 0.6
        p[150:400, 5] = 0.7       # overlapping speech: voice 5 is the second
        p[450:460, 5] = 0.4       # under the threshold
        turns = nt.voice_turns(p)
        self.assertEqual([(t.speaker, round(t.start, 2), round(t.end, 2)) for t in turns],
                         [(0, 1.0, 2.0), (1, 1.5, 4.0), (0, 2.5, 3.0)])
        self.assertEqual(nt.voice_turns(np.zeros((10, 8))), [])

    def test_fewer_voices_and_fingerprint_turns(self):
        a, b = np.array([1.0, 0, 0]), np.array([0, 1.0, 0])
        turns = [Turn(0, 10, 0), Turn(10, 20, 1), Turn(20, 22, 2), Turn(22, 30, 0), Turn(30, 31, 3)]
        vecs = {0: (a, 4.0), 1: (b, 4.0), 2: (nt.unit(a + 0.2 * b), 2.0), 3: (a, 4.0)}
        two = nt.fewer_voices(turns, vecs, 2)
        self.assertEqual([t.speaker for t in two], [0, 1, 0, 0, 0])  # 3 (no vector) -> biggest, 2 -> like 0
        self.assertEqual(nt.fewer_voices(turns, vecs, 9), turns)
        # one person as two voices (0.98 alike) becomes one; 0.71 alike stay apart
        same = nt.same_people(turns, {0: (a, 4.0), 1: (b, 4.0), 2: (nt.unit(a + 0.2 * b), 2.0),
                                      3: (a, 4.0), 4: (nt.unit(a + b), 1.0)})
        self.assertEqual([t.speaker for t in same], [0, 1, 0, 0, 3])
        many = [Turn(i * 10, i * 10 + 2 + i % 3, i % 2) for i in range(60)]
        picked = nt.fingerprint_turns(many, list(range(60)), 4.0)
        for voice in (0, 1):
            seconds = [min(4.0, many[i].end - many[i].start) for i in picked if many[i].speaker == voice]
            self.assertGreaterEqual(sum(seconds), nt.FINGERPRINT_SECONDS)
            self.assertLess(sum(seconds) - seconds[-1], nt.FINGERPRINT_SECONDS + 4)
            length = lambda i: many[i].end - many[i].start
            mine = [i for i in range(60) if many[i].speaker == voice]
            self.assertGreaterEqual(min(length(i) for i in mine if i in picked),     # the longest ones
                                    max(length(i) for i in mine if i not in picked))

    def test_models_missing(self, tmp=Path(__file__).resolve().parent / ".work-speakers"):
        saved = nt.DIARIZATION_MODEL, nt.SEGMENTATION_MODEL, nt.EMBEDDING_MODEL
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir()
            nt.DIARIZATION_MODEL, nt.SEGMENTATION_MODEL = tmp / "nemotron", tmp / "seg.onnx"
            nt.EMBEDDING_MODEL = tmp / "titanet.onnx"
            if sys.platform == "darwin":   # (the Core ML builds; there is no pyannote on a Mac)
                self.assertEqual(nt.speaker_models_missing(),
                                 [tmp / "titanet.mlmodelc", tmp / "nemotron/encoder.mlmodelc"])
                (tmp / "titanet.mlmodelc").mkdir()
                (tmp / "nemotron/encoder.mlmodelc").mkdir(parents=True)
                self.assertEqual(nt.speaker_models_missing(), [])
                return
            self.assertEqual(nt.speaker_models_missing(), [tmp / "titanet.onnx", tmp / "nemotron/encoder.xml"])
            nt.EMBEDDING_MODEL.write_bytes(b"x")
            nt.SEGMENTATION_MODEL.write_bytes(b"x")        # an install from before 0.6.0
            self.assertEqual(nt.speaker_models_missing(), [])
            nt.SEGMENTATION_MODEL.unlink()
            (tmp / "nemotron").mkdir()
            (tmp / "nemotron/encoder.xml").write_bytes(b"x")
            self.assertEqual(nt.speaker_models_missing(), [])
        finally:
            nt.DIARIZATION_MODEL, nt.SEGMENTATION_MODEL, nt.EMBEDDING_MODEL = saved
            shutil.rmtree(tmp, ignore_errors=True)


class Sentences(unittest.TestCase):
    def test_sentences_from_ctc_words(self):
        segs = nt.sentences(words("Привет.@0.0-0.4 Как@0.6-0.8 дела?@0.8-1.1 Это@1.3-1.5 я@1.5-1.6 "
                                  "после@3.5-3.8 паузы.@3.8-4.2 «Цитата.»@4.4-5.0 хвост@5.2-5.5"))
        self.assertEqual([s.text for s in segs],
                         ["Привет.", "Как дела?", "Это я", "после паузы.", "«Цитата.»", "хвост"])
        self.assertEqual((segs[2].start, segs[2].end), (1.3, 1.6))
        self.assertEqual(len(segs[3].words), 2)


class Hallucinations(unittest.TestCase):
    def test_stock_phrases_only(self):
        for text in ("Продолжение следует...", "Субтитры сделал DimaTorzok", "Thanks for watching!",
                     "Продолжение следует. Продолжение следует.", "СПАСИБО ЗА ПРОСМОТР!"):
            self.assertTrue(nt.hallucination(text), text)
        for text in ("Продолжение следует в четверг, после релиза.", "Спасибо!", "", "Thank you."):
            self.assertFalse(nt.hallucination(text), text)


class Loops(unittest.TestCase):
    def test_phrase_loop_in_a_segment(self):
        text = "Ну, непонятно. " + "Я в рейтинге. " * 40 + "Поговорим по параметрам."
        out = nt.collapse_repeats(Seg(0, 60, " ".join(text.split())))
        self.assertEqual(out.text, "Ну, непонятно. Я в рейтинге. Поговорим по параметрам.")

    def test_loop_with_word_timestamps(self):
        ws = words("Hi@0-0.5 there@0.5-1") + [Word(1 + i * 0.4, 1.3 + i * 0.4, w)
                                               for i, w in enumerate([" the", " end."] * 6)]
        out = nt.collapse_repeats(Seg(0, 6, "x", ws, "You"))
        self.assertEqual(out.text, "Hi there the end.")
        self.assertAlmostEqual(out.end, 1.7)
        self.assertEqual((len(out.words), out.speaker), (4, "You"))

    def test_real_repetition_stays(self):
        for text in ("Нет, нет, нет, так нельзя.", "Да. Да. Хорошо, хорошо.", "мы мы говорим"):
            self.assertEqual(nt.collapse_repeats(Seg(0, 5, text)).text, text)
        self.assertEqual(nt.collapse_repeats(Seg(0, 5, "the the the the the end")).text, "the end")

    def test_repeated_segments(self):
        segs = [Seg(0, 1, "Hello."), Seg(1, 2, "Thanks."), Seg(2, 3, "Thanks!"), Seg(3, 4, "Hello."),
                Seg(4, 5, "Я в рейтинге."), Seg(5, 6, "Я в рейтинге."), Seg(6, 7, "я в рейтинге"),
                Seg(7, 8, "Я в рейтинге."), Seg(8, 9, "Bye.")]
        self.assertEqual([s.text for s in nt.drop_repeated_segments(segs)],
                         ["Hello.", "Thanks.", "Thanks!", "Hello.", "Я в рейтинге.", "Bye."])


class Tidy(unittest.TestCase):
    def check(self, before, after):
        self.assertEqual(nt.tidy(before), after)

    def test_fillers(self):
        self.check("Э-э, я созванивалась с бренд-донором, а-а, на прошлой неделе, он сказал, что, "
                   "хмм, показал мне схему, по которой,м, вообще.",
                   "Я созванивалась с бренд-донором на прошлой неделе, он сказал, что показал мне "
                   "схему, по которой вообще.")
        self.check("Вот. А-а. И мы, э-э-э, начали. А..а, какую-то, хмм, условно.",
                   "Вот. И мы начали. Какую-то условно.")
        self.check("So, um, we start, uh, now.", "So we start now.")
        self.check("Э-э.", "")

    def test_repeats_and_stutters(self):
        self.check("То есть мы мы говорим, или или нет. Вот по функцио функционал.",
                   "То есть мы говорим, или нет. Вот по функционал.")
        self.check("И-и-и да, ответ: да.", "И да, ответ: да.")
        # (meant: a word said several times on purpose, "при приходе", millimetres)
        for same in ("Нет, нет, нет, так нельзя.", "Да да, очень очень хорошо.", "При приходе: 5 мм.",
                     "Вот вот.", "А здесь, а там."):
            self.check(same, same)

    def test_mixed_scripts_and_spacing(self):
        self.check("Так,oкей, ретеншн и реetention, Viкl LifeTime, одно FД.",
                   "Так, окей, ретеншн и reetention, Vikl LifeTime, одно FD.")
        self.check("Подожди,подожди. 5,3 темнее.. Он ушёл....", "Подожди, подожди. 5,3 темнее. Он ушёл...")
        self.check("—— Да, включил. — Включил?", "— Да, включил. — Включил?")

    def test_verbatim_and_outputs(self):
        segs = [Seg(0, 1, "Э-э, привет.", speaker="You"), Seg(1, 2, "А-а.", speaker="Person 1"),
                Seg(2, 3, "Мы мы начали.", speaker="You")]
        md = nt.meeting_md("T", None, 3, segs, {})
        self.assertIn("*[00:00]* Привет. Мы начали.", md)
        self.assertNotIn("Person 1", md)  # only a filler: nothing left of it
        try:
            nt.VERBATIM = True
            self.assertEqual(nt.tidy("Э-э, привет."), "Э-э, привет.")
        finally:
            nt.VERBATIM = False


class EnglishTerms(unittest.TestCase):
    """GigaAM's words with Whisper's English words put in (swap_english, english_terms)."""

    @staticmethod
    def timed(spec):  # "word@start-end ..." with Whisper's/GigaAM's leading spaces
        return words(spec)

    def test_garbled_terms_are_swapped(self):
        mine = self.timed("в@0-0.2 компании@0.2-0.8 Daita@0.9-1.2 Doh,@1.2-1.5 то@1.6-1.7 есть@1.7-2")
        theirs = self.timed("в@0-0.2 компании@0.2-0.8 Datadog,@0.9-1.5 то@1.6-1.7 есть@1.7-2")
        out, n = nt.swap_english(mine, theirs)
        self.assertEqual(("".join(w.text for w in out).strip(), n), ("в компании Datadog, то есть", 1))

    def test_cyrillic_spelling_and_russian_endings(self):
        mine = self.timed("на@0-0.2 ворнинги,@0.3-0.9 там,@1-1.3 не@1.4-1.5 знаю,@1.5-1.8 GPU-шки@1.9-2.6")
        theirs = self.timed("на@0-0.2 warning,@0.3-0.9 там,@1-1.3 не@1.4-1.5 знаю,@1.5-1.8 GPU@1.9-2.4")
        out, n = nt.swap_english(mine, theirs)
        self.assertEqual("".join(w.text for w in out).strip(), "на warning-и, там, не знаю, GPU-шки")
        self.assertEqual(n, 2)

    def test_pieces_join_and_unlike_words_stay(self):
        mine = self.timed("упомянул@0-0.6 OneOn-On.@0.7-1.4 Допустим@1.5-2")
        theirs = [Word(0.0, 0.6, " упомянул"), Word(0.7, 0.9, " one"), Word(0.9, 1.1, "-on"),
                  Word(1.1, 1.3, "-one"), Word(1.3, 1.4, "."), Word(1.5, 2.0, " Допустим")]
        out, _ = nt.swap_english(mine, theirs)
        self.assertEqual("".join(w.text for w in out).strip(), "упомянул one-on-one. Допустим")
        # (too unlike to swap: "ван-нлан" for "one-on-one" stays as GigaAM wrote it)
        out, n = nt.swap_english(self.timed("ван-нлан@0.7-1.4"), theirs[1:4])
        self.assertEqual(("".join(w.text for w in out).strip(), n), ("ван-нлан", 0))
        # nothing English-sounding where Whisper heard English: GigaAM stays
        out, n = nt.swap_english(self.timed("потом@0-0.5 мы@0.6-0.8"), self.timed("Wave@0-0.5 to@0.6-0.8"))
        self.assertEqual(("".join(w.text for w in out).strip(), n), ("потом мы", 0))

    def test_same_words_keep_gigaam_spelling(self):
        out, n = nt.swap_english(self.timed("в@0-0.2 Google@0.3-0.6 Play@0.6-0.9"),
                                 self.timed("в@0-0.2 google@0.3-0.6 play@0.6-0.9"))
        self.assertEqual(("".join(w.text for w in out).strip(), n), ("в Google Play", 0))

    def test_only_sentences_with_latin_go_to_whisper(self):
        class FakeWhisper:
            def __init__(self):
                self.calls = []

            def generate(self, samples, **kw):
                self.calls.append((samples.size / RATE, kw["language"]))
                w = type("W", (), {"start_ts": 0.3, "end_ts": 0.9, "word": " Datadog"})
                return type("R", (), {"words": [w]})
        segs = [Seg(0, 2, "Привет всем.", words("Привет@0-0.5 всем.@0.5-2")),
                Seg(10, 12, "Это Data Dog.", words("Это@10-10.2 Data@10.3-10.6 Dog.@10.6-10.9"))]
        fake = FakeWhisper()
        out, n, seconds = nt.english_terms(fake, np.zeros(20 * RATE, np.float32), segs, "ru")
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][1], "<|ru|>")
        self.assertAlmostEqual(seconds, 2 + 2 * nt.TERM_PAD)
        self.assertEqual([s.text for s in out], ["Привет всем.", "Это Datadog."])
        self.assertEqual(n, 1)


class Echo(unittest.TestCase):
    """System audio 0-10 s, leaking into the microphone at -20 dB; you speak 10-12 s."""

    def setUp(self):
        self.remote = np.zeros(12 * RATE, np.float32)
        self.remote[:10 * RATE] = noise(10, 0.1, 1)
        self.mic = self.remote * 0.1 + noise(12, 0.001, 2)
        self.mic[10 * RATE:] += noise(2, 0.1, 3)

    def test_echo_words_are_cut_from_your_sentence(self):
        seg = Seg(8, 12, "budget is fine yes I agree",
                  words("budget@8.5-9.0 is@9.0-9.3 fine@9.3-9.9 yes@10.1-10.5 I@10.6-10.8 agree@10.8-11.5"),
                  "You")
        kept, cut = nt.drop_echo([seg], [], self.mic, self.remote)
        self.assertEqual(cut, 3)
        self.assertEqual([(k.text, k.start) for k in kept], [("yes I agree", 10.1)])

    def test_their_last_word_as_you_start_talking(self):
        # the volume test misses it (you are already loud there); the same word at the same moment is theirs
        theirs = [Seg(7, 10, "the budget is fine", words("the@7.0-7.3 budget@7.3-8.0 is@8.0-9.0 fine@9.0-9.95"),
                      "Person 1")]
        seg = Seg(9.9, 12, "fine yes I agree fine", words("fine@9.9-10.2 yes@10.3-10.6 I@10.6-10.8 agree@10.8-11.4 "
                                                         "fine@11.5-11.9"), "You")
        mic = self.mic.copy()
        mic[int(9.9 * RATE):10 * RATE] += noise(0.1, 0.1, 7)
        kept, cut = nt.drop_echo([seg], theirs, mic, self.remote)
        self.assertEqual(cut, 1)          # your own "fine" later on stays
        self.assertEqual([k.text for k in kept], ["yes I agree fine"])

    def test_headphones_nothing_cut(self):
        mic = noise(12, 0.001, 4)
        mic[10 * RATE:] += noise(2, 0.1, 5)
        seg = Seg(10, 12, "yes I agree", words("yes@10.1-10.5 I@10.6-10.8 agree@10.8-11.5"), "You")
        self.assertEqual(nt.drop_echo([seg], [], mic, self.remote), ([seg], 0))

    def test_talking_over_the_other_side_stays(self):
        mic = self.mic.copy()
        mic[5 * RATE:7 * RATE] += noise(2, 0.1, 6)
        seg = Seg(5, 7, "wait a second", words("wait@5.1-5.5 a@5.6-5.8 second@5.8-6.6"), "You")
        self.assertEqual(nt.drop_echo([seg], [], mic, self.remote), ([seg], 0))

    def test_without_word_timestamps_by_text(self):
        none = np.zeros(0, np.float32)
        theirs = [Seg(10, 13, "Let's look at the slide with the budget.", [], "Person 1"),
                  Seg(0.8, 3, "Давайте начнём встречу.", [], "Person 2")]
        mine = [Seg(10.2, 13.1, "let's look at the slide with the budget", [], "You"),
                Seg(1, 3, "Давайте начнём встречу", [], "You"),
                Seg(14, 15, "Yes, I agree with that.", [], "You")]
        kept, cut = nt.drop_echo(mine, theirs, none, none)
        self.assertEqual([k.text for k in kept], ["Yes, I agree with that."])
        self.assertEqual(cut, 12)


class Output(unittest.TestCase):
    def test_meeting_markdown(self):
        md = nt.meeting_md("Meeting 2026-10-12 10:41", None, 125.0,
                           [Seg(0, 2, "Hi all.", [], "You"), Seg(2.5, 5, "Привет.", [], "Person 1"),
                            Seg(70, 75, "Bye.", [], "Person 2"), Seg(3700, 3701, "Late.", [], "You")],
                           {"Language": "en"})
        self.assertIn("- **Speakers:** You, Person 1, Person 2\n", md)
        self.assertIn("- **Duration:** 2m 5s\n", md)
        self.assertIn("### Person 1\n\n*[00:02]* Привет.\n", md)
        self.assertIn("*[01:10]* Bye.", md)
        self.assertIn("*[1:01:40]* Late.", md)
        self.assertNotIn("Date", md)

    def test_file_outputs_with_speakers(self):
        t = nt.Transcript([Seg(0, 2, "Hello.", [], "Speaker 1"), Seg(2, 4, "Hi.", [], "Speaker 2")],
                          4.0, 1.0, "en", 0)
        self.assertIn("Speaker 2: Hi.", nt.to_srt(t))
        self.assertIn("[00:00:02] **Speaker 2:** Hi.", nt.to_md(t, Path("x.ogg"), {}))
        self.assertEqual(nt.to_txt(t), "Speaker 1: Hello.\n\nSpeaker 2: Hi.\n")

    def test_file_outputs_without_speakers_unchanged(self):
        t = nt.Transcript([Seg(0, 2, "Hello."), Seg(2, 4, "Hi.")], 4.0, 1.0, "en", 0)
        self.assertEqual(nt.to_txt(t), "Hello. Hi.\n")
        self.assertIn("[00:00:00] Hello. Hi.", nt.to_md(t, Path("x.ogg"), {}))
        self.assertNotIn(":", nt.to_srt(t).split("\n")[2])


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg (npu-transcribe decodes with it)")
class MeetingFolder(unittest.TestCase):
    def test_parts_stay_in_step(self, tmp=Path(__file__).resolve().parent / ".work-speakers"):
        import wave
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        try:
            def wav(name, seconds):
                with wave.open(str(tmp / name), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(RATE)
                    w.writeframes(b"\x00\x10" * int(seconds * RATE))
            wav("part-1-mic.wav", 2.0)
            wav("part-1-remote.wav", 1.5)   # shorter: padded, so part 2 starts at 2.0 s on both
            wav("part-2-mic.wav", 1.0)
            wav("part-2-remote.wav", 1.0)
            (tmp / "meeting.json").write_text("{}")
            (tmp / "part-2.start").write_text("1760000100.25\n")
            mic, remote, parts = nt.read_meeting(tmp)
            self.assertEqual((mic.size, remote.size), (3 * RATE, 3 * RATE))
            self.assertEqual(float(remote[int(1.7 * RATE)]), 0.0)
            self.assertNotEqual(float(remote[int(2.1 * RATE)]), 0.0)
            self.assertEqual(parts, [nt.Part(0.0, 2.0, None), nt.Part(2.0, 1.0, 1760000100.25)])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_every_sample_read_is_counted(self, tmp=Path(__file__).resolve().parent / ".work-speakers"):
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        try:
            sound = b"\x00\x10" * RATE
            whole = Live.finished(sound)
            (tmp / "part-1-mic.wav").write_bytes(whole)
            (tmp / "part-1-remote.wav").write_bytes(Live.header())   # (the recorder stopped right away)
            (tmp / "part-2-mic.wav").write_bytes(b"")
            (tmp / "part-2-remote.wav").write_bytes(whole)
            read = {}
            nt.read_meeting(tmp, read)
            self.assertEqual(read, {"part-1-mic.wav": 2 * RATE, "part-1-remote.wav": 0,
                                    "part-2-mic.wav": 0, "part-2-remote.wav": 2 * RATE})
            self.assertTrue(nt.all_heard(tmp, read))
            for name, content in (("part-1-remote.wav", bytes(2 * RATE)),             # (no WAV at all)
                                  ("part-2-mic.wav", Live.finished(sound, size=RATE))):  # (more than it says)
                with self.subTest(name):
                    before = (tmp / name).read_bytes()
                    (tmp / name).write_bytes(content)
                    read = {}
                    nt.read_meeting(tmp, read)
                    self.assertFalse(nt.all_heard(tmp, read))
                    (tmp / name).write_bytes(before)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_in_person_has_no_remote_tracks(self, tmp=Path(__file__).resolve().parent / ".work-speakers"):
        import wave
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        try:
            for n in (1, 2):
                with wave.open(str(tmp / f"part-{n}-mic.wav"), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(RATE)
                    w.writeframes(b"\x00\x10" * RATE)
            mic, remote, parts = nt.read_meeting(tmp)
            self.assertEqual((mic.size, remote.size, len(parts)), (2 * RATE, 2 * RATE, 2))
            self.assertFalse(remote.any())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class MicOff(unittest.TestCase):
    """The call log of BMeet's Chrome extension -> when your microphone is left out."""
    T = 1_760_000_000.0

    def log(self, *spec):  # (seconds after T, call, live)
        return [(self.T + t, call, live) for t, call, live in spec]

    def test_muted_stretch(self):
        log = self.log((0, True, True), (5, True, True), (10, True, False), (15, True, False),
                       (20, True, False), (24, True, True), (29, True, True))
        parts = [nt.Part(0.0, 60.0, self.T - 2.0)]  # the recording started 2 s before the log
        # muted 10..24 s, minus LIVE_LEAD before the sound at 24 s; +2 s in the recording
        self.assertEqual(nt.muted_spans(log, parts), [(12.0, 26.0 - nt.LIVE_LEAD)])

    def test_across_a_pause(self):
        log = self.log((0, True, True), (10, True, False), (20, True, False), (30, True, True))
        # part 1: T-5..T+15, paused, part 2: T+25..T+45 (muted 10 s .. 30 s - LIVE_LEAD)
        parts = [nt.Part(0.0, 20.0, self.T - 5.0), nt.Part(20.0, 20.0, self.T + 25.0)]
        self.assertEqual(nt.muted_spans(log, parts), [(15.0, 20.0), (20.0, 25.0 - nt.LIVE_LEAD)])

    def test_lines_go_stale(self):  # the extension stopped talking: no longer muted after CALL_STALE
        log = self.log((0, True, True), (10, True, False))
        self.assertEqual(nt.muted_spans(log, [nt.Part(0.0, 100.0, self.T)]),
                         [(10.0, 10.0 + nt.CALL_STALE)])

    def test_no_call_or_never_live(self):
        parts = [nt.Part(0.0, 60.0, self.T)]
        self.assertEqual(nt.muted_spans(self.log((0, False, False), (30, False, False)), parts), [])
        # a call in which no sound was ever seen: the extension cannot see that microphone
        self.assertEqual(nt.muted_spans(self.log((0, True, False), (5, True, False)), parts), [])
        self.assertEqual(nt.muted_spans([], parts), [])

    def test_short_gaps_and_unplaced_parts(self):
        short = 10 + nt.LIVE_LEAD + nt.MIN_MUTED_SECONDS - 0.3  # muted for 0.3 s less than the minimum
        log = self.log((0, True, True), (10, True, False), (short, True, True))
        self.assertEqual(nt.muted_spans(log, [nt.Part(0.0, 60.0, self.T)]), [])
        log = self.log((0, True, True), (10, True, False), (30, True, True))
        self.assertEqual(nt.muted_spans(log, [nt.Part(0.0, 60.0, None)]), [])

    def test_read_call_log_and_silence(self, tmp=Path(__file__).resolve().parent / ".work-speakers"):
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        try:
            (tmp / "call-mic.jsonl").write_text(
                '{"t": 20.5, "call": true, "live": false}\nnot json\n{"t": 10, "call": true, "live": true}\n')
            self.assertEqual(nt.read_call_log(tmp), [(10.0, True, True), (20.5, True, False)])
            self.assertEqual(nt.read_call_log(tmp / "missing"), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        x = np.ones(5 * RATE, np.float32)
        nt.silence(x, [(1.0, 2.5)])
        self.assertEqual(float(x[:RATE].min()), 1.0)
        self.assertEqual(float(x[RATE:int(2.5 * RATE)].max()), 0.0)
        self.assertEqual(float(x[int(2.5 * RATE):].min()), 1.0)


class YourVoice(unittest.TestCase):
    class Models:
        EMB_SECONDS = 4.0

        def __init__(self, vec):
            self.vec, self.pieces = vec, []

        def embed(self, pieces):
            self.pieces += pieces
            return np.array([self.vec for _ in pieces])

    def test_self_print_from_your_longest_lines(self):
        models = self.Models(np.array([3.0, 4.0]))
        mine = [Seg(i * 10.0, i * 10.0 + 6.0, "x") for i in range(6)] + [Seg(70.0, 71.0, "short")]
        fp = nt.self_print(models, np.zeros(80 * RATE, np.float32), mine)
        self.assertEqual(fp, [0.6, 0.8])
        self.assertEqual(len(models.pieces), 6)
        self.assertTrue(all(p.size == 4 * RATE for p in models.pieces))  # the middle 4 s
        # too little of your speech: nothing learned
        self.assertIsNone(nt.self_print(models, np.zeros(80 * RATE, np.float32), mine[:2]))
        # one long line (sentences Whisper joined): several 4 s pieces from its middle
        models.pieces = []
        self.assertEqual(nt.self_print(models, np.zeros(80 * RATE, np.float32), [Seg(10.0, 30.0, "long")]), [0.6, 0.8])
        self.assertEqual([p.size for p in models.pieces], [4 * RATE] * 4)

    def test_learn_self_keeps_the_latest_and_skips_strangers(self, tmp=Path(__file__).resolve().parent / ".work-speakers"):
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            self.assertEqual(nt.load_self(tmp), [])
            self.assertTrue(nt.learn_self(tmp, [1.0, 0.0], "m1"))
            self.assertTrue(nt.learn_self(tmp, [0.9, 0.1], "m2"))
            self.assertFalse(nt.learn_self(tmp, [0.0, 1.0], "m3"))   # someone else
            self.assertTrue(nt.learn_self(tmp, [0.95, 0.05], "m2"))  # same meeting again: replaced
            self.assertEqual(nt.load_self(tmp), [[1.0, 0.0], [0.95, 0.05]])
            self.assertEqual((tmp / "you.json").stat().st_mode & 0o777, 0o600)
            for i in range(nt.MAX_SELF_PRINTS + 3):
                nt.learn_self(tmp, [1.0, 0.0], f"n{i}")
            self.assertEqual(len(nt.load_self(tmp)), nt.MAX_SELF_PRINTS)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FakeEngine:
    """Stands in for the speech models in the live tests: each phrase it is given is the
    scripted text whose level (RMS of the phrase's loud part) is nearest, its words spread
    over the loud part. Like Whisper with word timestamps (generate), or GigaAM (words)."""

    def __init__(self, script: list[tuple[float, str]]) -> None:
        self.script, self.device, self.model_dir, self.calls = script, "NPU", Path("fake-whisper"), 0

    def heard(self, block: np.ndarray) -> list:
        self.calls += 1
        loud = nt.frame_rms(block, RATE // 20)
        level = float(np.percentile(loud, 90)) if loud.size else 0.0
        on = np.flatnonzero(loud >= level / 2)
        if level == 0 or not on.size:
            return []
        text = min(self.script, key=lambda s: abs(np.log(s[0] / level)))[1].split()
        a, b = on[0] * 0.05, (on[-1] + 1) * 0.05
        step = (b - a) / len(text)
        return [Word(a + i * step, a + (i + 0.9) * step, " " + w) for i, w in enumerate(text)]

    def generate(self, block, **kwargs):  # Whisper
        from types import SimpleNamespace as NS
        ws = self.heard(block)
        chunks = [NS(text=" ".join(w.text.strip() for w in ws), start_ts=ws[0].start, end_ts=ws[-1].end)] if ws else []
        return NS(chunks=chunks, language="<|en|>",
                  words=[NS(word=w.text, start_ts=w.start, end_ts=w.end) for w in ws])


class FakeGigaAM(nt.GigaAM):
    def __init__(self, script: list[tuple[float, str]]) -> None:  # (no model)
        self.fake, self.device = FakeEngine(script), "NPU"

    def words(self, block):
        return self.fake.heard(block)


class FakeEngines:
    def __init__(self, engine) -> None:
        self.engine, self._whisper = engine, None

    def for_language(self, language, words=False):
        return self.engine, language


class MeetingLanguage(unittest.TestCase):
    """Run the real engine choice for both platforms, with scripted Whisper answers."""

    class Whisper:
        word_timestamps = True
        device = "test"

        def __init__(self, model_dir):
            self.model_dir = model_dir
            self.answers = {}
            self.calls = []
            self.spoken = []

        def sample(self, block):
            return round(float(np.max(np.abs(block))) * 100)

        def ready_for_detection(self):
            self.calls.append(("ready",))

        def detect(self, block):
            sample = self.sample(block)
            self.calls.append(("free", sample, block.size))
            return self.answers.get(sample, ("en", None))[0]

        def detect_among(self, block, languages):
            sample = self.sample(block)
            self.calls.append(("among", sample, tuple(languages)))
            probabilities = self.answers.get(sample, (None, None))[1]
            return {"language": max(languages, key=probabilities.get),
                    "probabilities": probabilities} if probabilities else None

        def generate(self, block, **kwargs):
            from types import SimpleNamespace as NS
            sample = self.sample(block)
            if not kwargs.get("return_timestamps", True):
                self.calls.append(("openvino", sample, kwargs))
                language = self.answers.get(sample, ("en", None))[0]
                return NS(language=f"<|{language}|>") if language else None
            language = kwargs.get("language", "<|en|>")
            self.spoken.append((sample, language))
            text = "Sample text."
            return NS(language=language, words=[], chunks=[NS(text=text, start_ts=0, end_ts=1)])

    def setUp(self):
        import os
        import tempfile
        from unittest import mock

        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.tmp / "config/bmeet"
        self.config.mkdir(parents=True)
        self.setting = self.config / "meeting-language"
        self.model = self.tmp / "model"
        self.model.mkdir()
        (self.model / nt.MODEL_FILE).touch()
        (self.model / "generation_config.json").write_text(
            '{"lang_to_id": {"<|en|>": 1, "<|ru|>": 2, "<|de|>": 3, "<|fr|>": 4}}')
        self.whisper = self.Whisper(self.model)
        self.enterContext(mock.patch.dict(os.environ, XDG_CONFIG_HOME=str(self.config.parent),
                                          BMEET_RECORDING_FILE=str(self.tmp / "recording")))
        self.enterContext(mock.patch.multiple(nt, MAC=True, VERBATIM=False,
                                              WhisperANE=mock.Mock(return_value=self.whisper),
                                              Whisper=mock.Mock(return_value=self.whisper),
                                              pick_devices=mock.Mock(return_value=["test"]),
                                              diarize=mock.Mock(return_value=([], {}, {}))))
        self.enterContext(mock.patch.object(nt.Engines, "speakers", return_value=mock.Mock(device="test")))
        self.enterContext(mock.patch.object(nt, "speaker_models_missing", return_value=[]))
        self.enterContext(mock.patch.object(nt, "record_history"))
        self.log = self.enterContext(mock.patch.object(nt, "log"))

    def run_cli(self, *args):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest import mock

        # The CLI checks for ffmpeg/ffprobe, but this fixture supplies the audio in memory.
        with redirect_stdout(StringIO()), mock.patch.object(nt.shutil, "which", return_value="unused"):
            result = nt.main(["--model", str(self.model), "--engine", "whisper", *args])
        self.assertEqual(result, 0, self.log.call_args_list)

    def speaker_pass(self, remote=None, mic=None, *args):
        from unittest import mock

        if remote is None:
            remote = np.full(RATE * 2, 0.15, np.float32)
        if mic is None:
            mic = np.full(RATE * 2, 0.09, np.float32)
        dest = self.tmp / "Meetings/output.md"   # (never in the recording's own folder)
        dest.parent.mkdir(exist_ok=True)
        with mock.patch.object(nt, "read_meeting", return_value=(mic, remote, [])):
            self.run_cli("--meeting", str(self.tmp), "--output", str(dest), *args)
        return dest.read_text() if dest.exists() else None

    def live_pass(self, *args, named=True, meanwhile=None):
        """named: the recorder names the folder, as it does before its first part. meanwhile: what
        happens between two looks, in order (the recorder ends); no clock or recorder needed."""
        import threading
        from types import SimpleNamespace
        from unittest import mock

        pointer = self.tmp / "recording"
        if named:
            pointer.write_text(f"{self.tmp}\n")
        steps = iter(meanwhile or [pointer.unlink])

        class Between(threading.Event):
            def wait(self, timeout=None):
                next(steps)()
        (self.tmp / "part-1.start").touch()
        for name, level, start in (("mic", 0.09, 4), ("remote", 0.15, 1)):
            samples = np.r_[np.zeros(start * RATE), np.full(2 * RATE, level), np.zeros(RATE)]
            (self.tmp / f"part-1-{name}.wav").write_bytes(Live.header() + Live.pcm(samples))
        with mock.patch.object(nt.signal, "signal"), mock.patch.object(nt, "threading", SimpleNamespace(Event=Between)):
            self.run_cli("--live", str(self.tmp), *args)
        self.assertTrue((self.tmp / "live.done").exists())

    # -- what each pass says of its result (bmeet-meeting deletes a recording only on that)

    def proof(self, name):
        import json
        return json.loads((self.tmp / name).read_text())

    @staticmethod
    def sha256(file):
        import hashlib
        return hashlib.sha256(file.read_bytes()).hexdigest()

    def fail_block(self, level):
        """The block whose loudest sample is `level` (in %) cannot be transcribed."""
        from unittest import mock
        generate = self.whisper.generate
        return mock.patch.object(self.whisper, "generate", lambda block, **kwargs: None
                                 if self.whisper.sample(block) == level else generate(block, **kwargs))

    def test_a_whole_live_transcript_says_so(self):
        self.setting.write_text("de")
        self.live_pass()
        self.assertEqual(self.proof("live.done"), {
            "complete": True, "sha256": self.sha256(self.tmp / "live.md"),
            "audio": {"part-1-mic.wav": 2 * 7 * RATE, "part-1-remote.wav": 2 * 4 * RATE}})

    def test_a_live_transcript_that_lacks_a_failed_block_is_not_whole(self):
        self.setting.write_text("de")
        with self.fail_block(9):
            self.live_pass()
        self.assertIs(self.proof("live.done")["complete"], False)
        self.assertIn("Sample text.", (self.tmp / "live.md").read_text())

    def test_a_live_transcript_ended_while_the_meeting_records_is_not_whole(self):
        # (SIGTERM, or a speaker pass started: the recorder still names this folder)
        self.setting.write_text("de")
        self.live_pass(meanwhile=[(self.tmp / "speaker-pass").touch])
        self.assertIs(self.proof("live.done")["complete"], False)

    def test_a_live_transcript_goes_on_when_one_look_at_the_pointer_fails(self):
        # (an I/O error is no end: the recorder names the folder still, and what it records then counts)
        from unittest import mock
        self.setting.write_text("de")
        pointer, read, broken = self.tmp / "recording", Path.read_text, []

        def read_text(path, *args, **kwargs):
            if path == pointer and broken:
                raise OSError(broken.pop(), "Input/output error")
            return read(path, *args, **kwargs)

        def later():
            with (self.tmp / "part-1-mic.wav").open("ab") as f:
                f.write(Live.pcm(np.r_[np.full(2 * RATE, 0.07), np.zeros(RATE)]))
        with mock.patch.object(Path, "read_text", read_text):
            self.live_pass(meanwhile=[lambda: broken.append(5), later, pointer.unlink])
        self.assertIn(7, [level for level, _ in self.whisper.spoken])
        self.assertIs(self.proof("live.done")["complete"], True)

    def test_a_live_transcript_that_never_saw_the_pointer_is_not_whole(self):
        # (the recorder could not write it: the wait for it ends, and nothing says the recording did)
        from unittest import mock
        self.setting.write_text("de")
        with mock.patch.object(nt, "LIVE_START", -1):
            self.live_pass(named=False)
        self.assertIs(self.proof("live.done")["complete"], False)

    def append(self, name, sound=b"\x00\x10" * 1200):
        """75 ms more of sound in a track's file (made, with its header, if it is not there)."""
        file = self.tmp / name
        with file.open("ab") as f:
            f.write(sound if file.stat().st_size else Live.header() + sound)

    def while_transcribed(self, then, level=None):
        """`then` happens while the first block is transcribed (level: the first whose loudest
        sample is that, in %)."""
        from unittest import mock
        generate, steps = self.whisper.generate, [then]

        def go(block, **kwargs):
            if steps and level in (None, self.whisper.sample(block)):
                steps.pop()()
            return generate(block, **kwargs)
        return mock.patch.object(self.whisper, "generate", go)

    def test_sound_a_live_transcript_did_not_read_makes_it_not_whole(self):
        from contextlib import nullcontext
        self.setting.write_text("de")
        pointer, mic = self.tmp / "recording", self.tmp / "part-1-mic.wav"

        def unreadable():
            self.append(mic.name)
            mic.chmod(0)
            pointer.unlink()

        def last():   # (one more phrase, and the recorder ends: the last look reads it)
            self.append(mic.name, Live.pcm(np.r_[np.full(2 * RATE, 0.07), np.zeros(RATE)]))
            pointer.unlink()
        for case, during, meanwhile, whole in (
                ("the end", None, [last], True),
                ("a header only", lambda: self.append("part-2-mic.wav", b""), [last], True),
                ("written after the last look", lambda: self.append(mic.name), [last], False),
                ("not readable at the last look", None, [unreadable], False),
                ("the next part, without its start", lambda: self.append("part-2-mic.wav"), [last], False),
                ("a part after a gap", lambda: self.append("part-7-remote.wav"), [last], False)):
            with self.subTest(case):
                for file in self.tmp.glob("part-*"):
                    file.unlink()
                self.whisper.spoken.clear()
                with self.while_transcribed(during, 7) if during else nullcontext():
                    self.live_pass(meanwhile=meanwhile)
                if meanwhile == [last]:
                    self.assertIn(7, [level for level, _ in self.whisper.spoken])
                self.assertIs(self.proof("live.done")["complete"], whole)

    def test_a_live_transcript_that_lacks_an_unreadable_track_is_not_whole(self):
        self.setting.write_text("de")
        write = Path.write_bytes
        from unittest import mock
        for part, bad, whole in ((b"", b"", True), (Live.header(), b"", True), (b"", bytes(100), False),
                                 (b"RIFX", bytes(100), False)):
            with self.subTest(part=part[:4], bad=len(bad)), \
                    mock.patch.object(Path, "write_bytes", lambda f, data: write(
                        f, part + bad if f.name == "part-1-remote.wav" else data)):
                self.live_pass()
                self.assertIs(self.proof("live.done")["complete"], whole)

    def test_a_live_transcript_of_parts_says_whether_each_was_read(self):
        # The first part's track cannot be read, the second one's can: what is missing stays missing
        self.setting.write_text("de")
        (self.tmp / "part-2.start").touch()
        (self.tmp / "part-2-mic.wav").write_bytes(Live.header() + Live.pcm(np.full(RATE, 0.09)))
        self.live_pass()
        self.assertIs(self.proof("live.done")["complete"], True)
        from unittest import mock
        write = Path.write_bytes
        with mock.patch.object(Path, "write_bytes", lambda f, data: write(
                f, bytes(100) if f.name == "part-1-mic.wav" else data)):
            self.live_pass()
        self.assertIs(self.proof("live.done")["complete"], False)

    def test_a_speaker_pass_names_the_transcript_it_wrote(self):
        self.setting.write_text("de")
        self.speaker_pass()
        out = self.tmp / "Meetings/output.md"
        self.assertEqual(self.proof("speaker-done"),
                         {"file": str(out), "audio": {}, "complete": True, "sha256": self.sha256(out)})

    def test_a_speaker_pass_that_wrote_next_to_an_edit_names_that_file(self):
        self.setting.write_text("de")
        out = self.tmp / "Meetings/output.md"
        out.parent.mkdir()
        out.write_text("before")
        generate = self.whisper.generate

        def edited(block, **kwargs):
            import os
            out.write_text("mine")
            os.utime(out, ns=(1, 1))
            return generate(block, **kwargs)
        from unittest import mock
        with mock.patch.object(self.whisper, "generate", edited):
            self.assertEqual(self.speaker_pass(), "mine")
        beside = self.tmp / "Meetings/output-speakers.md"
        self.assertEqual(self.proof("speaker-done"),
                         {"file": str(beside), "audio": {}, "complete": True, "sha256": self.sha256(beside)})

    def test_a_speaker_pass_that_lacks_a_failed_block_is_not_whole(self):
        self.setting.write_text("de")
        with self.fail_block(9):
            self.assertIsNone(self.speaker_pass())
        self.assertIn("Sample text.", (self.tmp / "output.md").read_text())   # (in the recording: see below)
        self.assertIs(self.proof("speaker-done")["complete"], False)

    def test_a_speaker_pass_is_whole_only_with_every_sample_of_the_recording(self):
        # (the real files, decoded by ffmpeg: the recorder's own format comes out to the last sample)
        from contextlib import nullcontext
        from unittest import mock
        self.setting.write_text("de")
        sound = Live.pcm(np.full(2 * RATE, 0.09))
        whole = Live.finished(sound)
        decode = nt.decode_all

        def short(path):   # (75 ms are missing at the end)
            samples = decode(path)
            return samples[:-1200] if path.name == "part-1-mic.wav" else samples
        other_rate = whole.replace(RATE.to_bytes(4, "little"), (48000).to_bytes(4, "little"), 1)
        for case, mic, during, decoder, expected in (
                ("the end", whole, None, None, True),
                ("sizes not final (a recorder that crashed)", Live.header() + sound, None, None, True),
                ("a header only", Live.header(), None, None, True),
                ("an empty file", b"", None, None, True),
                ("75 ms short", whole, None, short, False),
                ("more than its header says", Live.finished(sound, size=RATE), None, None, False),
                ("no WAV", bytes(2 * RATE), None, None, False),
                ("another format", other_rate, None, None, False),
                ("written while it ran", whole, lambda: self.append("part-1-mic.wav"), None, False),
                ("a part made while it ran", whole, lambda: self.append("part-4-mic.wav"), None, False),
                ("a header made while it ran", whole, lambda: self.append("part-4-mic.wav", b""), None, True)):
            with self.subTest(case):
                for file in self.tmp.glob("part-*"):
                    file.unlink()
                (self.tmp / "part-1-mic.wav").write_bytes(mic)
                (self.tmp / "part-1-remote.wav").write_bytes(Live.finished(Live.pcm(np.full(2 * RATE, 0.15))))
                with self.while_transcribed(during) if during else nullcontext(), \
                        mock.patch.object(nt, "decode_all", decoder or decode):
                    self.run_cli("--meeting", str(self.tmp), "--output", str(self.tmp / "output.md"))
                self.assertIs(self.proof("speaker-done")["complete"], expected)

    def real_pass(self, out, during=lambda: None):
        """The speaker pass of a whole recording as bmeet-meeting starts it, `during` done while it
        transcribes: what it notified, (title, ok, the file it names)."""
        from unittest import mock
        for name, level in (("mic", 0.09), ("remote", 0.15)):
            (self.tmp / f"part-1-{name}.wav").write_bytes(Live.finished(Live.pcm(np.full(2 * RATE, level))))
        with self.while_transcribed(during), mock.patch.object(nt, "notify") as notify, \
                mock.patch.object(nt, "diarize", return_value=([Turn(0, 2, 0)], {0: [1.0, 0.0]}, {})):
            self.run_cli("--meeting", str(self.tmp), "--output", str(out), "--voices", str(self.tmp / "voices"),
                         "--notify")
        return [(title, ok, body[-1]) for ok, body, title in (call.args for call in notify.call_args_list)]

    def test_a_speaker_pass_that_is_not_whole_replaces_nothing(self):
        # On a Mac the live transcript is there already, and may have more: what the pass did hear
        # stays in the recording, marked, and nobody is told that the speakers are identified
        from contextlib import nullcontext
        from unittest import mock
        self.setting.write_text("de")
        done = "Meeting speakers identified"
        saved = "# M\n\n## Transcript\n\n### You\n\nall of the words\n"
        for case, mac, live, whole in (("whole", True, saved, True), ("whole, no live text", True, None, True),
                                       ("a failed block", True, saved, False),
                                       ("a failed block, no live text", True, None, False),
                                       ("a failed block on Linux", False, saved, False)):
            with self.subTest(case):
                out = self.tmp / case / "output.md"
                voices = self.tmp / "voices/meetings/output.json"
                out.parent.mkdir()
                voices.unlink(missing_ok=True)
                if live:
                    out.write_text(live)
                with nullcontext() if whole else self.fail_block(9), mock.patch.object(nt, "MAC", mac):
                    notes = self.real_pass(out)
                proof = self.proof("speaker-done")
                self.assertIs(proof["complete"], whole)
                self.assertEqual(self.sha256(self.tmp / proof["file"]), proof["sha256"])
                self.assertIn("Sample text.", (self.tmp / proof["file"]).read_text())
                if whole or not mac:
                    self.assertEqual((proof["file"], notes), (str(out), [(done, True, str(out))]))
                    self.assertTrue(voices.exists())
                    self.assertNotIn("Incomplete", out.read_text())
                    continue
                self.assertEqual((proof["file"], notes), ("output.md", []))   # (still found once the recording moves)
                self.assertEqual(out.read_text() if out.exists() else None, live)
                self.assertEqual([f.name for f in out.parent.iterdir()], ["output.md"] if live else [])
                self.assertFalse(voices.exists())    # (of the voices in another file than the saved one)
                head, _, _ = (self.tmp / "output.md").read_text().partition("\n## Transcript\n")
                self.assertIn("- **Incomplete:** ", head)

    def test_a_speaker_pass_never_replaces_what_is_next_to_an_edit(self):
        # The transcript was edited while the pass ran, and its place next to it is taken
        self.setting.write_text("de")
        for name, beside, before in (("output.md", "output-speakers.md", "before"),
                                     ("output-speakers.md", None, "before"),
                                     ("output-speakers.md", None, "mine")):   # (edited before the pass, not during it)
            with self.subTest(name, before=before):
                out = self.tmp / f"{before} {name}" / name
                out.parent.mkdir()
                out.write_text(before)
                texts = {name: "mine"}
                if beside:
                    texts[beside] = "mine too"
                    (out.parent / beside).write_text("mine too")

                def edit(out=out, before=before):
                    import os
                    if before != "mine":
                        out.write_text("mine")
                        os.utime(out, ns=(1, 1))
                self.assertEqual(self.real_pass(out, edit), [])
                self.assertEqual({f.name: f.read_text() for f in out.parent.iterdir()}, texts)
                proof = self.proof("speaker-done")
                self.assertEqual((proof["file"], proof["complete"]), (name, True))
                self.assertIn("Sample text.", (self.tmp / name).read_text())
                self.assertNotIn("Incomplete", (self.tmp / name).read_text())

    def test_a_speaker_pass_that_cannot_leave_its_proof_still_succeeds(self):
        self.setting.write_text("de")
        (self.tmp / "speaker-done").mkdir()
        self.assertIn("Sample text.", self.speaker_pass())   # (its exit code is 0: run_cli)
        self.assertEqual(list((self.tmp / "speaker-done").iterdir()), [])

    def test_fixed_setting_applies_to_both_speaker_tracks_without_detection(self):
        (self.config / "languages").write_text("en ru")
        self.setting.write_text(" \n DE ignored\n")
        md = self.speaker_pass()
        self.assertEqual(self.whisper.calls, [])
        self.assertEqual(self.whisper.spoken, [(15, "<|de|>"), (9, "<|de|>")])
        self.assertIn("- **Language:** de\n", md)

    def test_fixed_setting_applies_to_live_without_detection(self):
        self.setting.write_text("de")
        self.live_pass()
        self.assertEqual(self.whisper.calls, [])
        self.assertEqual(self.whisper.spoken, [(15, "<|de|>"), (9, "<|de|>")])

    def test_fixed_setting_also_applies_to_openvino(self):
        from unittest import mock

        self.setting.write_text("de")
        with mock.patch.object(nt, "MAC", False):
            self.speaker_pass()
        self.assertEqual(self.whisper.calls, [])
        self.assertEqual(self.whisper.spoken, [(15, "<|de|>"), (9, "<|de|>")])

    def test_auto_or_unusable_setting_detects_in_each_pass(self):
        for content in (None, b"AUTO later", b" \n", b"\xff", b"unknown", b"directory"):
            self.setting.unlink(missing_ok=True)
            with self.subTest(content=content):
                if content == b"directory":
                    self.setting.mkdir()
                elif content is not None:
                    self.setting.write_bytes(content)
                for run in (self.speaker_pass, self.live_pass):
                    self.whisper.calls.clear()
                    self.log.reset_mock()
                    run()
                    self.assertTrue(any(call[0] == "free" for call in self.whisper.calls))
                    warnings = [line.args[0] for line in self.log.call_args_list
                                if "meeting-language" in line.args[0]]
                    if content == b"unknown":
                        self.assertEqual(len(warnings), 1)
                        self.assertIn("unknown", warnings[0])
                    else:
                        self.assertFalse(warnings)
                if content == b"directory":
                    self.setting.rmdir()
                else:
                    self.setting.unlink(missing_ok=True)

    def test_malformed_model_language_list_does_not_stop_the_meeting(self):
        self.setting.write_text("ru")
        (self.model / "generation_config.json").write_text('{"lang_to_id": null}')
        self.assertIn("- **Language:** en\n", self.speaker_pass())
        self.assertTrue(any(call[0] == "free" for call in self.whisper.calls))
        warnings = [line.args[0] for line in self.log.call_args_list
                    if "meeting-language" in line.args[0]]
        self.assertEqual(warnings, ["WARNING: meeting-language: cannot read the model's languages; using auto"])

    def test_meeting_language_with_a_utf8_bom_is_used_without_detection(self):
        self.setting.write_text("ru", encoding="utf-8-sig")
        self.assertIn("- **Language:** ru\n", self.speaker_pass())
        self.assertEqual(self.whisper.calls, [])

    def test_without_a_model_language_list_the_setting_is_not_accepted(self):
        (self.model / "generation_config.json").unlink()
        self.setting.write_text("ru")
        self.assertIn("- **Language:** en\n", self.speaker_pass())
        self.assertTrue(any(call[0] == "free" for call in self.whisper.calls))

    def test_unknown_meeting_language_warning_shows_at_most_40_characters(self):
        word = "x" * 80
        self.setting.write_text(word)
        self.speaker_pass()
        warnings = [line.args[0] for line in self.log.call_args_list
                    if "meeting-language" in line.args[0]]
        self.assertEqual(len(warnings), 1)
        self.assertIn(word[:40], warnings[0])
        self.assertNotIn(word[:41], warnings[0])

    def test_explicit_language_wins_in_each_pass_without_reading_the_setting(self):
        from unittest import mock

        self.setting.write_text("de")
        read_text = Path.read_text

        def read(path, *args, **kwargs):
            self.assertNotEqual(path, self.setting)
            return read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read):
            self.speaker_pass(None, None, "--language", "fr")
            self.live_pass("--language", "fr")
        self.assertEqual(self.whisper.calls, [])
        self.assertEqual([language for _, language in self.whisper.spoken], ["<|fr|>"] * 4)

    def test_dictation_and_files_do_not_read_the_meeting_setting(self):
        from unittest import mock

        self.setting.write_text("de")
        read_text = Path.read_text

        def read(path, *args, **kwargs):
            self.assertNotEqual(path, self.setting)
            return read_text(path, *args, **kwargs)

        src = self.tmp / "audio.wav"
        src.touch()
        samples = np.full(RATE * 2, 0.15, np.float32)
        with mock.patch.object(Path, "read_text", read), \
             mock.patch.object(nt, "audio_blocks", side_effect=lambda _: nt.array_blocks(samples)), \
             mock.patch.object(nt, "probe_duration", return_value=2), \
             mock.patch.object(nt, "dictate_serve", return_value=0) as dictate:
            self.run_cli(str(src))
            self.run_cli("--dictate")
        self.assertEqual(dictate.call_args.args[0].language, "auto")
        self.assertEqual(self.whisper.spoken, [(15, "<|en|>")])

    def blocks(self, *levels):
        return np.repeat(np.array(levels, dtype=np.float32) / 100, 30 * RATE)

    def detect_over(self, *levels, candidates: str | None = "en ru", mac=True):
        from unittest import mock

        if candidates is not None:
            (self.config / "languages").write_text(candidates)
        self.whisper.calls.clear()
        self.whisper.spoken.clear()
        self.log.reset_mock()
        # Distinct levels identify the windows. Real cuts can land a little before 30 s;
        # these synthetic boundaries are already quiet, so test sampling without shifting them.
        with mock.patch.object(nt, "MAC", mac), \
             mock.patch.object(nt, "quietest_cut", side_effect=lambda samples, _: samples.size):
            return self.speaker_pass(self.blocks(*levels))

    def test_first_sample_does_not_decide_the_language(self):
        for first, rest in (("en", "ru"), ("ru", "en")):
            with self.subTest(first=first):
                self.whisper.answers = {10: (first, {first: 0.9, rest: 0.1}),
                                        20: (rest, {first: 0.1, rest: 0.9})}
                md = self.detect_over(10, 20, 20, 20)
                self.assertIn(f"- **Language:** {rest}\n", md)
                self.assertEqual({language for _, language in self.whisper.spoken}, {f"<|{rest}|>"})
                choices = [line.args[0] for line in self.log.call_args_list
                           if "meeting language:" in line.args[0]]
                self.assertEqual(len(choices), 1)
                for message in ("4/4 samples", f"{first} 25%", f"{rest} 75%", f"first sample: {first}"):
                    self.assertIn(message, choices[0])

    def test_only_a_strict_foreign_majority_overrides_probabilities(self):
        self.whisper.answers = {10: ("de", {"en": 0.1, "ru": 0.9}),
                                20: ("en", {"en": 0.4, "ru": 0.6})}
        for levels, winner in (((10, 10, 20), "de"), ((10, 20), "ru"), ((10, 20, 20), "ru")):
            with self.subTest(levels=levels):
                self.assertIn(f"- **Language:** {winner}\n", self.detect_over(*levels))

    def test_candidate_probability_sums_use_configuration_order_on_a_tie(self):
        self.whisper.answers = {10: ("en", {"en": 0.75, "ru": 0.25}),
                                20: ("ru", {"en": 0.25, "ru": 0.75})}
        self.assertIn("- **Language:** ru\n", self.detect_over(10, 20, candidates="ru en"))
        self.assertIn("- **Language:** en\n", self.detect_over(20, 10, candidates="en ru"))

    def test_without_probabilities_free_guesses_among_yours_decide(self):
        self.whisper.answers = {10: ("ru", None), 20: ("en", None),
                                30: ("de", None), 40: ("fr", None)}
        for levels, language, reason in (
            ((10, 10, 10), "ru", "free guesses among your languages"),
            ((10, 20), "ru", "free guesses among your languages"),
            ((30, 40), "en", "first of your languages, no usable answer"),
        ):
            with self.subTest(levels=levels):
                self.assertIn(f"- **Language:** {language}\n", self.detect_over(*levels))
                self.assertTrue(any(f"meeting language: {language} ({reason};" in line.args[0]
                                    for line in self.log.call_args_list))

    def test_without_probabilities_the_most_frequent_free_guess_wins(self):
        self.whisper.answers = {10: ("en", None), 20: ("ru", None)}
        self.assertIn("- **Language:** ru\n", self.detect_over(10, 20, 20, candidates="en ru"))
        self.assertTrue(any("meeting language: ru (free guesses among your languages;" in line.args[0]
                            for line in self.log.call_args_list))

    def test_probability_sum_not_the_number_of_candidate_wins(self):
        self.whisper.answers = {10: ("en", {"en": 0.55, "ru": 0.45}),
                                20: ("ru", {"en": 0.01, "ru": 0.99})}
        self.assertIn("- **Language:** ru\n", self.detect_over(10, 10, 20))

    def test_one_configured_language_unless_a_foreign_language_has_a_majority(self):
        self.whisper.answers = {10: ("de", None), 20: ("fr", None)}
        self.assertIn("- **Language:** ru\n", self.detect_over(10, 20, candidates="ru"))
        self.assertFalse(any(call[0] == "among" for call in self.whisper.calls))
        self.assertIn("- **Language:** fr\n", self.detect_over(10, 20, 20, candidates="ru"))

    def test_without_languages_most_free_guesses_win_and_the_first_breaks_a_tie(self):
        self.whisper.answers = {10: ("en", None), 20: ("ru", None), 30: ("de", None)}
        self.assertIn("- **Language:** ru\n", self.detect_over(10, 20, 20, 30, candidates=None))
        self.assertFalse(any(call[0] == "among" for call in self.whisper.calls))
        self.assertIn("- **Language:** en\n", self.detect_over(10, 20, 30, candidates=None))

    def test_one_nonsilent_block_keeps_the_free_guess(self):
        self.whisper.answers = {10: ("en", {"en": 0.1, "ru": 0.9})}
        self.assertIn("- **Language:** en\n", self.detect_over(0, 10, 0))
        self.assertEqual([c[:2] for c in self.whisper.calls if c[0] in ("free", "among")],
                         [("free", 10), ("among", 10)])

    def test_silence_or_no_answers_leave_the_language_unknown(self):
        self.whisper.answers = {10: (None, None), 20: (None, None)}
        md = self.detect_over(0, 0)
        # The microphone has sound: when the system track is silent it is the fallback.
        self.assertNotIn(("free", 0, 30 * RATE), self.whisper.calls)
        self.assertIn("- **Language:** en\n", md)
        for remote in (self.blocks(0), self.blocks(10, 20)):
            self.whisper.calls.clear()
            self.log.reset_mock()
            self.speaker_pass(remote, self.blocks(0))
            self.assertTrue(any("meeting language: ?" in line.args[0] for line in self.log.call_args_list))
            self.assertFalse(any(call[0] == "free" for call in self.whisper.calls) if not remote.any()
                             else any(call[1] == 0 for call in self.whisper.calls if call[0] == "free"))

    def test_unanswered_sample_does_not_count_against_a_foreign_majority(self):
        self.whisper.answers = {10: ("de", {"en": 0.1, "ru": 0.9}), 20: (None, None),
                                30: ("en", {"en": 0.1, "ru": 0.9})}
        self.assertIn("- **Language:** de\n", self.detect_over(10, 20, 20, 30, 10))
        self.assertTrue(any("3/5 samples" in line.args[0] for line in self.log.call_args_list))

    def test_answer_among_yours_counts_even_without_a_free_guess(self):
        self.whisper.answers = {10: ("de", None), 20: (None, {"en": 0.1, "ru": 0.9})}
        self.assertIn("- **Language:** ru\n", self.detect_over(10, 20))
        self.assertTrue(any("2/2 samples" in line.args[0] for line in self.log.call_args_list))

    def test_log_omits_the_first_guess_when_it_agrees(self):
        self.whisper.answers = {10: ("ru", {"en": 0.1, "ru": 0.9})}
        self.detect_over(10, 10)
        choices = [line.args[0] for line in self.log.call_args_list
                   if line.args[0].startswith("meeting language: ru ")]
        self.assertEqual(len(choices), 1)
        self.assertNotIn("first sample:", choices[0])

    def test_samples_cover_the_track_without_exceeding_fourteen_requests(self):
        levels = (0, *range(10, 17), 0, 0, *range(17, 23), 0)
        self.detect_over(*levels)
        free = [call[1:] for call in self.whisper.calls if call[0] == "free"]
        among = [call[1:] for call in self.whisper.calls if call[0] == "among"]
        expected = [10, 12, 15, 16, 17, 20, 22]
        self.assertEqual(free, [(level, 30 * RATE) for level in expected])
        self.assertEqual(among, [(level, ("en", "ru")) for level in expected])

    def test_openvino_still_checks_only_the_first_and_next_nonsilent_blocks(self):
        self.whisper.answers = {10: ("de", None), 20: ("ru", None), 30: ("en", None)}
        self.assertIn("- **Language:** ru\n", self.detect_over(0, 10, 0, 20, 30, mac=False))
        self.assertEqual(self.whisper.calls, [
            ("ready",), ("openvino", 10, {"return_timestamps": False, "task": "transcribe"}),
            ("ready",), ("openvino", 20, {"return_timestamps": False, "task": "transcribe"}),
        ])

    def test_sample_selection_spans_long_pauses_without_repeating_or_running_out(self):
        from unittest import mock

        # Supply the block timestamps directly, without allocating minutes of silent audio.
        for times in ((0, 30, 60, 1800, 1830, 1860, 1890, 1920), (*range(0, 280, 40), 5000)):
            with self.subTest(times=times):
                blocks = [np.full(30 * RATE, level / 100, np.float32) for level in range(10, 18)]
                with mock.patch.object(nt, "array_blocks", return_value=iter(zip(times, blocks))):
                    picks = [self.whisper.sample(block) for block in nt.meeting_language_samples(blocks[0])]
                self.assertEqual(len(picks), 7)
                self.assertEqual(picks, sorted(set(picks)))
                self.assertEqual((picks[0], picks[-1]), (10, 17))

    def test_forced_russian_engine_does_not_detect_on_a_mac(self):
        from unittest import mock

        (self.config / "languages").write_text("en ru")
        engine = FakeGigaAM([(0.15, "Пример текста.")])
        with mock.patch.object(nt.Engines, "gigaam", return_value=engine):
            md = self.speaker_pass(None, None, "--engine", "gigaam", "--no-english-terms")
        self.assertIn("- **Language:** ru\n", md)
        self.assertGreater(engine.fake.calls, 0)
        self.assertEqual(self.whisper.calls, [])

    def test_missing_system_sound_and_in_person_use_the_microphone_to_detect(self):
        self.whisper.answers = {9: ("ru", None), 15: ("en", None)}
        for in_person in (False, True):
            with self.subTest(in_person=in_person):
                if in_person:
                    (self.tmp / "meeting.json").write_text('{"in_person": true}')
                remote = np.full(2 * RATE, 0.15 if in_person else 0, np.float32)
                self.whisper.calls.clear()
                self.assertIn("- **Language:** ru\n", self.speaker_pass(remote))
                self.assertEqual(self.whisper.calls, [("free", 9, 2 * RATE)])


class Live(unittest.TestCase):
    """--live: the transcript while a meeting is recorded (LiveMeeting, LiveTrack)."""
    T0 = 1_760_000_000.0
    SCRIPT = [(0.05, "Alpha bravo charlie delta."), (0.005, "Alpha bravo charlie delta."),  # (its echo)
              (0.03, "Echo foxtrot golf."), (0.02, "Hotel india juliet."), (0.08, "Kilo lima mike november.")]

    @staticmethod
    def header() -> bytes:  # as pw-record writes it while recording: sizes 0
        return (b"RIFF\0\0\0\0WAVEfmt " + (16).to_bytes(4, "little") + (1).to_bytes(2, "little")
                + (1).to_bytes(2, "little") + RATE.to_bytes(4, "little") + (2 * RATE).to_bytes(4, "little")
                + (2).to_bytes(2, "little") + (16).to_bytes(2, "little") + b"data\0\0\0\0")

    @classmethod
    def finished(cls, sound: bytes, size: int | None = None) -> bytes:  # as both recorders leave it at the end
        size = len(sound) if size is None else size
        return b"RIFF" + (size + 36).to_bytes(4, "little") + cls.header()[8:40] + size.to_bytes(4, "little") + sound

    @staticmethod
    def pcm(x: np.ndarray) -> bytes:
        return (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()

    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / ".work-live"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def burst(self, x: np.ndarray, start: float, end: float, level: float, seed: int) -> None:
        a, b = int(start * RATE), int(end * RATE)
        x[a:b] += np.random.default_rng(seed).normal(0, level, b - a).astype(np.float32)

    def test_wav_data_while_it_is_written(self):
        f = self.tmp / "part-1-mic.wav"
        self.assertIsNone(nt.wav_data(f))
        f.write_bytes(self.header()[:20])
        self.assertIsNone(nt.wav_data(f))
        f.write_bytes(self.header() + self.pcm(np.zeros(160)))
        self.assertEqual(nt.wav_data(f), 44)
        f.write_bytes(self.header().replace(RATE.to_bytes(4, "little"), (48000).to_bytes(4, "little"), 1))
        with self.assertRaises(RuntimeError):
            nt.wav_data(f)

    def test_phrases_end_at_pauses_and_long_ones_are_cut(self):
        x = noise(60, 0.001, 1)
        self.burst(x, 1.0, 3.0, 0.05, 2)
        self.burst(x, 3.5, 4.5, 0.05, 3)    # a short pause: the same phrase
        self.burst(x, 7.0, 7.1, 0.05, 4)    # a click
        self.burst(x, 10.0, 35.0, 0.05, 5)  # 25 s without a pause: cut at 20 s
        t = nt.LiveTrack("mic", "You")
        for i in range(0, x.size, RATE // 2):  # as it is recorded, 0.5 s at a time
            t.append(x[i:i + RATE // 2], 0)
            t.listen(0)
        got = [(a / RATE, b / RATE) for a, b in t.ended]
        self.assertEqual(len(got), 3, got)
        self.assertAlmostEqual(got[0][0], 0.7, delta=0.11)
        self.assertAlmostEqual(got[0][1], 4.8, delta=0.11)
        self.assertAlmostEqual(got[1][0], 9.7, delta=0.11)
        self.assertTrue(25.0 <= got[1][1] <= 29.8, got)  # (its quietest moment in the last 5 s)
        self.assertEqual(got[2], (got[1][1], got[2][1]))
        self.assertAlmostEqual(got[2][1], 35.3, delta=0.11)
        self.assertIsNone(t.start)

    def test_phrases_end_at_pauses_in_a_loud_room(self):
        """A steady background at -30 dBFS (a loud café, a fan next to the microphone) is no
        sound: three phrases at -16 dBFS, 1.5 s apart, stay three. (With LIVE_SPEECH_DBFS as a
        cap on the threshold, the background was sound: one phrase, cut only at LIVE_LONGEST.)"""
        x = noise(16, 10 ** (-30 / 20), 60)
        starts = (1.0, 4.5, 8.0)
        for k, start in enumerate(starts):
            self.burst(x, start, start + 2.0, 10 ** (-16 / 20), 61 + k)
        t = nt.LiveTrack("mic", "You")
        for i in range(0, x.size, RATE // 2):
            t.append(x[i:i + RATE // 2], 0)
            t.listen(0)
        got = [(a / RATE, b / RATE) for a, b in t.ended]
        self.assertEqual(len(got), 3, got)
        for (a, b), start in zip(got, starts):
            self.assertAlmostEqual(a, start - nt.LIVE_PAD, delta=0.11)
            self.assertAlmostEqual(b, start + 2.0 + nt.LIVE_PAD, delta=0.11)

    def record(self, parts: list[dict[str, np.ndarray]], engine, in_person=False, calls=(), ticks=None) -> nt.LiveMeeting:
        """Writes the parts as bmeet-meeting-audio would, 0.5 s at a time, and has a
        LiveMeeting follow them; returns it once the recording ended."""
        from types import SimpleNamespace as NS
        (self.tmp / "call-mic.jsonl").write_text("".join(
            '{"t": %.1f, "call": true, "live": %s}\n' % (t, "true" if live else "false") for t, live in calls))
        m = nt.LiveMeeting(self.tmp, in_person)
        args, engines, wall = NS(engine="auto", language="en"), FakeEngines(engine), self.T0
        for n, tracks in enumerate(parts, 1):
            (self.tmp / f"part-{n}.start").write_text(f"{wall}\n")
            files = {k: self.tmp / f"part-{n}-{k}.wav" for k in tracks}
            for f in files.values():
                f.write_bytes(self.header())
            size = max(x.size for x in tracks.values())
            for i in range(0, size, RATE // 2):
                for k, x in tracks.items():
                    with open(files[k], "ab") as f:
                        f.write(self.pcm(x[i:i + RATE // 2]))
                m.take_in()
                m.step(engines, args, over=False)
                if ticks:
                    ticks(m, (i + RATE // 2) / RATE)
            wall += size / RATE + 10
        m.take_in()
        m.end_part()
        m.step(engines, args, over=True)
        return m

    def meeting(self) -> tuple[dict, list]:
        """Remote says two things; your microphone hears the first as echo (-20 dB), you say
        one thing, and another while the call cannot hear you (muted 10.5-13.5 s)."""
        remote, mic = np.zeros(20 * RATE, np.float32), noise(20, 0.001, 9)
        self.burst(remote, 1.0, 4.0, 0.05, 10)
        mic[480:] += 0.1 * remote[:-480]
        self.burst(mic, 6.0, 8.0, 0.03, 11)
        self.burst(mic, 11.0, 13.0, 0.02, 12)
        self.burst(remote, 15.0, 18.0, 0.08, 13)
        calls = [(self.T0 + t, True) for t in np.arange(0, 10.5, 5)] + [(self.T0 + 10.5, False)] \
            + [(self.T0 + 13.5, True), (self.T0 + 18.5, True)]
        return {"remote": remote, "mic": mic}, calls

    def check(self, m: nt.LiveMeeting) -> None:
        said = {t.label: " ".join(s.text for s in t.final) for t in m.tracks}
        self.assertEqual(said, {"Remote": "Alpha bravo charlie delta. Kilo lima mike november.",
                                "You": "Echo foxtrot golf."})
        self.assertGreaterEqual(m.echoes, 4)
        self.assertEqual(m.muted, 3)
        md = m.markdown("Test", self.T0, done=True)
        self.assertIn("### Remote\n\n*[00:01]* Alpha bravo charlie delta.", md)
        self.assertIn("### You\n\n*[00:06]* Echo foxtrot golf.", md)
        self.assertIn("- **Transcribed:** as people talked (live)", md)
        self.assertNotIn("*Kilo", md)

    def test_whisper_phrases_without_echo_or_muted_words(self):
        tracks, calls = self.meeting()
        engine = FakeEngine(self.SCRIPT)
        m = self.record([tracks], engine, calls=calls)
        self.check(m)
        self.assertLessEqual(engine.calls, 6)  # each phrase once (Whisper: no drafts)

    def test_gigaam_drafts_while_people_talk(self):
        tracks, calls = self.meeting()
        seen = []

        def tick(m, at):
            md = m.markdown("Test", self.T0, done=False)
            if at == 17.5:
                seen.append(md)
            if at == 0.5:
                self.assertIn("*(nothing said yet)*", md)
                self.assertIn("- **Live:** transcribed as people talk", md)
        m = self.record([tracks], FakeGigaAM(self.SCRIPT), calls=calls, ticks=tick)
        self.check(m)
        self.assertIn("*Kilo lima mike november. …*", seen[0])  # (still being said)

    def test_yours_is_final_before_their_quick_answer_ends(self):
        remote, mic = np.zeros(16 * RATE, np.float32), noise(16, 0.001, 40)
        self.burst(remote, 0.5, 3.5, 0.05, 43)
        self.burst(mic, 5.0, 7.0, 0.03, 41)
        self.burst(remote, 7.4, 14.0, 0.05, 42)   # they answer 0.4 s after you stop
        mic[480:] += 0.1 * remote[:-480]          # (and your microphone hears it)
        when = []
        m = self.record([{"remote": remote, "mic": mic}], FakeEngine(self.SCRIPT[:3]),
                        ticks=lambda m, at: when.append(at) if m.mic.final and not when else None)
        self.assertLessEqual(when[0], 9.0)
        self.assertEqual([s.text for s in m.mic.final], ["Echo foxtrot golf."])

    def test_yours_while_their_track_does_not_grow(self):
        """On a Mac the system audio has a recorder of its own (bmeet-record's tap), which can fail
        while your microphone goes on: their file stays a header. Your phrases are then not held
        back for theirs until the meeting stops."""
        mic = noise(12, 0.001, 70)
        self.burst(mic, 2.0, 4.0, 0.03, 71)
        when = []
        mac, nt.MAC = nt.MAC, True
        try:
            m = self.record([{"remote": np.zeros(0, np.float32), "mic": mic}], FakeEngine(self.SCRIPT),
                            ticks=lambda m, at: when.append(at) if m.mic.final and not when else None)
        finally:
            nt.MAC = mac
        self.assertTrue(when and when[0] <= 6.0, when)
        self.assertEqual([s.text for s in m.mic.final], ["Echo foxtrot golf."])
        self.assertEqual(m.remote.final, [])

    def test_parts_and_in_person(self):
        a, b = noise(4, 0.001, 20), noise(3, 0.001, 21)
        self.burst(a, 1.0, 3.5, 0.03, 22)  # still talking when the meeting is paused
        self.burst(b, 0.5, 2.0, 0.08, 23)
        m = self.record([{"mic": a}, {"mic": b}], FakeEngine(self.SCRIPT), in_person=True)
        self.assertEqual([(s.speaker, s.text, round(s.start)) for s in m.mic.final],
                         [("Room", "Echo foxtrot golf.", 1), ("Room", "Kilo lima mike november.", 4)])
        self.assertEqual([(p.offset, p.wall) for p in m.parts], [(0.0, self.T0), (4.0, self.T0 + 14)])

    def test_a_pause_ends_the_phrase(self):
        from types import SimpleNamespace as NS
        x = noise(4, 0.001, 50)
        self.burst(x, 1.0, 4.0, 0.03, 51)   # paused while talking: the recording just stops
        (self.tmp / "part-1.start").write_text(f"{self.T0}\n")
        (self.tmp / "part-1-mic.wav").write_bytes(self.header() + self.pcm(x))
        m, args = nt.LiveMeeting(self.tmp, True), NS(engine="auto", language="en")
        engines = FakeEngines(FakeEngine(self.SCRIPT))
        m.take_in()
        m.step(engines, args, over=False)
        self.assertEqual(m.mic.final, [])
        m.step(engines, args, over=False, still=True)
        self.assertEqual([s.text for s in m.mic.final], ["Echo foxtrot golf."])

    def test_old_audio_is_let_go(self):
        x = noise(100, 0.001, 30)
        self.burst(x, 80.0, 82.0, 0.03, 31)
        m = self.record([{"mic": x}], FakeEngine(self.SCRIPT), in_person=True,
                        ticks=lambda m, at: self.assertLessEqual(m.mic.length - m.base, (nt.LIVE_KEEP + 2) * RATE))
        self.assertGreater(m.base, 60 * RATE)
        self.assertEqual([s.text for s in m.mic.final], ["Echo foxtrot golf."])


class Notifications(unittest.TestCase):
    """The real notification text at the sender, with no models, recorder or desktop."""

    def setUp(self):
        import os
        import tempfile
        from types import SimpleNamespace as NS
        from unittest import mock

        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = self.tmp / "config/bmeet"
        config.mkdir(parents=True)
        self.setting = config / "interface-language"
        self.enterContext(mock.patch.dict(os.environ, XDG_CONFIG_HOME=str(config.parent)))
        self.enterContext(mock.patch.object(sys, "path", sys.path.copy()))
        self.sender = mock.Mock()
        self.enterContext(mock.patch.object(nt, "MAC", True))
        self.enterContext(mock.patch.object(nt, "bmeetmac", NS(notify=self.sender), create=True))
        self.enterContext(mock.patch.object(nt.subprocess, "run", side_effect=AssertionError("unexpected process")))
        self.enterContext(mock.patch.object(nt.shutil, "which", return_value="unused"))
        self.model = self.tmp / "fake-whisper"
        self.model.mkdir()
        (self.model / nt.MODEL_FILE).touch()
        engines = mock.Mock()
        engines.choose.return_value = (NS(model_dir=self.model, device="test"), "en")
        self.enterContext(mock.patch.object(nt, "Engines", return_value=engines))
        self.enterContext(mock.patch.object(nt, "pick_devices", return_value=["test"]))
        self.enterContext(mock.patch.object(nt, "speaker_models_missing", return_value=[]))
        self.enterContext(mock.patch.object(nt, "record_history"))
        self.enterContext(mock.patch.object(nt, "probe_duration", return_value=4.0))
        self.speech = self.enterContext(mock.patch.object(
            nt, "transcribe", return_value=nt.Transcript([Seg(0, 1, "Hello.")], 4.0, 2.0, "en", 0)))
        self.src = self.tmp / "Тест & {clip}.wav"
        self.src.touch()
        self.dest = self.tmp / "Встреча & {transcript}.md"
        self.reason = "bad input: <sample & {label}>"

    def run_cli(self, language, *args, table=True):
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from unittest import mock

        self.setting.write_text(language, encoding="utf-8")
        self.sender.reset_mock()
        out, err = StringIO(), StringIO()
        modules = {} if table else {"bmeettext": None}
        with mock.patch.dict(sys.modules, modules), redirect_stdout(out), redirect_stderr(err):
            # Each run starts with a fresh language choice, as when launched by the desktop.
            if table:
                sys.modules.pop("bmeettext", None)
            code = nt.main(["--model", str(self.model), "--engine", "whisper", "--language", "en",
                            "--notify", *args])
        self.assertEqual(self.sender.call_count, 1)
        return self.sender.call_args.args, code, out.getvalue(), err.getvalue()

    def test_file_success(self):
        args = ("--format", "txt", "--overwrite", str(self.src))
        path = self.src.with_suffix(".txt")
        en, code, out, log = self.run_cli("en", *args)
        self.assertEqual(en, ("Transcription finished",
                              f"{self.src.name} → {path.with_suffix('')}.{{txt}} (00:00:04 in 2 s, test)", True))
        self.assertEqual((code, out, path.read_text()), (0, f"{path}\n", "Hello.\n"))
        ru, *cli = self.run_cli("ru", *args)
        self.assertEqual(cli, [code, out, log])
        self.assertEqual(ru, ("Расшифровка готова",
                              f"{self.src.name} → {path.with_suffix('')}.{{txt}} (00:00:04 за 2 с, test)", True))

    def test_file_failure(self):
        self.speech.side_effect = RuntimeError(self.reason)
        en, code, out, log = self.run_cli("en", str(self.src))
        self.assertEqual(en, ("Transcription failed", f"FAILED {self.src.name}: {self.reason}", False))
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"ERROR: {self.src.name}: {self.reason}", log)
        ru, *cli = self.run_cli("ru", str(self.src))
        self.assertEqual(cli, [code, out, log])
        self.assertEqual(ru, ("Расшифровка не удалась", f"Ошибка: {self.src.name}: {self.reason}", False))

    def test_speaker_success(self):
        from unittest import mock

        audio = np.full(RATE, 0.1, np.float32)
        self.enterContext(mock.patch.object(nt, "read_meeting", return_value=(np.zeros(0), audio, [])))
        args = ("--meeting", str(self.tmp), "--output", str(self.dest))
        names = ["Zoë {Z}", "Mina & Co", "Саша", "Lee", "Ana"]
        counts = {0: "Других собеседников нет", 1: "1 другой собеседник",
                  2: "2 других собеседника", 5: "5 других собеседников"}
        for count, words in counts.items():
            labels = dict(enumerate(names[:count]))
            who = ", ".join(labels.values())
            with self.subTest(count=count), \
                    mock.patch.object(nt, "diarize", return_value=([], {}, labels)), \
                    mock.patch.object(nt, "number_speakers", return_value=([], labels)):
                for language, title, line in (
                    ("en", "Meeting speakers identified", f"{count} other voice(s): {who}" if count else
                     "no other voices"),
                    ("ru", "Собеседники встречи определены", f"{words}: {who}" if count else words),
                ):
                    notice, code, out, log = self.run_cli(language, *args)
                    self.assertEqual((code, out), (0, f"{self.dest}\n"))
                    self.assertIn(f"{count} other voice(s)", log)
                    self.assertEqual(notice, (title, f"{line}\n{self.dest}", True))

    def test_speaker_failure(self):
        from unittest import mock

        self.enterContext(mock.patch.object(nt, "read_meeting", side_effect=RuntimeError(self.reason)))
        args = ("--meeting", str(self.tmp), "--output", str(self.dest))
        en, code, out, log = self.run_cli("en", *args)
        self.assertEqual(en, ("Meeting speakers failed",
                              f"{self.reason}\nThe transcript without speakers stays in {self.dest}", False))
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"ERROR: {self.reason}", log)
        ru, *cli = self.run_cli("ru", *args)
        self.assertEqual(cli, [code, out, log])
        self.assertEqual(ru, ("Не удалось различить собеседников встречи",
                              f"{self.reason}\nРасшифровка без собеседников осталась в {self.dest}", False))

    def test_missing_table_keeps_english(self):
        self.speech.side_effect = RuntimeError(self.reason)
        args = (str(self.src),)
        self.assertEqual(self.run_cli("ru", *args, table=False), self.run_cli("en", *args))
        notice, *_ = self.run_cli("ru", *args)
        self.assertEqual(notice[0], "Расшифровка не удалась")


if __name__ == "__main__":
    unittest.main()
