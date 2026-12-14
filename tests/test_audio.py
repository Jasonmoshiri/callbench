import random
import tempfile
import unittest
import wave
from array import array
from pathlib import Path

from callbench.audio import (DECODE, FRAME, RATE, SILENCE, add_noise, decode, encode, frame_db, frames, read_wav,
                             voice, write_stereo)


class MuLaw(unittest.TestCase):
    def test_known_values(self):
        # G.711: zero encodes to 0xFF; 0x00 and 0x80 are the loudest negative and positive codes.
        self.assertEqual(encode(array("h", [0]))[0], SILENCE)
        self.assertEqual(DECODE[0x00], -32124)
        self.assertEqual(DECODE[0x80], 32124)
        self.assertEqual(DECODE[0xFF], 0)

    def test_round_trip_error_is_within_the_step_size(self):
        samples = array("h", range(-32768, 32768, 7))
        back = decode(encode(samples))
        worst = max(abs(a - b) / max(abs(a), 1) for a, b in zip(samples, back) if abs(a) > 256)
        self.assertLess(worst, 0.07)  # mu-law keeps relative error to a few percent
        self.assertLessEqual(max(abs(a - b) for a, b in zip(samples, back)), 1024)

    def test_frames_pad_the_last_frame_with_silence(self):
        fs = frames(array("h", [1000] * (FRAME + 10)))
        self.assertEqual(len(fs), 2)
        self.assertTrue(all(len(f) == FRAME for f in fs))
        self.assertEqual(fs[1][10:], bytes([SILENCE]) * (FRAME - 10))

    def test_frame_level(self):
        self.assertEqual(frame_db(bytes([SILENCE]) * FRAME), -100.0)
        loud = frames(array("h", [16000, -16000] * (FRAME // 2)))[0]
        self.assertAlmostEqual(frame_db(loud), -6.2, delta=0.3)


class Voice(unittest.TestCase):
    def test_length_and_known_speech(self):
        u = voice(random.Random(1), 2.5, 150.0, pauses=(0.6,), seed=3)
        self.assertEqual(len(u.speech), 2)
        (a0, a1), (b0, b1) = u.speech
        self.assertEqual(a0, 0.0)
        self.assertAlmostEqual(b0 - a1, 0.6, places=3)  # the pause is exactly as asked
        self.assertAlmostEqual(u.seconds, b1)
        self.assertTrue(2.2 < u.seconds < 3.4)

    def test_sound_is_where_the_speech_is(self):
        u = voice(random.Random(2), 2.0, 205.0, pauses=(0.5,), seed=4)
        fs = frames(u.samples)
        gap = u.speech[0][1], u.speech[1][0]
        inside = [frame_db(f) for i, f in enumerate(fs) if gap[0] + 0.03 < i * FRAME / RATE < gap[1] - 0.03]
        self.assertTrue(inside and max(inside) < -90)
        voiced = [frame_db(f) for f in fs[1:int(u.speech[0][1] * 50) - 1]]
        self.assertGreater(sum(d > -40 for d in voiced) / len(voiced), 0.75)

    def test_noise_level(self):
        noisy = add_noise(array("h", bytes(2 * FRAME * 20)), random.Random(0), -42)
        levels = [frame_db(f) for f in frames(noisy)]
        self.assertAlmostEqual(sum(levels) / len(levels), -42, delta=1.0)


class Wav(unittest.TestCase):
    def test_read_resamples_and_downmixes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "in.wav")
            with wave.open(str(path), "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(array("h", [1000, 3000] * 16000).tobytes())  # one second
            samples = read_wav(path)
            self.assertEqual(len(samples), RATE)
            self.assertTrue(all(s == 2000 for s in samples[:100]))

    def test_rejects_8_bit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "8bit.wav")
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(1)
                w.setframerate(8000)
                w.writeframes(bytes(800))
            with self.assertRaises(ValueError):
                read_wav(path)

    def test_stereo_call_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "call.wav")
            left = frames(array("h", [4000] * FRAME * 3))
            right = frames(array("h", [-4000] * FRAME * 2))
            write_stereo(path, left, right)
            with wave.open(str(path), "rb") as w:
                self.assertEqual((w.getnchannels(), w.getframerate(), w.getnframes()), (2, RATE, FRAME * 3))
                data = array("h", w.readframes(4))
            self.assertGreater(data[0], 3000)
            self.assertLess(data[1], -3000)


if __name__ == "__main__":
    unittest.main()
